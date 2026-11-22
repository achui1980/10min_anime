"""Publication contracts: real generation, real JSON, no network/media services."""

import hashlib
import json
import os

import pytest

from tenmin import pipeline
from tenmin.config import EpisodeConfig, ProjectConfig
from tenmin.models import (
    DialogueLine,
    DialogueTrack,
    LLMBeat,
    LLMClip,
    LLMScript,
    Script,
    SignalReport,
)
from tenmin.script.factual_models import BeatPatch, ReviewResponse, ReviewRun
from tenmin.script.llm import LLMSchemaError
from tests.fakes import FakeProvider


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def draft(episode=1):
    return LLMScript(events=[], beats=[
        LLMBeat(id=f"B{i + 1}", label=f"节点{i + 1}", role=role,
                narration="测试旁白" * 20,
                clips=[LLMClip(episode=episode, start=10 + i * 40, end=40 + i * 40,
                               visual="人物交谈", anchor_lines=[i + 7])])
        for i, role in enumerate(["hook", "act", "act", "climax", "outro"])
    ])


def issue(verdict="contradicted", severity="major"):
    return {
        "beat_id": "B1", "excerpt": "测试旁白", "field": "narration",
        "issue_type": "event", "severity": severity, "verdict": verdict,
        "reason": "与对白冲突" if verdict == "contradicted" else "文字无法确认",
        "evidence_ids": [1], "suggestion": "按证据改写",
    }


@pytest.fixture
def project(tmp_path):
    cfg = ProjectConfig(
        slug="test", show="测试", target_seconds=90,
        episodes=[EpisodeConfig(number=1, srt="E01.srt", video="E01.mp4")],
    )
    cfg.llm.budget_rewrite_rounds = 0
    cfg.bind_root(tmp_path)
    add_materials(cfg, 1)
    return cfg


def add_materials(cfg, episode):
    paths = pipeline.Paths(cfg.root)
    track = DialogueTrack(episode=episode, source="ocr", duration=300, lines=[
        DialogueLine(idx=i + 7, start=10 + i * 40, end=12 + i * 40,
                     text=f"对白{i}：当时还在读国中", raw="原始对白")
        for i in range(5)
    ])
    pipeline._write_json(paths.dialogue(episode), track.model_dump_json())
    pipeline._write_json(paths.signals(episode), SignalReport(episode=episode).model_dump_json())


@pytest.mark.asyncio
async def test_publishes_actual_byte_digest_and_separate_accepted_draft_history(project):
    first = draft()
    patch = first.beats[0].model_copy(deep=True)
    patch.narration = "根据证据修复" * 15
    provider = FakeProvider([
        first, ReviewResponse(issues=[issue()]), BeatPatch(beats=[patch]),
        ReviewResponse(issues=[]),
    ])
    script, _ = await pipeline.run_script(project, provider, 1)
    paths = pipeline.Paths(project.root)
    report = read_json(paths.script_review(1))
    drafts = read_json(paths.script_review_drafts(1))
    expected_sha = hashlib.sha256(paths.script(1).read_bytes()).hexdigest()
    for payload in (report, drafts):
        assert payload["schema_version"] == 2
        assert payload["episode"] == 1
        assert payload["script_sha256"] == expected_sha
        assert len(payload["input_sha256"]) == 64
        assert payload["provider"] == project.llm.provider
        assert payload["model"] == project.llm.model
    assert drafts["input_sha256"] == report["input_sha256"]
    assert Script.model_validate(drafts["final"]) == script
    assert drafts["final"] == read_json(paths.script(1)) == drafts["candidate"]
    assert drafts["before"] != drafts["candidate"]
    assert not {"before", "candidate", "final"} & report.keys()
    assert report["status"] == "clean" and report["candidate_accepted"]
    assert report["initial_issues"][0]["evidence"][0]["text"] == "对白0：当时还在读国中"
    assert pipeline._load_matching_script_review(paths, 1) == report
    assert [r["round"] for r in read_json(paths.script_usage(1))["calls"]] == [
        "draft", "factual_review", "factual_repair", "factual_recheck",
    ]


class FailingProvider(FakeProvider):
    async def complete(self, system, user, schema=None):
        if self.responses:
            return await super().complete(system, user, schema)
        raise LLMSchemaError("fixture failure", raw_output="bad output")


