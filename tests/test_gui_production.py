from functools import wraps
from pathlib import Path

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QFileDialog, QMessageBox

from tenmin.config import load_project
from tenmin.gui.episode_service import EpisodeService
from tenmin.gui.main_window import MainWindow
from tenmin.gui.project_store import ProjectStore
from tenmin.importer import ImportItem, ImportPlan, Pair, RangePreview
from tenmin.pipeline import Paths


class Queue:
    def __init__(self):
        self.workers = []

    def start(self, worker):
        self.workers.append(worker)

    def run(self):
        self.workers.pop(0).run()

    def cleanup(self):
        for worker in self.workers:
            worker.request_stop()
        while self.workers:
            self.run()


def drain_workers_after(test):
    """Clean up inside the test call, before pytest-qt tries to close windows."""
    @wraps(test)
    def wrapped(production, *args, **kwargs):
        try:
            return test(production, *args, **kwargs)
        finally:
            production[3].cleanup()
    return wrapped


@pytest.fixture
def production(tmp_path, qtbot, monkeypatch):
    import tenmin.gui.pipeline_controller as module

    record = ProjectStore(tmp_path / "work").create(slug="show", show="Show")
    queue = Queue()
    captured = []
    monkeypatch.setattr(module, "default_pool", lambda: queue)
    monkeypatch.setattr(module, "build_provider", lambda *_: object())
    monkeypatch.setattr(module, "build_tts_engine", lambda *_: object())

    async def run(cfg, _provider, **kwargs):
        captured.append({**kwargs, "config": cfg})
        kwargs["reporter"].stage_start("render")
        kwargs["reporter"].substep("render", 1, 1, "生成假视频")
        video = Paths(cfg.root).video(kwargs["episode"])
        video.parent.mkdir(parents=True, exist_ok=True)
        video.write_bytes(b"fake video")
        kwargs["reporter"].stage_done("render")
        return []

    monkeypatch.setattr(module, "run_pipeline", run)
    window = MainWindow(tmp_path / "work")
    qtbot.addWidget(window)
    window.project_list.list_widget.setCurrentRow(0)
    video = tmp_path / "第 10 集.mp4"
    video.touch()
    try:
        yield window, record, video, queue, captured
    finally:
        # Always finish queued workers, even when an assertion fails mid-run.
        queue.cleanup()
        window.import_thread = None
        window._close_after_worker_finished = False


@pytest.mark.parametrize("force", [False, True])
@drain_workers_after
def test_one_click_registers_first_episode_and_runs_defaults(production, force, monkeypatch):
    window, record, video, queue, captured = production
    record.project_file.write_text(
        "slug: show\nshow: Show\nepisodes: []\n"
        "ocr:\n  enabled: true\n  engine: vision_rapid\n"
        "llm:\n  model: configured-model\nrender:\n  voice: zh-CN-XiaoyiNeural\n",
        encoding="utf-8",
    )
    panel = window.production_panel
    panel.video_edit.setText(f"  {video}  ")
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
    cfg = captured[0]["config"]
    assert cfg.ocr.enabled and cfg.ocr.engine == "vision_rapid"
    assert cfg.llm.model == "configured-model"
    assert cfg.render.voice == "zh-CN-XiaoyiNeural"
    assert "成功" in window.episode_cards[0].state_label.text()
    assert "render 1/1：生成假视频" in window.log_panel.recent_text.toPlainText()
    assert panel.start_button.isEnabled()
    opened = []
    monkeypatch.setattr("tenmin.gui.main_window.QDesktopServices.openUrl",
                        lambda url: opened.append(url) or True)
    window.episode_cards[0].mp4_button.click()
    assert opened == [QUrl.fromLocalFile(str(Paths(cfg.root).video(10)))]


