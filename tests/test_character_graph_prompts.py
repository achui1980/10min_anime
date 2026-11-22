"""Offline shared-context prompts; fixed no-graph bytes for the current script contract."""

import hashlib

import pytest

from tenmin.config import ProjectConfig
from tenmin.models import DialogueLine, DialogueTrack, SignalReport
from tenmin.script.factual_evidence import build_evidence
from tenmin.script.factual_models import BeatPatch, ReviewIssue, ReviewResponse
from tenmin.script.factual_review import _review_prompt, review_and_repair
from tenmin.script.single import build_user_prompt, to_llm_script, to_script
from tests.character_graph_fakes import sample_context
from tests.fakes import FakeProvider
from tests.test_single import valid_llm_script


def prompt_inputs():
    # Explicit, media-free fixture: E02, one speech row (idx 7), no screen text,
    # default config except 240s budget and one repair round; five 216-char beats.
    cfg = ProjectConfig(show="测试", slug="test", target_seconds=240)
    cfg.llm.factual_repair_rounds = 1
    track = DialogueTrack(episode=2, duration=1500, lines=[
        DialogueLine(idx=7, start=1, end=2, text="原始对白", raw="原始对白"),
    ])
    return cfg, track, SignalReport(episode=2)


def review_responses():
    issue = ReviewIssue(
        beat_id="b1", excerpt="啊", field="narration", issue_type="event",
        severity="major", verdict="unsupported", reason="文字未支持",
        evidence_ids=[], suggestion="改写该节点",
    )
    replacement = valid_llm_script().beats[0].model_copy(update={"narration": "改" * 216})
    return [ReviewResponse(issues=[issue]), BeatPatch(beats=[replacement]),
            ReviewResponse(issues=[])]


async def no_context_prompts():
    cfg, track, report = prompt_inputs()
    provider = FakeProvider(review_responses())
    run = await review_and_repair(
        cfg, track, report, provider, to_script(valid_llm_script(), cfg, 2),
        glossary={}, stage_warnings=[],
    )
    assert run.status == "clean" and run.accepted_rounds == 1
    return [build_user_prompt(cfg, track, report),
            build_user_prompt(cfg, track, report, with_example=False),
            *(call["user"] for call in provider.calls)]


# Event-selection guidance changes initial/followup rules and dialogue positions.
# The three existing review/repair/recheck hashes remain unchanged.
# Expectations are captured literals, never rebuilt from production at runtime.
NO_CONTEXT_SHA256 = (
    "48555605a8eae71bff573e5c8645d76d7b8857a6cb6de98bf705bce29f6de982",
    "2c7c175dd74bd209f3ee676c2f13b85f2b29111fa2ffbad72e6b814abe53586e",
    "9b3e957f53b0cd39c2f15f822b99049e14b4e56b1f57d71363a34b316226cf5f",
    "56ae4ebfd657a079253dc848d8f8545816a2d6becc66c23ae1eec78b4abf2541",
    "33c7d71a5cd0ee6363d1d035a0aa99884dbc4190ee11045e4cc2b017796ff064",
)


@pytest.mark.asyncio
async def test_no_context_preserves_five_script_contract_prompt_digests():
    assert tuple(hashlib.sha256(p.encode()).hexdigest()
                 for p in await no_context_prompts()) == NO_CONTEXT_SHA256


def test_character_context_is_shared_before_example():
    cfg, track, report = prompt_inputs()
    context = sample_context()
    first = build_user_prompt(cfg, track, report, character_context=context)
    followup = build_user_prompt(
        cfg, track, report, with_example=False, character_context=context,
    )
    assert first.count(context.prompt_block) == 1
    assert followup.count(context.prompt_block) == 1
    assert first.index("## 本期素材") < first.index(context.prompt_block)
    assert first.index(context.prompt_block) < first.index("另一部作品")
    prefix = first[:first.index("## 参考范例")]
    assert followup.startswith(prefix)
    assert "### 素材含糊时的自然话术" in first
    for text in (first, followup):
        assert "事件 evidence_lines 只用 pos" in text
        assert "clip.anchor_lines 仍用 cue idx" in text
        assert "cg: 不是对白位置" in text
        assert "本集事件、动作方向、时间线、对白说话者和画面仍须本集证据" in text
        assert "不能因图谱顺带修改其他节点" in text


@pytest.mark.parametrize("recheck", [False, True])
def test_review_renderer_receives_same_context_without_new_review_schema(recheck):
    cfg, track, _ = prompt_inputs()
    context = sample_context()
    text = _review_prompt(
        build_evidence(track), {}, to_script(valid_llm_script(), cfg, 2), [], [],
        recheck=recheck, character_context=context,
    )
    assert text.count(context.prompt_block) == 1
    assert "本集事件、动作方向、时间线、对白说话者和画面仍须本集证据" in text
    assert "evidence_ids" in text


@pytest.mark.asyncio
async def test_repair_and_every_recheck_share_context_and_keep_unauthorized_beats():
    cfg, track, report = prompt_inputs()
    cfg.llm.factual_repair_rounds = 2
    context = sample_context()
    original = to_script(valid_llm_script(), cfg, 2)
    responses = review_responses()
    # First recheck retains a smaller issue on the same authorized beat, allowing
    # a second repair. These are legacy dialogue issues, not invented graph proof.
    remaining = responses[0].issues[0].model_copy(update={
        "excerpt": "改", "severity": "minor",
    })
    second = responses[1].beats[0].model_copy(update={"narration": "好" * 216})
    provider = FakeProvider([
        responses[0], responses[1], ReviewResponse(issues=[remaining]),
        BeatPatch(beats=[second]), ReviewResponse(issues=[]),
    ])
    run = await review_and_repair(
        cfg, track, report, provider, original, glossary={}, stage_warnings=[],
        character_context=context,
    )
    assert run.status == "clean" and run.accepted_rounds == 2
    from tenmin.script.factual_models import GraphReviewResponse

    assert [call["schema"] for call in provider.calls] == [
        GraphReviewResponse, BeatPatch, GraphReviewResponse, BeatPatch, GraphReviewResponse,
    ]
    for call in provider.calls:
        assert call["user"].count(context.prompt_block) == 1
    for call in (provider.calls[1], provider.calls[3]):
        assert "不能因图谱顺带修改其他节点" in call["user"]
        assert '## 授权 beat_id\n["b1"]' in call["user"]
    # Review recomputes estimates for every beat; compare authored fields only.
    assert to_llm_script(run.final).beats[1:] == to_llm_script(original).beats[1:]
