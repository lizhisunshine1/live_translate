"""三级流水线：采集 → 识别 → 翻译 → 推送字幕。

关键设计：
- 识别与翻译在不同线程，翻译不必等下一句识别完。
- 采集来的短片段先攒一小段时间再批量识别，既降延迟又不逐词蹦。
- 输出按序推送：用递增序号保证字幕顺序不乱。
- 翻译失败时降级显示英文原文，不让字幕断掉。
"""
from __future__ import annotations

import queue
import re
import threading
import time
from dataclasses import dataclass

from .audio_capture import AudioCapture, Segment
from .transcriber import AsrEngine, TranslatorEngine, merge_short, strip_repeated_prefix


@dataclass
class Subtitle:
    """一条字幕。

    采用「两段式上屏」：
      1. 识别一出来就推一条 zh="" 的（只有英文），让用户 1 秒内看到原文；
      2. 翻译完成后再推一条**相同 idx** 的，带上中文，界面原地补齐，
         而不是新增一行。

    `final=False` 表示这条还没有译文、后续会被同 idx 的覆盖。
    """
    idx: int
    zh: str
    en: str
    t_shown: float
    latency: float = 0.0
    final: bool = True          # False = 仅英文的中间态
    asr_latency: float = 0.0    # 语音结束 -> 英文上屏（只对中间态有意义）


