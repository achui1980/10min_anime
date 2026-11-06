"""事实审稿的模型输出契约与程序验证后的问题。"""

import json
import re
from typing import Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from tenmin.character_graph.context import CharacterContext, context_digest
from tenmin.character_graph.models import VerifiedFact, VerifiedRelation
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


class BackgroundClaim(BaseModel):
    """One atomic assertion to compare, never a free-form authority label."""

    model_config = ConfigDict(extra="forbid")
    fact_id: StrictStr
    claimed_value: StrictStr


class GraphReviewIssue(ReviewIssue):
    evidence_ids: list[StrictInt] = Field(default_factory=list)
    graph_fact_ids: list[StrictStr] = Field(default_factory=list)
    background_claim: BackgroundClaim | None = None


class GraphReviewResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    issues: list[GraphReviewIssue]


class BeatPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    beats: list[LLMBeat] = Field(default_factory=list)


class VerifiedIssue(ReviewIssue):
    evidence: list[EvidenceLine]


class GraphVerifiedIssue(GraphReviewIssue):
    evidence: list[EvidenceLine]
    graph_evidence: list[VerifiedFact | VerifiedRelation]
    # Program backfill, excluded from the model's response contract. Retain the
    # whole field so persisted checks can see prefixes and suffixes, not a crop.
    source_narration: StrictStr | None = None

    @field_validator("graph_evidence", mode="before")
    @classmethod
    def parse_graph_evidence(cls, value):
        # A report's before validator receives decoded JSON. Restore JSON-mode
        # tuple parsing without relaxing scalar strictness on source records.
        if isinstance(value, list):
            return [
                (VerifiedFact if "character_id" in fact else VerifiedRelation).model_validate_json(
                    json.dumps(fact, ensure_ascii=False), strict=True,
                ) if isinstance(fact, dict) else fact
                for fact in value
            ]
        return value


type VerifiedReviewIssue = VerifiedIssue | GraphVerifiedIssue


def graph_background_contradiction(
    issue: GraphReviewIssue, context: CharacterContext, *, source_narration: str | None,
) -> bool:
    """Recognize a finite, whole-excerpt identity grammar; everything else needs dialogue.

    Names come only from the prepared display projection, not from model-provided
    actor/speaker labels. This proves an atomic textual conflict, not episode semantics.
    """
    claim = issue.background_claim
    if issue.issue_type != "identity" or issue.field != "narration" or claim is None:
        return False
    fact = next((f for f in context.facts if f.fact_id == claim.fact_id), None)
    if fact is None or claim.fact_id not in issue.graph_fact_ids:
        return False
    # Projection labels are display-only; use them solely to locate the assertion.
    line = next((line for line in context.prompt_block.splitlines()
                 if line.startswith(f"[{fact.fact_id}] ")), "")
    display = line.removeprefix(f"[{fact.fact_id}] ").split("；", 1)[0]
    text = issue.excerpt.strip().rstrip("。！!？?")
    if source_narration is None or not text:
        return False
    occurrences = list(re.finditer(re.escape(text), source_narration))
    if not occurrences:
        return False
    # Without occurrence coordinates in the response, every occurrence must be
    # an entire sentence. Commas, quotes, whitespace and newlines are not proof
    # of assertion boundaries. Reject mixed atomic/fragment occurrences as ambiguous.
    for occurrence in occurrences:
        left = re.split(r"[。！!？?]", source_narration[:occurrence.start()])[-1]
        right = re.split(r"[。！!？?]", source_narration[occurrence.end():])[0]
        if left.strip() or right.strip():
            return False
    if isinstance(fact, VerifiedFact):
        name, sep, _ = display.partition("：")
        if not sep or not name:
            return False
        if fact.predicate == "gender":
            terms = {"男": ("他", "男", "男性", "男生"), "女": ("她", "女", "女性", "女生")}
            if claim.claimed_value not in terms or claim.claimed_value == fact.value:
                return False
            return text in {f"{name}是{term}" for term in terms[claim.claimed_value]}
        if fact.predicate == "role":
            # Roles can coexist. Only explicit negation of the exact sourced role
            # proves a conflict without guessing an exclusivity ontology.
            return (claim.claimed_value == f"非{fact.value}"
                    and text == f"{name}不是{fact.value}")
        return False
    relation_terms = {
        "older_sister_of": "姐姐", "older_brother_of": "哥哥",
        "younger_sister_of": "妹妹", "younger_brother_of": "弟弟",
        "mother_of": "母亲", "father_of": "父亲",
    }
    conflicts = (
        {"older_sister_of", "older_brother_of", "younger_sister_of", "younger_brother_of"},
        {"mother_of", "father_of"},
    )
    if fact.predicate == claim.claimed_value or not any(
        {fact.predicate, claim.claimed_value} <= group for group in conflicts
    ):
        return False
    match = re.fullmatch(r"(.+) " + re.escape(fact.predicate) + r" (.+)", display)
    if match is None or claim.claimed_value not in relation_terms:
        return False
    subject, object_ = match.groups()
    return text == f"{subject}是{object_}的{relation_terms[claim.claimed_value]}"


