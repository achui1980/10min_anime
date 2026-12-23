# 下集预告剔除与 ED 后 C 段保留设计规格（Next-Episode Preview Exclusion & C-Part Preservation）

## 1. 背景与目标

番剧单集片尾在 ED（片尾曲）开始后通常包含三类完全不同的内容结构：
1. **片尾曲（ED）**：已由 `ed_range` 识别（手填、参考截图或跨集音频自动对齐）。
2. **ED 后正片（C 段 / Post-credits Scene）**：紧接在 ED 之后（或提前插入的特殊 ED 之后）的正片剧情，对主线或结尾反转至关重要，**必须完整保留**。例如本地实测《学生会也有洞》E10（ED 在 `1040–1130s`，`1130–1420.9s` 为 5 分钟正片 C 段）、《乱世千金》E03/E08/E11（ED 结束后、`下一集` 之前有 5–15 秒正片剧情）、《恶女》E11（ED 后 `1417–1428s` 为反派悬念正片，无下集预告）。
3. **下集预告（Next-Episode Preview）与片尾底卡**：位于正片/ED 最末尾（常见 5s / 15s / 30s），介绍下一集内容，不属于本集剧情，**应当从对白翻译、高能信号、解说对白输入与视频选段中彻底剔除**。

此前管线存在两处缺口：
- 不能把 `ed_range` 盲目拉到片尾 EOF，否则会把 C 段误裁；而免截图跨集音频对齐精准停在真实 ED 结束点（如《FX战士久留美》E01–E11 的 `1400.5s`）后，末尾 `1400.2–1425.1s` 的下集预告小课堂便留在 `ed_range` 之外，其角色台词作为普通 `dialogue` 进入翻译与解说脚本。
- 在《FX战士久留美》E01–E11 原始字幕中，下集预告带有括号集号标题卡（如 `(第十一話 全都得自己負責吧)`），但 `ingest/clean.py::extract_prefix` 在构建对白轨前直接剥除了括号集号前缀，导致下游丢失了下集预告的明确锚点证据。

### 设计目标
1. **精准剔除下集预告、零误伤 C 段**：区分「ED 后正片 C 段」与「片尾下集预告」，确保 C 段对白与画面完整保留，而下集预告不参与翻译、信号提取、解说写稿与画面裁剪。
2. **显式可调与严格人工优先级**：配置支持逐集 `EpisodeConfig.preview_range` 与项目级 `CreditsConfig.default_preview_range`（均支持 `[start, end]` 或 `[start, null]` 直达片尾），人工指定永远高于自动检测；自动检测结果同样显式写回 `project.yaml`，便于人工审阅或微调。
3. **全片源覆盖（含首次生肉 OCR/ASR）**：既支持在 `tenmin import` 与 `tenmin run` 前置阶段从容器章节或现成字幕预检，也支持在 `ingest` 阶段拿到首次生成的软字幕/OCR/ASR 原始字幕后兜底检测并同步写回。
4. **存量项目零扰动**：未配置/未检出 `preview_range` 时，所有阶段 `.config/` 切片保持逐字节不变；即使写入了 `preview_range`，也仅进入 `ingest` 阶段切片，绝不无故触发 `timeline` / `audio` / `render` 重跑。

### 非目标（YAGNI）
- 不引入新的 `LineKind` 枚举值（不改动 `translate`、`factual_evidence` 等模块对 `LineKind` 的既有穷举契约），下集预告内的字幕行统一归入既有非对白类别 `kind="credits"`。
- 不依赖 LLM 判断下集预告，保持纯本地确定性规则与容器元数据检测。

---

## 2. 配置、数据模型与三级优先级

### 2.1 配置字段（`src/tenmin/config.py`）
- **`EpisodeConfig.preview_range: tuple[float, float | None] | None = None`**：
  - 复用 `CreditsConfig._validate_open_credit_range` 校验规则：`start >= 0`，`end` 允许 `None`（代表直达本集片尾 `duration`）或 `end > start` 的有限浮点数（禁止 `bool` 与 `nan`/`inf`）。
  - 注释与 `tenmin init` 示例模板同步补充 `preview_range` 说明。
