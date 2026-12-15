# Desktop Workbench Redesign Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将现有桌面界面改为用户选定的 A 清爽工作台，并用真实事件显示逐阶段制作状态。

**Architecture:** 保留现有服务、任务锁和流水线入口。新增无 IO 的任务状态投影、只负责呈现的状态面板及窗口局部主题；主窗口组装工作区并连接既有事件，配置表单仍写原 YAML。

**Tech Stack:** Python、现有 PySide6/Qt Widgets、pytest/pytest-qt；不增加依赖。

**Spec:** `docs/superpowers/specs/2026-12-15-gui-workbench-redesign-design.md`

## Global Constraints

- 核心路径仍为：**选择番剧 → 选择视频 → 确认集数 → 开始制作 → 看步骤推进 → 打开成片**。
- 默认完整运行展示九个制作阶段，仅在项目启用内容检查时加入 check；高级显式选中 check 时同样展示，即使项目默认关闭检查。高级运行只展示本次选择的阶段。
- 各行状态独立由真实事件更新；未收到执行或复用事件保持「等待中」。不在成功回调中无条件把所有行涂成绿色。
- 不编造倒计时、剩余时间或持续自增的进度。不把单阶段百分比换算成整条流水线百分比。
- 工作区 `#F4F6F3`、侧栏 `#EEF1EB`、卡片 `#FFFFFF`、主文字 `#25332C`、主色 `#28765B`、分隔线 `#E4E9E3`。
- 使用系统中文字体；正文不小于 13 逻辑像素，说明不小于 12，主标题约 22–26。以 8 为基础组织留白，常用控件高度至少 32，卡片间距 16–24、圆角约 10–12。
- 初始窗口参考 1200×820，最小支持 1000×700 逻辑像素。内容过高采用滚动，不能裁掉开始/停止、阶段结果或文件操作。
- 状态必须同时有文字与标记，不能只靠红绿颜色；保留键盘焦点反馈、合理 Tab 顺序与可识别的控件名称。沿用系统窗口边框和文件对话框，不自绘标题栏。
- 常用设置仍复用 `CommonConfigForm`：模型提供商、模型名称、配音声音、语速、字幕字体、硬字幕开关；视觉上分组并说明保存结果，不新增配置字段。
- UI 保存继续回写同一份项目 YAML，沿用 round-trip、校验和注释保留；高级设置仍手改 YAML。API key 继续使用 `.env` 或环境变量，不新增密钥输入或存储。
- 单集一键制作继续调用 `EpisodeService.register` 与 `PipelineController`，默认完整运行传 `only=None`，强制重跑及可选检查语义不变。
- 保留登记前跨窗口互斥、运行/导入预览/模态确认/清理期间的忙碌保护、代际检查、取消及关闭等待清理。新布局不能仅通过按钮禁用替代原有协调器守卫。
- 不改 CLI、阶段算法、配置模型、产物路径、新鲜度规则或已有用户未提交代码；不新增独立 OCR 工具、批量任务队列、主题切换、全量 YAML 编辑器或视频播放器。
- 测试不调用收费模型、OCR 或真实长视频渲染；浏览器 mockup 或无界面测试不能替代桌面视觉验收。

## File Structure and Execution Rules

| File | Responsibility |
| --- | --- |
| `src/tenmin/gui/run_state.py` (new) | 标准库数据模型、中文阶段名称、独立事件状态转换；无 Qt、文件访问或资源构造 |
| `src/tenmin/gui/pipeline_controller.py` | 补充经过校验的运行上下文通知及停止请求通知，不重新实现资源/锁生命周期 |
| `src/tenmin/gui/theme.py` (new) | 窗口局部配色、字体和静态样式；不反复给整个应用设置样式 |
| `src/tenmin/gui/widgets/task_status.py` (new) | 渲染状态投影，发出查看任务日志意图 |
| `src/tenmin/gui/widgets/{production_panel,project_list,episode_list,run_panel,log_panel}.py` | 保留公开控件与信号的视觉适配 |
| `src/tenmin/gui/config_form.py` | 只重组设置呈现，保留保存逻辑 |
| `src/tenmin/gui/main_window.py` | 工作区布局、状态事件接线、任务日志定位和原有协调守卫 |
| `tests/test_gui_run_state.py`, `tests/test_gui_task_status.py`, `tests/test_gui_workbench.py` (new) | 纯状态、组件和工作区集成回归 |
| `tests/manual/gui_workbench_preview.py` (new) | 仅开发使用的临时项目/fake 事件原生桌面验收入口；不作为正式 GUI 启动行为 |
| `docs/gui-workbench-validation.md` (new), `README.md` | 如实验收证据、使用说明和效果边界 |

