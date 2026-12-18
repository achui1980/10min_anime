# GUI OCR Frame Preview Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** GUI 在画面 OCR 时显示完整视频画面、字幕识别区域和真实帧时间，且不改变识别结果与 CLI 行为。

**Architecture:** 公共媒体层增加可选、非阻塞的帧时间观察；识别层发布任务作用域内的轮次事件。GUI 私有预览服务以最新请求覆盖和限频方式独立解码，经真实 PTS 校验后交给 GUI 线程显示。预览资源必须在原有 worker 完成及互斥锁释放之前收拢。

**Tech Stack:** 现有 Python、FFmpeg/ffprobe、PySide6、Fluent 控件；不新增依赖。

**Spec:** `docs/superpowers/specs/2026-12-18-gui-ocr-preview-design.md`

## Global Constraints

- 用户选择完整视频画面，而不是仅显示裁剪后的灰度 OCR 输入。
- 标题使用“最近处理画面”；显示“Vision 识别”或“RapidOCR 复识别”，画面与真实媒体时间成对发布。
- 每秒最多更新两次，以墙钟时间限频。只保留最新待处理请求和最新结果，不能积压每帧图片或每帧 Qt 事件。
- 最多一个预览解码在飞、一个最新请求待处理；识别回调和 GUI 线程不能同步等待解码。
- 公共 ingest/render 模块不能导入 Qt 或 GUI；GUI 未启用观察能力时，不启动额外预览子进程或线程，也不改变 CLI 输出和现有取帧行为。
- Vision 原有每帧字节、采样选择、时间戳数量校验、合帧顺序、文本过滤和 cue 时间必须保持不变。
- RapidOCR 仍只改变文本、每条取一次中点输入、空文本回落 Vision；不能以请求的中点代替实际帧时间。
- 预览不修改字幕、人工校对稿、缓存身份、配置切片或阶段新鲜度；不写截图文件，不新增 YAML 字段或 CLI 参数，不增加图像模型、网络请求或第三方依赖。
- 字幕区域按实际像素裁剪位置换算；`crop_bottom` 另标筛选下沿，不能误说成物理裁剪边界。
- 预览失败只使预览不可用，警告限量；OCR 自身帧数/时间戳不一致仍按原有规则报错。
- 停止请求立即停止接收新的预览工作；旧任务、旧轮次或停止后的迟到结果必须丢弃。
- 预览媒体子进程登记到当前任务媒体取消作用域；正常结束、失败、停止和关闭均须清理后才发出 `worker_finished`、释放全局锁。
- 保留一键制作 `only=None`、强制重跑默认关闭、可选 check、Fluent 导航、配置 round-trip、交付物、跨项目任务身份、登记前互斥、导入弹窗保护和停止/关闭语义。
- 不覆盖原 checkout 的用户修改；不运行付费 LLM、下载模型、整集 OCR 或长渲染；媒体工具缺失明确 skip。
- 不把合成事件、widget 截图或 offscreen 测试宣称为完整原生交互验收；记录启用前后的实际性能证据。

---

## Workspace and evidence

- [ ] 用户选择执行方式后，创建新的原生工作树 `gui-ocr-preview`；不要复用已合并的旧 GUI 分支。
- [ ] 安装该工作树自己的锁定环境，保留原 checkout `.venv`、extras 和证书；运行 `QT_QPA_PLATFORM=offscreen uv run pytest tests/ -q` 记录基线。
- [ ] 用本计划专属 SDD ledger 记录三个任务、跨任务接口、审查和验证；源码修改不进入原 checkout。

日常 pytest 与 pipeline 命令使用裸 `uv run`，禁止 RTK 包装；其他 shell 命令遵循项目 RTK 规则。改库 API、媒体命令前查 Context7 和实际安装版本；下文的时间关联约束优先于一个未经媒体验证的命令模板。

## File boundaries and selected strategy