- **`CreditsConfig.default_preview_range: tuple[float, float | None] | None = None`**：
  - 同样使用 `_validate_open_credit_range` 校验，供全剧下集预告时间窗固定时一次性项目级配置。
- **自动检测开关**：继续复用 `CreditsConfig.auto_detect: bool = True`（不额外拆第二个布尔开关）。

### 2.2 阶段配置切片兼容（`src/tenmin/config_slices.py`）
- 在 `_episode_payload(episode, *, stage: str)` 中：
  - 当 `episode.preview_range is None` **或** `stage != "ingest"` 时，从序列化字典中删除 `"preview_range"` 键。
  - 效果：① 存量项目（`preview_range=None`）升级后所有阶段切片 SHA-256 逐字节不变；② 自动写回或人工修改 `preview_range` 只更新 `.config/E{NN}.ingest.json`，若 `01_dialogue/E{NN}.dialogue.json` 实际未变则下游零重跑，即使变了也不会让无关的 `timeline`/`audio`/`render` 因 `EPISODE` 切片变动白跑。
- 在 `slice_payload` 中：
  - 当 `cfg.credits.default_preview_range is None` 时，从 `dumped["credits"]` 中删除 `"default_preview_range"` 键，确保存量默认 `ingest` 切片基线摘要完全不变。

### 2.3 对白轨模型（`src/tenmin/models.py`）
- `DialogueTrack` 新增可选字段：
  ```python
  preview_range: tuple[float, float] | None = None
  ```
  默认值为 `None`，存量 `01_dialogue/E{NN}.dialogue.json` 反序列化完全兼容。

### 2.4 优先级链（严格单向）
对任意目标集 `episode`（已知正片时长 `duration > 0`）：
1. **逐集人工指定**（`episode.preview_range` 非 `None`）：按 `normalize._resolve_manual_range(episode.preview_range, duration)` 解析（`end is None` 解析为 `duration`，超界夹紧到 `duration`；若 `start >= resolved_end` 则视为该集无效并忽略）。只要 `episode.preview_range` 在 `project.yaml` 中已填（非 `None`），自动检测绝不覆盖该字段。
2. **项目级默认区间**（`cfg.credits.default_preview_range` 非 `None`）：逐集未填时，按 `_resolve_manual_range(cfg.credits.default_preview_range, duration)` 解析；当 `cfg.credits.default_preview_range` 已配置（非 `None`）时，自动预告检测跳过、不写回逐集 `preview_range`，保留项目级默认的统一调控能力。
3. **自动检测**（上述两级均为 `None` 且 `cfg.credits.auto_detect=True`）：
   - **3a. 容器章节标记优先**（`audio_themes.probe_chapters`）；
   - **3b. 原始字幕锚点检测次之**（`ingest/preview.py::detect_preview_range`）。
   - 自动检测结果的精度统一保留 **0.1 秒**（`round(t, 1)`，而非 `op_range`/`ed_range` 的整秒向下取整），防止紧贴在预告前 `0.1–0.4s` 结束的 C 段末句（如《学生会也有洞》E08 `1420.35s` 结束正片、`1420.44s` 进入 `下集預告`）被整秒取整误吞。

---

## 3. 自动识别规则设计

### 3.1 容器章节预告提取（`src/tenmin/ingest/audio_themes.py`）
扩展 `ChapterResult`：
```python
@dataclass(frozen=True)
class ChapterResult:
    op_range: tuple[float, float] | None
    ed_range: tuple[float, float] | None
    catalog_complete: bool
    preview_range: tuple[float, float] | None = None
```
- **标题匹配**：对章节标题做 `NFKC` + `strip()` + `casefold()`，按独立词边界匹配：
  - 英文：`preview`、`next episode`、`next time`、`trailer`（允许前后括号或标点包裹，拒绝词内子串）；
  - 中日文：`次回予告`、`次回预告`、`下集予告`、`下集预告`、`下集預告`、`下一集预告`、`下一集預告`，或完整标题恰好为 `予告` / `预告` / `預告`。
