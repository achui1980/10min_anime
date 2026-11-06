"""Actual-source assertion boundaries for graph-only authority, offline."""

import hashlib
import json

import pytest
from pydantic import ValidationError

from tenmin import pipeline
from tenmin.script.factual_models import PersistedReviewReport, ReviewContractError
from tenmin.script.factual_review import verify_review
from tests.test_character_graph_review import (
    graph_run,
    male_context,
    male_pronoun_response,
    male_pronoun_script,
    persisted,
    sample_dialogue_evidence,
    teacher_context,
)


@pytest.mark.parametrize("narration", [
    "梅是她的老师。", "梅是她说的那个学生。", "梅是她并开枪了。",
    "不是梅是她。", "如果梅是她。", "梅是她，才怪。",
    "梅是她的老师。梅是她。", "梅是她。梅是她说的那个学生。",
])
def test_graph_only_rejects_fragments_in_actual_narration(narration):
    script = male_pronoun_script()
    script.beats[0].narration = narration
    with pytest.raises(ReviewContractError, match="missing_contradiction_evidence"):
        verify_review(male_pronoun_response(), script, sample_dialogue_evidence(),
                      character_context=male_context())


@pytest.mark.parametrize("narration,excerpt", [
    ("梅是她", "梅是她"), ("梅是她。", "梅是她"), ("梅是她。", "梅是她。"),
    ("镜头切换。梅是她！下一幕。", "梅是她"), ("梅是她。梅是她。", "梅是她"),
])
def test_atomic_claim_is_bound_to_program_backfilled_narration(narration, excerpt):
    script = male_pronoun_script()
    script.beats[0].narration = narration
    response = male_pronoun_response(excerpt=excerpt)
    issues = verify_review(response, script, sample_dialogue_evidence(),
                           character_context=male_context())
    assert issues[0].source_narration == narration
    assert "source_narration" not in response.issues[0].model_dump()


def test_model_cannot_supply_its_own_narration_binding():
    data = male_pronoun_response().model_dump()
    data["issues"][0]["source_narration"] = "梅是她。"
    with pytest.raises(ValidationError):
        type(male_pronoun_response()).model_validate(data)


@pytest.mark.parametrize("predicate,excerpt,value,suffix", [
    ("role", "梅不是老师", "非老师", "说的那个人"),
    ("older_sister_of", "水之江松是梅的妹妹", "younger_sister_of", "的老师"),
])
def test_role_and_relation_assertions_also_require_actual_source_boundaries(
    predicate, excerpt, value, suffix,
):
    context = teacher_context()
    fact_id = next(f.fact_id for f in context.facts if f.predicate == predicate)
    response = male_pronoun_response(
        excerpt=excerpt, graph_fact_ids=[fact_id],
        background_claim={"fact_id": fact_id, "claimed_value": value},
    )
    script = male_pronoun_script()
    script.beats[0].narration = excerpt + "。"
    assert verify_review(response, script, sample_dialogue_evidence(),
                         character_context=context)[0].evidence == []
    script.beats[0].narration = excerpt + suffix + "。"
    with pytest.raises(ReviewContractError, match="missing_contradiction_evidence"):
        verify_review(response, script, sample_dialogue_evidence(), character_context=context)


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["missing", "possessive", "relative", "prefix", "mixed"])
async def test_report_and_loader_recheck_source_boundaries_through_matching_history(
    tmp_path, damage,
):
    run, *_ = await graph_run(mode="rejected")
    paths = pipeline.Paths(tmp_path)
    data, _ = write_graph_review(paths, run)
    assert pipeline._load_matching_script_review(paths, 1) == data
    collections = [data["initial_issues"], data["candidate_issues"], data["final_issues"],
                   data["rounds"][0]["issues_before"], data["rounds"][0]["issues_after"]]
    for issues in collections:
        for issue in issues:
            if damage == "missing":
                issue.pop("source_narration", None)
            else:
                issue["source_narration"] = {
                    "possessive": "梅是她的老师。", "relative": "梅是她说的那个学生。",
                    "prefix": "不是梅是她。", "mixed": "梅是她。梅是她的老师。",
                }[damage]
    with pytest.raises(ValidationError, match="missing episode contradiction evidence"):
        PersistedReviewReport.model_validate_json(json.dumps(data), strict=True)
    pipeline._write_json(paths.script_review(1), json.dumps(data))
    assert pipeline._load_matching_script_review(paths, 1) is None


@pytest.mark.parametrize("location", ["initial", "candidate", "round_before", "round_after"])
async def test_history_binding_rejects_stale_valid_atomic_source(tmp_path, location):
    run, *_ = await graph_run(mode="rejected")
    paths = pipeline.Paths(tmp_path)
    data, drafts = write_graph_review(paths, run)
    report = PersistedReviewReport.model_validate_json(json.dumps(data), strict=True)
    report.bind_scripts(run.final, drafts)
    if location in {"initial", "round_before"}:
        drafts["before"]["beats"][0]["narration"] = "梅是她。"
    else:
        drafts["rounds"][0]["candidate"]["beats"][1]["narration"] = "梅是她。"
        drafts["candidate"] = drafts["rounds"][0]["candidate"]
    with pytest.raises(ValueError, match="draft narration binding mismatch"):
        report.bind_scripts(run.final, drafts)


