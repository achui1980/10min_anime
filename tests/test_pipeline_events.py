"""Repair attribution consumes authenticated retained history, never loose reports."""

import hashlib
import json
import os
import sys
from pathlib import Path

import pytest

from tenmin import pipeline
from tenmin.config import EpisodeConfig, ProjectConfig
from tenmin.script.factual_models import ReviewResponse
from tests.fakes import FakeProvider
from tests.test_pipeline_factual_review import add_materials, draft


@pytest.fixture
def event_project(tmp_path, monkeypatch):
    from tenmin.models import ScriptEvent
    from tenmin.script.single import to_script

    cfg = ProjectConfig(slug="test", show="测试", episodes=[
        EpisodeConfig(number=1, video="E01.mp4"),
        EpisodeConfig(number=2, video="E02.mp4"),
    ])
    cfg.bind_root(tmp_path)
    paths = pipeline.Paths(tmp_path)
    add_materials(cfg, 1)
    first = draft()
    first.events = [ScriptEvent(id="e1", episode=1, summary="揭示", reasons=["plot"],
        priority="must", priority_reason="剧情", understanding_start=10, understanding_end=12,
        evidence_lines=[1], context_note="", visual_pending=[], beat_ids=["B1"],
        omission_reason="")]
    script = to_script(first, cfg, 1)
    pipeline._write_json(paths.script(1), script.model_dump_json())
    (tmp_path / "E01.mp4").write_bytes(b"video-one")
    monkeypatch.setattr(pipeline, "probe_duration", lambda path, **kwargs: 300)
    return cfg, paths, script


def test_docgen_events_use_target_episode_only(event_project, monkeypatch):
    cfg, paths, script = event_project
    # Episode 2 has no track or source. Reading every registered track would fail.
    track = json.loads(paths.dialogue(1).read_text())
    track["lines"][0]["raw"] = "第一集独有对白"
    pipeline._write_json(paths.dialogue(1), json.dumps(track))

    def probe(path, **kwargs):
        assert path == cfg.root / "E01.mp4"
        return 11

    monkeypatch.setattr(pipeline, "probe_duration", probe)
    assert pipeline.run_docgen(cfg, 1) == script
    text = paths.table(1).read_text()
    assert "第一集独有对白" in text
    assert "invalid_window" in text
    assert "dialogue_unverified" not in text
    assert "duration_unverified" not in text
    assert "本集事件选择" not in paths.narration(1).read_text()


@pytest.mark.parametrize("end", [1e308, sys.float_info.max])
@pytest.mark.parametrize("source", ["missing", "unprobeable"])
def test_huge_finite_event_times_deliver_docgen_outputs_and_receipt(
    event_project, monkeypatch, end, source,
):
    from tenmin.render.ffmpeg import FFmpegError

    cfg, paths, script = event_project
    script.events[0].understanding_start = 0.0
    script.events[0].understanding_end = end
    pipeline._write_json(paths.script(1), script.model_dump_json())
    original_script = paths.script(1).read_bytes()
    if source == "missing":
        (cfg.root / "E01.mp4").unlink()
    else:
        def unprobeable(*args, **kwargs):
            raise FFmpegError("invalid container")

        monkeypatch.setattr(pipeline, "probe_duration", unprobeable)

    assert pipeline.run_docgen(cfg, 1) == script
    table = paths.table(1).read_text()
    assert f"0.0 - {end!r} 秒" in table
    assert "duration_unverified" in table and "repair_unverified" in table
    assert "invalid_window" not in table and "dialogue_unverified" not in table
    assert "pos=1" in table and "节点：B1" in table
    assert script.beats[0].narration in table
    narration = paths.narration(1).read_text()
    assert script.beats[0].narration in narration
    assert "本集事件选择" not in narration and "duration_unverified" not in narration
    receipt = json.loads((cfg.root / ".config/E01.docgen-events.done").read_text())
    assert receipt["outputs"] == {
        str(path.resolve()): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in (paths.table(1), paths.narration(1))
    }
    assert receipt["inputs"][str(paths.script(1).resolve())] == hashlib.sha256(
        original_script,
    ).hexdigest()
    assert paths.script(1).read_bytes() == original_script


