import asyncio
import threading

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QMessageBox

from tenmin.gui.artifacts import find_artifacts
from tenmin.gui.main_window import MainWindow
from tenmin.gui.pipeline_controller import PipelineController
from tenmin.gui.project_store import ProjectStore
from tenmin.pipeline import Paths


@pytest.fixture
def project(tmp_path):
    record = ProjectStore(tmp_path).create(slug="show", show="Show")
    record.project_file.write_text(
        "slug: show\nshow: Show\nepisodes:\n  - number: 2\n    video: source.mp4\n"
        "  - number: 3\n    video: other.mp4\n",
        encoding="utf-8",
    )
    return record


class Queue:
    def __init__(self):
        self.workers = []

    def start(self, worker):
        self.workers.append(worker)

    def run(self):
        self.workers.pop(0).run()


def test_artifacts_discover_only_existing_files(project):
    cfg = ProjectStore(project.project_file.parent.parent).load(project)
    paths = Paths(cfg.root)
    assert all(value is None for value in vars(find_artifacts(cfg, 2)).values())
    candidates = {
        "mp4": paths.video(2), "subtitle": paths.subtitles(2),
        "narration": paths.narration(2), "script": paths.script(2),
        "report": paths.check_dir(2) / "report.html",
    }
    for path in candidates.values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
    assert vars(find_artifacts(cfg, 2)) == candidates
    paths.table(2).parent.mkdir(parents=True, exist_ok=True)
    paths.table(2).touch()
    assert find_artifacts(cfg, 2).script == paths.table(2)


@pytest.mark.parametrize(
    ("stages", "provider_needed", "tts_needed"),
    [(["render"], False, False), (["translate"], True, False),
     (["script", "voice"], True, True), (["voice"], False, True)],
)
def test_controller_lazy_resources_and_run_args(
    project, monkeypatch, qtbot, stages, provider_needed, tts_needed
):
    import tenmin.gui.pipeline_controller as module

    queue = Queue()
    controller = PipelineController(pool=queue)
    calls = []

    class Provider:
        async def aclose(self):
            calls.append("closed")

    provider = Provider()
    tts = object()
    monkeypatch.setattr(module, "build_provider", lambda *_: calls.append("provider") or provider)
    monkeypatch.setattr(module, "build_tts_engine", lambda *_: calls.append("tts") or tts)

    async def run(cfg, actual_provider, **kwargs):
        calls.append((cfg, actual_provider, kwargs))
        kwargs["reporter"].stage_start(stages[0])
        return ["warning"]

    monkeypatch.setattr(module, "run_pipeline", run)
    assert controller.start_project_run(project.project_file, 2, stages, True)
    assert not controller.start_project_run(project.project_file, 3, stages, False)
    with qtbot.waitSignal(controller.succeeded):
        queue.run()
    cfg, actual_provider, kwargs = next(c for c in calls if isinstance(c, tuple))
    assert cfg.root == project.project_file.parent
    assert actual_provider is (provider if provider_needed else None)
    assert kwargs["tts_engine"] is (tts if tts_needed else None)
    assert kwargs["only"] == stages and kwargs["episode"] == 2 and kwargs["force"]
    assert isinstance(kwargs["check_results"], dict) and isinstance(kwargs["check_errors"], list)
    assert ("provider" in calls) == provider_needed
    assert ("tts" in calls) == tts_needed
    assert ("closed" in calls) == provider_needed
    assert not controller.running


