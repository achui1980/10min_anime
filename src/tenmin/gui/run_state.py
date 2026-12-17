"""Pure projection of observed pipeline events for the desktop workbench."""

import re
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
HISTORY_LIMIT = 200
_RESULT_LABELS = {
    "success": "制作成功", "warnings": "已完成（有警告）",
    "check_incomplete": "检查未成功", "failed": "制作失败", "stopped": "已停止",
}
_GRAPH_OPERATIONS = {
    "list": "正在获取人物列表", "detail": "正在获取人物资料",
    "relations": "正在获取人物关系", "normalize": "正在整理人物图谱",
    "sources": "正在获取人物图谱来源",
}
_GRAPH_EVENT = re.compile(
    r"character_graph subject=(\d+) stage=(\w+)"
    r"(?: character=(None|\d+))? attempt=(\d+/\d+)(?P<extra> code=\S+.*)?"
)


def operation_text(message: str) -> str:
    """Translate only the observed graph event grammar; retain unknown text."""
    match = _GRAPH_EVENT.fullmatch(message)
    if match is None or match[2] not in _GRAPH_OPERATIONS:
        return message
    parts = [_GRAPH_OPERATIONS[match[2]], f"条目 {match[1]}"]
    if match[3] and match[3] != "None":
        parts.append(f"人物 {match[3]}")
    parts.append(f"第 {match[4]} 次尝试")
    if match["extra"]:
        parts.append(match["extra"].lstrip())
    return " · ".join(parts)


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
    current_operation: str = ""
    history: list[str] = field(default_factory=list)

    def begin(self, context: RunContext) -> None:
        self.context = context
        self.stages = {stage: StageState() for stage in context.stages}
        self.phase = "running"
        self.message = ""
        self.cleanup_pending = False
        self.detail_stage = None
        self.current_operation = "等待执行事件"
        self.history = ["开始制作"]

    def _record(self, text: str) -> None:
        self.history.append(text)
        del self.history[:-HISTORY_LIMIT]

    def _event_row(self, stage: str) -> StageState | None:
        if self.phase not in {"running", "stopping"}:
            return None
        return self.stages.get(stage)

    def stage_started(self, stage: str) -> None:
        row = self._event_row(stage)
        if row is not None:
            row.status = "running"
            row.detail = ""
            row.current = row.total = 0
            self.detail_stage = None
            self.current_operation = f"正在{STAGE_LABELS.get(stage, stage)}"
            self._record(f"开始阶段：{STAGE_LABELS.get(stage, stage)}")

    def stage_done(self, stage: str) -> None:
        row = self._event_row(stage)
        if row is not None:
            row.status = "completed"
            self.current_operation = f"完成阶段：{STAGE_LABELS.get(stage, stage)}"
            self._record(self.current_operation)

    def stage_skipped(self, stage: str) -> None:
        row = self._event_row(stage)
        if row is not None:
            row.status = "reused"
            self.current_operation = f"复用阶段：{STAGE_LABELS.get(stage, stage)}"
            self._record(self.current_operation)

    def substep(self, stage: str, current: int, total: int, label: str) -> None:
        row = self._event_row(stage)
        if row is not None and (label or total > 0):
            row.current = current
            row.total = total
            if label:
                row.detail = label
            self.detail_stage = stage
            text = operation_text(row.detail)
            if total > 0:
                # Some producers count starts, not completions (e.g. script rounds).
                text = f"进度 {current}/{total}" + (f" · {text}" if text else "")
            self.current_operation = text
            self._record(text)

    def request_stop(self) -> None:
        if self.phase == "running":
            self.phase = "stopping"
            self.current_operation = "正在停止"
            self._record(self.current_operation)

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
        self.current_operation = _RESULT_LABELS.get(self.phase, self.phase)
        if message:
            self.current_operation += f" · {message}"
        self._record(self.current_operation)
        for warning in warnings:
            self._record(f"警告：{warning}")

    def set_cleanup(self, pending: bool) -> None:
        self.cleanup_pending = pending
