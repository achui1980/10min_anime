# GUI One-click Production Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a user select an existing show, choose a video, confirm its episode, and start the default complete production pipeline with one click.

**Architecture:** Keep `PipelineController` as the single execution/lifetime boundary and allow `stages=None` for CLI-equivalent default execution. A small `ProductionPanel` owns input widgets only; `MainWindow` registers through `EpisodeService`, refreshes cards, and starts the shared controller. Existing explicit-stage controls live in a collapsed advanced area.

**Tech Stack:** Python, existing PySide6 widgets, pytest/pytest-qt, existing pipeline and round-trip YAML services. No dependencies added.

**Spec:** `docs/superpowers/specs/2026-12-15-gui-one-click-production-design.md`

## Global Constraints

- 主入口不展示阶段复选框；现有分阶段运行入口保留但不占据主要操作区，避免破坏已有功能。
- 默认完整运行必须与 CLI 没有 `--only` 时语义一致，不能简单地把所有阶段作为显式 `only` 传入；否则会把默认关闭的 `check` 强制启用。
- 复用 `EpisodeService.register` 进行登记，不复制登记逻辑，不另起一条 OCR 管线。
- 保留现有强制重跑能力，默认不勾选；用户要与示例中的 `--force` 一致时勾选。界面说明不勾选会复用已完成步骤。
- 运行、导入预览和关闭清理期间禁止重复提交或登记视频；不自动重试整条流水线。
- 切换项目时清除本次尚未提交的视频选择，避免误登记到另一个番剧；集数始终由用户确认。
- 不修改用户的视频内容，不改变命令行接口和阶段内部行为。
- Do not touch `src/tenmin/config.py`, `src/tenmin/pipeline.py`, or `tests/test_pipeline.py`; original checkout contains user changes.
- Tests use temporary projects and fake resources/pipeline; no paid calls, OCR, long render, or model download.
- Run pytest with bare `uv run pytest`, never an RTK prefix. Worktree has its own `.venv`; do not sync the original checkout.

## File responsibilities

- `src/tenmin/gui/pipeline_controller.py`: distinguish default vs explicit stages and report effective check expectation.
- `src/tenmin/gui/widgets/production_panel.py` (new): video chooser, episode, force explanation and start/stop signals; no disk registration or pipeline execution.
- `src/tenmin/gui/main_window.py`: composition, busy guard before writes, registration then default start, selection reset, advanced disclosure.
- `tests/test_gui_pipeline_controller.py`: controller default/check/resource compatibility.
- `tests/test_gui_production.py` (new): form and real-registration/fake-pipeline workflow, failure and lifecycle guards.
- `README.md`: short daily-use instructions beside existing desktop launch instructions.

### Task 1: Support CLI-default runs in the controller

**Files:** Modify `src/tenmin/gui/pipeline_controller.py`; test `tests/test_gui_pipeline_controller.py`.

**Interfaces:** Consumes `resolve_stages(from_stage="ingest", only=None)` and `ProjectConfig.content_check.enabled`. Produces `PipelineController.start_project_run(project_file, episode, stages: list[str] | None, force) -> bool`; `None` means default run, a list remains explicit. `RunOutcome.stages` lists expected stages (default disabled check omitted), not a claim that stages executed.

- [ ] **Step 1: Add failing default-mode tests.** Reuse the file's `project` and `Queue` fixtures and fake resources. Parameterize `enabled` and `force`, append `content_check:\n  enabled: true/false` to the project YAML. Capture `kwargs` and outcome, and check this core contract:

```python
assert controller.start_project_run(project.project_file, 2, None, force)
with qtbot.waitSignal(controller.succeeded) as completed:
    queue.run()
assert calls[0]["only"] is None
assert calls[0]["episode"] == 2
assert calls[0]["force"] is force
assert ("check" in completed.args[0].stages) is enabled
```

