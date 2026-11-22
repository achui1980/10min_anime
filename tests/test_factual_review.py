import asyncio
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from tenmin.config import ProjectConfig
from tenmin.models import (
    Beat,
    Clip,
    DialogueLine,
    DialogueTrack,
    Hold,
    LLMBeat,
    LLMScript,
    Script,
    SignalReport,
)
from tenmin.script import factual_review
from tenmin.script.factual_evidence import EvidenceBundle, EvidenceLine
from tenmin.script.factual_models import (
    BeatPatch,
    ReviewContractError,
    ReviewIssue,
    ReviewResponse,
    VerifiedIssue,
)
from tenmin.script.factual_review import apply_patch, choose_candidate, verify_review
from tenmin.script.llm import LLMUsage
from tenmin.script.single import generate_script, to_llm_script
from tests.fakes import FakeProvider, FakeReporter


@pytest.fixture
def script():
    return Script(
        show="测试", mode="single_episode", episodes=[1], target_seconds=240,
        beats=[
            Beat(
                id=f"B{i + 1}", label=f"节点{i + 1}", role=role,
                narration="测试旁白" * 20,
                clips=[Clip(episode=1, start=10 + 40 * i, end=40 + 40 * i,
                            visual="人物交谈", anchor_lines=[7])],
            )
            for i, role in enumerate(["hook", "act", "act", "climax", "outro"])
        ],
    )


@pytest.fixture
def evidence():
    # 位置 ID 有空洞、旧 idx 重复；不能拿任意一种当列表下标或旧锚点。
    return EvidenceBundle(source="ocr", lines=[
        EvidenceLine(evidence_id=1, idx=7, start=10, end=12, kind="dialogue",
                     suspect=False, text="当时还在读国中"),
        EvidenceLine(evidence_id=3, idx=7, start=12, end=14, kind="screen_text",
                     suspect=True, text="大学三年级 20岁", truncated=True),
    ])


def issue(**updates):
    return ReviewIssue.model_validate({
        "beat_id": "B1", "excerpt": "测试旁白", "field": "narration",
        "issue_type": "event", "severity": "major", "verdict": "contradicted",
        "reason": "与对白冲突", "evidence_ids": [1], "suggestion": "按证据改写",
        **updates,
    })


def replacement_for(beat, **updates):
    data = beat.model_dump(exclude={"audio", "est_seconds"})
    data["clips"] = [clip.model_dump(exclude={"is_silent_highlight"}) for clip in beat.clips]
    return LLMBeat.model_validate({**data, **beat.audio.model_dump(), **updates})


def test_local_patch_preserves_events(script, evidence):
    from tenmin.models import ScriptEvent
    from tenmin.script import events

    script.events = [ScriptEvent(id="e1", episode=1, summary="对白揭示", reasons=["plot"],
        priority="must", priority_reason="剧情", understanding_start=10, understanding_end=12,
        evidence_lines=[1], context_note="", visual_pending=[], beat_ids=["B1", "B2"],
        omission_reason="")]
    verified = verify_review(ReviewResponse(issues=[issue()]), script, evidence)
    before = script.model_dump_json()
    patched = apply_patch(script, BeatPatch(beats=[replacement_for(
        script.beats[0], narration="根据证据修改",
    )]), verified)
    assert patched.events == script.events
    assert patched.beats[1:] == script.beats[1:]
    assert script.model_dump_json() == before
    changed = events.changed_beat_ids(script, patched)
    assert changed == frozenset({"B1"})
    diagnostics = events.check_events(patched, events.EventContext(None, 300, changed))
    rechecks = [d for d in diagnostics if d.code == "repair_recheck"]
    assert len(rechecks) == 1 and "B1" in rechecks[0].message and "B2" not in rechecks[0].message


def test_verify_backfills_only_bundle_evidence_in_requested_order(script, evidence):
    response = ReviewResponse(issues=[issue(excerpt=" \n测试旁白\t", evidence_ids=[3, 1])])
    before_response = response.model_dump_json()
    before_bundle = evidence.model_dump_json()
    verified = verify_review(response, script, evidence)
    assert len(verified) == 1
    assert verified[0].excerpt == "测试旁白"
    assert [row.model_dump() for row in verified[0].evidence] == [
        {"evidence_id": 3, "idx": 7, "start": 12.0, "end": 14.0,
         "kind": "screen_text", "suspect": True, "text": "大学三年级 20岁",
         "truncated": True},
        {"evidence_id": 1, "idx": 7, "start": 10.0, "end": 12.0,
         "kind": "dialogue", "suspect": False, "text": "当时还在读国中",
         "truncated": False},
    ]
    verified[0].evidence[0].text = "修改结果不能污染素材"
    verified[0].evidence_ids.clear()
    assert response.model_dump_json() == before_response
    assert evidence.model_dump_json() == before_bundle


@pytest.mark.parametrize("verdict", ["unsupported", "needs_visual_check"])
def test_verify_allows_no_evidence_without_claiming_contradiction(script, evidence, verdict):
    verified = verify_review(ReviewResponse(issues=[issue(
        verdict=verdict, evidence_ids=[],
    )]), script, evidence)
    assert verified[0].verdict == verdict
    assert verified[0].evidence == []


def test_verify_visual_uses_one_based_clip_index_and_only_that_field(script, evidence):
    script.beats[0].clips.append(Clip(episode=1, start=50, end=60, visual="大学校园"))
    verified = verify_review(ReviewResponse(issues=[issue(
        field="visual", clip_index=2, excerpt="校园",
    )]), script, evidence)
    assert verified[0].clip_index == 2
    assert verified[0].excerpt == "校园"


@pytest.mark.parametrize("updates", [
    {"beat_id": "unknown"},
    {"excerpt": "测试旁白改字"},
    {"excerpt": "测试 旁白"},
    {"excerpt": " \n\t"},
    {"excerpt": "人物交谈"},
    {"clip_index": 1},
    {"field": "visual", "clip_index": None, "excerpt": "人物"},
    {"field": "visual", "clip_index": 0, "excerpt": "人物"},
    {"field": "visual", "clip_index": -1, "excerpt": "人物"},
    {"field": "visual", "clip_index": 2, "excerpt": "人物"},
    {"field": "visual", "clip_index": 1, "excerpt": "测试旁白"},
    {"evidence_ids": [1, 1]},
    {"evidence_ids": [2]},
    {"evidence_ids": [7]},
    {"evidence_ids": [0]},
    {"evidence_ids": [-1]},
    {"evidence_ids": []},
    {"verdict": "unsupported", "evidence_ids": [99]},
    {"verdict": "needs_visual_check", "evidence_ids": [3, 3]},
])
def test_verify_rejects_entire_round_on_invalid_issue(script, evidence, updates):
    # 前面已有好问题也不能把坏问题悄悄滤掉、返回部分成功。
    response = ReviewResponse(issues=[issue(beat_id="B2"), issue(**updates)])
    with pytest.raises(ReviewContractError):
        verify_review(response, script, evidence)


def test_verify_rejects_duplicate_issues_after_trimming_excerpt(script, evidence):
    response = ReviewResponse(issues=[issue(), issue(
        excerpt=" 测试旁白 ", reason="换个理由", severity="minor", evidence_ids=[3],
    )])
    with pytest.raises(ReviewContractError):
        verify_review(response, script, evidence)