- **位置与时长约束**：
  - 将章节 `[start, end]` 夹紧到 `[0.0, duration]` 后，要求章节自身时长在 `[3.0, 90.0]` 秒内，且 `start >= max(duration * 0.5, duration - 300.0)`。
  - 同集命中多段预告章节时取最后一段。
- **终点直达片尾规则**：
  - 检查该预告章节之后是否还存在标题匹配正片结构词（如 `Part C`、`C-Part`、`Cパート`、`本編`、`Epilogue`）且时长 `>= 5.0s` 的后续章节；
  - 若**不存在**后续正片章节（绝大多数番剧的常规布局，预告后仅剩 `Endcard`/`Sponsor` 或直接 EOF），将 `preview_range` 终点延伸至 `round(duration, 1)`；否则保留该预告章节自身的 `(round(start, 1), round(end, 1))`。

### 3.2 原始字幕锚点检测（新建 `src/tenmin/ingest/preview.py`）
提供纯函数入口：
```python
def detect_preview_range(
    cues: Sequence[RawCue],
    *,
    duration: float,
    episode: int | None = None,
    ed_range: tuple[float, float] | None = None,
) -> tuple[float, float] | None:
```
必须在 `clean.extract_prefix` 剥除括号标题**之前**基于 `RawCue` 序列（文本先经 `clean.to_simplified` 繁转简与 `NFKC` 归一，便于统一匹配繁简与全半角）运行：

1. **前置片长与片尾搜索窗守卫**：
   - 若 `duration < 180.0`（短视频/PV/测试桩）或 `not cues`，直接返回 `None`。
   - 基础片尾窗下界：`tail_floor = max(duration * 0.75, duration - 60.0)`（TV 番剧下集预告均位于片尾最后 60 秒内）。
   - 若已知常规片尾 `ed_range`（满足 `ed_range[0] >= duration * 0.5` 且 `ed_range[1] < duration - 2.0`），进一步收紧下界：`tail_floor = max(tail_floor, ed_range[1] - 1.5)`，绝不跨入 ED 或 ED 之前的正片。
   - 仅考察 `cue.start >= tail_floor` 且 `cue.start < duration` 的候选 cue（同时跳过已被判定为纯职员表 `credits.is_credits` 但不含预告词的 staff 行）。

