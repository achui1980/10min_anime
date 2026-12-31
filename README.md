# 10 分钟看番剧 · tenmin

把番剧字幕 + 视频变成解说成片。输入 SRT 与源片，输出「分段文案与剪辑时间轴对照表」、
配音纯文本，以及配好音、烧好硬字幕的 mp4。

成片可追加本地内容检查，生成带时间点、截图与四类评级分数的报告；
`tenmin check-content` 也能不建项目直接检查单个视频（见「最终成片内容检查」）。

吃自带字幕的片源，也吃生肉：对白轨有四条来源（手传 SRT / 视频里的软字幕轨 / 画面硬字幕 OCR
/ 语音转写），生肉还会额外交付一份中文字幕。只想把一批视频的硬字幕认成 SRT 的话，
`tenmin ocr` 不用建项目就能批量跑（见「不建项目，单独批量 OCR」）。设计文档见
`docs/superpowers/specs/2026-08-31-10min-anime-design.md`，生肉那部分见
`docs/superpowers/specs/2026-09-21-tenmin-asr-translate-design.md`，硬字幕 OCR 见
`docs/superpowers/specs/2026-10-01-hardsub-ocr-design.md`。

> **使用手册与参考文档**
> - **[完整使用手册（桌面端 GUI + 命令行 CLI）](docs/user-guide.md)**：环境安装、双端操作全流程、免截图智能 OP/ED、下集预告剔除与 C 段保留、`exclude_ranges` 台标剔除、人工精修闭环与 FAQ
> - **[全量配置模板](project.example.yaml)** 与 **[配置字段参考](docs/config-reference.md)**
> - **[画面遮罩打码细则](docs/mask-annotation.md)**（成片局部模糊重渲染与独立视频打码）

## 核心思路

动画的演出语法是「该炫的时候不说话」。所以**长时间没有字幕的段落就是视觉高光**——
在《才女的侍从》第 2 集上验证：人工挑出的 7 个视觉高光里有 6 个落在 ≥3 秒的无字幕间隙里
（本集共检出 26 个这样的间隙，它们是候选池，由 `aggregate.py` 负责收敛）。
这条规则零成本、不需要看画面，是 v1 能只靠字幕干活的原因。

另外两条零成本信号：低字密度（说得慢 = 情绪爆发）、密度突变（叙事节奏换挡）。

## 安装

```bash
uv sync --locked
# 默认模型为 minimax（MiniMax-M3）；也可在 .env 中配置 TENMIN_GEMINI_API_KEY / TENMIN_OPENAI_API_KEY
export TENMIN_MINIMAX_API_KEY=your-key
```

生肉片源（没有字幕、要靠语音转写）另外装一个 extra，它会把 torch 一起拽进来、几个 G：

```bash
uv sync --extra asr
```

不装也能跑 `tenmin --help` 和全部非转写用法；真需要转写时会报一句「跑一次
`uv sync --extra asr` 再试」而不是 traceback。只支持 mlx-whisper（Apple Silicon）。

## 桌面 GUI

在仓库根目录安装依赖并启动：

```bash
uv sync --locked
uv run tenmin-gui
```

GUI 会扫描当前仓库内的 `work/` 目录。首版通过 Python 命令启动，不构建 `.app` 或 `.dmg`。

桌面控件使用锁定的 `PySide6-Fluent-Widgets==1.11.3`（主依赖），仍保留系统标题栏、文件选择器
及确认框；不需要 full／Pro 功能。更新后先同步依赖，不要跳过同步直接启动。macOS 上该库的
传递依赖会引入 PyObjC 组件，真实安装增量与验证边界见
[Fluent 验证记录](docs/gui-fluent-validation.md)，授权要求见
[第三方说明](docs/third-party-fluent-widgets.md)。此次仅批准本地开发，商业使用／对外分发前
须由项目所有者确认适用授权，并未给 Tenmin 选择整体许可证。

需要可选引擎时，同步和启动都带上所需 extra，例如
`uv sync --locked --extra ocr --extra rapidocr` 后使用
`uv run --extra ocr --extra rapidocr tenmin-gui`；ASR／内容检查按需再加
`--extra asr`／`--extra content-check`。不带 extra 的同步或启动可能移除原有可选依赖，
不要以重装环境的方式处理自己的 OCR／ASR 依赖或本地证书设置。

日常制作：在左侧选择番剧 → 选择视频 → 确认集数 → 点击「开始制作」。无需先添加剧集或
勾选阶段，程序会自动登记这一集并运行到成片。默认不勾选「强制重跑」，复用已完成步骤；
勾选后等同于命令行的 `--force`。OCR、模型、配音和内容检查继续遵循项目配置，默认关闭的
内容检查不会被强制启用。需要时可点「停止」取消并等待清理。

工作台分为左侧番剧导航、中间「制作与剧集」和右侧「制作状态」：

- 中间上方是一键制作，下方是剧集管理及紧凑产物行。「打开成片」仅在文件存在时可用，
  字幕、旁白、解说稿、检查报告也在同一行；已有文件不代表本次运行成功。添加剧集、导入目录
  继续保留，阶段选择收在底部默认折叠的「高级：分阶段运行」中，长列表可滚动。
- 右侧逐项显示本次真实阶段：「已完成」来自执行完成事件，「已复用」来自缓存跳过事件，
  没收到事件的阶段仍是「等待中」。子步骤只显示实际完成数/总数或文字，等待模型时不会
  自动增加进度。默认九个制作阶段，启用内容检查或显式选中 check 时才展示「检查成片」。
- 顶部标题、设置和剧集属于左侧当前选择的番剧；右侧任务始终属于提交时的番剧和集数。
  制作时切换番剧会清空未提交的视频选择，但不会改写原任务身份。结束后保留任务结果，
  下一次被接受的任务才重置；重复/无效提交不覆盖上一次结果。
- GUI 沿用现有 CLI 的 OCR 处理和进度，右侧自动附带「最近处理画面」，不另跑识别流程：
  完整画面按比例缩放，绿色标记
  字幕识别区域（不是 OCR 文字框），黄虚线单独标记配置的筛选下沿。画面与真实媒体时间
  成对显示；以原 OCR 处理时间为主，正常取帧落在别的时间时另标「预览画面时间」，不要求
  严格取到同一帧。Vision 与 RapidOCR 复识别分轮标注，第二轮可能回到视频前段。最多每秒更新
  两次，允许稍有滞后；读取缓存时显示「本次未执行画面 OCR」，没有画面不会编造时间。
  停止/结束后保留最后画面与状态，新任务被接受才清空。预览仅观察，不保存截图，不修改
  字幕、OCR 参数或缓存；预览失败单独提示，不代表 OCR 失败。验证边界见
  [OCR 预览验证记录](docs/gui-ocr-preview-validation.md)。
- 失败摘要旁的「查看运行日志」打开该任务所属项目的 `gui.log`，不切换左侧番剧；日志页
  会显示实际文件路径。离开后重新进入「运行日志」，恢复当前选中番剧的日志。成功、带警告、
  检查未成功、失败、正在停止、已停止分别显示；后台清理结束前不能再次提交。
- 顶部「项目设置」或同名下划线导航打开**同一个**常用设置表单，保存成功有文字反馈，并继续回写
  当前项目的 `project.yaml`，保留注释及其他配置。高级参数仍编辑 YAML；API key 仍放在 `.env`
  或环境变量中，不在 GUI 输入或另存。

窗口初始大小为 1200×820，最小支持 1000×700；设置、剧集与任务状态均可滚动。
开发用合成事件预览与原生界面验收边界见 [工作台验证记录](docs/gui-workbench-validation.md)。

画面上烧着字幕的片源（ANi / Baha 这类 `[CHT]` WEB-DL）走画面 OCR，再装一个只有几 MB 的 extra
（Apple Vision，只支持 macOS）：

```bash
uv sync --extra ocr
```

注意 extra 不叠加记忆：之后再跑一次不带参数的 `uv sync` 会把它卸掉。两个都要就写
`uv sync --extra asr --extra ocr`。不装也能跑 `tenmin --help`，真走到画面 OCR 时会报一句
「跑一次 `uv sync --extra ocr` 再试」。

可选的 Vision + RapidOCR 模式先由 Vision 定时间轴，再逐条用中点帧复识别文字：