实现时用新的隔离 worktree，不复用已经合并的 `gui-one-click-production` 功能分支。保留原 checkout 的 `config.py`、`pipeline.py`、`test_pipeline.py` 等用户改动；不为测试重装原 `.venv`。每个任务先验证失败再实现，提交自己的文件。任务完成后独立审查，再执行下一任务。

所有 pytest 使用裸命令 `QT_QPA_PLATFORM=offscreen uv run pytest ...`，不能加 rtk。普通 git 命令使用 rtk。新 Qt API 在编码前查 Context7；规划时已查官方 `/websites/doc_qt_io_qtforpython-6` 的 QScrollArea、QWidget 最小尺寸、QPalette 和局部样式规则。无须更改依赖或锁文件。

### Task 1: Task context and truthful run-state projection

**Files:**
- Create: `src/tenmin/gui/run_state.py`, `tests/test_gui_run_state.py`
- Modify: `src/tenmin/gui/pipeline_controller.py`, `tests/test_gui_pipeline_controller.py`

**Interfaces:**
- Produces frozen `RunContext(project_file: Path, show: str, episode: int, stages: tuple[str, ...])` and `STAGE_LABELS: dict[str, str]` with exactly the ten names in the spec table.
- Produces `StageState(status: str = "pending", current: int = 0, total: int = 0, detail: str = "")` and `RunState()` with `context: RunContext | None`, `stages: dict[str, StageState]`, `phase: str` (initial `idle`), `message: str`, `cleanup_pending: bool`, `detail_stage: str | None`. `detail_stage` tracks the latest visible substep with nonempty label or positive total; reset it at begin, and never replace it with an ignored/empty event.
- `RunState` methods: `begin(context)`, `stage_started(stage)`, `stage_done(stage)`, `stage_skipped(stage)`, `substep(stage, current, total, label)`, `request_stop()`, `finish(*, result: str, message: str = "", warnings: tuple[str, ...] = (), check_succeeded: bool = True)`, `set_cleanup(pending: bool)`, all returning `None`. `result` is `success`, `failed`, or `stopped`; derived terminal phases include `warnings` and `check_incomplete`.
- Controller adds `run_prepared = Signal(object)` carrying `RunContext`, `stop_requested = Signal()`, and read-only `run_context: RunContext | None`. Preserve `RunOutcome`, all existing signals, and `start_project_run` signature.

- [ ] **Step 1: Write pure-state failing tests.** Include these actual assertions, then parametrize terminal cases from the transition table below.

```python
from pathlib import Path
from tenmin.gui.run_state import RunContext, RunState

def test_out_of_order_events_do_not_invent_completion():
    state = RunState()
    state.begin(RunContext(Path("a/project.yaml"), "番剧 A", 10,
                           ("ingest", "translate", "signals", "script")))
    state.stage_done("signals")
    state.stage_skipped("ingest")
    state.stage_started("script")
    state.substep("script", 0, 0, "等待模型返回")
    state.stage_skipped("check")
    assert state.stages["translate"].status == "pending"
    assert state.stages["signals"].status == "completed"
    assert state.stages["ingest"].status == "reused"
    assert state.stages["script"].detail == "等待模型返回"
    assert "check" not in state.stages

def test_success_does_not_turn_unobserved_stages_green():
    state = RunState()
    state.begin(RunContext(Path("a/project.yaml"), "A", 10, ("voice", "render")))
    state.stage_done("render")
    state.finish(result="success")
    assert state.phase == "success"
    assert state.stages["voice"].status == "pending"

def test_new_context_resets_error_substep_and_cleanup():
    state = RunState()
    context = RunContext(Path("a/project.yaml"), "A", 10, ("voice",))
    state.begin(context)
    state.stage_started("voice")
    state.substep("voice", 3, 8, "上一段")
    state.finish(result="failed", message="连接失败")
    state.set_cleanup(True)
    state.begin(RunContext(Path("b/project.yaml"), "B", 2, ("render",)))
    assert state.context.show == "B"
    assert state.message == ""
    assert not state.cleanup_pending
    assert list(state.stages) == ["render"]
    assert state.stages["render"].status == "pending"
```