采用**识别帧实际 PTS 观察 + 独立完整帧解码**，不重排或拆分现有识别滤镜。独立解码只能发布与被观察帧 PTS 一致的画面，取到邻近帧不能冒充对应帧。

1. `src/tenmin/ocr_observation.py`：无 Qt 的不可变观察数据、上下文作用域和非阻塞通知。
2. `src/tenmin/render/ffmpeg.py`：可选 stderr 行观察及帧序号/PTS 关联；默认参数路径与原行为一致。
3. `src/tenmin/ingest/{ocr,rapid}.py`：只在观察作用域启用时发布轮次与实际处理帧信息。
4. `src/tenmin/gui/ocr_preview.py`：最新请求/结果槽位、完整帧解码、独立资源所有权与任务级生命周期。
5. `src/tenmin/gui/widgets/ocr_preview.py`：比例绘图、区域叠加、真实时间与状态文案。
6. `src/tenmin/gui/{pipeline_worker,pipeline_controller,main_window}.py` 和 `widgets/task_status.py`：任务身份、轮询及安全收摊接线；不改 `pipeline.py` 或配置。

### Shared interfaces

`ocr_observation.py` 定义 frozen 数据对象：

```python
@dataclass(frozen=True)
class OcrRound:
    token: str
    video: Path
    pass_name: str  # "vision" / "rapid"
    source_width: int
    source_height: int
    crop_y: int
    crop_height: int
    filter_bottom: float | None  # 源画面 top-down 像素 y
    ffmpeg_path: str

@dataclass(frozen=True)
class OcrFrame:
    round: OcrRound
    index: int
    pts: float  # 已确认的源视频归零媒体时间

@dataclass(frozen=True)
class OcrRoundEnded:
    round: OcrRound
    status: str  # "finished" / "failed" / "stopped"

@dataclass(frozen=True)
class OcrPreviewWarning:
    round: OcrRound
    message: str
```

观察入口：`observe_ocr(sink: Callable[[object], None])` 上下文管理器、`observation_enabled() -> bool`、`publish_ocr(event: object) -> None`。通知只接受上述数据，sink 必须非阻塞；普通通知异常隔离，取消不能吞掉。上下文传播不新增全局 GUI 单例。

Task 2 定义 `PreviewImage(frame: OcrFrame, width: int, height: int, rgb: bytes)` frozen、`PreviewSnapshot(round: OcrRound | None, image: PreviewImage | None, status: str, warning: str | None)` frozen。

`OcrPreviewSession` 接口：`accept(event: object) -> None`、`poll() -> PreviewSnapshot`、`request_stop() -> None`、`close() -> None`。每个 worker 独享实例；`poll` 不发媒体请求。测试可注入 `decoder: Callable[[OcrFrame], PreviewImage]` 与 `clock: Callable[[], float]`，生产默认真实解码/单调时钟。调用者只在工作线程退出路径调用阻塞 `close`，不在 UI Stop handler 等待。

### Task 1: Real frame observation without changing recognition

**Files:**
- Create: `src/tenmin/ocr_observation.py`
- Modify: `src/tenmin/render/ffmpeg.py::run_raw_frames`
- Modify: `src/tenmin/ingest/ocr.py::recognize_cues`
- Modify: `src/tenmin/ingest/rapid.py::_midpoint_frame`, `refine_cues`
- Test: `tests/test_ocr_observation.py`, `tests/test_ocr_preview_media.py`
- Retain: `tests/test_ocr.py`, `tests/test_rapid.py`, `tests/test_render_ffmpeg.py`

**Consumes:** 原 rawvideo 回调、stderr 全文、原每条 Rapid 中点解码及上下文取消。
**Produces:** 上述观察对象/作用域；没有观察者时不传新媒体参数，不产生观察资源。

- [ ] **Step 1: Write failing observation and parity tests.** 先用实际纯数据观察，断言作用域外无通知、作用域结束不泄漏、sink 异常不破坏识别。关键语义测试：

