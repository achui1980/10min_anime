"""Offline graph-review authority, orchestration and persisted-history contracts."""

import asyncio
import copy
import hashlib
import json

import pytest
from pydantic import ValidationError

from tenmin.character_graph.context import context_digest
from tenmin.character_graph.models import Citation, FactProposal, SourceBundle, validate_graph
from tenmin.config import ProjectConfig, ReviewerConfig
from tenmin.models import Beat, Clip, DialogueLine, DialogueTrack, Script, SignalReport
from tenmin.script import factual_models as models
from tenmin.script.factual_evidence import EvidenceBundle, EvidenceLine
from tenmin.script.factual_review import choose_candidate, review_and_repair, verify_review
from tenmin.script.llm import LLMError, LLMUsage
from tests.character_graph_fakes import sample_context, sample_sources, sister_proposal, source
from tests.fakes import FakeProvider
from tests.test_factual_review import replacement_for


def male_context():
    original = sample_context()
    fact = next(f for f in original.facts if f.predicate == "gender")
    fact = fact.model_copy(update={"fact_id": "cg:male"})
    context = original.model_copy(update={
        "facts": (fact,), "prompt_block": "[cg:male] 梅：性别=男；来源「男」",
    })
    return context.model_copy(update={"graph_sha256": context_digest(context)})


def male_pronoun_script(episode=1):
    return Script(show="测试", mode="single_episode", episodes=[episode], target_seconds=90,
                  beats=[Beat(id=f"B{i + 1}", label="节点", role=role,
                              narration="梅是她。老师在本集说了这句。" * 5,
                              clips=[Clip(episode=episode, start=10 + i * 40,
                                          end=40 + i * 40, visual="人物交谈",
                                          anchor_lines=[i + 7])])
                         for i, role in enumerate(["hook", "act", "act", "climax", "outro"])])


def sample_dialogue_evidence():
    return EvidenceBundle(source="ocr", lines=[EvidenceLine(
        evidence_id=1, idx=7, start=10, end=12, kind="dialogue", suspect=False, text="你好",
    )])


def male_pronoun_response(**updates):
    # Look up at runtime so RED exercises the absent public contract per test.
    return models.GraphReviewResponse(issues=[{
        "beat_id": "B1", "excerpt": "梅是她", "field": "narration", "issue_type": "identity",
        "severity": "major", "verdict": "contradicted", "reason": "男性身份冲突",
        "evidence_ids": [], "graph_fact_ids": ["cg:male"], "suggestion": "用他",
        "background_claim": {"fact_id": "cg:male", "claimed_value": "女"},
        **updates,
    }])


def verified(**updates):
    return verify_review(male_pronoun_response(**updates), male_pronoun_script(),
                         sample_dialogue_evidence(), character_context=male_context())[0]


def test_graph_evidence_never_occupies_dialogue_ids():
    context = male_context()
    response = male_pronoun_response()
    issues = verify_review(response, male_pronoun_script(), sample_dialogue_evidence(),
                           character_context=context)
    assert issues[0].evidence == []
    fact = issues[0].graph_evidence[0]
    assert fact.value == "男" and fact.fact_id == "cg:male"
    assert fact.citations[0].quote == fact.citations[0].source.text == "男"
    assert fact.citations[0].source.owner_id == 133203
    assert response.issues[0].graph_fact_ids == ["cg:male"]
    issues[0].graph_fact_ids.clear()
    assert context == male_context() and response.issues[0].graph_fact_ids == ["cg:male"]


@pytest.mark.parametrize("updates", [
    {"graph_fact_ids": ["cg:unknown"]}, {"graph_fact_ids": ["cg:male", "cg:male"]},
    {"graph_fact_ids": []}, {"issue_type": "event"}, {"issue_type": "time_layer"},
    {"issue_type": "evidence_mismatch"},
    {"excerpt": "老师在本集说了这句", "issue_type": "event"},
    {"field": "visual", "clip_index": 1, "excerpt": "人物交谈"},
])
def test_graph_only_cannot_authorize_unknown_duplicate_or_episode_claims(updates):
    with pytest.raises(models.ReviewContractError):
        verified(**updates)