@pytest.mark.parametrize("enabled", [False, True])
@pytest.mark.parametrize("force", [False, True])
def test_controller_default_run_respects_check_config(
    project, monkeypatch, qtbot, enabled, force
):
    import tenmin.gui.pipeline_controller as module

    with project.project_file.open("a", encoding="utf-8") as stream:
        stream.write(f"content_check:\n  enabled: {str(enabled).lower()}\n")
    queue = Queue()
    controller = PipelineController(pool=queue)
    calls = []
    closed = []

    class Provider:
        async def aclose(self):
            closed.append(True)

    provider = Provider()
    tts = object()
    monkeypatch.setattr(module, "build_provider", lambda *_: provider)
    monkeypatch.setattr(module, "build_tts_engine", lambda *_: tts)

    async def run(_cfg, actual_provider, **kwargs):
        assert actual_provider is provider
        calls.append(kwargs)
        return ["warning"]

    monkeypatch.setattr(module, "run_pipeline", run)
    assert controller.start_project_run(project.project_file, 2, None, force)
    with qtbot.waitSignal(controller.succeeded) as completed:
        queue.run()
    assert calls[0]["only"] is None
    assert calls[0]["episode"] == 2
    assert calls[0]["force"] is force
    assert calls[0]["tts_engine"] is tts
    outcome = completed.args[0]
    expected = (
        "ingest", "translate", "signals", "script", "docgen", "voice",
        "timeline", "audio", "render",
    )
    assert outcome.stages == expected + (("check",) if enabled else ())
    assert outcome.warnings == ["warning"]
    assert closed == [True]
    assert not controller.running


def test_controller_explicit_check_ignores_disabled_default(project, monkeypatch, qtbot):
    import tenmin.gui.pipeline_controller as module

    with project.project_file.open("a", encoding="utf-8") as stream:
        stream.write("content_check:\n  enabled: false\n")
    queue = Queue()
    controller = PipelineController(pool=queue)
    calls = []

    def unexpected_resource(*_args):
        pytest.fail("check-only run must not construct LLM or TTS resources")

    monkeypatch.setattr(module, "build_provider", unexpected_resource)
    monkeypatch.setattr(module, "build_tts_engine", unexpected_resource)

    async def run(_cfg, provider, **kwargs):
        assert provider is None
        calls.append(kwargs)
        return []

    monkeypatch.setattr(module, "run_pipeline", run)
    assert controller.start_project_run(project.project_file, 2, ["check"], False)
    with qtbot.waitSignal(controller.succeeded) as completed:
        queue.run()
    assert calls[0]["only"] == ["check"]
    assert calls[0]["tts_engine"] is None
    assert completed.args[0].stages == ("check",)


def test_failures_stop_and_global_lock_release(project, monkeypatch, qtbot):
    import tenmin.gui.pipeline_controller as module

    queue = Queue()
    one = PipelineController(pool=queue)
    two = PipelineController(pool=queue)
    def fail_provider(*_args):
        raise ValueError("缺少密钥")

    monkeypatch.setattr(module, "build_provider", fail_provider)
    assert one.start_project_run(project.project_file, 2, ["script"], False)
    assert not two.start_project_run(project.project_file, 2, ["voice"], False)
    with qtbot.waitSignal(one.failed) as failed:
        queue.run()
    assert "缺少密钥" in str(failed.args[0])
    assert two.start_project_run(project.project_file, 2, ["render"], False)
    two.stop()
    with qtbot.waitSignal(two.stopped):
        queue.run()
    assert not two.running
    assert not one.start_project_run(project.project_file, 9, ["render"], False)
    assert not one.start_project_run(project.project_file, 2, [], False)


