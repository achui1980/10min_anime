# Tenmin Desktop GUI Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build the first local PySide6 GUI that can discover/create projects, register episodes, run one pipeline task, show logs/progress, and open artifacts.

**Architecture:** Keep Qt-only presentation in `tenmin/gui`, adapt existing project/pipeline APIs through small services, and execute `run_pipeline` inside one guarded worker thread. The GUI remains a thin shell over `ProjectConfig`, `register_episode`, `load_project`, and `ProgressReporter`; it owns no duplicate pipeline state.

**Tech Stack:** Python 3.12+, PySide6, Pydantic, ruamel.yaml, pytest, pytest-qt, existing Tenmin pipeline modules.

---

## Task 1: Add GUI runtime dependency and application entry point

**Files:**
- Modify: `pyproject.toml`
- Create: `src/tenmin/gui/__init__.py`
- Create: `src/tenmin/gui/app.py`
- Create: `src/tenmin/gui/main_window.py`
- Create: `tests/test_gui_app.py`

- [ ] **Step 0: Add the Qt test dependency**

```toml
# pyproject.toml dependency-groups dev add:
"pytest-qt>=4.4",
```

- [ ] **Step 1: Write the failing Qt dependency smoke test**

```python
# tests/test_gui_app.py
from tenmin.gui.app import create_app


def test_create_app_returns_qapplication_and_window(qtbot):
    app, window = create_app()
    qtbot.addWidget(window)
    window.show()
    assert window.windowTitle() == "Tenmin"
```

- [ ] **Step 2: Run the test to verify it fails**

Run: `uv run pytest tests/test_gui_app.py -q`

Expected: FAIL because `tenmin.gui.app` is not defined or PySide6 is missing.

- [ ] **Step 3: Add PySide6 and create the minimal application**

```toml
# pyproject.toml dependencies add:
"pyside6>=6.8",
```

```python
# src/tenmin/gui/__init__.py
"""Local PySide6 desktop interface for Tenmin."""
```

```python
# src/tenmin/gui/app.py
from __future__ import annotations

import sys

from PySide6.QtWidgets import QApplication

from tenmin.gui.main_window import MainWindow


def create_app() -> tuple[QApplication, MainWindow]:
    app = QApplication.instance() or QApplication(sys.argv)
    window = MainWindow()
    return app, window


def main() -> int:
    app, window = create_app()
    window.show()
    return app.exec()
```

```python
# src/tenmin/gui/main_window.py
from PySide6.QtWidgets import QMainWindow


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Tenmin")
```

- [ ] **Step 4: Synchronize dependencies**

Run: `uv sync`

- [ ] **Step 5: Run the smoke test**

Run: `uv run pytest tests/test_gui_app.py -q`

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml src/tenmin/gui tests/test_gui_app.py uv.lock
git commit -m "feat(gui): add minimal PySide6 application shell"
```

## Task 2: Implement project discovery and persistence adapter

**Files:**
- Create: `src/tenmin/gui/project_store.py`
- Create: `tests/test_gui_project_store.py`
- Modify: `src/tenmin/gui/main_window.py`

- [ ] **Step 1: Write failing project-store tests**

```python
# tests/test_gui_project_store.py
from pathlib import Path

from tenmin.gui.project_store import ProjectRecord, ProjectStore


def test_discovery_finds_only_dirs_with_project_yaml(tmp_path: Path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "project.yaml").write_text(
        "show: A\nslug: a\n", encoding="utf-8"
    )
    (tmp_path / "b").mkdir()

    records = ProjectStore(tmp_path).discover()

    assert [record.slug for record in records] == ["a"]


def test_create_project_reuses_existing_template(tmp_path: Path):
    store = ProjectStore(tmp_path)

    record = store.create(
        slug="saijo",
        show="Saijo",
        source_language="ja",
        target_language="zh",
        provider="minimax",
        model="MiniMax-M3",
        voice="zh-CN-YunxiNeural",
        rate="+0%",
    )

    assert record.project_file == tmp_path / "saijo" / "project.yaml"
    assert record.project_file.is_file()


def test_load_project_is_bound_to_yaml_directory(tmp_path: Path):
    store = ProjectStore(tmp_path)
    record = store.create(slug="saijo", show="Saijo")

    cfg = store.load(record)

    assert cfg.slug == "saijo"
    assert cfg.root == tmp_path / "saijo"
