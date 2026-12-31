import asyncio
import json

import httpx
import pytest
from typer.testing import CliRunner

from tenmin import pipeline as p
from tenmin.cli import app
from tenmin.config import ProjectConfig
from tenmin.models import DialogueLine, DialogueTrack, VoiceChunk, VoiceTrack
from tenmin.pipeline import CLI_STAGES, STAGES, Paths
from tenmin.script import llm
from tenmin.script.alignment import AlignmentError
from tests.test_pipeline import render_script


class Model:
    def __init__(self):
        self.calls = self.closed = 0
        self.target = 1

    async def complete(self, system, user, schema):
        self.calls += 1
        return schema(
            cues=[
                {"id": c["id"], "parts": [{"text": c["text"], "dialogue_id": self.target}]}
                for c in json.loads(user)["cues"]
            ]
        )

    async def aclose(self):
        self.closed += 1


@pytest.fixture
def project(tmp_path, monkeypatch):
    root = tmp_path / "sample"
    cfg = ProjectConfig(show="样片", slug="sample", episodes=[{"number": 2, "video": "source.mp4"}])
    cfg.bind_root(root)
    paths = Paths(root)
    paths.voice_dir(2).mkdir(parents=True)
    (root / "source.mp4").touch()
    (root / "project.yaml").write_text(cfg.model_dump_json())
    script = render_script()
    script.beats[0].audio.holds.clear()
    voice = VoiceTrack(
        episode=2,
        total_seconds=8,
        chunks=[
            VoiceChunk(beat_id=b.id, index=0, text=b.narration, path=b.id + ".mp3", duration=4)
            for b in script.beats
        ],
    )
    dialogue = DialogueTrack(
        episode=2,
        duration=500,
        lines=[
            DialogueLine(idx=i, start=t, end=t + 1, text="对白", raw="对白")
            for i, t in enumerate([50, 80], 1)
        ],
    )
    for path, data in [
        (paths.script(2), script),
        (paths.voice(2), voice),
        (paths.dialogue(2), dialogue),
    ]:
        path.parent.mkdir(exist_ok=True)
        path.write_text(data.model_dump_json())
    for chunk in voice.chunks:
        (paths.voice_dir(2) / chunk.path).write_bytes(b"mp3")
    model = Model()
    monkeypatch.setattr(llm, "build_provider", lambda *_: model)
    monkeypatch.setattr("tenmin.cli.build_provider", lambda *_: pytest.fail("eager provider"))
    monkeypatch.setattr(p, "probe_duration", lambda *a, **kw: 500)
    monkeypatch.setattr(p, "probe_frame_rate", lambda *a, **kw: 25)
    monkeypatch.setattr(p, "preflight", lambda *a, **kw: 500)
    monkeypatch.setattr(p, "run_audio", lambda *a, **kw: None)
    monkeypatch.setattr(p, "run_render", lambda *a, **kw: None)
    return cfg, paths, model


def run(cfg, *only, force=False, start="ingest"):
    return asyncio.run(
        p.run_pipeline(cfg, None, only=only or None, force=force, from_stage=start,
                       cli_auto_alignment=True)
    )


def cli(cfg, *args):
    return CliRunner().invoke(app, ["run", "sample", "--work-dir", str(cfg.root.parent), *args])


def source(paths):
    return json.loads(paths.timeline(2).read_bytes())["segments"][0]["source_start"]


def test_shared_pipeline_requires_explicit_selection_but_cli_run_opts_in(project):
    cfg, paths, model = project
    cfg.alignment.enabled = True
    (cfg.root / 'project.yaml').write_text(cfg.model_dump_json())
    asyncio.run(p.run_pipeline(cfg, None, only=['voice', 'timeline']))
    assert model.calls == 0 and not paths.alignment(2).exists()
    assert source(paths) == 100
    result = cli(cfg, '--only', 'timeline')
    assert result.exit_code == 0, result.output
    assert model.calls == 1 and source(paths) < 51
    cfg.alignment.enabled = False
    asyncio.run(p.run_pipeline(cfg, None, only=['alignment'], force=True))
    assert model.calls == 2