def test_window_refreshes_all_cards_and_opens_artifacts(project, monkeypatch, qtbot):
    import tenmin.gui.main_window as window_module
    import tenmin.gui.pipeline_controller as module

    queue = Queue()
    monkeypatch.setattr(module, "default_pool", lambda: queue)
    opened = []
    monkeypatch.setattr(window_module.QDesktopServices, "openUrl", lambda url: opened.append(url))
    window = MainWindow()
    qtbot.addWidget(window)
    window.refresh_projects(project.project_file.parent.parent)
    window.project_list.list_widget.setCurrentRow(0)
    paths = Paths(project.project_file.parent)

    async def run(_cfg, _provider, **kwargs):
        for number in (2, 3):
            path = paths.video(number)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.touch()
        kwargs["reporter"].stage_start("render")
        return []

    monkeypatch.setattr(module, "run_pipeline", run)
    window.run_panel.start_requested.emit(2, ["render"], False)
    assert not window.run_panel.start_button.isEnabled()
    with qtbot.waitSignal(window.controller.succeeded):
        queue.run()
    assert all(card.mp4_button.isEnabled() for card in window.episode_cards)
    assert "成功" in window.episode_cards[0].state_label.text()
    window.episode_cards[1].mp4_button.click()
    assert opened == [QUrl.fromLocalFile(str(paths.video(3)))]
    assert window.run_panel.start_button.isEnabled()


@pytest.mark.parametrize("failure_at", ["pipeline", "tts"])
def test_provider_closed_on_failure(project, monkeypatch, qtbot, failure_at):
    import tenmin.gui.pipeline_controller as module

    queue = Queue()
    controller = PipelineController(pool=queue)
    closed = []

    class Provider:
        async def aclose(self):
            closed.append(True)

    monkeypatch.setattr(module, "build_provider", lambda *_: Provider())

    def tts(*_args):
        if failure_at == "tts":
            raise RuntimeError("引擎错误")
        return object()

    async def run(*_args, **_kwargs):
        raise RuntimeError("执行错误")

    monkeypatch.setattr(module, "build_tts_engine", tts)
    monkeypatch.setattr(module, "run_pipeline", run)
    assert controller.start_project_run(project.project_file, 2, ["script", "voice"], False)
    with qtbot.waitSignal(controller.failed):
        queue.run()
    assert closed == [True]
    assert not controller.running


def test_validation_failure_does_not_change_previous_run_status(project, monkeypatch, qtbot):
    import tenmin.gui.pipeline_controller as module

    queue = Queue()
    monkeypatch.setattr(module, "default_pool", lambda: queue)
    window = MainWindow()
    qtbot.addWidget(window)
    window.refresh_projects(project.project_file.parent.parent)
    window.project_list.list_widget.setCurrentRow(0)

    async def run(*_args, **_kwargs):
        return []

    monkeypatch.setattr(module, "run_pipeline", run)
    window.run_panel.start_requested.emit(2, ["render"], False)
    queue.run()
    assert "成功" in window.episode_cards[0].state_label.text()
    window.run_panel.start_requested.emit(3, [], False)
    assert "成功" in window.episode_cards[0].state_label.text()
    assert "请选择" in window.detail_error.text()


@pytest.mark.parametrize("result", ["failed", "stopped"])
def test_terminal_refresh_after_project_switch(project, tmp_path, monkeypatch, qtbot, result):
    import tenmin.gui.pipeline_controller as module

    other = ProjectStore(tmp_path).create(slug="zother", show="Other")
    other.project_file.write_text(
        "slug: zother\nshow: Other\nepisodes:\n  - number: 1\n    video: source.mp4\n",
        encoding="utf-8",
    )
    queue = Queue()
    monkeypatch.setattr(module, "default_pool", lambda: queue)
    window = MainWindow()
    qtbot.addWidget(window)
    window.refresh_projects(tmp_path)
    window.project_list.list_widget.setCurrentRow(0)
    paths = Paths(project.project_file.parent)
    report = paths.check_dir(2) / "report.html"
    report.parent.mkdir(parents=True)
    report.touch()

    async def run(*_args, **_kwargs):
        path = paths.video(3)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        raise ValueError("测试错误")

    monkeypatch.setattr(module, "run_pipeline", run)
    window.run_panel.start_requested.emit(2, ["check"], False)
    window.project_list.list_widget.setCurrentRow(1)
    assert not window.run_panel.start_button.isEnabled()
    assert not window.project_list.create_button.isEnabled()
    window.project_list.list_widget.setCurrentRow(0)
    assert not window.project_list.trash_button.isEnabled()
    if result == "stopped":
        paths.video(3).parent.mkdir(parents=True, exist_ok=True)
        paths.video(3).touch()
        window.controller.stop()
    queue.run()
    assert window.episode_cards[1].mp4_button.isEnabled()
    expected = "失败" if result == "failed" else "已停止"
    assert expected in window.episode_cards[0].state_label.text()
    assert window.episode_cards[0].report_button.isEnabled()
    assert "检查成功" not in window.episode_cards[0].state_label.text()