@pytest.mark.asyncio
@pytest.mark.parametrize("step", ["draft", "review", "repair", "recheck"])
async def test_failures_preserve_usage_and_only_confirmed_final(project, step):
    first = draft()
    patch = first.beats[0].model_copy(deep=True)
    patch.narration = "根据证据修复" * 15
    responses = [first, ReviewResponse(issues=[issue()]), BeatPatch(beats=[patch])]
    count = {"draft": 0, "review": 1, "repair": 2, "recheck": 3}[step]
    provider = FailingProvider(responses[:count])
    paths = pipeline.Paths(project.root)
    if step == "draft":
        with pytest.raises(LLMSchemaError):
            await pipeline.run_script(project, provider, 1)
        assert not (project.root / "03_script/E01.review.json").exists()
        assert not paths.script(1).exists()
    else:
        script, warnings = await pipeline.run_script(project, provider, 1)
        report = read_json(paths.script_review(1))
        drafts = read_json(paths.script_review_drafts(1))
        assert report["status"] == "review_failed" and report["errors"]
        assert drafts["before"] == drafts["final"] == script.model_dump(mode="json")
        assert (drafts["candidate"] is not None) == (step == "recheck")
        assert not report["candidate_accepted"]
        assert any("审稿未完成" in w and "继续交付" in w and str(paths.script_review(1)) in w
                   for w in warnings)
    calls = read_json(paths.script_usage(1))["calls"]
    assert len(calls) == count + 1
    assert calls[-1]["ok"] is False


@pytest.mark.asyncio
async def test_cannot_verify_is_persisted_without_blind_repair(project):
    provider = FakeProvider([draft(), ReviewResponse(issues=[issue("needs_visual_check")])])
    _, warnings = await pipeline.run_script(project, provider, 1)
    paths = pipeline.Paths(project.root)
    report = read_json(paths.script_review(1))
    assert report["status"] == "issues_remaining"
    assert report["final_issues"][0]["verdict"] == "needs_visual_check"
    assert report["final_issues"][0]["evidence"][0]["idx"] == 7
    assert not report["repair_attempted"]
    assert read_json(paths.script_review_drafts(1))["candidate"] is None
    assert any("major" in w and "1" in w for w in warnings)
    assert len(provider.calls) == 2


@pytest.mark.asyncio
async def test_rejected_candidate_keeps_history_but_final_issues_follow_original(project):
    first = draft()
    patch = first.beats[0].model_copy(deep=True)
    patch.narration = "根据证据修复" * 15
    new_issue = {**issue(), "excerpt": "根据证据修复"}
    provider = FakeProvider([
        first, ReviewResponse(issues=[issue()]), BeatPatch(beats=[patch]),
        ReviewResponse(issues=[new_issue]),
    ])
    script, _ = await pipeline.run_script(project, provider, 1)
    paths = pipeline.Paths(project.root)
    report = read_json(paths.script_review(1))
    drafts = read_json(paths.script_review_drafts(1))
    assert report["status"] == "issues_remaining" and report["recheck_completed"]
    assert not report["candidate_accepted"]
    assert report["final_issues"] == report["initial_issues"]
    assert report["candidate_issues"][0]["excerpt"] == "根据证据修复"
    assert drafts["before"] == drafts["final"] == script.model_dump(mode="json")
    assert drafts["candidate"] != drafts["final"]


@pytest.mark.asyncio
async def test_digest_includes_writer_added_trailing_newline(project, monkeypatch):
    original = pipeline._write_json

    def write(path, payload):
        original(path, payload + "\n")

    monkeypatch.setattr(pipeline, "_write_json", write)
    await pipeline.run_script(project, FakeProvider([draft(), ReviewResponse(issues=[])]), 1)
    paths = pipeline.Paths(project.root)
    payload = paths.script(1).read_bytes()
    assert payload.endswith(b"\n")
    report = read_json(paths.script_review(1))
    assert report["script_sha256"] == hashlib.sha256(payload).hexdigest()
    assert report["script_sha256"] != hashlib.sha256(payload[:-1]).hexdigest()
    assert pipeline._load_matching_script_review(paths, 1) == report


