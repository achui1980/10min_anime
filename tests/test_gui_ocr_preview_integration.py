"""Accepted run identity, polling, release retention and reachable UI."""

from dataclasses import replace
from time import monotonic, sleep

import pytest

from tenmin.gui.main_window import MainWindow
from tenmin.gui.project_store import ProjectStore
from tenmin.ocr_observation import OcrRoundEnded, publish_ocr
from tests.test_gui_ocr_preview_widget import snapshot


class Queue:
    def __init__(self):
        self.workers = []

    def start(self, worker):
        self.workers.append(worker)

    def run(self):
        self.workers.pop(0).run()


@pytest.fixture
def running_window(tmp_path, qtbot, monkeypatch):
    import tenmin.gui.pipeline_controller as module

    record = ProjectStore(tmp_path).create(slug="task", show="实际任务")
    record.project_file.write_text("slug: task\nshow: 实际任务\nepisodes:\n"
                                   "  - number: 2\n    video: source.mp4\n")
    queue = Queue()
    monkeypatch.setattr(module, "default_pool", lambda: queue)

    async def run(*_args, **_kwargs):
        return []

    monkeypatch.setattr(module, "run_pipeline", run)
    window = MainWindow(tmp_path)
    def cleanup(_widget=None):
        window.controller.stop()
        while queue.workers:
            queue.run()

    qtbot.addWidget(window, before_close_func=cleanup)
    # Cleanup is in place before any worker is accepted/startup can happen.
    try:
        assert window.controller.start_project_run(record.project_file, 2, ["ingest"], False)
        yield window, queue, record
    finally:
        cleanup()


def install_image(window, value, monkeypatch):
    worker = window.controller._worker
    monkeypatch.setattr(worker.preview, "poll", lambda: value)
    window._poll_preview()


def test_current_task_polling_not_sidebar_and_refusal_not_reset(running_window, tmp_path,
                                                              monkeypatch):
    window, _queue, record = running_window
    value = snapshot()
    install_image(window, value, monkeypatch)
    view = window.task_status.preview_widget
    assert "00:01.370" in view.time_label.text()
    other = ProjectStore(tmp_path).create(slug="other", show="另一个项目")
    window._select_project(other)
    assert "实际任务" in window.task_status.identity_label.text()
    assert "00:01.370" in view.time_label.text()
    assert not window.controller.start_project_run(record.project_file, 2, ["ingest"], False)
    assert "00:01.370" in view.time_label.text()
    assert window.preview_timer.interval() == 500


def test_poll_wall_clock_gate_and_stop_late_images(running_window, monkeypatch):
    import tenmin.gui.main_window as module

    window, queue, _record = running_window
    now = [10.0]
    monkeypatch.setattr(module, "monotonic", lambda: now[0])
    install_image(window, snapshot(), monkeypatch)
    view = window.task_status.preview_widget
    install_image(window, snapshot(pts=2, index=2), monkeypatch)
    assert "00:01.370" in view.time_label.text()
    now[0] += .5
    window._poll_preview()
    assert "00:02.000" in view.time_label.text()
    window.controller.stop()
    assert "正在停止" in view.status_label.text()
    now[0] += 1
    install_image(window, snapshot(pts=9, index=3), monkeypatch)
    assert "00:02.000" in view.time_label.text()
    queue.run()
    assert "已停止" in view.status_label.text()
    window._poll_preview()
    assert "00:02.000" in view.time_label.text()


def test_stop_freezes_display_even_if_newer_image_is_already_pending(running_window,
                                                                  monkeypatch):
    import tenmin.gui.main_window as module

    window, _queue, _record = running_window
    now = [10.0]
    monkeypatch.setattr(module, "monotonic", lambda: now[0])
    install_image(window, snapshot(), monkeypatch)
    now[0] += 1
    monkeypatch.setattr(window.controller._worker.preview, "poll", lambda: snapshot(pts=8, index=2))
    window.controller.stop()
    assert "00:01.370" in window.task_status.preview_widget.time_label.text()
    assert "正在停止" in window.task_status.preview_widget.status_label.text()