def test_panel_guards_inputs_emission_and_clears_project(qtbot):
    from tenmin.gui.widgets.production_panel import ProductionPanel

    panel = ProductionPanel()
    qtbot.addWidget(panel)
    emitted = []
    panel.start_requested.connect(lambda *args: emitted.append(args))
    panel.video_edit.setText(" video.mp4 ")
    panel._request_start()
    assert not emitted and not panel.start_button.isEnabled()
    panel.set_state(project_selected=True, busy=False, running=False)
    assert not panel.force_checkbox.isChecked()
    panel.episode_spin.setValue(999999)
    panel.start_button.click()
    assert emitted == [(999999, Path("video.mp4"), False)]
    assert panel.video_edit.text() == " video.mp4 "
    panel.set_state(project_selected=True, busy=True, running=False)
    for widget in (panel.video_edit, panel.choose_button, panel.episode_spin,
                   panel.force_checkbox, panel.start_button, panel.stop_button):
        assert not widget.isEnabled()
    panel._request_start()
    assert len(emitted) == 1
    panel.set_state(project_selected=True, busy=True, running=True)
    assert panel.stop_button.isEnabled()
    panel.set_state(project_selected=True, busy=False, running=False)
    panel.video_edit.setText("   ")
    panel._request_start()
    assert not panel.start_button.isEnabled() and len(emitted) == 1
    panel.clear()
    assert panel.video_edit.text() == "" and panel.episode_spin.value() == 1


@drain_workers_after
def test_no_project_and_blank_path_cannot_submit(production):
    window, record, video, queue, _ = production
    original = record.project_file.read_bytes()
    window.production_panel.start_requested.emit(10, Path(""), False)
    assert not queue.workers and record.project_file.read_bytes() == original
    window._clear_project()
    window.production_panel.start_requested.emit(10, video, False)
    assert "选择项目" in window.detail_error.text()
    assert not queue.workers and record.project_file.read_bytes() == original


@pytest.mark.parametrize("failure", ["missing", "service"])
@drain_workers_after
def test_registration_errors_allow_corrected_retry(production, monkeypatch, failure):
    window, record, video, queue, _ = production
    panel = window.production_panel
    original = record.project_file.read_bytes()
    real_register = EpisodeService.register
    if failure == "service":
        def fail(*_args, **_kwargs):
            raise ValueError("集号冲突")
        monkeypatch.setattr(EpisodeService, "register", fail)
    panel.video_edit.setText(str(video if failure == "service" else video.with_name("missing")))
    panel.start_button.click()
    assert "无法登记剧集" in window.detail_error.text()
    assert not queue.workers and record.project_file.read_bytes() == original
    assert panel.start_button.isEnabled()
    monkeypatch.setattr(EpisodeService, "register", real_register)
    panel.video_edit.setText(str(video))
    panel.start_button.click()
    assert len(queue.workers) == 1 and not window.detail_error.text()


@pytest.mark.parametrize("busy", ["running", "preview", "cleanup", "closing"])
@drain_workers_after
def test_busy_direct_submission_does_not_change_yaml(production, busy):
    window, record, video, queue, _ = production
    panel = window.production_panel
    if busy in ("running", "cleanup"):
        panel.start_requested.emit(10, video, False)
        if busy == "cleanup":
            queue.workers[0].signals.stopped.emit()
            assert not window.run_panel.start_button.isEnabled()
    elif busy == "preview":
        window.import_thread = object()
    else:
        window._close_after_worker_finished = True
    window._running_changed(window.controller.running)
    original = record.project_file.read_bytes()
    panel.start_requested.emit(11, video, False)
    assert record.project_file.read_bytes() == original
    assert "等待" in window.detail_error.text()
    assert not panel.start_button.isEnabled()
    assert not window.run_panel.start_button.isEnabled()
    if busy == "cleanup":
        queue.run()
        panel.video_edit.setText(str(video))
        assert panel.start_button.isEnabled()