@pytest.mark.parametrize('explicit', [True, False])
def test_invalid_provider_url(project, monkeypatch, explicit):
    cfg, paths, model = project
    cfg.alignment.enabled = True
    cfg.llm.base_url = 'https://host:bad'
    (cfg.root / 'project.yaml').write_text(cfg.model_dump_json())

    async def malformed(*args):
        httpx.URL(cfg.llm.base_url)

    monkeypatch.setattr(model, 'complete', malformed)
    if explicit:
        with pytest.raises(AlignmentError) as exc:
            asyncio.run(p.run_pipeline(cfg, None, only=['alignment']))
        assert isinstance(exc.value.__cause__, httpx.InvalidURL)
        result = cli(cfg, '--only', 'alignment')
        assert result.exit_code == 1 and 'URL' in result.output
        assert not paths.timeline(2).exists()
    else:
        result = cli(cfg, '--only', 'timeline')
        assert result.exit_code == 0, result.output
        assert 'URL' in result.output and source(paths) == 100
    assert not paths.alignment(2).exists()


def test_selection_and_config(project):
    cfg, paths, model = project
    assert 'alignment' not in STAGES
    assert CLI_STAGES.index('alignment') == CLI_STAGES.index('voice') + 1
    assert p.resolve_stages(only=["timeline", "alignment"]) == ["alignment", "timeline"]
    assert p.resolve_stages(from_stage="alignment") == CLI_STAGES[-5:]
    assert cfg.alignment.model_dump() == {"enabled": False, "max_backtrack_seconds": 5}
    for bad in [-1, float("inf"), float("nan")]:
        with pytest.raises(ValueError):
            type(cfg.alignment)(max_backtrack_seconds=bad)
    with pytest.raises(ValueError):
        type(cfg.alignment)(typo=True)
    run(cfg, "timeline", start="alignment")
    assert source(paths) == 100
    assert not list(cfg.root.rglob("*alignment*"))
    assert 'alignment_frame_lock' not in json.loads(paths.timeline(2).read_bytes())
    cfg.alignment.enabled = True
    run(cfg, "audio", "render")
    assert model.calls == 0


def test_cli_only_from_force_and_cache_without_key(project, monkeypatch):
    cfg, paths, model = project
    result = cli(cfg, "--only", "alignment")
    assert result.exit_code == 0, result.output
    assert model.calls == model.closed == 1
    assert paths.alignment_usage(2).exists() and not paths.timeline(2).exists()
    assert not list((cfg.root / ".config").glob("*alignment*"))
    with monkeypatch.context() as m:
        m.setattr(llm, "build_provider", lambda *_: pytest.fail("cache needs no key"))
        assert cli(cfg, "--only", "alignment").exit_code == 0
        result = cli(cfg, "--from", "alignment")
        assert result.exit_code == 0, result.output
        assert "采用" in result.output and source(paths) < 51
    cfg.alignment.enabled = True
    run(cfg, "timeline", force=True)
    run(cfg, force=True, start="timeline")
    assert model.calls == 1
    run(cfg, "alignment", force=True)
    run(cfg, force=True, start="alignment")
    assert model.calls == model.closed == 3


def test_default_call_stays_compatible_even_with_expanded_stages(project, monkeypatch):
    cfg, paths, model = project
    cfg.events.enabled = True
    original = p.run_timeline

    def legacy(cfg, episode):
        return original(cfg, episode)

    monkeypatch.setattr(p, 'run_timeline', legacy)
    run(cfg, start='voice')
    old = paths.timeline(2).stat().st_mtime_ns
    run(cfg, start='voice')
    assert paths.timeline(2).stat().st_mtime_ns == old
    assert not list(cfg.root.rglob('*alignment*'))
    assert model.calls == 0


