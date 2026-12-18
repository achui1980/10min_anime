"""Real owned children: removing sync cancellation must break these tests."""

import asyncio
import os
import sys
import threading
import time
from contextlib import contextmanager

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


class OwnedMediaWork:
    """Test-only teardown registry; never discovers processes or waits on a pool."""

    def __init__(self, qtbot, monkeypatch):
        self.qtbot = qtbot
        self.executables = set()
        self.children = []
        self.runs = []
        self.gates = []
        self.guard = threading.Lock()
        popen = ffmpeg.subprocess.Popen

        def tracked_popen(args, **kwargs):
            child = popen(args, **kwargs)
            with self.guard:
                if args[0] in self.executables:
                    self.children.append(child)
            return child

        monkeypatch.setattr(ffmpeg.subprocess, "Popen", tracked_popen)

    def child(self, *args, **kwargs):
        executable, pid_file = child_fixture(*args, **kwargs)
        self.executables.add(executable)
        return executable, pid_file

    def gate(self):
        gate = threading.Event()
        self.gates.append(gate)
        return gate

    def start(self, worker):
        done = threading.Event()
        worker.signals.finished.connect(done.set)
        self.runs.append((worker.request_stop, done))
        try:
            QThreadPool.globalInstance().start(worker)
        except BaseException:
            done.set()
            raise

    def start_controller(self, controller, *args):
        done = threading.Event()
        controller.worker_finished.connect(done.set)
        self.runs.append((controller.stop, done))
        try:
            started = controller.start_project_run(*args)
        except BaseException:
            done.set()
            raise
        if not started:
            done.set()
        return started

    def finish(self):
        for gate in self.gates:
            gate.set()
        for stop, done in self.runs:
            if not done.is_set():
                stop()
        # Retained handles exist even when PID assertions failed. Refresh only
        # our registry to catch a Popen already in flight when teardown started.
        deadline = time.monotonic() + 5
        while True:
            with self.guard:
                children = tuple(self.children)
            for child in children:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=0.1)
                    except ffmpeg.subprocess.TimeoutExpired:
                        child.kill()
                child.wait(timeout=max(0.01, deadline - time.monotonic()))
            self.qtbot.wait(10)
            if all(done.is_set() for _, done in self.runs):
                break
            assert time.monotonic() < deadline, "test-owned workers did not finish during teardown"


@contextmanager
def owned_media_work(qtbot, monkeypatch):
    work = OwnedMediaWork(qtbot, monkeypatch)
    try:
        yield work
    finally:
        work.finish()


@pytest.fixture
def media_work(qtbot, monkeypatch):
    # Installed before test setup, including every initial wait and worker start.
    with owned_media_work(qtbot, monkeypatch) as work:
        yield work