```python
def test_round_and_frame_are_observed_only_in_scope(tmp_path):
    events = []
    round = OcrRound("r1", tmp_path / "v.mkv", "vision", 320, 180,
                     140, 40, 170.0, "ffmpeg")
    frame = OcrFrame(round, 7, 1.37)
    publish_ocr(frame)
    assert events == []
    with observe_ocr(events.append):
        publish_ocr(round)
        publish_ocr(frame)
        publish_ocr(OcrRoundEnded(round, "finished"))
    publish_ocr(frame)
    assert events == [round, frame, OcrRoundEnded(round, "finished")]
```

增加同一微型视频、固定 `_recognize` 测试替身下启用/不启用观察的识别输入 bytes、原命令、cue JSON 和 SRT 字节对照；使用真实媒体时间变化，不下载识别模型。

- [ ] **Step 2: Verify RED.** `uv run pytest tests/test_ocr_observation.py tests/test_ocr_preview_media.py -q`，记录缺少观察接口或帧关联的失败；修复 fixture 导入错误，不把语法错误当功能 RED。

- [ ] **Step 3: Add opt-in live timestamp association.** `run_raw_frames` 新可选 keyword `on_frame_time: Callable[[int, float], None] | None = None`，在原 `on_frame` 返回后才标记该 ordinal 已处理；stderr reader 解析 showinfo 的 `n/pts_time`。二者无论先后到达，只有序号匹配且处理完成才通知。不得在识别回调等待 stderr。额外关联缓存最多 64 个元数据条目，不保存图像；超出窗口或缺失关联只使观察不可用，原完整 stderr、末尾帧、非零退出、最终数量校验不变。通知在锁外且不得阻塞，保持每 ordinal 最多一次；只解析本解码输出的 showinfo，不把其它滤镜或重复行当新帧。

核心缓存策略是两个有界 ordinal 映射/集合，配对后删除；新增方法须分别测先 PTS 后处理、先处理后 PTS、重复、缺失、溢出和取消。默认 `None` 直接走原 reader/callback 行为。额外关联总量上限为 64，不是每张表各 64；通知的普通异常隔离，取消不得吞掉。轮次结束时已处理帧却没有成功关联通知，则通过 `OcrPreviewWarning` 报告一次，不更改原 CLI 日志；部分采样预览丢失不逐帧报警。

Vision 发布轮次、配对帧及 finally 结束事件；crop 信息沿用原取偶像素算式，原 `times = parse_showinfo_pts(stderr)` 和 strict zip 不改。Rapid 保留原 `_midpoint_frame` ndarray 返回契约与取帧次数；仅观察路径解析该次解码的真实 showinfo，按经媒体验证的 seek 时间轴换算，再发布对应帧。不能新增一份中点识别输入或根据 cue 中点直接填 `pts`。

- [ ] **Step 4: Verify GREEN and real timing.** `uv run pytest tests/test_ocr_observation.py tests/test_ocr_preview_media.py tests/test_ocr.py tests/test_rapid.py tests/test_render_ffmpeg.py -q`。微视频应包含非均匀帧间隔、可辨别的时间变化图案、非零容器起点和 Rapid 请求落在两帧之间；证明观察时间是实际选中帧时间。工具不可用明确 skip。若无法证实一种源的时间轴，报告该源预览不可用，不猜时间；原识别仍可完成。

- [ ] **Step 5: Commit scoped deliverable.** `rtk git add src/tenmin/ocr_observation.py src/tenmin/render/ffmpeg.py src/tenmin/ingest/ocr.py src/tenmin/ingest/rapid.py tests/test_ocr_observation.py tests/test_ocr_preview_media.py`，`rtk git commit -m "feat(gui): observe actual OCR frame timestamps"`。报告 RED/GREEN、默认路径字节对照和关联覆盖，进行任务审查。

### Task 2: Latest-only full-frame preview with owned cleanup

