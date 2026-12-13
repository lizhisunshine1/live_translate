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

## 🪟 平台说明：本版本仅支持 Windows

**只支持 Windows 10 / 11（64 位），不支持 macOS 和 Linux。**

这不是「还没适配」，而是核心能力本身就绑死在 Windows 上：

| 功能 | 依赖的 Windows 能力 | 换平台需要做什么 |
|---|---|---|
| 抓「电脑正在播放的声音」 | WASAPI 回环采集（`soundcard`） | macOS 装 BlackHole 虚拟声卡，Linux 配 PulseAudio monitor，且要改采集代码 |
| 词典发音 | Windows 自带 SAPI 语音（Zira） | 换成 `say` / `espeak` 并重写发音模块 |
| 悬浮字幕字体 | `Microsoft YaHei UI` | 换字体或做字体回退链 |

程序纯本地运行，识别在本机完成，**不联网也能出英文字幕**（翻译可选离线或在线）。

---

## 功能

- **双字幕悬浮窗**：英文原文在上、中文译文在下，可拖拽、调字号、鼠标穿透
- **英文先上屏**：识别一完成就显示，中文补进来时**英文位置不跳动**
- **三种翻译后端**：本地模型 / OpenAI 协议大模型 / 免 Key 在线接口
- **两种音源，默认同时采集**：系统声音 + 麦克风，看视频和说话都能出字幕
- **记录窗口**：一键翻看所有语音/英文/中文，点词查词典、标记生词
- **生词本 + 遗忘曲线复习**：标记的生词自动按 SM-2 算法排期复习
- **离线词典**：音标、释义、发音，全部不联网
- **批量生成字幕**：把视频文件转成 `.ass` 字幕，适合整季剧集
- **自动归档**：按日期保存英文原文、中文译文和对应音频片段

---

## 记录窗口

**点击悬浮窗右上角的小圆按钮**（三条横线的图标）打开。

```
┌─────────────────────────────────────────────────────┐
│ [本次记录] 历史 [2026-11-21 ▼]      [开始复习] [生词本] │
├──────────────────────────┬──────────────────────────┤
│ 12:03:11                 │ anxious                  │
│ I'm a little bit nervous │ /ˈæŋkʃəs/  adj.          │
│ 我有点紧张。              │ 焦虑的；担心的            │
│                          │ [🔊 发音] [标记生词]      │
│ 12:03:14                 │                          │
│ And look how cute I am!  │ 语境：                    │
│ 而且你看我多可爱呀！      │ First sentence here.     │
│                          │ I'm a little bit nervous.│ ← 目标句
│                          │ And look how cute I am!  │
└──────────────────────────┴──────────────────────────┘
```

### 能做什么

**1. 浏览记录**：左侧按时间列出所有语音、英文原文、中文译文。
顶部可切换「本次记录」和「历史某天」。

**2. 点词查词典**：英文里**每个词都可以点**。点一下右侧就显示
音标、词性、中文释义，并可直接点「🔊 发音」听读音。

**3. 标记生词**：选中词后点「标记生词」，它就进生词本。

**4. 语境自动保存**：标记时会自动记录该词所在的句子，
**以及前后各两句**（共 5 句），方便以后按句意理解。

**5. 复习计划**：生词按 **SM-2 间隔重复算法**（Anki 早期用的那套）排期：

```
第 1 次复习 → 1 天后
第 2 次      → 6 天后
第 3 次      → 15 天后
第 4 次      → 37 天后
...
```

答「忘了」就重置到 10 分钟后再来，答「很熟」间隔增长更快。
点「开始复习」进入卡片模式，先看词回想意思，再揭晓答案并评分。

### 数据存在哪

```
records/
    2026-11-21.jsonl    当天的全部记录，一行一条 JSON
    vocab.json          生词本（含语境、复习进度）
```