@pytest.mark.asyncio
async def test_disabled_rerun_replaces_old_clean_and_current_drafts(project):
    await pipeline.run_script(project, FakeProvider([draft(), ReviewResponse(issues=[])]), 1)
    project.llm.factual_review_enabled = False
    changed = draft()
    changed.beats[0].narration = "本次新稿" * 20
    provider = FakeProvider([changed])
    script, _ = await pipeline.run_script(project, provider, 1)
    paths = pipeline.Paths(project.root)
    assert read_json(paths.script_review(1))["status"] == "disabled"
    drafts = read_json(paths.script_review_drafts(1))
    assert drafts["before"] == drafts["final"] == script.model_dump(mode="json")
    assert drafts["candidate"] is None
    assert len(provider.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", [
    "missing", "invalid_json", "invalid_utf8", "list", "schema", "schema_bool",
    "episode", "episode_bool", "status", "digest", "script_changed",
    "report_directory", "script_directory", "report_fifo", "script_fifo",
    "deleted_field", "wrong_type", "bad_issue", "contradictory_clean", "extra_field",
])
async def test_loader_conservatively_rejects_unassociated_report(project, damage):
    await pipeline.run_script(project, FakeProvider([draft(), ReviewResponse(issues=[])]), 1)
    paths = pipeline.Paths(project.root)
    path = paths.script_review(1)
    data = read_json(path)
    if damage == "missing":
        path.unlink()
    elif damage == "invalid_json":
        path.write_text("{", encoding="utf-8")
    elif damage == "invalid_utf8":
        path.write_bytes(b"\xff")
    elif damage == "list":
        path.write_text("[]", encoding="utf-8")
    elif damage == "script_changed":
        paths.script(1).write_bytes(paths.script(1).read_bytes() + b"\n")
    elif damage in {
        "deleted_field", "wrong_type", "bad_issue", "contradictory_clean", "extra_field",
    }:
        if damage == "deleted_field":
            del data["final_issues"]
        elif damage == "wrong_type":
            data["repair_attempted"] = "false"
        elif damage == "bad_issue":
            data["final_issues"] = [{"severity": "major"}]
        elif damage == "contradictory_clean":
            data["final_issues"] = [{**issue(), "evidence": []}]
        else:
            data["unexpected"] = True
        path.write_text(json.dumps(data), encoding="utf-8")
    elif damage.endswith(("directory", "fifo")):
        target = paths.script(1) if damage.startswith("script_") else path
        target.unlink()
        if damage.endswith("directory"):
            target.mkdir()
        else:
            os.mkfifo(target)
    else:
        key, value = {
            "schema": ("schema_version", 3), "schema_bool": ("schema_version", True),
            "episode": ("episode", 2), "episode_bool": ("episode", True),
            "status": ("status", "passed"), "digest": ("script_sha256", "0" * 64),
        }[damage]
        data[key] = value
        path.write_text(json.dumps(data), encoding="utf-8")
    assert pipeline._load_matching_script_review(paths, 1) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("field", [
    "initial_issues", "candidate_issues", "final_issues", "repair_attempted",
    "recheck_completed", "candidate_accepted", "selection_reason", "errors", "warnings",
    "candidate_warnings", "input_sha256", "provider", "model",
])
async def test_loader_requires_full_report_without_calls_or_writes(project, field):
    await pipeline.run_script(project, FakeProvider([draft(), ReviewResponse(issues=[])]), 1)
    paths = pipeline.Paths(project.root)
    path = paths.script_review(1)
    data = read_json(path)
    del data[field]
    path.write_text(json.dumps(data), encoding="utf-8")
    before = (path.read_bytes(), path.stat().st_mtime_ns, paths.script(1).read_bytes())
    assert pipeline._load_matching_script_review(paths, 1) is None
    assert before == (path.read_bytes(), path.stat().st_mtime_ns, paths.script(1).read_bytes())


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["drafts", "report"])
async def test_publication_order_and_disk_failure_propagate(project, monkeypatch, failure):
    await pipeline.run_script(project, FakeProvider([draft(), ReviewResponse(issues=[])]), 1)
    paths = pipeline.Paths(project.root)
    old_report = paths.script_review(1).read_bytes()
    changed = draft()
    changed.beats[0].narration = "本次新稿" * 20
    writes = []
    original = pipeline._write_json

    def write(path, payload):
        writes.append(path)
        failing_path = (
            paths.script_review_drafts(1) if failure == "drafts" else paths.script_review(1)
        )
        if path == failing_path:
            raise OSError("disk full")
        original(path, payload)

    monkeypatch.setattr(pipeline, "_write_json", write)
    with pytest.raises(OSError, match="disk full"):
        await pipeline.run_script(project, FakeProvider([changed, ReviewResponse(issues=[])]), 1)
    assert writes[:2] == [paths.script(1), paths.script_review_drafts(1)]
    if failure == "report":
        assert writes[2] == paths.script_review(1)
        assert read_json(paths.script_review_drafts(1))["final"] == read_json(paths.script(1))
    assert paths.script_review(1).read_bytes() == old_report
    assert pipeline._load_matching_script_review(paths, 1) is None
    assert read_json(paths.script_usage(1))["calls"]


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [0, 2])
async def test_generator_must_supply_exactly_one_review_run(project, monkeypatch, count):
    script, _ = await pipeline.run_script(
        project, FakeProvider([draft(), ReviewResponse(issues=[])]), 1,
    )

    async def generate(cfg, track, report, provider, *, reporter, glossary, usage, review_runs,
                       source_duration):
        review_runs.extend([ReviewRun(
            episode=1, status="disabled", provider=cfg.llm.provider, model=cfg.llm.model,
            input_sha256="0" * 64, before=script, final=script, selection_reason="test double",
        ) for _ in range(count)])
        return script, []

    monkeypatch.setattr(pipeline, "generate_script", generate)
    with pytest.raises(RuntimeError, match="review"):
        await pipeline.run_script(project, FakeProvider([]), 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["issues_remaining", "review_failed"])