| Input | Required projection |
| --- | --- |
| begin | phase `running`, exact context stages pending; no previous detail/message/cleanup |
| start/done/skip | only named visible row becomes `running`/`completed`/`reused`; no inferred predecessors |
| substep | retain actual completed count/total/text on named visible row; do not promote other rows or infer completion |
| stop request | phase `stopping`; retain rows until terminal event |
| failure / stopped | active `running` rows become `failed` / `stopped`; done/reused/pending retained |
| failure before any stage | task failed, no guessed failed row |
| success + warnings | phase `warnings`; no unconditional row completion |
| success, check visible, no current-run result | phase `check_incomplete`, check row `check_incomplete` even if an earlier check-done event arrived |
| success, check hidden | check events and check-result flag do not add a row or change success classification |
| any event outside visible stages or before begin / after terminal | ignored (cleanup remains independently updateable) |

- [ ] **Step 2: Run RED.** `QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_run_state.py -q` must fail because the new module does not exist, not because of fixture/setup mistakes.
- [ ] **Step 3: Implement the standard-library projection.** Use dataclasses and explicit terminal membership, not timestamps, filesystem checks, timers or Qt imports. Keep stage order given by the context, use one stage lookup guard, and keep `finish` idempotent after a terminal state.

```python
def stage_done(self, stage: str) -> None:
    row = self._event_row(stage)
    if row is not None:
        row.status = "completed"
```

`_event_row(stage)` returns the row only while phase is `running` or `stopping` and stage is in `stages`; otherwise `None`. Other event methods use this same guard. Terminal success must not call `stage_done` in a loop.

- [ ] **Step 4: Add failing controller tests, then add context notifications.** Extend the existing project/Queue fixtures, always drain queued workers in `finally`. Capture `(context, controller.running, len(queue.workers))` in `run_prepared`; assert valid project/show/episode, correct expected stage tuple, `False`, and `0`. Assert this occurs before the first stage event. Parametrize default check on/off and explicit `["check"]`; retain current `only=None` assertions. For invalid stages/episode and lock rejection assert no new context notification. For provider construction failure assert a prepared context exists and no stage was emitted. For pool-start exception assert failure remains attributed to its prepared context and another controller can acquire the lock.

Insert preparation after config/episode validation and worker signal setup, before `running_changed(True)` and `pool.start(worker)`. Construct context using existing resolved/expected stages, not a second default-stage algorithm. At a new lock-owning attempt clear `run_context` before validation; a lock rejection must not change the active context. Do not clear the accepted context at terminal cleanup. Emit `stop_requested` only when there is an active worker to stop, before requesting cancellation, including the close-window path; preserve cancellation, reservation and cleanup ownership.

- [ ] **Step 5: Run GREEN and commit.** `QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_run_state.py tests/test_gui_pipeline_controller.py tests/test_gui_pipeline_worker.py -q`. Check existing global-lock, reservation, failure and close-cleanup tests remain green. Commit: `feat(gui): project real pipeline events into task state`.

### Task 2: Workbench visual language and presentational components

**Files:**
- Create: `src/tenmin/gui/theme.py`, `src/tenmin/gui/widgets/task_status.py`, `tests/test_gui_task_status.py`
- Modify: `src/tenmin/gui/widgets/production_panel.py`, `src/tenmin/gui/widgets/project_list.py`, `src/tenmin/gui/widgets/episode_list.py`, `src/tenmin/gui/widgets/run_panel.py`, `src/tenmin/gui/widgets/log_panel.py`, `src/tenmin/gui/config_form.py`, `tests/test_gui_widgets.py`, `tests/test_gui_forms.py`

**Interfaces:**
- Consumes Task 1 `RunState`, `RunContext`, `STAGE_LABELS` without importing controller or pipeline into the status widget.
- Produces `apply_workbench_theme(window: QWidget) -> None`, window-scoped; no global application font/palette mutation.
- Produces `TaskStatusPanel(parent=None)`, `log_requested = Signal(object)` (actual `Path`), `render(state: RunState) -> None`; public `identity_label`, `summary_label`, `detail_label`, `cleanup_label`, `log_button`, `stage_labels: dict[str, QLabel]`. Each stage label includes marker, Chinese name and explicit state wording. Log intent derives only from `state.context.project_file.parent / "gui.log"`.
- Preserve existing component constructors, production/episode/project signals, `ProductionPanel.set_state/clear`, and existing public editable/button attributes. No settings-save signature change. Component theme hooks use object names or narrow properties, not duplicate styles scattered through every module.

