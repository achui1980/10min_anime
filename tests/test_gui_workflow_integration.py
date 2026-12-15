import asyncio
import threading
from pathlib import Path

from PySide6.QtCore import QThreadPool, QTimer
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox

from tenmin.config import load_project
from tenmin.gui.config_form import CommonConfigForm
from tenmin.gui.episode_service import EpisodeService
from tenmin.gui.main_window import MainWindow
from tenmin.gui.project_store import ProjectStore
from tenmin.importer import ImportItem, ImportPlan, Pair, RangePreview


def project_window(tmp_path, qtbot):
    record = ProjectStore(tmp_path).create(slug="show", show="Show")
    window = MainWindow(work_dir=tmp_path)
    qtbot.addWidget(window)
    window.project_list.list_widget.setCurrentRow(0)
    return window, record


def plan_for(tmp_path):
    return ImportPlan(
        items=[ImportItem(2, Pair(tmp_path / "v.mkv", tmp_path / "v.srt"), False,
                          RangePreview(None, None, None, None))],
        warnings=["请检查"],
    )


def test_create_project_action_opens_wizard_and_selects_created_project(
    tmp_path, qtbot, monkeypatch,
):
    window = MainWindow(work_dir=tmp_path)
    qtbot.addWidget(window)

    class Wizard:
        def __init__(self, store, parent):
            self.store = store

        def exec(self):
            self.record = self.store.create(slug="new", show="New")
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr("tenmin.gui.main_window.ProjectWizard", Wizard)
    window.project_list.create_button.click()
    assert window.project_list.count() == 1
    assert window._record.slug == "new"


def test_single_episode_action_registers_video_and_optional_srt(tmp_path, qtbot, monkeypatch):
    window, record = project_window(tmp_path, qtbot)
    video, srt = tmp_path / "source.mkv", tmp_path / "source.srt"
    video.write_bytes(b"video")
    srt.write_text("1\n00:00:01,000 --> 00:00:02,000\nHello\n")

    class Dialog:
        episode_number, video_path, srt_path = 2, video, srt

        def __init__(self, parent):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr("tenmin.gui.main_window.EpisodeDialog", Dialog)
    window.add_episode_button.click()
    episode = load_project(record.project_file).episodes[0]
    assert episode.number == 2 and episode.video == video
    assert (record.project_file.parent / episode.srt).read_text() == srt.read_text()
    assert len(window.episode_cards) == 1
    assert window.run_panel.episode_combo.findData(2) >= 0


def test_import_preview_cancel_never_applies_plan(tmp_path, qtbot, monkeypatch):
    window, record = project_window(tmp_path, qtbot)
    before = record.project_file.read_bytes()
    service = EpisodeService(record.project_file)
    prompts = []
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *args: (prompts.append(args), QMessageBox.StandardButton.No)[1],
    )
    calls = []
    monkeypatch.setattr(service, "apply_import_plan", calls.append)
    window._import_preview_ready(service, plan_for(tmp_path))
    assert not calls and record.project_file.read_bytes() == before
    assert "请检查" in prompts[0][2]
    assert prompts[0][-1] == QMessageBox.StandardButton.No


def test_import_preview_confirm_applies_exact_plan(tmp_path, qtbot, monkeypatch):
    window, record = project_window(tmp_path, qtbot)
    service = EpisodeService(record.project_file)
    plan = plan_for(tmp_path)
    calls = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)

    def apply(received):
        calls.append(received)
        record.project_file.write_text("slug: show\nshow: Show\nepisodes:\n  - number: 2\n")

    monkeypatch.setattr(service, "apply_import_plan", apply)
    window._import_preview_ready(service, plan)
    assert calls == [plan] and calls[0] is plan
    assert len(window.episode_cards) == 1
    assert window.run_panel.episode_combo.findData(2) >= 0