def test_graph_schema_rejects_dialogue_namespace_and_model_supplied_sources():
    response = male_pronoun_response()
    for update in [{"evidence_ids": ["cg:male"]}, {"graph_fact_ids": [1]},
                   {"graph_evidence": []}, {"invented_quote": "女"}]:
        data = response.model_dump()
        data["issues"][0].update(update)
        with pytest.raises(ValidationError):
            models.GraphReviewResponse.model_validate(data)
    with pytest.raises(models.ReviewContractError):
        verify_review(response, male_pronoun_script(), sample_dialogue_evidence())
    with pytest.raises(ValidationError):
        models.ReviewResponse.model_validate(response.model_dump())


def test_episode_claims_still_use_dialogue_and_visual_verdict_is_not_upgraded():
    event = verified(issue_type="event", evidence_ids=[1])
    assert event.evidence[0].evidence_id == 1 and event.evidence[0].idx == 7
    visual = verified(verdict="needs_visual_check")
    assert visual.verdict == "needs_visual_check" and visual.graph_evidence[0].value == "男"


def teacher_context():
    sources = sample_sources()
    teacher = source(text="老师", pointer="/infobox/role")
    sources = SourceBundle.create(subject_id=sources.subject_id, nodes=sources.nodes,
                                 records=(*sources.records, teacher))
    proposal = sister_proposal()
    proposal = proposal.model_copy(update={"facts": (*proposal.facts, FactProposal(
        character_id=133203, predicate="role", value="老师",
        citations=(Citation(source_id=teacher.id, quote="老师"),),
    ))})
    from tenmin.character_graph.context import project_context

    return project_context(validate_graph(proposal, sources), {"水之江梅": "梅"})


@pytest.mark.parametrize("excerpt", ["老师在本集说了这句", "梅是老师并说了这句", "梅是她并开枪了"])
def test_identity_label_cannot_prove_episode_speaker_or_action(excerpt):
    context = teacher_context()
    fact_id = next(f.fact_id for f in context.facts if f.predicate == "role")
    script = male_pronoun_script()
    script.beats[0].narration = excerpt
    with pytest.raises(models.ReviewContractError, match="missing_contradiction_evidence"):
        verify_review(male_pronoun_response(
            excerpt=excerpt, issue_type="identity", graph_fact_ids=[fact_id],
            background_claim={"fact_id": fact_id, "claimed_value": "学生"},
        ), script, sample_dialogue_evidence(), character_context=context)


@pytest.mark.parametrize("predicate,excerpt,value", [
    ("gender", "梅是她", "女"), ("role", "梅不是老师", "非老师"),
    ("older_sister_of", "水之江松是梅的妹妹", "younger_sister_of"),
])
def test_supported_background_contradictions_require_matching_atomic_claim(
    predicate, excerpt, value,
):
    context = teacher_context()
    fact_id = next(f.fact_id for f in context.facts if f.predicate == predicate)
    script = male_pronoun_script()
    script.beats[0].narration = excerpt
    result = verify_review(male_pronoun_response(
        excerpt=excerpt, graph_fact_ids=[fact_id],
        background_claim={"fact_id": fact_id, "claimed_value": value},
    ), script, sample_dialogue_evidence(), character_context=context)
    assert result[0].evidence == [] and result[0].graph_evidence[0].fact_id == fact_id


def test_graph_only_missing_or_noncontradictory_claim_is_rejected():
    for claim in [None, {"fact_id": "cg:male", "claimed_value": "男"},
                  {"fact_id": "cg:unknown", "claimed_value": "女"}]:
        with pytest.raises(models.ReviewContractError):
            verified(background_claim=claim)


def test_different_roles_are_not_automatically_exclusive():
    context = teacher_context()
    fact_id = next(f.fact_id for f in context.facts if f.predicate == "role")
    script = male_pronoun_script()
    script.beats[0].narration = "梅是学生"
    with pytest.raises(models.ReviewContractError):
        verify_review(male_pronoun_response(
            excerpt="梅是学生", graph_fact_ids=[fact_id],
            background_claim={"fact_id": fact_id, "claimed_value": "学生"},
        ), script, sample_dialogue_evidence(), character_context=context)