def test_verify_duplicate_key_distinguishes_field_type_verdict_and_clip(script, evidence):
    script.beats[0].clips.append(script.beats[0].clips[0].model_copy(deep=True))
    response = ReviewResponse(issues=[
        issue(), issue(issue_type="identity"), issue(verdict="unsupported"),
        issue(field="visual", clip_index=1, excerpt="人物"),
        issue(field="visual", clip_index=2, excerpt="人物"),
    ])
    assert len(verify_review(response, script, evidence)) == 5
    assert verify_review(ReviewResponse(issues=[]), script, evidence) == []


@pytest.mark.parametrize("model, data", [
    (ReviewIssue, issue().model_dump()),
    (ReviewResponse, {}),
    (BeatPatch, {}),
    (VerifiedIssue, {**issue().model_dump(), "evidence": []}),
])
def test_models_reject_unknown_fields_and_model_supplied_quotes(model, data):
    with pytest.raises(ValidationError, match="extra_forbidden"):
        model.model_validate({**data, "invented_quote": "模型伪造引文"})
    if model is ReviewIssue:
        with pytest.raises(ValidationError, match="extra_forbidden"):
            model.model_validate({**data, "evidence": []})


@pytest.mark.parametrize("verdict", ["contradicted", "unsupported"])
def test_patch_replaces_only_authorized_beat_on_deep_copy(script, evidence, verdict):
    script.est_total_seconds = 245
    script.beats[0].est_seconds = 48
    script.beats[0].clips[0].is_silent_highlight = True
    verified = verify_review(ReviewResponse(issues=[issue(verdict=verdict)]), script, evidence)
    replacement = replacement_for(script.beats[0], narration="根据证据修复后的旁白")
    before = script.model_dump_json()
    patch_before = replacement.model_dump_json()
    result = apply_patch(script, BeatPatch(beats=[replacement]), verified)
    assert script.model_dump_json() == before
    assert [b.id for b in result.beats] == [b.id for b in script.beats]
    assert result.beats[0].narration == replacement.narration
    assert result.beats[1:] == script.beats[1:]
    assert result.model_dump(exclude={"beats"}) == script.model_dump(exclude={"beats"})
    assert result.beats[0].est_seconds == 0
    assert result.beats[0].clips[0].is_silent_highlight is False
    result.beats[0].clips[0].anchor_lines.append(99)
    result.beats[1].clips[0].visual = "不能污染未替换的原节点"
    result.episodes.append(2)
    assert script.model_dump_json() == before
    assert replacement.model_dump_json() == patch_before


def test_patch_maps_full_flat_audio_and_clip_fields(script, evidence):
    verified = verify_review(ReviewResponse(issues=[issue()]), script, evidence)
    replacement = replacement_for(
        script.beats[0], narration="改写", label="修复标签", role="act", original_audio="full",
        clips=[{"episode": 1, "start": 20, "end": 35, "visual": "大学校园",
                "anchor_lines": [7, 8]}],
        holds=[{"at": 1, "duration": 2, "quote": "当时还在读国中", "note": "原声"}],
        sfx=[{"at": 0, "cue": "comedy", "note": "转折"}],
    )
    result = apply_patch(script, BeatPatch(beats=[replacement]), verified)
    beat = result.beats[0]
    assert (beat.label, beat.role, beat.narration) == ("修复标签", "act", "改写")
    assert beat.audio.model_dump() == {
        "original_audio": "full",
        "holds": [{"at": 1.0, "duration": 2.0, "quote": "当时还在读国中", "note": "原声"}],
        "sfx": [{"at": 0.0, "cue": "comedy", "note": "转折"}],
    }
    assert beat.clips[0].model_dump() == {
        "episode": 1, "start": 20.0, "end": 35.0, "visual": "大学校园",
        "anchor_lines": [7, 8], "is_silent_highlight": False,
    }


@pytest.mark.parametrize("case", [
    "empty", "unchanged", "duplicate", "unknown", "unauthorized", "visual_only", "none",
])
def test_patch_rejects_invalid_or_unauthorized_replacements(script, evidence, case):
    verified = verify_review(ReviewResponse(issues=[issue()]), script, evidence)
    replacement = replacement_for(script.beats[0], narration="修复旁白")
    replacements = [replacement]
    if case == "empty":
        replacements = []
    elif case == "unchanged":
        script.beats[0].est_seconds = 999
        replacements = [replacement_for(script.beats[0])]
    elif case == "duplicate":
        replacements.append(replacement.model_copy(deep=True))
    elif case == "unknown":
        replacement.id = "unknown"
    elif case == "unauthorized":
        replacement.id = "B2"
    elif case == "visual_only":
        verified = verify_review(ReviewResponse(issues=[issue(
            verdict="needs_visual_check", field="visual", clip_index=1, excerpt="人物",
        )]), script, evidence)
    elif case == "none":
        verified = []
    before = script.model_dump_json()
    with pytest.raises(ReviewContractError):
        apply_patch(script, BeatPatch(beats=replacements), verified)
    assert script.model_dump_json() == before


def test_patch_is_atomic_when_later_replacement_is_unauthorized(script, evidence):
    verified = verify_review(ReviewResponse(issues=[issue()]), script, evidence)
    before = script.model_dump_json()
    with pytest.raises(ReviewContractError):
        apply_patch(script, BeatPatch(beats=[
            replacement_for(script.beats[0], narration="有效修改"),
            replacement_for(script.beats[1], narration="越权修改"),
        ]), verified)
    assert script.model_dump_json() == before


def test_patch_order_does_not_reorder_script_and_visual_check_does_not_block_same_beat(
    script, evidence,
):
    verified = verify_review(ReviewResponse(issues=[
        issue(), issue(beat_id="B3", verdict="unsupported"),
        issue(verdict="needs_visual_check", field="visual", clip_index=1, excerpt="人物"),
    ]), script, evidence)
    result = apply_patch(script, BeatPatch(beats=[
        replacement_for(script.beats[2], narration="第三节点修复"),
        replacement_for(script.beats[0], narration="第一节点修复"),
    ]), verified)
    assert [beat.id for beat in result.beats] == ["B1", "B2", "B3", "B4", "B5"]
    assert [beat.narration for beat in result.beats] == [
        "第一节点修复", "测试旁白" * 20, "第三节点修复", "测试旁白" * 20, "测试旁白" * 20,
    ]


def verified_issue(**updates):
    return VerifiedIssue(**issue(**updates).model_dump(), evidence=[])