@pytest.mark.parametrize("mode", ["raw", "progress", "run", "pcm", "probe", "capability", "font"])
@pytest.mark.parametrize("stubborn", [False, True])
def test_stop_interrupts_blocking_media_reaps_before_signal_and_preserves_artifact(
    qtbot, tmp_path, monkeypatch, media_work, mode, stubborn
):
    executable, pid_file = media_work.child(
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
    media_work.start(worker)
    qtbot.waitUntil(lambda: pid_file.exists() and bool(pid_file.read_text()), timeout=3000)
    with qtbot.waitSignal(worker.signals.finished, timeout=2500):
        start = time.monotonic()
        worker.request_stop()
        worker.request_stop()
        assert time.monotonic() - start < 0.2
    assert events == [("stopped",)]
    assert target.read_text() == "previous successful artifact"
    assert lock.try_acquire("second")


def test_stop_during_frame_callback_checks_boundary_before_another_frame_or_commit(
    qtbot, tmp_path, media_work
):
    executable, pid_file = media_work.child(tmp_path, output="os.write(1, b'abcdefgh')\n")
    entered = threading.Event()
    release = media_work.gate()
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
    media_work.start(worker)
    qtbot.waitUntil(entered.is_set, timeout=3000)
    with qtbot.waitSignal(worker.signals.finished, timeout=2500):
        worker.request_stop()
        release.set()
    assert events == ["stopped"]
    assert frames == [b"abcd"]
    assert not target.exists()
    assert_reaped(int(pid_file.read_text()))


def test_sync_stop_does_not_cancel_async_cleanup_twice(qtbot, tmp_path, media_work):
    executable, pid_file = media_work.child(tmp_path)
    cleaned = threading.Event()

    async def run(_reporter):
        try:
            ffmpeg.run([], ffmpeg=executable)
        finally:
            await asyncio.sleep(0.05)
            cleaned.set()

    worker = PipelineWorker(run)
    media_work.start(worker)
    qtbot.waitUntil(lambda: pid_file.exists() and bool(pid_file.read_text()), timeout=3000)
    with qtbot.waitSignal(worker.signals.finished, timeout=2500):
        worker.request_stop()
    assert cleaned.is_set()


def test_pre_cancelled_scope_cannot_spawn_or_publish(tmp_path, media_work):
    executable, pid_file = media_work.child(tmp_path)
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
def test_other_task_child_is_not_stopped(qtbot, tmp_path, media_work, in_executor):
    one = tmp_path / "one"
    two = tmp_path / "two"
    one.mkdir()
    two.mkdir()
    executable, pid_file = media_work.child(one)
    other_executable, other_pid_file = media_work.child(two)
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
    media_work.start(other_worker)
    media_work.start(worker)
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


def test_stop_during_spawn_registration_race(qtbot, tmp_path, monkeypatch, media_work):
    """Delay real Popen's return: Stop must not wait for the registration guard."""
    executable, pid_file = media_work.child(tmp_path)
    real_popen = ffmpeg.subprocess.Popen
    spawned = threading.Event()
    release = media_work.gate()

    def spawn(*args, **kwargs):
        child = real_popen(*args, **kwargs)
        spawned.set()
        assert release.wait(3)
        return child

    monkeypatch.setattr(ffmpeg.subprocess, "Popen", spawn)

    async def run(_reporter):
        ffmpeg.run([], ffmpeg=executable)

    worker = PipelineWorker(run)
    media_work.start(worker)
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
    qtbot, tmp_path, monkeypatch, media_work
):
    import tenmin.gui.pipeline_controller as module

    executable, pid_file = media_work.child(tmp_path)
    project = tmp_path / "project.yaml"
    project.write_text("slug: show\nshow: Show\nepisodes:\n  - number: 1\n    video: source.mp4\n")
    cleaning = threading.Event()
    release = media_work.gate()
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
    assert media_work.start_controller(one, project, 1, ["render"], False)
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
        executable, _ = media_work.child(tmp_path, output="raise SystemExit(0)\n")
        with qtbot.waitSignal(two.worker_finished, timeout=2500):
            assert media_work.start_controller(two, project, 1, ["render"], False)
        assert target.read_text() == "unfinished render"
        assert not two.running
    finally:
        release.set()
        if one.running:
            one.stop()


@pytest.mark.parametrize("await_kind", ["task", "gather"])
def test_nested_media_task_cleanup_is_not_cancelled_again(qtbot, tmp_path, media_work, await_kind):
    executable, pid_file = media_work.child(tmp_path)
    cleaning = threading.Event()
    cleaned = threading.Event()
    release = media_work.gate()
    events = []

    async def nested():
        try:
            ffmpeg.run([], ffmpeg=executable)
        finally:
            cleaning.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
            cleaned.set()

    async def middle():
        task = asyncio.create_task(nested())
        if await_kind == "gather":
            await asyncio.gather(task)
        else:
            await task

    async def run(_reporter):
        await asyncio.create_task(middle())

    worker = PipelineWorker(run)
    for name in ("stopped", "failed", "succeeded", "finished"):
        getattr(worker.signals, name).connect(lambda *_, name=name: events.append(name))
    media_work.start(worker)
    qtbot.waitUntil(lambda: pid_file.exists() and bool(pid_file.read_text()), timeout=3000)
    worker.request_stop()
    qtbot.waitUntil(cleaning.is_set, timeout=2500)
    qtbot.wait(50)  # Give queued cancellation time to try propagating into cleanup.
    assert_reaped(int(pid_file.read_text()))
    assert not events, "awaited child cleanup must finish before any terminal signal"
    worker.request_stop()
    with qtbot.waitSignal(worker.signals.finished, timeout=2500):
        release.set()
    assert cleaned.is_set()
    assert events == ["stopped", "finished"]