async def test_pipeline_continues_delivery_and_persists_terminal_warnings(
    project, monkeypatch, status,
):
    project.llm.factual_repair_rounds = 0
    provider = (FailingProvider([draft()]) if status == "review_failed" else
                FakeProvider([draft(), ReviewResponse(issues=[issue()])]))
    events = []
    original_docgen = pipeline.run_docgen

    def docgen(cfg, episode):
        events.append("docgen")
        return original_docgen(cfg, episode)

    async def voice(cfg, engine, episode, *, reporter=None):
        events.append("voice")
        return None, []

    def render(cfg, episode, *, reporter=None):
        events.append("render")

    monkeypatch.setattr(pipeline, "preflight", lambda *args, **kwargs: None)
    monkeypatch.setattr(pipeline, "run_docgen", docgen)
    monkeypatch.setattr(pipeline, "run_voice", voice)
    monkeypatch.setattr(pipeline, "run_render", render)
    warnings = await pipeline.run_pipeline(
        project, provider, only=["script", "docgen", "voice", "render"], tts_engine=object(),
    )
    paths = pipeline.Paths(project.root)
    assert events == ["docgen", "voice", "render"]
    assert paths.table(1).is_file() and paths.narration(1).is_file()
    assert read_json(paths.script_review(1))["status"] == status
    saved = read_json(paths.script_warnings(1))["warnings"]
    assert saved == warnings
    assert any(str(paths.script_review(1)) in w and "继续交付" in w for w in saved)


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["missing", "corrupt", "drafts_missing"])
async def test_cached_script_does_not_call_model_for_missing_diagnostics(project, damage):
    await pipeline.run_pipeline(project, FakeProvider([draft(), ReviewResponse(issues=[])]),
                                only=["script"])
    paths = pipeline.Paths(project.root)
    if damage == "missing":
        paths.script_review(1).unlink()
    elif damage == "corrupt":
        paths.script_review(1).write_text("{", encoding="utf-8")
    else:
        paths.script_review_drafts(1).unlink()
    before = paths.script(1).stat().st_mtime_ns
    provider = FakeProvider([])
    await pipeline.run_pipeline(project, provider, only=["script"])
    assert not provider.calls
    assert paths.script(1).stat().st_mtime_ns == before


@pytest.mark.asyncio
async def test_legacy_slice_keeps_newer_editable_script_and_mtime_without_calls(project):
    from tenmin.config_slices import slice_path

    await pipeline.run_pipeline(project, FakeProvider([draft(), ReviewResponse(issues=[])]),
                                only=["script"])
    paths = pipeline.Paths(project.root)
    path = slice_path(project.root, "script", 1)
    legacy = read_json(path)
    del legacy["llm"]["factual_review_enabled"]
    del legacy["llm"]["factual_repair_rounds"]
    path.write_text(json.dumps(legacy), encoding="utf-8")
    os.utime(path, ns=(10**18, 10**18))
    edited = paths.script(1).read_bytes() + b"\n"
    paths.script(1).write_bytes(edited)
    before = paths.script(1).stat().st_mtime_ns
    provider = FakeProvider([])
    await pipeline.run_pipeline(project, provider, only=["script"])
    assert not provider.calls
    assert path.stat().st_mtime_ns == 10**18
    assert read_json(path)["llm"]["factual_review_enabled"] is True
    assert paths.script(1).read_bytes() == edited
    assert paths.script(1).stat().st_mtime_ns == before