2. **两类高置信度锚点（按时间先后扫描，优先保证零误伤 C 段）**：
   - **锚点 A — 显式下集预告宣告词**：
     - **A1（明确「预告」标题）**：单行文本（去首尾括号/书名号/空白后）匹配 `^(?:第\s*[一二三四五六七八九十百零〇两\d]+\s*[集话回]\s*)?(?:下[一]?[集话回]|次回)\s*预告(?:[：:\s「『【(（].*)?$`（例如 `下集预告`、`（下集预告）`、`次回予告`）。
     - **A2（末尾标题宣告短句）**：`cue.start >= duration - 45.0` 时，单行文本长度 `<= 28` 字符、不以问号（`?`/`？`）结尾，且匹配：
       - `^(?:下[一]?[集话回]|次回)\s*(?:[，,、：:「『【《].+|[^\s，,。！？!?]{1,12})$`（如 `下一集，少女们的相遇`、`下集「狐狸之乡」`、`次回、猫猫と…`），或
       - `^第\s*[一二三四五六七八九十百零〇两\d]+\s*[集话回]\s*(?:下[一]?[集话回]|次回)\S*$`（如 `第57话 下集问题重重`）。
       - 排除普通对话句式（如 `下一集漫画`、`下集再说`、`下回分解` 等不含标题分隔或常见口语动词短语，具体在实现中以负向词排除 `漫画|动画|杂志|节目|小说|再|见|继续|待续`）。
     - **边界规则（C 段铁律）**：命中锚点 A 时，**起点直接取 `round(cue.start, 1)`，绝不向前倒推吞并前面的台词**，终点取 `round(duration, 1)`。这保证《乱世千金》E03/E08/E11 与《学生会也有洞》E04/E06/E08/E10 中紧挨在 `下一集` / `下集预告` 之前的正片 C 段 100% 保留。

   - **锚点 B — 精确「下一集集号」标题卡（有声预告小剧场模式）**：
     - 仅当 `episode is not None` 时启用。
     - 检查候选 cue 的各行（含括号包裹行，如 `(第十一話 全都得自己負責吧)` 或双行 `(第二話)\n(有槓桿就沒問題)`）是否匹配独立集号标题行：
       `^[（(【「『\s]*第\s*([一二三四五六七八九十百零〇两\d]+)\s*[集话回](?:[）)】」』\s：:，,、].*|$)`，且整行去掉括号后长度 `<= 24` 字符、不含句末语气助词/问号（避免角色台词如 `"我从第一集就觉得不对劲！"` 误中）。
     - 将捕获的中文数字或阿拉伯数字解析为整数 `num`（支持 `1–999`，含 `十`、`十一`、`二十`、`二十一`、`百` 等标准中文数词），**严格要求 `num == episode + 1`**。
     - **边界回溯规则**：当命中 `num == episode + 1` 的下集标题卡 cue（记为 `anchor_idx`）时，说明当前处于像《FX战士久留美》E01–E11 那样的「ED 后有声预告小课堂 + 叠加下集标题卡」段落：
       - 回溯左边界下限 `cluster_floor`：若已知常规片尾 `ed_range`（`ed_range[0] >= duration * 0.5` 且 `ed_range[1] <= cues[anchor_idx].start + 1.5`），则 `cluster_floor = max(tail_floor, ed_range[1] - 0.5, cues[anchor_idx].start - 30.0)`；若 `ed_range` 未知，则不向前跨 cue 回溯（直接取 `cues[anchor_idx].start`），防止在未知 ED 结束点时误吞 C 段！
       - 在已知 `ed_range` 时，从 `anchor_idx` 向前扫描满足 `prev.start >= cluster_floor` 且相邻间隔 `curr.start - prev.end <= 2.0` 秒的连续紧凑台词簇，取簇首 `first_cue.start`。
       - 返回 `(round(first_cue.start, 1), round(duration, 1))`。
       - 验证效果：《FX战士久留美》E01–E11 全部从 `1400.2s`（或 `1400.7s`）精准覆盖至 `1425.1s`（连同末尾 `1415.2s` 插画底卡一并剔除）；大结局 E12 因无 `第十三話` 返回 `None`，完整保留正片收尾。

   - 若同一集同时存在锚点 B 与更晚的锚点 A（例如有声预告小剧场开头出现 `(第十一話)`、末尾又说 `下集待续`），按更早的合法预告起点取并集直达 `duration`（即对所有命中的候选区间取最小 `start`）。

---

## 4. 管线、导入与下游全链路接入

### 4.1 `ingest/normalize.py`：对白轨构建与 C 段保护
1. `build_track` 签名新增可选参数：
   ```python
   def build_track(
       cues: list[RawCue],
       *,
       episode: int,
       duration: float,
       source: DialogueSource = "srt",
       cfg: IngestConfig = DEFAULT_INGEST,
       credits_cfg: CreditsConfig = DEFAULT_CREDITS,
       op_range: tuple[float, float] | None = None,
       ed_range: tuple[float, float] | None = None,
       preview_range: tuple[float, float | None] | None = None,
   ) -> DialogueTrack:
   ```