```

- [ ] **Step 2: Run tests and verify failure**

Run: `uv run pytest tests/test_gui_project_store.py -q`

Expected: FAIL because `tenmin.gui.project_store` is absent.

- [ ] **Step 3: Implement project adapter**

```python
# src/tenmin/gui/project_store.py
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from tenmin.cli import build_project_template
from tenmin.config import ProjectConfig, load_project
from tenmin.atomic import write_text
import yaml


@dataclass(frozen=True)
class ProjectRecord:
    slug: str
    show: str
    project_file: Path


class ProjectStore:
    def __init__(self, work_dir: Path) -> None:
        self.work_dir = Path(work_dir)

    def discover(self) -> list[ProjectRecord]:
        records: list[ProjectRecord] = []
        if not self.work_dir.is_dir():
            return records
        for project_dir in sorted(self.work_dir.iterdir()):
            project_file = project_dir / "project.yaml"
            if not project_dir.is_dir() or not project_file.is_file():
                continue
            try:
                cfg = load_project(project_file)
            except (OSError, ValueError):
                continue
            records.append(
                ProjectRecord(
                    slug=cfg.slug,
                    show=cfg.show,
                    project_file=project_file,
                )
            )
        return records

    def create(
        self,
        *,
        slug: str,
        show: str,
        source_language: str = "ja",
        target_language: str = "zh",
        provider: str = "minimax",
        model: str = "MiniMax-M3",
        voice: str = "zh-CN-YunxiNeural",
        rate: str = "+0%",
    ) -> ProjectRecord:
        project_dir = self.work_dir / slug
        project_file = project_dir / "project.yaml"
        if project_file.exists():
            raise FileExistsError(f"项目已存在：{project_file}")
        project_dir.mkdir(parents=True, exist_ok=False)
        (project_dir / "srt").mkdir()
        payload = build_project_template(slug)
        payload["show"] = show
        payload["locale"]["convert_traditional"] = True
        payload["llm"]["provider"] = provider
        payload["llm"]["model"] = model
        payload["render"]["voice"] = voice
        payload["render"]["rate"] = rate
        write_text(
            project_file,
            yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
        )
        return ProjectRecord(slug=slug, show=show, project_file=project_file)

    def load(self, record: ProjectRecord) -> ProjectConfig:
        return load_project(record.project_file)
```

`source_language` and `target_language` are accepted for wizard completeness but no project field stores source/target language as separate text in this version; locale/translation behavior remains unchanged. Do not add speculative locale fields.

- [ ] **Step 4: Run project-store tests**

Run: `uv run pytest tests/test_gui_project_store.py -q`

Expected: PASS.

- [ ] **Step 5: Wire discovery into `MainWindow`**

Create project cards in a `QListWidget`. `MainWindow.refresh_projects(work_dir: Path)` calls `ProjectStore(work_dir).discover()`, clears the list, and adds `slug — show` items. Store the `ProjectRecord.project_file` in item data.

- [ ] **Step 6: Commit**

```bash
git add src/tenmin/gui/project_store.py src/tenmin/gui/main_window.py tests/test_gui_project_store.py
git commit -m "feat(gui): discover and create Tenmin projects"
```

## Task 3: Implement episode registration and batch import adapter

**Files:**
- Create: `src/tenmin/gui/episode_service.py`
- Create: `tests/test_gui_episode_service.py`

- [ ] **Step 1: Write failing adapter tests**

```python
# tests/test_gui_episode_service.py
from pathlib import Path

from tenmin.config import load_project
from tenmin.gui.episode_service import EpisodeService


def test_register_episode_records_absolute_video(tmp_path: Path):
    project_file = tmp_path / "project.yaml"
    project_file.write_text(
        "show: Test\nslug: test\nepisodes: []\n",
        encoding="utf-8",
    )
    video = tmp_path / "E02.mkv"
    video.touch()

    cfg = EpisodeService(project_file).register(
        episode=2,
        video=video,
        srt=None,
    )

    assert cfg.episodes[0].number == 2
    assert cfg.episodes[0].video == str(video.resolve())


def test_register_episode_rejects_srt_without_video(tmp_path: Path):
    project_file = tmp_path / "project.yaml"
    project_file.write_text(
        "show: Test\nslug: test\nepisodes: []\n",
        encoding="utf-8",
    )

    try:
        EpisodeService(project_file).register(
            episode=2,
            video=None,
            srt=tmp_path / "E02.srt",
        )
    except ValueError as error:
        assert "video" in str(error)
    else:
        raise AssertionError("expected ValueError")