**Files:**
- Create: `src/tenmin/gui/ocr_preview.py`
- Modify: `src/tenmin/gui/pipeline_worker.py`
- Test: `tests/test_gui_ocr_preview_session.py`, `tests/test_ocr_preview_media.py`, `tests/test_gui_media_stop.py`

**Consumes:** Task 1 观察事件与当前 `MediaCancellation`；不得修改原取消 task factory 或覆盖其它 worker 的作用域。
**Produces:** `PreviewImage`、`PreviewSnapshot`、`OcrPreviewSession`；`PipelineWorker.preview` 为独享 session。

- [ ] **Step 1: Write failing bounded-service tests.** 用事件门锁控制 decoder，仅替代昂贵解码，断言真实服务槽位和返回数据而非 mock 调用次数。测试 decoder 在飞时输入 1000 帧仅留下最后待处理帧；输出覆盖、不保留图片列表、轮次回到早时间、关停/旧轮次结果丢弃。示例：

```python
def test_stopped_session_rejects_late_image(round_fixture, gated_decoder):
    session = OcrPreviewSession(decoder=gated_decoder.decode,
                                clock=gated_decoder.clock)
    try:
        session.accept(round_fixture)
        session.accept(OcrFrame(round_fixture, 0, 1.37))
        gated_decoder.wait_started()
        session.request_stop()
        gated_decoder.release()
        session.close()
        snapshot = session.poll()
        assert snapshot.image is None
        assert snapshot.status == "stopping"
    finally:
        gated_decoder.release()
        session.close()
```

`round_fixture` 构造上述真实数据类；`gated_decoder` 在测试工具内实现 threading Events、固定 clock 和 `PreviewImage`，不向生产代码加入测试专用计数。每个 fixture 从启动前安装 finally 清理。

- [ ] **Step 2: Verify RED.** `uv run pytest tests/test_gui_ocr_preview_session.py -q`；记录最新槽位、停止迟到帧及限频的实际失败。

- [ ] **Step 3: Implement service and verified decoder.** 单独线程仅在首个 OCR round 到达时启动；通过显式复制上下文使媒体孩子登记到当前 worker 取消 scope。`accept` 只更新有界元数据并唤醒，不等待解码；使用单调时钟使解码启动和可显示图片发布各至少相隔 0.5 秒，跨轮次也不突发。慢解码在飞时只替换一个 pending；`poll` 读取最新 snapshot，不向 Qt 逐帧 emit。

完整帧解码输出有界 RGB，最大宽 640 像素、保留源比例，不保存截图。使用源时间轴上的同一帧，获取该解码的实际 showinfo；不能使用 `setpts=PTS-STARTPTS` 后的零值证明源对应性。FFmpeg 文档确认 seek 未必精确，`copyts` 保留原偏移而 `start_at_zero` 另做归零，因此命令必须由 Task 1 的非零起点/VFR 媒体测试验证。解码结果 PTS 与观察 PTS 之差超过 0.0001 秒即丢弃，不做“最近帧”冒充；这个容差只容纳 showinfo 小数精度，不容纳一帧偏差。

真实 decoder 验证恰好一份完整 RGB 图像、维度与字节长度、有限 PTS、关联和成功退出；不从 requested seek 填结果时间。每次取帧设 2 秒媒体超时，超时警告并收拢该次精确拥有的子进程/管道。普通 decode/关联错误每 round 至多一个 GUI 警告，保留原始详情；MediaCancellation 的取消继续向 worker 传播，不能被普通预览失败捕获吞掉。