def test_project_settings_form_loads_and_saves(tmp_path, qtbot):
    window, record = project_window(tmp_path, qtbot)
    record.project_file.write_text(
        "slug: show\nshow: Show\ntarget_seconds: 300  # keep\nllm:\n"
        "  model: old\n  temperature: 0.4\n"
    )
    window._select_project(record)
    form = window.config_form
    assert isinstance(form, CommonConfigForm)
    assert form.model_edit.text() == "old"
    form.model_edit.setText("new")
    with qtbot.waitSignal(form.saved):
        form.save_button.click()
    assert load_project(record.project_file).llm.model == "new"
    assert load_project(record.project_file).llm.temperature == 0.4
    assert "target_seconds: 300  # keep" in record.project_file.read_text()


def test_gui_application_workflow_smoke(tmp_path, qtbot, monkeypatch):
    import tenmin.gui.pipeline_controller as pipeline_module
    from tenmin.gui.main_window import MainWindow
    from tenmin.pipeline import Paths

    pool = QThreadPool()
    monkeypatch.setattr(pipeline_module, "default_pool", lambda: pool)
    window = MainWindow(work_dir=tmp_path / "work")
    qtbot.addWidget(window)
    window.show()
    assert window.project_list.count() == 0

    def create_project(wizard):
        wizard.slug_edit.setText("smoke-show")
        wizard.show_edit.setText("Smoke Show")
        wizard.accept()
        return wizard.result()

    monkeypatch.setattr("tenmin.gui.main_window.ProjectWizard.exec", create_project)
    window.project_list.create_button.click()

    assert window.project_list.count() == 1
    record = window._record
    assert record is not None
    assert record.slug == "smoke-show"
    assert window.config_form is not None

    video = tmp_path / "empty-source.mkv"
    srt = tmp_path / "empty-source.srt"
    video.touch()
    srt.write_text("", encoding="utf-8")

    def register_episode(dialog):
        dialog.number_edit.setValue(2)
        dialog.video_edit.setText(str(video))
        dialog.srt_edit.setText(str(srt))
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr("tenmin.gui.main_window.EpisodeDialog.exec", register_episode)
    window.add_episode_button.click()
    config = load_project(record.project_file)
    assert [(episode.number, episode.video) for episode in config.episodes] == [
        (2, video)
    ]
    assert len(window.episode_cards) == 1
    assert "第 02 集" in window.episode_cards[0].title_label.text()
    assert not window.episode_cards[0].mp4_button.isEnabled()
    assert window.run_panel.episode_combo.currentData() == 2

    form = window.config_form
    assert form is not None
    form.model_edit.setText("smoke-model")
    with qtbot.waitSignal(form.saved):
        form.save_button.click()
    assert load_project(record.project_file).llm.model == "smoke-model"

    paths = Paths(record.project_file.parent)
    calls = 0
    entered = threading.Event()
    release = threading.Event()

    async def fake_pipeline(cfg, _provider, **kwargs):
        nonlocal calls
        calls += 1
        reporter = kwargs["reporter"]
        reporter.stage_start("render")
        reporter.substep("render", 1, 2, "生成假视频")
        if calls == 1:
            entered.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
        elif calls == 2:
            raise ValueError("模拟渲染失败")
        artifact = Paths(cfg.root).video(2)
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_bytes(b"fake video")
        reporter.stage_done("render")
        return []

    monkeypatch.setattr(pipeline_module, "run_pipeline", fake_pipeline)
    for stage, checkbox in window.run_panel.stage_checkboxes.items():
        checkbox.setChecked(stage == "render")
    try:
        window.run_panel.start_button.click()
        qtbot.waitUntil(entered.is_set)
        qtbot.waitUntil(
            lambda: "运行中：render" in window.episode_cards[0].state_label.text()
        )
        assert not window.run_panel.start_button.isEnabled()
        assert "render 1/2：生成假视频" in window.log_panel.recent_text.toPlainText()

        with qtbot.waitSignal(window.controller.succeeded, timeout=5000):
            release.set()
        qtbot.waitUntil(lambda: not window.controller.workers_pending)
        assert "成功" in window.episode_cards[0].state_label.text()
        assert paths.video(2).read_bytes() == b"fake video"
        assert window.episode_cards[0].mp4_button.isEnabled()
        assert window.run_panel.start_button.isEnabled()

        with qtbot.waitSignal(window.controller.failed, timeout=5000):
            window.run_panel.start_button.click()
        qtbot.waitUntil(lambda: not window.controller.workers_pending)
        assert "失败" in window.episode_cards[0].state_label.text()
        assert "模拟渲染失败" in window.episode_cards[0].error_label.text()
        assert window.run_panel.start_button.isEnabled()

        with qtbot.waitSignal(window.controller.succeeded, timeout=5000):
            window.run_panel.start_button.click()
        qtbot.waitUntil(lambda: not window.controller.workers_pending)
        assert "成功" in window.episode_cards[0].state_label.text()
        assert window.episode_cards[0].mp4_button.isEnabled()
    finally:
        release.set()
        pool.waitForDone()
        qtbot.waitUntil(
            lambda: not window.controller.running and not window.controller.workers_pending,
            timeout=5000,
        )
        window.close()