def test_old_report_does_not_make_failed_check_successful(project, monkeypatch, qtbot):
    import tenmin.gui.pipeline_controller as module

    queue = Queue()
    monkeypatch.setattr(module, "default_pool", lambda: queue)
    window = MainWindow()
    qtbot.addWidget(window)
    window.refresh_projects(project.project_file.parent.parent)
    window.project_list.list_widget.setCurrentRow(0)
    report = Paths(project.project_file.parent).check_dir(2) / "report.html"
    report.parent.mkdir(parents=True)
    report.touch()

    async def run(*_args, **_kwargs):
        return ["内容检查失败"]

    monkeypatch.setattr(module, "run_pipeline", run)
    window.run_panel.start_requested.emit(2, ["check"], False)
    queue.run()
    assert "检查未成功" in window.episode_cards[0].state_label.text()
    assert window.episode_cards[0].report_button.isEnabled()


def test_rejected_second_start_does_not_mark_active_run_failed(project, monkeypatch, qtbot):
    import tenmin.gui.pipeline_controller as module

    queue = Queue()
    monkeypatch.setattr(module, "default_pool", lambda: queue)
    window = MainWindow()
    qtbot.addWidget(window)
    window.refresh_projects(project.project_file.parent.parent)
    window.project_list.list_widget.setCurrentRow(0)
    window.run_panel.start_requested.emit(2, ["render"], False)
    window.run_panel.start_requested.emit(3, ["render"], False)
    assert "运行中" in window.episode_cards[0].state_label.text()
    window.controller.stop()
    queue.run()


def test_close_declined_keeps_pipeline_running(project, monkeypatch, qtbot):
    import tenmin.gui.pipeline_controller as module

    queue = Queue()
    monkeypatch.setattr(module, "default_pool", lambda: queue)
    prompts = []
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *args: (prompts.append(args), QMessageBox.StandardButton.No)[1],
    )
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    assert window.controller.start_project_run(project.project_file, 2, ["render"], False)
    worker = queue.workers[0]
    try:
        window.close()
        assert window.isVisible()
        assert window.controller.running
        assert not worker._stop_requested
        assert len(prompts) == 1
        assert prompts[0][-1] == QMessageBox.StandardButton.No
    finally:
        window.controller.stop()
        queue.run()


def test_close_cancels_then_waits_for_worker_finished(project, monkeypatch, qtbot):
    import tenmin.gui.pipeline_controller as module

    queue = Queue()
    monkeypatch.setattr(module, "default_pool", lambda: queue)
    prompts = []
    monkeypatch.setattr(
        QMessageBox, "question",
        lambda *args: (prompts.append(args), QMessageBox.StandardButton.Yes)[1],
    )
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    assert window.controller.start_project_run(project.project_file, 2, ["render"], False)
    worker = queue.workers[0]
    stop_requests = []
    try:
        window.controller.stop_requested.connect(
            lambda: stop_requests.append(worker._stop_requested),
        )
        window.close()
        assert window.isVisible()
        assert worker._stop_requested
        assert stop_requests == [False]
        window.close()
        assert window.isVisible()
        assert len(prompts) == 1
        worker.signals.stopped.emit()
        assert not window.controller.running
        assert window.isVisible()
        window.close()
        assert window.isVisible()
        worker.signals.finished.emit()
        assert not window.isVisible()
        assert len(prompts) == 1
    finally:
        if window.controller.running:
            window.controller.stop()
        while queue.workers:
            queue.run()