def test_graph_major_identity_extends_only_evidence_identity_not_selection_policy():
    before = [verified(), verified(beat_id="B2", severity="minor")]
    same = before[0].model_copy(update={"reason": "另一个理由"})
    assert choose_candidate(before, [same])[0]
    changed = same.model_copy(update={"graph_fact_ids": []})
    accepted, reason = choose_candidate(before, [changed])
    assert not accepted and "新增 major" in reason
    assert not choose_candidate([same], [same])[0]


def test_graph_fact_order_does_not_create_new_major():
    context = teacher_context()
    ids = [f.fact_id for f in context.facts]
    gender_id = next(f.fact_id for f in context.facts if f.predicate == "gender")
    before = verify_review(male_pronoun_response(
        graph_fact_ids=ids, background_claim={"fact_id": gender_id, "claimed_value": "女"},
    ), male_pronoun_script(),
                           sample_dialogue_evidence(), character_context=context)
    after = verify_review(male_pronoun_response(
        graph_fact_ids=list(reversed(ids)), verdict="unsupported",
        background_claim={"fact_id": gender_id, "claimed_value": "女"},
    ),
                          male_pronoun_script(), sample_dialogue_evidence(),
                          character_context=context)
    assert choose_candidate(before, after)[0]


class OfflineProvider(FakeProvider):
    async def complete(self, system, user, schema=None):
        await asyncio.sleep(0)
        self.last_usage = LLMUsage(prompt_tokens=100 + len(self.calls), requests=1)
        if self.responses and isinstance(self.responses[0], BaseException):
            raise self.responses.pop(0)
        return await super().complete(system, user, schema)


async def graph_run(*, mode="accepted", episode=1, independent=False):
    cfg = ProjectConfig(slug="test", show="测试")
    cfg.llm.factual_review_enabled = mode != "disabled"
    cfg.llm.factual_repair_rounds = 2 if mode == "later_failure" else 1
    if independent:
        cfg.llm.factual_reviewer = ReviewerConfig()
    script = male_pronoun_script(episode)
    track = DialogueTrack(episode=episode, source="ocr", duration=300, lines=[
        DialogueLine(idx=i + 7, start=10 + i * 40, end=12 + i * 40, text="你好", raw="你好")
        for i in range(5)
    ])
    initial = male_pronoun_response()
    if mode == "later_failure":
        initial.issues.append(initial.issues[0].model_copy(update={"beat_id": "B2"}))
    patch = models.BeatPatch(beats=[replacement_for(script.beats[0], narration="梅是他。" * 10)])
    reviews = [initial, models.GraphReviewResponse(issues=[])]
    if mode == "rejected":
        reviews[-1] = male_pronoun_response(beat_id="B2")
    if mode == "later_failure":
        reviews[-1] = male_pronoun_response(beat_id="B2")
    responses = [reviews[0], patch, reviews[1]]
    if mode == "later_failure":
        responses.append(LLMError("offline"))
    if mode == "disabled":
        responses = []
    patches = [patch]
    if mode == "later_failure":
        patches.append(LLMError("offline"))
    generator = OfflineProvider(patches if independent and mode != "disabled" else responses)
    reviewer = OfflineProvider(reviews) if independent else None
    usage = []
    run = await review_and_repair(
        cfg, track, SignalReport(episode=episode), generator, script, glossary={},
        stage_warnings=[], usage=usage, reviewer=reviewer, character_context=male_context(),
    )
    return run, generator, reviewer, usage