Also test explicit `["check"]` with enabled false still passes that list and expects check; keep `[]` invalid. Stub `build_provider`, `build_tts_engine`, and `run_pipeline` so no real work occurs. Assert provider closes for full mode.

- [ ] **Step 2: Run red.** `uv run pytest tests/test_gui_pipeline_controller.py -q` should fail new `None` cases because `list(None)` fails.
- [ ] **Step 3: Implement only/default separation.** Preserve list validation and use the shared resolver; do not modify pipeline. The essential data flow is:

```python
only = None if stages is None else list(stages)
if only is not None and (not only or any(s not in STAGES for s in only)):
    raise ValueError("请选择有效的流水线阶段")
selected = resolve_stages(only=only)
expected = tuple(s for s in selected if s != "check" or only is not None or cfg.content_check.enabled)
# Build provider/TTS from selected, pass only=only to run_pipeline,
# and use expected for RunOutcome.stages.
```

Keep current worker, error classification, lock, and finally-close behavior.
- [ ] **Step 4: Run green.** `uv run pytest tests/test_gui_pipeline_controller.py tests/test_gui_pipeline_worker.py -q` must pass, including old explicit-stage tests.
- [ ] **Step 5: Commit.** `rtk git add src/tenmin/gui/pipeline_controller.py tests/test_gui_pipeline_controller.py` then `rtk git commit -m "feat(gui): support default full pipeline runs"`.

### Task 2: One-click production UI and complete workflow

**Files:** Create `src/tenmin/gui/widgets/production_panel.py` and `tests/test_gui_production.py`; modify `src/tenmin/gui/main_window.py` and `README.md`.

**Interfaces:** Consumes Task 1's `start_project_run(..., stages=None, force=...)`, `EpisodeService(project_file).register(*, episode, video, srt=None)`, and existing `_start_run`, `_refresh_cards`, `_running_changed` and `_clear_project`. Produces `MainWindow.production_panel` and `ProductionPanel` with `start_requested = Signal(int, object, bool)` (episode, Path, force), `stop_requested = Signal()`, `video_edit`, `choose_button`, `episode_spin`, `force_checkbox`, `start_button`, `stop_button`, `set_state(*, project_selected: bool, busy: bool, running: bool)`, and `clear()`.

- [ ] **Step 1: Write red widget/workflow tests.** Use `tests/test_gui_workflow_integration.py` and existing `Queue` pattern as references. Temporary real YAML registration plus fake pipeline is essential. The main test should exercise actual buttons and the real service, with both force values:

```python
record = ProjectStore(tmp_path / "work").create(slug="show", show="Show")
video = tmp_path / "第 10 集.mp4"
video.touch()
window = MainWindow(tmp_path / "work")
qtbot.addWidget(window)
window.project_list.list_widget.setCurrentRow(0)
panel = window.production_panel
panel.video_edit.setText(str(video))
panel.episode_spin.setValue(10)
panel.force_checkbox.setChecked(force)
panel.start_button.click()
assert len(queue.workers) == 1
cfg = load_project(record.project_file)
assert next(e for e in cfg.episodes if e.number == 10).video.resolve() == video.resolve()
assert not panel.start_button.isEnabled()
queue.run()
assert captured[0]["only"] is None
assert captured[0]["episode"] == 10
assert captured[0]["force"] is force
assert "成功" in window.episode_cards[0].state_label.text()
```

The fake pipeline writes `Paths(cfg.root).video(10)` and reports stage progress; stub all resource factories. Click the card's MP4 button and assert mocked `QDesktopServices.openUrl` gets its file URL. Assert project OCR/model/voice settings received by fake pipeline remain configured, not replaced by UI defaults. Test an empty project's first episode (no prerequisite manual registration).