@pytest.mark.parametrize("cleanup", [False, True])
@drain_workers_after
def test_other_window_lock_rejects_before_registration(production, qtbot, cleanup):
    window, record, video, queue, _ = production
    window.production_panel.start_requested.emit(10, video, False)
    if cleanup:
        queue.workers[0].signals.stopped.emit()
    other = MainWindow(window.work_dir)
    qtbot.addWidget(other)
    other.project_list.list_widget.setCurrentRow(0)
    original = record.project_file.read_bytes()
    other.production_panel.start_requested.emit(11, video, False)
    assert record.project_file.read_bytes() == original
    assert len(queue.workers) == 1
    assert "已有任务" in other.detail_error.text()


@drain_workers_after
def test_registration_holds_same_global_lock_atomically(production, qtbot, monkeypatch):
    window, record, video, queue, _ = production
    other = MainWindow(window.work_dir)
    qtbot.addWidget(other)
    other.project_list.list_widget.setCurrentRow(0)
    real_register = EpisodeService.register
    competing = []

    def register(service, **kwargs):
        # Attempt to race execution while registration owns the reservation.
        competing.append(other.controller.start_project_run(record.project_file, 10, None, False))
        return real_register(service, **kwargs)

    monkeypatch.setattr(EpisodeService, "register", register)
    window.production_panel.start_requested.emit(10, video, False)
    assert competing == [False]
    assert len(queue.workers) == 1 and window.controller.running


@drain_workers_after
def test_stop_returns_shared_worker_to_idle(production):
    window, _, video, queue, captured = production
    panel = window.production_panel
    panel.video_edit.setText(str(video))
    panel.start_button.click()
    panel.stop_button.click()
    queue.run()
    assert not captured and not window.controller.running
    assert panel.start_button.isEnabled() and not panel.stop_button.isEnabled()
    assert "已停止" in window.episode_cards[0].state_label.text()


@drain_workers_after
def test_switch_and_modal_chooser_cannot_leak_video(production, monkeypatch):
    window, _, video, _, _ = production
    other = ProjectStore(window.work_dir).create(slug="other", show="Other")
    panel = window.production_panel
    panel.video_edit.setText(str(video))
    panel.episode_spin.setValue(10)
    window._select_project(other)
    assert not panel.video_edit.text() and panel.episode_spin.value() == 1
    panel.video_edit.setText("keep.mp4")
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: ("", ""))
    panel.choose_button.click()
    assert panel.video_edit.text() == "keep.mp4"

    def choose(*_args):
        window._select_project(other)
        return str(video), ""

    monkeypatch.setattr(QFileDialog, "getOpenFileName", choose)
    panel.choose_button.click()
    assert not panel.video_edit.text()
    monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *_: (str(video), ""))
    panel.choose_button.click()
    assert panel.video_edit.text() == str(video.resolve())


@drain_workers_after
def test_typed_relative_video_is_relative_to_cwd(production, monkeypatch):
    window, record, video, _, _ = production
    monkeypatch.chdir(video.parent)
    window.production_panel.video_edit.setText(f"  {video.name}  ")
    window.production_panel.start_button.click()
    assert load_project(record.project_file).episodes[0].video == video.resolve()


@drain_workers_after
def test_advanced_stages_remain_usable_but_start_collapsed(production):
    window, record, video, queue, captured = production
    assert window.run_panel.isHidden()
    window.advanced_toggle.click()
    assert not window.run_panel.isHidden()
    EpisodeService(record.project_file).register(episode=10, video=video)
    window._refresh_cards()
    for stage, checkbox in window.run_panel.stage_checkboxes.items():
        checkbox.setChecked(stage == "render")
    window.run_panel.start_button.click()
    queue.run()
    assert captured[0]["only"] == ["render"]


