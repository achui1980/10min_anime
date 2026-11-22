"""Event diagnostics use source positions and never repair the authored script."""

import importlib
from dataclasses import FrozenInstanceError

import pytest

from tenmin.models import Beat, DialogueLine, DialogueTrack, Script, ScriptEvent


@pytest.fixture
def event_track():
    return DialogueTrack(episode=2, duration=12, lines=[
        DialogueLine(idx=7, start=0, end=5, text="铺垫", raw="铺垫"),
        DialogueLine(idx=7, segment_index=1, start=5, end=10,
                     text="撤回与结果", raw="撤回与结果", kind="monologue"),
        DialogueLine(idx=8, start=10, end=11, text="staff", raw="staff", kind="credits"),
        DialogueLine(idx=9, start=12, end=12, text="坏时间", raw="坏时间"),
    ])


@pytest.fixture
def event_script():
    return Script(show="测试", episodes=[2], beats=[
        Beat(id="b1", label="开场", role="hook", narration="介绍"),
        Beat(id="b2", label="结果", role="outro", narration="说明结果"),
    ], events=[ScriptEvent(
        id="e1", episode=2, summary="身份揭示后撤回", reasons=["plot", "comedy"],
        priority="must", priority_reason="后文推翻前文",
        understanding_start=0, understanding_end=10, evidence_lines=[1, 2],
        context_note="保留铺垫、撤回与结果", visual_pending=[], beat_ids=["b1", "b2"],
        omission_reason="",
    )])


def diagnose(script, track, duration=10, repaired=frozenset()):
    # Import inside the test so the missing module is a red test, not a collection error.
    events = importlib.import_module("tenmin.script.events")
    before = script.model_dump_json()
    track_before = track.model_dump_json() if track is not None else None
    context = events.EventContext(track, duration, repaired)
    result = events.check_events(script, context)
    assert script.model_dump_json() == before
    if track is not None:
        assert track.model_dump_json() == track_before
    return result


def test_valid_positions_and_exact_time_boundaries(event_script, event_track):
    assert diagnose(event_script, event_track) == []


@pytest.mark.parametrize(("start", "end"), [
    (7.12, 14.04), (7.16, 14.04), (7.123456789012345, 14.043456789012345),
])
def test_event_copying_shown_cue_bounds_has_exact_containment(event_script, start, end):
    from tenmin.script.single import build_dialogue_block

    track = DialogueTrack(episode=2, duration=20, lines=[
        DialogueLine(idx=7, start=start, end=end, text="身份揭示", raw="身份揭示"),
    ])
    row = build_dialogue_block(track)
    shown_start, shown_end = map(float, row.split(" | ")[1].split(" - "))
    event_script.events[0].understanding_start = shown_start
    event_script.events[0].understanding_end = shown_end
    event_script.events[0].evidence_lines = [1]
    assert diagnose(event_script, track, duration=20) == []
    # A genuinely narrower window must still fail: no rounding tolerance.
    event_script.events[0].understanding_end = end - 0.000001
    assert [d.code for d in diagnose(event_script, track, duration=20)] == [
        "evidence_outside_window",
    ]


@pytest.mark.parametrize(("updates", "code"), [
    ({"episode": 3}, "episode_mismatch"),
    ({"understanding_start": -1}, "invalid_window"),
    ({"understanding_start": 10}, "invalid_window"),
    ({"understanding_end": 11}, "invalid_window"),
    ({"evidence_lines": []}, "empty_evidence"),
    ({"evidence_lines": [0]}, "invalid_evidence"),
    ({"evidence_lines": [-1]}, "invalid_evidence"),
    ({"evidence_lines": [5]}, "invalid_evidence"),
    ({"evidence_lines": [3]}, "invalid_evidence"),
    ({"evidence_lines": [4]}, "invalid_evidence"),
    ({"understanding_start": 1}, "evidence_outside_window"),
    ({"understanding_end": 9}, "evidence_outside_window"),
    ({"beat_ids": ["b1", "b1"]}, "duplicate_beat"),
    ({"beat_ids": ["missing"]}, "unknown_beat"),
    ({"beat_ids": [], "priority": "optional"}, "missing_omission"),
    ({"omission_reason": "省略"}, "unexpected_omission"),
    ({"priority": "omit"}, "omit_linked"),
    ({"beat_ids": [], "omission_reason": "预算不足"}, "must_unused"),
    ({"visual_pending": ["确认表情"]}, "visual_pending"),
])
def test_event_problems_are_retained(event_script, event_track, updates, code):
    event_script.events[0] = event_script.events[0].model_copy(update=updates)
    diagnostics = diagnose(event_script, event_track)
    assert code in [item.code for item in diagnostics]
    assert all(item.event_id == "e1" for item in diagnostics)