def test_batch_finishes_first_episode_before_second_preflight(project):
    cfg, paths, model = project
    cfg.alignment.enabled = True
    cfg.episodes.append(cfg.episodes[0].model_copy(update={'number': 3}))
    with pytest.raises(FileNotFoundError, match=r'E03\.voice\.json'):
        run(cfg, 'timeline')
    assert model.calls == 1 and source(paths) < 51 and paths.subtitles(2).exists()


@pytest.mark.parametrize("item", ["script", "voice", "dialogue", "mp3"])
@pytest.mark.parametrize("mode", ["missing", "mismatch"])
def test_preflight_even_on_hit(project, item, mode):
    cfg, paths, model = project
    run(cfg, "alignment")
    path = paths.voice_dir(2) / "b1.mp3" if item == "mp3" else getattr(paths, item)(2)
    if mode == "missing":
        path.unlink()
    elif item == "mp3":
        path.rename(path.with_suffix(".bak"))
        path.mkdir()
    else:
        data = json.loads(path.read_bytes())
        data.update({"episodes": [3]} if item == "script" else {"episode": 3})
        path.write_text(json.dumps(data))
    with pytest.raises((FileNotFoundError, ValueError), match=path.name):
        run(cfg, "alignment")
    assert model.calls == 1


def test_effective_bindings_and_continuity_drive_consumption(project):
    cfg, paths, model = project
    cfg.alignment.enabled = True
    run(cfg, "timeline")
    assert source(paths) < 51
    timeline = paths.timeline(2)
    assert json.loads(timeline.read_bytes())['alignment_frame_lock'] is True
    old = timeline.stat().st_mtime_ns
    run(cfg, "timeline")
    assert timeline.stat().st_mtime_ns == old
    cache = json.loads(paths.alignment(2).read_bytes())
    override = paths.alignment_overrides(2)
    override.write_text(
        json.dumps(
            {
                "digest": cache["digest"],
                "cues": [
                    {"id": c["id"], "parts": [{"text": c["text"], "dialogue_id": 0}]}
                    for c in cache["cues"]
                ],
            }
        )
    )
    run(cfg, "alignment")
    assert timeline.stat().st_mtime_ns == old
    run(cfg, "timeline")
    assert source(paths) == 100
    assert 'alignment_frame_lock' not in json.loads(timeline.read_bytes())
    override.unlink()
    run(cfg, "timeline")
    assert source(paths) < 51
    for obj, field in [
        (cfg.alignment, "max_backtrack_seconds"),
        (cfg.validate_script, "min_clip_seconds"),
    ]:
        old = timeline.stat().st_mtime_ns
        # Keep the 2 s cues eligible while exercising both consumption parameters.
        setattr(obj, field, getattr(obj, field) - 0.5)
        run(cfg, "timeline")
        assert timeline.stat().st_mtime_ns > old
    assert model.calls == 1
    model.target = 2
    run(cfg, "alignment", force=True)
    assert source(paths) < 51
    run(cfg, "timeline")
    assert 75 < source(paths) < 81
    cfg.alignment.enabled = False
    run(cfg, "timeline")
    assert source(paths) == 100
    old = timeline.stat().st_mtime_ns
    run(cfg, "timeline")
    assert timeline.stat().st_mtime_ns == old


def test_failure_fallback_retry_and_explicit_error(project, monkeypatch):
    cfg, paths, model = project
    cfg.alignment.enabled = True
    run(cfg, "timeline")
    model.target = 0
    result = cli(cfg, "--only", "alignment", "--force")
    assert result.exit_code == 1 and "绑定" in result.output
    with monkeypatch.context() as m:

        def missing(*_):
            raise llm.LLMConfigurationError("missing key")

        m.setattr(llm, "build_provider", missing)
        assert cli(cfg, "--from", "alignment").exit_code == 1
        assert "missing key" in str(run(cfg, "timeline"))
        assert source(paths) == 100
    model.target = 1
    run(cfg, "timeline")
    assert source(paths) < 51 and model.calls == 3