2. **两步法确定 `resolved_preview`**（确保 `preview_range` 绝不干扰 `op_range`/`ed_range` 的盲窗推断）：
   - 第一步：完全按原有逻辑解析 `manual_op` / `manual_ed`、跑 `in_credit_window` 分类每条字幕并运行 `find_credit_ranges` 得到最终 `(op_final, ed_final)` —— **保证在无预告集上与改动前逐字节等价**。
   - 第二步：解析预告区间：
     - 若传入了 `preview_range` 或 `credits_cfg.default_preview_range`（即人工逐集或项目级默认），经 `_resolve_manual_range` 解析为 `resolved_preview`；
     - 否则若 `credits_cfg.auto_detect` 为真，调用 `detect_preview_range(cues, duration=duration, episode=episode, ed_range=ed_final)` 得到 `resolved_preview`。
   - 第三步：若 `resolved_preview` 非 `None`（记 `(p_start, p_end)`），遍历生成的 `lines`：凡中点 `(line.start + line.end) / 2.0` 落在 `[p_start, p_end]` 内的行，若 `line.kind != "noise"`，统一改标为 `line.kind = "credits"`。使用**中点判定**配合 `0.1s` 精度，确保紧贴在 `p_start` 之前结束的 C 段末句绝不被误标。
   - 将 `preview_range=resolved_preview` 写入返回的 `DialogueTrack`。

### 4.2 `pipeline.py`：前置预检 + `ingest` 内兜底回写
1. **YAML 写回辅助扩展**：
   - `_write_back_episode`、`_write_credit_ranges` 与 `register_episode` 支持可选 `preview_range: tuple[float, float] | None = None`。
   - 新增轻量专用写回函数 `_write_preview_range(yaml_path: Path, number: int, preview_range: tuple[float, float]) -> bool`：经 `ruamel.yaml` round-trip 检查磁盘上该集 `preview_range` 仍为 `None` 时写入 flow 风格 `[start, end]`（保留 1 位小数，如 `[1400.2, 1425.1]`），保留注释、缩进与其他键值。
   - `register_episode` 保持既有 `op_range`/`ed_range` 成对校验契约（`allow_single_range=False` 时单给一半 `op_range`/`ed_range` 仍抛 `ValueError`）；`preview_range` 独立校验（非 `None` 时满足 `0 <= start < end`），仅在目标集磁盘上 `preview_range` 为空时写入。
2. **阶段 A（`auto_match_credits` 前置检测）**：
   - 当 `cfg.credits.auto_detect` 为真且 `cfg.credits.default_preview_range is None` 时，对本次运行的目标集 `numbers` 中 `ep.has_source` 且 `ep.preview_range is None` 的集：
     - 若 `probe_chapters` 已检出 `chapter.preview_range`，采用章节结果（来源标为 `章节标记`）；
     - 否则若该集此时已有可直接读取的字幕文件（手传 `ep.srt` 存在，或 `paths.ocr_srt(ep.number)` / `paths.asr_srt(ep.number)` 缓存可用且不旧于源视频），解析 `RawCue` 并结合本轮已知/刚检出的 `ed_range` 调用 `detect_preview_range`（来源标为 `字幕锚点`）。
     - 检出合法区间后写回 `project.yaml`，打印清晰摘要（如 `E10：下集预告 1400.2–1425.1 秒（字幕锚点），已写入 project.yaml`），并重新 `load_project`。
3. **阶段 B（`run_ingest` / `_run_ingest_corrected` 首次生肉兜底写回）**：
   - 对于首次运行生肉视频（此前无现成 SRT，字幕由 `ingest` 阶段当场抽软字幕、跑 OCR 或跑 ASR 生成）的集：
   - `build_track` 传入 `preview_range=ep.preview_range`，内部已在首次生成 `DialogueTrack` 时直接算出 `track.preview_range` 并把预告台词标为 `credits`（当前这次运行立即生效，无需跑第二遍 `ingest`）。
   - 若 `ep.preview_range is None`、`cfg.credits.default_preview_range is None`、`cfg.credits.auto_detect` 为真且 `track.preview_range is not None`：
     - 调用 `_write_preview_range(cfg.root / "project.yaml", ep.number, track.preview_range)` 补写回 `project.yaml` 并打印摘要；
     - 同步更新内存 `ep`（重读 `load_project`）并重写该集的 `.config/E{NN}.ingest.json` 切片，然后再由外层 `run_pipeline` 记录 `.config/ingest.done` 完成戳 —— **确保下次普通 `tenmin run` 不会因为刚写回的 `preview_range` 把刚跑完的 `ingest` 误判为过期重跑**。