def test_close_waits_if_terminal_signal_precedes_worker_finished(project, monkeypatch, qtbot):
    import tenmin.gui.pipeline_controller as module

    queue = Queue()
    monkeypatch.setattr(module, "default_pool", lambda: queue)
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    assert window.controller.start_project_run(project.project_file, 2, ["render"], False)
    worker = queue.workers[0]
    worker.signals.stopped.emit()
    assert not window.controller.running
    window.close()
    assert window.isVisible()
    worker.signals.finished.emit()
    assert not window.isVisible()


def test_worker_finishes_while_close_confirmation_is_open(project, monkeypatch, qtbot):
    import tenmin.gui.pipeline_controller as module

    queue = Queue()
    monkeypatch.setattr(module, "default_pool", lambda: queue)
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    assert window.controller.start_project_run(project.project_file, 2, ["render"], False)
    worker = queue.workers[0]

    def confirm(*_args):
        worker.signals.stopped.emit()
        worker.signals.finished.emit()
        return QMessageBox.StandardButton.Yes

    monkeypatch.setattr(QMessageBox, "question", confirm)
    window.close()
    assert not window.isVisible()


def test_close_waits_for_real_async_worker_cleanup(project, monkeypatch, qtbot):
    import tenmin.gui.pipeline_controller as module

    entered, cleaning, release = threading.Event(), threading.Event(), threading.Event()

    async def run(*_args, **_kwargs):
        entered.set()
        try:
            while True:
                await asyncio.sleep(0.01)
        finally:
            cleaning.set()
            while not release.is_set():
                await asyncio.sleep(0.01)

    monkeypatch.setattr(module, "run_pipeline", run)
    monkeypatch.setattr(QMessageBox, "question", lambda *args: QMessageBox.StandardButton.Yes)
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    assert window.controller.start_project_run(project.project_file, 2, ["render"], False)
    try:
        qtbot.waitUntil(entered.is_set)
        window.close()
        qtbot.waitUntil(cleaning.is_set)
        assert window.isVisible()
        release.set()
        qtbot.waitUntil(lambda: not window.isVisible())
        assert not window.controller.workers_pending
    finally:
        release.set()
        qtbot.waitUntil(lambda: not window.controller.workers_pending)


def test_close_still_waits_for_import_preview(qtbot):
    window = MainWindow()
    qtbot.addWidget(window)
    window.show()
    window.import_thread = object()
    try:
        window.close()
        assert window.isVisible()
        assert "导入预览" in window.detail_error.text()
    finally:
        window.import_thread = None


def test_real_worker_runs_off_ui_thread_and_closes_provider(project, monkeypatch, qtbot):
    import tenmin.gui.pipeline_controller as module

    controller = PipelineController()
    observed = []
    ui_thread = threading.get_ident()

    class Provider:
        async def aclose(self):
            observed.append(("close", threading.get_ident()))

    monkeypatch.setattr(module, "build_provider", lambda *_: Provider())

    async def run(_cfg, _provider, **kwargs):
        observed.append(("run", threading.get_ident()))
        kwargs["reporter"].stage_start("script")
        return []

    monkeypatch.setattr(module, "run_pipeline", run)
    with qtbot.waitSignal(controller.succeeded, timeout=3000):
        assert controller.start_project_run(project.project_file, 2, ["script"], False)
    assert [name for name, _ in observed] == ["run", "close"]
    assert all(thread != ui_thread for _, thread in observed)


