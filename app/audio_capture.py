"""音频采集 + 能量 VAD 断句。

两种音源：
- **回环（loopback）**：用 WASAPI 回环抓「电脑正在播放的声音」，浏览器直播、
  本地播放器、会议软件全都能抓，无需虚拟声卡。默认。
- **麦克风（mic）**：抓真实环境说话（自己开口说英语、面对面聊天、
  手机外放等）。走普通输入设备，不走回环。

两种音源共用同一套 VAD 断句逻辑，切换只影响「从哪个设备读」。
设计要点：断句在采集线程内完成，立刻把片段丢给识别线程，延迟最小。
"""
from __future__ import annotations

import queue
import threading
import time
from collections import deque
from dataclasses import dataclass

import numpy as np


@dataclass
class Segment:
    """一段待识别的语音。"""
    audio: np.ndarray      # float32, 16k, mono
    start_ts: float        # 相对启动时刻的秒数
    end_ts: float
    peak: float = 0.0

    @property
    def duration(self) -> float:
        return len(self.audio) / 16000.0


# 音源类型
SOURCE_LOOPBACK = "loopback"   # 系统正在播放的声音
SOURCE_MIC = "mic"             # 真实麦克风（自己说话）
SOURCE_BOTH = "both"           # 系统声音 + 麦克风，混合（默认推荐）


def list_loopback_devices() -> list[str]:
    """列出所有可用于采集系统声音的回环设备名。"""
    try:
        import soundcard as sc
    except Exception:
        return []
    names = []
    try:
        for mic in sc.all_microphones(include_loopback=True):
            if getattr(mic, "isloopback", False):
                names.append(mic.name)
    except Exception:
        pass
    return names


def list_mic_devices() -> list[str]:
    """列出所有真实麦克风（不含回环）。"""
    try:
        import soundcard as sc
    except Exception:
        return []
    names = []
    try:
        for mic in sc.all_microphones(include_loopback=True):
            if not getattr(mic, "isloopback", False):
                names.append(mic.name)
    except Exception:
        pass
    return names


def list_input_devices(source: str = SOURCE_LOOPBACK) -> list[str]:
    """按音源类型列设备。both 时两路都列出来。"""
    if source == SOURCE_MIC:
        return list_mic_devices()
    if source == SOURCE_BOTH:
        return list_loopback_devices() + list_mic_devices()
    return list_loopback_devices()


def _pick(mics: list, keyword: str, what: str):
    """在候选设备里按关键字挑一个；找不到就报清楚可用列表。"""
    keyword = (keyword or "").strip().lower()
    if keyword:
        for m in mics:
            if keyword in m.name.lower():
                return m
        raise RuntimeError(
            f"没找到名称包含「{keyword}」的{what}。可用设备：\n  "
            + ("\n  ".join(m.name for m in mics) if mics else "（无）")
        )
    if not mics:
        raise RuntimeError(f"没有可用的{what}。")
    return mics[0]


def _open_loopback(keyword: str):
    """按关键字打开回环设备；找不到就退回默认扬声器的回环。"""
    import soundcard as sc

    keyword = (keyword or "").strip().lower()
    mics = [m for m in sc.all_microphones(include_loopback=True)
            if getattr(m, "isloopback", False)]

    if keyword:
        for m in mics:
            if keyword in m.name.lower():
                return m
        raise RuntimeError(
            f"没找到名称包含「{keyword}」的回环设备。可用设备：\n  "
            + "\n  ".join(m.name for m in mics)
        )

    # 默认：优先匹配当前默认扬声器
    try:
        spk = sc.default_speaker()
        for m in mics:
            if m.name == spk.name:
                return m
    except Exception:
        pass
    if not mics:
        raise RuntimeError("没有可用的音频回环设备（系统声音采集不可用）。")
    return mics[0]