@pytest.mark.parametrize("enabled", [False, True])
def test_partial_publish_cannot_reuse_wrong_timeline(project, monkeypatch, enabled):
    cfg, paths, _ = project
    cfg.alignment.enabled = enabled
    run(cfg, "timeline")
    old = source(paths)
    cfg.alignment.enabled = not enabled
    with monkeypatch.context() as m:

        def fail(*a, **kw):
            raise OSError("ASS failed")

        m.setattr(p, "render_ass", fail)
        with pytest.raises(OSError, match="ASS failed"):
            run(cfg, "timeline")
    assert source(paths) != old
    cfg.alignment.enabled = enabled
    run(cfg, "timeline")
    assert source(paths) == old


def test_global_chunk_positions_and_shared_pause_evidence(project, monkeypatch):
    cfg, paths, model = project
    cfg.alignment.enabled = True
    voice = json.loads(paths.voice(2).read_bytes())
    voice["chunks"][1]["text"] = "他走进教室看见了同学，大家都在座位上看书。"
    paths.voice(2).write_text(json.dumps(voice))
    cfg.render.subtitle_soft_max_chars = 12
    probes, refs = [], []

    def probe(path, **kw):
        probes.append(path.name)
        return [(1.9, 2.3)]

    apply = p.apply_alignment

    def capture(timeline, cues, *args, **kw):
        refs.extend((c.id, c.chunk, c.ordinal) for c in cues)
        assert [c.text for c in cues] == [s.text for s in timeline.subtitles]
        return apply(timeline, cues, *args, **kw)

    monkeypatch.setattr(p, "detect_voice_pauses", probe)
    monkeypatch.setattr(p, "apply_alignment", capture)
    run(cfg, "timeline")
    assert probes == ["b2.mp3"]
    assert refs == [(1, 1, 1), (2, 1, 2), (3, 2, 1), (4, 2, 2)]
    assert model.calls == 1


def test_no_dialogue_and_no_provider(project, monkeypatch):
    cfg, paths, _ = project
    cfg.alignment.enabled = True
    paths.dialogue(2).write_text(DialogueTrack(episode=2, duration=500).model_dump_json())
    monkeypatch.setattr(llm, "build_provider", lambda *_: pytest.fail("no dialogue"))
    assert "无可用对白" in str(run(cfg, "timeline"))
    assert source(paths) == 100
    assert not paths.alignment(2).exists()


@pytest.mark.parametrize("error", [OSError, RuntimeError, asyncio.CancelledError, ValueError])
def test_unexpected_extraction_error_propagates(project, monkeypatch, error):
    cfg, paths, model = project
    cfg.alignment.enabled = True

    async def fail(*args):
        raise error("unexpected")

    monkeypatch.setattr(model, "complete", fail)
    with pytest.raises(error, match="unexpected"):
        run(cfg, "timeline")
    assert model.closed == 1 and not paths.timeline(2).exists()


def test_unsupported_provider_protocol_falls_back_only_in_auto_mode(project, monkeypatch):
    cfg, paths, model = project
    cfg.alignment.enabled = True

    async def fail(*args):
        raise httpx.UnsupportedProtocol("unsupported protocol")

    monkeypatch.setattr(model, "complete", fail)
    assert "unsupported protocol" in str(run(cfg, "timeline"))
    assert source(paths) == 100
    with pytest.raises(httpx.UnsupportedProtocol):
        run(cfg, "alignment")


def test_timing_changes_reuse_text_mapping_but_rebuild_timeline(project):
    cfg, paths, model = project
    cfg.alignment.enabled = True
    run(cfg, "timeline")
    old = paths.timeline(2).read_bytes()
    data = json.loads(paths.voice(2).read_bytes())
    data["chunks"][1]["duration"] = 6
    data["total_seconds"] = 10
    paths.voice(2).write_text(json.dumps(data))
    run(cfg, "timeline")
    assert model.calls == 1 and paths.timeline(2).read_bytes() != old