### 4.3 `importer.py`：目录批量导入与 `--dry-run` 零写入预览
- `SOURCE_LABELS` 新增 `"subtitle_anchor": "字幕锚点"`（章节沿用 `"chapter": "章节标记"`）。
- `RangePreview` 新增可选字段：
  - `preview_range: tuple[float, float] | None = None`
  - `preview_source: str | None = None`（`"chapter"` / `"subtitle_anchor"` / `"manual"` / `"default"`）
  - `write_preview: tuple[float, float] | None = None`
- 在 `build_import_plan` 中（纯内存、零磁盘写入）：
  - 若目标集无预设 `preview_range`、`cfg.credits.default_preview_range is None` 且 `cfg.credits.auto_detect` 为真：优先取 `_auto_detect_sides` 中已探测的容器章节 `preview_range`，否则若有配对 SRT（或可用缓存 SRT），基于解析出的 `RawCue` 与该集确定的 `ed_range` 调用 `detect_preview_range`；
  - 将待写入结果存入 `RangePreview.write_preview`，在 `render_preview` 中紧随 OP/ED 展示（如 `下集预告: 23:20–23:45 [字幕锚点]`），未检出时不额外刷屏。
  - 用户确认进入 `apply_import_plan` 后，随 `register_episode(..., preview_range=preview.write_preview)` 一并写入 `project.yaml`。

### 4.4 下游四处消费点统一接入
1. **`translate`（`src/tenmin/translate/lines.py`）**：无需改代码 —— 预告台词在 `ingest` 中已标为 `kind="credits"`，`select_translatable` 与 `passthrough_track` 只取 `SPEECH_KINDS`（`dialogue` / `monologue`），自动跳过翻译与中文字幕导出。
2. **`signals`（`src/tenmin/signals/gaps.py` & `density.py`）**：
   - `find_silent_gaps` 与 `_bucket_runs` 的 `blocks` 列表从 `(track.op_range, track.ed_range)` 扩展为 `(track.op_range, track.ed_range, track.preview_range)`，挖除下集预告区间内的静音间隙与高密度语速桶。
3. **`script` 与 `validate`（`src/tenmin/script/single.py` & `validate.py`）**：
   - `build_dialogue_block` 与 `build_screen_text_block` 自动跳过 `kind="credits"`，预告台词与下集标题卡均不进入 LLM 提示词。
   - `single.py::build_credits_block(track)` 在片头曲、片尾曲之后，若 `track.preview_range` 非空，追加一行：
     `- 下集预告：{fmt(start)} - {fmt(end)}（禁止选用）`
   - `validate.py::_reject_reason` 将 `("下集预告", track.preview_range)` 加入禁区重叠检查列表：任何与 `preview_range` 重叠率 `>= CREDITS_OVERLAP_MAX_RATIO`（`0.5`）的 `clip` 直接丢弃并产出与 OP/ED 同格式的修复警告。
4. **`cli.py::inspect`（`src/tenmin/cli.py`）**：
   - 在 `tenmin inspect` 的区间展示三元组中加入 `("下集预告", track.preview_range, ep_cfg and ep_cfg.preview_range, cfg.credits.default_preview_range)`，与片头曲、片尾曲统一调用 `credit_range_source` 展示实际生效区间及来源标签（未检出时显示 `None`）。

---

## 5. 容错与边界保证

1. **C 段零误伤优先**：
   - 锚点 A（`下集预告` / `下一集，…`）永不向前吞并前置对白；
   - 锚点 B（`第 {N+1} 話`）必须同时满足「集号精确等于 `episode + 1`」且「已知常规片尾 `ed_range` 作为回溯左护栏」，缺任一条件均不向前跨句吞并。
