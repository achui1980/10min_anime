# tenmin 使用手册（桌面端 GUI + 命令行 CLI）

`tenmin`（10 分钟看番剧）把番剧视频与字幕（外挂 SRT、视频内嵌软字幕、画面硬字幕 OCR 或生肉语音转写）自动加工为**分幕解说对照表 + 纯配音文稿 + TTS 配音 + 混音压低原声并烧录硬字幕的成片 MP4**。

本手册覆盖 **桌面端图形界面（`tenmin-gui`）** 与 **命令行工具（`tenmin`）** 的环境安装、双端完整工作流、OP/ED 智能检测、下集预告剔除与 C 段保护、固定台标硬剔除（`exclude_ranges`）、缓存与人工精修闭环，以及常见问题排查。

> **相关文档导航**
> - 仓库首页与设计背景：[README.md](../README.md)
> - 全量配置模板（含逐项默认值与中文注释）：[project.example.yaml](../project.example.yaml)
> - 配置字段参考说明：[docs/config-reference.md](config-reference.md)
> - 成片内容粗筛与遮罩打码细则：[docs/mask-annotation.md](mask-annotation.md)

---

## 目录

1. [环境准备与安装](#1-环境准备与安装)
2. [5 分钟快速上手（GUI 与 CLI 双路径）](#2-5-分钟快速上手gui-与-cli-双路径)
3. [片源字幕的四条获取路径](#3-片源字幕的四条获取路径)
4. [桌面端工作台（GUI）完整指南](#4-桌面端工作台gui完整指南)
5. [命令行（CLI）完整指南](#5-命令行cli完整指南)
6. [OP/ED、下集预告、C 段保留与台标剔除配置](#6-oped下集预告c-段保留与台标剔除配置)
7. [产物目录、缓存机制与人工精修工作流](#7-产物目录缓存机制与人工精修工作流)
8. [常见问题排查（FAQ）](#8-常见问题排查faq)

---

## 1. 环境准备与安装

### 1.1 系统前置条件

- **Python**：`>= 3.12`
- **包管理器**：[uv](https://docs.astral.sh/uv/)
- **FFmpeg / FFprobe**：系统 `PATH` 中需包含 `ffmpeg` 与 `ffprobe`，且 **`ffmpeg` 必须编译了 `libass`**（烧录 ASS 字幕必需）。
  ```bash
  # 验证 libass 滤镜是否可用（输出中应包含 subtitles / ass）
  ffmpeg -filters 2>/dev/null | grep subtitles
  ```
  > macOS 若默认 Homebrew `ffmpeg` 未带 `libass`，可通过 `brew tap homebrew-ffmpeg/ffmpeg && brew install homebrew-ffmpeg/ffmpeg/ffmpeg` 安装完整版，或在 `project.yaml` 的 `render.ffmpeg_path` 中填写带 `libass` 的可执行文件绝对路径。

### 1.2 安装核心环境与按需组件（Extras）

桌面端 GUI 依赖（`PySide6` 与 `PySide6-Fluent-Widgets`）已包含在主依赖中，`uv sync --locked` 后即可直接使用 `tenmin` 与 `tenmin-gui`。体积较大或平台专属的识别/检查引擎通过 `--extra` 按需叠加安装，**且通过 `uv run` 启动时也需带上对应的 `--extra`**：

| Extra 名称 | 平台要求 | 用途说明 |
|---|---|---|
| `ocr` | 仅 macOS | Apple Vision 画面硬字幕识别 |
| `rapidocr` | 跨平台（配合 `ocr` 用） | `vision_rapid` 双引擎复识别（Vision 定时间轴后用 RapidOCR CPU 重认文字，改善繁中形近字） |
| `asr` | Apple Silicon macOS | `mlx-whisper` 日语生肉语音转写（首次运行自动下载约 1.6GB 模型） |
| `content-check` | 跨平台 | 成片图片评级本地粗筛（ONNX Runtime + Pillow + HuggingFace Hub） |

常用安装命令：

```bash
# 基础安装（含 CLI + 桌面端 GUI，适合已有外挂 SRT 或内嵌软字幕的片源）
uv sync --locked

# macOS 硬字幕片源常用组合（Vision + RapidOCR 复识别）
uv sync --locked --extra ocr --extra rapidocr

# 一次性装齐全部可选能力（Apple Silicon Mac）
uv sync --locked --all-extras
```

### 1.3 配置 `.env` 密钥

在仓库根目录创建 `.env` 文件（程序默认模型为 `minimax` / `MiniMax-M3`）：

```ini
# 按你选用的 llm.provider 配置对应的一项即可：
TENMIN_MINIMAX_API_KEY=your-minimax-key
TENMIN_GEMINI_API_KEY=your-gemini-key
TENMIN_OPENAI_COMPATIBLE_API_KEY=your-openai-compatible-key
```
> 若启用了独立事实审稿员（`llm.factual_reviewer`），它会按审稿员所选 `provider` 自动复用上面对应的 `TENMIN_*_API_KEY`，无需额外配置第二套环境变量。

> **公司网络代理（Zscaler 等 SSL MITM）提示**：若 `voice` 阶段 `edge-tts` 报 SSL 证书校验错误，可将公司根证书追加进虚拟环境的 `certifi` 证书链，并在 `project.yaml` 的 `render.tts_proxy` 中配置代理地址：
> ```bash
> cat /path/to/zscaler_ca_bundle.pem >> .venv/lib/python3.*/site-packages/certifi/cacert.pem
> ```

---

## 2. 5 分钟快速上手（GUI 与 CLI 双路径）

一部番对应一个项目目录（`work/<slug>/project.yaml`），同一项目可登记多集。完整制作流水线共 10 个阶段：

```text
ingest（对白提取）→ translate（翻译）→ signals（高能信号）→ script（LLM 解说稿）
  → docgen（文稿导出）→ voice（TTS 配音）→ timeline（时间轴重算）
  → audio（压低原声混音）→ render（剪辑烧字幕出片）→ check（可选成片粗筛）
```

### 路径 A：使用桌面端 GUI

1. 在仓库根目录启动桌面工作台（会自动扫描当前目录下的 `work/`）：
   ```bash
   # 普通外挂/内嵌软字幕项目：
   uv run tenmin-gui

   # 若项目使用硬字幕 OCR（默认 vision 引擎只需 --extra ocr；若在 project.yaml 配了 ocr.engine: vision_rapid 再加 --extra rapidocr）：
   uv run --extra ocr --extra rapidocr tenmin-gui
   ```
2. 点击左侧「番剧」栏底部的 **「新建项目」**，填写 `项目 slug`（如 `fx`，小写字母/数字/连字符/下划线）、`番剧名称`（如 `FX战士久留美`）以及模型与配音，点击 **「确认」**。
3. 若片源是**画面烧录硬字幕**且没有外挂 SRT，点击右上角 **「项目设置」**，勾选 **「片源为硬字幕」**，点击 **「保存项目设置」**（默认使用 `vision` 引擎；若需启用双引擎复识别，可在 `project.yaml` 中将 `ocr.engine` 改为 `vision_rapid`）。
4. 切回 **「制作与剧集」** 页，在「单集一键制作」卡片点击 **「选择视频…」** 选中视频、确认集数，点击 **「开始制作」** 即可自动完成登记与全流程出片。
5. 制作完成后，在下方的剧集卡片上直接点 **「打开成片」** 观看成片，或点 **「字幕」 / 「旁白」 / 「解说稿」 / 「报告」** 查看对应产物。

### 路径 B：使用命令行 CLI

```bash
# 1. 初始化项目配置 work/fx/project.yaml
uv run tenmin init fx
# （按需编辑 work/fx/project.yaml 修改 show 剧名、模型或开启 ocr.enabled: true）

# 2a. 扫描文件夹批量导入并逐集运行（推荐：2 集及以上会自动跨集音频对齐锁定 OP/ED）
uv run tenmin import fx /path/to/videos

# 2b. 或者登记单集并直接开跑
uv run tenmin run fx --episode 1 --video /path/to/E01.mp4 --srt /path/to/E01.srt
```

---

## 3. 片源字幕的四条获取路径

在 `ingest` 阶段，每一集按以下固定优先级决定对白来源（遇到错误会明确提示，**不静默降级**以免悄悄损失质量）：

1. **手传外挂 SRT**（最高优先）：登记时指定了 `--srt`（或 `episodes[].srt` 非空）。直接解析并按 `locale.convert_traditional` 繁转简；`translate` 阶段自动跳过。
2. **视频内嵌软字幕轨**：未传外挂 SRT，但视频容器内含字幕流。每次 `ingest` 自动抽取为 `srt/E{NN}.embedded.srt`；`translate` 阶段跳过。
   > **注意**：Blu-ray PGS / DVD VobSub 等**位图字幕轨**无法由 FFmpeg 直接转成文本 SRT，程序会报错提示，**不会自动退回语音听写或画面 OCR**。请先将位图字幕转成 `.srt` 后通过 `--srt` 传入，或剔除容器内位图字幕流后走画面 OCR。
3. **画面硬字幕 OCR**（需开启项目级 `ocr.enabled: true` 或单集 `hardsub: true`）：未传外挂 SRT 且无内嵌字幕流时，使用 Apple Vision（及可选 `vision_rapid` 复识别）识别画面底部居中硬字幕，缓存为 `srt/E{NN}.ocr.srt`；可选开启 `ocr.ai_correct: true` 做整集 LLM 错字校对。`translate` 阶段走免 LLM 直通输出，不消耗翻译额度。
4. **日语生肉语音转写 ASR**（兜底）：既无外挂/内嵌字幕，也未声明硬字幕时，调用 `mlx-whisper` 转写生成 `srt/E{NN}.asr.srt`；随后在 `translate` 阶段调用 LLM 逐条译成简中（产出 `out/E{NN}.zh.srt`）并维护跨集专有名词表 `zh/glossary.json`。

---

## 4. 桌面端工作台（GUI）完整指南

### 4.1 窗口结构总览

`tenmin-gui` 采用左右分栏工作台布局（默认读取当前工作目录下的 `work/`）：

- **左侧栏（`番剧`）**：
  - 展示 `work/` 下发现的全部番剧项目（显示 `show` 剧名与 `slug`）；若某个项目的 `project.yaml` 存在语法/字段拼写错误，会在栏底红字指出具体原因。
  - 底部按钮：**「新建项目」**（弹窗配置新番元数据并生成 `project.yaml`）、**「移至废纸篓」**（将所选项目移入系统废纸篓，不误删外部目录的源视频）。
- **右侧主工作区**：
  - 顶部显示当前番剧标题与快捷按钮 **「项目设置」**，下方为三页导航切换：**「制作与剧集」** | **「项目设置」** | **「运行日志」**。

### 4.2 「制作与剧集」页：三种操作姿势的区别

本页左右拆分为**制作操作区**与右侧**实时任务状态栏**（展示当前集号、10 阶段运行状态、OCR 实时抽帧画面预览及完整日志跳转）。左侧提供三种使用入口，适用场景各不相同：

| 界面入口 | 具体操作 | 行为说明（是否立即开跑） |
|---|---|---|
| **①「单集一键制作」卡片** | 点 **「选择视频…」** → 确认 `集数（请确认）` → 可选勾选 `强制重跑` → 点 **「开始制作」** | **自动登记视频并立即运行该集完整流水线**（适合单集开荒或周更追番；若需配对特定外挂 SRT，请先用下方「添加剧集」） |
| **②「剧集管理」→「添加剧集」** | 弹窗填写 `集数`、`视频` 与可选的 `字幕（可选）` → 点 **「确认」** | **仅保存单集登记到 `project.yaml`，不自动开跑** |
| **③「剧集管理」→「导入目录」** | 选择存放多集视频（及同名/同目录语言后缀字幕）的文件夹 → 后台计算集号、OP/ED 与下集预告 → 在弹出的 **「确认导入」** 预览框点 `Yes` | **批量写入剧集登记与音频指纹缓存，不自动开跑**（点 `No` 取消则零文件写入） |

- **剧集卡片（`EpisodeCard`）**：每集一张卡片，展示来源状态、最近运行结论与错误摘要，并提供 5 个一键打开按钮：**「打开成片」**、**「字幕」**、**「旁白」**、**「解说稿」**、**「报告」**（产物生成后对应按钮自动点亮）。
- **「高级：分阶段运行」**：点击展开后，选择已登记的 `集数` 并勾选要执行的阶段（例如导入目录后选某集全勾运行，或手改剧本后只勾选 `生成文档` ~ `渲染成片`），可配合 `强制重跑` 点击 **「运行所选步骤」** 执行。
- **批量连续跑完整季**：在 GUI 用「导入目录」登记好全部剧集后，若希望一口气后台跑完全部已登记剧集，可在终端运行 `uv run tenmin run <slug>`（启用了硬字幕 OCR / ASR / 内容检查时带上对应的 `--extra`，如 `uv run --extra ocr tenmin run <slug>`）。

### 4.3 「项目设置」与「运行日志」页

- **「项目设置」页**：提供最常用的 6 项高频配置表单：
  - **解说模型**：`LLM 提供方`（`Gemini` / `MiniMax` / `OpenAI-compatible`）、`模型`；
  - **配音**：`声音`（默认 `zh-CN-YunxiNeural`）、`语速`（带正负号百分比，如 `+0%`、`-10%`）；
  - **字幕与片源**：`字幕字体`、`片源为硬字幕`（对应 `ocr.enabled`）。
  - 点击 **「保存项目设置」** 会以无损 round-trip 方式回写 `project.yaml`，**完整保留你在 YAML 中手写的注释和其他高级参数**（如 `exclude_ranges`、`ocr.crop_top`/`crop_bottom`、`glossary`、`aliases` 等）。
- **「运行日志」页**：展示当前或最近一次任务的完整流式日志与错误详情，便于排查 FFmpeg、OCR 或 API 报错。

---

## 5. 命令行（CLI）完整指南

所有命令均通过 `uv run tenmin <子命令>` 执行（涉及可选引擎时加上相应 `--extra`）。每个子命令均支持 `--help` 查看完整参数。

### 5.1 10 个子命令速查总表

| 命令 | 核心用途 | 是否依赖项目 `project.yaml` |
|---|---|---|
| `tenmin init <slug>` | 创建 `work/<slug>/project.yaml` 与 `srt/` 目录 | 创建项目 |
| `tenmin import <slug> <目录>` | 扫描目录批量配对集号、识别 OP/ED 与下集预告，确认后登记并**逐集运行** | 是 |
| `tenmin run <slug>` | 登记新集、单集重跑、全项目批处理或按阶段切片运行 | 是 |
| `tenmin inspect <slug> --episode N` | 检查某集对白分类统计、OP/ED/预告/剔除区间生效来源与高能信号 | 是 |
| `tenmin glossary <slug>` | 从 Animeko 拉取主角/配角中文译名追加进 `project.yaml` 的 `glossary` | 是 |
| `tenmin mask <slug> --episode N` | 查看、导入或清除某集成片的高斯模糊遮罩标注（配合 `render` 重出片） | 是 |
| `tenmin ocr <文件或目录>...` | 不建项目，独立将单个视频或整个目录的硬字幕批量识别为 `.srt` | **否**（独立工具） |
| `tenmin ocr-audit <视频>` | 为开启了 `--ai-correct` 的 OCR 字幕生成逐行截图对比抽查网页 | **否**（独立工具） |
| `tenmin check-content <视频>` | 不建项目，独立对任意视频抽帧生成敏感画面评级 `report.html` | **否**（独立工具） |
| `tenmin mask-apply <视频>` | 不经过解说管线，直接用 `mask.json` 给任意外部视频打高斯模糊码 | **否**（独立工具） |

### 5.2 项目制作与调试命令详解

#### 1) `tenmin init`：初始化项目
```bash
uv run tenmin init kusuriya3
# 可选指定其他工作区目录（所有项目级命令均支持 --work-dir）：
uv run tenmin init kusuriya3 --work-dir /data/tenmin_work
```
初始化后，请先打开 `work/kusuriya3/project.yaml` 将 `show: kusuriya3` 改为真实简体剧名（如 `show: 药屋少女的呢喃`）。

#### 2) `tenmin import`：目录扫描批量导入
```bash
# 第一步（强烈推荐）：--dry-run 零写入预览集号、字幕配对、跨集音频 OP/ED 与下集预告区间
uv run tenmin import kusuriya3 ~/Downloads/药屋少女呢喃S3 --dry-run

# 若外挂字幕在单独文件夹，用 --srt-dir 指定配对目录
uv run tenmin import kusuriya3 ~/Downloads/videos --srt-dir ~/Downloads/subs --dry-run

# 第二步：确认无误后正式导入并自动逐集运行（非交互环境/脚本加 --yes 跳过确认）
uv run tenmin import kusuriya3 ~/Downloads/药屋少女呢喃S3
```
- 自动忽略 `NCOP` / `NCED` / `OVA` / `SP` / `PV` / `预告` / `Menu` 等特典文件，并跳过项目中已登记源片的集；
- 对文件名复杂、正则存在多个候选数字的文件，自动打包调用一次 LLM 推断集号（未配 API Key 时安全跳过歧义文件并打印警告）。

#### 3) `tenmin run`：四种运行姿势与阶段控制
```bash
# 姿势 A：登记带外挂字幕的新集并运行
uv run tenmin run fx --episode 1 --video ~/Videos/E01.mp4 --srt ~/Subs/E01.srt

# 姿势 B：无外挂字幕入口（内嵌软字幕 / 画面硬字幕 OCR / 语音转写 ASR）
uv run --extra ocr --extra rapidocr tenmin run fx --episode 1 --video ~/Videos/E01.mp4

# 姿势 C：运行或重跑已登记的单集
uv run tenmin run fx --episode 1

# 姿势 D：批处理模式（按集纵向依次完成 project.yaml 中全部已登记集）
uv run tenmin run fx
```

阶段裁剪与强制刷新参数（`--only` 与 `--from` 互斥）：
```bash
# 只跑前两步提取与信号，先花几秒钟验证 OP/ED/预告识别，不消耗 LLM 额度
uv run tenmin run fx --only ingest,signals

# 手改了 03_script/E02.script.json 后，从 docgen 往后重跑出片
uv run tenmin run fx --episode 2 --from docgen

# 忽略缓存时间戳，强制重新生成第 2 集解说稿
uv run tenmin run fx --episode 2 --only script --force
```

#### 4) `tenmin inspect`：核查对白轨与区间来源
```bash
# 打印对白分类计数、OP/ED/下集预告/剔除区间生效值与来源（逐集手填 / 项目默认 / 自动推断）、高能点列表
uv run tenmin inspect fx --episode 2

# 只筛选疑似 OCR 噪声或时间戳异常的可疑行
uv run tenmin inspect fx --episode 2 --suspect
```

#### 5) `tenmin glossary`：同步角色译名
```bash
# 先预览 Animeko 条目将新增哪些主角/配角中文译名，不写文件
uv run tenmin glossary kusuriya3 --subject 12345 --dry-run

# 正式追加进 project.yaml 的 glossary（默认交互确认；脚本加 --yes 跳过确认，加 --refresh 忽略本地缓存重新拉取；绝不覆盖已有手写条目）
uv run tenmin glossary kusuriya3 --subject 12345 --yes
```
> 若已在 `project.yaml` 顶层配置 `animeko_subject: 12345`，后续可省略 `--subject`，且 `tenmin run` 在 `ingest` 前会自动缓存优先补全角色名表。

### 5.3 独立工具命令详解

1. **脱离项目批量硬字幕 OCR（`tenmin ocr`）与 AI 校对抽查（`tenmin ocr-audit`）**：
   ```bash
   # 对单个视频或整个目录提取简中字幕（默认输出到视频同目录 <stem>.zh-Hans.srt；加 --traditional 保留繁中）
   uv run --extra ocr --extra rapidocr tenmin ocr ~/Videos/FX/ --engine vision_rapid

   # 中日双语上下分层硬字幕：用 --crop-bottom 过滤下层日文，并开启 LLM 校对 + 日语语音辅助读音确认
   uv run --extra ocr --extra rapidocr --extra asr tenmin ocr ~/Videos/E01.mp4 \
     --crop-top 0.72 --crop-bottom 0.91 --ai-correct --asr-assist

   # 为开启过 --ai-correct 的视频生成改动对比截图报告页（默认输出到 <视频同目录>/<stem>.ocr-audit/report.html，可用 -o 指定目录）
   uv run tenmin ocr-audit ~/Videos/E01.mp4
   ```
2. **内容粗筛与高斯模糊遮罩（`check-content` / `mask` / `mask-apply`）**：
   - **路线一：tenmin 成片局部模糊重渲染**（使用成片时间轴，tenmin 烧录的解说字幕保持清晰不糊）：
     ```bash
     # 1. 检查第 2 集成片，产出 work/fx/08_check/E02/report.html
     uv run --extra content-check tenmin run fx --episode 2 --only check
     # 2. 浏览器打开 report.html 标记需遮罩的片段并导出 mask.json，导入项目：
     uv run tenmin mask fx --episode 2 --import ~/Downloads/mask.json
     # （随时可用 tenmin mask fx --episode 2 查看当前区间，或加 --clear 清除）
     # 3. 仅重跑 render 出片
     uv run tenmin run fx --episode 2 --only render
     ```
   - **路线二：给任意本地视频独立打码**（使用原视频自身时间轴，勿与项目成片的 `mask.json` 混用）：
     ```bash
     uv run --extra content-check tenmin check-content ~/raw.mp4 --output ~/raw_check
     # 在 ~/raw_check/report.html 标注导出 mask.json 后，直接输出打码后视频（音轨无损 copy）：
     uv run tenmin mask-apply ~/raw.mp4 --mask ~/Downloads/mask.json --out ~/raw_blurred.mp4
     ```
   完整图文细则见 [docs/mask-annotation.md](mask-annotation.md)。

---

## 6. OP/ED、下集预告、C 段保留与台标剔除配置

番剧中的非正片段落形态多样。`tenmin` 将它们拆成**三套职责分明的区间配置**，既能全自动免截图跑通绝大多数新番，也允许人工随时精确接管：

### 6.1 片头曲与片尾曲（`op_range` / `ed_range`）

按以下 **五级优先级** 从高到低生效：

1. **单集手填**（`episodes[].op_range` / `ed_range`）
2. **项目级默认**（`credits.default_op_range` / `default_ed_range`，其中 `default_ed_range` 允许终点写 `null` 表示到片尾）
3. **手工参考截图匹配**（配置了 `credits.op_reference` / `ed_reference`，或在 `import` 视频目录放了 `op.png` / `ed.png`；**显式提供截图的一侧若未匹配成功会保留失败告警，绝不静默回落**）
4. **免截图智能检测（默认开启 `credits.auto_detect: true`）**：
   - **容器章节优先**：若 MKV/MP4 内嵌了规范的 `OP` / `ED` 章节标记，单集即可直接命中；
   - **跨集音频自相似对齐**：无章节时，自动提取每集首尾各最多 420 秒音频能量指纹（缓存在 `work/<slug>/meta/audio-themes/E{NN}.json`，甚至支持超长冷开场或提前插入的 ED），通过跨集相关性与主曲连通聚类算出每集精确 OP/ED 起止秒数并写回 `project.yaml`。
   - **开荒与周更追番体验**：
     - **只有第 1 集且无章节时**：程序先把第 1 集指纹存入 `meta/audio-themes/E01.json`，暂时退回字幕推断（或由你手填第 1 集）；
     - **第 2 集及后续周更到来时**：运行 `tenmin run <slug> --episode 2 --video ...` 或 `import`，程序自动结合历史缓存指纹完成比对（**即使旧集源视频已从硬盘删掉也照样能比对**），并且**只写回本次运行的新集**，不触碰已完成的历史集。
     - **特殊集智能单侧写入**：当跨集已同时锁定 OP 和 ED 两首主曲，而某一集（如季终集边演大结局剧情边滚字幕、或某集跳过常规 OP）确无其中一侧时，自动单侧写入存在的那一侧，避免误裁大结局高潮。
5. **字幕启发式推断**（兜底：根据 staff 关键词聚簇与片头 60–120 秒无对白静区推断）。

### 6.2 下集预告剔除与正片 C 段保护（`preview_range`）

许多番剧在 ED 结束后还有数十秒乃至数分钟的**正片 C 段（结尾反转/关键伏笔）**，随后才进下集预告；也有番剧在 ED 后紧接 15 秒无「下集」口播的小剧场预告并打出下一集标题卡。

`preview_range` 采用**独立于 OP/ED 的三级优先级**（即使你手填了 OP/ED，下集预告依然会自动检测）：

1. **单集手填** `episodes[].preview_range`（支持 `[1400.2, 1425.0]` 或 `[1400.2, null]` 直达片尾，最高优先）；
2. **项目级默认** `credits.default_preview_range`（支持 `[1420.0, null]`；一旦配置，即使某集较短也绝不触发自动写回）；
3. **自动检测**（`credits.auto_detect: true` 时默认开启，0.1 秒精度并自动写回 `project.yaml`）：
   - 先查视频容器片尾的 `Preview` / `次回予告` / `下集预告` 章节；
   - 再扫清洗前的原始字幕片尾窗：
     - **显式预告词锚点**（`下集预告` / `次回予告` / `下一集，…`）：直接从该句起点切至片尾，**绝不向前倒推，100% 保护紧贴在预告前的正片 C 段台词与画面**；
     - **下一集集号标题卡锚点**（精确匹配 `第 {本集+1} 話/集/回`）：在存在后半段常规 ED 时以 ED 终点为硬护栏回溯整段紧凑预告台词簇一并剔除，而大结局集零误判。

落入 `preview_range` 的内容会从**翻译、高能信号、解说提示词与画面选段**四个环节全链路剔除。

### 6.3 固定剔除区间（`exclude_ranges`：电视台台标 / 赞助商底卡零容忍禁区）

部分片源在开头固定有 `0–5` 秒的电视台/运营商信息或片尾固定赞助商画面。可以通过 `exclude_ranges` 列表一键剔除：

- **项目级默认**：`credits.exclude_ranges: [[0, 5]]`（对所有集生效，终点同样支持写 `null` 表示到片尾）；
- **单集覆盖**：`episodes[].exclude_ranges` 留空/`null` 时继承项目级；某集不需要剔除时写 `exclude_ranges: []` 即可单独清空；也可单集指定专属区间列表。
- **零容忍硬裁切**：不同于 OP/ED 的 50% 重叠宽容度，任何候选 `clip` 只要擦到 `exclude_ranges`：
  - 单侧跨界（如 LLM 选了 `0.0–12.0s`）会自动被**裁切为 `5.0–12.0s`**，保证 0–5 秒台标一帧都不进成片；
  - 整段落在禁区内、从中间横跨禁区、或裁切后短于 `validate_script.min_clip_seconds`（默认 `1.5s`）的镜头直接丢弃；原声留白延长也绝不越界。

### 6.4 `project.yaml` 区间配置实战示例

```yaml
show: FX战士久留美
slug: fx

credits:
  # 默认开启：免截图检测 OP/ED（容器章节 + 跨集音频）与下集预告（容器章节 + 原始字幕双锚点）
  auto_detect: true
  # 所有集默认硬剔除开头 0~5 秒的电视台/运营商画面
  exclude_ranges:
    - [0, 5]
  # 可选：若整季下集预告起点完全固定，也可在项目级统一指定（null = 直达各集片尾）
  # default_preview_range: [1400, null]

episodes:
  - number: 1
    video: /Users/me/Videos/E01.mp4
    # 未填 op_range / ed_range / preview_range 时自动检测并写回；exclude_ranges 自动继承 [[0, 5]]
  - number: 2
    video: /Users/me/Videos/E02.mp4
    # 本集源片无片头台标，写空列表 [] 显式清空本集的固定剔除区间
    exclude_ranges: []
  - number: 3
    video: /Users/me/Videos/E03.mp4
    # 人工最高优先级接管本集的预告区间与多段剔除区间
    preview_range: [1402.5, null]
    exclude_ranges:
      - [0, 5]
      - [710, 720]
```

---

## 7. 产物目录、缓存机制与人工精修工作流

### 7.1 `work/<slug>/` 产物目录说明

```text
work/<slug>/
├── project.yaml                 # 项目与分集配置（支持保留注释的自动写回与人工编辑）
├── .config/                     # [自动维护] 按阶段切分的配置快照与完成摘要戳，请勿手改
├── meta/
│   ├── animeko-<id>.json        # Animeko 角色名表缓存
│   ├── character-graph-<id>.*   # 角色关系图谱缓存与诊断记录
│   └── audio-themes/E01.json    # 跨集 OP/ED 音频指纹缓存（源视频删除后仍可供追更集比对）
├── srt/                         # 字幕源与识别缓存（E01.srt / E01.ocr.srt / E01.asr.srt 等）
├── 01_dialogue/E01.dialogue.json# 标准化对白轨与最终生效的 OP/ED/预告/剔除区间
├── zh/
│   ├── glossary.json            # ASR 翻译跨集自动累积的专有名词表
│   └── E01.zh.json              # 逐行简中译文
├── 02_signals/E01.signals.json  # 无对白间隙、语速密度与聚类高能点
├── 03_script/
│   ├── E01.script.json          # 结构化分幕解说剧本（最常用的人工微调入口）
│   └── E01.usage.json           # LLM 请求次数与 token 用量统计
├── 04_voice/
│   ├── E01.voice.json           # 配音分块元数据
│   └── E01/chunk_*.mp3          # 按文本+音色+语速哈希缓存的语音块（改单句不会重合成其余句）
├── 05_timeline/
│   ├── E01.timeline.json        # 对齐配音时长后的成片剪辑时间轴
│   └── E01.ass                  # CJK 手动断行排版的 ASS 字幕
├── 06_audio/E01.mixed.m4a       # 原声压低（ducking）+ 金句原声留白 + 配音混音轨
├── 07_render/E01.mp4            # 最终成片视频
├── 08_check/
│   ├── E01/report.html          # 可选内容粗筛报告页（内置遮罩标注面板）
│   └── E01.mask.json            # 导入的成片高斯模糊区间标注
└── out/
    ├── E01.解说方案.md          # 人类可读的分幕解说对照表
    ├── E01.narration.txt        # 纯旁白配音文稿
    └── E01.zh.srt               # 简中字幕交付物（ASR/OCR 路径产出）
```

### 7.2 增量缓存与两条「人工编辑保护」铁律

`tenmin` 按阶段切片追踪配置变更：改 `render.duck_db` 只会重跑 `audio` 与 `render`；改 `target_seconds` 只会从 `script` 重跑，不会重做耗时的 OCR/ASR。

**但有两份字幕缓存为了保护你的手工校对成果，刻意只比对源视频修改时间、不随 `project.yaml` 参数自动失效**：
1. **改了任何 `ocr.*` 参数（如切换 `ocr.engine: vision_rapid`、调整 `crop_top` / `crop_bottom`）想重跑识别时**：请先手动删除 `work/<slug>/srt/E{NN}.ocr.srt`（若开过 AI 校对，一并删掉 `E{NN}.ocr.corrected.srt` / `E{NN}.ocr.ai-state.json` / `E{NN}.ocr.review.json`），再执行 `tenmin run`。
2. **改了 `asr.model` 或 `asr.language` 想重跑语音转写时**：请先手动删除 `work/<slug>/srt/E{NN}.asr.srt`，再执行 `tenmin run`。

### 7.3 常用人工精修技巧

- **精修解说词或微调某个画面镜头**：直接编辑 `work/<slug>/03_script/E02.script.json` 中的 `narration` 或 `clips`，保存后运行 `uv run tenmin run <slug> --episode 2 --from docgen`（或在 GUI 展开「高级：分阶段运行」勾选后续阶段）。未改动的句子直接命中 `04_voice/E02/` 音频缓存，数十秒即可重新出片。
- **修正译名与锁定外号**：
  - 在 `project.yaml` 的 `glossary:` 填写 `原文或误译: 正确中文名`（手写 `glossary` 优先级高于 `zh/glossary.json` 累积表）；
  - 在 `project.yaml` 的 `aliases:` 填写 `正式名: [外号1, 外号2]`（约束解说旁白统一称呼正式名，引用原片台词时保留外号）。

---

## 8. 常见问题排查（FAQ）

### Q1：为什么刚导入第 1 集时没有自动写出 `op_range` / `ed_range`？
免截图音频对齐靠「多集之间重复出现的相同音乐」来区分主题曲与当集配乐，因此没有容器章节时至少需要 **2 集**才能锁定。第 1 集运行时程序已把音频指纹缓存到 `meta/audio-themes/E01.json`；等你跑第 2 集时就会自动跨集锁出新集区间。若希望第 1 集也零误差剔除 OP/ED，可在 `episodes` 中手填第 1 集的 `op_range` / `ed_range`。

### Q2：硬字幕视频跑 `run` 时没有走 OCR，而是提示需要安装 `asr`？
项目的 `ocr.enabled` 默认是 `false`。请在 GUI「项目设置」勾选 **「片源为硬字幕」** 并保存（或在 `project.yaml` 将 `ocr.enabled` 设为 `true`），同时用 `uv run --extra ocr ...`（启用了 `vision_rapid` 则加 `--extra rapidocr`）启动。

### Q3：为什么在 GUI 点了「导入目录」或「添加剧集」确认后没有直接开始制作？
桌面端将「登记素材」与「启动耗时制作」分开：「添加剧集」与「导入目录」只负责把剧集和检测到的区间安全写进 `project.yaml`，方便你在开跑前检查或补充设置。想要选完单个视频立刻开跑，请直接使用页面上方的 **「单集一键制作」→「开始制作」**。

### Q4：`tenmin mask-apply` 打码时弹出黄色警告，或模糊位置偏了？
说明你把项目成片检查报告（`work/<slug>/08_check/E{NN}/report.html`，带 `episode` 字段、基于剪辑后的**成片时间轴**）导出的 `mask.json` 喂给了独立原片打码命令 `tenmin mask-apply`。
- 给项目成片打码：请用 `tenmin mask <slug> --episode N --import mask.json` + `tenmin run <slug> --episode N --only render`；
- 给任意独立视频打码：请先跑 `tenmin check-content <原视频>`，用它生成的报告页导出 `mask.json` 再喂给 `tenmin mask-apply`。