@pytest.mark.parametrize("before, after, accepted", [
    ([verified_issue()], [], True),
    ([verified_issue()], [verified_issue()], False),
    ([], [], False),
    ([], [verified_issue()], False),
    # major 总数优先于 contradicted 数和任意多个 minor。
    ([verified_issue(), verified_issue(beat_id="B2", verdict="unsupported")],
     [verified_issue(), *[verified_issue(beat_id=f"M{i}", severity="minor")
                         for i in range(5)]], True),
    ([verified_issue()], [verified_issue(severity="minor")], True),
    # major 总数相同，contradicted 减少才是改善。
    ([verified_issue()], [verified_issue(verdict="unsupported")], True),
    ([verified_issue(verdict="unsupported")], [verified_issue()], False),
    # 前两项不变才比较 minor；minor 不区分 contradicted/unsupported。
    ([verified_issue(), verified_issue(beat_id="B2", severity="minor")],
     [verified_issue()], True),
    ([verified_issue()],
     [verified_issue(), verified_issue(beat_id="B2", severity="minor")], False),
    ([verified_issue(severity="minor")],
     [verified_issue(severity="minor", verdict="unsupported")], False),
    ([verified_issue(severity="minor")], [], True),
    # 严重问题减少也不能换进一个新 major。
    ([verified_issue(), verified_issue(beat_id="B2")],
     [verified_issue(beat_id="B3")], False),
    # minor 升为 major 也是新增，不能用 major 净减少掩盖。
    ([verified_issue(), verified_issue(beat_id="B2"),
      verified_issue(beat_id="B3", severity="minor")],
     [verified_issue(beat_id="B3")], False),
])
def test_choose_requires_strict_lexicographic_improvement_without_new_major(
    before, after, accepted,
):
    before_json = [row.model_dump_json() for row in before]
    after_json = [row.model_dump_json() for row in after]
    decision, reason = choose_candidate(before, after)
    assert decision is accepted
    assert isinstance(reason, str) and reason.strip()
    assert [row.model_dump_json() for row in before] == before_json
    assert [row.model_dump_json() for row in after] == after_json


@pytest.mark.parametrize("updates", [
    {"beat_id": "B2"},
    {"field": "visual", "clip_index": 1},
    {"clip_index": 2},
    {"excerpt": "不同陈述"},
    {"issue_type": "identity"},
    {"evidence_ids": [3]},
])
def test_new_major_identity_is_conservative_for_every_matching_dimension(updates):
    before = [verified_issue(), verified_issue(beat_id="B5")]
    # 减掉旧问题，但保留问题的陈述、节点或依据变化不能被净计数掩盖。
    after = [verified_issue(**updates)]
    accepted, reason = choose_candidate(before, after)
    assert accepted is False
    assert "新增" in reason and "major" in reason


def test_major_identity_ignores_reason_suggestion_whitespace_and_evidence_order():
    before = [verified_issue(excerpt="测试 \n旁白", evidence_ids=[3, 1]),
              verified_issue(beat_id="B2", severity="minor")]
    rewritten = verified_issue(
        excerpt=" 测试\t旁白 ", evidence_ids=[1, 3], reason="重新解释",
        suggestion="新的建议",
    )
    # 单改理由、建议、格式不算改善，也不算新增 major。
    assert choose_candidate(before[:1], [rewritten])[0] is False
    assert choose_candidate(before, [rewritten])[0] is True


@pytest.mark.parametrize("visual_before, visual_after", [(0, 3), (3, 0), (1, 1)])
@pytest.mark.parametrize("repair_improves", [False, True])
def test_visual_check_count_cannot_win_and_new_visual_majors_block(
    visual_before, visual_after, repair_improves,
):
    before = [verified_issue(), *[
        verified_issue(beat_id=f"V{i}", verdict="needs_visual_check")
        for i in range(visual_before)
    ]]
    after = [verified_issue(beat_id=f"NEW{i}", verdict="needs_visual_check")
             for i in range(visual_after)]
    if not repair_improves:
        after.append(verified_issue())
    assert choose_candidate(before, after)[0] is (repair_improves and visual_after == 0)


def test_visual_major_becoming_repairable_is_new_even_if_other_majors_disappear():
    before = [verified_issue(), verified_issue(beat_id="B2"),
              verified_issue(beat_id="B3", verdict="needs_visual_check")]
    assert choose_candidate(before, [verified_issue(beat_id="B3")])[0] is False


def test_existing_visual_major_can_remain_but_cannot_supply_selection_gain():
    visual = verified_issue(beat_id="V1", verdict="needs_visual_check")
    assert choose_candidate([verified_issue(), visual], [visual])[0] is True
    assert choose_candidate([verified_issue(), visual], [verified_issue()])[0] is False
    assert choose_candidate([verified_issue()], [verified_issue(
        beat_id="V1", verdict="needs_visual_check", severity="minor",
    )])[0] is True


def test_explicit_review_result_is_required():
    with pytest.raises(ValidationError):
        ReviewResponse.model_validate_json("{}")
    assert "issues" in ReviewResponse.model_json_schema()["required"]


def test_legacy_review_contract_has_no_graph_fields(script, evidence):
    response = ReviewResponse(issues=[issue()])
    verified = verify_review(response, script, evidence)
    assert "graph_fact_ids" not in ReviewResponse.model_json_schema()["$defs"]["ReviewIssue"][
        "properties"
    ]
    assert not {"graph_fact_ids", "graph_evidence"} & verified[0].model_dump().keys()


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [0, 2])
async def test_missing_result_never_cleans_or_adopts(materials, script, stage):
    responses = [ReviewResponse(issues=[issue()]), BeatPatch(beats=[
        replacement_for(script.beats[0], narration="修复旁白" * 20),
    ])][:stage]
    responses.append(ReviewResponse.model_construct())
    run = await run_review(materials, script, FakeProvider(responses))
    assert run.status == "review_failed"
    assert run.final == script and not run.candidate_accepted
    assert not run.recheck_completed
    assert "review_schema" in run.errors[0]


@pytest.mark.parametrize("updates, code", [
    ({"beat_id": "SECRET bearer unknown"}, "unknown_beat"),
    ({"excerpt": "SECRET bearer missing"}, "excerpt_mismatch"),
    ({"field": "visual", "clip_index": 99}, "invalid_clip_index"),
    ({"clip_index": 1}, "narration_clip_index"),
    ({"evidence_ids": [999]}, "invalid_evidence"),
    ({"evidence_ids": []}, "missing_contradiction_evidence"),
])
@pytest.mark.asyncio
async def test_controlled_contract_codes_without_returned_text(materials, script, updates, code):
    run = await run_review(materials, script, FakeProvider([
        ReviewResponse(issues=[issue(**updates)]),
    ]))
    assert run.status == "review_failed" and run.final == script
    assert code in run.errors[0]
    assert "SECRET" not in run.model_dump_json()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", json.loads(
    (Path(__file__).parent / "fixtures/factual_contracts.json").read_text(encoding="utf-8"),
), ids=lambda case: case["case"])
async def test_grounded_editorial_contract_fixtures(materials, script, case):
    # Hand-labelled editorial fixtures exercise delivery/repair policy, not model accuracy.
    _cfg, track, _signals = materials
    script.beats[0].narration = case["narration"]
    track.lines[0].text = case["evidence"]
    track.lines[0].suspect = case["suspect"]
    responses = [ReviewResponse.model_validate(case["response"])]
    if "repair" in case:
        responses.extend([BeatPatch(beats=[replacement_for(
            script.beats[0], narration=case["repair"],
        )]), ReviewResponse(issues=[])])
    provider = FakeProvider(responses)
    run = await run_review(materials, script, provider)
    if "repair" in case:
        assert run.candidate_accepted and run.final.beats[0].narration == case["repair"]
        assert run.initial_issues[0].evidence[0].text == case["evidence"]
    else:
        assert not run.repair_attempted and run.final == script
        assert len(provider.calls) == 1
        if case["case"].startswith("visual"):
            assert run.final_issues[0].verdict == "needs_visual_check"
        else:
            assert run.status == "clean"