```

- [ ] **Step 2: Run tests and verify failure**

Run: `uv run pytest tests/test_gui_episode_service.py -q`

Expected: FAIL because `EpisodeService` is absent.

- [ ] **Step 3: Implement episode adapter**

```python
# src/tenmin/gui/episode_service.py
from __future__ import annotations

from pathlib import Path

from tenmin.config import ProjectConfig, load_project
from tenmin.pipeline import register_episode


class EpisodeService:
    def __init__(self, project_file: Path) -> None:
        self.project_file = Path(project_file)

    def load(self) -> ProjectConfig:
        return load_project(self.project_file)

    def register(
        self,
        *,
        episode: int,
        video: Path | None,
        srt: Path | None = None,
    ) -> ProjectConfig:
        if srt is not None and video is None:
            raise ValueError("SRT 必须和 video 一起登记")
        if video is None:
            raise ValueError("登记集必须提供 video")
        cfg = load_project(self.project_file)
        return register_episode(
            cfg,
            episode=episode,
            srt=srt,
            video=video,
        )

    def import_directory(
        self,
        directory: Path,
        *,
        yes: bool = True,
    ) -> list[ProjectConfig]:
        from tenmin.importer import build_import_plan

        cfg = load_project(self.project_file)
        plan = build_import_plan(cfg, directory)
        if not yes:
            raise ValueError("GUI batch import requires explicit confirmation")
        return [self.register(
            episode=item.episode,
            video=item.video,
            srt=item.srt,
        ) for item in plan.entries]
```

The exact `build_import_plan` return shape and entry fields must be checked against `src/tenmin/importer.py` while implementing this task; do not invent an import API. If the importer has no public confirmation-neutral return type, add a focused public function rather than moving importer logic into Qt.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_gui_episode_service.py -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/tenmin/gui/episode_service.py tests/test_gui_episode_service.py
git commit -m "feat(gui): adapt episode registration and import"
```

## Task 4: Implement the guarded pipeline worker

**Files:**
- Create: `src/tenmin/gui/pipeline_worker.py`
- Create: `tests/test_gui_pipeline_worker.py`

- [ ] **Step 1: Write worker lifecycle tests**

```python
# tests/test_gui_pipeline_worker.py
import asyncio

from tenmin.gui.pipeline_worker import PipelineWorker, PipelineTaskLock


def test_global_task_lock_allows_only_one_run():
    lock = PipelineTaskLock()

    assert lock.try_acquire("first")
    assert not lock.try_acquire("second")

    lock.release("first")
    assert lock.try_acquire("second")


def test_worker_forwards_stage_events(qtbot):
    events: list[tuple[str, str]] = []
    worker = PipelineWorker(
        run_callable=lambda reporter: asyncio.sleep(0),
        reporter_callbacks={},
    )
    worker.stage_started.connect(lambda stage: events.append(("start", stage)))
    worker.start()
    qtbot.waitUntil(lambda: worker.isFinished())
    assert events == []
```

The worker test should use a fake run callable and a fake `ProgressReporter` implementation. Test stage_start, substep, success, failure, stop, and lock release. Do not call real providers or `run_pipeline`.

- [ ] **Step 2: Run tests and verify failure**

Run: `uv run pytest tests/test_gui_pipeline_worker.py -q`

Expected: FAIL because `PipelineWorker` and `PipelineTaskLock` are absent.

- [ ] **Step 3: Implement worker and global lock**