2. **大结局与无预告集安全跳过**：季终集（如《FX战士久留美》E12、《药屋少女的呢喃 S3》E12）及纯悬念结尾集（如《恶女》E11）返回 `preview_range=None`，不写任何多余配置，行为与改动前完全一致。
3. **手动覆盖绝对优先**：用户随时可在 `project.yaml` 中将某集的 `preview_range` 改为自定义 `[start, end]`、`[start, null]`，或通过 `credits.auto_detect: false` 关闭自动检测；管线检测到磁盘已有非空 `preview_range` 绝不覆写。
4. **编码与原子写入卫生**：所有文件读写遵守 `tests/test_source_hygiene.py`（显式 `encoding="utf-8"`、原子落盘经 `tenmin.atomic`、`src/` 内无 `assert`、注释无行号自引用或内部任务编号）。

---

## 6. 测试与验证计划

1. **识别规则单测（`tests/test_preview_detection.py`）**：
   - 锚点 A：`下集预告`、`（下集预告）`、`次回予告`、`下一集，少女们的相遇`、`下集「狐狸之乡」`、`第57话 下集问题重重` 精准命中且**不向前吞并**紧邻其前 `0.3s–1.0s` 的 C 段对白；
   - 负向防误伤：正片/C 段台词如 `"下一集漫画什么时候出？"`、`"下次再见"`、`"我从第一话就知道了"`、大结局 E12 均返回 `None`；
   - 锚点 B：`(第十一話 全都得自己負責吧)` + 前置紧凑 15s FX 小课堂台词簇在 `episode=10, ed_range=(1310.0, 1400.5)` 下完整回溯至 `1400.2s` 直达 `duration`，且不越过 `ed_range`、不误吞隔开 5s 空隙的前置 C 段；`ed_range=None` 时不盲目向前跨句吞并；中文数字解析覆盖 `二`、`十`、`十一`、`十二`、`二十`、`二十四`、`百` 等。
   - 容器章节：`Preview` / `次回予告` 章节延伸至 `duration`，以及预告章节后仍有 `Part C` 正片章节时保留原章节终点。
2. **数据模型、配置与切片测试（`tests/test_config.py`, `tests/test_config_slices.py`, `tests/test_normalize.py`）**：
   - `EpisodeConfig.preview_range` 与 `CreditsConfig.default_preview_range` 合法/非法区间校验（含 `[1400.0, null]` 开区间）；
   - 默认配置切片 SHA-256 基线不变；设置 `preview_range` 仅改变 `ingest` 切片，不改变 `timeline`/`audio`/`render` 切片；
   - `build_track` 中三级优先级（逐集手填 > `default_preview_range` > 自动检测）、中点判定保护紧邻 C 段末句、预告行标为 `credits` 且不影响 `op_range`/`ed_range` 推断。
3. **下游全链路与管线/导入集成测试（`tests/test_signals.py`, `tests/test_validate.py`, `tests/test_single.py`, `tests/test_pipeline_auto_credits.py`, `tests/test_importer.py`, `tests/test_cli.py`）**：
   - `signals` 静音间隙与语速高密度桶避开 `preview_range`，保留 C 段高能信号；
   - `script/single.py` 的 `build_credits_block` 渲染 `- 下集预告：...（禁止选用）`，`validate.py` 丢弃重叠 `>= 50%` 的预告 `clip` 并保留 C 段 `clip`；
   - `tenmin run` 前置写回与首次生肉 `ingest` 内兜底写回 `preview_range`（且二次运行 `ingest` 保持 fresh 不重跑）；
   - `tenmin import --dry-run` 零磁盘写入预览下集预告，确认后写回 `project.yaml`。
4. **本地真实番剧回归验证**：对本地 `fx`（E01–E12）、`niya`（E02–E11，重点核验 E03/E08/E11 C 段保留）、`seitokai`（E01–E12，重点核验 E08/E10 C 段保留）、`kusuriya3`（E01–E12）、`akujo`（E11 悬念 C 段保留）的真实 SRT 运行 `detect_preview_range` / `build_track` 对照核验。