@pytest.mark.parametrize("case, code", [
    ("duplicate_issue", "duplicate_issue"),
    ("patch_unknown", "unknown_patch_beat"),
    ("patch_duplicate", "duplicate_patch_beat"),
    ("patch_unauthorized", "unauthorized_patch"),
    ("patch_empty", "empty_or_unchanged_patch"),
])
def test_remaining_local_contract_codes(script, evidence, case, code):
    verified = verify_review(ReviewResponse(issues=[issue()]), script, evidence)
    patch = replacement_for(script.beats[0], narration="修复旁白")
    with pytest.raises(ReviewContractError) as caught:
        if case == "duplicate_issue":
            verify_review(ReviewResponse(issues=[issue(), issue()]), script, evidence)
        else:
            if case == "patch_unknown":
                patch.id = "SECRET untrusted"
            elif case == "patch_unauthorized":
                patch.id = "B2"
            replacements = [] if case == "patch_empty" else [patch]
            if case == "patch_duplicate":
                replacements.append(patch)
            apply_patch(script, BeatPatch(beats=replacements), verified)
    assert caught.value.code == code
    assert "SECRET" not in str(caught.value)


@pytest.mark.parametrize("case", json.loads(
    (Path(__file__).parent / "fixtures/factual_returned_contracts.json").read_text(
        encoding="utf-8",
    ),
), ids=lambda case: case["case"])
def test_sanitized_live_returned_contracts_and_exact_guard(script, case):
    # Actual returned excerpts, reduced to their local boundary inputs. No model accuracy claim.
    script.beats[0].id = case["issue"]["beat_id"]
    script.beats[0].narration = case["current_narration"]
    bundle = EvidenceBundle(source="ocr", lines=[EvidenceLine(
        evidence_id=row_id, idx=900, start=10, end=12, kind="dialogue",
        suspect=False, text="fixture context omitted; only ID membership is exercised",
    ) for row_id in case["issue"]["evidence_ids"]])
    response = ReviewResponse(issues=[case["issue"]])
    assert len(verify_review(response, script, bundle)) == 1
    # A previous-version excerpt must never authorize repair of a different current sentence.
    script.beats[0].narration = "已改写的当前稿，不含旧陈述。"
    with pytest.raises(ReviewContractError) as caught:
        verify_review(response, script, bundle)
    assert caught.value.code == "excerpt_mismatch"


@pytest.fixture
def materials(script):
    # 每条锚点都与各自 clip 对齐；不借用其他番的素材或 OP/ED。
    track = DialogueTrack(episode=1, source="ocr", duration=300, lines=[
        DialogueLine(idx=i + 7, start=10 + 40 * i, end=12 + 40 * i,
                     text=f"对白{i}：当时还在读国中", raw="原始对白")
        for i in range(5)
    ])
    for i, beat in enumerate(script.beats):
        beat.clips[0].anchor_lines = [i + 7]
    return ProjectConfig(slug="test", show="测试"), track, SignalReport(episode=1)


async def run_review(materials, script, provider, **kwargs):
    cfg, track, signals = materials
    return await factual_review.review_and_repair(
        cfg, track, signals, provider, script, glossary={"名前": "名字"},
        stage_warnings=["当前稿警告"], **kwargs,
    )


@pytest.mark.asyncio
async def test_orchestration_clean_calls_once_and_copies_input(materials, script):
    provider = FakeProvider([ReviewResponse(issues=[])])
    steps = []
    run = await run_review(materials, script, provider, on_step=steps.append)
    assert len(provider.calls) == 1
    assert provider.calls[0]["schema"] is ReviewResponse
    assert run.status == "clean" and run.final == script and run.before == script
    assert run.final is not script and run.before is not script
    assert run.warnings == ["当前稿警告"]
    assert not run.repair_attempted and not run.recheck_completed
    assert steps == ["factual_review"]


@pytest.mark.asyncio
async def test_orchestration_repairs_rechecks_real_validated_candidate(materials, script):
    replacement = replacement_for(script.beats[0], narration="根据证据修复" * 15)
    provider = FakeProvider([
        ReviewResponse(issues=[issue()]), BeatPatch(beats=[replacement]), ReviewResponse(issues=[]),
    ])
    original = script.model_dump_json()
    steps, usage = [], []
    run = await run_review(materials, script, provider, usage=usage, on_step=steps.append)
    assert [call["schema"] for call in provider.calls] == [
        ReviewResponse, BeatPatch, ReviewResponse,
    ]
    assert steps == ["factual_review", "factual_repair", "factual_recheck"]
    assert run.status == "clean" and run.candidate_accepted and run.recheck_completed
    assert run.repair_attempted and run.candidate == run.final
    assert run.final.beats[0].narration == replacement.narration
    assert run.final.beats[0].est_seconds == pytest.approx(20)
    assert run.final.est_total_seconds == pytest.approx(20 + 4 * 80 / 4.5)
    for actual, old in zip(run.final.beats[1:], script.beats[1:], strict=True):
        assert actual.model_dump(exclude={"est_seconds"}) == old.model_dump(exclude={"est_seconds"})
    assert script.model_dump_json() == original
    assert [record.round for record in usage] == steps
    assert all(record.ok for record in usage)
    assert run.warnings == run.candidate_warnings
    assert "当前稿警告" not in run.warnings


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["disabled", "audit_only", "visual_only", "empty"])
async def test_orchestration_call_budget_without_repair(materials, script, mode):
    cfg = materials[0]
    cfg.llm.factual_review_enabled = mode != "disabled"
    cfg.llm.factual_repair_rounds = 0 if mode == "audit_only" else 1
    issues = [] if mode == "empty" else [issue(
        verdict="needs_visual_check" if mode == "visual_only" else "contradicted",
    )]
    provider = FakeProvider([] if mode == "disabled" else [ReviewResponse(issues=issues)])
    run = await run_review(materials, script, provider)
    assert len(provider.calls) == (0 if mode == "disabled" else 1)
    assert run.status == ("disabled" if mode == "disabled" else
                          "clean" if mode == "empty" else "issues_remaining")
    assert run.final == script and not run.repair_attempted
    assert run.final_issues == run.initial_issues


@pytest.mark.asyncio
async def test_orchestration_worse_recheck_restores_original_warnings(materials, script):
    provider = FakeProvider([
        ReviewResponse(issues=[issue()]),
        BeatPatch(beats=[replacement_for(script.beats[0], narration="根据证据" * 20)]),
        ReviewResponse(issues=[issue(beat_id="B2")]),
    ])
    run = await run_review(materials, script, provider)
    assert run.status == "issues_remaining" and not run.candidate_accepted
    assert run.recheck_completed and run.candidate is not None
    assert run.final == script and run.warnings == ["当前稿警告"]
    assert run.final_issues == run.initial_issues
    assert run.candidate_issues[0].beat_id == "B2"
    assert run.candidate_warnings and run.candidate_warnings != run.warnings