都是纯文本，可以直接用记事本打开看。`jsonl` 一行一条，
崩了也只影响最后一行，不会丢整天的数据。

---

## 离线词典

内置 `data/dict_core.json`（338 个影视高频词），带音标和中文释义。
**完全离线**，发音用 Windows 自带的英文语音（Zira）。

查不到的词会：
- 自动尝试词形变化（`running` → `run`、`studies` → `study`）
- 仍查不到时给一个**近似音标**并标注，不会显示空白

**想扩充词库**：把 ECDICT 风格的 csv 放到 `data/stardict.csv`
（列：`word, phonetic, translation`），启动时自动加载，不用改代码。
也可以直接编辑 `data/dict_user.json`：

```json
{
  "serendipity": {"phonetic": "ˌserənˈdɪpəti", "defs": ["意外发现珍奇事物的能力"], "pos": "n."}
}
```

---

## 悬浮窗操作

### 调整大小

把鼠标移到窗口**边缘或四角**，光标会变成缩放箭头，拖动即可改长宽。
八个方向都支持。

### 移动位置

在窗口**中间区域**按住拖动，可以放到屏幕任意位置（上下左右都行）。

**窗口贴到屏幕边缘后**，那条边的缩放热区可能点不到了，这时：

- 按住 **Alt 键** 再拖动 → 强制变成移动模式，先把窗口挪开
- 或者从其他方向缩放

> 高度变化时窗口**底边固定、向上生长**，所以放在屏幕底部不会溢出。

---

## 自动归档

除了记录窗口用的 `records/`，还有一套面向「人翻文件夹」的归档：

```
recordings/
    2026-11-21/
        000001_120311.wav    该段音频
        000001_120311.txt    该段的英文 + 中文
        transcript.txt       当天全部记录（追加）
        2026-11-21.md        整理成可读文稿
```

两套并存，互不影响：`records/` 给窗口检索，`recordings/` 给人翻阅和听音频。


---

## 快速开始

### 1. 环境要求

**操作系统：仅 Windows 10 / 11（64 位）** —— macOS / Linux 无法直接运行，原因见文首说明。

- Windows 10 / 11（64 位）
- Python 3.10 ~ 3.12（开发环境 3.11.8）
- 磁盘约 3 GB（依赖 ~2.5GB + 模型 ~440MB），若只装 CPU 版 torch 会省下约 2GB
- 若要用「批量生成字幕」，另需 `ffmpeg`（需在 PATH 里）

> **确认你的系统位数**：`设置 → 系统 → 关于 → 系统类型`，需为「64 位操作系统」。
> 32 位 Windows 装不上 `torch`，本地翻译模型会不可用。

### 2. 安装（含安装位置说明）

#### 2.1 要装哪些东西

| 类别 | 内容 | 必需？ | 装到哪 |
|---|---|---|---|
| Python 解释器 | Python 3.10~3.12 64 位 | **必需** | `C:\Program Files\Python311\`（官方安装包默认） |
| Python 依赖包 | `requirements.txt` 里的库 | **必需** | **虚拟环境**或用户目录，见 2.2 |
| 识别模型 | `whisper-base-en`（141MB） | **必需** | `<项目目录>\models\whisper-base-en\` |
| 翻译模型 | `opus-mt-en-zh`（301MB） | 用本地翻译时必需 | `<项目目录>\models\opus-mt-en-zh\` |
| ffmpeg | 视频转字幕时才用 | 可选 | 任意 PATH 目录，如 `C:\ffmpeg\bin\` |

> **模型不走 pip**，`pip install` 装不到它们，必须用 `tools/download_models.py`
> 下载到项目的 `models\` 目录。这些文件也不在 git 仓库里（太大）。

#### 2.2 依赖装在哪里（重点）

**强烈建议装进项目自己的虚拟环境**，不要装进系统 Python：

```bash
git clone https://github.com/lizhisunshine1/live_translate.git
cd live_translate

