# live_translate · 实时英文字幕 + 中文翻译

看英文视频、英文直播、开英文会议时，程序监听**电脑正在播放的声音**，
实时出英文字幕并翻译成中文，以悬浮条盖在画面上。

**英文字幕约 1 秒出现**，中文随后原地补上——不用等整句译文。

```
┌──────────────────────────────────────────────────┐
│  So this is basically how the whole system works.│  ← 英文先出（约 1.0s）
│  所以，这基本上就是整个系统的运作方式。            │  ← 中文后补（+0.3~2s）
└──────────────────────────────────────────────────┘
```

支持 Windows，纯本地运行（识别在本机，不联网也能出英文字幕）。

---

## 功能

- **双字幕悬浮窗**：英文原文在上、中文译文在下，可拖拽、调字号、鼠标穿透
- **英文先上屏**：识别一完成就显示，中文补进来时**英文位置不跳动**
- **三种翻译后端**：本地模型 / OpenAI 协议大模型 / 免 Key 在线接口
- **两种音源，默认同时采集**：系统声音 + 麦克风，看视频和说话都能出字幕
- **批量生成字幕**：把视频文件转成 `.ass` 字幕，适合整季剧集
- **自动归档**：按日期保存英文原文、中文译文和对应音频片段

---

## 快速开始

### 1. 环境要求

- Windows 10 / 11
- Python 3.10 ~ 3.12
- 约 2GB 磁盘（模型权重）

### 2. 安装

```bash
git clone https://github.com/lizhisunshine1/live_translate.git
cd live_translate

# 建议用虚拟环境
python -m venv venv
venv\Scripts\activate

pip install -r requirements.txt
```

> 只打算用免 Key 在线翻译的话，torch 和 transformers 可以不装，
> 具体见 `requirements.txt` 里的注释。

### 3. 下载模型

模型权重不在仓库里（太大），需要单独下载：

```bash
python tools/download_models.py
```

会把 `whisper-base-en`（识别）和 `opus-mt-en-zh`（翻译）下载到 `models/`。

### 4. 启动

```bat
启动字幕.bat
```

或者：

```bash
python main.py
```

启动后屏幕下方出现字幕条，等模型加载完成，然后**播放任意英文视频**即可。

---

## 两种用法

| | 实时悬浮字幕 | 批量生成字幕 |
|---|---|---|
| **做什么** | 屏幕上飘字幕，边看边翻 | 视频转成 `.ass` 文件 |
| **启动** | `启动字幕.bat` | `python main.py --batch 视频.mp4` |
| **默认翻译** | 本地模型（稳定、低延迟） | 大模型（质量优先） |
| **适合** | 直播、网课、会议 | 下载好的视频、整季剧集 |

批量用法示例：

```bash
# 单个文件
python main.py --batch video.mp4

# 整个目录
python main.py --batch "D:\videos"

# 递归子目录
python main.py --batch "D:\videos" --recursive
```

---

## 常用命令

```bat
启动字幕.bat                        默认：双字幕，本地翻译模型
启动字幕.bat --mt free              免 Key 在线翻译（启动只要 3 秒）
启动字幕.bat --no-en                只显示中文
启动字幕.bat --font 32              中文字号 32
启动字幕.bat --lines 2              只显示 2 行
启动字幕.bat --source mic           只听麦克风（默认是系统声音+麦克风）
启动字幕.bat --source loopback      只听电脑播放的声音
启动字幕.bat --list-devices         查看可用设备
```

### 三种翻译后端怎么选

| 后端 | 命令 | 需要什么 | 单句耗时 | 质量 |
|---|---|---|---|---|
| 本地模型 | `--mt local`（默认） | 无，离线可用 | 0.14–0.45s | 一般 |
| 大模型 | `--mt openai` | API 端点 + Key | 1–4s | 最好 |
| 免 Key | `--mt free` | **什么都不用配** | 1–4s | 中上 |

**推荐**：先试 `--mt free`，不用配任何东西、启动快、质量比本地好。
内部按顺序降级：**B站 Index-Translate（35B，质量最好、约 0.6s）→ MyMemory → 其他**，
某个源挂了自动换下一个，网络全挂时退回英文原文。

配大模型见 [`docs/详细说明.md`](docs/详细说明.md#翻译后端本地--大模型--免-key-在线)。

---

## 启动很慢是正常的

本地翻译模型要加载 **20~40 秒**，因为 `torch` + `transformers` 首次导入开销大。
界面会显示「翻译模型加载中… 已等 N 秒」，**数字在涨就说明没死**。

| 后端 | 启动耗时 |
|---|---|
| 本地模型 | 20~55 秒 |
| 免 Key（`--mt free`） | **约 3 秒** |

嫌慢就直接用 `--mt free`。

---

## 常见问题

**没字幕？** 九成是没收到声音。

```bat
python tools/diagnose.py          检查系统声音
python tools/diagnose.py both     同时检查两路
```

它会显示实际电平，直接告诉你声音有没有进来。

**麦克风说话没反应？** 默认已同时采集两路。检查 Windows「隐私 → 麦克风」
是否允许桌面应用访问；内置麦克风增益低时，在「声音 → 输入」调高音量。

**延迟感觉有 2~3 秒？** 多半是 VAD 把几句话合并了。调整 `app/config.py` 的
`vad_silence_ms`（默认 300，越小切得越快越碎）。

更多问题见 [`docs/详细说明.md`](docs/详细说明.md)。

---

## 项目结构

```
live_translate/
├── main.py                入口（参数解析 + GUI 启动）
├── app/
│   ├── pipeline.py        主流程：采集 → 识别 → 翻译 → 上屏
│   ├── audio_capture.py   音频采集（系统回环 / 麦克风 / 双路混音）+ VAD
│   ├── transcriber.py     whisper 识别 + opus-mt 翻译
│   ├── free_mt.py         免 Key 在线翻译（多源降级）
│   ├── remote_mt.py       OpenAI 协议翻译
│   ├── overlay.py         悬浮字幕窗口
│   ├── archive.py         按日期归档
│   └── batch_subs.py      批量视频转字幕
├── tools/                 诊断与测试脚本
├── docs/详细说明.md        完整手册
└── requirements.txt
```

---

## 技术要点

- **识别**：`faster-whisper`（whisper-base-en，int8 量化），单句约 700ms
- **断句**：能量 VAD，自适应噪声底，静音 300ms 判定句子结束
- **延迟构成**：VAD 300ms + 识别 700ms ≈ **1.0 秒**
- **翻译**：opus-mt-en-zh（本地）/ OpenAI 协议 / B站 Index-Translate + MyMemory（免 Key）

详细设计取舍见 [`docs/详细说明.md`](docs/详细说明.md)。

---

## 已知限制

- 目前仅支持 **Windows**（依赖 WASAPI 回环采集）
- 识别模型针对**英语**优化，其他语言效果未验证
- 免 Key 翻译依赖公开接口，可能随时失效或限流
- 麦克风增益普遍偏低，内置阵列麦可能需要手动调高输入音量

---

## 许可证

MIT