def test_import_preview_worker_runs_async_planning_off_ui_thread(tmp_path, qtbot, monkeypatch):
    window, record = project_window(tmp_path, qtbot)
    plan = plan_for(tmp_path)
    entered, release = threading.Event(), threading.Event()
    threads = []

    async def preview(self, directory):
        threads.append(threading.get_ident())
        entered.set()
        while not release.is_set():
            await asyncio.sleep(0.01)
        return plan

    monkeypatch.setattr(EpisodeService, "preview_import_directory", preview)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    received = []
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *args: (received.append(args[2]), QMessageBox.StandardButton.No)[1],
    )
    window.import_directory_button.click()
    qtbot.waitUntil(entered.is_set)
    ticks = []
    QTimer.singleShot(0, lambda: (ticks.append(True), release.set()))
    qtbot.waitUntil(lambda: bool(ticks))
    qtbot.waitUntil(lambda: window.import_thread is None)
    assert threads != [threading.get_ident()]
    assert received and "可导入 1 集" in received[0]
    assert record.project_file.read_bytes()


def test_preview_is_not_applied_after_project_switch(tmp_path, qtbot, monkeypatch):
    window, record = project_window(tmp_path, qtbot)
    other = ProjectStore(tmp_path).create(slug="other", show="Other")
    service = EpisodeService(record.project_file)
    calls = []
    monkeypatch.setattr(service, "apply_import_plan", calls.append)
    window._select_project(other)
    window._import_preview_ready(service, plan_for(tmp_path))
    assert not calls
    assert "切换" in window.detail_error.text()


def test_empty_preview_shows_information_without_confirmation(tmp_path, qtbot, monkeypatch):
    window, record = project_window(tmp_path, qtbot)
    service = EpisodeService(record.project_file)
    messages = []
    monkeypatch.setattr(QMessageBox, "information", lambda *args: messages.append(args[2]))
    monkeypatch.setattr(QMessageBox, "question", lambda *args: (_ for _ in ()).throw(
        AssertionError("empty plan must not request confirmation")
    ))
    window._import_preview_ready(service, ImportPlan(warnings=["nothing"]))
    assert "nothing" in messages[0]


def test_settings_invalid_save_does_not_emit_saved(tmp_path, qtbot):
    window, record = project_window(tmp_path, qtbot)
    form = window.config_form
    original = record.project_file.read_bytes()
    emitted = []
    form.saved.connect(lambda: emitted.append(True))
    form.model_edit.clear()
    form.save_button.click()
    assert not emitted and record.project_file.read_bytes() == original