def persisted(run):
    data = run.model_dump(mode="json", exclude={
        "before": True, "candidate": True, "final": True,
        "rounds": {"__all__": {"candidate"}},
    })
    data["script_sha256"] = hashlib.sha256(run.final.model_dump_json().encode()).hexdigest()
    data["drafts_sha256"] = "0" * 64  # Structural validation; loader helpers bind actual bytes.
    return data


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["accepted", "rejected", "later_failure", "disabled"])
@pytest.mark.parametrize("independent", [False, True])
async def test_graph_history_keeps_snapshot_and_best_draft(mode, independent):
    run, generator, reviewer, usage = await graph_run(mode=mode, independent=independent)
    assert run.schema_version == 4
    assert run.character_graph_sha256 == male_context().graph_sha256
    assert run.character_graph_subject_id == 554779
    assert run.character_context == male_context()
    report = models.PersistedReviewReport.model_validate_json(
        json.dumps(persisted(run)), strict=True,
    )
    assert report.model_dump(mode="json") == persisted(run)
    if mode == "disabled":
        assert run.status == "disabled" and not generator.calls and not usage
        return
    assert run.initial_issues[0].graph_evidence[0].value == "男"
    assert run.rounds[0].issues_before == run.initial_issues
    for call in [*generator.calls, *(reviewer.calls if reviewer else [])]:
        assert male_context().prompt_block in call["user"]
    review_calls = reviewer.calls if reviewer else [generator.calls[0], generator.calls[2]]
    assert all(c["schema"] is models.GraphReviewResponse for c in review_calls)
    assert run.before.beats[0].clips[0].anchor_lines == [7]
    assert run.final.beats[0].clips[0].anchor_lines == [7]
    if mode == "accepted":
        assert run.status == "clean" and run.accepted_rounds == 1
    elif mode == "rejected":
        assert run.final == run.before and run.accepted_rounds == 0
        assert run.candidate_issues[0].graph_fact_ids == ["cg:male"]
    else:
        assert run.status == "review_failed" and run.accepted_rounds == 1
        assert run.final == run.rounds[0].candidate
        assert run.final_issues[0].graph_fact_ids == ["cg:male"]


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", [
    "missing_digest", "digest", "subject", "unknown_fact", "quote", "history", "reviewer_pair",
    "missing_snapshot", "legacy_graph", "legacy_issue",
])
async def test_persisted_graph_contract_rejects_tampered_identity_and_history(damage):
    run, *_ = await graph_run(mode="rejected")
    data = persisted(run)
    if damage == "missing_digest":
        del data["character_graph_sha256"]
    elif damage == "digest":
        data["character_graph_sha256"] = "0" * 64
    elif damage == "subject":
        data["character_graph_subject_id"] = 1
    elif damage == "unknown_fact":
        data["initial_issues"][0]["graph_fact_ids"] = ["cg:unknown"]
    elif damage == "quote":
        data["initial_issues"][0]["graph_evidence"][0]["citations"][0]["quote"] = "女"
    elif damage == "history":
        data["rounds"][0]["issues_before"][0]["graph_fact_ids"] = []
    elif damage == "reviewer_pair":
        data["reviewer_provider"] = "gemini"
    elif damage == "missing_snapshot":
        del data["character_context"]
    elif damage == "legacy_graph":
        data["schema_version"] = 2
    else:
        data["schema_version"] = 2
        for key in ["character_graph_sha256", "character_graph_subject_id", "character_context",
                    "reviewer_provider", "reviewer_model"]:
            data.pop(key, None)
    with pytest.raises(ValidationError):
        models.PersistedReviewReport.model_validate_json(json.dumps(data))


@pytest.mark.asyncio
async def test_graph_input_digest_and_concurrent_episode_usage_are_isolated():
    results = await asyncio.gather(graph_run(episode=1), graph_run(episode=2))
    for ep, (run, _, _, usage) in enumerate(results, 1):
        assert run.episode == ep and run.final.episodes == [ep]
        assert len(usage) == 3 and all(r.ok for r in usage)
        assert [r.prompt_tokens for r in usage] == [100, 101, 102]
        assert run.character_graph_sha256 == male_context().graph_sha256
    assert results[0][0].input_sha256 != results[1][0].input_sha256


@pytest.mark.asyncio
async def test_input_digest_binds_actual_graph_snapshot_with_review_disabled():
    cfg = ProjectConfig(slug="test", show="测试")
    cfg.llm.factual_review_enabled = False
    track = DialogueTrack(episode=1, source="ocr", duration=300, lines=[])

    async def run(context):
        return await review_and_repair(
            cfg, track, SignalReport(episode=1), FakeProvider([]), male_pronoun_script(),
            glossary={}, stage_warnings=[], character_context=context,
        )

    context = male_context()
    changed = context.model_copy(update={"prompt_block": context.prompt_block + "译名变化"})
    changed = changed.model_copy(update={"graph_sha256": context_digest(changed)})
    one, same, other, legacy = [await run(c) for c in [context, context, changed, None]]
    assert one.input_sha256 == same.input_sha256
    assert len({one.input_sha256, other.input_sha256, legacy.input_sha256}) == 3
    assert one.status == other.status == legacy.status == "disabled"