```python
# src/tenmin/gui/pipeline_worker.py
from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, Signal, Slot

from tenmin.progress import ProgressReporter


class PipelineTaskLock:
    def __init__(self) -> None:
        self._owner: str | None = None

    def try_acquire(self, owner: str) -> bool:
        if self._owner is not None:
            return False
        self._owner = owner
        return True

    def release(self, owner: str) -> None:
        if self._owner == owner:
            self._owner = None


class _GuiReporter(ProgressReporter):
    def __init__(self, signals: "PipelineSignals") -> None:
        self.signals = signals

    def stage_start(self, stage: str) -> None:
        self.signals.stage_started.emit(stage)

    def stage_skip(self, stage: str) -> None:
        self.signals.stage_skipped.emit(stage)

    def stage_done(self, stage: str) -> None:
        self.signals.stage_done.emit(stage)

    def substep(self, stage: str, current: int, total: int, label: str) -> None:
        self.signals.substep.emit(stage, current, total, label)

    def episode_start(self, number: int, index: int, total: int) -> None:
        self.signals.episode_started.emit(number, index, total)

    def episode_done(self, number: int, index: int, total: int) -> None:
        self.signals.episode_done.emit(number, index, total)


class PipelineSignals(QObject):
    stage_started = Signal(str)
    stage_skipped = Signal(str)
    stage_done = Signal(str)
    substep = Signal(str, int, int, str)
    episode_started = Signal(int, int, int)
    episode_done = Signal(int, int, int)
    succeeded = Signal(object)
    failed = Signal(object)


class PipelineWorker(QRunnable):
    def __init__(
        self,
        run_callable: Callable[[ProgressReporter], Awaitable[Any]],
    ) -> None:
        super().__init__()
        self.signals = PipelineSignals()
        self.run_callable = run_callable
        self._cancel_requested = False

    def request_stop(self) -> None:
        self._cancel_requested = True
        loop = getattr(self, "_loop", None)
        task = getattr(self, "_task", None)
        if loop is not None and task is not None:
            loop.call_soon_threadsafe(task.cancel)

    @Slot()
    def run(self) -> None:
        async def execute() -> Any:
            task = asyncio.create_task(
                self.run_callable(_GuiReporter(self.signals))
            )
            self._task = task
            self._loop = asyncio.get_running_loop()
            return await task

        try:
            result = asyncio.run(execute())
        except asyncio.CancelledError:
            self.signals.failed.emit(CancelledError())
        except Exception as error:
            self.signals.failed.emit(error)
        else:
            self.signals.succeeded.emit(result)
```

Use `asyncio.CancelledError` directly for cooperative cancellation rather than redefining a GUI cancellation exception. Ensure `_cancel_requested` is checked while execution is active and call `task.cancel()` on stop; do not terminate the Qt process.

- [ ] **Step 4: Run worker tests**

Run: `uv run pytest tests/test_gui_pipeline_worker.py -q`

Expected: PASS.

- [ ] **Step 5: Add lock release in success/failure paths**

The `MainWindow` or a `PipelineController` owns `PipelineTaskLock`. It acquires before `QThreadPool.start(worker)`, connects succeeded/failed to lock release, and disables Start for every project while the owner is active.

- [ ] **Step 6: Commit**

```bash
git add src/tenmin/gui/pipeline_worker.py tests/test_gui_pipeline_worker.py
git commit -m "feat(gui): add guarded pipeline worker"
```

## Task 5: Build project and episode views

**Files:**
- Create: `src/tenmin/gui/widgets/project_list.py`
- Create: `src/tenmin/gui/widgets/episode_list.py`
- Create: `src/tenmin/gui/widgets/run_panel.py`
- Create: `src/tenmin/gui/widgets/log_panel.py`
- Modify: `src/tenmin/gui/main_window.py`
- Create: `tests/test_gui_widgets.py`

- [ ] **Step 1: Write widget tests**

```python
# tests/test_gui_widgets.py
from tenmin.gui.widgets.episode_list import EpisodeCard
from tenmin.gui.widgets.run_panel import RunPanel


def test_episode_card_shows_artifact_buttons_only_for_existing_files(tmp_path, qtbot):
    mp4 = tmp_path / "E02.mp4"
    mp4.touch()
    card = EpisodeCard(episode=2, mp4=mp4, subtitle=None, script=None, report=None)
    qtbot.addWidget(card)
    assert card.mp4_button.isEnabled()
    assert not card.subtitle_button.isEnabled()


def test_run_panel_rejects_running_second_task(qtbot):
    panel = RunPanel(stages=["ingest", "script", "render"])
    qtbot.addWidget(panel)
    panel.set_running(True)
    assert not panel.start_button.isEnabled()
    assert panel.stop_button.isEnabled()
```

- [ ] **Step 2: Run tests and verify failure**

Run: `uv run pytest tests/test_gui_widgets.py -q`

Expected: FAIL because widget modules are absent.

- [ ] **Step 3: Implement focused widgets**

`ProjectList`:

- `QListWidget`;
- refreshes from `ProjectStore.discover()`;
- emits `project_selected(ProjectRecord)`;
- exposes Create and Trash buttons.

`EpisodeCard`:

- episode number;
- source status;
- latest run status;
- buttons for MP4, subtitle, narration/script, and report;
- disabled artifact buttons for missing files.

`RunPanel`:

- episode combo;
- stage checkboxes generated from `tenmin.pipeline.STAGES`;
- force checkbox;
- start/stop buttons;
- emits `start_requested(episode, stages, force)` and `stop_requested()`.

`LogPanel`:

- recent text area;
- expand/collapse for full project-local GUI log;
- appends stage/substep events.

- [ ] **Step 4: Wire widgets to `MainWindow`**

Keep project list and episode detail in the same workspace. The default detail view is episode cards. Project configuration and log views are secondary tabs/panels.

- [ ] **Step 5: Run widget tests**

Run: `uv run pytest tests/test_gui_widgets.py -q`

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/tenmin/gui/main_window.py src/tenmin/gui/widgets tests/test_gui_widgets.py
git commit -m "feat(gui): add project episode run and log views"
```

## Task 6: Build project wizard and common configuration form

**Files:**
- Create: `src/tenmin/gui/project_wizard.py`
- Create: `src/tenmin/gui/config_form.py`
- Create: `tests/test_gui_forms.py`

- [ ] **Step 1: Write round-trip form tests**

```python
# tests/test_gui_forms.py
from pathlib import Path

from tenmin.gui.config_form import apply_common_config
from tenmin.config import load_project


def test_apply_common_config_preserves_unexposed_fields(tmp_path: Path):
    project_file = tmp_path / "project.yaml"
    project_file.write_text(
        "show: Test\nslug: test\nllm:\n"
        "  provider: minimax\n"
        "  model: MiniMax-M3\n"
        "  budget_tolerance: 0.12\n"
        "render:\n"
        "  voice: zh-CN-YunxiNeural\n"
        "  rate: +0%\n"
        "  font_size: 52\n",
        encoding="utf-8",
    )

    apply_common_config(
        project_file,
        llm_provider="gemini",
        llm_model="gemini-test",
        voice="zh-CN-XiaoxiaoNeural",
        rate="+10%",
        hardsub=False,
        subtitle_font_name="PingFang SC",
    )

    cfg = load_project(project_file)
    assert cfg.llm.provider == "gemini"
    assert cfg.llm.model == "gemini-test"
    assert cfg.render.voice == "zh-CN-XiaoxiaoNeural"
    assert cfg.render.rate == "+10%"
```

- [ ] **Step 2: Run tests and verify failure**

Run: `uv run pytest tests/test_gui_forms.py -q`

Expected: FAIL because form modules are absent.

- [ ] **Step 3: Implement wizard and partial YAML update**

Use ruamel.yaml round-trip helpers already used by `pipeline.py`, not `yaml.safe_dump`, so comments and unrelated keys survive.

`project_wizard.py` fields:

- slug;
- show name;
- source language display (informational in first version);
- target language display;
- provider combo;
- model input;
- voice input;
- rate input.

Before creating, validate:

- slug is non-empty and no existing project directory;
- show is non-empty;
- provider is a supported literal;
- model is non-empty;
- rate matches existing render convention.

`config_form.py` uses `pipeline.load_round_trip` and `pipeline.dump_round_trip` or extracts an equivalent public round-trip helper. It changes only:

- `llm.provider`;
- `llm.model`;
- `render.voice`;
- `render.rate`;
- `ocr.enabled`;
- `render.subtitle_font_name`;
- optionally fields already approved for subtitle style.

- [ ] **Step 4: Run form tests**

Run: `uv run pytest tests/test_gui_forms.py -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/tenmin/gui/project_wizard.py src/tenmin/gui/config_form.py tests/test_gui_forms.py
git commit -m "feat(gui): add project wizard and common config form"
```

## Task 7: Connect worker, provider construction, and artifact discovery

**Files:**
- Create: `src/tenmin/gui/artifacts.py`
- Create: `src/tenmin/gui/pipeline_controller.py`
- Create: `tests/test_gui_pipeline_controller.py`
- Modify: `src/tenmin/gui/main_window.py`

- [ ] **Step 1: Write controller tests**

```python
# tests/test_gui_pipeline_controller.py
from tenmin.gui.pipeline_controller import PipelineController


def test_controller_rejects_start_when_locked():
    controller = PipelineController()
    owner = "first"
    assert controller.start(owner=owner)
    assert not controller.start(owner="second")
    controller.stop(owner=owner)
```

The controller tests must verify:

- provider is built only when script/translate is selected;
- TTS engine is built only when voice is selected;
- stopping releases the lock after the worker signal arrives;
- success/failure reload artifact state;
- `PIPELINE_ERRORS` are surfaced in Chinese UI-friendly form.

- [ ] **Step 2: Run tests and verify failure**

Run: `uv run pytest tests/test_gui_pipeline_controller.py -q`

Expected: FAIL because controller modules are absent.

- [ ] **Step 3: Implement artifact adapter**

```python
# src/tenmin/gui/artifacts.py
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from tenmin.config import ProjectConfig
from tenmin.pipeline import Paths