def test_actual_pipeline_reviewer_close_finishes_before_controller_unlock(
    qtbot, tmp_path, monkeypatch, media_work
):
    import tenmin.gui.pipeline_controller as controller_module
    import tenmin.pipeline as pipeline
    import tenmin.script.llm as llm

    executable, pid_file = media_work.child(tmp_path, output="raise SystemExit(0)\n")
    project = tmp_path / "project.yaml"
    project.write_text(
        "slug: show\nshow: Show\nepisodes:\n  - number: 1\n    video: source.mp4\n"
        "llm:\n  factual_review_enabled: true\n  factual_reviewer:\n    provider: gemini\n"
    )
    paths = pipeline.Paths(tmp_path)
    atomic.write_text(paths.dialogue(1), '{"episode":1,"duration":1,"lines":[]}')
    atomic.write_text(paths.signals(1), '{"episode":1}')
    atomic.write_text(paths.script(1), "previous successful script")
    atomic.write_text(paths.script_usage(1), "previous usage")
    generation_entered = threading.Event()
    generation_release = media_work.gate()
    close_entered = threading.Event()
    close_release = media_work.gate()
    close_finished = threading.Event()
    main_closed = threading.Event()
    events = []

    class MainProvider:
        async def aclose(self):
            main_closed.set()

    class Reviewer:
        async def aclose(self):
            close_entered.set()
            while not close_release.is_set():
                await asyncio.sleep(0.01)
            close_finished.set()

    async def generate(*_args, **_kwargs):
        # Complete real media first, then reproduce cancellation in run_script's
        # real write_usage finally, not in a substituted pipeline/close wrapper.
        ffmpeg.run([], ffmpeg=executable)
        generation_entered.set()
        assert generation_release.wait(3)
        return object(), []  # Cancelled usage checkpoint prevents script serialization.

    monkeypatch.setattr(controller_module, "build_provider", lambda *_: MainProvider())
    monkeypatch.setattr(llm, "build_reviewer_provider", lambda *_: Reviewer())
    monkeypatch.setattr(pipeline, "generate_script", generate)
    one = controller_module.PipelineController()
    two = controller_module.PipelineController()
    stopped_state = []

    def on_stopped():
        with two.reserve_submission() as reserved:
            stopped_state.append((close_finished.is_set(), main_closed.is_set(), reserved))

    one.stopped.connect(on_stopped)
    for name in ("stopped", "failed", "succeeded", "worker_finished"):
        getattr(one, name).connect(lambda *_, name=name: events.append(name))
    assert media_work.start_controller(one, project, 1, ["script"], True)
    qtbot.waitUntil(generation_entered.is_set, timeout=3000)
    assert_reaped(int(pid_file.read_text()))
    one.stop()
    generation_release.set()
    qtbot.waitUntil(close_entered.is_set, timeout=2500)
    qtbot.wait(50)
    assert not events, "real owned reviewer close must not be interrupted by root cancellation"
    assert one.running and one.workers_pending
    assert not two.start_project_run(project, 1, ["script"], True)
    assert not close_finished.is_set()
    assert not main_closed.is_set()
    one.stop()
    with qtbot.waitSignal(one.worker_finished, timeout=2500):
        close_release.set()
    assert close_finished.is_set() and main_closed.is_set()
    assert stopped_state == [(True, True, False)]
    assert events == ["stopped", "worker_finished"]
    assert paths.script(1).read_text() == "previous successful script"
    assert paths.script_usage(1).read_text() == "previous usage"
    assert not atomic.part_path(paths.script_usage(1)).exists()
    assert not one.running and not one.workers_pending
    # The actual shared controller lock becomes available only after finished.
    with two.reserve_submission() as reserved:
        assert reserved


def test_failure_safe_teardown_releases_gate_and_reaps_exact_child(qtbot, tmp_path, monkeypatch):
    cleaned = threading.Event()
    done = threading.Event()
    with pytest.raises(RuntimeError, match="simulated startup assertion"):
        with owned_media_work(qtbot, monkeypatch) as work:
            executable, pid_file = work.child(tmp_path, output="os.write(1, b'abcd')\n")
            release = work.gate()
            entered = threading.Event()

            def frame(_data):
                entered.set()
                assert release.wait(3)

            async def run(_reporter):
                try:
                    ffmpeg.run_raw_frames([], frame_size=4, on_frame=frame, ffmpeg=executable)
                finally:
                    cleaned.set()

            worker = PipelineWorker(run)
            worker.signals.finished.connect(done.set)
            work.start(worker)
            qtbot.waitUntil(entered.is_set, timeout=3000)
            raise RuntimeError("simulated startup assertion")
    assert release.is_set() and cleaned.is_set() and done.is_set()
    assert_reaped(int(pid_file.read_text()))