@pytest.mark.asyncio
async def test_two_episode_results_and_usage_are_separate(project):
    project.episodes.append(EpisodeConfig(number=2, srt="E02.srt"))
    add_materials(project, 2)
    project.llm.factual_repair_rounds = 0
    provider = FakeProvider([
        draft(1), ReviewResponse(issues=[]), draft(2),
        ReviewResponse(issues=[issue("needs_visual_check")]),
    ])
    warnings = await pipeline.run_pipeline(project, provider, only=["script"])
    paths = pipeline.Paths(project.root)
    for episode, status in [(1, "clean"), (2, "issues_remaining")]:
        report = read_json(paths.script_review(episode))
        assert report["episode"] == episode and report["status"] == status
        digest = hashlib.sha256(paths.script(episode).read_bytes()).hexdigest()
        assert report["script_sha256"] == digest
        assert read_json(paths.script_review_drafts(episode))["final"]["episodes"] == [episode]
        assert read_json(paths.script_usage(episode))["episode"] == episode
    assert any("E02" in w and "major" in w for w in warnings)


async def publish_multiround(project, *, fail=False, episode=1):
    project.llm.factual_repair_rounds = 3
    first = draft(episode)
    patches = []
    for number in [1, 2]:
        beat = first.beats[number - 1].model_copy(deep=True)
        beat.narration = f"第{episode}集第{number}轮修复" * 15
        patches.append(BeatPatch(beats=[beat]))
    issues = [{**issue(), "beat_id": f"B{i}"} for i in [1, 2]]
    responses = [first, ReviewResponse(issues=issues), patches[0],
                 ReviewResponse(issues=issues[1:])]
    if fail == "recheck":
        responses += [patches[1]]
    elif not fail:
        responses += [patches[1], ReviewResponse(issues=[])]
    provider = FailingProvider(responses) if fail else FakeProvider(responses)
    result = await pipeline.run_script(project, provider, episode)
    return result, provider


@pytest.mark.asyncio
@pytest.mark.parametrize("fail", [False, True, "recheck"])
async def test_multiround_publication_and_loader_preserve_best_and_last_attempt(project, fail):
    (script, warnings), provider = await publish_multiround(project, fail=fail)
    paths = pipeline.Paths(project.root)
    report = read_json(paths.script_review(1))
    drafts = read_json(paths.script_review_drafts(1))
    assert pipeline._load_matching_script_review(paths, 1) == report
    assert report["schema_version"] == drafts["schema_version"] == 2
    assert report["accepted_rounds"] == (1 if fail else 2)
    assert report["stop_reason"] == ("failed" if fail else "no_repairable_issues")
    assert report["status"] == ("review_failed" if fail else "clean")
    assert [r["number"] for r in report["rounds"]] == [1, 2]
    assert all("candidate" not in r for r in report["rounds"])
    assert all(set(r) == {"number", "candidate"} for r in drafts["rounds"])
    assert drafts["final"] == script.model_dump(mode="json")
    assert drafts["final"] == drafts["rounds"][0 if fail else 1]["candidate"]
    assert drafts["candidate"] == drafts["rounds"][-1]["candidate"]
    assert report["candidate_accepted"] is (not fail)
    if fail:
        assert (drafts["candidate"] is None) is (fail is True)
        assert report["rounds"][-1]["errors"]
        assert report["final_issues"] == report["rounds"][0]["issues_after"]
        assert any("审稿未完成" in w for w in warnings)
    calls = read_json(paths.script_usage(1))["calls"]
    assert len(calls) == (5 if fail is True else 6)
    assert calls[-1]["ok"] is (not fail)
    assert len(provider.responses) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", [
    "number", "too_many", "accepted_count", "failed_accepted", "summary",
    "summary_warnings", "final_issues", "chain", "stop", "missing_rounds",
    "missing_stop", "missing_count", "round_missing_issues", "round_candidate",
    "round_recheck", "round_errors", "round_selection", "unauthorized_gain", "null_stop",
])
async def test_v2_loader_rejects_inconsistent_multiround_history(project, damage):
    await publish_multiround(project, fail=True)
    paths = pipeline.Paths(project.root)
    path = paths.script_review(1)
    data = read_json(path)
    if damage == "number":
        data["rounds"][1]["number"] = 3
    elif damage == "too_many":
        data["rounds"] *= 2
    elif damage == "accepted_count":
        data["accepted_rounds"] = 2
    elif damage == "failed_accepted":
        data["rounds"][1]["accepted"] = True
        data["candidate_accepted"] = True
        data["accepted_rounds"] = 2
    elif damage == "summary":
        data["candidate_issues"] = data["initial_issues"]
    elif damage == "summary_warnings":
        data["candidate_warnings"] = ["伪造摘要"]
    elif damage == "final_issues":
        data["final_issues"] = data["initial_issues"]
    elif damage == "chain":
        data["rounds"][1]["issues_before"] = data["initial_issues"]
    elif damage == "stop":
        data["stop_reason"] = "round_limit"
    elif damage == "null_stop":
        data["stop_reason"] = None
    elif damage.startswith("missing_"):
        del data[{"missing_rounds": "rounds", "missing_stop": "stop_reason",
                  "missing_count": "accepted_rounds"}[damage]]
    elif damage == "round_missing_issues":
        del data["rounds"][0]["issues_after"]
    elif damage == "round_candidate":
        data["rounds"][0]["candidate"] = {}
    elif damage == "round_recheck":
        data["rounds"][0]["recheck_completed"] = False
    elif damage == "round_errors":
        data["rounds"][0]["errors"] = ["failed"]
    elif damage == "round_selection":
        data["rounds"][-1]["selection_reason"] = "伪造原因"
    else:
        # Internally linked but not strictly improved: must not authorize acceptance.
        data["rounds"][0]["issues_after"] = data["initial_issues"]
        data["rounds"][1]["issues_before"] = data["initial_issues"]
        data["final_issues"] = data["initial_issues"]
    path.write_text(json.dumps(data), encoding="utf-8")
    assert pipeline._load_matching_script_review(paths, 1) is None