class Pipeline:
    def __init__(self, cfg, on_subtitle, on_status=None, log=None):
        self.cfg = cfg
        self.on_subtitle = on_subtitle
        self.on_status = on_status or (lambda *_: None)
        self.log = log or (lambda *_: None)

        self.seg_q: "queue.Queue[Segment]" = queue.Queue(maxsize=200)
        # 模型加载期间识别结果会短暂积压，队列给足容量
        self.text_q: "queue.Queue[tuple[int, str, float]]" = queue.Queue(maxsize=60)
        self.stop_event = threading.Event()

        self.asr = AsrEngine(cfg, log=self.log)
        # 翻译后端可切换：本地模型 / OpenAI 协议大模型 / 免 Key 在线接口。
        # 三者接口一致（load / translate_batch），其余代码无需关心用的是哪个。
        _be = (cfg.mt_backend or "local").lower()
        self._use_remote = _be in ("openai", "remote", "api")
        self._use_free = _be in ("free", "freeweb", "web")
        if self._use_free:
            from .free_mt import FreeWebTranslator
            self.mt = FreeWebTranslator(cfg, log=self.log)
        elif self._use_remote:
            from .remote_mt import OpenAITranslator
            self.mt = OpenAITranslator(cfg, log=self.log)
        else:
            self.mt = TranslatorEngine(cfg, log=self.log)
        # 远程连续失败计数。实时场景下代理挂了不能一直干等：
        # 每句要等满 timeout（实测 4.6s），字幕会彻底卡死。
        # 连续失败 3 次就自动降级到本地模型，保证实时可用。
        # 免 Key 后端自带多源降级，不需要这套。
        self._mt_fail = 0
        self._mt_degraded = False
        self._local_mt = None

        self._idx = 0
        self._idx_lock = threading.Lock()

        # 翻译时参考的上一句（保持术语/语气连贯）
        self._last_en = ""
        self._last_zh = ""

        # 未完句暂存（避免「First.」这类碎片单独成句）
        self._pending = ""
        self._pending_ts = 0.0
        self._pending_audio = None
        # 暂存句已经上过屏的 idx（英文先显示用），合并完成后沿用同一个 idx，
        # 这样界面上是「这一行补齐」而不是多出一行。
        self._pending_idx: int | None = None

        self.stats = {"segments": 0, "asr_sec": 0.0, "audio_sec": 0.0,
                      "mt_sec": 0.0, "dropped": 0}

        # 按日期归档（音频 + 原文 + 译文）。cfg.archive_dir 为空则不归档。
        self.archive = None
        if cfg.archive_dir:
            from .archive import Archive
            self.archive = Archive(
                cfg.archive_dir, sample_rate=cfg.sample_rate,
                save_audio=cfg.archive_audio, save_lines=cfg.archive_lines,
                log=self.log,
            )
        # 结构化记录 + 生词本（给「记录浏览窗口」用）。
        # 存到 <records_dir>/ 下，默认就是项目目录里的 records/。
        self.records = None
        self.vocab = None
        _rd = getattr(cfg, "records_dir", None)
        if _rd:
            try:
                from .records import RecordStore, VocabStore
                self.records = RecordStore(_rd, log=self.log)
                self.vocab = VocabStore(_rd, log=self.log)
            except Exception as e:
                self.log(f"[记录] 初始化失败: {e}")
                self.records = None
                self.vocab = None

        # 两个模型都就绪的信号
        self._ready = threading.Event()
        # 致命失败原因（识别模型加载不了 -> 程序不可能工作）。
        # 界面靠它判断「该退出」而不是「继续假装加载中」。
        self.fatal_error: str = ""

        self.capture = AudioCapture(cfg, self.seg_q, self.stop_event,
                                    on_status=self.on_status)
        self._t_asr = threading.Thread(target=self._asr_loop, daemon=True, name="AsrWorker")
        self._t_mt = threading.Thread(target=self._mt_loop, daemon=True, name="MtWorker")
        self._running = False

    # ------------------------------------------------------------ 生命周期
    def start(self):
        if self._running:
            return
        self._running = True

        # 先启动采集：模型加载的几十秒里，音频照常被 VAD 切成句子排队，
        # 模型一就绪就能立刻处理，不浪费这段等待时间。
        self.capture.start()

        # 静音看门狗：如果一直收不到有效声音，界面必须明确告诉用户，
        # 否则看起来就是「打开了但永远没字幕」，最难排查。
        threading.Thread(target=self._silence_watchdog, daemon=True,
                         name="SilenceWatch").start()

        self.on_status("正在加载识别模型…")
        # 识别模型加载很快（<2s），先加载它
        t_boot = time.monotonic()
        try:
            self.asr.load()
        except Exception as e:
            # 识别模型都加载不了就别假装在跑了，直接把原因显示出来。
            # 必须带上**具体异常信息**：只写 "AttributeError" 时用户完全无从下手
            # （真实案例：tokenizers 版本混装导致 import 失败，界面上只有
            # 一句加载失败，看着就像一直卡在加载模型）。
            detail = f"{type(e).__name__}: {e}"
            self.fatal_error = detail
            self.log(f"[识别模型加载失败] {detail}")
            import traceback
            tb = traceback.format_exc()
            self.log(tb)
            # 完整堆栈同时落到文件，方便直接发给别人排查（界面上放不下）
            try:
                import os
                import time as _t
                p = os.path.join(
                    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "启动错误.log")
                with open(p, "a", encoding="utf-8") as f:
                    f.write(f"\n===== {_t.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
                    f.write(tb)
                self.log(f"[启动错误] 详细信息已写入 {p}")
            except Exception:
                pass
            # 状态栏只放一行关键结论，堆栈进日志文件（状态区太小，放不下）
            self.on_status(f"识别模型加载失败，程序将退出：{detail}"
                           "（详情见 启动错误.log，或先跑 诊断.bat）")
            self.stop_event.set()
            return
        mt_ready = threading.Event()
        mt_error: list[str] = []

        def load_mt():
            try:
                self.mt.load()
            except Exception as e:
                mt_error.append(f"{type(e).__name__}: {e}")
                self.log(f"[翻译模型加载失败] {type(e).__name__}: {e}")
            finally:
                mt_ready.set()

        threading.Thread(target=load_mt, daemon=True, name="MtLoader").start()

        # 翻译模型要加载 15~40 秒（transformers + torch 初始化占大头）。
        # 这段时间界面必须给出**会变化的**提示，否则用户看到的就是
        # 「一直停在正在加载模型」→ 以为卡死。每 3 秒报一次已等秒数。
        def progress():
            warned = False
            while not mt_ready.wait(3.0):
                waited = time.monotonic() - t_boot
                if waited > 90 and not warned:
                    # 正常机器最多 40~60 秒。超过 90 秒基本是出问题了
                    # （依赖缺失 / 磁盘卡 / 模型文件损坏），必须说清楚怎么查，
                    # 不然界面上的「加载中」和「卡死」长得一模一样。
                    warned = True
                    self.on_status(
                        f"翻译模型已加载 {waited:.0f} 秒仍未完成，可能卡住了。"
                        "可按 Esc 隐藏窗口，然后看命令行窗口的报错；"
                        "或改用免 Key 翻译：启动字幕.bat 里加 --mt free")
                self.on_status(f"翻译模型加载中… 已等 {waited:.0f} 秒"
                               f"（首次启动较慢，请稍候）")
        threading.Thread(target=progress, daemon=True, name="MtProgress").start()

        # 识别线程可以立刻开始（识别不依赖翻译）
        self._t_asr.start()
        # 翻译线程等模型就绪
        def start_mt_worker():
            mt_ready.wait()
            self._t_mt.start()
        threading.Thread(target=start_mt_worker, daemon=True, name="MtStarter").start()

        self.on_status("识别已就绪，翻译模型加载中…")

        def wait_all():
            mt_ready.wait()
            # 丢掉模型加载期间积压的片段。
            # 采集是从第 1 秒就开始的，而翻译模型要加载 30-40 秒；
            # 这段时间麦克风/系统声音里攒下的片段如果在就绪后一次性处理，
            # 字幕会带着「七十多秒延迟」一股脑涌出来，而且内容全都过期了。
            stale = 0
            while True:
                try:
                    self.seg_q.get_nowait()
                    stale += 1
                except queue.Empty:
                    break
            if stale and self.cfg.verbose:
                self.log(f"[启动] 丢弃模型加载期间的 {stale} 个旧片段")
            self._ready.set()
            if self.stop_event.is_set():
                return

            # 翻译模型挂了：不能静默继续（否则只有英文没有中文，
            # 用户会以为是别的问题）。明确告诉用户，识别仍然可用。
            if mt_error:
                self.log(f"[启动] 翻译模型不可用：{mt_error[0]}")
                self.on_status("翻译模型加载失败，仅输出英文原文"
                               "（可用 --mt free 免Key翻译）")
                return

            _s = getattr(self.cfg, "audio_source", "")
            src = {"mic": "麦克风", "both": "系统声音 + 麦克风"}.get(_s, "系统声音")
            self.on_status(f"模型就绪，开始监听{src}")
        threading.Thread(target=wait_all, daemon=True).start()

    def wait_ready(self, timeout: float | None = None) -> bool:
        """等待两个模型都加载完成。返回 True 表示就绪。"""
        return self._ready.wait(timeout)

    def stop(self):
        self.stop_event.set()
        self._running = False
        # 退出时把当天记录整理成一份 Markdown 文稿
        if getattr(self, "archive", None) is not None:
            try:
                self.archive.close()
            except Exception as e:
                self.log(f"[归档] 收尾失败: {e}")

    @property
    def running(self) -> bool:
        return self._running and not self.stop_event.is_set()

    def next_index(self) -> int:
        with self._idx_lock:
            i = self._idx
            self._idx += 1
            return i

    def _put_text(self, text: str, ts: float, audio=None,
                  idx: int | None = None):
        """把识别结果（连同该段音频）排队等翻译。

        音频一起传下去，翻译完成后才能和文本配对归档到同一天目录。

        **两段式上屏**：这里立刻推一条只有英文的字幕（zh=""），
        用户不用等翻译就能看到原文；翻译完成后由 _mt_loop 用同一个 idx
        推第二条，界面原地补齐中文。

        idx 传入时沿用（碎片合并场景：那一行已经显示过英文了，不能再新增一行）。
        """
        if idx is None:
            idx = self.next_index()
        item = (idx, text, ts, audio)

        # 先上英文：这一步没有任何等待，识别一出就到屏幕
        if getattr(self.cfg, "en_first", True):
            shown = time.monotonic()
            try:
                self.on_subtitle(Subtitle(
                    idx=idx, zh="", en=text, t_shown=shown,
                    latency=shown - ts, final=False,
                    asr_latency=shown - ts,
                ))
            except Exception as e:
                self.log(f"[上英文字幕失败] {type(e).__name__}: {e}")

        try:
            self.text_q.put_nowait(item)
        except queue.Full:
            try:
                self.text_q.get_nowait()
                self.text_q.put_nowait(item)
            except Exception:
                pass

    # ------------------------------------------------------------ 识别线程
    def _asr_loop(self):
        while not self.stop_event.is_set():
            # 每轮都检查暂存句是否超时。
            # 原来只在「队列空」时检查，问题很大：连续说话时 seg_q 一直有数据，
            # 这个分支永远走不到，被误判成「未完句」的碎片会一直挂在 pending 里，
            # 用户看到半句英文却迟迟等不到完整句和中文。必须无条件检查。
            self._flush_pending_if_stale()

            batch: list[Segment] = []
            try:
                # 超时给得短（100ms），配合上面的无条件超时检查：
                # 碎片挂起后最多 100ms 内就会被判定超时输出，不会拖到半秒。
                first = self.seg_q.get(timeout=0.1)
                batch.append(first)
            except queue.Empty:
                continue

            # 攒 40ms，把几乎同时到达的碎片合并成一次识别
            deadline = time.monotonic() + 0.04
            while time.monotonic() < deadline and len(batch) < 4:
                try:
                    batch.append(self.seg_q.get_nowait())
                except queue.Empty:
                    break

            # 跟不上实时时丢弃积压：直播/视频场景宁可漏一句，也不要延迟越积越大
            if self.seg_q.qsize() > self.cfg.max_backlog_segments and len(batch) > 1:
                drop = len(batch) - 1
                batch = batch[-1:]
                self.stats["dropped"] += drop
                if self.cfg.verbose:
                    self.log(f"[丢积压 {drop} 段，剩余队列 {self.seg_q.qsize()}]")

            try:
                self._handle_batch(batch)
            except Exception as e:
                self.log(f"[识别异常] {type(e).__name__}: {e}")

    def _flush_pending_if_stale(self):
        """暂存句超时未等到后续，就单独输出，避免字幕卡住不出。"""
        if not self._pending:
            return
        if (time.monotonic() - self._pending_ts) < self.cfg.pending_timeout_sec:
            return
        text, ts = self._pending, self._pending_ts
        pidx, self._pending_idx = self._pending_idx, None
        self._pending, self._pending_ts = "", 0.0
        if not text:
            return
        # 极短碎片（"First" "Okay"）单独成句会翻得生硬，直接丢弃更干净
        words = text.strip(" .,!?").split()
        if len(words) <= 2 and len(" ".join(words)) < 14:
            if self.cfg.verbose:
                self.log(f"[丢弃碎片] {text}")
            return
        if self.cfg.verbose:
            self.log(f"[超时输出暂存句] {text}")
        self._last_en = text
        self.stats["segments"] += 1
        # 沿用已经上屏的 idx：那一行会从「碎片英文」补成「完整英文+中文」
        self._put_text(text, ts, idx=pidx)

    def _handle_batch(self, batch: list[Segment]):
        """每段单独识别，保持句级粒度（不要把多句粘成一段）。"""
        for seg in batch:
            if self.stop_event.is_set():
                return
            try:
                self._handle_one(seg)
            except Exception as e:
                self.log(f"[识别异常] {type(e).__name__}: {e}")

    def _handle_one(self, seg: Segment):
        import numpy as np

        audio = np.ascontiguousarray(seg.audio, dtype=np.float32)
        if len(audio) < int(0.2 * self.cfg.sample_rate):
            return
        audio_sec = len(audio) / self.cfg.sample_rate

        # 太久以前的片段直接丢弃：实时字幕里「过期的正确内容」毫无价值，
        # 还会让后面排队的越拖越久。正常实时场景这个值在 0.5-2s，
        # 超过 8s 说明中间积压过，放出来只会让用户看到一句和画面对不上的字幕。
        age = time.monotonic() - float(seg.end_ts or 0.0)
        if age > 8.0:
            self.stats["dropped"] += 1
            if self.cfg.verbose:
                self.log(f"[丢弃过期片段] 已积压 {age:.1f}s")
            return

        t0 = time.monotonic()
        res = self.asr.transcribe(audio)
        dt = time.monotonic() - t0
        self.stats["asr_sec"] += dt
        self.stats["audio_sec"] += audio_sec

        text = strip_repeated_prefix(res.text, self._last_en)
        if not text or len(text) < 2:
            return

        # 置信度过低 + 被判为无语音 = 静音处产生的幻觉，丢弃
        if res.no_speech > 0.9 and res.avg_logprob < -1.5:
            if self.cfg.verbose:
                self.log(f"[丢弃幻觉] nsp={res.no_speech:.2f} logp={res.avg_logprob:.2f} 「{text}」")
            return

        # 纯标点 / 无实义内容
        if not any(ch.isalnum() for ch in text):
            return

        # 孤立单词：VAD 切得太碎时（静音判定调小后偶发），会切出「You」「The」
        # 这种单词段。单独显示毫无意义，还会挤掉正常句子。
        # 判断依据：词数 <= 1 且没有句末标点 -> 能并进 pending 就并，
        # 否则直接丢弃。实测这是把 vad_silence_ms 调小后最明显的副作用。
        _w = text.strip(" .,!?…").split()
        if len(_w) <= 1 and not text.rstrip().endswith((".", "?", "!", "…")):
            if self._pending and (time.monotonic() - self._pending_ts) < self.cfg.pending_timeout_sec:
                text = (self._pending + " " + text).strip()
                self._pending, self._pending_audio = "", None
            else:
                if self.cfg.verbose:
                    self.log(f"[丢弃单词碎片] {text}")
                return

        # 未完句则暂存，与下一段合并（避免「First.」这类碎片单独出字幕）
        if self._pending:
            # 暂存太久（超过 pending_timeout）就不再等，直接输出
            if (time.monotonic() - self._pending_ts) > self.cfg.pending_timeout_sec:
                old, old_ts = self._pending, self._pending_ts
                old_audio = self._pending_audio
                pidx, self._pending_idx = self._pending_idx, None
                self._pending, self._pending_ts, self._pending_audio = "", 0.0, None
                self._last_en = old
                self.stats["segments"] += 1
                self._put_text(old, old_ts, old_audio, idx=pidx)
            else:
                text = (self._pending + " " + text).strip()
                # 合并时把音频也拼起来，归档的音频才和这句文本对得上
                if self._pending_audio is not None:
                    audio = np.concatenate([self._pending_audio, audio])
                self._pending = ""
                self._pending_audio = None
                # 合并后仍沿用暂存行的 idx，界面上是「同一行补齐」

        if self._looks_unfinished(text):
            # 碎片暂存是为了让翻译拿到完整句子，但**英文不该跟着等**。
            # 用户在等英文原文，所以先把碎片照样显示出来（标中间态），
            # 等合并成完整句时再用同一个 idx 原地覆盖，不会多出一行。
            if getattr(self.cfg, "en_first", True):
                # 首次暂存才分配 idx；后续碎片复用同一行
                if self._pending_idx is None:
                    self._pending_idx = self.next_index()
                shown = time.monotonic()
                try:
                    self.on_subtitle(Subtitle(
                        idx=self._pending_idx, zh="", en=text,
                        t_shown=shown, latency=shown - seg.end_ts,
                        final=False, asr_latency=shown - seg.end_ts,
                    ))
                except Exception as e:
                    self.log(f"[上英文字幕失败] {type(e).__name__}: {e}")
            self._pending = text
            self._pending_ts = self._pending_ts or seg.end_ts
            self._pending_audio = audio
            if self.cfg.verbose:
                self.log(f"[暂存未完句] {text}")
            return

        if self.cfg.verbose:
            self.log(f"[ASR {dt*1000:.0f}ms/{audio_sec:.1f}s] {text}")

        self._last_en = text
        self.stats["segments"] += 1
        ts = self._pending_ts or seg.end_ts
        self._pending_ts = 0.0
        # 若这句话前面有碎片已经上过屏，沿用那行的 idx（原地补齐）；
        # 否则 pidx 为 None，_put_text 会分配新 idx。
        pidx, self._pending_idx = self._pending_idx, None
        self._put_text(text, ts, audio, idx=pidx)

    def _looks_unfinished(self, text: str) -> bool:
        """判断这句是否明显没说完（应等下一段合并后再翻译）。"""
        t = text.strip()
        if not t:
            return True
        if len(t) >= 60:
            return False

        # 以句末标点结尾通常算说完
        if t.endswith((".", "?", "!", "…", "。", "？", "！")):
            # 但极短的（"First." "Okay."）多半是断句碎片，仍等一等
            return len(t.split()) <= 2 and len(t) < 18

        # 没句末标点：看是否以常见「未完」词开头/结尾
        low = t.lower().strip(" .,")
        # 以从句连接词开头，明显是半句
        if re.match(r"^(to|and|but|or|so|that|which|who|because|if|when|while|"
                    r"as|of|in|on|at|for|with|from|by)\b", low):
            return True
        # 以介词/冠词结尾，明显是半句
        if re.search(r"\b(the|a|an|of|to|in|on|at|for|with|from|by|and|or|that|which)\s*$", low):
            return True
        # 其它没有句末标点的，词太少就等一等
        return len(t.split()) <= 4

    # ------------------------------------------------------------ 翻译线程
    def _mt_loop(self):
        while not self.stop_event.is_set():
            try:
                idx, text, ts, audio = self.text_q.get(timeout=0.25)
            except queue.Empty:
                continue

            # 攒一小批做批量翻译，提高吞吐
            items = [(idx, text, ts, audio)]
            deadline = time.monotonic() + 0.05
            while time.monotonic() < deadline and len(items) < 4:
                try:
                    items.append(self.text_q.get_nowait())
                except queue.Empty:
                    break

            texts = [it[1] for it in items]

            t0 = time.monotonic()
            try:
                zhs = self.mt.translate_batch(texts)
            except Exception as e:
                self.log(f"[翻译异常] {type(e).__name__}: {e}")
                zhs = [""] * len(texts)
            dt = time.monotonic() - t0
            self.stats["mt_sec"] += dt

            # 远程连续失败 -> 自动降级到本地模型（实时场景不能干等超时）
            # 判据用「整批全空」而不是「任一条为空」：批量里偶尔有一条
            # 模型没给出译文（很常见）不该算服务不可用，否则会误降级。
            if self._use_remote and not self._mt_degraded:
                if zhs and not any(zhs):
                    self._mt_fail += 1
                    if self._mt_fail >= 3:
                        self._degrade_to_local()
                elif any(zhs):
                    self._mt_fail = 0

            for (idx, en, ts, audio), zh in zip(items, zhs):
                if not zh:
                    zh = en  # 翻译失败时退回原文，字幕不断
                self._last_zh = zh
                shown = time.monotonic()
                # final=True：界面会用同一个 idx 找到刚才那行、原地补中文，
                # 不会再新增一行。（若那一行已被 TTL 清掉，overlay 会退化成新增）
                mt_latency = shown - ts
                self.on_subtitle(Subtitle(
                    idx=idx, zh=zh, en=en, t_shown=shown,
                    latency=mt_latency, final=True,
                ))
                if self.cfg.verbose:
                    self.log(f"[MT {dt*1000:.0f}ms / 延迟 {mt_latency:.2f}s] {zh}")
                # 按日期归档：音频 + 英文原文 + 中文译文放进同一天的目录
                if self.archive is not None:
                    self.archive.save(en, zh, audio)
                # 结构化记录（给「记录浏览窗口」用）。和上面的人工可读归档
                # 并存不冲突：archive 面向翻文件夹，records 面向窗口检索。
                if getattr(self, "records", None) is not None:
                    try:
                        self.records.add(en, zh)
                    except Exception as e:
                        self.log(f"[记录] 写入失败: {e}")

    # ------------------------------------------------------------ 降级
    def _degrade_to_local(self):
        """远程后端连续失败后切到本地 opus-mt，保证实时字幕不中断。

        为什么需要：实时模式下每句都要同步等翻译结果。代理挂掉时
        每句要等满 timeout（实测 4.6s），字幕会一卡一卡地往外蹦，
        比"没有中文"还糟。切到本地后单句 140–450ms，立刻恢复可用。

        本地模型加载较慢（首次 ~40s），所以放到后台线程，期间继续用
        远程（每句失败退英文原文），加载完再真正切换。
        """
        if self._mt_degraded:
            return
        self._mt_degraded = True
        self.log("[翻译] 远程连续失败，切换到本地模型（后台加载中）…")
        self.on_status("远程翻译不可用，改用本地模型…")

        def _swap():
            try:
                from .transcriber import TranslatorEngine
                local = TranslatorEngine(self.cfg, log=self.log)
                local.load()
                self.mt = local
                self._local_mt = local
                self.log("[翻译] 已切换到本地模型")
                self.on_status("已切换本地翻译模型")
            except Exception as e:
                self.log(f"[翻译] 本地模型加载失败: {type(e).__name__}: {e}")
                # 允许以后再试着降级
                self._mt_degraded = False

        threading.Thread(target=_swap, daemon=True, name="MtDegrade").start()

    # ------------------------------------------------------------ 状态
    # ------------------------------------------------------------ 静音诊断
    def _silence_watchdog(self):
        """长时间收不到有效声音时，把原因直接显示在字幕条上。

        为什么需要：采集成功但音频恒为 0（没在放声音、或声音走了别的输出
        设备、或浏览器静音）时，VAD 永远不触发，用户看到的现象是
        「窗口开着、等了三分钟、一个字都没有」，而且没有任何报错。
        这个线程负责把这种「沉默失败」变成可见提示。
        """
        SILENT_SEC = 12.0        # 连续这么久没声音就提示
        level_eps = 1e-6
        t_start = time.monotonic()
        warned = False
        while not self.stop_event.is_set():
            time.sleep(1.0)
            if not self._running:
                return
            # 已经有字幕了就不再唠叨
            if self.stats["segments"] > 0:
                if warned:
                    self.on_status("已收到声音，字幕恢复")
                    warned = False
                continue
            # 模型还没就绪时不下结论（加载要几十秒）
            if (time.monotonic() - t_start) < 45:
                continue
            lvl = float(getattr(self.capture, "level", 0.0) or 0.0)
            if lvl <= level_eps:
                if not warned:
                    _s = getattr(self.cfg, "audio_source", "")
                    if _s == "mic":
                        self.on_status("没收到声音：请对着麦克风说话")
                    elif _s == "both":
                        self.on_status("没收到声音：请播放音频或对着麦克风说话")
                    else:
                        self.on_status("没收到声音：请确认正在播放且未静音")
                    warned = True
            else:
                if not warned:
                    self.on_status("有声音但还没成句，继续说…")
                    warned = True

    def status_line(self) -> str:
        a, b = self.stats["asr_sec"], self.stats["audio_sec"]
        rtf = a / b if b > 0 else 0.0
        return (f"片段 {self.stats['segments']}｜识别RTF {rtf:.2f}｜"
                f"队列 {self.seg_q.qsize()}/{self.text_q.qsize()}")