@pytest.mark.parametrize("await_kind", ["task", "gather", "task_group"])
def test_async_only_nested_stop_still_cancels_and_finishes_cleanup(qtbot, media_work, await_kind):
    entered = threading.Event()
    cleaned = threading.Event()
    events = []

    async def nested():
        try:
            entered.set()
            await asyncio.Event().wait()
        finally:
            await asyncio.sleep(0.01)
            cleaned.set()

    async def run(_reporter):
        if await_kind == "task_group":
            async with asyncio.TaskGroup() as group:
                group.create_task(nested())
        elif await_kind == "gather":
            await asyncio.gather(nested())
        else:
            await asyncio.create_task(nested())

    worker = PipelineWorker(run)
    worker.signals.stopped.connect(lambda: events.append("stopped"))
    media_work.start(worker)
    qtbot.waitUntil(entered.is_set, timeout=3000)
    with qtbot.waitSignal(worker.signals.finished, timeout=2500):
        worker.request_stop()
    assert cleaned.is_set() and events == ["stopped"]


def test_delivered_background_media_does_not_suppress_async_sibling_stop(
    qtbot, tmp_path, media_work
):
    executable, pid_file = media_work.child(tmp_path)
    async_cleaned = threading.Event()
    background_cleaning = threading.Event()
    background_cleaned = threading.Event()
    root_cleaned = threading.Event()
    release = media_work.gate()
    tasks = []
    events = []

    async def waiting():
        try:
            await asyncio.Event().wait()
        finally:
            async_cleaned.set()

    async def background():
        try:
            ffmpeg.run([], ffmpeg=executable)
        finally:
            background_cleaning.set()
            while not release.is_set():
                await asyncio.sleep(0.01)
            background_cleaned.set()

    async def run(_reporter):
        waiting_task = asyncio.create_task(waiting())
        tasks.append(asyncio.create_task(background()))
        try:
            await waiting_task
        finally:
            root_cleaned.set()

    worker = PipelineWorker(run)
    worker.signals.finished.connect(lambda: events.append("finished"))
    media_work.start(worker)
    qtbot.waitUntil(lambda: pid_file.exists() and bool(pid_file.read_text()), timeout=3000)
    worker.request_stop()
    qtbot.waitUntil(background_cleaning.is_set, timeout=2500)
    qtbot.waitUntil(root_cleaned.is_set, timeout=2500)
    assert async_cleaned.is_set(), "background delivery must not suppress root async cancellation"
    assert not events and not background_cleaned.is_set()
    with qtbot.waitSignal(worker.signals.finished, timeout=2500):
        release.set()
    assert background_cleaned.is_set()
    assert_reaped(int(pid_file.read_text()))


@pytest.mark.parametrize("outcome", ["success", "failure", "stop"])
def test_preview_exact_child_and_readers_finish_before_worker_terminal(
    qtbot, tmp_path, monkeypatch, media_work, outcome,
):
    from tenmin.ocr_observation import OcrFrame, OcrRound, publish_ocr
    executable, pid_file = media_work.child(tmp_path, output="os.write(2, b'x' * 200000)\n")
    source = tmp_path / "source.mkv"
    source.touch()
    round = OcrRound("preview", source, "vision", 2, 1, 0, 1, None, executable)
    finish = media_work.gate()
    release_cleanup = media_work.gate()
    cleaning = threading.Event()
    threads = []
    original_thread_init = threading.Thread.__init__
    original_popen = ffmpeg.subprocess.Popen

    def thread_init(handle, *args, **kwargs):
        original_thread_init(handle, *args, **kwargs)
        threads.append(handle)

    def spawn(*args, **kwargs):
        child = original_popen(*args, **kwargs)
        original_wait = child.wait

        def wait(*args, **kwargs):
            result = original_wait(*args, **kwargs)
            if (kwargs.get("timeout") is None
                    and threading.current_thread().name == "tenmin-ocr-preview"):
                cleaning.set()
                assert release_cleanup.wait(3)
            return result

        monkeypatch.setattr(child, "wait", wait)
        return child

    monkeypatch.setattr(threading.Thread, "__init__", thread_init)
    monkeypatch.setattr(ffmpeg.subprocess, "Popen", spawn)
    lock = PipelineTaskLock()
    assert lock.try_acquire("first")
    provider_cleaned = threading.Event()

    async def run(_reporter):
        try:
            publish_ocr(round)
            publish_ocr(OcrFrame(round, 0, 0))
            while not finish.is_set():
                await asyncio.sleep(.01)
            if outcome == "failure":
                raise RuntimeError("pipeline failed independently")
            return "success"
        finally:
            await asyncio.sleep(.01)
            provider_cleaned.set()

    worker = PipelineWorker(run)
    events = []

    def terminal(name, args):
        if not provider_cleaned.is_set():
            events.append((name, args))
            return
        assert provider_cleaned.is_set()
        assert_reaped(int(pid_file.read_text()))
        assert not any(t.is_alive() for t in threads if t.name.startswith("tenmin-preview")
                       or t.name == "tenmin-ocr-preview")
        events.append(name)

    for name in ("stopped", "succeeded", "failed"):
        getattr(worker.signals, name).connect(lambda *args, name=name: terminal(name, args))
    worker.signals.finished.connect(lambda: lock.release("first"))
    media_work.start(worker)
    qtbot.waitUntil(lambda: bool(events) or (pid_file.exists() and bool(pid_file.read_text())),
                    timeout=3000)
    assert not events
    if outcome == "stop":
        start = time.monotonic()
        worker.request_stop()
        assert time.monotonic() - start < .2
    else:
        finish.set()
    qtbot.waitUntil(cleaning.is_set, timeout=2500)
    assert not lock.try_acquire("second")
    assert not events
    with qtbot.waitSignal(worker.signals.finished, timeout=2500):
        release_cleanup.set()
    assert events == [{"success": "succeeded", "failure": "failed", "stop": "stopped"}[outcome]]
    assert lock.try_acquire("second")