@pytest.mark.asyncio
async def test_orchestration_validates_before_recheck_and_keeps_raw_failed_candidate(
    materials, script,
):
    provider = FakeProvider([
        ReviewResponse(issues=[issue()]),
        BeatPatch(beats=[replacement_for(script.beats[0], narration="修复", clips=[
            {"episode": 1, "start": 301, "end": 310, "visual": "越界"},
        ])]),
    ])
    run = await run_review(materials, script, provider)
    assert len(provider.calls) == 2
    assert run.status == "review_failed" and run.final == script
    assert run.candidate.beats[0].clips[0].start == 301
    assert not run.recheck_completed and not run.candidate_accepted
    assert "ScriptValidationError" in run.errors[0]


@pytest.mark.asyncio
async def test_orchestration_rejects_validation_changes_to_unauthorized_beat(materials, script):
    # validate 会按锚点把 B2 从 60 改回 50；事实修复只授权 B1，必须保守回退。
    script.beats[1].clips[0].start = 60
    script.beats[1].clips[0].end = 90
    provider = FakeProvider([
        ReviewResponse(issues=[issue()]),
        BeatPatch(beats=[replacement_for(script.beats[0], narration="修复旁白" * 20)]),
    ])
    run = await run_review(materials, script, provider)
    assert len(provider.calls) == 2 and run.status == "review_failed"
    assert run.final == script and run.warnings == ["当前稿警告"]
    assert run.candidate.beats[1].clips[0].start == 60
    assert run.candidate_warnings
    assert "ReviewContractError" in run.errors[0]


class RaisesProvider(FakeProvider):
    def __init__(self, responses, error):
        super().__init__(responses)
        self.error = error

    async def complete(self, system, user, schema=None):
        if self.responses:
            return await super().complete(system, user, schema)
        self.calls.append({"system": system, "user": user, "schema": schema})
        raise self.error


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [0, 1, 2])
@pytest.mark.parametrize("kind", ["llm", "contract"])
async def test_orchestration_expected_failures_are_safe_and_usage_is_recorded(
    materials, script, stage, kind,
):
    from tenmin.script.llm import LLMError

    responses = [ReviewResponse(issues=[issue()]), BeatPatch(beats=[
        replacement_for(script.beats[0], narration="修复旁白" * 20),
    ])][:stage]
    error = (LLMError if kind == "llm" else ReviewContractError)(
        "SECRET Authorization: bearer provider-full-response",
    )
    provider = RaisesProvider(responses, error)
    usage = []
    run = await run_review(materials, script, provider, usage=usage)
    assert len(provider.calls) == stage + 1 and len(usage) == stage + 1
    assert [r.ok for r in usage] == [True] * stage + [False]
    assert run.status == "review_failed" and run.final == script
    assert run.warnings == ["当前稿警告"] and not run.candidate_accepted
    assert run.repair_attempted is (stage > 0) and not run.recheck_completed
    assert (run.candidate is not None) is (stage == 2)
    assert type(error).__name__ in run.errors[0]
    assert ["factual_review", "factual_repair", "factual_recheck"][stage] in run.errors[0]
    assert "SECRET" not in run.model_dump_json()
    assert "继续交付" in run.selection_reason


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [0, 1, 2])
@pytest.mark.parametrize("error_type", [RuntimeError, ValueError, asyncio.CancelledError])
async def test_orchestration_unknown_and_cancellation_propagate(
    materials, script, stage, error_type,
):
    responses = [ReviewResponse(issues=[issue()]), BeatPatch(beats=[
        replacement_for(script.beats[0], narration="修复旁白" * 20),
    ])][:stage]
    with pytest.raises(error_type):
        await run_review(materials, script, RaisesProvider(responses, error_type("stop")))


def test_orchestration_keyboard_interrupt_propagates(materials, script):
    # 直接驱动无 await 阻塞点的 coroutine，避免 KeyboardInterrupt 中断 pytest 的 loop。
    call = run_review(materials, script, RaisesProvider([], KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        call.send(None)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [0, 1, 2])
async def test_orchestration_returned_contract_failure_counts_successful_call(
    materials, script, stage,
):
    responses = [ReviewResponse(issues=[issue()]), BeatPatch(beats=[
        replacement_for(script.beats[0], narration="修复旁白" * 20),
    ])][:stage]
    responses.append(
        BeatPatch() if stage == 1 else ReviewResponse(issues=[issue(beat_id="missing")]),
    )
    usage = []
    run = await run_review(materials, script, FakeProvider(responses), usage=usage)
    assert run.status == "review_failed" and run.final == script
    assert len(usage) == stage + 1 and all(r.ok for r in usage)


@pytest.mark.asyncio
async def test_orchestration_prompt_and_digest_bind_complete_inputs(materials, script):
    _, track, _ = materials
    track.lines.extend([
        DialogueLine(idx=99, start=220, end=222, text="20岁" * 100, raw="",
                     kind="screen_text", suspect=True),
        DialogueLine(idx=100, start=223, end=224, text="路牌不选", raw="", kind="screen_text"),
    ])
    provider = FakeProvider([ReviewResponse(issues=[])])
    run = await run_review(materials, script, provider)
    prompt = provider.calls[0]["user"]
    assert "当前稿警告" in prompt and "名字" in prompt
    assert "evidence_id" in prompt and '"suspect": true' in prompt
    assert '"screen_text_truncated": true' in prompt
    assert "路牌不选" not in prompt
    assert all(beat.narration in prompt for beat in script.beats)
    assert "OCR" in prompt and "needs_visual_check" in prompt
    assert len(run.input_sha256) == 64
    # key 顺序不改变摘要；术语与当前稿的任一变化必须改变身份。
    same = await run_review(materials, script, FakeProvider([ReviewResponse(issues=[])]))
    assert same.input_sha256 == run.input_sha256
    changed = script.model_copy(deep=True)
    changed.beats[1].narration += "变更"
    other = await run_review(materials, changed, FakeProvider([ReviewResponse(issues=[])]))
    assert other.input_sha256 != run.input_sha256


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [0, 1, 2])
async def test_orchestration_malformed_return_is_contract_failure_not_clean(
    materials, script, stage,
):
    responses = [ReviewResponse(issues=[issue()]), BeatPatch(beats=[
        replacement_for(script.beats[0], narration="修复旁白" * 20),
    ])][:stage]
    # 模拟 provider 返回的 schema 实例被修改；不能静默采纳非法 verdict/severity。
    malformed = (
        BeatPatch(beats=[replacement_for(script.beats[0])]) if stage == 1 else
        ReviewResponse(issues=[issue(excerpt="修复旁白" if stage == 2 else "测试旁白")])
    )
    if stage == 1:
        malformed.beats[0].role = "invalid"
    else:
        malformed.issues[0].verdict = "invalid"
    responses.append(malformed)
    usage = []
    run = await run_review(materials, script, FakeProvider(responses), usage=usage)
    assert run.status == "review_failed" and run.final == script
    assert "ReviewContractError" in run.errors[0]
    assert len(usage) == stage + 1 and all(r.ok for r in usage)