@pytest.mark.asyncio
@pytest.mark.parametrize("asset", ["dialogue", "video", "review", "drafts"])
@pytest.mark.parametrize("change", ["update", "delete", "same_mtime", "create"])
async def test_event_docgen_refreshes_on_content_or_presence_change(event_project, asset, change):
    from tests.fakes import FakeReporter

    cfg, paths, _ = event_project
    target = {"dialogue": paths.dialogue(1), "video": cfg.root / "E01.mp4",
              "review": paths.script_review(1), "drafts": paths.script_review_drafts(1)}[asset]
    if not target.exists():
        pipeline._write_json(target, "{}")
    if change == "create":
        target.unlink()
    await pipeline.run_pipeline(cfg, None, episode=1, only=["docgen"])
    reporter = FakeReporter()
    await pipeline.run_pipeline(cfg, None, episode=1, only=["docgen"], reporter=reporter)
    assert ("stage_skip", "docgen") in reporter.calls
    if change == "delete":
        target.unlink()
    elif change == "create":
        target.write_bytes(b"newly-present")
    else:
        stat = target.stat()
        target.write_bytes(target.read_bytes() + b" ")
        if change == "same_mtime":
            os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    reporter = FakeReporter()
    await pipeline.run_pipeline(cfg, None, episode=1, only=["docgen"], reporter=reporter)
    assert ("stage_start", "docgen") in reporter.calls
    reporter = FakeReporter()
    await pipeline.run_pipeline(cfg, None, episode=1, only=["docgen"], reporter=reporter)
    assert ("stage_skip", "docgen") in reporter.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["missing_receipt", "bad_receipt", "table", "narration"])
async def test_event_docgen_requires_complete_output_receipt(event_project, damage):
    from tests.fakes import FakeReporter

    cfg, paths, _ = event_project
    await pipeline.run_pipeline(cfg, None, episode=1, only=["docgen"])
    receipt = cfg.root / ".config/E01.docgen-events.done"
    if damage == "missing_receipt":
        receipt.unlink()
    elif damage == "bad_receipt":
        receipt.write_bytes(b'{"inputs": null}')
    else:
        target = paths.table(1) if damage == "table" else paths.narration(1)
        stat = target.stat()
        target.write_bytes(target.read_bytes() + b"corrupted")
        os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    reporter = FakeReporter()
    await pipeline.run_pipeline(cfg, None, episode=1, only=["docgen"], reporter=reporter)
    assert ("stage_start", "docgen") in reporter.calls


@pytest.mark.asyncio
async def test_failed_docgen_has_no_valid_receipt(event_project, monkeypatch):
    from tests.fakes import FakeReporter

    cfg, paths, _ = event_project
    await pipeline.run_pipeline(cfg, None, episode=1, only=["docgen"])
    original = pipeline._write_text

    def fail_second(path, text):
        if path == paths.narration(1):
            raise OSError("second output failed")
        original(path, text)

    with monkeypatch.context() as patch:
        patch.setattr(pipeline, "_write_text", fail_second)
        with pytest.raises(OSError, match="second output failed"):
            pipeline.run_docgen(cfg, 1)
    assert (cfg.root / ".config/E01.docgen-events.done").read_bytes() == b""
    reporter = FakeReporter()
    await pipeline.run_pipeline(cfg, None, episode=1, only=["docgen"], reporter=reporter)
    assert ("stage_start", "docgen") in reporter.calls


