"""Real owned children: removing sync cancellation must break these tests."""

import asyncio
import os
import signal
import sys
import threading
import time

import pytest
from PySide6.QtCore import QThreadPool

from tenmin import atomic
from tenmin.gui.pipeline_worker import PipelineTaskLock, PipelineWorker
from tenmin.media_cancel import MediaCancellation
from tenmin.render import ffmpeg


def child_fixture(tmp_path, *, output="", stubborn=False):
    pid_file = tmp_path / "child.pid"
    executable = tmp_path / "media-child"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import os, signal, time\n"
        + ("signal.signal(signal.SIGTERM, signal.SIG_IGN)\n" if stubborn else "")
        + f"open({str(pid_file)!r}, 'w').write(str(os.getpid()))\n"
        + output
        + "time.sleep(10)\n"
    )
    executable.chmod(0o755)
    return str(executable), pid_file


def assert_reaped(pid):
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)


@pytest.mark.parametrize("mode", ["raw", "progress", "run", "pcm", "probe", "capability", "font"])
@pytest.mark.parametrize("stubborn", [False, True])
def test_stop_interrupts_blocking_media_reaps_before_signal_and_preserves_artifact(
    qtbot, tmp_path, monkeypatch, mode, stubborn
):
    executable, pid_file = child_fixture(
        tmp_path, output="os.write(2, b'x' * 200000)\n", stubborn=stubborn
    )
    if mode == "font":
        monkeypatch.setattr(ffmpeg, "FC_LIST", executable)
    target = tmp_path / "result.json"
    target.write_text("previous successful artifact")
    source = tmp_path / "source.mp4"
    source.touch()
    cleaned = threading.Event()
    lock = PipelineTaskLock()
    assert lock.try_acquire("first")

    async def run(_reporter):
        try:
            with atomic.atomic_path(target) as part:
                part.write_text("incomplete")
                if mode == "raw":
                    ffmpeg.run_raw_frames(
                        [], frame_size=4, on_frame=lambda _: None, ffmpeg=executable
                    )
                elif mode == "progress":
                    ffmpeg.run_with_progress([], total_seconds=1, ffmpeg=executable)
                elif mode == "run":
                    ffmpeg.run([], ffmpeg=executable)
                elif mode == "pcm":
                    ffmpeg.run_pcm(source, start=0, duration=1, sample_rate=8000, ffmpeg=executable)
                elif mode == "probe":
                    ffmpeg.probe_duration(source, ffprobe=executable)
                elif mode == "capability":
                    ffmpeg.available_filters(executable)
                else:
                    ffmpeg.font_available("example")
        finally:
            cleaned.set()

    worker = PipelineWorker(run)
    events = []
    worker.signals.failed.connect(lambda error: events.append(("failed", error)))
    worker.signals.succeeded.connect(lambda _: events.append(("succeeded",)))

    def stopped():
        assert_reaped(int(pid_file.read_text()))
        assert cleaned.is_set()
        assert not atomic.part_path(target).exists()
        events.append(("stopped",))

    worker.signals.stopped.connect(stopped)
    worker.signals.finished.connect(lambda: lock.release("first"))
    QThreadPool.globalInstance().start(worker)
    qtbot.waitUntil(lambda: pid_file.exists() and bool(pid_file.read_text()), timeout=3000)
    pid = int(pid_file.read_text())
    try:
        with qtbot.waitSignal(worker.signals.finished, timeout=2500):
            start = time.monotonic()
            worker.request_stop()
            worker.request_stop()
            assert time.monotonic() - start < 0.2
        assert events == [("stopped",)]
        assert target.read_text() == "previous successful artifact"
        assert lock.try_acquire("second")
    finally:
        # Only this fixture's child, including RED runs which cannot cancel it.
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        qtbot.waitUntil(cleaned.is_set, timeout=3000)