- [ ] **Step 1: Write failing component tests.** Use temporary paths and actual widgets; assert text/intent and state changes, not exact whole stylesheet strings.

```python
def test_status_is_bound_to_context_and_displays_completed_count(qtbot, tmp_path):
    from tenmin.gui.run_state import RunContext, RunState
    from tenmin.gui.widgets.task_status import TaskStatusPanel
    panel = TaskStatusPanel()
    qtbot.addWidget(panel)
    state = RunState()
    state.begin(RunContext(tmp_path / "project.yaml", "长中文番剧 A", 10, ("voice",)))
    state.stage_started("voice")
    state.substep("voice", 3, 8, "刚完成的配音段")
    panel.render(state)
    assert "长中文番剧 A" in panel.identity_label.text()
    assert "10" in panel.identity_label.text()
    assert "进行中" in panel.stage_labels["voice"].text()
    assert "3/8" in panel.detail_label.text()
    assert "刚完成的配音段" in panel.detail_label.text()
    with qtbot.waitSignal(panel.log_requested) as emitted:
        panel.log_button.click()
    assert emitted.args == [tmp_path / "gui.log"]
```

Add cases: initial idle, nine vs ten vs explicit-one rows, completed/reused different wording, zero-total text without a fraction, terminal error plus cleanup, log disabled without context, rerender removes previous run rows/errors. Extend existing component tests: project item has show before slug and full-name tooltip; artifact MP4 action is `打开成片` and missing-file disabling remains; production force starts unchecked and busy/chooser guards still work; common settings save preserves an unrelated YAML key and comment using the existing round-trip fixtures.

- [ ] **Step 2: Run RED.** `QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_task_status.py tests/test_gui_widgets.py tests/test_gui_forms.py -q`; confirm the new module/expected presentation causes failure.
- [ ] **Step 3: Implement theme and status widget.** Use exact baseline tokens, system font with minimum readable sizes, card/primary/secondary/danger/focus states. Keep native controls and dialogs; no downloaded assets, fake window lights or forced application-wide widget style. Apply static stylesheet once per window; local state property updates may repolish the affected label, not reapply the whole stylesheet every event. Choose readable secondary text and disabled states. `render` has no IO, timers or synthesized task progress.

```python
STATUS_TEXT = {
    "pending": "等待中", "running": "进行中", "completed": "已完成",
    "reused": "已复用", "failed": "失败", "stopped": "已停止",
    "check_incomplete": "检查未成功",
}
```

Use text plus a marker for every state. Show `已完成 3/8 · 刚完成的配音段` for positive totals; otherwise only the supplied label. Derive latest meaningful detail from visible stage updates, not a hidden disabled-check event. Keep error wrapping/selectability and full identity accessible when long text wraps. Terminal summary distinguishes success/warnings/check-incomplete/failure/stopped; cleanup is separate visible text.

- [ ] **Step 4: Restyle existing components without changing coordination.** Production card orders editable file path/chooser, episode, unchecked force with reuse explanation, primary start and secondary stop. Give inputs accessible names and tooltips; long path remains editable without expanding the whole layout. Project list uses Chinese show then slug on two lines (item text or delegate) and full-name tooltip, preserving `UserRole`, refresh/selection and trash behavior. Episode rows group identity/source/result and primary finished-video action plus four secondary artifacts; errors wrap and unavailable actions remain disabled. Group settings into model/voice/subtitle-source sections using the same controls and YAML save function. Style existing log and advanced stage controls; translate stage labels from the shared map while keeping dictionary keys and emitted values unchanged.
- [ ] **Step 5: Run GREEN and commit.** `QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_task_status.py tests/test_gui_widgets.py tests/test_gui_forms.py tests/test_gui_production.py -q`. Commit: `feat(gui): style workbench controls and task status panel`.

### Task 3: Assemble workspace, wire lifecycle, and validate the native desktop