class ReviewContractError(ValueError):
    """审稿或局部替换无法满足定位、证据或授权契约。"""

    CODES = frozenset({
        "review_schema", "unknown_beat", "invalid_clip_index", "narration_clip_index",
        "excerpt_mismatch", "duplicate_issue", "invalid_evidence",
        "missing_contradiction_evidence", "patch_schema", "unknown_patch_beat",
        "duplicate_patch_beat", "unauthorized_patch", "empty_or_unchanged_patch",
        "collateral_validation_change",
        "invalid_graph_evidence",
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
    issues_before: list[VerifiedReviewIssue]
    issues_after: list[VerifiedReviewIssue]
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
    character_graph_sha256: str | None = None
    character_graph_subject_id: StrictInt | None = None
    character_context: CharacterContext | None = None
    before: Script
    candidate: Script | None = None
    final: Script
    initial_issues: list[VerifiedReviewIssue] = Field(default_factory=list)
    candidate_issues: list[VerifiedReviewIssue] = Field(default_factory=list)
    final_issues: list[VerifiedReviewIssue] = Field(default_factory=list)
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

    schema_version: int = Field(ge=1, le=4)
    episode: int
    status: Literal["clean", "issues_remaining", "review_failed", "disabled"]
    provider: str
    model: str
    reviewer_provider: str | None = None
    reviewer_model: str | None = None
    character_graph_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    character_graph_subject_id: StrictInt | None = None
    character_context: CharacterContext | None = None
    input_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    script_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    drafts_sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    initial_issues: list[VerifiedReviewIssue]
    candidate_issues: list[VerifiedReviewIssue]
    final_issues: list[VerifiedReviewIssue]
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

    @field_validator("character_context", mode="before")
    @classmethod
    def parse_character_context(cls, value):
        if isinstance(value, dict):
            return CharacterContext.model_validate_json(
                json.dumps(value, ensure_ascii=False), strict=True,
            )
        return value

    @model_validator(mode="before")
    @classmethod
    def versioned_metadata(cls, data):
        if isinstance(data, dict):
            if type(data.get("schema_version")) is not int:
                raise ValueError("invalid schema version")
            metadata = {"rounds", "stop_reason", "accepted_rounds"}
            reviewer_metadata = {"reviewer_provider", "reviewer_model"}
            graph_metadata = {
                "character_graph_sha256", "character_graph_subject_id", "character_context",
            }
            if data.get("schema_version") in {1, 2, 3} and (
                graph_metadata | {"drafts_sha256"}
            ) & data.keys():
                raise ValueError("legacy report cannot contain graph metadata")
            if data.get("schema_version") == 4:
                if not data.get("drafts_sha256"):
                    raise ValueError("v4 requires retained drafts identity")
                if not graph_metadata <= data.keys() or not data.get("character_graph_sha256"):
                    raise ValueError("v4 requires graph identity and snapshot")
                identities = [data.get(key) for key in ("reviewer_provider", "reviewer_model")]
                if identities != [None, None] and not all(
                    isinstance(value, str) and value.strip() for value in identities
                ):
                    raise ValueError("incomplete reviewer identity")
            if data.get("schema_version") in {1, 2} and reviewer_metadata & data.keys():
                raise ValueError("legacy report cannot contain independent reviewer metadata")
            if data.get("schema_version") == 3 and not all(
                isinstance(data.get(key), str) and data[key].strip() for key in reviewer_metadata
            ):
                raise ValueError("v3 requires complete reviewer identity")
            if data.get("schema_version") == 1 and metadata & data.keys():
                raise ValueError("v1 cannot contain v2 metadata")
            if data.get("schema_version") in {2, 3, 4} and not metadata <= data.keys():
                raise ValueError("v2 requires complete round metadata")
        return data

    @model_validator(mode="after")
    def consistent_state(self):
        if type(self.schema_version) is not int:
            raise ValueError("invalid schema version")
        collections = [self.initial_issues, self.candidate_issues, self.final_issues]
        collections.extend(issues for round_ in self.rounds
                           for issues in (round_.issues_before, round_.issues_after))
        if self.schema_version == 4:
            context = self.character_context
            if context is None or (
                context.graph_sha256 != self.character_graph_sha256
                or context.subject_id != self.character_graph_subject_id
                or context_digest(context) != self.character_graph_sha256
            ):
                raise ValueError("graph snapshot identity mismatch")
            facts = {fact.fact_id: fact for fact in context.facts}
            if len(facts) != len(context.facts):
                raise ValueError("duplicate graph fact")
            for issues in collections:
                for issue in issues:
                    if not isinstance(issue, GraphVerifiedIssue):
                        raise ValueError("v4 requires graph issue contract")
                    dialogue_ids = issue.evidence_ids
                    if (
                        len(set(dialogue_ids)) != len(dialogue_ids)
                        or any(id_ < 1 for id_ in dialogue_ids)
                        or dialogue_ids != [row.evidence_id for row in issue.evidence]
                    ):
                        raise ValueError("dialogue evidence correspondence mismatch")
                    ids = issue.graph_fact_ids
                    if len(set(ids)) != len(ids) or any(id_ not in facts for id_ in ids):
                        raise ValueError("unknown or duplicate graph fact")
                    if issue.graph_evidence != [facts[id_] for id_ in ids]:
                        raise ValueError("graph evidence mismatch")
                    if issue.verdict == "contradicted" and not issue.evidence and not (
                        graph_background_contradiction(
                            issue, context, source_narration=issue.source_narration,
                        )
                    ):
                        raise ValueError("missing episode contradiction evidence")
        elif any(isinstance(issue, GraphVerifiedIssue)
                 for issues in collections for issue in issues):
            raise ValueError("legacy report cannot contain graph issues")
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

    def bind_scripts(self, final: Script, drafts: dict) -> None:
        """Associate every v4 issue with its actual retained draft, fail closed.

        Report validation alone is structural; only the publisher/loader has the
        final bytes and digest-bound companion document. No model or new semantic
        interpretation is involved here.
        """
        if self.schema_version != 4:
            return
        metadata = {"schema_version", "episode", "input_sha256", "script_sha256",
                    "provider", "model", "character_graph_sha256",
                    "character_graph_subject_id", "character_context"}
        if self.reviewer_provider is not None:
            metadata |= {"reviewer_provider", "reviewer_model"}
        expected = self.model_dump(mode="json", include=metadata)
        if not isinstance(drafts, dict) or set(drafts) != metadata | {
            "before", "candidate", "final", "rounds",
        } or any(drafts[key] != value for key, value in expected.items()):
            raise ValueError("draft metadata mismatch")

        def script(value):
            return Script.model_validate(value) if value is not None else None

        before, candidate, retained_final = (script(drafts[k]) for k in (
            "before", "candidate", "final",
        ))
        if before is None or retained_final != final:
            raise ValueError("final draft mismatch")
        rows = drafts["rounds"]
        if not isinstance(rows, list) or len(rows) != len(self.rounds):
            raise ValueError("draft round coverage mismatch")

        def bind(issues, draft):
            if draft is None:
                if issues:
                    raise ValueError("issues without draft")
                return
            beats = {b.id: b for b in draft.beats}
            if len(beats) != len(draft.beats):
                raise ValueError("ambiguous draft beat")
            for issue in issues:
                beat = beats.get(issue.beat_id)
                if beat is None:
                    raise ValueError("unknown draft beat")
                if issue.field == "narration":
                    if issue.clip_index is not None or issue.source_narration != beat.narration:
                        raise ValueError("draft narration binding mismatch")
                    text = beat.narration
                else:
                    if (issue.source_narration is not None or issue.clip_index is None
                            or not 1 <= issue.clip_index <= len(beat.clips)):
                        raise ValueError("draft visual binding mismatch")
                    text = beat.clips[issue.clip_index - 1].visual
                if not issue.excerpt.strip() or issue.excerpt not in text:
                    raise ValueError("draft excerpt mismatch")
                if issue.verdict == "contradicted" and not issue.evidence and not (
                    graph_background_contradiction(
                        issue, self.character_context, source_narration=text,
                    )
                ):
                    raise ValueError("missing episode contradiction evidence")

        best = before
        bind(self.initial_issues, before)
        last_candidate = None
        for round_, row in zip(self.rounds, rows, strict=True):
            if (not isinstance(row, dict) or set(row) != {"number", "candidate"}
                    or type(row["number"]) is not int or row["number"] != round_.number):
                raise ValueError("draft round identity mismatch")
            bind(round_.issues_before, best)
            last_candidate = script(row["candidate"])
            if round_.recheck_completed and last_candidate is None:
                raise ValueError("recheck without draft")
            bind(round_.issues_after, last_candidate)
            if round_.accepted:
                best = last_candidate
        if candidate != last_candidate or best != final:
            raise ValueError("best/candidate draft mismatch")
        bind(self.candidate_issues, candidate)
        bind(self.final_issues, final)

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