@dataclass(frozen=True)
class EpisodeArtifacts:
    mp4: Path | None
    subtitle: Path | None
    script: Path | None
    report: Path | None


def find_artifacts(cfg: ProjectConfig, episode: int) -> EpisodeArtifacts:
    paths = Paths(cfg.root)
    candidates = {
        "mp4": paths.rendered_video(episode),
        "subtitle": paths.zh_srt(episode),
        "script": paths.narration(episode),
        "report": cfg.root / "08_check" / f"E{episode:02d}" / "report.html",
    }
    return EpisodeArtifacts(
        mp4=candidates["mp4"] if candidates["mp4"].is_file() else None,
        subtitle=candidates["subtitle"] if candidates["subtitle"].is_file() else None,
        script=candidates["script"] if candidates["script"].is_file() else None,
        report=candidates["report"] if candidates["report"].is_file() else None,
    )
```

Verify exact `Paths` method names before coding: inspect `pipeline.Paths` rather than assuming names such as `rendered_video`, `zh_srt`, or `narration`.

Task 7 integration must populate and refresh each episode card's MP4, subtitle,
narration, script, and report paths, and connect its artifact-open requests to an
OS open adapter. Task 5 deliberately leaves discovery and opening unwired.

- [ ] **Step 4: Implement controller seams**

`PipelineController.start_project_run(...)`:

- reload `ProjectConfig` immediately before construction;
- acquire global lock;
- select provider only if `"script"` or `"translate"` is in stages;
- select TTS engine only if `"voice"` is in stages;
- construct `PipelineWorker` with an async lambda calling `run_pipeline`;
- use `episode=episode`;
- pass `only=stages`;
- pass `force=force`;
- pass `_GuiReporter`;
- pass `check_results` and `check_errors` if check is selected;
- connect all signals;
- add to `QThreadPool.globalInstance()`.

Provider construction must reuse `build_provider(cfg.llm, Settings())`. TTS construction must reuse `build_tts_engine(cfg.render)`.

- [ ] **Step 5: Run tests**

Run: `uv run pytest tests/test_gui_pipeline_controller.py tests/test_gui_widgets.py tests/test_gui_pipeline_worker.py -q`

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/tenmin/gui/artifacts.py src/tenmin/gui/pipeline_controller.py src/tenmin/gui/main_window.py tests/test_gui_pipeline_controller.py
git commit -m "feat(gui): connect worker to Tenmin pipeline"
```

## Task 8: Add Trash deletion and project list actions

**Files:**
- Modify: `src/tenmin/gui/project_store.py`
- Modify: `src/tenmin/gui/main_window.py`
- Create: `tests/test_gui_project_actions.py`

- [ ] **Step 1: Write deletion tests**

```python
# tests/test_gui_project_actions.py
from pathlib import Path

from tenmin.gui.project_store import ProjectStore


def test_move_project_to_trash_requires_confirmation(monkeypatch, tmp_path: Path):
    project_dir = tmp_path / "saijo"
    project_dir.mkdir()
    store = ProjectStore(tmp_path)
    called: list[Path] = []
    monkeypatch.setattr(
        store,
        "_move_to_trash",
        lambda path: called.append(path),
    )

    store.move_to_trash(project_dir, confirmed=True)

    assert called == [project_dir]


def test_move_project_to_trash_rejects_unconfirmed(tmp_path: Path):
    project_dir = tmp_path / "saijo"
    project_dir.mkdir()

    try:
        ProjectStore(tmp_path).move_to_trash(project_dir, confirmed=False)
    except PermissionError:
        pass
    else:
        raise AssertionError("expected PermissionError")
```

- [ ] **Step 2: Run tests and verify failure**

Run: `uv run pytest tests/test_gui_project_actions.py -q`

Expected: FAIL because Trash adapter is absent.

- [ ] **Step 3: Implement explicit confirmation and macOS Trash**

Do not use `shutil.rmtree`. Use `NSWorkspace.recycleURLs` via pyobjc only if that framework is available, or invoke the macOS `osascript` File `move to trash` path as a focused helper. The implementation must be macOS-gated and return an actionable error on other platforms.