def test_stop_during_frame_callback_checks_boundary_before_another_frame_or_commit(qtbot, tmp_path):
    executable, pid_file = child_fixture(tmp_path, output="os.write(1, b'abcdefgh')\n")
    entered = threading.Event()
    release = threading.Event()
    frames = []
    target = tmp_path / "ocr.srt"

    def frame(data):
        frames.append(data)
        entered.set()
        assert release.wait(3)

    async def run(_reporter):
        ffmpeg.run_raw_frames([], frame_size=4, on_frame=frame, ffmpeg=executable)
        atomic.write_text(target, "successful OCR cache")

    worker = PipelineWorker(run)
    events = []
    worker.signals.stopped.connect(lambda: events.append("stopped"))
    QThreadPool.globalInstance().start(worker)
    qtbot.waitUntil(entered.is_set, timeout=3000)
    try:
        with qtbot.waitSignal(worker.signals.finished, timeout=2500):
            worker.request_stop()
            release.set()
        assert events == ["stopped"]
        assert frames == [b"abcd"]
        assert not target.exists()
        assert_reaped(int(pid_file.read_text()))
    finally:
        release.set()
        try:
            os.kill(int(pid_file.read_text()), signal.SIGKILL)
        except ProcessLookupError:
            pass


def test_sync_stop_does_not_cancel_async_cleanup_twice(qtbot, tmp_path):
    executable, pid_file = child_fixture(tmp_path)
    cleaned = threading.Event()

    async def run(_reporter):
        try:
            ffmpeg.run([], ffmpeg=executable)
        finally:
            await asyncio.sleep(0.05)
            cleaned.set()

    worker = PipelineWorker(run)
    QThreadPool.globalInstance().start(worker)
    qtbot.waitUntil(lambda: pid_file.exists() and bool(pid_file.read_text()), timeout=3000)
    with qtbot.waitSignal(worker.signals.finished, timeout=2500):
        worker.request_stop()
    assert cleaned.is_set()


def test_pre_cancelled_scope_cannot_spawn_or_publish(tmp_path):
    executable, pid_file = child_fixture(tmp_path)
    scope = MediaCancellation()
    scope.request_stop()
    with scope.activate():
        with pytest.raises(asyncio.CancelledError):
            ffmpeg.run([], ffmpeg=executable)
        with pytest.raises(asyncio.CancelledError):
            atomic.write_text(tmp_path / "cache.json", "success")
    assert not pid_file.exists()
    assert not (tmp_path / "cache.json").exists()


def test_stop_between_atomic_write_and_publish_removes_part(tmp_path):
    scope = MediaCancellation()
    target = tmp_path / "cache.json"
    target.write_text("previous")
    with scope.activate(), pytest.raises(asyncio.CancelledError):
        with atomic.atomic_path(target) as part:
            part.write_text("new cache")
            scope.request_stop()
    assert target.read_text() == "previous"
    assert not atomic.part_path(target).exists()


@pytest.mark.parametrize("in_executor", [False, True])
def test_other_task_child_is_not_stopped(qtbot, tmp_path, in_executor):
    one = tmp_path / "one"
    two = tmp_path / "two"
    one.mkdir()
    two.mkdir()
    executable, pid_file = child_fixture(one)
    other_executable, other_pid_file = child_fixture(two)
    finish_other = threading.Event()
    entered_other = threading.Event()

    async def first(_reporter):
        if in_executor:
            await asyncio.to_thread(ffmpeg.run, [], ffmpeg=executable)
        else:
            ffmpeg.run([], ffmpeg=executable)

    async def other(_reporter):
        # This child remains alive until its own task is explicitly stopped.
        ffmpeg.run_raw_frames([], frame_size=4, on_frame=lambda _: None, ffmpeg=other_executable)

    worker = PipelineWorker(first)
    other_worker = PipelineWorker(other)
    other_worker.signals.finished.connect(finish_other.set)
    other_worker.signals.stopped.connect(entered_other.set)
    QThreadPool.globalInstance().start(other_worker)
    QThreadPool.globalInstance().start(worker)
    qtbot.waitUntil(
        lambda: all(p.exists() and bool(p.read_text()) for p in (pid_file, other_pid_file)),
        timeout=3000,
    )
    try:
        with qtbot.waitSignal(worker.signals.stopped, timeout=2500):
            worker.request_stop()
        assert_reaped(int(pid_file.read_text()))
        os.kill(int(other_pid_file.read_text()), 0)
        assert not finish_other.is_set()
    finally:
        with qtbot.waitSignal(other_worker.signals.finished, timeout=2500):
            other_worker.request_stop()
        assert entered_other.is_set()
        assert_reaped(int(other_pid_file.read_text()))