def test_unknown_check_error_is_logged_and_shown(project, monkeypatch, qtbot, caplog):
    import tenmin.gui.pipeline_controller as module

    queue = Queue()
    controller = PipelineController(pool=queue)
    error = ValueError("检查内部错误")

    async def run(*_args, **kwargs):
        kwargs["check_errors"].append(error)
        raise error

    monkeypatch.setattr(module, "run_pipeline", run)
    assert controller.start_project_run(project.project_file, 2, ["check"], False)
    with qtbot.waitSignal(controller.failed) as failed:
        queue.run()
    assert "未知错误" in failed.args[0]
    assert "检查内部错误" in failed.args[0]
    assert "检查内部错误" in caplog.text


def test_submission_reservation_releases_after_exception(project, qtbot):
    queue = Queue()
    one = PipelineController(pool=queue)
    two = PipelineController(pool=queue)
    try:
        with pytest.raises(OSError, match="登记失败"):
            with one.reserve_submission() as reserved:
                assert reserved
                assert not two.start_project_run(project.project_file, 2, ["render"], False)
                raise OSError("登记失败")
        assert two.start_project_run(project.project_file, 2, ["render"], False)
    finally:
        two.stop()
        while queue.workers:
            queue.run()


def test_pool_start_failure_releases_submission_lock(project, qtbot):
    class BrokenPool:
        def start(self, worker):
            raise RuntimeError("无法启动线程")

    controller = PipelineController(pool=BrokenPool())
    prepared = []
    failed_contexts = []
    controller.run_prepared.connect(prepared.append)
    controller.failed.connect(lambda _error: failed_contexts.append(controller.run_context))
    queue = Queue()
    other = PipelineController(pool=queue)
    try:
        with controller.reserve_submission() as reserved:
            assert reserved
            assert not controller.start_project_run(project.project_file, 2, ["render"], False)
        assert not controller.running and not controller.workers_pending
        assert len(prepared) == 1
        assert prepared[0].project_file == project.project_file
        assert prepared[0].show == "Show" and prepared[0].episode == 2
        assert prepared[0].stages == ("render",)
        assert failed_contexts == prepared
        assert controller.run_context is prepared[0]
        assert other.start_project_run(project.project_file, 2, ["render"], False)
    finally:
        # Also finish the unscheduled worker if testing a broken implementation.
        controller.stop()
        for worker in list(controller._workers):
            worker.run()
        other.stop()
        while queue.workers:
            queue.run()


@pytest.mark.parametrize(
    "enabled,stages,expected",
    [
        (False, None, ("ingest", "translate", "signals", "script", "docgen",
                       "voice", "timeline", "audio", "render")),
        (True, None, ("ingest", "translate", "signals", "script", "docgen",
                      "voice", "timeline", "audio", "render", "check")),
        (False, ["check"], ("check",)),
        (False, ["render", "voice"], ("voice", "render")),
    ],
)
def test_context_prepared_before_running_submission_and_first_stage(
    project, monkeypatch, qtbot, enabled, stages, expected
):
    import tenmin.gui.pipeline_controller as module

    with project.project_file.open("a", encoding="utf-8") as stream:
        stream.write(f"content_check:\n  enabled: {str(enabled).lower()}\n")
    queue = Queue()
    controller = PipelineController(pool=queue)
    prepared = []
    events = []
    calls = []
    controller.run_prepared.connect(
        lambda context: (prepared.append((context, controller.running, len(queue.workers))),
                         events.append("prepared"))
    )
    controller.running_changed.connect(lambda running: events.append(("running", running)))
    controller.stage_started.connect(lambda stage: events.append(("stage", stage)))
    monkeypatch.setattr(module, "build_provider", lambda *_: None)
    monkeypatch.setattr(module, "build_tts_engine", lambda *_: None)

    async def run(_cfg, _provider, **kwargs):
        calls.append(kwargs)
        kwargs["reporter"].stage_start(expected[0])
        return []

    monkeypatch.setattr(module, "run_pipeline", run)
    try:
        assert controller.run_context is None
        assert controller.start_project_run(project.project_file, 2, stages, False)
        context, running, queued = prepared[0]
        assert context.project_file == project.project_file
        assert context.show == "Show" and context.episode == 2
        assert context.stages == expected
        assert running is False and queued == 0
        assert controller.run_context is context
        queue.run()
        assert events == ["prepared", ("running", True), ("stage", expected[0]), ("running", False)]
        assert calls[0]["only"] == stages
        assert controller.run_context is context
    finally:
        controller.stop()
        while queue.workers:
            queue.run()