The Qt confirmation dialog is mandatory. `move_to_trash` must receive `confirmed=True`; direct calls with false raise `PermissionError`.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_gui_project_actions.py -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/tenmin/gui/project_store.py src/tenmin/gui/main_window.py tests/test_gui_project_actions.py
git commit -m "feat(gui): add confirmed project trash actions"
```

## Task 9: Add CLI entry point and desktop launch documentation

**Files:**
- Modify: `pyproject.toml`
- Create: `README` section only (no new standalone documentation file)
- Create: `tests/test_gui_cli_entry.py`

- [ ] **Step 1: Write entry-point test**

```python
# tests/test_gui_cli_entry.py
from pathlib import Path


def test_gui_entry_points_to_module_in_pyproject():
    text = Path("pyproject.toml").read_text(encoding="utf-8")
    assert 'tenmin-gui = "tenmin.gui.app:main"' in text
```

- [ ] **Step 2: Run test and verify failure**

Run: `uv run pytest tests/test_gui_cli_entry.py -q`

Expected: FAIL because entry point is absent.

- [ ] **Step 3: Add entry point and README launch instructions**

```toml
[project.scripts]
tenmin = "tenmin.cli:app"
tenmin-gui = "tenmin.gui.app:main"
```

README section:

```bash
uv sync
uv run tenmin-gui
```

State that it opens the repository-local `work/` directory and no `.app/.dmg` is produced.

- [ ] **Step 4: Run entry test**

Run: `uv run pytest tests/test_gui_cli_entry.py -q`

Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add pyproject.toml README.md tests/test_gui_cli_entry.py
git commit -m "feat(gui): add tenmin-gui launcher"
```

## Task 10: Wire project creation, settings, and episode registration into the window

**Files:**
- Create: `src/tenmin/gui/episode_dialog.py`
- Create: `src/tenmin/gui/import_preview_worker.py`
- Modify: `src/tenmin/gui/main_window.py`
- Modify: `src/tenmin/gui/config_form.py`
- Modify: `tests/test_gui_widgets.py`
- Create: `tests/test_gui_workflow_integration.py`

- [ ] **Step 1: Add failing workflow integration tests**

Use temporary projects and fake video/SRT files. `MainWindow` must accept `work_dir: Path = Path("work")` so tests can isolate project state. The concrete tests must be named:

- `test_create_project_action_opens_wizard_and_selects_created_project`: replace the dialog with an accepted wizard whose `record` is created through `ProjectStore`; click the project list create button; assert the list contains and selects that record.
- `test_single_episode_action_registers_video_and_optional_srt`: select a project, replace `EpisodeDialog.exec()` with an accepted dialog exposing `episode_number`, `video_path`, and `srt_path`; click Add Episode; reload `project.yaml` and assert both sources are registered.
- `test_import_preview_cancel_never_applies_plan`: call the completed preview handler with a real `ImportPlan`, mock the confirmation response to No, assert `EpisodeService.apply_import_plan` was not called and project YAML bytes are unchanged.
- `test_import_preview_confirm_applies_exact_plan`: mock confirmation to Yes, assert the identical plan object is passed to `EpisodeService.apply_import_plan`, then assert the project detail refreshes.
- `test_project_settings_form_loads_and_saves`: select a project, assert `CommonConfigForm` is installed in the settings tab, edit the model, click Save, and verify only the common-config fields changed while a YAML comment and an unexposed field remain.
- `test_import_preview_worker_runs_async_planning_off_ui_thread`: use a fake async `EpisodeService.preview_import_directory`; wait on the worker’s plan-ready signal and assert the plan reaches the window without blocking the Qt event loop.

All tests use monkeypatches/fakes for provider factory, confirmation dialog, and async preview. Do not invoke real LLM, ffprobe, network, or Trash calls.

- [ ] **Step 2: Run the tests and verify failure**

Run: `uv run pytest tests/test_gui_workflow_integration.py tests/test_gui_widgets.py -q`

Expected: FAIL because MainWindow has no connected create, episode, import, or settings actions.

- [ ] **Step 3: Add the single-episode dialog**

`EpisodeDialog` is a focused `QDialog` with:

- positive integer episode number;
- video chooser (required);
- optional SRT chooser;
- inline validation and accepted values.

Expose accepted values as `episode_number: int`, `video_path: Path`, and `srt_path: Path | None`.
The dialog must not copy media itself. On acceptance, MainWindow delegates to `EpisodeService.register(...)`.

- [ ] **Step 4: Connect project creation**

Connect `ProjectList.create_requested` to a handler that creates `ProjectWizard(ProjectStore(work_dir), parent=self)`, executes it, and on acceptance refreshes the project list and selects the created record. Cancellation performs no writes.