def test_stop_during_spawn_registration_race(qtbot, tmp_path, monkeypatch):
    """Delay real Popen's return: Stop must not wait for the registration guard."""
    executable, pid_file = child_fixture(tmp_path)
    real_popen = ffmpeg.subprocess.Popen
    spawned = threading.Event()
    release = threading.Event()

    def spawn(*args, **kwargs):
        child = real_popen(*args, **kwargs)
        spawned.set()
        assert release.wait(3)
        return child

    monkeypatch.setattr(ffmpeg.subprocess, "Popen", spawn)

    async def run(_reporter):
        ffmpeg.run([], ffmpeg=executable)

    worker = PipelineWorker(run)
    QThreadPool.globalInstance().start(worker)
    qtbot.waitUntil(spawned.is_set, timeout=3000)
    try:
        with qtbot.waitSignal(worker.signals.stopped, timeout=2500):
            start = time.monotonic()
            worker.request_stop()
            assert time.monotonic() - start < 0.2
            release.set()
        if pid_file.exists():
            assert_reaped(int(pid_file.read_text()))
    finally:
        release.set()


def test_controller_holds_global_lock_until_media_and_async_cleanup_finish(
    qtbot, tmp_path, monkeypatch
):
    import tenmin.gui.pipeline_controller as module

    executable, pid_file = child_fixture(tmp_path)
    project = tmp_path / "project.yaml"
    project.write_text("slug: show\nshow: Show\nepisodes:\n  - number: 1\n    video: source.mp4\n")
    cleaning = threading.Event()
    release = threading.Event()
    cleaned = threading.Event()
    target = tmp_path / "render.mp4"

    async def run(_cfg, _provider, **_kwargs):
        try:
            with atomic.atomic_path(target) as part:
                part.write_text("unfinished render")
                ffmpeg.run([], ffmpeg=executable)
        finally:
            cleaning.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
            cleaned.set()
        return []

    monkeypatch.setattr(module, "run_pipeline", run)
    one = module.PipelineController()
    two = module.PipelineController()
    stopped = []
    one.stopped.connect(lambda: stopped.append(True))
    assert one.start_project_run(project, 1, ["render"], False)
    qtbot.waitUntil(lambda: pid_file.exists() and bool(pid_file.read_text()), timeout=3000)
    try:
        one.stop()
        qtbot.waitUntil(cleaning.is_set, timeout=2500)
        assert_reaped(int(pid_file.read_text()))
        assert not stopped
        assert one.running and one.workers_pending
        assert not two.start_project_run(project, 1, ["render"], False)
        one.stop()
        with qtbot.waitSignal(one.worker_finished, timeout=2500):
            release.set()
        assert stopped == [True]
        assert cleaned.is_set()
        assert not atomic.part_path(target).exists()
        assert not target.exists()
        assert not one.workers_pending

        # A new task can actually execute after cancellation, not just acquire a test lock.
        executable, _ = child_fixture(tmp_path, output="raise SystemExit(0)\n")
        with qtbot.waitSignal(two.worker_finished, timeout=2500):
            assert two.start_project_run(project, 1, ["render"], False)
        assert target.read_text() == "unfinished render"
        assert not two.running
    finally:
        release.set()
        if one.running:
            one.stop()