**Files:**
- Modify: `src/tenmin/gui/main_window.py`, `tests/test_gui_production.py`, `tests/test_gui_pipeline_controller.py`, `README.md`
- Create: `tests/test_gui_workbench.py`, `tests/manual/gui_workbench_preview.py`, `docs/gui-workbench-validation.md`

**Interfaces:**
- Consumes Task 1 context/signal/state interfaces and Task 2 theme/status widgets.
- MainWindow owns `task_state: RunState` and `task_status: TaskStatusPanel`; only `run_prepared` calls `task_state.begin`. Existing `detail_tabs`, `episodes_page`, project/config/log/card attributes remain available.
- Add `_open_task_log(path: Path) -> None` to reuse the existing log destination with the requested task path; do not change sidebar selection or create a second disk writer. Selected-project log navigation can restore its own path; `_log` still writes each event exactly once to the owning project's `gui.log`.

- [ ] **Step 1: Write failing workspace/lifecycle integration tests.** Reuse `production` fixture in `test_gui_production.py` for additional tests there rather than copying the fixture. The new `test_gui_workbench.py` can create only simple temporary stores/windows for layout/empty/settings tests. Use the existing queued fake workers for controllable events and always drain in `finally` before Qt widget teardown.

```python
@drain_workers_after
def test_accepted_production_prepares_status_before_worker_events(production):
    window, record, video, queue, captured = production
    window.production_panel.video_edit.setText(str(video))
    window.production_panel.episode_spin.setValue(10)
    window.production_panel.start_button.click()
    assert window.task_state.context.project_file == record.project_file
    assert window.task_state.context.episode == 10
    assert window.task_state.stages["render"].status == "pending"
    assert "check" not in window.task_state.stages
    queue.run()
    assert captured[0]["only"] is None
    assert window.task_state.stages["render"].status == "completed"
    assert window.task_state.stages["ingest"].status == "pending"
```

The existing fixture captures keyword dictionaries and provides `drain_workers_after`; keep its cleanup guarantee. Additional test cases:

| Scenario | Assertions |
| --- | --- |
| actual forwarded events | signals done before translate leaves translate waiting; positive and zero totals render correctly; no timer changes progress during event-free wait |
| project switch during A | draft video clears, header/settings/cards reflect B, right status still A/episode; task-log intent opens A's log without relabeling it B |
| duplicate/cross-window/import-modal submit | same context and stage state, byte-identical target YAML; preserve all current reservation/modal tests |
| initialization error | task failed with no guessed stage; prior completed run not overwritten by an invalid unaccepted submission |
| failure / stop request / stopped / cleanup | current stage retains correct terminal, previous rows preserved, stopping precedes stopped, busy lock lasts until worker finished |
| check default off / on / explicit only | exact visible stages; missing current result is not success even with old report file |
| success / warning / retry | correct distinct summary; only next accepted context clears errors/details; success alone does not complete unseen stages |
| empty store / empty show | actionable guidance, no fake records, no enabled start without video/project |
| compact episode rows | artifact open signals still target actual files; no claim that an old MP4 proves this run succeeded |

- [ ] **Step 2: Run RED.** `QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_workbench.py tests/test_gui_production.py -q`; missing `task_state/task_status` and expected layout/status are the intended failures.
- [ ] **Step 3: Assemble A workspace.** Set initial/minimum logical sizes to 1200×820 / 1000×700, apply the theme locally. Left project navigation remains distinct; top header is selected actual show with secondary settings action. Inside production destination use a flexible center column (composer, episode-management header, scrollable compact rows, collapsed advanced area) and a right scrollable task-status column. Keep settings/log destinations reachable; provide scrolling for settings, long episodes and status instead of expanding minimum size beyond 1000×700. Keep a single composer and a single settings form. Hide/show empty guidance from actual selected state, not seeded sample data. Preserve `_submission_busy`, `_import_preview_active`, generation checks, register reservation and close handling verbatim in behavior.
- [ ] **Step 4: Wire state without double logs or identity races.** Connect `run_prepared` to `begin` before worker dispatch; stage/substep handlers update state and rerender in addition to the existing log/card paths. `stop_requested` updates the stopping phase. Terminal handlers update only the currently accepted context: compare the controller's `run_context` object with `task_state.context`; synchronous validation failures with no prepared context remain submission errors, not mutations of the prior run. On success pass actual warning tuple and `outcome.episode in outcome.check_results` to `finish`. Set cleanup from `controller.workers_pending`, refresh again on `worker_finished`, and never release locks through a widget. Switching/clearing selected project must not clear task state. Existing log appending remains single-owner; task-log viewing reuses LogPanel and routes subsequent appends to the displayed file only when identity matches.

