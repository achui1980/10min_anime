"""写稿前的说话人标注。"""

from __future__ import annotations

import json

from tenmin import pipeline
from tenmin.config_slices import slice_payload
from tenmin.script import speakers
from tenmin.script.llm import LLMError
from tests.character_graph_fakes import sample_sources
from tests.fakes import FakeProvider
from tests.test_pipeline import fake_script_response, project  # noqa: F401
from tests.test_pipeline_character_graph import ready_graph

ROSTER = ["水之江梅"]


def make_track(texts):
    from tenmin.models import DialogueLine, DialogueTrack

    return DialogueTrack(
        episode=1, duration=1000.0, source="ocr",
        lines=[
            DialogueLine(idx=i, start=i, end=i + 0.5, text=text, raw=text, kind="dialogue")
            for i, text in enumerate(texts, start=1)
        ],
    )


def answer(*rows):
    return {"lines": [{"id": i, "speaker": s, "confidence": c} for i, s, c in rows]}


async def run_label(track, provider, tmp_path):
    from tenmin.config import LLMConfig

    return await speakers.label_speakers(
        track, ["- 水之江梅：男"], ROSTER, provider, LLMConfig(), [],
    )


async def test_drops_low_confidence_unknown_and_non_roster_names(tmp_path):
    provider = FakeProvider([answer(
        (1, "水之江梅", "高"), (2, "水之江梅", "低"), (3, "未知", "高"), (4, "路人甲", "高"),
    )])

    labels = await run_label(make_track("甲乙丙丁"), provider, tmp_path)

    assert labels == {1: "水之江梅"}
    assert len(provider.calls) == 1


async def test_reasks_missing_ids_once(tmp_path):
    provider = FakeProvider([
        answer((1, "水之江梅", "高")), answer((2, "水之江梅", "中")),
    ])

    labels = await run_label(make_track("甲乙丙"), provider, tmp_path)

    assert labels == {1: "水之江梅", 2: "水之江梅"}
    assert len(provider.calls) == 2
    assert "只需回答这些 id：2,3" in provider.calls[1]["user"]


async def test_splits_long_episode_with_preceding_context(tmp_path):
    texts = [f"台词{i}" for i in range(1, 131)]
    provider = FakeProvider([
        answer(*((i, "未知", "高") for i in range(1, 121))),
        answer(*((i, "未知", "高") for i in range(121, 131))),
    ])

    await run_label(make_track(texts), provider, tmp_path)

    second = provider.calls[1]["user"]
    assert "台词106" in second and "台词105" not in second
    assert "只需回答这些 id：121,122" in second


class Exploding:
    async def complete(self, system, user, schema=None):
        raise LLMError("boom")


def enable(cfg, monkeypatch, provider):
    built = []

    def build(model_cfg, settings):
        built.append(model_cfg)
        return provider

    monkeypatch.setattr(speakers, "build_provider", build)
    cfg.speaker_labels.enabled = True
    return built


def graph():
    return ready_graph().model_copy(update={"nodes": sample_sources().nodes})


async def run_episode(cfg, script_provider):
    pipeline.run_ingest(cfg)
    pipeline.run_signals(cfg)
    return await pipeline.run_script(
        cfg, script_provider, episode=2, character_graph=graph(),
    )


class Labeller(FakeProvider):
    async def complete(self, system, user, schema=None):
        ids = user.rsplit("只需回答这些 id：", 1)[1].split()[0].split(",")
        self.responses.append(answer(*((int(i), "水之江梅", "高") for i in ids)))
        return await super().complete(system, user, schema)


async def test_labels_reach_prompt_and_cache(project, monkeypatch):  # noqa: F811
    labeller = Labeller([])
    built = enable(project, monkeypatch, labeller)
    writer = FakeProvider([fake_script_response()])
    project.llm.factual_review_enabled = False

    await run_episode(project, writer)

    assert built[0].model == "DeepSeek-Flash"
    assert "水之江梅（推测）" in writer.calls[0]["user"]
    cache = pipeline.Paths(project.root).speakers(2)
    assert cache in pipeline._script_inputs(pipeline.Paths(project.root), 2)
    rows = json.loads(cache.read_text(encoding="utf-8"))["lines"]
    assert rows[0]["speaker"] == "水之江梅" and rows[0]["text"]


async def test_hand_edited_cache_is_reused(project, monkeypatch):  # noqa: F811
    enable(project, monkeypatch, Labeller([]))
    project.llm.factual_review_enabled = False
    await run_episode(project, FakeProvider([fake_script_response()]))
    cache = pipeline.Paths(project.root).speakers(2)
    cache.write_text(
        cache.read_text(encoding="utf-8").replace("水之江梅", "手改的人"), encoding="utf-8",
    )
    enable(project, monkeypatch, Exploding())
    writer = FakeProvider([fake_script_response()])

    await pipeline.run_script(project, writer, episode=2, character_graph=graph())

    assert "手改的人（推测）" in writer.calls[0]["user"]


async def test_labelling_failure_warns_and_continues(project, monkeypatch):  # noqa: F811
    enable(project, monkeypatch, Exploding())
    project.llm.factual_review_enabled = False

    _, warnings = await run_episode(project, FakeProvider([fake_script_response()]))

    assert any("说话人标注失败" in warning for warning in warnings)
    assert not pipeline.Paths(project.root).speakers(2).exists()


def test_disabled_section_is_absent_from_script_slice(project):  # noqa: F811
    episode = project.episodes[0]
    assert "speaker_labels" not in slice_payload(project, "script", episode)
    project.speaker_labels.enabled = True
    assert "DeepSeek-Flash" in slice_payload(project, "script", episode)