@pytest.mark.asyncio
async def test_orchestration_usage_values_and_prompts_match_each_round(materials, script):
    from tenmin.script.llm import LLMUsage

    class MeteredProvider(FakeProvider):
        async def complete(self, system, user, schema=None):
            result = await super().complete(system, user, schema)
            n = len(self.calls)
            self.last_usage = LLMUsage(prompt_tokens=100 * n, completion_tokens=10 * n,
                                       cached_tokens=50 * n, requests=n)
            return result

    provider = MeteredProvider([
        ReviewResponse(issues=[issue()]),
        BeatPatch(beats=[replacement_for(script.beats[0], narration="修复旁白" * 20)]),
        ReviewResponse(issues=[]),
    ])
    usage = []
    run = await run_review(materials, script, provider, usage=usage)
    assert [(r.round, r.prompt_tokens, r.completion_tokens, r.cached_tokens, r.requests)
            for r in usage] == [
        ("factual_review", 100, 10, 50, 1),
        ("factual_repair", 200, 20, 100, 2),
        ("factual_recheck", 300, 30, 150, 3),
    ]
    assert all(r.provider == materials[0].llm.provider and r.model == materials[0].llm.model
               and r.elapsed_seconds >= 0 for r in usage)
    repair, recheck = provider.calls[1]["user"], provider.calls[2]["user"]
    assert '"evidence"' in repair and "对白0" in repair and "名字" in repair
    assert "needs_visual_check" in repair and "B1" in repair
    current = recheck.split("## 完整当前稿\n", 1)[1].split("\n\n##", 1)[0]
    assert json.loads(current) == run.candidate.model_dump(mode="json")
    assert '"beat_id": "B1"' in recheck and "整稿" in recheck


@pytest.mark.asyncio
async def test_orchestration_accepts_derived_changes_and_keeps_remaining_major(materials, script):
    from tenmin.models import Signal

    materials[2].silent_gaps = [Signal(start=50, end=60, source="gap", strength=2, detail="静音")]
    provider = FakeProvider([
        ReviewResponse(issues=[issue(), issue(beat_id="B2")]),
        BeatPatch(beats=[replacement_for(script.beats[0], narration="修复旁白" * 20)]),
        ReviewResponse(issues=[issue(beat_id="B2")]),
    ])
    run = await run_review(materials, script, provider)
    assert run.status == "issues_remaining" and run.candidate_accepted
    assert run.final.beats[1].clips[0].is_silent_highlight
    assert len(run.final_issues) == 1 and run.final_issues[0].severity == "major"
    assert len(provider.calls) == 3


@pytest.mark.asyncio
async def test_orchestration_digest_binds_glossary_and_evidence_independent_of_mapping_order(
    materials, script,
):
    cfg, track, signals = materials

    async def digest(glossary):
        run = await factual_review.review_and_repair(
            cfg, track, signals, FakeProvider([ReviewResponse(issues=[])]), script,
            glossary=glossary, stage_warnings=[],
        )
        return run.input_sha256

    original = await digest({"a": "甲", "b": "乙"})
    assert await digest({"b": "乙", "a": "甲"}) == original
    assert await digest({"a": "丙", "b": "乙"}) != original
    track.lines[0].text += "证据变化"
    assert await digest({"a": "甲", "b": "乙"}) != original


@pytest.mark.asyncio
async def test_orchestration_recheck_sees_normalized_candidate_and_configured_rate(
    materials, script,
):
    materials[0].render.rate = "+20%"
    provider = FakeProvider([
        ReviewResponse(issues=[issue()]),
        BeatPatch(beats=[replacement_for(
            script.beats[0], narration="根据证据修复" * 15,
            clips=[{"episode": 1, "start": 20, "end": 50,
                    "visual": "人物交谈", "anchor_lines": [7]}],
            holds=[{"at": 1, "duration": 2, "quote": "不存在的金句"}],
        )]),
        ReviewResponse(issues=[]),
    ])
    run = await run_review(materials, script, provider)
    assert run.candidate_accepted
    assert run.candidate.beats[0].clips[0].start == 10
    assert run.candidate.beats[0].clips[0].end == 40
    assert run.candidate.beats[0].audio.holds == []
    assert run.candidate.beats[0].est_seconds == pytest.approx(90 / 5.4)
    current = provider.calls[2]["user"].split("## 完整当前稿\n", 1)[1].split("\n\n##", 1)[0]
    assert json.loads(current) == run.candidate.model_dump(mode="json")
    assert any("已撤销" in warning for warning in run.warnings)


@pytest.fixture
def generation(materials, script):
    cfg, track, signals = materials
    cfg.target_seconds = 90
    cfg.llm.budget_rewrite_rounds = 0
    return cfg, track, signals, to_llm_script(script)


@pytest.mark.asyncio
async def test_generation_returns_reviewed_repair_and_only_final_warning_lineage(generation):
    cfg, track, signals, draft = generation
    draft.beats[0].holds = [Hold(at=1, duration=2, quote="不存在的金句")]
    patch = draft.beats[0].model_copy(deep=True)
    patch.narration = "根据证据修复" * 15
    patch.holds = []
    provider = FakeProvider([
        draft, ReviewResponse(issues=[issue()]), BeatPatch(beats=[patch]),
        ReviewResponse(issues=[]),
    ])
    runs, usage = [], []
    result = await generate_script(cfg, track, signals, provider, review_runs=runs, usage=usage)
    assert isinstance(result, tuple) and len(result) == 2
    final, warnings = result
    assert final.beats[0].narration == "根据证据修复" * 15
    assert len(runs) == 1 and runs[0].candidate_accepted
    assert final == runs[0].final
    assert [w for w in warnings if not w.startswith("事件 ")] == runs[0].warnings
    assert any("[empty_events]" in w for w in warnings)
    assert not any("已撤销" in warning for warning in warnings)
    assert "已撤销" in provider.calls[1]["user"]
    assert [r.round for r in usage] == [
        "draft", "factual_review", "factual_repair", "factual_recheck",
    ]


@pytest.mark.asyncio
async def test_generation_budget_precedes_review_and_never_rewrites_repaired_output(generation):
    cfg, track, signals, draft = generation
    cfg.llm.budget_rewrite_rounds = 2
    first = draft.model_copy(deep=True)
    for beat in first.beats:
        beat.narration = "测试旁白" * 40
    first.beats[0].holds = [Hold(at=1, duration=2, quote="历史稿的无效金句")]
    patch = draft.beats[0].model_copy(deep=True)
    patch.narration = "根据证据修复" * 30
    provider = FakeProvider([
        first, draft, ReviewResponse(issues=[issue()]), BeatPatch(beats=[patch]),
        ReviewResponse(issues=[]),
    ])
    runs = []
    final, warnings = await generate_script(cfg, track, signals, provider, review_runs=runs)
    assert [call["schema"] for call in provider.calls] == [
        LLMScript, LLMScript, ReviewResponse, BeatPatch, ReviewResponse,
    ]
    assert final.beats[0].narration == "根据证据修复" * 30
    assert final.est_total_seconds == pytest.approx(500 / 4.5)
    assert any("仍超出容差" in warning for warning in warnings)
    assert any("触发返工" in warning for warning in warnings)
    assert "触发返工" not in provider.calls[2]["user"]
    assert "已撤销" not in provider.calls[2]["user"]
    assert len(runs) == 1 and runs[0].candidate_accepted