@pytest.mark.asyncio
@pytest.mark.parametrize("output", ["table", "narration"])
async def test_output_hash_failure_prevents_receipt_publication(event_project, monkeypatch, output):
    from tests.fakes import FakeReporter

    cfg, paths, _ = event_project
    await pipeline.run_pipeline(cfg, None, episode=1, only=["docgen"])
    target = getattr(paths, output)(1)
    original_open = Path.open

    def fail_hash(path, mode="r", *args, **kwargs):
        if path == target and mode == "rb":
            raise PermissionError("output hash unavailable")
        return original_open(path, mode, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", fail_hash)
        with pytest.raises(OSError):
            pipeline.run_docgen(cfg, 1)
    assert (cfg.root / ".config/E01.docgen-events.done").read_bytes() == b""
    reporter = FakeReporter()
    await pipeline.run_pipeline(cfg, None, episode=1, only=["docgen"], reporter=reporter)
    assert ("stage_start", "docgen") in reporter.calls


@pytest.mark.parametrize("output", ["table", "narration"])
def test_null_output_receipt_cannot_hide_same_mtime_corruption(event_project, monkeypatch, output):
    cfg, paths, script = event_project
    pipeline.run_docgen(cfg, 1)
    receipt = cfg.root / ".config/E01.docgen-events.done"
    target = getattr(paths, output)(1)
    recorded = json.loads(receipt.read_text())
    recorded["outputs"][str(target.resolve())] = None
    receipt.write_text(json.dumps(recorded))
    stat = target.stat()
    target.write_bytes(target.read_bytes() + b"corrupted")
    os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    original_open = Path.open

    def fail_hash(path, mode="r", *args, **kwargs):
        if path == target and mode == "rb":
            raise OSError("output hash unavailable")
        return original_open(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", fail_hash)
    inputs = [pipeline.config_slices.slice_path(cfg.root, "docgen", 1),
              *pipeline._docgen_inputs(cfg, paths, 1, script)]
    outputs = [paths.table(1), paths.narration(1)]
    assert pipeline._is_fresh(outputs, inputs)
    assert not pipeline._docgen_events_fresh(outputs, inputs, receipt)


@pytest.mark.asyncio
async def test_legacy_docgen_has_no_new_dependencies(event_project, monkeypatch):
    from tenmin.docgen.narration import render_narration
    from tenmin.docgen.table import render_table
    from tests.fakes import FakeReporter

    cfg, paths, script = event_project
    script.events = []
    pipeline._write_json(paths.script(1), script.model_dump_json())
    (cfg.root / "E01.mp4").unlink()
    paths.dialogue(1).unlink()

    def forbidden(*args, **kwargs):
        raise AssertionError("legacy docgen must not read event dependencies")

    for name in ("probe_duration", "_source_duration", "_load_event_repair_beats",
                 "_docgen_event_fingerprint"):
        monkeypatch.setattr(pipeline, name, forbidden, raising=False)
    receipt = cfg.root / ".config/E01.docgen-events.done"
    receipt.parent.mkdir(exist_ok=True)
    receipt.write_bytes(b"irrelevant bad receipt")
    await pipeline.run_pipeline(cfg, None, episode=1, only=["docgen"])
    assert paths.table(1).read_bytes() == render_table(script).encode()
    assert paths.narration(1).read_bytes() == render_narration(script).encode()
    reporter = FakeReporter()
    await pipeline.run_pipeline(cfg, None, episode=1, only=["docgen"], reporter=reporter)
    assert ("stage_skip", "docgen") in reporter.calls
    assert receipt.read_bytes() == b"irrelevant bad receipt"


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["delete", "replace", "drafts_delete", "drafts_replace"])
async def test_missing_or_mismatched_review_is_unverified(event_project, damage):
    from tenmin.models import Script
    from tests.test_character_graph_review import graph_run
    from tests.test_factual_review_graph import write_graph_review

    cfg, paths, script = event_project
    run, *_ = await graph_run(mode="accepted")
    for retained in (run.before, run.candidate, run.final, *[r.candidate for r in run.rounds]):
        if retained is not None:
            retained.events = script.events
    write_graph_review(paths, run)
    await pipeline.run_pipeline(cfg, None, episode=1, only=["docgen"])
    assert "repair_recheck" in paths.table(1).read_text()
    target = paths.script_review_drafts(1) if damage.startswith("drafts") else paths.script_review(1)
    if damage.endswith("delete"):
        target.unlink()
    else:
        stat = target.stat()
        target.write_bytes(b"{}")
        os.utime(target, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    await pipeline.run_pipeline(cfg, None, episode=1, only=["docgen"])
    text = paths.table(1).read_text()
    assert "repair_unverified" in text
    assert "repair_recheck" not in text
    assert Script.model_validate_json(paths.script(1).read_bytes()).events == script.events


@pytest.mark.parametrize("damage", ["missing", "bad", "wrong_episode", "directory", "fifo"])
def test_event_docgen_unknown_source_and_dialogue(event_project, monkeypatch, damage):
    from tenmin.render.ffmpeg import FFmpegError

    cfg, paths, _ = event_project
    path = paths.dialogue(1)
    if damage == "wrong_episode":
        track = json.loads(path.read_text())
        track["episode"] = 2
        pipeline._write_json(path, json.dumps(track))
    else:
        path.unlink()
        if damage == "bad":
            path.write_bytes(b"\xff")
        elif damage == "directory":
            path.mkdir()
        elif damage == "fifo":
            os.mkfifo(path)

    def unprobeable(*args, **kwargs):
        raise FFmpegError("invalid container")

    monkeypatch.setattr(pipeline, "probe_duration", unprobeable)
    pipeline.run_docgen(cfg, 1)
    text = paths.table(1).read_text()
    assert "dialogue_unverified" in text
    assert "duration_unverified" in text
    identity = pipeline._docgen_event_fingerprint([path, cfg.root / "absent"])
    assert identity[str((cfg.root / "absent").resolve())] is None
    if damage in {"missing", "directory", "fifo"}:
        assert identity[str(path.resolve())] is None


def test_event_docgen_propagates_missing_ffprobe_binary(event_project, monkeypatch):
    from tenmin.render.ffmpeg import FFmpegBinaryError

    cfg, _, _ = event_project

    def missing(*args, **kwargs):
        raise FFmpegBinaryError("bad ffprobe path")

    monkeypatch.setattr(pipeline, "probe_duration", missing)
    with pytest.raises(FFmpegBinaryError, match="bad ffprobe path"):
        pipeline.run_docgen(cfg, 1)


@pytest.mark.asyncio
async def test_event_docgen_tracks_source_path_even_when_bytes_match(event_project):
    from tests.fakes import FakeReporter

    cfg, paths, _ = event_project
    await pipeline.run_pipeline(cfg, None, episode=1, only=["docgen"])
    old = cfg.root / "E01.mp4"
    replacement = cfg.root / "replacement.mp4"
    replacement.write_bytes(old.read_bytes())
    os.utime(replacement, ns=(old.stat().st_atime_ns, old.stat().st_mtime_ns))
    cfg.episodes[0].video = Path("replacement.mp4")
    reporter = FakeReporter()
    await pipeline.run_pipeline(cfg, None, episode=1, only=["docgen"], reporter=reporter)
    assert ("stage_start", "docgen") in reporter.calls
    receipt = json.loads((cfg.root / ".config/E01.docgen-events.done").read_text())
    assert str(replacement.resolve()) in receipt["inputs"]
    assert str(old.resolve()) not in receipt["inputs"]


@pytest.mark.parametrize("source", [None, "missing.mp4", "directory", "fifo"])
def test_event_docgen_missing_or_nonregular_video_is_unknown(event_project, source):
    cfg, paths, _ = event_project
    if source in {"directory", "fifo"}:
        target = cfg.root / source
        if source == "directory":
            target.mkdir()
        else:
            os.mkfifo(target)
    cfg.episodes[0].video = Path(source) if source is not None else None
    pipeline.run_docgen(cfg, 1)
    assert "duration_unverified" in paths.table(1).read_text()
    assert "dialogue_unverified" not in paths.table(1).read_text()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode, expected", [
    ("accepted", frozenset({"B1"})), ("rejected", frozenset()),
    ("disabled", frozenset()), ("later_failure", None),
])
async def test_event_repair_loader_uses_authenticated_selected_chain(tmp_path, mode, expected):
    from tests.test_character_graph_review import graph_run
    from tests.test_factual_review_graph import write_graph_review

    run, *_ = await graph_run(mode=mode)
    paths = pipeline.Paths(tmp_path)
    write_graph_review(paths, run)
    assert pipeline._load_event_repair_beats(paths, 1) == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("damage", ["script_bytes", "drafts_bytes", "old_report", "candidate",
                                   "missing_drafts", "metadata", "final"])