@pytest.mark.asyncio
async def test_loader_strictly_supports_legacy_v1_without_v2_metadata(project):
    await pipeline.run_script(project, FakeProvider([draft(), ReviewResponse(issues=[])]), 1)
    paths = pipeline.Paths(project.root)
    path = paths.script_review(1)
    legacy = read_json(path)
    legacy["schema_version"] = 1
    for key in ["rounds", "stop_reason", "accepted_rounds"]:
        legacy.pop(key, None)
    path.write_text(json.dumps(legacy), encoding="utf-8")
    assert pipeline._load_matching_script_review(paths, 1) == legacy
    legacy["rounds"] = []
    path.write_text(json.dumps(legacy), encoding="utf-8")
    assert pipeline._load_matching_script_review(paths, 1) is None


@pytest.mark.asyncio
async def test_v2_loader_requires_nonnull_stop_even_when_clean(project):
    await pipeline.run_script(project, FakeProvider([draft(), ReviewResponse(issues=[])]), 1)
    paths = pipeline.Paths(project.root)
    path = paths.script_review(1)
    data = read_json(path)
    data["stop_reason"] = None
    path.write_text(json.dumps(data), encoding="utf-8")
    assert pipeline._load_matching_script_review(paths, 1) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("verdict", ["unsupported", "needs_visual_check"])
async def test_v2_loader_rejects_initial_issues_in_failure_without_rounds(project, verdict):
    # A real initial audit failure is valid and has no verified issues or repair history.
    await pipeline.run_script(project, FailingProvider([draft()]), 1)
    paths = pipeline.Paths(project.root)
    path = paths.script_review(1)
    failed = read_json(path)
    assert failed["status"] == "review_failed" and failed["stop_reason"] == "failed"
    assert failed["initial_issues"] == failed["final_issues"] == failed["rounds"] == []
    assert pipeline._load_matching_script_review(paths, 1) == failed

    # Obtain a genuinely verified issue through the existing audit-only execution path.
    project.llm.factual_repair_rounds = 0
    await pipeline.run_script(project, FakeProvider([
        draft(), ReviewResponse(issues=[issue(verdict)]),
    ]), 1)
    audited = read_json(path)
    assert audited["initial_issues"][0]["evidence"][0]["text"] == "对白0：当时还在读国中"
    assert pipeline._load_matching_script_review(paths, 1) == audited
    failed["initial_issues"] = audited["initial_issues"]
    failed["final_issues"] = audited["final_issues"]
    failed["script_sha256"] = audited["script_sha256"]
    path.write_text(json.dumps(failed), encoding="utf-8")
    assert pipeline._load_matching_script_review(paths, 1) is None

    # F1 is a new v2 invariant; legacy v1 keeps its original validation policy.
    failed["schema_version"] = 1
    for key in ["rounds", "stop_reason", "accepted_rounds"]:
        del failed[key]
    path.write_text(json.dumps(failed), encoding="utf-8")
    assert pipeline._load_matching_script_review(paths, 1) == failed


