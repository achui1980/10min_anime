"""Single-flight GUI pipeline execution and resource lifetime."""

from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from PySide6.QtCore import QObject, QThreadPool, Signal

from tenmin.cli import PIPELINE_ERRORS
from tenmin.config import Settings, load_project
from tenmin.gui.ocr_preview import PreviewSnapshot
from tenmin.gui.pipeline_worker import PipelineTaskLock, PipelineWorker
from tenmin.gui.run_state import RunContext
from tenmin.pipeline import STAGES, resolve_stages, run_pipeline
from tenmin.render.tts import build_tts_engine
from tenmin.script.llm import build_provider

_lock = PipelineTaskLock()
_logger = logging.getLogger(__name__)


def default_pool():
    return QThreadPool.globalInstance()


@dataclass(frozen=True)
class RunOutcome:
    project_file: Path
    episode: int
    warnings: list[str]
    check_results: dict
    stages: tuple[str, ...]


class PipelineController(QObject):
    run_prepared = Signal(object)
    stop_requested = Signal()
    running_changed = Signal(bool)
    stage_started = Signal(str)
    stage_skipped = Signal(str)
    stage_done = Signal(str)
    substep = Signal(str, int, int, str)
    episode_started = Signal(int, int, int)
    episode_done = Signal(int, int, int)
    succeeded = Signal(object)
    failed = Signal(object)
    rejected = Signal(str)
    stopped = Signal()
    worker_finished = Signal()

    def __init__(self, parent=None, *, pool=None):
        super().__init__(parent)
        self._pool = pool if pool is not None else default_pool()
        self._owner: str | None = None
        self._reservation: str | None = None
        self._cleanup_owner: str | None = None
        self._worker: PipelineWorker | None = None
        self._workers: set[PipelineWorker] = set()
        self._run_context: RunContext | None = None
        self._preview_snapshot: PreviewSnapshot | None = None
        self.project_file: Path | None = None
        self.episode: int | None = None
        self.check_errors: list[Exception] = []

    @property
    def running(self) -> bool:
        return self._owner is not None

    @property
    def run_context(self) -> RunContext | None:
        return self._run_context

    @property
    def workers_pending(self) -> bool:
        return bool(self._workers)

    def preview_snapshot(self) -> PreviewSnapshot | None:
        """Current accepted task only; retain immutable data, not a released worker."""
        if self._worker is not None:
            return self._worker.preview.poll()
        return self._preview_snapshot

    @contextmanager
    def reserve_submission(self):
        """Hold the execution lock across registration and transfer it into a run."""
        owner = uuid4().hex
        if (self.running or self.workers_pending or self._reservation is not None
                or not _lock.try_acquire(owner)):
            self.rejected.emit("已有任务正在运行或清理，请等待结束后重试。")
            yield False
            return
        self._reservation = owner
        try:
            yield True
        finally:
            if self._reservation == owner:
                self._reservation = None
                _lock.release(owner)

    def start_project_run(
        self, project_file, episode, stages: list[str] | None, force
    ) -> bool:
        owner = self._reservation or uuid4().hex
        if (self.running or self.workers_pending
                or (self._reservation is None and not _lock.try_acquire(owner))):
            self.rejected.emit("已有任务正在运行，请等待结束")
            return False
        self._reservation = None
        self._run_context = None
        self.project_file = None
        self.episode = None
        try:
            cfg = load_project(Path(project_file))
            only = None if stages is None else list(stages)
            if only is not None and (not only or any(stage not in STAGES for stage in only)):
                raise ValueError("请选择有效的流水线阶段")
            selected = resolve_stages(only=only)
            expected = tuple(
                stage for stage in selected
                if stage != "check" or only is not None or cfg.content_check.enabled
            )
            target = next((item for item in cfg.episodes if item.number == episode), None)
            if target is None or not target.has_source:
                raise ValueError("所选集不存在或尚未登记视频")
            self.project_file = Path(project_file)
            self.episode = episode
            check_results: dict = {}
            self.check_errors = []

            async def execute(reporter):
                provider = None
                try:
                    if "script" in selected or "translate" in selected:
                        provider = build_provider(cfg.llm, Settings())
                    tts = build_tts_engine(cfg.render) if "voice" in selected else None
                    warnings = await run_pipeline(
                        cfg, provider, only=only, force=force, episode=episode,
                        tts_engine=tts, reporter=reporter, check_results=check_results,
                        check_errors=self.check_errors,
                    )
                    return RunOutcome(
                        Path(project_file), episode, warnings, check_results, expected
                    )
                finally:
                    close = getattr(provider, "aclose", None)
                    if close is not None:
                        await close()

            worker = PipelineWorker(execute)
            self._worker = worker
            self._workers.add(worker)
            for name in (
                "stage_started", "stage_skipped", "stage_done", "substep",
                "episode_started", "episode_done",
            ):
                getattr(worker.signals, name).connect(getattr(self, name))
            worker.signals.succeeded.connect(self._success)
            worker.signals.failed.connect(self._failure)
            worker.signals.stopped.connect(self._stopped)
            worker.signals.finished.connect(lambda: self._worker_finished(worker))
            self._run_context = RunContext(Path(project_file), cfg.show, episode, expected)
            self._preview_snapshot = None
            self.run_prepared.emit(self._run_context)
            # The lock is already held, but publish running only after preparation.
            self._owner = owner
            self.running_changed.emit(True)
            self._pool.start(worker)
            return True
        except Exception as error:
            # A pool submission failure has no worker left to emit finished.
            self._workers.discard(self._worker)
            self._owner = owner
            self._release()
            self._show_failure(error)
            return False

    def stop(self):
        if self._worker is not None:
            self.stop_requested.emit()
            self._worker.request_stop()

    def _worker_finished(self, worker):
        self._workers.discard(worker)
        if not self._workers and self._cleanup_owner is not None:
            _lock.release(self._cleanup_owner)
            self._cleanup_owner = None
        self.worker_finished.emit()

    def _release(self):
        if self._owner is not None:
            if self._workers:
                self._cleanup_owner = self._owner
            else:
                _lock.release(self._owner)
            self._owner = None
            if self._worker is not None:
                self._preview_snapshot = self._worker.preview.poll()
            self._worker = None
            self.running_changed.emit(False)

    def _success(self, outcome):
        self._release()
        self.succeeded.emit(outcome)

    def _failure(self, error):
        self._release()
        self._show_failure(error)

    def _show_failure(self, error):
        if not isinstance(error, PIPELINE_ERRORS) or any(
            error is check_error for check_error in self.check_errors
        ):
            _logger.error(
                "GUI 流水线发生未知错误", exc_info=(type(error), error, error.__traceback__)
            )
            prefix = "流水线发生未知错误"
        else:
            prefix = "流水线运行失败"
        self.failed.emit(f"{prefix}：{str(error) or type(error).__name__}")

    def _stopped(self):
        self._release()
        self.stopped.emit()