```python
def _prepared(self, context: RunContext) -> None:
    self.task_state.begin(context)
    self.task_status.render(self.task_state)

def _render_task_status(self) -> None:
    self.task_state.set_cleanup(
        self.controller.workers_pending and not self.controller.running
    )
    self.task_status.render(self.task_state)
```

Keep cleanup independent of success/failure/stopped; do not set `phase` from `running_changed(False)`, which can precede the terminal signal. Explicit-stage context comes from the same controller notification, not from inspecting checkboxes again.

- [ ] **Step 5: Run integration GREEN.** `QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_workbench.py tests/test_gui_production.py tests/test_gui_pipeline_controller.py tests/test_gui_workflow_integration.py tests/test_gui_project_actions.py -q`. Fix only regression causes in this feature, not unrelated source/user work.
- [ ] **Step 6: Build a development-only native preview harness.** `tests/manual/gui_workbench_preview.py` accepts standard-library argparse `--state` (`ready`, `running`, `success`, `failed`, `empty`), `--width`, `--height`, `--large-font`. It creates a `TemporaryDirectory`, temporary ProjectStore and fake files, shows the real MainWindow, and drives the same context/state notifications without paid calls. Include a long Chinese show/slug, long editable path, and at least 20 episodes; clearly title the window `Tenmin · 合成事件视觉验收`. Empty creates no projects. Do not import this harness from production or mutate user's `work/`/`.env`/projects. Keep its temporary directory alive until app exit. Close all windows/processes after inspection.
- [ ] **Step 7: Inspect native GUI and record evidence.** Load `orca-computer-use` for native window screenshots/accessibility if needed; use programmatic Qt access for deterministic data but actually inspect the rendered native window. Launch the harness without `QT_QPA_PLATFORM=offscreen` for all five states at both sizes; also test large-font/DPI behavior, keyboard focus/Tab, scrolling, long-name/path visibility, settings save feedback and every artifact action's reachability. Record commands, platform, window dimensions, observed issues/fixes, screenshot paths where available, and separate pass/fail for each case in `docs/gui-workbench-validation.md`. Explicitly state fake/synthetic events and that real whole-episode production was not tested. If native inspection is unavailable, record the exact blocker and leave that criterion unverified—do not claim offscreen/browser tests satisfy it.
- [ ] **Step 8: Update README and run full verification.** Explain new workspace locations, true completed/reused/waiting status, task-vs-selected-show identity, settings/YAML boundary and log/error navigation; retain launch and one-click/force behavior. Run `QT_QPA_PLATFORM=offscreen uv run pytest tests/ -q`, project-configured lint on changed Python files, and `rtk git diff --check`. Record actual counts and any existing warnings/skips, not expected counts. Inspect diff to ensure config/pipeline/CLI/dependencies/locks/user work were not touched. Commit: `feat(gui): assemble and validate the production workbench`.

## Final Review and Handoff

- [ ] Review the entire branch against the spec, including task-state truthfulness, setup/stop/cleanup ordering, switch-project/log identity and original atomic registration guards.
- [ ] Confirm automated test evidence and the native visual matrix are independently described; no claim of real model/media production based on a fake harness.
- [ ] Use finishing-a-development-branch after full verification; ask before merging or pushing. Preserve the user's original uncommitted changes throughout.

## Plan Self-Review Coverage

| Spec section | Planned deliverable |
| --- | --- |
| Sidebar/composer/episodes/settings/log layout | Task 2 components; Task 3 workspace and native matrix |
| Visual tokens, dimensions, focus, long text and scaling | Task 2 theme; Task 3 layout/native verification |
| Independent real stages, no fake progress, check scope | Task 1 model/controller tests; Task 2 rendering; Task 3 integration |
| Failure, warning, stop, cleanup, context/reset/rejection | Task 1 transitions/controller; Task 3 integration and existing guard regressions |
| Same settings YAML and production semantics | Task 2 form regression; Task 3 unchanged-service tests/full suite |
| Clear module boundaries/no new dependencies | File map and all task interface contracts |
| Native desktop acceptance vs synthetic limits | Task 3 preview and evidence document |