def test_episode_dialog_requires_video_and_accepts_optional_srt(qtbot):
    from tenmin.gui.episode_dialog import EpisodeDialog

    dialog = EpisodeDialog()
    qtbot.addWidget(dialog)
    dialog.accept()
    assert dialog.result() != QDialog.DialogCode.Accepted
    assert dialog.error_label.text()
    dialog.number_edit.setValue(0)
    assert dialog.number_edit.value() == 1
    dialog.video_edit.setText("video.mkv")
    dialog.accept()
    assert dialog.result() == QDialog.DialogCode.Accepted
    assert dialog.video_path == Path("video.mkv") and dialog.srt_path is None


def test_active_run_disables_project_mutations(tmp_path, qtbot):
    window, _ = project_window(tmp_path, qtbot)
    window._running_changed(True)
    assert not window.add_episode_button.isEnabled()
    assert not window.import_directory_button.isEnabled()
    assert not window.config_form.isEnabled()
    assert not window.project_list.create_button.isEnabled()


def test_import_apply_unexpected_error_is_visible(tmp_path, qtbot, monkeypatch):
    window, record = project_window(tmp_path, qtbot)
    service = EpisodeService(record.project_file)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)

    def fail(_plan):
        raise LookupError("failed to write")

    monkeypatch.setattr(service, "apply_import_plan", fail)
    window._import_preview_ready(service, plan_for(tmp_path))
    assert "failed to write" in window.detail_error.text()


def test_switch_away_and_back_discards_inflight_preview(tmp_path, qtbot, monkeypatch):
    window, record = project_window(tmp_path, qtbot)
    other = ProjectStore(tmp_path).create(slug="other", show="Other")
    entered, release = threading.Event(), threading.Event()

    async def preview(self, directory):
        entered.set()
        while not release.is_set():
            await asyncio.sleep(0.01)
        return plan_for(tmp_path)

    monkeypatch.setattr(EpisodeService, "preview_import_directory", preview)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    prompts = []
    monkeypatch.setattr(QMessageBox, "question", lambda *args: prompts.append(args))
    window.import_directory_button.click()
    qtbot.waitUntil(entered.is_set)
    window._select_project(other)
    window._select_project(record)
    release.set()
    qtbot.waitUntil(lambda: window.import_thread is None)
    assert not prompts


def test_episode_dialog_cannot_register_into_a_different_project(tmp_path, qtbot, monkeypatch):
    window, record = project_window(tmp_path, qtbot)
    other = ProjectStore(tmp_path).create(slug="other", show="Other")
    video = tmp_path / "source.mkv"
    video.write_bytes(b"video")

    class Dialog:
        episode_number, video_path, srt_path = 2, video, None

        def __init__(self, parent):
            pass

        def exec(self):
            window._select_project(other)
            return QDialog.DialogCode.Accepted

    monkeypatch.setattr("tenmin.gui.main_window.EpisodeDialog", Dialog)
    window.add_episode_button.click()
    assert not load_project(record.project_file).episodes
    assert not load_project(other.project_file).episodes


def test_cancel_create_does_not_write(tmp_path, qtbot, monkeypatch):
    window = MainWindow(work_dir=tmp_path)
    qtbot.addWidget(window)

    class Wizard:
        def __init__(self, store, parent):
            pass

        def exec(self):
            return QDialog.DialogCode.Rejected

    monkeypatch.setattr("tenmin.gui.main_window.ProjectWizard", Wizard)
    window.project_list.create_button.click()
    assert not list(tmp_path.iterdir())


def test_preview_failure_is_shown_and_controls_reenabled(tmp_path, qtbot, monkeypatch):
    window, record = project_window(tmp_path, qtbot)
    before = record.project_file.read_bytes()

    async def preview(self, directory):
        raise ValueError("invalid input")

    monkeypatch.setattr(EpisodeService, "preview_import_directory", preview)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(tmp_path))
    window.import_directory_button.click()
    qtbot.waitUntil(lambda: window.import_thread is None)
    assert "invalid input" in window.detail_error.text()
    assert window.import_directory_button.isEnabled()
    assert record.project_file.read_bytes() == before
