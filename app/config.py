"""全局配置。所有可调参数集中在这里，方便用户改。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field

APP_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(APP_DIR)
MODELS_DIR = os.path.join(ROOT_DIR, "models")


@dataclass
class Config:
    # ---------- 模型 ----------
    # 识别模型目录（相对 models/ 或绝对路径）
    # base.en 每段固定开销约 0.75s，适合实时直播；
    # small.en 精度更高但每段固定 2.2s 开销，更适合离线转写长文。
    asr_model: str = "whisper-base-en"
    # 翻译模型目录
    mt_model: str = "opus-mt-en-zh"
    # CPU 线程数；None 表示自动（物理核数）
    cpu_threads: int | None = None
    # 识别精度 int8 / float32
    compute_type: str = "int8"

    # ---------- 音频采集 ----------
    sample_rate: int = 16000
    # 每次从回环设备读取的帧数（512 ≈ 32ms，VAD 定位更准，延迟更低）
    block_frames: int = 512
    # 采集设备名关键字；空字符串表示用默认设备
    device_keyword: str = ""
    # 音源类型：
    #   both     = 系统声音 + 麦克风**同时**采集并混合（默认最省心：
    #              看视频能出字幕，自己说话也能出，不用切换）
    #   loopback = 只听电脑正在播放的声音
    #   mic      = 只听真实麦克风
    audio_source: str = "both"

    # ---------- VAD 断句 ----------
    # 语音起始的能量阈值（相对自适应噪声底的倍数）
    vad_start_ratio: float = 2.6
    # 语音结束的能量阈值倍数（比起始低，形成迟滞，避免抖动）
    vad_end_ratio: float = 1.7
    # 判定说话开始所需的连续有声帧数
    vad_start_frames: int = 3
    # 判定说话结束所需的连续静音毫秒。
    #
    # 这个值直接决定「说话结束 → 断句」的延迟，也决定会不会把两句并成一句。
    # 实测（tools/diag_vad_gap.py）：停顿短于这个值时，VAD 会把**两句话合并**
    # 成一段——真实对话里句间停顿常常只有 150~350ms，所以 420ms 会导致大量
    # 合并，用户感觉「攒了好几句才出字幕」，延迟从 1.5s 恶化到 3~4s。
    #
    # 300ms 是实测最优：能切开 300ms 以上的停顿；再往下降（250）因为
    # block 量化(32ms/块) + 结束阈值迟滞，实际仍要 300ms 才断，只是更容易
    # 把慢语速的一句话切成两半。觉得慢就降，觉得切碎就升到 350。
    vad_silence_ms: int = 300
    # 一句话最长秒数（超时强制切分，防止一直不断句）。
    # 原来 9 秒太长：连续说话时用户要等满 9 秒 + 识别才看到字幕。
    # 5.5 秒左右既不会把正常句子切断，又能保证字幕持续滚动。
    max_segment_sec: float = 5.5
    # 一句话最短秒数（过滤咳嗽等噪声）。
    # 0.65 太严会把「Good.」「Yes.」「No way.」这类正常短句整段丢掉
    # （实测 4.0s 的 "Oh, good night sweetie." 被切后只剩一句 "Good."）。
    # 降到 0.35 能保住日常短句，噪声仍由能量阈值负责过滤。
    min_segment_sec: float = 0.35
    # 切分时在语音前保留的毫秒数，避免吃掉首字
    pre_roll_ms: int = 300
    # 切分时在语音后保留的毫秒数，避免吃掉尾音
    post_roll_ms: int = 200
    # 判定停顿的静音时长：太短会把一句话切成碎片，太长则字幕出得慢
    # 400ms 是现场演讲的折中值；语速快可降到 300，慢可升到 500
    vad_min_sentence_gap_ms: int = 400

    # ---------- 识别 ----------
    # beam size，1 最快，5 更准
    asr_beam_size: int = 1
    # 是否使用温度回退（提高稳定性，略慢）
    asr_temperature_fallback: bool = False
    # 未识别出语音时跳过的置信度阈值
    asr_no_speech_threshold: float = 0.6
    # 传给模型的上下文提示，帮助识别专有名词
    asr_initial_prompt: str = ""

    # ---------- 翻译 ----------
    mt_beam_size: int = 1
    mt_max_tokens: int = 220
    # 翻译时参考的前文句数，用于保持术语一致（0 = 不参考）
    mt_context_sentences: int = 1

    # ---------- 翻译后端选择 ----------
    # "openai" = OpenAI 协议的本地代理（走本机 8096 端口的 chat 代理）
    # "local"  = 本地 opus-mt 模型（离线、零成本，质量一般）
    # "free"   = 免 API Key 的在线接口（MyMemory 等，见 app/free_mt.py）
    mt_backend: str = "openai"

    # ---------- 免 Key 在线翻译（mt_backend="free"） ----------
    # 候选顺序，前一个失败自动换下一个。
    # bilibili 排第一：B站 Index-Translate（35B）译文质量最好、约 0.8s，
    # 且不需要任何 key；mymemory 作为第二兜底。
    free_mt_order: list[str] = field(
        default_factory=lambda: ["bilibili", "mymemory", "lingva", "libre",
                                 "microsoft", "google"])
    # 单个请求超时（秒）。给短一些，失败就换源，别拖住实时链路
    free_mt_timeout: float = 3.0
    # 整句翻译的总预算（秒）：超了就放弃本句、退回原文，避免字幕滞后太久
    free_mt_budget: float = 5.0
    # 某源首次失败后的冷却基数（秒），连续失败按 30→60→120 递增
    free_mt_cooldown: float = 30.0

    # ---------- 远程翻译（OpenAI 协议） ----------
    # 本机代理：http://127.0.0.1:8096/v1（OpenAI 兼容，gemini 系列）
    remote_base_url: str = os.environ.get("REMOTE_MT_BASE_URL",
                                          "http://127.0.0.1:8096/v1")
    # API Key 从环境变量读，**不要把真实密钥写进代码后提交到仓库**。
    # 设置方法（Windows）：
    #   setx REMOTE_MT_API_KEY "你的key"      然后重开命令行窗口
    # 或者直接在这里本机填好，但记得别 git commit 上去。
    remote_api_key: str = os.environ.get("REMOTE_MT_API_KEY", "")
    remote_model: str = os.environ.get("REMOTE_MT_MODEL", "gemini-3.6-flash")
    # 使用流式传输（逐 token 返回，首字延迟更低，长批次更不易超时）
    remote_stream: bool = True
    # 单次请求超时（秒）。流式下这是「整体」上限；非流式是首字节上限
    remote_timeout: float = 60.0
    # 失败重试次数（4xx 除 408/429 外不重试）
    remote_retries: int = 2
    # 采样温度，翻译建议低
    remote_temperature: float = 0.2
    # 最大输出 token，0 = 不传（用服务端默认）
    remote_max_tokens: int = 0

    # ---------- 字幕显示 ----------
    # 中文字号
    font_size_zh: int = 26
    # 英文字号（0 = 不显示英文原文）。默认开启双字幕：英文原文在上、中文译文在下。
    font_size_en: int = 20
    # 字幕窗口宽度占屏幕宽度的比例
    width_ratio: float = 0.62
    # 固定宽度（像素）。>0 时优先于 width_ratio，用于精确控制字幕条宽度
    width_px: int = 0
    # 固定高度（像素）。0 = 按内容自动伸缩；鼠标拖过边缘后会自动记住
    height_px: int = 0
    # 字幕距屏幕底部的距离（像素）
    bottom_margin: int = 90
    # 鼠标靠近边缘多少像素内可以拖拽缩放
    resize_edge_px: int = 10
    # 是否把用户手动拖出来的尺寸记住，下次启动沿用
    remember_window_size: bool = True
    # 背景不透明度 0-1
    bg_opacity: float = 0.72
    # 最多保留的历史行数（滚动显示）
    max_lines: int = 3
    # 一行字幕最多停留秒数，超时淡出
    line_ttl_sec: float = 12.0
    # 两段式上屏：识别一出来就先显示英文，译文到了再原地补中文。
    # 开着体感快很多（英文 1 秒内可见，不用等翻译的 1~4 秒）。
    # 关掉则回到「等译文一起出」的老行为。
    en_first: bool = True
    # 字幕字体
    font_family: str = "Microsoft YaHei UI"

    # ---------- 批量视频转 ASS 字幕 ----------
    # 每批送翻译多少句（本地模型太大反而慢，远程可适当增大）
    batch_translate_size: int = 8
    # 已存在 ass 就跳过（断点续跑）
    skip_existing: bool = True
    # 是否生成双字幕（中文贴顶、英文贴底）；False = 只有中文
    ass_bilingual: bool = True
    # ASS 输出字体与字号（基准 1080p 画面；PlayResY=1080 会按分辨率自动缩放）
    # 相对原始 54/36 放大 2 倍。再大（如 4 倍 216px）会让中英两块占满整屏，
    # 1080p 下只剩 44px 可视画面，视频被完全遮挡，故取 2 倍。
    ass_font: str = ""              # 空 = 用 font_family
    ass_font_size_zh: int = 108
    ass_font_size_en: int = 72
    ass_outline: int = 3
    # 每行最大显示宽度（中文按 2 计）。0 = 按字号自动推算，改了字号不用手动调
    ass_line_width: int = 0
    # 英文行最大显示宽度（半角字符单位）。0 = 按字号自动推算
    ass_line_width_en: int = 0
    # 双字幕纵向排布：中文贴画面顶部、英文贴画面底部（Alignment 8 / 2）
    ass_zh_margin_v: int = 40       # 中文距画面顶部距离
    ass_en_margin_v: int = 50       # 英文距画面底部距离
    # 单条字幕最多折几行。超过就按标点拆成多条，避免一条糊满半个屏幕
    ass_max_lines: int = 2

    # ---------- 大模型校准 ----------
    # 是否启用校准（需先配好 OpenAI 协议端点，本地或远程都行）
    calibrate: bool = True
    # 校准用的端点/模型，留空则复用 remote_* 那套配置
    calibrate_base_url: str = ""
    calibrate_api_key: str = ""
    calibrate_model: str = ""
    calibrate_timeout: float = 90.0
    calibrate_temperature: float = 0.2
    calibrate_max_tokens: int = 0
    calibration_stream: bool = True
    # 每批校准多少条（太多会超上下文，太少没有上下文可参考）
    calibrate_batch_size: int = 20

    # ---------- 其它 ----------
    # 队列积压超过多少段就丢弃旧的，防止延迟越积越大（直播场景很重要）
    max_backlog_segments: int = 4
    # 未完句最多暂存多久（秒），超时强制输出，避免字幕迟迟不出。
    # 原来 2.8s 太长：遇到「And…」「The…」这类被误判的碎片时，用户要干等
    # 近 3 秒才看到完整句。英文中间态虽然已经先显示了（en_first），
    # 但那行会一直是半句、迟迟不补中文，观感很差。1.4s 足够等到下一段并入。
    pending_timeout_sec: float = 1.4
    # 自检模式：模型就绪后多少秒自动退出（0 = 不退出，正常使用）
    selftest_sec: float = 0.0
    # 是否打印详细日志
    verbose: bool = False

    # ---------- 按日期归档 ----------
    # 归档根目录：每条记录会在 <archive_dir>/YYYY-MM-DD/ 下保存
    # （人工可读的 txt + wav + md 文稿）
    # 原始音频 + 英文原文 + 中文译文。设为 None 或空字符串则不归档。
    archive_dir: str | None = os.path.join(ROOT_DIR, "recordings")
    # 结构化记录目录（JSONL 按天 + vocab.json 生词本）。
    # 给「记录浏览窗口」读取用；和上面的 archive_dir 并存：
    # archive 面向人翻文件夹，records 面向窗口检索。
    records_dir: str | None = os.path.join(ROOT_DIR, "records")
    # 是否在悬浮窗右上角显示「记录」按钮
    show_record_btn: bool = True
    # 是否保存原始音频（WAV, 16k mono）
    archive_audio: bool = True
    # 是否保存逐条文本（每条一个 txt）
    archive_lines: bool = True

    # 兼容旧参数：额外的单文件日志（None = 不写）
    transcript_log: str | None = None

    def resolve(self, name: str) -> str:
        """把模型名解析成绝对路径；不存在则原样返回（交给上游报错）。"""
        if os.path.isabs(name):
            return name
        p = os.path.join(MODELS_DIR, name)
        return p if os.path.isdir(p) else name

    @property
    def threads(self) -> int:
        if self.cpu_threads:
            return self.cpu_threads
        # 只用物理核，给播放器和浏览器留出余量
        n = os.cpu_count() or 4
        return max(2, min(6, n // 2))