@pytest.mark.asyncio
@pytest.mark.parametrize("location", ["initial", "candidate", "final", "before", "after"])
async def test_each_persisted_history_collection_rechecks_narration_boundaries(location):
    run, *_ = await graph_run(mode="rejected")
    data = persisted(run)
    issues = {
        "initial": data["initial_issues"], "candidate": data["candidate_issues"],
        "final": data["final_issues"], "before": data["rounds"][0]["issues_before"],
        "after": data["rounds"][0]["issues_after"],
    }[location]
    issues[0]["source_narration"] = "梅是她的老师。"
    with pytest.raises(ValidationError, match="missing episode contradiction evidence"):
        PersistedReviewReport.model_validate_json(json.dumps(data), strict=True)


def write_graph_review(paths, run):
    """Use production-shaped separate retained drafts, without calling a model."""
    data = persisted(run)
    drafts = {
        **run.model_dump(mode="json", include={"before", "candidate", "final"}),
        **{k: data[k] for k in (
            "schema_version", "episode", "input_sha256", "script_sha256", "provider", "model",
            "character_graph_sha256", "character_graph_subject_id", "character_context",
        )},
        "rounds": [r.model_dump(mode="json", include={"number", "candidate"}) for r in run.rounds],
    }
    if run.reviewer_provider is not None:
        drafts.update(reviewer_provider=run.reviewer_provider, reviewer_model=run.reviewer_model)
    draft_bytes = json.dumps(drafts, ensure_ascii=False).encode()
    data["drafts_sha256"] = hashlib.sha256(draft_bytes).hexdigest()
    pipeline._write_json(paths.script(1), run.final.model_dump_json())
    pipeline._write_json(paths.script_review_drafts(1), draft_bytes.decode())
    pipeline._write_json(paths.script_review(1), json.dumps(data))
    return data, drafts


@pytest.mark.parametrize("damage", ["possessive", "unknown_beat", "field", "excerpt", "source"])
async def test_loader_binds_v4_issues_to_actual_script_even_with_matching_sha(tmp_path, damage):
    run, *_ = await graph_run(mode="rejected")
    paths = pipeline.Paths(tmp_path)
    data, drafts = write_graph_review(paths, run)
    assert pipeline._load_matching_script_review(paths, 1) == data
    if damage == "possessive":
        run.final.beats[0].narration = "梅是她的老师。"
    elif damage == "unknown_beat":
        run.final.beats[0].id = "unrelated"
    elif damage == "field":
        run.final.beats[0].narration = "没有这个断言。"
        run.final.beats[0].clips[0].visual = "梅是她。"
    elif damage == "excerpt":
        run.final.beats[0].narration = "梅是他。"
    else:
        # Still an atomic assertion; only the full program backfill differs.
        run.final.beats[0].narration = "梅是她。"
    pipeline._write_json(paths.script(1), run.final.model_dump_json())
    data["script_sha256"] = hashlib.sha256(paths.script(1).read_bytes()).hexdigest()
    # Keep both the companion identity and its best/final chain coherent: the
    # failure must come from issue-to-script association, not just draft SHA.
    drafts.update(before=run.final.model_dump(mode="json"),
                  final=run.final.model_dump(mode="json"), script_sha256=data["script_sha256"])
    raw = json.dumps(drafts, ensure_ascii=False)
    pipeline._write_json(paths.script_review_drafts(1), raw)
    data["drafts_sha256"] = hashlib.sha256(raw.encode()).hexdigest()
    pipeline._write_json(paths.script_review(1), json.dumps(data))
    assert pipeline._load_matching_script_review(paths, 1) is None


@pytest.mark.parametrize("mode", ["accepted", "rejected", "later_failure", "disabled"])
async def test_loader_accepts_v4_bound_to_correct_best_and_historical_drafts(tmp_path, mode):
    run, *_ = await graph_run(mode=mode)
    paths = pipeline.Paths(tmp_path)
    data, _ = write_graph_review(paths, run)
    assert pipeline._load_matching_script_review(paths, 1) == data


@pytest.mark.parametrize("damage", ["before", "round_candidate", "candidate", "final",
                                        "missing", "digest", "metadata", "number"])
async def test_v4_history_requires_actual_retained_draft_binding(tmp_path, damage):
    run, *_ = await graph_run(mode="rejected")
    paths = pipeline.Paths(tmp_path)
    data, drafts = write_graph_review(paths, run)
    assert pipeline._load_matching_script_review(paths, 1) == data
    if damage in {"before", "candidate", "final"}:
        target = drafts[damage]
        target["beats"][0 if damage != "candidate" else 1]["narration"] = "梅是她的老师。"
    elif damage == "round_candidate":
        drafts["rounds"][0]["candidate"]["beats"][1]["narration"] = "梅是她的老师。"
    elif damage == "metadata":
        drafts["episode"] = 99
    elif damage == "number":
        drafts["rounds"][0]["number"] = 2
    elif damage == "missing":
        paths.script_review_drafts(1).unlink()
        assert pipeline._load_matching_script_review(paths, 1) is None
        return
    raw = json.dumps(drafts, ensure_ascii=False)
    pipeline._write_json(paths.script_review_drafts(1), raw)
    if damage != "digest":
        data["drafts_sha256"] = hashlib.sha256(raw.encode()).hexdigest()
    else:
        data["drafts_sha256"] = "0" * 64
    pipeline._write_json(paths.script_review(1), json.dumps(data))
    assert pipeline._load_matching_script_review(paths, 1) is None