```bash
uv sync --extra ocr --extra rapidocr
uv run --extra ocr --extra rapidocr tenmin ocr "视频.mp4" --engine vision_rapid
```

两种模式都依赖 Apple Vision，仍仅支持 macOS；RapidOCR 固定使用 ONNX CPU，关闭方向分类，
不使用 CoreML/CUDA。首次使用可能下载模型，之后复用 RapidOCR 本地模型缓存；未装该 extra
不影响默认 `vision` 和 CLI 帮助。复识别可能修对字，也可能引入新错，实测与边界见
[Vision + RapidOCR 验收记录](docs/vision-rapid-validation.md)。

渲染阶段需要编入 libass 的 ffmpeg（否则烧不了字幕）：

```bash
brew install homebrew-ffmpeg/ffmpeg/ffmpeg --with-libass
ffmpeg -hide_banner -filters | grep -w subtitles   # 能匹配到才算装对
```

## LLM 配置

默认使用 MiniMax / `MiniMax-M3`（`TENMIN_MINIMAX_API_KEY`）：

```yaml
llm:
  provider: minimax
  model: MiniMax-M3
```

对应的 key 放进 `.env`：

```
TENMIN_MINIMAX_API_KEY=your-key-here
```

也支持 Gemini：将 `llm.provider` 设为 `gemini`、`llm.model` 设为所需 Gemini 模型，
并配置 `TENMIN_GEMINI_API_KEY`。

### 使用其他 OpenAI 兼容模型（如 DeepSeek）

如果你有其他兼容 OpenAI chat/completions 接口的模型服务（比如 DeepSeek、
自建的开源模型服务），可以把 `llm.provider` 设成 `openai_compatible`，
并显式填写 `base_url`：

```yaml
llm:
  provider: openai_compatible
  model: deepseek-chat
  base_url: https://api.deepseek.com/v1
```

API key 放进 `.env`：

```
TENMIN_OPENAI_COMPATIBLE_API_KEY=your-key-here
```

注意：`openai_compatible` 目前只支持同时配置一个服务（一份 key，一个
project 用一个 base_url），且和 MiniMax 一样，schema 是写进 prompt
文本里再用 pydantic 校验的，不依赖服务端严格执行 `response_format`。

## 命令总览

以下是当前 `main` 支持的全部命令。示例在仓库根目录执行，`saijo` 是项目名，
`--work-dir` 默认是 `work`。每个命令都支持 `--help`，可查看完整参数：

```bash
uv run tenmin --help
uv run tenmin run --help
```

| 命令 | 用途 | 是否需要项目 |
|---|---|---|
| `tenmin init <slug>` | 创建项目配置与字幕目录 | 创建新项目 |
| `tenmin import <slug> <目录>` | 批量配对视频与字幕、识别集号与 OP/ED/下集预告，确认后登记并运行 | 是 |
| `tenmin run <slug>` | 登记素材、运行或重跑制作管线，也可只检查已有成片 | 是 |
| `tenmin inspect <slug> --episode N` | 查看对白来源、OP/ED/下集预告/剔除区间、无字幕间隙与高能点 | 是 |
| `tenmin glossary <slug> --subject ID` | 按 animeko 条目 ID 拉取角色名，写入 `project.yaml` 的 `glossary`（日文名 → 中文名） | 是 |
| `tenmin mask <slug> --episode N` | 查看、导入或清除成片的高斯模糊遮罩标注（配合 `render` 重渲染） | 是 |
| `tenmin ocr <文件或目录>...` | 批量将画面硬字幕识别成 SRT，可选 AI 校对 | 否 |
| `tenmin ocr-audit <视频>` | 抽查 AI 校对改过的字幕：原文→校对后对照、截图、逐条标记改对/改错 | 否 |
| `tenmin check-content <视频>` | 本地内容评级，生成截图、分数与 HTML 报告 | 否 |
| `tenmin mask-apply <视频>` | 不经制作管线，直接拿遮罩标注给任意本地视频打高斯模糊码 | 否 |

### 创建项目：`init`

生成的 `work/<slug>/project.yaml` 列出全部项目属性、所有嵌套配置和默认值，
每项的中文用途、单位及生效条件见 [完整配置示例](project.example.yaml)。
可选值为 `null`，空列表和字典为 `[]`、`{}`。`episodes` 保持空列表，文件注释提供
包含全部单集属性的示例；字段直接来自配置模型，新增配置会自动出现在新建项目中。
默认 `llm.provider: minimax`、`llm.model: MiniMax-M3`、`render.duck_db: -24.0`。
已有 YAML 不会被 init 改写；未显式填写这些字段的项目也使用上述程序默认值。

```bash
uv run tenmin init saijo
uv run tenmin init saijo --work-dir /path/to/projects
```

生成 `<work-dir>/<slug>/project.yaml` 与 `srt/`；已有配置不会被覆盖。

### 制作与阶段重跑：`run`

```bash
# 登记第 2 集并制作；没有独立字幕时省略 --srt
uv run tenmin run saijo --episode 2 --srt "字幕.srt" --video "源片.mp4"
uv run tenmin run saijo --episode 3 --video "源片.mp4"

# 已登记素材：处理单集，或批量处理所有已登记的集
uv run tenmin run saijo --episode 2
uv run tenmin run saijo

# 从配音阶段开始，或只重出解说文档
uv run tenmin run saijo --episode 2 --from voice
uv run tenmin run saijo --episode 2 --only docgen --force

# 多阶段可逗号分隔，也可重复传 --only
uv run tenmin run saijo --episode 2 --only ingest,signals
uv run tenmin run saijo --episode 2 --only ingest --only signals

# 只检查已有成片，即使项目未开启自动检查也会执行
uv run --extra content-check tenmin run saijo --episode 2 --only check
```

| 参数 | 含义 |
|---|---|
| `--work-dir <目录>` | 项目根目录，默认 `work` |
| `--episode <集号>` | 处理指定集；不传则批处理 |
| `--video <文件>` | 登记视频，必须同时传 `--episode` |
| `--srt <文件>` | 登记字幕，必须同时传 `--episode` 与 `--video` |
| `--from <阶段>` | 从指定阶段运行到末尾，默认 `ingest` |
| `--only <阶段列表>` | 只运行指定阶段；可重复传或用逗号分隔，优先于 `--from` |
| `--force` | 忽略制作阶段新鲜度与检查缓存，强制重跑 |