python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
```

装完后的实际位置：

```
<项目目录>\venv\Scripts\python.exe              解释器
<项目目录>\venv\Lib\site-packages\              依赖都在这
```

启动脚本会**自动优先使用**项目里的 `venv\Scripts\python.exe`，不用手动 activate。

**⚠️ 不建虚拟环境会发生什么**

`pip install` 会装到**当前用户目录**，不是 Python 安装目录：

```
C:\Users\<用户名>\AppData\Roaming\Python\Python311\site-packages\
```

而这两个目录在 Python 的搜索顺序里，**用户目录排在 Python 安装目录之前**。
后果是：同一台机器上别的项目装的同名包，会把这里的包盖掉。

> 本项目真实踩过这个坑：`tokenizers` 被其他项目装成 0.23.3，
> 与 `transformers 4.44` 要求的 `<0.20` 冲突，程序启动即崩，
> 界面看起来却像「一直卡在加载模型」。详见文末「常见问题」。

**查看依赖当前装在哪：**

```bash
python -m pip show faster-whisper     # 看 Location 那一行
```

#### 2.3 只装 CPU 版 torch（省 2GB）

默认 `pip install torch` 会拉 CUDA 版本，约 2.5GB，本项目的 CPU 推理完全用不上：

```bash
pip install torch --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements.txt
```

#### 2.4 不想装 torch / transformers 的最简用法

只用免 Key 在线翻译，可以跳过这两个大包，只要前三个依赖：

```bash
pip install numpy soundcard faster-whisper
python main.py --mt free
```

启动只要 3 秒，不用下 300MB 翻译模型。

### 3. 下载模型

模型权重不在仓库里（太大），需要单独下载到 `<项目目录>\models\`：

```bash
python tools/download_models.py
```

下载后的目录结构：

```
<项目目录>\models\
├── whisper-base-en\      141MB  识别模型（必需）
├── opus-mt-en-zh\        301MB  翻译模型（--mt local 必需）
└── whisper-small-en\     464MB  更准的识别模型（可选）
```

> 下载脚本会校验文件大小，中断后重跑会跳过已完成的部分。
> 也可以手动从 HuggingFace 下载 `Systran/faster-whisper-base.en` 和
> `Helsinki-NLP/opus-mt-en-zh`，按上面的目录名放进去。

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

### 音源怎么切换（只听系统声音 / 只听麦克风 / 混听）

程序支持三种音源，**默认是混听**（两路同时采，看视频和说话都能出字幕）。

**最简单：双击 `切换音源.bat`**，按菜单选一下就行，不用记参数。

或者用命令行参数：

| 想要什么 | 命令 | 效果 |
|---|---|---|
| 混听（默认） | `启动字幕.bat` 或加 `--source both` | 系统声音 + 麦克风同时采，两路混在一起 |
| 只听系统声音 | `启动字幕.bat --source loopback` | 只采集电脑在播放的声音，自己说话不出字幕 |
| 只听麦克风 | `启动字幕.bat --source mic` | 只采集麦克风，电脑播放的声音不出字幕 |

```bat
切换音源.bat                        双击选菜单（推荐）
启动字幕.bat --source loopback      只听电脑播放的声音
启动字幕.bat --source mic           只听麦克风
```

**关键点：双击 .bat 是没法带参数的。** 所以想切换只有两条路——要么双击
`切换音源.bat` 用菜单，要么右键 `启动字幕.bat` → 编辑，在 `main.py` 后面
手动加 `--source xxx`。前者省事，建议用前者。

三种模式都会在字幕条上显示当前监听的是什么，例如
「模型就绪，开始监听系统声音 + 麦克风」，看一眼就知道选对了没有。

> **为什么默认是混听**：只听系统声音时，你对着麦克风说话是完全采集不到的
> （电脑没在播放任何东西），会看到「没收到声音」的提示。混听一个默认值
> 就把看视频、开会、练口语全覆盖了，不用来回切。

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

**卡在「正在加载模型」不动？** 先看命令行窗口有没有报错。最常见的两种原因：

1. **依赖版本冲突**（真实踩过）：`tokenizers` 被其他项目装成了 0.23.3，
   而本项目用的 `transformers 4.44.2` 要求 `tokenizers >=0.19,<0.20`。
   两个包混装后 `import tokenizers` 直接抛 `AttributeError`，程序启动即失败。

   检查：
   ```bash
   python -m pip show tokenizers transformers
   python -m pip check          # 列出所有冲突
   ```

   修复（用虚拟环境是最彻底的解法，见 [2.2 依赖装在哪里](#22-依赖装在哪里重点)）：
   ```bash
   python -m pip uninstall -y tokenizers
   python -m pip install "tokenizers==0.19.1" "transformers>=4.30,<5"
   ```

2. **依赖装在了两个不同目录**，加载到了旧版本。用 `pip show <包名>` 看
   `Location` 是否统一在同一个 `site-packages` 下。

除了中文提示，程序还会把完整报错堆栈写到项目根目录的 **`启动错误.log`**，
排查时直接看这个文件。

更多问题见 [`docs/详细说明.md`](docs/详细说明.md)。

---

## 项目结构

```
live_translate/
├── main.py                入口（参数解析 + GUI 启动）
├── app/
│   ├── pipeline.py        主流程：采集 → 识别 → 翻译 → 上屏 → 记录
│   ├── audio_capture.py   音频采集（系统回环 / 麦克风 / 双路混音）+ VAD
│   ├── transcriber.py     whisper 识别 + opus-mt 翻译
│   ├── free_mt.py         免 Key 在线翻译（B站 / MyMemory 多源降级）
│   ├── remote_mt.py       OpenAI 协议翻译
│   ├── overlay.py         悬浮字幕窗口（含记录按钮、缩放拖动）
│   ├── records.py         结构化记录存储 + 生词本
│   ├── records_ui.py      记录浏览窗口 + 复习对话框
│   ├── review.py          SM-2 间隔重复算法
│   ├── dict.py            离线词典（查词、词形还原、发音）
│   ├── archive.py         按日期归档（txt + wav + md）
│   └── batch_subs.py      批量视频转字幕
├── data/
│   ├── dict_core.json     内置词典（338 词）
│   └── dict_user.json     用户自定义词条（可选）
├── records/               运行后生成：记录 + 生词本
├── tools/                 诊断、测试、词典生成脚本
├── docs/详细说明.md        完整手册
└── requirements.txt
```

---

## 技术要点

- **识别**：`faster-whisper`（whisper-base-en，int8 量化），单句约 700ms
- **断句**：能量 VAD，自适应噪声底，静音 300ms 判定句子结束
- **延迟构成**：VAD 300ms + 识别 700ms ≈ **1.0 秒**
- **翻译**：opus-mt-en-zh（本地）/ OpenAI 协议 / B站 Index-Translate（免 Key）
- **复习算法**：SM-2（SuperMemo 2），间隔 1→6→15→37→93 天
- **词典**：内置 JSON，离线；发音用 Windows SAPI（Zira）

详细设计取舍见 [`docs/详细说明.md`](docs/详细说明.md)。

---

## 已知限制

- **仅支持 Windows 10 / 11（64 位）**，这是硬限制，不是配置问题。
  核心依赖 WASAPI 回环采集，macOS/Linux 上 `soundcard` 拿不到系统声音；
  `pywin32`（词典发音）、`Microsoft YaHei UI` 字体也均为 Windows 专属。
- 识别模型针对**英语**优化，其他语言效果未验证
- 免 Key 翻译依赖公开接口，可能随时失效或限流
- 麦克风增益普遍偏低，内置阵列麦可能需要手动调高输入音量

---

## 许可证

MIT