@pytest.mark.asyncio
@pytest.mark.parametrize("glossary, expected", [
    (None, {"手写": "术语"}), ({}, {}), ({"翻译": "译名"}, {"翻译": "译名"}),
])
async def test_generation_default_review_without_sink_uses_effective_glossary(
    generation, glossary, expected,
):
    cfg, track, signals, draft = generation
    cfg.glossary = {"手写": "术语"}
    provider = FakeProvider([draft, ReviewResponse(issues=[])])
    final, _ = await generate_script(cfg, track, signals, provider, glossary=glossary)
    assert cfg.llm.factual_review_enabled is True
    assert final.episodes == [1]
    assert [call["schema"] for call in provider.calls] == [LLMScript, ReviewResponse]
    glossary_json = provider.calls[1]["user"].split("## 有效术语表", 1)[1]
    glossary_json = glossary_json.split("\n", 1)[1].split("\n\n##", 1)[0].strip()
    assert json.loads(glossary_json) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("mode, extra, labels", [
    ("disabled", 0, []),
    ("audit_only", 1, ["事实审稿"]),
    ("clean", 3, ["事实审稿"]),
    ("repair", 3, ["事实审稿", "事实修复", "事实复核"]),
])
async def test_generation_progress_counts_only_actual_calls_with_shared_monotonic_index(
    generation, mode, extra, labels,
):
    cfg, track, signals, draft = generation
    cfg.llm.factual_review_enabled = mode != "disabled"
    cfg.llm.factual_repair_rounds = 0 if mode == "audit_only" else 1
    reporter = FakeReporter()

    class ProgressProvider(FakeProvider):
        async def complete(self, system, user, schema=None):
            assert len(reporter.calls) == len(self.calls) + 1
            return await super().complete(system, user, schema)

    responses = [draft]
    if mode != "disabled":
        responses.append(ReviewResponse(issues=[issue()] if mode != "clean" else []))
    if mode == "repair":
        patch = draft.beats[0].model_copy(update={"narration": "根据证据修复" * 15}, deep=True)
        responses.extend([BeatPatch(beats=[patch]), ReviewResponse(issues=[])])
    provider = ProgressProvider(responses)
    runs = []
    await generate_script(cfg, track, signals, provider, reporter=reporter, review_runs=runs)
    total = 1 + cfg.llm.validation_retries + extra
    assert reporter.calls == [
        ("substep", "script", i, total, label)
        for i, label in enumerate(["生成初稿", *labels], 1)
    ]
    assert len(runs) == 1
    assert runs[0].status == ("disabled" if mode == "disabled" else
                              "issues_remaining" if mode == "audit_only" else "clean")


@pytest.mark.asyncio
async def test_generation_rejected_repair_keeps_original_warnings(generation):
    cfg, track, signals, draft = generation
    patch = draft.beats[0].model_copy(deep=True)
    patch.narration = "根据证据修复" * 15
    patch.holds = [Hold(at=1, duration=2, quote="候选稿独有的无效金句")]
    provider = FakeProvider([
        draft, ReviewResponse(issues=[issue()]), BeatPatch(beats=[patch]),
        ReviewResponse(issues=[issue(beat_id="B2")]),
    ])
    runs = []
    final, warnings = await generate_script(cfg, track, signals, provider, review_runs=runs)
    assert final.beats[0].narration == "测试旁白" * 20
    assert not runs[0].candidate_accepted
    assert any("已撤销" in warning for warning in runs[0].candidate_warnings)
    assert not any("已撤销" in warning for warning in warnings)


@pytest.mark.asyncio
async def test_generation_concurrent_episodes_isolate_scripts_reports_and_usage(generation):
    cfg, track, signals, draft = generation
    other_track = track.model_copy(update={"episode": 2}, deep=True)
    other_signals = signals.model_copy(update={"episode": 2}, deep=True)
    drafts = {1: draft, 2: draft.model_copy(deep=True)}
    for beat in drafts[2].beats:
        beat.clips[0].episode = 2
        beat.narration = "另一集旁白" * 16

    class ConcurrentProvider:
        async def complete(self, system, user, schema=None):
            if schema is LLMScript:
                ep = 1 if "集数：第 1 集" in user else 2
                response, step = drafts[ep], 1
            else:
                heading = "## 完整原稿\n" if schema is BeatPatch else "## 完整当前稿\n"
                current = json.loads(user.split(heading, 1)[1].split("\n\n##", 1)[0])
                ep = current["episodes"][0]
                if schema is BeatPatch:
                    patch = drafts[ep].beats[0].model_copy(deep=True)
                    patch.narration = f"第{ep}集事实修复" * 10
                    response, step = BeatPatch(beats=[patch]), 3
                elif schema is ReviewResponse:
                    step = 4 if "复核：仍须检查整稿" in user else 2
                    response = ReviewResponse(issues=[] if step == 4 else [issue(
                        excerpt="测试旁白" if ep == 1 else "另一集旁白",
                        reason=f"第{ep}集独有问题",
                    )])
                else:
                    raise AssertionError(f"未预置 schema: {schema}")
            await asyncio.sleep(0)
            self.last_usage = LLMUsage(prompt_tokens=ep * 100 + step, requests=1)
            return response

    provider = ConcurrentProvider()
    runs, usage = {1: [], 2: []}, {1: [], 2: []}
    results = await asyncio.gather(*[
        generate_script(cfg, t, s, provider, review_runs=runs[t.episode], usage=usage[t.episode])
        for t, s in [(track, signals), (other_track, other_signals)]
    ])
    for ep, (final, _) in enumerate(results, 1):
        assert final.episodes == [ep]
        assert final.beats[0].narration == f"第{ep}集事实修复" * 10
        assert len(runs[ep]) == 1 and runs[ep][0].episode == ep
        assert runs[ep][0].initial_issues[0].reason == f"第{ep}集独有问题"
        assert runs[ep][0].candidate_accepted and runs[ep][0].final == final
        assert [r.round for r in usage[ep]] == [
            "draft", "factual_review", "factual_repair", "factual_recheck",
        ]
        assert [r.prompt_tokens for r in usage[ep]] == [ep * 100 + i for i in range(1, 5)]


def multiround_responses(script, count=2):
    # Independent hand-labelled issues: repair one different beat each round.
    return [ReviewResponse(issues=[issue(beat_id=f"B{i}") for i in range(1, count + 2)]), *[
        response
        for number in range(1, count + 1)
        for response in (
            BeatPatch(beats=[replacement_for(
                script.beats[number - 1], narration=f"第{number}轮修复" * 20,
                holds=[{"at": 1, "duration": 2, "quote": f"第{number}轮无效金句"}],
            )]),
            ReviewResponse(issues=[issue(beat_id=f"B{i}")
                                   for i in range(number + 1, count + 2)]),
        )
    ]]