def _open_mic(keyword: str):
    """打开真实麦克风。

    优先匹配 Windows 的「默认通信设备/默认输入」，其次任意一个可用麦克风。
    注意 soundcard 里麦克风同名项可能出现多次（不同驱动后端），
    取第一个能打开成功的即可，所以这里只负责挑选，打开失败在上层兜底。
    """
    import soundcard as sc

    mics = [m for m in sc.all_microphones(include_loopback=True)
            if not getattr(m, "isloopback", False)]
    if not mics:
        raise RuntimeError("没有可用的麦克风（未检测到录音设备）。")
    return _pick(mics, keyword, "麦克风")


def open_input(keyword: str = "", source: str = SOURCE_LOOPBACK):
    """按音源类型打开采集设备。"""
    if source == SOURCE_MIC:
        return _open_mic(keyword)
    return _open_loopback(keyword)


class AudioCapture(threading.Thread):
    """后台采集系统声音，做 VAD 断句，把语音片段塞进 out_queue。"""

    def __init__(self, cfg, out_queue: "queue.Queue[Segment]",
                 stop_event: threading.Event, on_status=None):
        super().__init__(daemon=True, name="AudioCapture")
        self.cfg = cfg
        self.q = out_queue
        self.stop_event = stop_event
        self.on_status = on_status

        self.sr = cfg.sample_rate
        self.block = cfg.block_frames

        # 由 block 数换算的帧级阈值
        self.block_ms = 1000.0 * self.block / self.sr
        # 麦克风信噪比差、语音中夹着大量弱帧，用回环的 420ms 会频繁误断句
        # （实测一句话被切成 1.09s + 0.83s 两段）。所以麦克风模式用更长的
        # 静音判定，容忍词间停顿。
        # 注意：both 模式也包含麦克风，同样要用这套更宽松的参数，
        # 否则说话时会被频繁切断（原来只判断 == SOURCE_MIC，漏了 both）。
        is_mic = getattr(cfg, "audio_source", SOURCE_LOOPBACK) in (
            SOURCE_MIC, SOURCE_BOTH)
        silence_ms = cfg.vad_silence_ms + (260 if is_mic else 0)
        self.silence_blocks = max(1, int(round(silence_ms / self.block_ms)))
        # 麦克风模式下「最长句」要短一些：口语往往连着说很久，
        # 如果等到 9 秒才强切，字幕会一次涌出一大段、延迟很难看。
        # 6 秒左右既保证不切碎，又能让字幕持续滚动。
        max_sec = min(cfg.max_segment_sec, 6.0) if is_mic else cfg.max_segment_sec
        self.max_blocks = max(1, int(round(max_sec * 1000 / self.block_ms)))
        self.min_samples = int(cfg.min_segment_sec * self.sr)
        self.pre_blocks = max(1, int(round(cfg.pre_roll_ms / self.block_ms)))
        self.post_blocks = max(1, int(round(cfg.post_roll_ms / self.block_ms)))

        # 噪声底估计（滑动分位数）
        self._noise_hist: deque[float] = deque(maxlen=200)
        self._noise_floor = 0.0015

        # 断句状态
        self._prebuf: deque[np.ndarray] = deque(maxlen=self.pre_blocks)
        self._cur: list[np.ndarray] = []
        self._cur_len = 0
        self._voiced_run = 0
        self._silent_run = 0
        self._speaking = False
        self._seg_start_ts = 0.0

        # 统计
        self.level = 0.0
        self.segments = 0
        # 噪声底建立期：刚启动时 _noise_floor 还是初值，阈值不可靠，
        # 麦克风容易被环境噪声误判成语音（实测启动瞬间连出 3 段垃圾）。
        # 前 1.5 秒只用来学习噪声底，不产段。
        self._warmup_until = time.monotonic() + 1.5

    # ---------------- 噪声底与阈值 ----------------
    def _update_noise(self, rms: float):
        """只在「非说话」状态下更新噪声底，避免被语音段自身抬高。"""
        if self._speaking:
            return
        self._noise_hist.append(rms)
        if len(self._noise_hist) >= 20:
            # 取 25 分位数作为噪声底，抗突发噪声
            self._noise_floor = float(np.percentile(np.fromiter(self._noise_hist, dtype=np.float32), 25))
        # 麦克风的底噪常常低于 1e-4（实测 2.3e-4 已算安静环境，
        # 但有些声卡更低），下限压到 1e-5 以免阈值被抬高。
        # both 模式含麦克风，同样要压低下限。
        _src = getattr(self.cfg, "audio_source", SOURCE_LOOPBACK)
        floor = 1.0e-6 if _src in (SOURCE_MIC, SOURCE_BOTH) else 1.0e-4
        self._noise_floor = max(self._noise_floor, floor)

    def _thresholds(self):
        nf = self._noise_floor
        # 阈值必须只用「噪声底 × 倍数」，**不能加固定偏移**。
        #
        # 踩坑记录：早期这里写的是 max(nf*ratio, nf+0.0002)。加了固定偏移后，
        # 一旦麦克风增益放大到几百倍，这个偏移也被同步放大，
        # 导致阈值远高于底噪、说话触发不了；反过来若偏移太小，
        # 底噪放大后又超阈值乱触发。
        #
        # 正确做法：纯倍数。麦克风那一侧已经做了「跨块慢速自适应增益」，
        # 语音和底噪的放大倍数相同，比值不变，所以纯倍数就能准确区分。
        _src = getattr(self.cfg, "audio_source", SOURCE_LOOPBACK)
        if _src in (SOURCE_MIC, SOURCE_BOTH):
            # 麦克风动态范围小，倍数给宽一点（底噪 25 分位 → 语音通常 ≥ 5 倍）
            start = nf * max(3.0, self.cfg.vad_start_ratio)
            end = nf * max(2.0, self.cfg.vad_end_ratio)
            return start, end
        start = max(nf * self.cfg.vad_start_ratio, nf + 0.0016)
        end = max(nf * self.cfg.vad_end_ratio, nf + 0.0010)
        return start, end

    # ---------------- 主循环 ----------------
    def run(self):
        src = getattr(self.cfg, "audio_source", SOURCE_LOOPBACK)
        if src == SOURCE_BOTH:
            self._run_both()
            return

        what = "麦克风" if src == SOURCE_MIC else "系统声音"
        try:
            mic = open_input(self.cfg.device_keyword, src)
        except Exception as e:
            self._status(f"采集设备打开失败：{e}")
            self.stop_event.set()
            return

        self._status(f"正在采集{what}：{mic.name}")
        try:
            with mic.recorder(samplerate=self.sr, channels=1,
                              blocksize=self.block) as rec:
                while not self.stop_event.is_set():
                    data = rec.record(numframes=self.block)
                    if data is None or len(data) == 0:
                        continue
                    mono = data[:, 0].astype(np.float32, copy=False) if data.ndim > 1 else data.astype(np.float32)
                    self._feed(mono)
        except Exception as e:
            self._status(f"采集中断：{e}")
            self.stop_event.set()

    # ---------------- 双路混音（系统声音 + 麦克风） ----------------
    def _run_both(self):
        """同时采集系统声音和麦克风，混合后送入同一个 VAD。

        为什么用「独立读线程 + 队列混合」而不是在一个循环里读两个设备：
        soundcard 的 record() 是阻塞的，两个设备各自有独立的时钟和缓冲，
        串行读会互相拖累（一个设备慢，另一个就丢帧）。分开读、按时间对齐、
        再求和，是最稳妥的做法，也不影响原有单路逻辑。

        混合策略：直接相加后限幅。两边都是语音，重叠时略降总增益避免削波。
        VAD 只需要「有没有人声 + 波形」，不需要高保真，混合足够用。
        """
        loops: dict[str, "queue.Queue[np.ndarray]"] = {
            "sys": queue.Queue(), "mic": queue.Queue()
        }
        opened: dict[str, str] = {}

        def reader(kind: str, keyword: str, source: str):
            try:
                dev = open_input(keyword, source)
            except Exception as e:
                self._status(f"{'麦克风' if source == SOURCE_MIC else '系统声音'}"
                             f"打开失败（仅用另一路）：{e}")
                return
            opened[kind] = dev.name
            try:
                with dev.recorder(samplerate=self.sr, channels=1,
                                  blocksize=self.block) as rec:
                    while not self.stop_event.is_set():
                        d = rec.record(numframes=self.block)
                        if d is None or len(d) == 0:
                            continue
                        m = (d[:, 0].astype(np.float32, copy=False)
                             if d.ndim > 1 else d.astype(np.float32))
                        q = loops[kind]
                        # 只留最新几块，防止某路卡住时无限堆积
                        while q.qsize() > 8:
                            try:
                                q.get_nowait()
                            except queue.Empty:
                                break
                        q.put(m.copy())
            except Exception as e:
                self._status(f"{'麦克风' if source == SOURCE_MIC else '系统声音'}"
                             f"采集中断（仅用另一路）：{e}")

        t_sys = threading.Thread(target=reader, args=("sys", "", SOURCE_LOOPBACK),
                                 daemon=True, name="CaptureSys")
        t_mic = threading.Thread(target=reader, args=("mic", "", SOURCE_MIC),
                                 daemon=True, name="CaptureMic")
        t_sys.start()
        t_mic.start()
        time.sleep(0.4)   # 等设备打开、拿到名字

        if not opened:
            self._status("系统声音和麦克风都打不开，无法采集")
            self.stop_event.set()
            return
        self._status("正在采集 系统声音 + 麦克风：" + " / ".join(opened.values()))

        # 主循环：从两路各取一块，缺一路就用零补齐（不影响另一路工作）
        while not self.stop_event.is_set():
            got = False
            parts: list[np.ndarray] = []
            for kind in ("sys", "mic"):
                try:
                    parts.append(loops[kind].get(timeout=0.12))
                    got = True
                except queue.Empty:
                    parts.append(np.zeros(self.block, dtype=np.float32))
            if not got:
                continue
            a, b = parts
            # 各自先归一化到合适量级再混合：麦克风原始电平比系统声音小很多，
            # 直接相加会让麦克风几乎听不见。
            a = self._norm_for_mix(a, is_mic=False)
            b = self._norm_for_mix(b, is_mic=True)
            mixed = np.clip(a + b, -1.0, 1.0)
            self._feed(mixed)

    def _norm_for_mix(self, x: np.ndarray, is_mic: bool) -> np.ndarray:
        """把一路信号调到适合混音的量级。

        麦克风实测电平比系统声音小 1~3 个数量级。实测这台机器的内置阵列麦
        说话峰值仅 0.000027（几乎等于静音），必须大幅放大才能进 VAD。

        **关键：不能用「每块独立归一」**（早期实现就是这么写的，有严重问题）：
        按块归一 = 每块都拉到固定峰值，那么「只有底噪的块」也会被放大到
        阈值以上，VAD 会不停误触发，产生大量垃圾字幕（实测噪声底被自己
        抬到 0.0031，永远等于阈值，反复触发）。

        正确做法：用**跨块的慢速自适应增益**。持续跟踪该路的近期电平，
        增益只在缓慢变化，这样底噪块和语音块被放大的倍数相同，
        信噪比保持不变，VAD 才能正常区分两者。
        """
        if x is None or len(x) == 0:
            return np.zeros(self.block, dtype=np.float32)
        if not is_mic:
            p = float(np.max(np.abs(x))) + 1e-9
            return np.clip(x * (1.0 if p <= 0.9 else 0.9 / p), -1.0, 1.0)

        # 麦克风：估计近期「说话峰值」的滑动最大值（缓慢本身即抗突发噪声）
        blk_peak = float(np.max(np.abs(x)))
        g0 = getattr(self, "_mic_gain", None)
        if g0 is None:
            # 初值：按第一块估算，并限制在 [1, 500]
            g0 = min(0.35 / max(blk_peak, 1e-9), 500.0)
            self._mic_gain = g0
        # 只在该块明显比历史更响时才调低增益（防削波），
        # 调高则非常缓慢（每秒最多约 1.3 倍），避免把静音段放大成噪声。
        target = min(0.35 / max(blk_peak, 1e-9), 500.0)
        if target < g0:
            self._mic_gain = g0 * 0.7 + target * 0.3      # 快速降，防削波
        else:
            self._mic_gain = g0 * 0.98 + target * 0.02    # 极慢升
        return np.clip(x * self._mic_gain, -1.0, 1.0)

    def _status(self, msg: str):
        if self.on_status:
            try:
                self.on_status(msg)
            except Exception:
                pass

    def _feed(self, block: np.ndarray):
        rms = float(np.sqrt(np.mean(block * block)) + 1e-12)
        peak = float(np.max(np.abs(block)))
        self.level = rms
        self._update_noise(rms)
        start_th, end_th = self._thresholds()

        # 噪声底建立期内只学底噪、不判语音，避免启动瞬间误出垃圾字幕
        if time.monotonic() < self._warmup_until:
            self._prebuf.append(block.copy())
            return

        # 明显削波/极静时直接按静音处理
        voiced = rms >= start_th
        still_voiced = rms >= end_th

        if not self._speaking:
            self._prebuf.append(block.copy())
            if voiced:
                self._voiced_run += 1
                if self._voiced_run >= self.cfg.vad_start_frames:
                    self._speaking = True
                    self._silent_run = 0
                    self._cur = [b for b in self._prebuf]
                    self._cur_len = sum(len(b) for b in self._cur)
                    self._seg_start_ts = time.monotonic() - len(self._prebuf) * self.block / self.sr
                    self._prebuf.clear()
            else:
                self._voiced_run = 0
            return

        # 正在说话
        self._cur.append(block.copy())
        self._cur_len += len(block)
        if still_voiced:
            self._silent_run = 0
        else:
            self._silent_run += 1

        hit_silence = self._silent_run >= self.silence_blocks
        hit_max = self._cur_len >= self.max_blocks * self.block

        if hit_silence or hit_max:
            self._emit(trim_post=hit_silence, peak=peak)

    def _emit(self, trim_post: bool, peak: float = 0.0):
        blocks = self._cur
        if trim_post and len(blocks) > 1:
            # 去掉尾部一段静音，但保留 post_roll 的余量
            drop = max(0, self._silent_run - self.post_blocks)
            if drop:
                blocks = blocks[: max(1, len(blocks) - drop)]
        audio = np.concatenate(blocks) if blocks else np.zeros(0, dtype=np.float32)

        # 重置状态
        self._cur = []
        self._cur_len = 0
        self._speaking = False
        self._voiced_run = 0
        self._silent_run = 0
        self._prebuf.clear()

        if len(audio) < self.min_samples:
            return
        # 归一化音量，改善小音量视频的识别率。
        # 麦克风的原始电平本来就很小（实测阵列麦克风语音峰值仅 0.01），
        # whisper 对这么小的信号识别率明显下降，所以需要更积极地提升；
        # 但上限要控制住，否则削波反而更糟。
        is_mic = getattr(self.cfg, "audio_source",
                         SOURCE_LOOPBACK) == SOURCE_MIC
        if is_mic:
            # 麦克风增益补偿。用「95 分位幅度」而不是「峰值」作为基准：
            # 峰值会被一次咳嗽/爆音顶高，导致整段欠放大；
            # 95 分位反映真实语音强度，更稳。
            #
            # 目标值定 0.28（不是 0.55）：语音峰值通常是 95 分位的 2~4 倍，
            # 目标设太高会让峰值直接削到 1.0，削波失真比欠放大更伤识别
            # （实测目标 0.55 时「正常/大声」两档峰值都顶到 1.00）。
            ref = float(np.percentile(np.abs(audio), 95)) + 1e-9
            if ref < 0.2:
                gain = min(0.28 / ref, 40.0)
                audio = np.clip(audio * gain, -1.0, 1.0)
        else:
            p = float(np.max(np.abs(audio))) + 1e-9
            if p < 0.6 and p > 1e-6:
                audio = np.clip(audio * (0.85 / max(p, 0.02)), -1.0, 1.0)

        end_ts = time.monotonic()
        self.segments += 1
        self.q.put(Segment(audio=audio, start_ts=end_ts - len(audio) / self.sr,
                           end_ts=end_ts, peak=peak))