def test_preview_timeout_reaps_child_closes_pipes_and_warns_with_original_detail(
    qtbot, tmp_path, media_work,
):
    from tenmin.ocr_observation import OcrFrame, OcrRound, publish_ocr
    executable, pid_file = media_work.child(
        tmp_path, output="os.write(2, b'original timeout detail\\n')\n",
    )
    source = tmp_path / "source.mkv"
    source.touch()
    round = OcrRound("timeout", source, "vision", 2, 1, 0, 1, None, executable)
    finish = media_work.gate()

    async def run(_reporter):
        publish_ocr(round)
        publish_ocr(OcrFrame(round, 0, 0))
        while not finish.is_set():
            await asyncio.sleep(.01)

    worker = PipelineWorker(run)
    media_work.start(worker)
    qtbot.waitUntil(lambda: worker.preview.poll().warning is not None, timeout=3500)
    snapshot = worker.preview.poll()
    assert "2 秒" in snapshot.warning
    assert "original timeout detail" in snapshot.warning
    assert snapshot.image is None
    assert_reaped(int(pid_file.read_text()))
    child = media_work.children[-1]
    assert child.stdout.closed and child.stderr.closed
    assert not worker._media.cancelled.is_set()
    with qtbot.waitSignal(worker.signals.finished, timeout=2500):
        finish.set()


def test_normal_preview_close_never_stops_same_scope_bystander(qtbot, tmp_path, media_work):
    from tenmin.media_cancel import owned_popen
    from tenmin.ocr_observation import OcrFrame, OcrRound, publish_ocr
    preview_dir = tmp_path / "preview"
    preview_dir.mkdir()
    other_dir = tmp_path / "other"
    other_dir.mkdir()
    executable, pid_file = media_work.child(preview_dir)
    other, other_pid = media_work.child(other_dir)
    round = OcrRound("preview", tmp_path / "source.mkv", "vision", 2, 1,
                     0, 1, None, executable)
    ready = media_work.gate()
    checked = threading.Event()

    async def run(_reporter):
        with owned_popen([other], stdin=ffmpeg.subprocess.DEVNULL) as bystander:
            try:
                publish_ocr(round)
                publish_ocr(OcrFrame(round, 0, 0))
                while not ready.is_set():
                    await asyncio.sleep(.01)
                worker.preview.close()
                assert bystander.poll() is None
                assert not worker._media.cancelled.is_set()
                assert_reaped(int(pid_file.read_text()))
                checked.set()
            finally:
                bystander.kill()
                bystander.wait(timeout=2)

    worker = PipelineWorker(run)
    media_work.start(worker)
    qtbot.waitUntil(lambda: all(p.exists() and bool(p.read_text()) for p in (pid_file, other_pid)),
                    timeout=3000)
    with qtbot.waitSignal(worker.signals.finished, timeout=2500):
        ready.set()
    assert checked.is_set()
    assert_reaped(int(other_pid.read_text()))