- [ ] **Step 5: Connect project settings**

Replace the static settings label with the existing common-config widget. Load it from the selected project’s current values. Save through the existing round-trip update helper, reload the project, and refresh episode state. Keep source/target language informational as designed; do not claim they affect pipeline output.

- [ ] **Step 6: Connect single-episode registration**

Show an “Add episode” action only when a project is selected. On dialog acceptance, delegate to `EpisodeService.register`, reload the project, and refresh the episode cards/run selector. Show `ValueError`, `FileNotFoundError`, and `ProjectConfigError` in the UI without swallowing unknown exceptions.

- [ ] **Step 7: Connect batch directory import with preview and confirmation**

Show an “Import directory” action only for a selected project. `ImportPreviewWorker` runs `asyncio.run(EpisodeService.preview_import_directory(directory))` in a `QThread` and emits `plan_ready(ImportPlan)` / `failed(Exception)` signals; AV matching or ambiguity resolution must not freeze Qt. Display `tenmin.importer.render_preview(plan, op_length=cfg.credits.op_length)` plus plan warnings. If there are no importable items, show the result and do not offer confirmation. Otherwise use a confirmation dialog defaulting to No. Only after Yes call `EpisodeService.apply_import_plan` with the exact returned plan. Cancellation must not write project YAML or copy SRTs. Surface planning/apply errors and refresh project/episodes only after successful apply.

- [ ] **Step 8: Run focused tests and lint**

Run: `uv run pytest tests/test_gui_workflow_integration.py tests/test_gui_widgets.py tests/test_gui_forms.py tests/test_gui_episode_service.py -q`

Expected: PASS with no real provider/media/network usage.

Run: `uv run ruff check src/tenmin/gui tests/test_gui_workflow_integration.py tests/test_gui_widgets.py`

Expected: no errors.

- [ ] **Step 9: Commit**

```bash
git add src/tenmin/gui/episode_dialog.py src/tenmin/gui/import_preview_worker.py src/tenmin/gui/main_window.py tests/test_gui_workflow_integration.py tests/test_gui_widgets.py
git commit -m "feat(gui): connect project and episode workflows"
```

## Task 11: End-to-end GUI smoke test and full verification

**Files:**
- Modify: `tests/test_gui_app.py`
- Modify: `tests/test_gui_workflow_integration.py`
- Add a local test fixture only under `tests/fixtures/gui/` if a real tiny video is needed
- No external API-key test

- [ ] **Step 1: Add a Qt smoke test for the project/workflow shell**

Test:

- open app;
- discover a fake project;
- create a project from the UI;
- register an episode through the UI;
- save a common config value;
- select project;
- render episode card;
- start fake pipeline;
- emit stage/substep/success signals;
- enable artifact open button;
- emit stop/failure and show recoverable state.
- verify closing during a run asks first, requests cooperative stop only after Yes, and waits for worker completion before exiting.

Do not test provider/network calls in this smoke test.

- [ ] **Step 2: Run focused GUI test suite**

Run: `PYTHONDONTWRITEBYTECODE=1 uv run pytest tests/test_gui_app.py tests/test_gui_project_store.py tests/test_gui_episode_service.py tests/test_gui_pipeline_worker.py tests/test_gui_widgets.py tests/test_gui_forms.py tests/test_gui_pipeline_controller.py tests/test_gui_project_actions.py tests/test_gui_cli_entry.py tests/test_gui_workflow_integration.py -q`

Expected: PASS.

- [ ] **Step 3: Run full test suite**

Run: `PYTHONDONTWRITEBYTECODE=1 uv run pytest tests/ -q`

Expected: existing suite remains green; GUI tests do not require real API keys or media.

- [ ] **Step 4: Run formatting/lint**

Run: `uv run ruff check src/tenmin/gui tests/test_gui*.py`

Expected: no errors.

- [ ] **Step 5: Perform local acceptance**

Run: `uv run tenmin-gui`

Verify:

1. an existing project under `work/` appears;
2. creating a project writes a valid `project.yaml`;
3. registering a fake episode writes video/SRT fields;
4. a fake or real selected stage shows progress;
5. stop leaves completed artifacts available;
6. rerun works;
7. artifact buttons open existing files.

- [ ] **Step 6: Commit verification**

```bash
git add src tests README.md pyproject.toml uv.lock
git commit -m "test(gui): add desktop GUI verification"
```
