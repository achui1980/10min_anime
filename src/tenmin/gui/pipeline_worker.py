"""Background pipeline execution and cooperative cancellation for the GUI."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Awaitable, Callable
from typing import Any

from PySide6.QtCore import QObject, QRunnable, Signal, Slot

from tenmin.media_cancel import MediaCancellation
from tenmin.ocr_observation import observe_ocr
from tenmin.progress import ProgressReporter

from .ocr_preview import OcrPreviewSession


class PipelineTaskLock:
    """A shared, non-reentrant lock whose owner alone can release it."""

    def __init__(self) -> None:
        self._guard = threading.Lock()
        self._owner: str | None = None

    def try_acquire(self, owner: str) -> bool:
        with self._guard:
            if self._owner is not None:
                return False
            self._owner = owner
            return True

    def release(self, owner: str) -> None:
        with self._guard:
            if self._owner == owner:
                self._owner = None


class PipelineSignals(QObject):
    stage_started = Signal(str)
    stage_skipped = Signal(str)
    stage_done = Signal(str)
    substep = Signal(str, int, int, str)
    episode_started = Signal(int, int, int)
    episode_done = Signal(int, int, int)
    succeeded = Signal(object)
    failed = Signal(object)
    stopped = Signal()
    finished = Signal()


class _GuiReporter:
    def __init__(self, signals: PipelineSignals) -> None:
        self._signals = signals

    def stage_start(self, stage: str) -> None:
        self._signals.stage_started.emit(stage)

    def stage_skip(self, stage: str) -> None:
        self._signals.stage_skipped.emit(stage)

    def stage_done(self, stage: str) -> None:
        self._signals.stage_done.emit(stage)

    def substep(self, stage: str, current: int, total: int, label: str) -> None:
        self._signals.substep.emit(stage, current, total, label)

    def episode_start(self, number: int, index: int, total: int) -> None:
        self._signals.episode_started.emit(number, index, total)

    def episode_done(self, number: int, index: int, total: int) -> None:
        self._signals.episode_done.emit(number, index, total)


class PipelineWorker(QRunnable):
    """Single-use runnable; retain it and its signals until finished."""

    def __init__(
        self, run_callable: Callable[[ProgressReporter], Awaitable[Any]]
    ) -> None:
        super().__init__()
        self.signals = PipelineSignals()
        self._run_callable = run_callable
        self._guard = threading.Lock()
        self._stop_requested = False
        self._media = MediaCancellation()
        self.preview = OcrPreviewSession()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Future[Any] | None = None

    def request_stop(self) -> None:
        with self._guard:
            if self._stop_requested:
                return
            self._stop_requested = True
            self.preview.request_stop()
            self._media.request_stop()
            if self._loop is not None and self._task is not None:
                self._loop.call_soon_threadsafe(self._media.cancel_task, self._task)

    async def _execute(self) -> Any:
        # This loop belongs solely to this GUI worker. Protect every descendant
        # Task at cancellation's recipient, including during asyncio.run shutdown.
        asyncio.get_running_loop().set_task_factory(self._media.task_factory)
        with self._guard:
            if self._stop_requested:
                raise asyncio.CancelledError

        awaitable = self._run_callable(_GuiReporter(self.signals))
        task = asyncio.ensure_future(awaitable)
        with self._guard:
            self._loop = asyncio.get_running_loop()
            self._task = task
            if self._stop_requested:
                task.cancel()
        try:
            result = await task
            self._media.check()
            return result
        finally:
            with self._guard:
                self._loop = None
                self._task = None

    @Slot()
    def run(self) -> None:
        try:
            with self._media.activate():
                try:
                    with observe_ocr(self.preview.accept):
                        result = asyncio.run(self._execute())
                finally:
                    self.preview.close()
            self._media.check()
        except asyncio.CancelledError:
            self.signals.stopped.emit()
        except Exception as error:
            self.signals.failed.emit(error)
        else:
            self.signals.succeeded.emit(result)
        finally:
            self.signals.finished.emit()