@pytest.mark.parametrize("episode,stages", [(9, ["render"]), (2, []), (2, ["invalid"])])
def test_invalid_attempt_clears_previous_context_without_preparing_new_one(
    project, monkeypatch, qtbot, episode, stages
):
    import tenmin.gui.pipeline_controller as module

    queue = Queue()
    controller = PipelineController(pool=queue)
    prepared = []
    controller.run_prepared.connect(prepared.append)

    async def run(*_args, **_kwargs):
        return []

    monkeypatch.setattr(module, "run_pipeline", run)
    try:
        assert controller.start_project_run(project.project_file, 2, ["render"], False)
        queue.run()
        assert controller.run_context is prepared[0]
        assert not controller.start_project_run(project.project_file, episode, stages, False)
        assert len(prepared) == 1
        assert controller.run_context is None
        assert not controller.running and not controller.workers_pending
    finally:
        controller.stop()
        while queue.workers:
            queue.run()


def test_lock_rejection_preserves_both_active_and_previous_context(project, qtbot):
    queue = Queue()
    one = PipelineController(pool=queue)
    two = PipelineController(pool=queue)
    one_prepared, two_prepared = [], []
    one.run_prepared.connect(one_prepared.append)
    two.run_prepared.connect(two_prepared.append)
    try:
        assert two.start_project_run(project.project_file, 3, ["render"], False)
        two.stop()
        queue.run()
        previous = two.run_context
        assert one.start_project_run(project.project_file, 2, ["render"], False)
        active = one.run_context
        assert not one.start_project_run(project.project_file, 3, ["voice"], False)
        assert not two.start_project_run(project.project_file, 3, ["voice"], False)
        assert one.run_context is active and two.run_context is previous
        assert len(one_prepared) == len(two_prepared) == 1
    finally:
        one.stop()
        two.stop()
        while queue.workers:
            queue.run()


def test_provider_failure_has_prepared_context_without_guessed_stage(project, monkeypatch, qtbot):
    import tenmin.gui.pipeline_controller as module

    queue = Queue()
    controller = PipelineController(pool=queue)
    prepared, stages, failures = [], [], []
    controller.run_prepared.connect(prepared.append)
    controller.stage_started.connect(stages.append)
    controller.failed.connect(lambda error: failures.append((controller.run_context, error)))

    def fail_provider(*_args):
        raise ValueError("缺少密钥")

    monkeypatch.setattr(module, "build_provider", fail_provider)
    try:
        assert controller.start_project_run(project.project_file, 2, ["script"], False)
        queue.run()
        assert len(prepared) == 1
        assert prepared[0].stages == ("script",)
        assert failures[0][0] is prepared[0]
        assert "缺少密钥" in failures[0][1]
        assert stages == []
        assert controller.run_context is prepared[0]
    finally:
        controller.stop()
        while queue.workers:
            queue.run()


def test_stop_notification_only_with_active_worker_and_before_cancellation(project, qtbot):
    queue = Queue()
    controller = PipelineController(pool=queue)
    requests = []
    controller.stop_requested.connect(lambda: requests.append(queue.workers[0]._stop_requested))
    try:
        controller.stop()
        assert requests == []
        assert controller.start_project_run(project.project_file, 2, ["render"], False)
        controller.stop()
        assert requests == [False]
        assert queue.workers[0]._stop_requested
        queue.run()
        controller.stop()
        assert requests == [False]
    finally:
        controller.stop()
        while queue.workers:
            queue.run()