@pytest.mark.parametrize("duration", [None, float("nan"), float("inf"), -1])
def test_unknown_duration_does_not_use_subtitle_end(event_script, event_track, duration):
    event_script.events[0].understanding_end = 100
    assert [d.code for d in diagnose(event_script, event_track, duration)] == [
        "duration_unverified",
    ]


@pytest.mark.parametrize("times", [(-1, 5), (0, float("nan")), (0, float("inf")), (6, 5)])
def test_invalid_speech_time_is_not_valid_evidence(event_script, event_track, times):
    event_track.lines[0].start, event_track.lines[0].end = times
    assert [d.code for d in diagnose(event_script, event_track)] == ["invalid_evidence"]


def test_track_episode_must_match_the_event(event_script, event_track):
    event_track.episode = 3
    assert [d.code for d in diagnose(event_script, event_track)] == ["episode_mismatch"]


def test_missing_dialogue_still_checks_links(event_script):
    event_script.events[0].beat_ids = ["missing", "missing"]
    assert [d.code for d in diagnose(event_script, None, repaired=None)] == [
        "dialogue_unverified", "duplicate_beat", "unknown_beat", "repair_unverified",
    ]


def test_empty_events_only_requests_manual_review(event_script):
    event_script.events = []
    diagnostics = diagnose(event_script, None, duration=None, repaired=None)
    assert [(d.event_id, d.code) for d in diagnostics] == [(None, "empty_events")]


@pytest.mark.parametrize(("repaired", "codes"), [
    (None, ["repair_unverified"]),
    (frozenset(), []),
    (frozenset({"unrelated"}), []),
    (frozenset({"b2"}), ["repair_recheck"]),
])
def test_only_actual_linked_repairs_need_recheck(event_script, event_track, repaired, codes):
    diagnostics = diagnose(event_script, event_track, repaired=repaired)
    assert [d.code for d in diagnostics] == codes
    if codes == ["repair_recheck"]:
        assert "b2" in diagnostics[0].message


@pytest.mark.parametrize("priority", ["optional", "omit"])
def test_explained_omissions_need_no_link_repair_status(event_script, event_track, priority):
    event_script.events[0].priority = priority
    event_script.events[0].beat_ids = []
    event_script.events[0].omission_reason = "节奏取舍"
    assert diagnose(event_script, event_track, repaired=None) == []


def test_blank_omission_does_not_explain_unused_event(event_script, event_track):
    event_script.events[0].beat_ids = []
    event_script.events[0].omission_reason = "  \n"
    assert [d.code for d in diagnose(event_script, event_track)] == [
        "missing_omission", "must_unused",
    ]


def test_diagnostics_keep_event_order_and_deduplicate_locations(event_script, event_track):
    event = event_script.events[0]
    event.evidence_lines = [0, 0, 3, 3]
    event.beat_ids = ["absent", "absent", "absent"]
    event.omission_reason = "矛盾"
    event.priority = "omit"
    event.visual_pending = ["看表情", "看表情"]
    event_script.events.append(event.model_copy(deep=True, update={"id": "e0"}))
    diagnostics = diagnose(event_script, event_track, repaired=None)
    expected = ["invalid_evidence", "invalid_evidence", "duplicate_beat", "unknown_beat",
                "unexpected_omission", "omit_linked", "visual_pending", "repair_unverified"]
    assert [(d.event_id, d.code) for d in diagnostics] == [
        *[("e1", code) for code in expected], *[("e0", code) for code in expected],
    ]
    assert "pos=0" in diagnostics[0].message
    assert "pos=3" in diagnostics[1].message
    assert diagnose(event_script, event_track, repaired=None) == diagnostics


def test_context_and_diagnostic_are_frozen_and_warnings_keep_identity(event_script, event_track):
    events = importlib.import_module("tenmin.script.events")
    context = events.EventContext(event_track, 10)
    assert context.repaired_beat_ids is None
    with pytest.raises(FrozenInstanceError):
        context.source_duration = 20
    diagnostics = diagnose(event_script, event_track, repaired=frozenset({"b1"}))
    with pytest.raises(FrozenInstanceError):
        diagnostics[0].code = "other"
    warnings = events.event_warnings(diagnostics)
    assert len(warnings) == 1
    assert "e1" in warnings[0] and "b1" in warnings[0]
    assert diagnostics[0].message in warnings[0]
    assert events.event_warnings([]) == []