@pytest.mark.asyncio
@pytest.mark.parametrize("count, calls", [(2, 5), (3, 7)])
async def test_multiround_repairs_best_script_and_stops_at_limit(materials, script, count, calls):
    materials[0].llm.factual_repair_rounds = count
    provider = FakeProvider(multiround_responses(script, count))
    usage, steps = [], []
    run = await run_review(materials, script, provider, usage=usage, on_step=steps.append)
    assert len(provider.calls) == calls and len(usage) == calls
    assert run.schema_version == 2 and run.stop_reason == "round_limit"
    assert run.accepted_rounds == count and len(run.rounds) == count
    assert [r.number for r in run.rounds] == list(range(1, count + 1))
    assert all(r.accepted and r.recheck_completed and not r.errors for r in run.rounds)
    assert run.final_issues[0].beat_id == f"B{count + 1}"
    assert run.final.beats[0].narration == "第1轮修复" * 20
    assert run.final.beats[count - 1].narration == f"第{count}轮修复" * 20
    assert run.candidate == run.final == run.rounds[-1].candidate
    assert run.candidate_issues == run.rounds[-1].issues_after
    assert run.warnings == run.rounds[-1].candidate_warnings
    assert run.rounds[0].candidate.beats[1].narration == "测试旁白" * 20
    repair = provider.calls[3]["user"]
    current = repair.split("## 完整原稿\n", 1)[1].split("\n\n##", 1)[0]
    assert json.loads(current) == run.rounds[0].candidate.model_dump(mode="json")
    assert '"beat_id": "B1"' not in repair
    assert steps == ["factual_review", *[s for _ in range(count)
                                        for s in ["factual_repair", "factual_recheck"]]]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode, calls, stop", [
    ("disabled", 0, "disabled"), ("audit", 1, "audit_only"),
    ("clean", 1, "no_repairable_issues"), ("fixed", 3, "no_repairable_issues"),
    ("same", 3, "no_improvement"),
])
async def test_multiround_early_stop(materials, script, mode, calls, stop):
    cfg = materials[0]
    cfg.llm.factual_repair_rounds = 0 if mode == "audit" else 3
    cfg.llm.factual_review_enabled = mode != "disabled"
    responses = multiround_responses(script, 1)
    if mode == "clean":
        responses = [ReviewResponse(issues=[])]
    elif mode == "fixed":
        responses[-1] = ReviewResponse(issues=[])
    elif mode == "same":
        responses[1].beats[0].narration = "测试旁白" * 20 + "修复"
        responses[-1] = responses[0]
    provider = FakeProvider(responses)
    run = await run_review(materials, script, provider)
    assert len(provider.calls) == calls and run.stop_reason == stop
    assert run.accepted_rounds == (1 if mode == "fixed" else 0)
    if mode == "same":
        assert len(run.rounds) == 1 and not run.rounds[0].accepted
        assert run.final == script and run.warnings == ["当前稿警告"]


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [3, 4])
@pytest.mark.parametrize("kind", ["llm", "missing_issues", "unauthorized", "structure"])
async def test_multiround_failure_preserves_first_accepted_history(
    materials, script, stage, kind,
):
    from tenmin.script.llm import LLMError

    materials[0].llm.factual_repair_rounds = 3
    responses = multiround_responses(script, 2)[:stage]
    if kind == "llm":
        provider = RaisesProvider(responses, LLMError("SECRET"))
    else:
        if kind == "missing_issues":
            # A missing explicit issues response at recheck must never clean the best draft.
            responses = multiround_responses(script, 2)[:4]
            responses.append(ReviewResponse.model_construct())
        elif kind == "unauthorized":
            responses = multiround_responses(script, 2)[:3]
            responses.append(BeatPatch(beats=[replacement_for(
                script.beats[0], narration="再次越权修改" * 20,
            )]))
        else:
            responses = multiround_responses(script, 2)[:3]
            responses.append(BeatPatch(beats=[replacement_for(
                script.beats[1], narration="越界修改", clips=[
                    {"episode": 1, "start": 301, "end": 310, "visual": "越界"},
                ],
            )]))
        provider = FakeProvider(responses)
    usage = []
    run = await run_review(materials, script, provider, usage=usage)
    assert run.status == "review_failed" and run.stop_reason == "failed"
    assert len(run.rounds) == 2 and run.accepted_rounds == 1
    assert run.final == run.rounds[0].candidate
    assert run.final_issues == run.rounds[0].issues_after
    assert run.warnings == run.rounds[0].candidate_warnings
    assert any("已撤销" in w for w in run.warnings)
    assert not run.candidate_accepted and not run.recheck_completed
    assert run.rounds[1].errors == run.errors and not run.rounds[1].accepted
    assert run.candidate == run.rounds[1].candidate
    assert run.candidate_warnings == run.rounds[1].candidate_warnings
    assert "SECRET" not in run.model_dump_json()
    assert len(usage) == len(provider.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", ["contradicted", "needs_visual_check"])
async def test_multiround_new_major_rejected_against_best_not_initial(materials, script, verdict):
    materials[0].llm.factual_repair_rounds = 3
    responses = multiround_responses(script, 2)
    responses[-1] = ReviewResponse(issues=[issue(
        beat_id="B1", excerpt="第1轮修复", verdict=verdict,
    )])
    run = await run_review(materials, script, FakeProvider(responses))
    assert run.stop_reason == "no_improvement" and run.accepted_rounds == 1
    assert run.final == run.rounds[0].candidate and not run.candidate_accepted
    assert run.warnings == run.rounds[0].candidate_warnings
    assert run.candidate == run.rounds[1].candidate != run.final


@pytest.mark.asyncio
@pytest.mark.parametrize("stage", [3, 4])
@pytest.mark.parametrize("error_type", [RuntimeError, ValueError, OSError, asyncio.CancelledError])
async def test_multiround_unknown_and_cancel_after_acceptance_propagate(
    materials, script, stage, error_type,
):
    materials[0].llm.factual_repair_rounds = 3
    with pytest.raises(error_type):
        await run_review(materials, script, RaisesProvider(
            multiround_responses(script, 2)[:stage], error_type("stop"),
        ))


@pytest.mark.asyncio
async def test_multiround_generation_sink_progress_and_best_warnings(generation):
    cfg, track, signals, draft = generation
    cfg.target_seconds = 105
    cfg.llm.factual_repair_rounds = 3
    from tenmin.script.single import to_script

    script = to_script(draft, cfg, track.episode)
    provider = FakeProvider([draft, *multiround_responses(script, 3)])
    runs, usage, reporter = [], [], FakeReporter()
    final, warnings = await generate_script(
        cfg, track, signals, provider, review_runs=runs, usage=usage, reporter=reporter,
    )
    assert len(runs) == 1 and runs[0].accepted_rounds == 3
    assert len(usage) == 8 and final == runs[0].final
    assert [w for w in warnings if not w.startswith("事件 ")] == runs[0].warnings
    assert any("[empty_events]" in w for w in warnings)
    assert [call[2] for call in reporter.calls] == list(range(1, 9))
    assert all(call[3] == 10 for call in reporter.calls)
    recheck = provider.calls[5]["user"]
    assert "第2轮无效金句" in recheck and "第1轮无效金句" not in recheck


def test_multiround_keyboard_interrupt_after_acceptance_propagates(materials, script):
    materials[0].llm.factual_repair_rounds = 3
    call = run_review(materials, script, RaisesProvider(
        multiround_responses(script, 2)[:3], KeyboardInterrupt(),
    ))
    with pytest.raises(KeyboardInterrupt):
        call.send(None)