Add cases: absent project/blank path cannot submit; missing file and a service `ValueError` produce Chinese error without worker and allow corrected retry; active run, import preview, or pending worker cleanup prevents registration even through direct signal emission; a second submit does not change YAML; stop reaches shared worker and returns idle; switching projects clears video; canceled file chooser preserves previous value; selection changes during modal chooser cannot leak video to the new project; explicit RunPanel remains usable through an initially collapsed advanced toggle. Clean up queued workers in `finally` so a test assertion cannot strand the global lock.

- [ ] **Step 2: Run red.** `uv run pytest tests/test_gui_production.py -q` must fail because `ProductionPanel`/`window.production_panel` do not yet exist.
- [ ] **Step 3: Implement the panel and wiring.** Use existing widget styles/chooser patterns; no custom styling framework. Show a short heading/explanation, file edit/choose, episode spin range 1..999999, force unchecked and explanation, start/stop. The panel only emits values; guard at emission as well as MainWindow. `set_state` must disable all mutable inputs on busy, enable stop only for running, and enable start only when project selected, nonblank path and not busy. `clear()` clears video (and resets episode to 1; user must confirm). Keep user text intact except strip surrounding whitespace at submission. Use absolute chooser paths; preserve typed relative-path semantics by resolving against the current working directory before register.

MainWindow adds production above cards, places RunPanel behind a checkable `QPushButton("高级：分阶段运行")` with its contents hidden initially. Keep `window.run_panel` and its old wiring. Route new signals as follows (complete with existing Chinese error style and busy refresh):

```python
def _start_production(self, episode: int, video: Path, force: bool) -> None:
    if self._record is None:
        self.detail_error.setText("请先选择项目。")
        return
    if (self.controller.running or self.controller.workers_pending
            or self.import_thread is not None or self._close_after_worker_finished):
        self.detail_error.setText("已有任务正在运行或清理，请等待结束后重试。")
        return
    try:
        EpisodeService(self._record.project_file).register(episode=episode, video=video.resolve())
    except (OSError, ValueError) as error:
        self.detail_error.setText(f"无法登记剧集：{error}。请检查文件和集号后重试。")
        return
    self.detail_error.clear()
    self._refresh_cards()
    self._start_run(episode, None, force)
```

Account for the existing application-global lock: a controller in another window must reject one-click submission **before registration**; use the existing lock abstraction rather than introducing a second lock (extend controller minimally if necessary). Guard all submission paths during pending cleanup, and refresh state on `worker_finished` even when not closing so controls unlock at the right moment. Keep the existing close confirmation/wait behavior. File chooser is modal: generation-check its result against the current project so switching project while chooser runs cannot repopulate stale selection. Existing add/import/config behavior and explicit-stage semantics remain unchanged.

- [ ] **Step 4: Update README and run green.** Beside desktop launch docs explain: select show -> video -> episode -> 开始制作; force unchecked reuses steps, checked matches `--force`; check/OCR follow project config; logs and MP4 card reused; advanced stages collapsed. Run `uv run pytest tests/test_gui_production.py -q`, then `uv run pytest tests/ -q` and `rtk uv run ruff check src/tenmin/gui tests/test_gui_production.py tests/test_gui_pipeline_controller.py`. All default tests should pass; optional marked tests remain skipped. No real full production is required for automated acceptance.
- [ ] **Step 5: Commit.** Stage only this task's files (plus controller/test adjustments if global-lock guard needs them) and commit `feat(gui): add one-click episode production`.

## Plan self-review and execution

- [x] Coverage: default/check semantics Task 1; UI, registration, force, error/retry, busy/stop/close, project reset, artifacts and docs Task 2.
- [x] Shared signatures agree: `None` survives controller boundary; widget emits `(int, Path, bool)` and MainWindow calls existing service.
- [x] No unrelated pipeline/config changes or added dependencies.
- [ ] Execute Task 1 and task review.
- [ ] Execute Task 2 and task review.
- [ ] Whole-branch review and final fresh verification; present branch integration options before merging.

Execution follows the repository's declared Subagent-Driven Development workflow; the alternative is inline execution if the user requests it.