CLI 共 12 个阶段：`ingest → translate → signals → events → script → docgen → voice → alignment → timeline → audio → render → check`。`events` 和 `alignment` 默认关闭。
自动 `check` 默认关闭；显式 `--only check` / `--from check` 会检查已有成片，
`--only render` 只渲染。更多配置见[最终成片内容检查](#最终成片内容检查可选本地推理)。

### 写稿前选事件：`events`（仅 CLI）

想先看本集有哪些转折、线索或情感高潮，可以单独提取候选事件。需要已有对白轨（缺少时先跑 `--only ingest`），无需 signals 或旧稿。提取复用主 `llm`，缓存未命中时通常每集多一次模型调用。

`--only events` 不写稿，也不做稿件事实审查。绑定了 `animeko_subject` 的项目会复用人物图谱。图谱缓存未命中且有可用角色简介时，系统还会调用 `llm.factual_reviewer` 配置的模型提取人物身份（未单独配置时使用主模型），即使关闭了稿件事实审查也会执行。

```bash
uv run tenmin run saijo --episode 2 --only events
```

终端列出缓存状态、事件 ID、评分、关键时间和台词。机器清单在 `work/saijo/02_signals/E02.events.json`，调用用量记在同目录的 `E02.events.usage.json`。核对 `evidence` 时，`ids` 和 `key` 使用完整对白轨从 1 开始的位置，`key` 必须在 `ids` 中；原字幕编号 `idx` 可能重复。摘要只供选材，尤其要核对说话人和画面动作，即使没有标「存疑」也可能归错人。

想让普通 `run`、`import` 和单跑 `script` 自动提取或复用事件，在 `project.yaml` 中设置：

```yaml
events:
  enabled: true
```

调分时，在 `02_signals/E02.events.overrides.json` 新建或修改下面的映射，把示例键换成终端显示的完整事件 ID。`score` 控制剧情优先级（降序），`hook` 表示悬念吸引力，均为 0–10 分，可只填一项。降分不保证删掉该事件。未知 ID 和非法值会告警忽略。

```json
{"<事件ID>": {"score": 9, "hook": 8}}
```

```bash
# 再看生效排名；已开启 events 且已有 signals 时，按调整后的清单写稿
uv run tenmin run saijo --episode 2 --only events
uv run tenmin run saijo --episode 2 --only script

# 强制重新提取，保留人工文件；只想重写稿件则复用有效事件
uv run tenmin run saijo --episode 2 --only events --force
uv run tenmin run saijo --episode 2 --only script --force
```

开关关闭时，`--only events` 只查看或生成清单，后续单跑 `script` 不会使用它。要临时用于写稿，传 `--only events,script`，或用 `--from events` 一直跑到末尾（均需已有 signals）。有效分值变化会触发重新写稿，删除覆盖项可恢复机器评分。模型提取失败时，单独提取以非零状态退出；含写稿的流程会警告并按原提示词继续，下次再试。

### 让画面跟着解说走：`alignment`（仅 CLI）

已有稿件也能用。准备好同一集的对白轨、解说稿、`voice.json` 和它引用的 MP3 后，可先检查绑定，再决定是否出片。下面两条命令都能临时启用绑定，无需修改配置：

```bash
uv run tenmin run saijo --episode 2 --only alignment  # 只生成或校验绑定，时间轴和成片不变
uv run tenmin run saijo --episode 2 --from alignment  # 应用绑定，继续跑时间轴、混音和渲染
```

要让 CLI `run` 和 `import` 在执行时间轴阶段时自动准备绑定，在 `project.yaml` 顶层设置：

```yaml
alignment: {enabled: true, max_backtrack_seconds: 5}
```

开启后 `--only timeline` 也会准备绑定；只跑 `audio` 或 `render` 直接使用已有时间轴。要恢复原剪辑，把 `enabled` 改回 `false`，再用 `--from timeline` 出片。共享 Python 入口 `run_pipeline` 默认关闭自动绑定。

**费用和缓存。** 每集把解说字幕和有效对白发给项目 `llm`，缓存未命中时通常多一次调用，底层重试可能增加费用。用量见 `04_voice/E02.alignment.usage.json`。无候选对白时跳过；命中有效缓存时绑定阶段无需密钥。对白文本或时间、禁区、配音分块与切句、模型参数或提示词变化可能触发重算。仅配音时长变化且切句不变时可复用匹配，按新时间应用。只有显式选 `--only alignment` 或 `--from alignment` 再加 `--force` 才强制刷新绑定；`--only timeline --force` 仍复用有效绑定。

**人工纠正。** 查看 `04_voice/E02.alignment.json`，将其中的 `digest` 原样复制到同目录新建的 `E02.alignment.overrides.json`。例如，假设第 3 条字幕是「他推开门，却没进去。」：

```json
{
  "digest": "替换为机器文件里的完整 digest",
  "cues": [
    {"id": 3, "parts": [
      {"text": "他推开门，", "dialogue_id": 42},
      {"text": "却没进去。", "dialogue_id": 0}
    ]}
  ]
}
```

`id` 按解说字幕从 1 编号。每条覆盖都要完整填写 `parts`，按顺序逐字拼回原句（含标点和空格）。`dialogue_id` 取 `01_dialogue/E02.dialogue.json` 完整 `lines` 数组中从 1 数的位置，别填 `idx`。只选非空、无可疑标记且避开禁区的对白或独白；填 `0` 取消该部分的绑定。摘要不符时忽略整份覆盖，非法或重复项会警告并忽略。机器重算保留人工文件。修改或删除覆盖后运行 `--from alignment`，让时间轴按生效的绑定更新。

**效果边界。** 系统可跨原剪辑在同集寻找对白附近的画面，同步更换原声，保留配音、字幕、幕边界、原声留白和总时长。对白只能定位剧情，无法确认人物是否入镜；子句时间按字数估算。新片段避开 OP、ED、预告、手工禁区和留白原声。短于 `validate_script.min_clip_seconds` 的片段优先合并；合不成、与邻段冲突或同幕新增倒跳超过 `max_backtrack_seconds`（相邻源起点之差，默认 5 秒）时保留原剪辑。可从 CLI 汇总查看采用和回退数量。

自动模式遇到预期的模型配置或提取错误会警告并使用原时间轴，下次再试。显式要求绑定时此类错误会以非零状态退出。缺少必要文件或集号不一致时，先修复输入。

### 查看素材与信号：`inspect`

```bash
uv run tenmin inspect saijo --episode 2
uv run tenmin inspect saijo --episode 2 --suspect
```

`--episode` 必填；`--suspect` 只列疑似 OCR 噪声行；`--work-dir` 指定项目根目录。
通常先运行 `ingest` 与 `signals`，再查看对应产物。

### 独立批量字幕识别：`ocr`

需要 macOS 与 `ocr` extra；目录只扫描一层，可混合传入多个文件和目录。

```bash
uv run --extra ocr tenmin ocr "番剧目录/" -o "字幕目录/"
uv run --extra ocr tenmin ocr "第1集.mp4" "第2集.mkv" --traditional
uv run --extra ocr tenmin ocr "视频.mp4" --crop-top 0.65 --crop-bottom 0.95 --force
uv run --extra ocr tenmin ocr "视频.mp4" --ai-correct
```

| 参数 | 含义 |
|---|---|
| `-o` / `--output <目录>` | SRT 输出目录；默认在视频旁 |
| `--engine vision` / `--engine vision_rapid` | 默认 `vision`；组合模式另需 `rapidocr` extra |
| `--simplified` / `--traditional` | 默认输出简体；后者保留繁体原文 |
| `--crop-top <比例>` | 字幕带上沿，默认 `0.72` |
| `--crop-bottom <比例>` | 字幕带下沿，默认不限 |
| `--force` | 已有结果也重新识别 |
| `--ai-correct` | 用 LLM 校对 OCR 文字，需对应 API key |
| `--asr-assist` | 校对时附上日语语音转写确认读音（需 `--ai-correct`） |
| `--llm-provider <服务>` | 校对服务：`minimax` / `gemini` / `openai_compatible`，默认 `minimax` |
| `--llm-model <模型>` | 校对模型，默认 `MiniMax-M3` |
| `--llm-base-url <地址>` | OpenAI 兼容服务地址 |

### 独立视频内容检查：`check-content`

需要 `content-check` extra，单次检查一个视频，输出截图、`results.json` 与 `report.html`。

```bash
uv run --extra content-check tenmin check-content "视频.mp4"
uv run --extra content-check tenmin check-content "视频.mp4" --output "检查报告/" \
  --interval 1 --sensitive-threshold 0.6 --adult-threshold 0.5
uv run --extra content-check tenmin check-content "视频.mp4" --offline --force
```

| 参数 | 含义 |
|---|---|
| `--output <目录>` | 报告目录，默认视频旁的 `<stem>.content-check/` |
| `--interval <秒>` | 采样间隔，默认 `1.0`，必须为有限正数 |
| `--sensitive-threshold <分数>` | sensitive 候选阈值，默认 `0.5`，范围 `0~1` |
| `--adult-threshold <分数>` | questionable + explicit 候选阈值，默认 `0.5`，范围 `0~1` |
| `--force` | 忽略缓存，重新抽帧和推理 |
| `--offline` | 模型只读本地缓存；首次需提前缓存模型 |

候选仅供人工复核，命中仍退出 `0`，执行失败退出 `1`；评级分数不是色情概率。

### 人物名表：`glossary`

```bash
uv run tenmin glossary kusuriya3 --subject 568244 --dry-run   # 只预览
uv run tenmin glossary kusuriya3 --subject 568244 --yes       # 直接写入
```

按 animeko 条目 ID（无需登录）拉取角色列表，只取主角/配角且有中文名的条目，生成「日文名 → 中文名」，
追加到 `project.yaml` 的 `glossary`；**已有条目一律不覆盖**（值不同会列为「保留」）。原始响应缓存在
`work/<slug>/meta/animeko-<ID>.json`。这份名表同时喂给翻译、解说稿和 OCR AI 校对（人名与表中只差一两个字时按表改）。
日文与中文同名的角色（如 `猫猫: 猫猫`）也会写入，让下游知道这是人名。

也可以把条目 ID 写进 `project.yaml`，省掉 `--subject`，并让 `tenmin run` 在 ingest 前自动补名表：

```yaml
animeko_subject: 568244
```

配了它，`tenmin run` 会先读缓存（没有才联网）、只追加新角色名；获取失败只打警告、沿用现有 glossary。
新增条目会让 OCR 校对、翻译与解说稿重跑。**没配就完全不联网**，行为和以前一样。

剧中常用外号称呼人物时（例如赵迂叫猫猫「雀斑女」），在 `project.yaml` 手写 `aliases`，解说稿会用正式名，
只在引用台词时保留外号；外号只进解说稿（script 阶段），不进 OCR 校对与翻译：

```yaml
aliases:
  猫猫: [雀斑女]
```

| 参数 | 说明 |
|---|---|
| `--subject` | animeko 条目 ID；省略时用 `project.yaml` 的 `animeko_subject` |
| `--work-dir` | 项目根目录，默认 `work` |
| `--yes` | 跳过确认 |
| `--dry-run` | 只预览，不写文件 |
| `--refresh` | 忽略缓存重新拉取 |

### 目录批量导入：`import`

```bash
uv run tenmin import saijo "/path/to/season" --dry-run   # 只预览，零写入
uv run tenmin import saijo "/path/to/season"             # 确认后登记并运行本次导入的集
uv run tenmin import saijo "/path/to/season" --srt-dir "/path/to/subtitles" --yes
```

| 参数 | 含义 |
|---|---|
| `--work-dir <目录>` | 项目根目录，默认 `work` |
| `--srt-dir <目录>` | 字幕不在视频目录时，从这个目录配对 |
| `--yes` | 跳过确认，直接登记并运行；非交互环境必须传 |
| `--dry-run` | 只预览，不写文件、不运行管线 |

目录只扫描一层；已登记来源的集会跳过。OP/ED 截图与判断依据见
[从目录批量导入](#从目录批量导入)。

## 使用

```bash
uv run tenmin init saijo               # 创建 work/saijo/project.yaml 与 srt/
```

**一个 project 对应一部番，可以装多集**。往里加一集，用 `--episode`/`--srt`/`--video`
一次性注册并跑：

```bash
uv run tenmin run saijo --episode 2 --srt 你的字幕.srt --video 你的视频.mp4
```

这会把字幕拷进 `work/saijo/srt/E02.srt`（源片**留在原地**，只把它的绝对路径记进
`project.yaml`——源片实测 300MB~1.4GB，拷进 work/ 是纯冗余），在 `project.yaml` 的
`episodes:` 里补一条 `number: 2` 的记录，然后跑这一集的全链路。
`--srt` 必须配 `--video`（视频是渲染阶段的硬需求），且必须同时带 `--episode`。

**没有字幕的片源省掉 `--srt` 就行**，对白轨会自己找来源（见下一节；画面烧了字幕的片源要先在
`project.yaml` 里声明，见「硬字幕片源」）：

```bash
uv run tenmin run akujo --episode 11 --video 你的生肉.mp4
```

已经注册过的集，之后只需要带 `--episode` 就能重跑：

```bash
uv run tenmin run saijo --episode 2            # 重跑第 2 集
```

不带 `--episode` 时是**批处理模式**：把 `project.yaml` 里已注册的所有集都跑一遍
（按 mtime 跳过已是最新的阶段，跟单集模式一致）：

```bash
uv run tenmin run saijo                        # 跑 project.yaml 里的每一集
```

产物（每集独立一份，文件名带 `E{NN}` 前缀）：

- `work/saijo/out/E{NN}.解说方案.md` — 五列对照表，★ 标记纯字幕方案取不到的视觉高光
- `work/saijo/out/E{NN}.narration.txt` — 合并配音纯文本，直接丢给配音
- `work/saijo/03_script/E{NN}.script.json` — **唯一人工编辑面**，改完重跑 docgen 即可

`03_script/E{NN}.script.json` 管内容，`05_timeline/E{NN}.timeline.json` 管出片节奏。

```bash
uv run tenmin run saijo --episode 2 --only docgen --force   # 改完 script.json 重出文档，不调 LLM
uv run tenmin inspect saijo --episode 1         # 看无字幕间隙与高能点
uv run tenmin inspect saijo --episode 1 --suspect  # 看被标记为疑似 OCR 噪声的行
uv run tenmin run saijo --episode 1 --from signals   # 从指定阶段重跑某一集
uv run tenmin ocr ~/Downloads/番剧/ -o ~/srt/   # 不建项目，批量把硬字幕认成简体 SRT
```

只跑 v2 渲染部分（前 4 个阶段的产物照旧复用）：

```bash
uv run tenmin run akujo2 --from voice
```

手改过 `05_timeline/E02.timeline.json` 后只重新出片：

```bash
uv run tenmin run akujo2 --from audio --force
```

### 最终成片内容检查（可选、本地推理）

```bash
uv sync --extra content-check
```

在 `project.yaml` 中开启后，管线的最后一步是 `render → check`，逐集检查最终成片：

```yaml
content_check:
  enabled: true                # 默认 false
  sample_interval: 1.0         # 有限正秒数
  sensitive_threshold: 0.5     # 0~1
  adult_threshold: 0.5         # questionable + explicit，0~1
```

```bash
uv run --extra content-check tenmin run saijo --episode 2
uv run --extra content-check tenmin run saijo --episode 2 --only check
uv run tenmin run saijo --episode 2 --only render
uv run --extra content-check tenmin check-content 视频.mp4 --output 检查报告目录 --offline
uv run --extra content-check tenmin check-content 视频.mp4 --interval 1 --sensitive-threshold 0.6
```

`--only check` / `--from check` 是显式请求，即使开关关闭也检查已有成片，不构造 LLM/TTS、
不需要 API key。`--only render` 只出片；启用时全流程和 `--from render` 会检查。
项目报告在 `work/<slug>/08_check/E{NN}/`，独立命令默认在视频旁的
`<stem>.content-check/`；其中 `results.json` 保存全部分数，`report.html` 可直接浏览器打开，
`frames/` 保留全部截图。页面支持阈值调整、全帧、排序及分页；页面调整不回写 JSON 或配置。

首次安装依赖、缓存模型需要联网。模型固定为 `deepghs/anime_dbrating` 的
`mobilenetv3_large_100_v0_ls0.2`（revision `7af21db648acdeb74f5c334abda9dd7403407b3c`），
CPU 本地推理；缓存齐全后优先本地读取。独立 `--offline` 仅限制模型读取，
uv 的依赖解析/安装离线控制另用 `uv --offline`，并提前安装 extra。
`uv run --extra content-check` 保留此 extra；后续裸 `uv sync` / `uv run` 可能移除可选依赖。

同身份完整结果可复用；只改阈值或丢失 HTML 时仅重建报告，不抽帧、不推理。
缺截图、损坏 JSON 或身份变化会重查。身份依据视频 resolve 路径、size、mtime_ns、固定模型
及采样/预处理版本，不是视频全哈希；内容修改却刻意保留 size/mtime 时用 `--force`。
输出目录由工具所有权标记管理，非本工具拥有的非空目录会报错。

候选规则是 `sensitive >= sensitive_threshold` 或 `questionable + explicit >= adult_threshold`。
四类为 general / sensitive / questionable / explicit，**是图片评级原始分数，不是校准后的色情
概率或严重程度百分制**。候选需要人工看图，采样点范围不是精确剪辑边界，短于采样间隔的镜头
可能漏掉。候选非零仍退出 0；独立检查执行失败退出 1；项目检查的可预期失败会警告、保留成片、
继续后续集数并汇总失败集数。实际离线验收和人工观察见
[`docs/content-check-validation.md`](docs/content-check-validation.md)。

### 从目录批量导入

目录里的视频与同名 SRT（也支持 `.zh-Hans.srt` 等语言后缀）可以一次导入：

```bash
uv run tenmin import saijo "/path/to/season" --dry-run  # 先预览，零写入
uv run tenmin import saijo "/path/to/season"           # 确认后登记并运行本次导入的集
```

字幕另放一个目录时加 `--srt-dir "/path/to/subtitles"`；非交互运行加 `--yes`。
已登记来源的集会跳过，集号有歧义时尝试 LLM 兜底，仍无法确定的文件会列在预览里。

OP/ED 参考截图默认从**视频目录顶层**发现：`op.png` / `ed.jpg` 等，支持
`.png` / `.jpg` / `.jpeg`，文件名大小写不敏感，同侧多张会报错。
也可以在 `work/saijo/project.yaml` 的 `credits:` 下指定任意命名的截图：

```yaml
credits:
  op_reference: refs/opening.png           # work/saijo/refs/opening.png
  ed_reference: /Volumes/Anime/ending.jpg  # 也支持绝对路径
```

请把示例路径换成已有图片的路径；如果已有 `credits:`，把这两个字段并入同一节。
相对路径以 **project.yaml 所在目录**为基准，与命令运行目录、视频目录无关。
每侧独立选择：配置的侧优先于视频目录截图（该侧的重复候选也会忽略）；省略或写
`null` 的侧继续目录发现。显式路径不存在或图片读不出来，会在 LLM 兜底及任何导入写入前
报错，修正路径或移除该配置后再导入。

有参考截图的侧使用画面+音频匹配（画面匹配失败保留失败结果，不会回落）；没有配置截图的侧默认进入免截图智能检测（`credits.auto_detect: true`：容器章节标记优先，2 集及以上自动做跨集音频自相似对齐），仍无证据时回落字幕推断。
截图选你希望作为 OP/ED 起点的、有辨识度的画面，避开纯黑场或通用 logo。
程序定位的是截图对应的画面；如果截图取在歌曲开始后几秒，得到的起点也会相应偏后。
常规情况下 OP 与 ED 都成功且没有生效的手填区间时成对写入逐集配置；当容器章节完整编目或跨集已同时锁定 OP 与 ED 两首主曲而某特殊集（如季终集无常规 ED）仅有一侧时，支持受控单侧写入。单集手工截图 OP 长度按 `credits.op_length`（默认 90 秒）估计，会在预览中标明。OP/ED 起止时间向下取整到整秒（63.5 → 63），同时自动检测片尾下集预告 `preview_range`（0.1 秒精度，保护前置正片 C 段）。

`tenmin run` 也会执行同一套自动匹配：ingest 前，某集 `op_range`/`ed_range` 都没填、项目级 `default_*_range` 也没填时，自动按「手工参考截图 → 容器章节 → 跨集音频对齐（含 `meta/audio-themes/` 历史缓存）」匹配并写回本次运行的目标集 `project.yaml`，否则按盲窗/字幕推断继续、不中断。已经填了区间的集不会再算。

ED 起点在手工截图路径下由截图在最后 180 秒中定位。多集成功匹配时，从各自起点读取到片尾的音频
（最长 180 秒），用传统频带包络与相关性比较共同歌曲：歌曲之后换成本集 C 段/预告音频时，
ED 终点停在共同歌曲结束处；有足够持续匹配证据一直到本集 EOF 时，片尾作为实测终点。
较短集的 EOF 只确认该集，不能替更长集确认歌曲终点。单集不读音频，或跨集匹配证据不足时，
保留到片尾的兜底并标明「ED 终点按片尾估计（可能包含 C 段/预告）」。预览分别显示
OP 长度与 ED 终点是音频实测还是估计。音频解码失败属于识别失败：参考集失败影响该侧全部
匹配集，对比集失败只影响自身；缺少 ffmpeg 仍直接报错。
截图与 `auto_detect` 旋钮均在阶段切片排除列表中，修改路径或开关本身不触发已有存量阶段重跑。

#### OP/ED 的判断依据

| 位置 | 搜索与判断 | 证据不足时 |
|---|---|---|
| OP 起点 | 前 5 分钟内，用 dHash 匹配参考截图 | 未识别，不扩大搜索窗 |
| OP 终点 | 从各集起点取最多 150 秒音频，比较共同音乐段，取稳健中位长度 | 按 `credits.op_length`（默认 90 秒）估计，并标注 |
| ED 起点 | 最后 3 分钟内，用 dHash 匹配参考截图 | 未识别，不扩大搜索窗 |
| ED 终点 | 从各集起点比较到片尾，检测共同歌曲结束或持续匹配到片尾 | 按片尾估计，并标注 |

音频匹配在本地用 FFmpeg + NumPy 完成：8kHz 单声道音频 → Hann 窗与 FFT →
每秒 10 帧、16 个对数频带能量 → ±1 秒对齐与滑窗相关性比较。
它比较的是跨集重复的声音，不是用 AI 判断歌曲类型；不同 OP/ED、不同剪辑或叠加对白
可能使匹配证据不足。ED 的持续匹配证据排除静音和没有有效时间变化的窗口。
只有一集时不做跨集音频比较，OP 与 ED 分别使用上表的估计兜底。

建议先建项目、配置截图路径，再执行 `--dry-run`，检查预览的区间、画面距离以及实测/估计
标记，最后执行不带 `--dry-run` 的导入命令确认登记。该命令只处理未登记来源的集；
已有集需要调整区间时，在 `episodes:` 中修改对应的 `op_range` / `ed_range`，再重跑该集。

## 对白轨从哪来（四岔）

ingest 之前有一层来源解析，按「无损且便宜」排序取第一条成立的：

1. **手传的 SRT**（`--srt`，或 `project.yaml` 里那一集的 `srt:`）——人明确指定了，不猜。
2. **视频里的软字幕轨**——`ffmpeg` 一条命令抽成 `work/<slug>/srt/E{NN}.embedded.srt`，
   零成本零误差。**每次重抽**（抽取被打断留下的半份 SRT 在语法上合法，看不出是残骸）。
3. **画面硬字幕 OCR**——只在 `project.yaml` 声明了硬字幕时才走（见下文「硬字幕片源」），
   落成 `work/<slug>/srt/E{NN}.ocr.srt`（繁体原文）。一集 24 分钟约 3–4 分钟。
4. **语音转写**——前三条都不成立时才走，落成 `work/<slug>/srt/E{NN}.asr.srt`。
   开跑之前会打一行「没有字幕轨，只能走语音转写」，一集 24 分钟约 3 分钟。

第 1、2 条的对白轨记作 `source: "srt"`，第 3 条记作 `source: "ocr"`，第 4 条记作
`source: "asr"`（在 `01_dialogue/E{NN}.dialogue.json` 里，`tenmin inspect` 在对白轨那行
下面也会打出来）。这个字段决定两件事：**要不要繁转简**（srt 与 ocr 转；日语过 OpenCC 会被改字，
所以听写路径强制关掉）和 **translate 阶段怎么跑**（见下文）。

### 两个旋钮

```yaml
asr:
  model: mlx-community/whisper-large-v3-turbo
  # 源片语言。**韩语/英语片源必须改这里**，它不做自动检测。
  language: ja
```

### 换了模型要自己删缓存

`E{NN}.asr.srt` 的复用判据只有「文件非空 + mtime 不早于源视频」，**刻意不看 `asr` 配置**。
所以 **改完 `asr.model` 想重转，必须自己删掉那份 `.asr.srt`**：

```bash
rm work/<slug>/srt/E11.asr.srt
```

这么设计是因为那份 SRT 是**人可以手改**的产物（转差了就地改，改完 mtime 推过源视频、
下次照样复用）。按配置指纹失效就意味着改一次 `asr.model` 会把那些手改**静默冲掉**，
而「换了模型却没重转」打开文件就看得出来。

### 硬字幕片源（画面 OCR）

不做自动探测，要在 `project.yaml` 里声明。整部番都带硬字幕时写项目级的，个别集例外时逐集覆盖：

```yaml
ocr:
  enabled: true          # 这部番的片源带硬字幕
  engine: vision_rapid   # 可选；默认 vision。组合模式需 ocr + rapidocr extras
episodes:
  - number: 11
    video: /path/to/[ANi] 我是不才惡女 - 11 [1080P][Baha][WEB-DL][AAC AVC][CHT].mp4
  - number: 12
    video: /path/to/别的字幕组.mkv
    hardsub: false       # 只管这一集；不写 = 跟随 ocr.enabled
```

配置好 `ocr.engine` 后，项目流水线按 YAML 选择引擎，例如：

```bash
uv run --extra ocr --extra rapidocr tenmin run kusuriya3 --episode 3
```

若同时启用了 `ocr.ai_correct` 和 `ocr.asr_assist`，附上 ASR 依赖运行：

```bash
uv run --extra ocr --extra rapidocr --extra asr tenmin run kusuriya3 --episode 3
```

`vision_rapid` 只复识别字幕文字，时间轴仍由 Vision 决定；AI 校对在复识别之后进行。
要单独比较引擎效果，可给独立 OCR 命令指定新的输出目录，避免覆盖已有字幕：

```bash
uv run --extra ocr --extra rapidocr tenmin ocr "视频.mp4" --engine vision_rapid -o work/rapid-comparison
```

- 声明了硬字幕、但视频同时带软字幕轨时**照样走字幕轨**（文本字幕轨最准）。
- 声明了硬字幕、但 OCR 跑不了（没 `uv sync --extra ocr`、不是 macOS）时**直接报错**，不会
  悄悄换成语音转写——你明确说了要用画面上那份更好的素材。
- 其余旋钮（`sample_fps` / `crop_top` / `center_tolerance` / `similarity` / `min_frames` /
  `language`）的默认值来自一次实测，含义见 `src/tenmin/config.py` 的 `OcrConfig`。一条字幕都
  没认出来时会报错并提示检查 `ocr.crop_top`（裁剪区要框住画面底部的字幕）。
- **`E{NN}.ocr.srt` 跟 `.asr.srt` 一样只按 mtime 复用、不看 `ocr` 配置**：认错的字直接手改
  那份文件，下次照样复用；改了 `ocr.*` 参数想重认，得自己 `rm work/<slug>/srt/E11.ocr.srt`。
  切换 `engine` 也一样；管线 `--force` 不会使这份 OCR 缓存失效。先备份手改内容，再删除原稿重认。
- **OP/ED 区间剔除**（见「标注 OP / ED、下集预告与固定剔除区间」）：OCR 会把画面**居中**的 staff 字（监督、
  原作、ED 里的大块名单）一起认进来，左右两侧的才会被自动挡掉；2 集及以上（或带容器章节）时默认开启的 `credits.auto_detect` 会自动锁定并写回 `op_range` / `ed_range`，单集无章节时则建议手填 `op_range` / `ed_range` 或 `credits.default_*` 去剔除。
- **那一集不能写 `srt:`**：手传 SRT 排在最前面，写了就不会走到 OCR。
- 声明了硬字幕、但片源带的是**位图**字幕轨（PGS / VobSub）时会报错：字幕轨分枝排在 OCR
  前面，抽不出来就停在那里，不会自动换到 OCR。提示会让你手传 `--srt`，或者把片源里的字幕轨
  去掉（比如 `ffmpeg -i in.mkv -map 0 -map -0:s -c copy out.mkv`），再跑就会走画面 OCR。

#### 上手：一集带硬字幕的片源

```bash
uv sync --extra ocr                                   # 1. 装 extra（仅 macOS）
uv run tenmin init akujo                              # 2. 新项目；已有项目跳过
# 3. 在 work/akujo/project.yaml 里写上 `ocr: {enabled: true}`（或在那一集写 `hardsub: true`），
#    并填好 op_range / ed_range
uv run tenmin run akujo --episode 11 --video "/path/to/[ANi] ... - 11 [...][CHT].mp4"
```

已登记过的集改成 OCR：删掉那一集的 `srt:`、加上 `hardsub: true`，然后
`uv run tenmin run akujo --episode 11 --force`。批处理（不带 `--episode`）照常可用，
每集各按自己的声明走。

跑的时候会先打一行预计耗时（约等于片长的 1/7，24 分钟一集约 3–4 分钟），之后每 10% 打一次进度：

```
  [ANi] 我是不才惡女 - 11 ....mp4 开始识别画面字幕（约 3 分钟）
  画面字幕识别 10%（571/5715 帧）
  ...
  画面字幕识别完成，387 条 → E11.ocr.srt
```

产物：

| 路径 | 是什么 |
|---|---|
| `work/<slug>/srt/E{NN}.ocr.srt` | 识别结果（**繁体原文**），可以手改，按 mtime 复用 |
| `work/<slug>/01_dialogue/E{NN}.dialogue.json` | 对白轨（已繁转简），`source: "ocr"` |
| `work/<slug>/out/E{NN}.zh.srt` | 简体中文字幕交付物，不调 LLM、不需要 API key |

之后的 signals → script → … → render 跟自带字幕的片源完全一样。核对来源：

```bash
uv run tenmin inspect akujo --episode 11
#   对白轨 E11：... 行，时长 ...s
#   来源：ocr（画面 OCR），硬字幕：已声明
```

实测（我是不才恶女 E11，1080p）：认出 387 条，抽 40 条核对 39 条一字不差，剩下 1 条混进了
居中的 OP staff 字——这就是要手填 OP/ED 的原因。人名比语音转写准得多（不需要术语表纠错）。

#### 旋钮（`ocr:`）

| 字段 | 默认 | 含义 |
|---|---|---|
| `enabled` | `false` | 项目级声明这部番带硬字幕；逐集 `hardsub` 优先 |
| `engine` | `vision` | `vision_rapid` 在 Vision 合帧后逐条复识别，保持条数、顺序与时间；空文本保留 Vision 原文 |
| `ai_correct` | `false` | 可选 AI 文字校对；成功稿进入后续流程，失败警告并使用原稿 |
| `asr_assist` | `false` | AI 校对时附上日语语音转写确认读音（需 asr extra） |
| `sample_fps` | `4.0` | 每秒抽几帧去识别（与片源帧率无关，24/30/60/120fps 都是每秒 4 帧） |
| `crop_top` | `0.72` | 从画面高度的这个比例往下裁去识别；字幕位置偏高就**调小** |
| `crop_bottom` | 不限 | 按文字框中心过滤字幕带下沿；上下双语字幕可用来排除下层文字 |
| `center_tolerance` | `0.08` | 文字框中心离画面中线超过这个比例就丢掉（挡两侧 staff 字） |
| `similarity` | `0.6` | 相邻帧文字相似度不低于它就算同一条字幕 |
| `min_frames` | `2` | 少于这么多帧出现的识别结果当噪声丢掉 |
| `language` | `zh-Hans` | 识别语言（默认简中；繁中可设 `zh-Hant`） |

一条字幕都没认出来时会报错并提示检查 `ocr.crop_top`。

### 不建项目，单独批量 OCR：`tenmin ocr`

只想把一批视频的硬字幕认成 SRT、不需要解说成片时，用这个命令。它不读 `project.yaml`、不跑后面任何阶段，
同样要求 macOS + `uv sync --extra ocr`。

```bash
# 一个目录里的所有视频（只看这一层，认 .mp4 .mkv .mov .m4v .webm .avi .ts，按文件名排序）
uv run tenmin ocr ~/Downloads/番剧/

# 多个文件/目录混着传，输出统一放到一个目录（不存在会自动建）
uv run tenmin ocr a.mp4 b.mkv ~/Downloads/番剧/ -o ~/srt/

# 保留画面上的繁体原文（默认是繁转简）
uv run tenmin ocr ~/Downloads/番剧/ --traditional

# 字幕位置偏高，把裁剪区往上框；已有结果也重新识别
uv run tenmin ocr ep01.mp4 --crop-top 0.65 --force
```

| 参数 | 默认 | 含义 |
|---|---|---|
| `-o` / `--output` | 视频旁边 | SRT 输出目录 |
| `--engine` | `vision` | `vision` / `vision_rapid`；组合模式需 `ocr` 与 `rapidocr` extras |
| `--simplified` / `--traditional` | `--simplified` | 繁转简（OpenCC，与 ingest 同一个转换器）/ 保留繁体 |
| `--force` | 关 | 输出已存在也重新识别 |
| `--crop-top` | `0.72` | 同上表的 `crop_top`；其余旋钮用默认值 |
| `--crop-bottom` | 不限 | 同上表的 `crop_bottom` |
| `--ai-correct` | 关 | 识别后用 AI 校对文字，失败仍交付原稿 |
| `--asr-assist` | 关 | 校对时附上日语语音转写（需 `--ai-correct` 与 asr extra） |
| `--llm-provider` / `--llm-model` | `minimax` / `MiniMax-M3` | 独立命令的校对服务和模型 |
| `--llm-base-url` | 无 | OpenAI 兼容服务地址 |

- 输出名带语言后缀：简体 `<文件名>.zh-Hans.srt`，繁体 `<文件名>.zh-Hant.srt`，两种都跑也不会互相覆盖。
- 输出已存在、非空且不比视频旧就跳过（打「已存在，跳过」），所以手改过的结果不会被冲掉；要重认加 `--force`。
  切换 `--engine` 不自动失效缓存。使用 `--ai-correct` 时，校对流程仍保护人工编辑稿，
  `--force` 不保证覆盖人工校对稿；来源变化时可能保留旧人工稿并使用新原稿。
- 某个视频失败（没认出字幕、ffmpeg 报错等）只记下来、接着跑下一个；最后打「成功 N，跳过 N，失败 N」，
  有失败时退出码为 1。没装 `ocr` extra 会直接中止。
- 它**不剔除 OP/ED 的 staff 字**（那要靠项目里的 `op_range` / `ed_range`），居中的 staff 字会留在 SRT 里。

#### 可选 AI 错字校对（两个入口）

```bash
uv run tenmin ocr ep01.mp4 --crop-bottom 0.95 --ai-correct
# MiniMax 示例，key 沿用 .env 中的 TENMIN_MINIMAX_API_KEY
uv run tenmin ocr ep01.mp4 --ai-correct --llm-provider minimax --llm-model MiniMax-M3
```

项目管线在 `project.yaml` 启用，模型和 key 沿用项目的 `llm:` 与 `.env`：

```yaml
ocr:
  enabled: true
  ai_correct: true
```

AI 校对一次把整集 OCR 原稿（id + 时间 + 文字）交给模型，模型只返回需要修改或拿不准的行
（`id` / `original` / `text` / `reason` / `uncertain`），其余行保持原文。程序再做三道校验：
`original` 与该 id 原文对不上（疑似错位）、id 越界/重复、文本为空或含时间戳的修改直接丢弃；
改动超过 `max(2 字, 30% 字数)` 不采用，保留原文并记入 `.review.json`；`uncertain` 的行同样保留原文、
把候选修正和理由写进 review。cue 数量、顺序和时间不变。
开启 `ocr.asr_assist`（独立命令 `--asr-assist`，需 asr extra）时，会把日语语音转写按时间附在提示词里，
只用于确认人名读音和形近字，不按日语改写说法。转写复用 `srt/E{NN}.asr.srt`（独立命令为
`<stem>.ja.asr.srt`），没有就先转写；转写失败只警告，本次不带日语。
缺 key 或调用失败时 warning 后使用原稿，下次运行自动重试，无需 `--force`，也无需重新做画面 OCR。

- 独立命令保留 `<stem>.zh-Hans.raw.srt`，最终字幕仍是 `<stem>.zh-Hans.srt`；繁体命名同理。
- 抽查校对质量：`uv run tenmin ocr-audit "视频.mp4"` 读取原稿、校对稿与 review，
  生成 `<stem>.ocr-audit/report.html`：只列改过或不确定的行，字级差异高亮、该行中间时刻截图，
  每条可标「改对 / 改错 / 不确定」（存浏览器本地），顶部实时显示改错率，可导出 JSON。
  只读、不调 LLM、不联网；`--corrected` 指定校对稿（也认项目的 `E{NN}.ocr.corrected.srt`），
  `--srt-dir` 指定搜索目录，`-o` 指定报告目录。漏改测不出来，需另做人工标准答案。
- 项目保留 `srt/E{NN}.ocr.srt`，成功稿为 `E{NN}.ocr.corrected.srt`，由 ingest 读取后供翻译直通、解说使用。
- `.ai-state.json` 记录来源、模型和机器输出摘要。来源未变时人工修改的终稿优先保留；
  来源变化后使用新原稿，旧人工稿保留（独立命令另存 `.bak.srt`）。
- 首次启用时，已有且没有原稿缓存的独立字幕会保留并警告；明确要重新识别时用 `--force`，
  原字幕会先备份。AI 校对不是视频核验，无法保证所有错字都能修好。

#### 从 OCR 到成片：一条命令

先用 `tenmin ocr` 认出简体字幕，再把它当手传 SRT 交给 `tenmin run` 出片（项目要先 `tenmin init` 建好）。
下面以《才女的侍从》第 12 集为例，换片源只改 `V`、项目名和集号：

```bash
V="/Users/portz/Downloads/Video/[ANi] 才女的侍從 在滿是高嶺之花的貴族學校暗中照顧（毫無生活自理能力的）學院第一大小姐 - 12 [1080P][Baha][WEB-DL][AAC AVC][CHT].mp4"

uv run tenmin ocr "$V" -o work/saijo/srt/ \
  && uv run tenmin run saijo --episode 12 \
       --srt "work/saijo/srt/$(basename "$V" .mp4).zh-Hans.srt" --video "$V"
```

- 第一段约 3～4 分钟，产出 `work/saijo/srt/<片源名>.zh-Hans.srt`；第二段登记第 12 集并跑完 9 个阶段，
  成片在 `work/saijo/07_render/E12.mp4`，解说方案在 `work/saijo/out/E12.解说方案.md`（需要 LLM 的 key）。
- 整条命令可以重复跑：字幕已存在就跳过 OCR（手改过的不会被冲掉），后面各阶段按新鲜度复用。
- 跑完用 `uv run tenmin inspect saijo --episode 12` 看片头曲 / 片尾曲区间，不对就在那一集填上
  `op_range` / `ed_range`，再 `uv run tenmin run saijo --episode 12 --force`。
- 不想中间落一份 SRT 的话，也可以在那一集写 `hardsub: true`、不传 `--srt`，直接
  `uv run tenmin run saijo --episode 12 --video "$V"`（见上面「上手：一集带硬字幕的片源」）。

## translate 阶段：中文字幕 + 累积术语表

**只对 `source == "asr"` 的集真的翻译**（判据是那个字段，不做语言检测）。自带字幕的片源
（`source == "srt"`）本来就是观众读得懂的语言，这一阶段在磁盘上留不下任何痕迹——连 `zh/`
目录都不会建。画面 OCR 来的集（`source == "ocr"`）**不调 LLM**：认出来的字幕繁转简之后原样
交付成 `zh/E{NN}.zh.json` 与 `out/E{NN}.zh.srt`，不碰累积术语表，也不需要 API key。
（例外：`tenmin run` 只要本次要跑的阶段里有 translate，就会先把 LLM 客户端建出来，所以单跑
`--only translate` 时还是得配好 key；正常跑全链路时 script 阶段本来就要 key，没有区别。）

产物：

| 路径 | 是什么 |
|---|---|
| `work/<slug>/zh/E{NN}.zh.json` | 逐条译文（中间产物，带 id，对齐校验就盯它） |
| `work/<slug>/out/E{NN}.zh.srt` | **中文字幕交付物**，能直接拖进播放器 |
| `work/<slug>/zh/glossary.json` | **项目级**累积术语表（不带集号），日语原文 → 中文 |

累积表是跨集对齐译名用的：E02 的翻译调用会把 E01 积下的表当输入塞回去（「这些已经定了，
照用」），冲突时**累积的那个赢**——第 5 集换个写法会让成片看起来像换了个角色。它同时会被
**script 阶段的 prompt 读进去**，所以字幕里的人名和解说稿里的人名是同一套。

机器译错了要能盖掉它：在 `project.yaml` 里手写 `glossary`，**手写的赢**。

```yaml
glossary:
  リディア: 莉迪亚
```

`zh/glossary.json` 是 script 阶段的新鲜度输入，所以它的内容真变了才会刷 mtime
（否则一次 10 集的批处理会把前几集刚写好的解说稿全部判旧、下次白付好几次 LLM 费）。

生肉路径下**必须有明确的 OP/ED 区间**（见下一节）：片尾字幕推断的全部判据都是
「字幕组打在屏幕上的文字」特征（`©`、`作曲：`、`製作委員会`、人名罗列），而语音转写一条
都不会产出——它把主题曲**歌词**转成了正常对白。有 2 集及以上素材（或容器带章节）时，默认的 `credits.auto_detect: true` 会自动跨集对齐音频并写回 `op_range` / `ed_range`；若只有单集且无容器章节，请务必手填区间，否则解说稿会拿主题曲歌词当剧情素材。

## 标注 OP / ED、下集预告与固定剔除区间

> **免截图自动检测已默认开启（`credits.auto_detect: true`）**：当有 2 集及以上素材（或单集容器自带章节标记）时，`tenmin import` 与 `tenmin run` 会自动通过**容器章节 + 跨集音频自相似对齐**锁定每集 `op_range` / `ed_range`，并通过章节与原始字幕锚点自动识别片尾 `preview_range`（下集预告）同时保留正片 C 段；若有片头 `0–5` 秒电视台/运营商信息，可在 `credits.exclude_ranges: [[0, 5]]` 配置零容忍硬剔除。完整优先级与配置示例见 **[使用手册第 6 节](docs/user-guide.md#6-oped下集预告c-段保留与台标剔除配置)**。

`ingest` 消费 `op_range` / `ed_range` 时的三级回退关系如下（前置自动匹配写回 `episodes[].op_range` / `ed_range` 后即命中第 1 级），**越靠前的优先**：

```yaml
show: 我是不才恶女
slug: akujo

credits:
  # 第 2 级：项目级手填，整季形态一致时只填这一处
  default_op_range: [300, 390]
  # ED 终点写 null = 到片尾（片长逐集不同，而 ED 起点通常是稳定结构）
  default_ed_range: [1290, null]

episodes:
  - number: 7
    srt: srt/E07.srt
    # 第 1 级：逐集手填，这集 OP 位置跟别集不一样
    op_range: [181, 260]
  - number: 8
    srt: srt/E08.srt
    # 什么都不填 → 第 3 级：从 staff 行自动推断
```

第 3 级的自动推断**不可靠**：它靠「把认出来的 staff 行聚成簇」反推，字幕组不打
staff 行、OP 位置异常时会静默返回 `None`。用 `tenmin inspect` 看实际生效的是哪一级：

```bash
uv run tenmin inspect akujo --episode 1
#   片头曲：(281.0, 368.0)（逐集手填）
#   片尾曲：(1354.0, 1429.95)（项目默认）
```

**手填区间不只是省事，它还会收紧 staff 行的识别窗。** 没有手填值时，识别 staff
行的激进规则（人名罗列、拉丁字母占比、有歧义的中文 staff 关键词）在「片头 0-300 秒
+ 片尾最后 80 秒」这个**盲窗**里生效 —— 于是 OP 开得晚的集会漏判 staff 行（它跑到
300 秒之后了），而片头的正常台词反倒会被误判成 staff。填上区间之后窗就是区间本身，
两个方向同时变好。实测一集真实素材：接住了 3 条落在 300 秒之后的 staff 行
（`副监督 野吕纯恵` / `监督 山崎みつえ` / `制作 ふかな悪女作委员会`），另有 5 条像
`此花同学 早安`、`欢迎回来 伊月` 这样的真台词不再被误判。

代价是**填错会在你填的区间内误判**，所以填完跑一次 `--only ingest` 再 `inspect`
核对一下分类计数。另外 `show` 必须写成真实剧名（简体）：标题卡（`《我是不才恶女》`
这种）是靠「书名号内容与剧名的字符重合率」认出来的，`show` 留着 `tenmin init` 写的
占位符会让这条规则完全失效。

## 阶段与产物

| 阶段 | 产物 | 是否调 LLM |
|---|---|---|
| ingest | `01_dialogue/E{NN}.dialogue.json` | 否（可能先跑一次画面 OCR 或语音转写，见上文四岔） |
| translate | `zh/E{NN}.zh.json`、`out/E{NN}.zh.srt`、`zh/glossary.json` | 只对 `source == "asr"` 的集调 LLM；`ocr` 的集直通交付，不调 |
| signals | `02_signals/E{NN}.signals.json` | 否 |
| events（可选） | `02_signals/E{NN}.events.json` | 是，缓存有效时复用 |
| script | `03_script/E{NN}.script.json` | **是** |
| docgen | `out/E{NN}.解说方案.md`、`out/E{NN}.narration.txt` | 否 |
| voice | `04_voice/E{NN}/chunk_*.mp3`、`04_voice/E{NN}.voice.json` | Edge-TTS 逐句配音，记录每段真实时长 |
| alignment（可选） | `04_voice/E{NN}.alignment.json` | 有候选且缓存未命中时调用，按解说字幕匹配同集对白 |
| timeline | `05_timeline/E{NN}.timeline.json`、`05_timeline/E{NN}.ass` | 按真实配音时长重算画面时间轴，生成硬字幕 |
| audio | `06_audio/E{NN}.mixed.m4a` | 旁白盖在原声之上，旁白期间原声压低 |
| render | `07_render/E{NN}.mp4` | 一次编码完成切片、拼接、烧字幕、挂音轨 |
| check（可选） | `08_check/E{NN}/results.json`、`report.html`、`frames/` | 否；本地 ONNX 图片评级，仅报告候选 |

制作阶段通常按 mtime 跳过已是最新的产物；events 校验输入摘要和台词证据，script 也核对上次使用的事件；check 验证视频、模型、采样身份和缓存完整性。
`--force` 强制重跑；自动补算的 events 和 alignment 仍复用有效缓存。单改检查阈值仅重建报告。

## 测试

```bash
uv run pytest -q                              # 默认：全部离线，不联网
uv run pytest -m llm                          # 真调 LLM 出快照（需 API key）
uv run pytest -m generalize                   # 泛化复验（需自备 SRT）
uv run pytest -m render     # 真跑渲染链路，需要真视频 + libass 版 ffmpeg
uv run pytest -m asr        # 真跑语音转写，需要 --extra asr + 真视频
TENMIN_OCR_SAMPLE_VIDEO=<片源> uv run pytest -m ocr   # 真跑画面 OCR，需要 macOS + --extra ocr + 硬字幕片源
```

## 已知限制

- **位图字幕轨（Blu-ray PGS / DVD VobSub）走不通**：上面第 2 条分枝只判「有没有字幕轨」，
  判不了「是不是文本」，于是位图轨会走进抽取路并在 ffmpeg 的跨族转码守卫上失败。会报一句
  中文提示（手传 `--srt`，或换一个没有字幕轨的片源让它走语音转写），但**不会自动回落到
  语音转写**——位图轨是能 OCR 的，悄悄换成听写等于把更好的素材丢了。声明了硬字幕时提示会改成
  「手传 `--srt`，或去掉字幕轨让它走画面 OCR」，同样不自动换路。
- 画面 OCR 只支持 macOS（Apple Vision），只认画面底部、水平居中的字幕；字幕在画面顶部或
  竖排的片源认不出来。变形宽高比（SAR ≠ 1，比如部分 DVD 源）没有专门处理。
- 行尾单个 `.` / `。` 会被当成识别错的省略号改成 `…`（Vision 常把 `…` 认成一个点）。
- 手传一份**日语** SRT（或软字幕轨恰好是日语）时 translate 不会跑，而且那份对白还会被
  繁转简改字。判据是 `source` 字段而不是语言检测。
- `work/<slug>/project.yaml` 的 `render:` 配置是整个 project 共享的，不支持按集覆盖。
- 源视频自带的原生硬字幕（某些片源有）在画面底部，某些时间点会跟 tenmin 烧的字幕重叠。

## 路线图

- **v1**（已完成）SRT → 对照表 + 配音文本
- **v2**（已完成）Edge-TTS 配音 + ffmpeg 切片拼接 + 混音 + 烧硬字幕 → 1920x1080 mp4
- **v3**（已完成）mlx-whisper 语音转写支持生肉 + `translate` 阶段交付中文字幕
- **v3.1**（本版）画面硬字幕 OCR（Apple Vision）作为对白轨的第四条来源；`tenmin ocr` 脱离项目批量识别，默认繁转简
- **v3.2**（已完成）最终成片本地内容检查 + 独立 `tenmin check-content`，输出截图与评级报告
- **v4** 本地 Web GUI（`script.json` 可视化编辑器）
- **v5** PySceneDetect + CLIP 视觉索引，整季 12 集压到 10 分钟