async def test_event_repair_loader_rejects_wrong_identity(tmp_path, damage):
    from tests.test_character_graph_review import graph_run
    from tests.test_factual_review_graph import write_graph_review

    run, *_ = await graph_run(mode="accepted")
    paths = pipeline.Paths(tmp_path)
    report, drafts = write_graph_review(paths, run)
    if damage == "script_bytes":
        paths.script(1).write_bytes(paths.script(1).read_bytes() + b"\n")
    elif damage == "drafts_bytes":
        path = paths.script_review_drafts(1)
        path.write_bytes(path.read_bytes() + b"\n")
    elif damage == "old_report":
        report.pop("drafts_sha256")
    elif damage == "missing_drafts":
        paths.script_review_drafts(1).unlink()
    else:
        if damage == "candidate":
            drafts["candidate"] = drafts["before"]
        elif damage == "metadata":
            drafts["episode"] = 2
        else:
            drafts["final"] = drafts["before"]
        pipeline._write_json(paths.script_review_drafts(1), json.dumps(drafts))
        report["drafts_sha256"] = hashlib.sha256(
            paths.script_review_drafts(1).read_bytes(),
        ).hexdigest()
    pipeline._write_json(paths.script_review(1), json.dumps(report))
    assert pipeline._load_event_repair_beats(paths, 1) is None