轮次 ended 丢弃 pending/in-flight 的迟到结果、保留已显示的最后图片并标记该轮结束。`close` 不得用整体 worker 的 request_stop 取消本可成功的 OCR；它只关本 session 并终止本 session 的精确子进程、join 线程，幂等。Stop handler 不 join。worker `run` 在同一媒体作用域内用 `observe_ocr(self.preview.accept)` 包住现有 `asyncio.run`，以 finally 收拢 preview，之后才发成功/失败/停止/finished；`request_stop` 先封闭 preview 再沿用原媒体/Task 取消通知，原 provider 清理和 task factory 语义不变。后台线程的取消必须完成自身收摊，worker 原媒体 checkpoint 仍把该任务归为 stopped，而不是将取消转换成 preview 警告。无 OCR round 的 GUI worker 不启动预览线程或媒体。

- [ ] **Step 4: Verify GREEN, media association and cleanup.** `uv run pytest tests/test_gui_ocr_preview_session.py tests/test_ocr_preview_media.py tests/test_gui_media_stop.py tests/test_gui_pipeline_worker.py tests/test_gui_pipeline_controller.py -q`。覆盖限频临界点、慢 decoder、RGB 独立 bytes、异常警告不刷屏、round rewind、成功/失败/Stop 的真实孩子退出和 pipe reader join。使用真实 Python 孩子验证挂起解码与第二 worker 被拒绝直到 cleanup 完成；所有等待均有测试超时和 finally 精确资源清理。验证 CLI 无观察作用域不新增资源。

- [ ] **Step 5: Commit scoped deliverable.** `rtk git add src/tenmin/gui/ocr_preview.py src/tenmin/gui/pipeline_worker.py tests/test_gui_ocr_preview_session.py tests/test_ocr_preview_media.py tests/test_gui_media_stop.py`，`rtk git commit -m "feat(gui): decode bounded task-owned OCR previews"`。报告媒体证据、资源上限和停止清理测试，进行任务审查。

### Task 3: GUI display, lifecycle wiring and acceptance

**Files:**
- Create: `src/tenmin/gui/widgets/ocr_preview.py`
- Modify: `src/tenmin/gui/widgets/task_status.py`
- Modify: `src/tenmin/gui/pipeline_controller.py`, `src/tenmin/gui/main_window.py`
- Test: `tests/test_gui_ocr_preview_widget.py`, `tests/test_gui_ocr_preview_integration.py`
- Modify only where needed: `tests/test_gui_task_status.py`, `tests/test_gui_workbench.py`
- Create: `docs/gui-ocr-preview-validation.md`
- Modify: `README.md` desktop usage section

**Consumes:** Task 2 frozen snapshot；原 accepted RunContext、Stop、stage 与 terminal 事件。
**Produces:** `OcrPreviewWidget.render(snapshot: PreviewSnapshot) -> None`；TaskStatusPanel 的 `preview_widget`；controller `preview_snapshot() -> PreviewSnapshot | None` 从当前 worker 读取，不依赖侧栏选择。

- [ ] **Step 1: Write failing real-widget and integration tests.** 当前任务身份下轮询快照、画面与时间一起变更、默认等待、缓存、Rapid 回前段、结束/AI 校对、Stop/terminal 不再刷新、新 accepted 清空、refused 不清空和侧栏切换不串图。示例：

```python
def test_frame_and_actual_time_are_rendered_together(qtbot, preview_snapshot):
    widget = OcrPreviewWidget()
    qtbot.addWidget(widget)
    widget.render(preview_snapshot)
    assert "Vision 识别" in widget.time_label.text()
    assert "00:01.370" in widget.time_label.text()
    assert widget.image is not None
    assert widget.image.size().width() == preview_snapshot.image.width
```

fixture 用时间 1.37、320×180 RGB bytes 和明确 crop_y=140/crop_height=40/filter_bottom=170。增加像素绘图回归证明区域落在比例缩放后的图像内而非 widget 空白处，原 RGB 未被改写；两种比例下不能拉伸。

- [ ] **Step 2: Verify RED.** `QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_ocr_preview_widget.py tests/test_gui_ocr_preview_integration.py -q`，记录缺少组件/生命周期的失败。