@drain_workers_after
def test_pending_cleanup_blocks_other_submission_paths(production, monkeypatch):
    window, record, video, queue, _ = production
    window.production_panel.start_requested.emit(10, video, False)
    queue.workers[0].signals.stopped.emit()
    original = record.project_file.read_bytes()
    opened = []
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: opened.append(True))
    monkeypatch.setattr("tenmin.gui.main_window.EpisodeDialog", lambda *_: opened.append(True))
    monkeypatch.setattr("tenmin.gui.main_window.ProjectWizard", lambda *a, **k: opened.append(True))
    window._add_episode()
    window._import_directory()
    window._create_project()
    window.run_panel.start_requested.emit(10, ["render"], False)
    assert not opened and len(queue.workers) == 1
    assert record.project_file.read_bytes() == original


@drain_workers_after
def test_import_directory_chooser_checks_project_generation(production, monkeypatch):
    window, _, _, _, _ = production
    other = ProjectStore(window.work_dir).create(slug="other", show="Other")

    def choose(*_args):
        window._select_project(other)
        return str(window.work_dir)

    monkeypatch.setattr(QFileDialog, "getExistingDirectory", choose)
    def unexpected_worker(*_args):
        pytest.fail("stale chooser must not start an import worker")
    monkeypatch.setattr("tenmin.gui.main_window.ImportPreviewWorker", unexpected_worker)
    window._import_directory()
    assert window.import_thread is None


@drain_workers_after
def test_close_waits_for_one_click_worker_cleanup(production, monkeypatch):
    window, _, video, queue, _ = production
    window.show()
    window.production_panel.start_requested.emit(10, video, False)
    monkeypatch.setattr(QMessageBox, "question", lambda *_: QMessageBox.StandardButton.Yes)
    window.close()
    assert window.isVisible() and not window.production_panel.start_button.isEnabled()
    queue.run()
    assert not window.isVisible() and not window.controller.workers_pending


@pytest.mark.parametrize("result", ["cancel", "confirm", "dialog_error", "apply_error", "empty"])
@drain_workers_after
def test_import_confirmation_stays_busy_after_worker_finished(production, monkeypatch, result):
    window, record, video, queue, _ = production
    panel = window.production_panel
    panel.video_edit.setText(str(video))
    workers = []
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *_: str(video.parent))
    monkeypatch.setattr("tenmin.gui.main_window.ImportPreviewWorker.start",
                        lambda worker: workers.append(worker))
    window.import_directory_button.click()
    worker = workers[0]
    plan = ImportPlan(items=[] if result == "empty" else [
        ImportItem(2, Pair(video, video.with_suffix(".srt")), False,
                   RangePreview(None, None, None, None)),
    ])
    before = record.project_file.read_bytes()
    observed = []

    def confirm(*_args):
        # QThread.finished can be delivered by the modal dialog's nested event loop.
        worker.finished.emit()
        assert window.import_thread is None
        panel.start_requested.emit(10, video, False)
        observed.append((
            record.project_file.read_bytes() == before, len(queue.workers),
            panel.start_button.isEnabled(), window.import_directory_button.isEnabled(),
        ))
        if result == "dialog_error":
            raise ValueError("模拟确认失败")
        return (QMessageBox.StandardButton.No if result == "cancel"
                else QMessageBox.StandardButton.Yes)

    def apply(_plan):
        assert not panel.start_button.isEnabled()
        if result == "apply_error":
            raise ValueError("模拟导入失败")
        return EpisodeService(record.project_file).register(episode=2, video=video)

    monkeypatch.setattr(QMessageBox, "question", confirm)
    monkeypatch.setattr(QMessageBox, "information", confirm)
    monkeypatch.setattr(worker.service, "apply_import_plan", apply)
    worker.plan_ready.emit(plan)
    assert observed == [(True, 0, False, False)], window.detail_error.text()
    assert not queue.workers
    assert panel.start_button.isEnabled()
    assert window.import_directory_button.isEnabled()
    if result != "confirm":
        assert record.project_file.read_bytes() == before
    else:
        assert [e.number for e in load_project(record.project_file).episodes] == [2]
    # All return/error paths must release the preview lifetime guard for a retry.
    panel.start_button.click()
    assert len(queue.workers) == 1
