"""事实审稿的模型输出契约与程序验证后的问题。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from tenmin.models import LLMBeat, Script
from tenmin.script.factual_evidence import EvidenceLine


class ReviewIssue(BaseModel):
    model_config = ConfigDict(extra="forbid")

    beat_id: str
    excerpt: str
    field: Literal["narration", "visual"]
    clip_index: int | None = None
    issue_type: Literal[
        "event", "identity", "time_layer", "speculation", "evidence_mismatch", "meta_leak",
    ]
    severity: Literal["major", "minor"]
    verdict: Literal["contradicted", "unsupported", "needs_visual_check"]
    reason: str
    evidence_ids: list[int] = Field(default_factory=list)
    suggestion: str


class ReviewResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issues: list[ReviewIssue]


class BeatPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    beats: list[LLMBeat] = Field(default_factory=list)


class VerifiedIssue(ReviewIssue):
    evidence: list[EvidenceLine]


class ReviewContractError(ValueError):
    """审稿或局部替换无法满足定位、证据或授权契约。"""

    CODES = frozenset({
        "review_schema", "unknown_beat", "invalid_clip_index", "narration_clip_index",
        "excerpt_mismatch", "duplicate_issue", "invalid_evidence",
        "missing_contradiction_evidence", "patch_schema", "unknown_patch_beat",
        "duplicate_patch_beat", "unauthorized_patch", "empty_or_unchanged_patch",
        "collateral_validation_change",
    })

    def __init__(self, code: str, *, index: int | None = None):
        self.code = code if code in self.CODES else "contract_unknown"
        self.index = index if type(index) is int and 1 <= index <= 10000 else None
        super().__init__(self.code)


StopReason = Literal[
    "disabled", "no_repairable_issues", "audit_only", "round_limit", "no_improvement", "failed",
]


class PersistedReviewRound(BaseModel):
    """Complete round summary, without the separately published candidate script."""

    model_config = ConfigDict(extra="forbid", strict=True)

    number: int = Field(ge=1, le=3)
    issues_before: list[VerifiedIssue]
    issues_after: list[VerifiedIssue]
    candidate_warnings: list[str]
    recheck_completed: bool
    accepted: bool
    selection_reason: str
    errors: list[str]


class ReviewRound(PersistedReviewRound):
    candidate: Script | None = None


class ReviewRun(BaseModel):
    schema_version: int = 2
    episode: int
    status: Literal["clean", "issues_remaining", "review_failed", "disabled"]
    provider: str
    model: str
    input_sha256: str
    reviewer_provider: str | None = None
    reviewer_model: str | None = None
    before: Script
    candidate: Script | None = None
    final: Script
    initial_issues: list[VerifiedIssue] = Field(default_factory=list)
    candidate_issues: list[VerifiedIssue] = Field(default_factory=list)
    final_issues: list[VerifiedIssue] = Field(default_factory=list)
    repair_attempted: bool = False
    recheck_completed: bool = False
    candidate_accepted: bool = False
    selection_reason: str
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    candidate_warnings: list[str] = Field(default_factory=list)
    rounds: list[ReviewRound] = Field(default_factory=list)
    stop_reason: StopReason = "disabled"
    accepted_rounds: int = 0


class PersistedReviewReport(BaseModel):
    """Strict complete on-disk report; drafts are deliberately a separate document."""

    model_config = ConfigDict(extra="forbid", strict=True)

    schema_version: int = Field(ge=1, le=3)
    episode: int
    status: Literal["clean", "issues_remaining", "review_failed", "disabled"]
    provider: str
    model: str
    reviewer_provider: str | None = None
    reviewer_model: str | None = None
    input_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    script_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    initial_issues: list[VerifiedIssue]
    candidate_issues: list[VerifiedIssue]
    final_issues: list[VerifiedIssue]
    repair_attempted: bool
    recheck_completed: bool
    candidate_accepted: bool
    selection_reason: str
    errors: list[str]
    warnings: list[str]
    candidate_warnings: list[str]
    rounds: list[PersistedReviewRound] = Field(default_factory=list)
    stop_reason: StopReason | None = None
    accepted_rounds: int = Field(default=0, ge=0, le=3)

    @model_validator(mode="before")
    @classmethod
    def versioned_metadata(cls, data):
        if isinstance(data, dict):
            if type(data.get("schema_version")) is not int:
                raise ValueError("invalid schema version")
            metadata = {"rounds", "stop_reason", "accepted_rounds"}
            reviewer_metadata = {"reviewer_provider", "reviewer_model"}
            if data.get("schema_version") in {1, 2} and reviewer_metadata & data.keys():
                raise ValueError("legacy report cannot contain independent reviewer metadata")
            if data.get("schema_version") == 3 and not all(
                isinstance(data.get(key), str) and data[key].strip() for key in reviewer_metadata
            ):
                raise ValueError("v3 requires complete reviewer identity")
            if data.get("schema_version") == 1 and metadata & data.keys():
                raise ValueError("v1 cannot contain v2 metadata")
            if data.get("schema_version") in {2, 3} and not metadata <= data.keys():
                raise ValueError("v2 requires complete round metadata")
        return data

    @model_validator(mode="after")
    def consistent_state(self):
        if type(self.schema_version) is not int:
            raise ValueError("invalid schema version")
        if self.status in {"clean", "disabled"} and self.final_issues:
            raise ValueError("status contradicts final issues")
        if self.status == "issues_remaining" and not self.final_issues:
            raise ValueError("missing remaining issues")
        if self.candidate_accepted and (not self.repair_attempted or not self.recheck_completed):
            raise ValueError("unconfirmed candidate")
        if self.recheck_completed and not self.repair_attempted:
            raise ValueError("recheck without repair")
        if self.status == "review_failed" and (not self.errors or self.candidate_accepted):
            raise ValueError("invalid failure state")
        if self.status == "disabled" and (
            self.initial_issues or self.candidate_issues or self.repair_attempted or self.errors
        ):
            raise ValueError("invalid disabled state")
        if self.schema_version >= 2:
            self._consistent_rounds()
        return self

    def _consistent_rounds(self) -> None:
        # Share the actual conservative major/strict-improvement policy, not a looser copy.
        from tenmin.script.factual_review import choose_candidate

        if self.stop_reason is None:
            raise ValueError("missing v2 stop reason")
        if len(self.rounds) > 3 or self.repair_attempted != bool(self.rounds):
            raise ValueError("invalid round count")
        if self.accepted_rounds != sum(r.accepted for r in self.rounds):
            raise ValueError("invalid acceptance count")
        best = self.initial_issues
        best_warnings = None
        for number, round_ in enumerate(self.rounds, 1):
            if round_.number != number or round_.issues_before != best:
                raise ValueError("invalid round chain")
            if not any(i.verdict in {"contradicted", "unsupported"} for i in best):
                raise ValueError("repair without repairable issues")
            if round_.errors:
                if round_.accepted or round_.recheck_completed:
                    raise ValueError("failed candidate cannot be confirmed")
            elif not round_.recheck_completed:
                raise ValueError("unfinished round without error")
            if not round_.recheck_completed and round_.issues_after:
                raise ValueError("unconfirmed issues")
            if round_.recheck_completed:
                accepted, reason = choose_candidate(best, round_.issues_after)
                if round_.accepted != accepted or round_.selection_reason != reason:
                    raise ValueError("invalid candidate selection")
            if not round_.accepted and number != len(self.rounds):
                raise ValueError("continued after rejection or failure")
            if round_.accepted:
                best = round_.issues_after
                best_warnings = round_.candidate_warnings
        if self.final_issues != best:
            raise ValueError("final issues do not describe best draft")
        if best_warnings is not None and self.warnings != best_warnings:
            raise ValueError("warnings do not describe best draft")
        if self.rounds:
            last = self.rounds[-1]
            if (
                self.candidate_issues != last.issues_after
                or self.candidate_warnings != last.candidate_warnings
                or self.recheck_completed != last.recheck_completed
                or self.candidate_accepted != last.accepted
                or self.selection_reason != last.selection_reason
                or self.errors != last.errors
            ):
                raise ValueError("last attempt summary mismatch")
        elif self.candidate_issues or self.candidate_warnings or self.recheck_completed:
            raise ValueError("candidate summary without round")
        failed = self.status == "review_failed"
        # 无轮次失败只能发生在初审完成前；成功初审后失败必已有修复轮记录。
        if failed and not self.rounds and self.initial_issues:
            raise ValueError("initial issues without failed repair round")
        if failed != (self.stop_reason == "failed") or bool(self.errors) != failed:
            raise ValueError("failure stop mismatch")
        if self.rounds and bool(self.rounds[-1].errors) != failed:
            raise ValueError("round failure mismatch")
        if (self.status == "disabled") != (self.stop_reason == "disabled"):
            raise ValueError("disabled stop mismatch")
        if self.stop_reason == "disabled" and (self.rounds or self.accepted_rounds):
            raise ValueError("disabled history")
        repairable = any(i.verdict in {"contradicted", "unsupported"} for i in best)
        if self.stop_reason == "no_repairable_issues" and repairable:
            raise ValueError("repairable issues remain")
        if self.stop_reason == "audit_only" and (self.rounds or not repairable):
            raise ValueError("invalid audit-only stop")
        if self.stop_reason == "round_limit" and (
            not self.rounds or not self.rounds[-1].accepted or not repairable
        ):
            raise ValueError("invalid round limit stop")
        if self.stop_reason == "no_improvement" and (
            not self.rounds or self.rounds[-1].accepted or not self.rounds[-1].recheck_completed
        ):
            raise ValueError("invalid no-improvement stop")
        if (self.rounds and not failed and not self.rounds[-1].accepted
                and self.stop_reason != "no_improvement"):
            raise ValueError("rejected round stop mismatch")
