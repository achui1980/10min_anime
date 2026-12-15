"""Pure projection of observed pipeline events for the desktop workbench."""

from dataclasses import dataclass, field
from pathlib import Path

STAGE_LABELS: dict[str, str] = {
    "ingest": "提取对白",
    "translate": "翻译对白",
    "signals": "分析素材",
    "script": "编写解说",
    "docgen": "生成文档",
    "voice": "合成配音",
    "timeline": "编排时间轴",
    "audio": "混合音频",
    "render": "渲染成片",
    "check": "检查成片",
}

_TERMINAL_PHASES = {"success", "warnings", "check_incomplete", "failed", "stopped"}


@dataclass(frozen=True)
class RunContext:
    project_file: Path
    show: str
    episode: int
    stages: tuple[str, ...]


@dataclass
class StageState:
    status: str = "pending"
    current: int = 0
    total: int = 0
    detail: str = ""


@dataclass
class RunState:
    context: RunContext | None = None
    stages: dict[str, StageState] = field(default_factory=dict)
    phase: str = "idle"
    message: str = ""
    cleanup_pending: bool = False
    detail_stage: str | None = None

    def begin(self, context: RunContext) -> None:
        self.context = context
        self.stages = {stage: StageState() for stage in context.stages}
        self.phase = "running"
        self.message = ""
        self.cleanup_pending = False
        self.detail_stage = None

    def _event_row(self, stage: str) -> StageState | None:
        if self.phase not in {"running", "stopping"}:
            return None
        return self.stages.get(stage)

    def stage_started(self, stage: str) -> None:
        row = self._event_row(stage)
        if row is not None:
            row.status = "running"

    def stage_done(self, stage: str) -> None:
        row = self._event_row(stage)
        if row is not None:
            row.status = "completed"

    def stage_skipped(self, stage: str) -> None:
        row = self._event_row(stage)
        if row is not None:
            row.status = "reused"

    def substep(self, stage: str, current: int, total: int, label: str) -> None:
        row = self._event_row(stage)
        if row is not None:
            row.current = current
            row.total = total
            row.detail = label
            if label or total > 0:
                self.detail_stage = stage

    def request_stop(self) -> None:
        if self.phase in {"running", "stopping"}:
            self.phase = "stopping"

    def finish(
        self, *, result: str, message: str = "", warnings: tuple[str, ...] = (),
        check_succeeded: bool = True,
    ) -> None:
        if self.phase in _TERMINAL_PHASES or self.phase == "idle":
            return
        self.phase = result
        self.message = message
        if result in {"failed", "stopped"}:
            for row in self.stages.values():
                if row.status == "running":
                    row.status = result
        elif result == "success":
            if "check" in self.stages and not check_succeeded:
                self.phase = "check_incomplete"
                self.stages["check"].status = "check_incomplete"
            elif warnings:
                self.phase = "warnings"

    def set_cleanup(self, pending: bool) -> None:
        self.cleanup_pending = pending