def repair_run(before, final, **updates):
    from tenmin.script.factual_models import ReviewRun

    return ReviewRun(episode=2, status="clean", provider="test", model="test",
                     input_sha256="0" * 64, before=before, final=final,
                     selection_reason="fixture", stop_reason="no_repairable_issues", **updates)


def test_selected_repair_chain_only(event_script):
    from tenmin.script import events
    from tenmin.script.factual_models import ReviewRound

    first = event_script.model_copy(deep=True)
    first.beats[0].narration = "第一轮修改"
    second = first.model_copy(deep=True)
    second.beats[1].label = "第二轮修改"
    rejected = second.model_copy(deep=True)
    rejected.beats.append(Beat(id="rejected", label="未采纳", role="act", narration="拒绝"))
    rounds = [ReviewRound(number=n, candidate=c, issues_before=[], issues_after=[],
                          candidate_warnings=[], recheck_completed=True, accepted=a,
                          selection_reason="fixture", errors=[])
              for n, c, a in [(1, first, True), (2, second, True), (3, rejected, False)]]
    run = repair_run(event_script, second, rounds=rounds, repair_attempted=True,
                     accepted_rounds=2, candidate=rejected, recheck_completed=True)
    snapshot = run.model_dump_json()
    assert events.accepted_repair_beat_ids(run) == frozenset({"b1", "b2"})
    assert run.model_dump_json() == snapshot


def test_derived_only_change_is_not_repair(event_script):
    from tenmin.models import Clip
    from tenmin.script import events

    event_script.beats[0].clips = [Clip(episode=2, start=0, end=10, visual="交谈")]
    candidate = event_script.model_copy(deep=True)
    candidate.est_total_seconds = 999
    candidate.beats[0].est_seconds = 200
    candidate.beats[0].clips[0].is_silent_highlight = True
    candidate.events[0].summary = "根元数据不算 beat 修改"
    assert events.changed_beat_ids(event_script, candidate) == frozenset()
    run = repair_run(event_script, candidate, schema_version=1, candidate=candidate,
                     candidate_accepted=True, repair_attempted=True, recheck_completed=True)
    assert events.accepted_repair_beat_ids(run) == frozenset()


def test_changed_beats_include_added_deleted_and_authored_fields(event_script):
    from tenmin.script import events

    after = event_script.model_copy(deep=True)
    after.beats.pop()
    after.beats[0].audio.original_audio = "mute"
    after.beats.append(Beat(id="new", label="新增", role="act", narration="新增"))
    assert events.changed_beat_ids(event_script, after) == frozenset({"b1", "b2", "new"})


@pytest.mark.parametrize("damage", ["final", "missing_candidate", "unfinished", "failed",
                                          "legacy_unselected", "duplicate_beat"])
def test_unrecoverable_repair_chain_is_not_verified_empty(event_script, damage):
    from tenmin.script import events
    from tenmin.script.factual_models import ReviewRound

    candidate = event_script.model_copy(deep=True)
    candidate.beats[0].narration = "修复"
    run = repair_run(event_script, candidate, candidate=candidate, candidate_accepted=True,
                     repair_attempted=True, recheck_completed=True, accepted_rounds=1,
                     rounds=[ReviewRound(number=1, candidate=candidate, issues_before=[],
                         issues_after=[], candidate_warnings=[], recheck_completed=True,
                         accepted=True, selection_reason="fixture", errors=[])])
    if damage == "final":
        run.final = event_script
    elif damage == "missing_candidate":
        run.rounds[0].candidate = None
    elif damage == "unfinished":
        run.rounds[0].recheck_completed = False
    elif damage == "failed":
        run.status = "review_failed"
    elif damage == "legacy_unselected":
        run.rounds = []
        run.candidate_accepted = False
    else:
        run.before.beats.append(run.before.beats[0].model_copy(deep=True))
    with pytest.raises(ValueError):
        events.accepted_repair_beat_ids(run)


@pytest.mark.parametrize("errors", [[], ["failed recheck"]])
def test_unfinished_rejected_round_cannot_claim_verified_unchanged(event_script, errors):
    from tenmin.script import events
    from tenmin.script.factual_models import ReviewRound

    run = repair_run(event_script, event_script, repair_attempted=True, rounds=[
        ReviewRound(number=1, candidate=None, issues_before=[], issues_after=[],
                    candidate_warnings=[], recheck_completed=False, accepted=False,
                    selection_reason="unfinished", errors=errors),
    ])
    with pytest.raises(ValueError):
        events.accepted_repair_beat_ids(run)