- [ ] **Step 3: Implement GUI-only rendering and polling.** GUI 线程把 immutable RGB 转成拥有自己像素内存的 image；创建显示对象不得在 decoder 线程进行。绘制居中 letterbox 完整图像，叠加实际 crop 区域和独立筛选下沿，文案说明不是 OCR 文字框。标题“最近处理画面”，时间沿用现有 timecode 工具；没有图片不编造时间。

MainWindow 使用 500ms 非零 timer 轮询当前 session，另以单调时钟保证实际图片变更不超两次/秒；普通状态文案更新可及时响应 Stop。接受新任务即重置显示并绑定 context/session 身份，旧 timer/worker/round snapshot 一律拒绝；侧栏切换保持实际任务预览。controller 退出释放 `_worker` 前保留最后 snapshot，供终态显示；不保留整个 worker 作为历史，不改变原释放锁条件。

未曾观察 round 且 ingest 已结束/复用时标“本次未执行画面 OCR”；round ended 显示该轮最后画面，进入 AI 校对/其它阶段不显示正在识别。停止立即封闭新工作并标“正在停止”，terminal 标结束/失败/已停止。保持 live history、折叠阶段、操作与日志入口可滚动访问，初始 1200×820、最小 1000×700，不扩大原最小窗口来掩盖布局问题。

- [ ] **Step 4: Verify GREEN and full regression.** 先运行新增 widget/integration 及 GUI、OCR、Rapid、ffmpeg、Stop 覆盖，再运行 `QT_QPA_PLATFORM=offscreen uv run pytest tests/ -q`。`rtk uv run ruff check` 对改动源码/测试、`rtk git diff --check`、依赖锁无改动核验。现有 pipeline/config 等用户修改路径不得写入工作树提交。

- [ ] **Step 5: Native visual and performance evidence.** 真实桌面窗口在两种尺寸检查等待、Vision、Rapid、停止/结束/失败、跨项目和长历史的可访问性；检查图像比例/边界/时间/状态。用相同时间变化微视频及固定识别替身交替运行无观察/有预览至少三次，记录输入与 SRT SHA、总用时、预览启动/成功/丢弃数量及资源变化，不宣称真实整集速度或准确率。工具不可用/原生权限不足记未验证。截图仅验视觉，不替代实际媒体关联或激活窗口操作证据。

- [ ] **Step 6: Document and commit.** `docs/gui-ocr-preview-validation.md` 记录环境、媒体时间关联、默认路径等价、限频/内存/Stop、性能数据、原生视觉及剩余边界；README 说明 GUI 自动显示、缓存无画面、仅观察不保存。`rtk git add src/tenmin/gui/widgets/ocr_preview.py src/tenmin/gui/widgets/task_status.py src/tenmin/gui/pipeline_controller.py src/tenmin/gui/main_window.py tests/test_gui_ocr_preview_widget.py tests/test_gui_ocr_preview_integration.py docs/gui-ocr-preview-validation.md README.md`，显式加其它实际修改的现有测试，`rtk git commit -m "feat(gui): show OCR frame preview and lifecycle"`。进行任务审查及全分支审查，合并/推送仍须另获用户授权。

## Self-review and final gates

- [x] Spec coverage：显示/生命周期由 Task 3 覆盖；实际 PTS/默认识别等价由 Task 1 覆盖；最新覆盖/解码/警告/资源清理由 Task 2 覆盖；真实媒体、性能和原生边界由 Tasks 1–3 分开记录。
- [x] 无占位符；数据对象、session、widget 和 controller 接口明确，重复共享文件只扩展各任务范围。
- [x] 时间来源与请求时间、preview error 与 OCR error、停止通知与清理完成分别定义，不修改业务 pipeline/config。
- [ ] 三任务 RED/GREEN 与独立审查通过，最终完整测试和全分支审查完成。
- [ ] 原生视觉和性能证据有明确结论，未验证事项向用户说明；未经授权不合并、不推送。