@pytest.mark.asyncio
async def test_multiround_two_episode_history_and_usage_do_not_mix(project):
    project.episodes.append(EpisodeConfig(number=2, srt="E02.srt"))
    add_materials(project, 2)
    await publish_multiround(project, episode=1)
    paths = pipeline.Paths(project.root)
    first = paths.script_review(1).read_bytes()
    await publish_multiround(project, episode=2, fail=True)
    assert paths.script_review(1).read_bytes() == first
    for ep, count in [(1, 2), (2, 1)]:
        report = pipeline._load_matching_script_review(paths, ep)
        assert report["episode"] == ep and report["accepted_rounds"] == count
        drafts = read_json(paths.script_review_drafts(ep))
        assert drafts["rounds"][0]["candidate"]["episodes"] == [ep]
        assert f"第{ep}集第1轮修复" in drafts["rounds"][0]["candidate"]["beats"][0]["narration"]
        assert read_json(paths.script_usage(ep))["episode"] == ep


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["accepted", "rejected", "later_failure", "disabled"])
async def test_schema4_publication_binds_snapshot_history_and_actual_script(
    project, monkeypatch, mode,
):
    from tests.test_character_graph_review import graph_run

    run, *_ = await graph_run(mode=mode)

    async def generate(*args, review_runs, **kwargs):
        review_runs.append(run)
        return run.final, run.warnings

    # Context preparation is separate; exercise the real publisher with a production
    # review run, without adding preparation/network behavior here.
    monkeypatch.setattr(pipeline, "generate_script", generate)
    await pipeline.run_script(project, FakeProvider([]), 1)
    paths = pipeline.Paths(project.root)
    report = read_json(paths.script_review(1))
    drafts = read_json(paths.script_review_drafts(1))
    assert pipeline._load_matching_script_review(paths, 1) == report
    for data in [report, drafts]:
        assert data["schema_version"] == 4
        assert data["character_graph_sha256"] == run.character_graph_sha256
        assert data["character_graph_subject_id"] == 554779
        assert data["script_sha256"] == hashlib.sha256(paths.script(1).read_bytes()).hexdigest()
        assert "reviewer_provider" not in data and "reviewer_model" not in data
    assert report["character_context"] == run.character_context.model_dump(mode="json")
    paths.script(1).write_bytes(paths.script(1).read_bytes() + b"\n")
    assert pipeline._load_matching_script_review(paths, 1) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("history", [False, True])
@pytest.mark.parametrize("damage", ["empty", "mismatch", "duplicate", "extra", "order"])
async def test_v4_loader_rejects_corrupt_dialogue_citations_with_matching_script(
    project, history, damage,
):
    from tests.test_character_graph_review import (
        corrupt_dialogue_citations,
        dialogue_report,
        graph_run,
    )
    from tests.test_factual_review_graph import write_graph_review

    paths = pipeline.Paths(project.root)
    run, *_ = await graph_run(mode="rejected")
    _, drafts = write_graph_review(paths, run)
    data = await dialogue_report(history=history)
    if not history:
        drafts.update(candidate=None, rounds=[])
        raw = json.dumps(drafts, ensure_ascii=False)
        pipeline._write_json(paths.script_review_drafts(1), raw)
    data["drafts_sha256"] = hashlib.sha256(paths.script_review_drafts(1).read_bytes()).hexdigest()
    data["script_sha256"] = hashlib.sha256(paths.script(1).read_bytes()).hexdigest()
    pipeline._write_json(paths.script_review(1), json.dumps(data))
    assert pipeline._load_matching_script_review(paths, 1) == data
    corrupt_dialogue_citations(data, damage)
    pipeline._write_json(paths.script_review(1), json.dumps(data))
    assert pipeline._load_matching_script_review(paths, 1) is None