def test_controller_rejects_second_worker_until_exact_preview_cleanup_completes(
    qtbot, tmp_path, monkeypatch, media_work,
):
    import tenmin.gui.pipeline_controller as module
    from tenmin.ocr_observation import OcrFrame, OcrRound, publish_ocr

    executable, pid_file = media_work.child(tmp_path)
    project = tmp_path / "project.yaml"
    project.write_text("slug: show\nshow: Show\nepisodes:\n  - number: 1\n    video: source.mkv\n")
    round = OcrRound("preview", tmp_path / "source.mkv", "vision", 2, 1, 0, 1, None, executable)
    release = media_work.gate()
    cleaning = threading.Event()
    original = ffmpeg.subprocess.Popen

    def spawn(*args, **kwargs):
        child = original(*args, **kwargs)
        original_wait = child.wait

        def wait(*args, **kwargs):
            result = original_wait(*args, **kwargs)
            if (kwargs.get("timeout") is None
                    and threading.current_thread().name == "tenmin-ocr-preview"):
                cleaning.set()
                assert release.wait(3)
            return result

        monkeypatch.setattr(child, "wait", wait)
        return child

    async def run(*_args, **_kwargs):
        publish_ocr(round)
        publish_ocr(OcrFrame(round, 0, 0))
        await asyncio.Event().wait()

    monkeypatch.setattr(ffmpeg.subprocess, "Popen", spawn)
    monkeypatch.setattr(module, "run_pipeline", run)
    one = module.PipelineController()
    two = module.PipelineController()
    stopped = []
    one.stopped.connect(lambda: stopped.append(True))
    assert media_work.start_controller(one, project, 1, ["ingest"], False)
    qtbot.waitUntil(lambda: pid_file.exists() and bool(pid_file.read_text()), timeout=3000)
    one.stop()
    qtbot.waitUntil(cleaning.is_set, timeout=2500)
    assert one.running and one.workers_pending and not stopped
    assert not two.start_project_run(project, 1, ["ingest"], False)
    with qtbot.waitSignal(one.worker_finished, timeout=2500):
        release.set()
    assert stopped == [True]
    assert not one.running and not one.workers_pending
    assert_reaped(int(pid_file.read_text()))
    with two.reserve_submission() as reserved:
        assert reserved


@pytest.mark.parametrize("mode", ["missing_pts", "nonfinite_pts", "two_pts",
                                  "short_rgb", "extra_rgb", "nonzero_exit"])
def test_real_preview_decoder_rejects_invalid_child_output_without_failing_pipeline(
    qtbot, tmp_path, media_work, mode,
):
    from tenmin.ocr_observation import OcrFrame, OcrRound, publish_ocr
    pts = ("" if mode == "missing_pts" else
           "[Parsed_showinfo_0 @ 0x1] n: 0 pts: 0 pts_time:"
           + ("nan" if mode == "nonfinite_pts" else "0") + "\n")
    if mode == "two_pts":
        pts += "[Parsed_showinfo_0 @ 0x1] n: 1 pts: 1 pts_time:1\n"
    size = {"short_rgb": 5, "extra_rgb": 2000000}.get(mode, 6)
    executable, pid_file = media_work.child(
        tmp_path, output=f"os.write(2, {pts.encode()!r})\n"
        + f"os.write(1, b'x' * {size})\n"
        + f"raise SystemExit({7 if mode == 'nonzero_exit' else 0})\n",
    )
    round = OcrRound("invalid", tmp_path / "source.mkv", "vision", 2, 1,
                     0, 1, None, executable)
    finish = media_work.gate()

    async def run(_reporter):
        publish_ocr(round)
        publish_ocr(OcrFrame(round, 0, 0))
        while not finish.is_set():
            await asyncio.sleep(.01)
        return "OCR still succeeds"

    worker = PipelineWorker(run)
    outcomes = []
    worker.signals.succeeded.connect(outcomes.append)
    media_work.start(worker)
    qtbot.waitUntil(lambda: worker.preview.poll().warning is not None, timeout=3000)
    assert worker.preview.poll().image is None
    assert "实际 PTS 关联失败" in worker.preview.poll().warning
    assert_reaped(int(pid_file.read_text()))
    child = media_work.children[-1]
    assert child.stdout.closed and child.stderr.closed
    with qtbot.waitSignal(worker.signals.finished, timeout=2500):
        finish.set()
    assert outcomes == ["OCR still succeeds"]