@pytest.mark.asyncio
@pytest.mark.parametrize("error_type", [RuntimeError, ValueError, asyncio.CancelledError])
async def test_graph_unknown_errors_and_cancellation_propagate(error_type):
    cfg = ProjectConfig(slug="test", show="测试")
    with pytest.raises(error_type):
        await review_and_repair(cfg, DialogueTrack(episode=1, source="ocr", duration=300, lines=[]),
                                SignalReport(episode=1), OfflineProvider([error_type()]),
                                male_pronoun_script(), glossary={}, stage_warnings=[],
                                character_context=male_context())


def corrupt_dialogue_citations(data, damage):
    collections = [data["initial_issues"], data["candidate_issues"], data["final_issues"]]
    collections.extend(issues for round_ in data["rounds"]
                       for issues in (round_["issues_before"], round_["issues_after"]))
    for issues in collections:
        for issue in issues:
            if damage == "empty":
                issue["evidence"] = []
            elif damage == "mismatch":
                issue["evidence"][0]["evidence_id"] = 2
            elif damage == "duplicate":
                issue["evidence"] *= 2
                issue["evidence_ids"] *= 2
            elif damage == "extra":
                issue["evidence"].append({**issue["evidence"][0], "evidence_id": 2})
            elif damage == "order":
                issue["evidence_ids"] = [1, 2]
                issue["evidence"] = [{**issue["evidence"][0], "evidence_id": 2},
                                     issue["evidence"][0]]


async def dialogue_report(*, history=False):
    run, *_ = await graph_run(mode="rejected")
    data = persisted(run)
    row = sample_dialogue_evidence().lines[0].model_dump(mode="json")
    collections = [data["initial_issues"], data["candidate_issues"], data["final_issues"],
                   data["rounds"][0]["issues_before"], data["rounds"][0]["issues_after"]]
    for issues in collections:
        for issue in issues:
            issue.update(issue_type="event", evidence_ids=[1], evidence=[copy.deepcopy(row)],
                         background_claim=None)
    if not history:
        data.update(rounds=[], repair_attempted=False, candidate_issues=[], candidate_warnings=[],
                    recheck_completed=False, candidate_accepted=False, accepted_rounds=0,
                    stop_reason="audit_only")
    models.PersistedReviewReport.model_validate_json(json.dumps(data), strict=True)
    return data


@pytest.mark.asyncio
@pytest.mark.parametrize("history", [False, True])
@pytest.mark.parametrize("damage", ["empty", "mismatch", "duplicate", "extra", "order"])
async def test_v4_rejects_dialogue_citation_corruption_even_with_consistent_history(
    history, damage,
):
    data = await dialogue_report(history=history)
    corrupt_dialogue_citations(data, damage)
    with pytest.raises(ValidationError, match="dialogue evidence correspondence"):
        models.PersistedReviewReport.model_validate_json(json.dumps(data), strict=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("location", ["initial", "candidate", "final", "before", "after"])
async def test_v4_checks_citations_in_each_history_collection(location):
    data = await dialogue_report(history=True)
    issues = {
        "initial": data["initial_issues"], "candidate": data["candidate_issues"],
        "final": data["final_issues"], "before": data["rounds"][0]["issues_before"],
        "after": data["rounds"][0]["issues_after"],
    }[location]
    issues[0]["evidence"] = []
    with pytest.raises(ValidationError, match="dialogue evidence correspondence"):
        models.PersistedReviewReport.model_validate_json(json.dumps(data), strict=True)


@pytest.mark.asyncio
async def test_persisted_identity_label_cannot_authorize_speaker_claim():
    run, *_ = await graph_run(mode="rejected")
    data = persisted(run)
    collections = [data["initial_issues"], data["candidate_issues"], data["final_issues"],
                   data["rounds"][0]["issues_before"], data["rounds"][0]["issues_after"]]
    for issues in collections:
        for issue in issues:
            issue["excerpt"] = "梅是她并说了这句"
    with pytest.raises(ValidationError, match="missing episode contradiction evidence"):
        models.PersistedReviewReport.model_validate_json(json.dumps(data), strict=True)