@pytest.mark.asyncio
async def test_legacy_report_without_drafts_digest_is_unknown(tmp_path):
    cfg = ProjectConfig(slug="test", show="测试", episodes=[EpisodeConfig(number=1, srt="E01.srt")])
    cfg.bind_root(tmp_path)
    cfg.llm.budget_rewrite_rounds = 0
    cfg.llm.factual_review_enabled = False
    add_materials(cfg, 1)
    await pipeline.run_script(cfg, FakeProvider([draft()]), 1)
    paths = pipeline.Paths(tmp_path)
    assert pipeline._load_matching_script_review(paths, 1)["status"] == "disabled"
    assert pipeline._load_event_repair_beats(paths, 1) is None


@pytest.mark.asyncio
@pytest.mark.parametrize("duration", [None, 11, 350])
async def test_pipeline_source_duration_reaches_final_event_diagnostics(
    tmp_path, monkeypatch, duration,
):
    from tenmin.models import ScriptEvent

    cfg = ProjectConfig(slug="test", show="测试", episodes=[
        EpisodeConfig(number=1, video="E01.mp4"),
    ])
    cfg.bind_root(tmp_path)
    cfg.llm.budget_rewrite_rounds = 0
    add_materials(cfg, 1)
    first = draft()
    first.events = [ScriptEvent(id="e1", episode=1, summary="揭示", reasons=["plot"],
        priority="must", priority_reason="剧情", understanding_start=10, understanding_end=12,
        evidence_lines=[1], context_note="", visual_pending=[], beat_ids=["B1"],
        omission_reason="")]
    monkeypatch.setattr(
        pipeline, "_source_duration", lambda config, ep: duration if ep.number == 1 else 0,
    )
    final, warnings = await pipeline.run_script(
        cfg, FakeProvider([first, ReviewResponse(issues=[])]), 1,
    )
    assert final.events == first.events
    event_warnings = [w for w in warnings if w.startswith("事件 ")]
    assert any("duration_unverified" in w for w in event_warnings) == (duration is None)
    assert any("invalid_window" in w for w in event_warnings) == (duration == 11)