def test_release_retains_only_snapshot_and_new_accepted_resets(running_window, monkeypatch):
    window, queue, record = running_window
    value = replace(snapshot(), status="finished")
    install_image(window, value, monkeypatch)
    queue.run()
    assert window.controller._worker is None
    assert not window.controller.workers_pending
    assert window.controller.preview_snapshot() is value
    assert "00:01.370" in window.task_status.preview_widget.time_label.text()
    assert "结束" in window.task_status.preview_widget.status_label.text()
    assert not window.controller.start_project_run(record.project_file, 9, ["ingest"], False)
    assert "00:01.370" in window.task_status.preview_widget.time_label.text()
    assert window.controller.start_project_run(record.project_file, 2, ["ingest"], False)
    assert window.task_status.preview_widget.image is None
    assert "等待 OCR 画面" in window.task_status.preview_widget.status_label.text()


def test_old_session_cannot_replace_new_accepted_task(running_window, monkeypatch):
    window, queue, record = running_window
    old_preview = window.controller._worker.preview
    install_image(window, snapshot(), monkeypatch)
    queue.run()
    assert window.controller.start_project_run(record.project_file, 2, ["ingest"], False)
    monkeypatch.setattr(old_preview, "poll", lambda: snapshot(pts=9, index=3))
    window._poll_preview()
    assert window.task_status.preview_widget.image is None
    assert not window.task_status.preview_widget.time_label.text()


def test_real_worker_observation_survives_ai_step_and_terminal_cleanup(running_window,
                                                                    monkeypatch):
    import tenmin.gui.pipeline_controller as module

    window, queue, _record = running_window
    worker = window.controller._worker
    value = snapshot()
    monkeypatch.setattr(worker.preview, "_decoder", lambda frame: replace(value.image, frame=frame))
    observed = []

    async def run(_cfg, _provider, **kwargs):
        publish_ocr(value.round)
        publish_ocr(value.image.frame)
        deadline = monotonic() + 2
        while worker.preview.poll().image is None:
            assert monotonic() < deadline, "preview publication exceeded bounded wait"
            sleep(.005)
        publish_ocr(OcrRoundEnded(value.round, "finished"))
        kwargs["reporter"].substep("ingest", 0, 0, "AI 校对")
        observed.append(window.task_status.preview_widget.status_label.text())
        return []

    monkeypatch.setattr(module, "run_pipeline", run)
    queue.run()
    assert "结束" in observed[0] and "正在识别" not in observed[0]
    view = window.task_status.preview_widget
    assert "00:01.370" in view.time_label.text() and "最后画面" in view.time_label.text()
    assert "结束" in view.status_label.text()
    assert worker.preview._thread is not None and not worker.preview._thread.is_alive()
    assert window.controller._worker is None and not window.controller.workers_pending


def test_cache_or_finished_ingest_without_round_has_no_fabricated_time(running_window):
    window, queue, _record = running_window
    window._stage_skipped("ingest")
    view = window.task_status.preview_widget
    assert "本次未执行画面 OCR" in view.status_label.text()
    assert view.image is None and not view.time_label.text()
    queue.run()
    assert "本次未执行画面 OCR" in view.status_label.text()
    assert "结束" in view.status_label.text()


@pytest.mark.parametrize("size", [(1200, 820), (1000, 700)])
def test_preview_long_history_stages_and_log_remain_reachable(running_window, qtbot,
                                                            monkeypatch, size):
    window, _queue, _record = running_window
    install_image(window, snapshot(), monkeypatch)
    for i in range(230):
        window._substep("ingest", i, 230, f"实时事件 {i}")
    window.resize(*size)
    window.show()
    window.task_status.stages_button.click()
    window.status_scroll.ensureWidgetVisible(window.task_status.log_button)
    qtbot.wait(20)
    button = window.task_status.log_button
    viewport = window.status_scroll.viewport()
    assert viewport.rect().contains(button.mapTo(viewport, button.rect().center()))
    assert "实时事件 229" in window.task_status.live_text.toPlainText()
    assert len(window.task_state.history) == 200
    assert window.production_panel.stop_button.isEnabled()
    assert (window.minimumWidth(), window.minimumHeight()) == (1000, 700)
