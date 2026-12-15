import asyncio
import threading

import pytest
from PySide6.QtCore import QThreadPool

from tenmin.gui.pipeline_worker import PipelineTaskLock, PipelineWorker


def test_lock_requires_matching_owner_and_excludes_other_owners():
    lock = PipelineTaskLock()
    assert lock.try_acquire("first")
    assert not lock.try_acquire("first")
    assert not lock.try_acquire("second")
    lock.release("second")
    assert not lock.try_acquire("second")
    lock.release("first")
    assert lock.try_acquire("second")


def test_worker_forwards_progress_and_result_off_ui_thread(qtbot):
    ui_thread = threading.get_ident()
    events = []
    callback_threads = []
    result = object()
    lock = PipelineTaskLock()
    assert lock.try_acquire("first")

    async def run(reporter):
        assert threading.get_ident() != ui_thread
        reporter.episode_start(2, 1, 3)
        reporter.stage_start("voice")
        reporter.substep("voice", 1, 4, "line")
        reporter.stage_skip("audio")
        reporter.stage_done("voice")
        reporter.episode_done(2, 1, 3)
        return result

    worker = PipelineWorker(run)

    def record(name, args):
        events.append((name, args))
        callback_threads.append(threading.get_ident())

    for name in (
        "episode_started", "stage_started", "substep",
        "stage_skipped", "stage_done", "episode_done", "succeeded",
    ):
        getattr(worker.signals, name).connect(
            lambda *args, name=name: record(name, args)
        )
    worker.signals.finished.connect(lambda: lock.release("first"))
    with qtbot.waitSignal(worker.signals.finished, timeout=3000):
        QThreadPool.globalInstance().start(worker)

    assert events == [
        ("episode_started", (2, 1, 3)),
        ("stage_started", ("voice",)),
        ("substep", ("voice", 1, 4, "line")),
        ("stage_skipped", ("audio",)),
        ("stage_done", ("voice",)),
        ("episode_done", (2, 1, 3)),
        ("succeeded", (result,)),
    ]
    assert all(thread == ui_thread for thread in callback_threads)
    assert lock.try_acquire("second")


def test_failure_signal_preserves_exception_and_allows_lock_release(qtbot):
    error = ValueError("failed")
    lock = PipelineTaskLock()
    assert lock.try_acquire("first")

    async def run(_reporter):
        raise error

    worker = PipelineWorker(run)
    worker.signals.finished.connect(lambda: lock.release("first"))
    with qtbot.waitSignal(worker.signals.failed, timeout=3000) as caught:
        with qtbot.waitSignal(worker.signals.finished, timeout=3000):
            QThreadPool.globalInstance().start(worker)
    assert caught.args == [error]
    assert lock.try_acquire("second")


def test_request_stop_cancels_active_task_and_runs_cleanup(qtbot):
    entered = threading.Event()
    cleaned = threading.Event()
    lock = PipelineTaskLock()
    assert lock.try_acquire("first")

    async def run(_reporter):
        try:
            entered.set()
            await asyncio.Event().wait()
        finally:
            cleaned.set()

    worker = PipelineWorker(run)
    worker.signals.finished.connect(lambda: lock.release("first"))
    QThreadPool.globalInstance().start(worker)
    qtbot.waitUntil(entered.is_set, timeout=3000)
    with qtbot.waitSignal(worker.signals.stopped, timeout=3000):
        with qtbot.waitSignal(worker.signals.finished, timeout=3000):
            worker.request_stop()
    assert cleaned.is_set()
    assert lock.try_acquire("second")


def test_request_stop_before_worker_start(qtbot):
    invoked = threading.Event()

    async def run(_reporter):
        invoked.set()

    worker = PipelineWorker(run)
    worker.request_stop()
    with qtbot.waitSignal(worker.signals.stopped, timeout=3000):
        with qtbot.waitSignal(worker.signals.finished, timeout=3000):
            QThreadPool.globalInstance().start(worker)
    assert not invoked.is_set()


def test_repeated_stop_does_not_interrupt_cooperative_cleanup(qtbot):
    entered = threading.Event()
    cleaning = threading.Event()
    cleanup_done = threading.Event()

    async def run(_reporter):
        try:
            entered.set()
            await asyncio.Event().wait()
        finally:
            cleaning.set()
            await asyncio.sleep(0.1)
            cleanup_done.set()

    worker = PipelineWorker(run)
    QThreadPool.globalInstance().start(worker)
    qtbot.waitUntil(entered.is_set, timeout=3000)
    with qtbot.waitSignal(worker.signals.stopped, timeout=3000):
        with qtbot.waitSignal(worker.signals.finished, timeout=3000):
            worker.request_stop()
            qtbot.waitUntil(cleaning.is_set, timeout=3000)
            worker.request_stop()
    assert cleanup_done.is_set()


def test_request_stop_during_task_creation(qtbot):
    creating = threading.Event()
    proceed = threading.Event()
    invoked = threading.Event()

    async def run(_reporter):
        invoked.set()
        await asyncio.sleep(0)

    def factory(reporter):
        creating.set()
        if not proceed.wait(3):
            raise TimeoutError("test did not release factory")
        return run(reporter)

    worker = PipelineWorker(factory)
    QThreadPool.globalInstance().start(worker)
    try:
        qtbot.waitUntil(creating.is_set, timeout=3000)
        with qtbot.waitSignal(worker.signals.stopped, timeout=3000):
            with qtbot.waitSignal(worker.signals.finished, timeout=3000):
                worker.request_stop()
                proceed.set()
    finally:
        proceed.set()
    assert not invoked.is_set()


@pytest.mark.parametrize("outcome", ["success", "failure", "stop"])
def test_only_one_terminal_signal_is_emitted(qtbot, outcome):
    events = []

    async def run(_reporter):
        if outcome == "failure":
            raise RuntimeError("failure")
        if outcome == "stop":
            raise asyncio.CancelledError
        return 42

    worker = PipelineWorker(run)
    for name in ("succeeded", "failed", "stopped"):
        getattr(worker.signals, name).connect(
            lambda *_args, name=name: events.append(name)
        )
    with qtbot.waitSignal(worker.signals.finished, timeout=3000):
        QThreadPool.globalInstance().start(worker)
    assert events == [{"success": "succeeded", "failure": "failed", "stop": "stopped"}[outcome]]