def test_event_loader_propagates_unexpected_programming_error(tmp_path, monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("programming error")

    monkeypatch.setattr(pipeline.PersistedReviewReport, "model_validate_json", broken)
    paths = pipeline.Paths(tmp_path)
    pipeline._write_json(paths.script(1), "{}")
    pipeline._write_json(paths.script_review(1), "{}")
    with pytest.raises(RuntimeError, match="programming error"):
        pipeline._load_event_repair_beats(paths, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["accepted", "rejected", "failed"])
async def test_final_repair_warnings_and_persisted_events_follow_selected_draft(tmp_path, outcome):
    from tenmin.models import ScriptEvent
    from tenmin.script.factual_models import BeatPatch
    from tests.test_pipeline_factual_review import FailingProvider, issue

    cfg = ProjectConfig(slug="test", show="测试", target_seconds=90,
                        episodes=[EpisodeConfig(number=1, srt="E01.srt")])
    cfg.bind_root(tmp_path)
    cfg.llm.budget_rewrite_rounds = 0
    add_materials(cfg, 1)
    first = draft()
    first.events = [ScriptEvent(id="e1", episode=1, summary="揭示", reasons=["plot"],
        priority="must", priority_reason="剧情", understanding_start=10, understanding_end=12,
        evidence_lines=[1], context_note="", visual_pending=[], beat_ids=["B1", "B2"],
        omission_reason="")]
    patch = first.beats[0].model_copy(deep=True)
    patch.narration = "根据证据修复" * 15
    responses = [first, ReviewResponse(issues=[issue()]), BeatPatch(beats=[patch])]
    if outcome != "failed":
        responses.append(ReviewResponse(issues=[] if outcome == "accepted" else [
            {**issue(), "excerpt": "根据证据修复"},
        ]))
    final, warnings = await pipeline.run_script(cfg, FailingProvider(responses), 1)
    paths = pipeline.Paths(tmp_path)
    report = json.loads(paths.script_review(1).read_text())
    drafts = json.loads(paths.script_review_drafts(1).read_text())
    assert final.events == first.events
    assert all(drafts[k]["events"] == first.model_dump(mode="json")["events"]
               for k in ("before", "candidate", "final"))
    for row in drafts["rounds"]:
        if row["candidate"] is not None:
            assert row["candidate"]["events"] == drafts["before"]["events"]
    event_warnings = [w for w in warnings if w.startswith("事件 ")]
    assert any("repair_recheck" in w for w in event_warnings) == (outcome == "accepted")
    assert any("repair_unverified" in w for w in event_warnings) == (outcome == "failed")
    assert not any("B2" in w for w in event_warnings)
    assert not any(w.startswith("事件 ") for w in report["warnings"])
    assert pipeline._load_matching_script_review(paths, 1) == report


@pytest.mark.asyncio
async def test_pipeline_published_v4_event_repair_loader_roundtrip(tmp_path, monkeypatch):
    from tenmin.models import ScriptEvent
    from tests.test_character_graph_review import graph_run

    run, *_ = await graph_run(mode="accepted")
    event = ScriptEvent(id="e1", episode=1, summary="身份", reasons=["reveal"],
        priority="must", priority_reason="剧情", understanding_start=10, understanding_end=12,
        evidence_lines=[1], context_note="", visual_pending=[], beat_ids=["B1"], omission_reason="")
    for script in [run.before, run.candidate, run.final, *[r.candidate for r in run.rounds]]:
        if script is not None:
            script.events = [event.model_copy(deep=True)]
    cfg = ProjectConfig(slug="test", show="测试", episodes=[EpisodeConfig(number=1, srt="E01.srt")])
    cfg.bind_root(tmp_path)
    add_materials(cfg, 1)

    async def generate(*args, review_runs, **kwargs):
        review_runs.append(run)
        return run.final, list(run.warnings)

    original = pipeline._write_json

    def write(path, payload):
        original(path, payload + "\n")

    monkeypatch.setattr(pipeline, "generate_script", generate)
    monkeypatch.setattr(pipeline, "_write_json", write)
    await pipeline.run_script(cfg, FakeProvider([]), 1)
    paths = pipeline.Paths(tmp_path)
    assert pipeline._load_event_repair_beats(paths, 1) == frozenset({"B1"})
    report = json.loads(paths.script_review(1).read_text())
    assert report["script_sha256"] == hashlib.sha256(paths.script(1).read_bytes()).hexdigest()
    assert report["drafts_sha256"] == hashlib.sha256(
        paths.script_review_drafts(1).read_bytes(),
    ).hexdigest()
