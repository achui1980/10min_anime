"""Project graph preparation: real generation, publication and freshness, offline IO."""

import asyncio
import hashlib
import json
import os

import httpx
import pytest

from tenmin import pipeline
from tenmin.character_graph import service
from tenmin.character_graph.cache import (
    RULES_VERSION,
    ContextIdentityWrite,
    write_context_identity,
)
from tenmin.character_graph.context import project_context
from tenmin.character_graph.models import (
    Citation,
    FactProposal,
    GraphProposal,
    SourceBundle,
    validate_graph,
)
from tenmin.character_graph.normalize import RoleProposal
from tenmin.character_graph.service import GraphPreparation
from tenmin.config import EpisodeConfig, ProjectConfig, ReviewerConfig
from tenmin.models import LLMScript
from tenmin.script.factual_models import GraphReviewResponse, PersistedReviewReport, ReviewResponse
from tenmin.script.llm import LLMTransportError
from tests.character_graph_fakes import sample_context, sample_sources, source
from tests.fakes import FakeProvider, FakeReporter
from tests.test_pipeline_factual_review import add_materials, draft


@pytest.fixture
def project(tmp_path):
    cfg = ProjectConfig(
        slug="test", show="测试", target_seconds=90, animeko_subject=554779,
        episodes=[EpisodeConfig(number=n, srt=f"E{n:02d}.srt", video=f"E{n:02d}.mp4")
                  for n in (1, 2)],
    ).bind_root(tmp_path)
    cfg.llm.budget_rewrite_rounds = 0
    for ep in cfg.episodes:
        add_materials(cfg, ep.number)
    return cfg


def ready_graph():
    return GraphPreparation(
        status="ready", context=sample_context(), identity=None, diagnostics=(),
        identity_write=ContextIdentityWrite(path=None, first_created=False),
    )


def install_preparation_spy(monkeypatch, prepared):
    calls = []

    async def prepare(cfg, *, on_event=None):
        calls.append(cfg.animeko_subject)
        return prepared

    monkeypatch.setattr(pipeline, "prepare_character_graph", prepare, raising=False)
    return calls


class ScriptProvider(FakeProvider):
    """Schema-routed responses; unexpected protocols fail rather than returning clean."""

    def __init__(self):
        super().__init__([])
        self.active = self.peak = 0

    async def complete(self, system, user, schema=None):
        if schema is LLMScript:
            marker = "集数：第 "
            episode = int(user.split(marker)[1].split(" 集")[0])
            value = draft(episode).model_dump(mode="json")
        elif schema in (GraphReviewResponse, ReviewResponse):
            value = {"issues": []}
        else:
            raise AssertionError(f"Unexpected schema: {schema}")
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(0)
            self.responses.append(value)
            return await super().complete(system, user, schema)
        finally:
            self.active -= 1


async def run_script_only_batch(project, provider=None, **kwargs):
    await pipeline.run_pipeline(project, provider or ScriptProvider(), only=["script"], **kwargs)
    paths = pipeline.Paths(project.root)
    return [PersistedReviewReport.model_validate_json(paths.script_review(ep.number).read_text())
            for ep in project.episodes if ep.has_source]


@pytest.mark.parametrize("concurrency", [1, 2, 4])
async def test_batch_prepares_graph_once_and_shares_snapshot(project, monkeypatch, concurrency):
    project.llm.script_concurrency = concurrency
    prepared = ready_graph()
    calls = install_preparation_spy(monkeypatch, prepared)
    provider = ScriptProvider()
    results = await run_script_only_batch(project, provider)
    assert calls == [project.animeko_subject]
    assert {r.character_graph_sha256 for r in results} == {prepared.context.graph_sha256}
    assert all(r.schema_version == 4 for r in results)
    assert provider.peak == min(2, concurrency)
    assert {c["schema"] for c in provider.calls} == {LLMScript, GraphReviewResponse}
    assert all("older_sister_of" in c["user"] for c in provider.calls)


async def test_direct_script_prepares_without_ingest_even_when_review_disabled(
    project, monkeypatch,
):
    project.llm.factual_review_enabled = False
    calls = install_preparation_spy(monkeypatch, ready_graph())
    provider = ScriptProvider()
    await pipeline.run_script(project, provider, 1)
    report = pipeline._load_matching_script_review(pipeline.Paths(project.root), 1)
    assert calls == [554779]
    assert report["schema_version"] == 4 and report["status"] == "disabled"
    assert report["character_graph_sha256"] == sample_context().graph_sha256
    assert [c["schema"] for c in provider.calls] == [LLMScript]


@pytest.mark.parametrize("status", ["fallback", "unbound", "ready"])
async def test_explicit_preparation_is_final_and_never_rewrites_identity(
    project, monkeypatch, status,
):
    prepared = ready_graph() if status == "ready" else GraphPreparation(
        status=status, context=None, identity=None, diagnostics=(),
        identity_write=ContextIdentityWrite(path=None, first_created=False),
    )
    calls = install_preparation_spy(monkeypatch, ready_graph())
    await pipeline.run_script(project, ScriptProvider(), 1, character_graph=prepared)
    assert calls == []
    assert not (project.root / ".config/character-graph.json").exists()
    report = pipeline._load_matching_script_review(pipeline.Paths(project.root), 1)
    assert report["schema_version"] == (4 if status == "ready" else 2)


async def test_no_script_or_no_active_sources_does_not_prepare(project, monkeypatch):
    calls = install_preparation_spy(monkeypatch, ready_graph())
    await pipeline.run_pipeline(project, None, only=["signals"])
    project.episodes = [EpisodeConfig(number=3)]
    warnings = await pipeline.run_pipeline(project, None, only=["script"])
    assert calls == []
    assert any("第 3 集" in w and "跳过" in w for w in warnings)
    assert not (project.root / "meta").exists()


@pytest.mark.parametrize("stage", ["audio", "timeline"])
async def test_media_preflight_failure_precedes_paid_graph_preparation(project, monkeypatch, stage):
    calls = install_preparation_spy(monkeypatch, ready_graph())

    def broken(*args, **kwargs):
        raise FileNotFoundError("media preflight")

    if stage == "audio":
        monkeypatch.setattr(pipeline, "preflight", broken)
    provider = ScriptProvider()
    with pytest.raises(FileNotFoundError):
        await pipeline.run_pipeline(project, provider, only=["script", stage])
    assert calls == [] and provider.calls == []


class GraphProvider(FakeProvider):
    def __init__(self, error=None):
        super().__init__([{"roles": []} for _ in range(4)])
        self.error = error
        self.attempts = 0
        self.closed = False

    async def complete(self, system, user, schema=None):
        assert schema is RoleProposal
        self.attempts += 1
        if self.error:
            raise self.error
        return await super().complete(system, user, schema)

    async def aclose(self):
        self.closed = True


def offline_service(monkeypatch, *, error=None, fetch_error=False):
    graph_provider = GraphProvider(error)
    factories, fetches, clients = [], [], []

    def factory(config, *, reviewer):
        factories.append((config, reviewer))
        return graph_provider, True

    async def fetch(subject, *, client, on_event):
        fetches.append(subject)
        sources = sample_sources()
        return type(sources).create(
            subject_id=subject, nodes=sources.nodes, records=sources.records,
        )

    def client_factory():
        async def handler(request):
            fetches.append(str(request.url))
            return httpx.Response(503)
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        clients.append(client)
        return client, True

    monkeypatch.setattr(service, "_make_provider", factory)
    monkeypatch.setattr(service, "_make_client", client_factory)
    if not fetch_error:
        monkeypatch.setattr(service, "fetch_sources", fetch)
    return graph_provider, factories, fetches, clients


async def test_cached_graph_and_missing_diagnostics_cost_zero_calls(project, monkeypatch):
    graph, factories, fetches, clients = offline_service(monkeypatch)
    provider = ScriptProvider()
    await run_script_only_batch(project, provider)
    assert graph.attempts == 1 and len(fetches) == 1
    assert graph.closed and clients[0].is_closed
    path = project.root / ".config/character-graph.json"
    original = path.read_bytes(), path.stat().st_mtime_ns
    for ep in (1, 2):
        pipeline.Paths(project.root).script_review(ep).unlink()
    for path_to_remove in (project.root / "meta").glob("*.diagnostics.json"):
        path_to_remove.unlink()
    provider = ScriptProvider()
    reporter = FakeReporter()
    await pipeline.run_pipeline(project, provider, only=["script"], reporter=reporter)
    assert provider.calls == [] and len(factories) == len(fetches) == 1
    assert (path.read_bytes(), path.stat().st_mtime_ns) == original
    assert reporter.calls.count(("stage_skip", "script")) == 2


async def test_first_upgrade_preserves_old_script_then_context_change_reruns_all(
    project, monkeypatch,
):
    project.animeko_subject = None
    await run_script_only_batch(project)
    paths = pipeline.Paths(project.root)
    old = {n: (paths.script(n).read_bytes(), paths.script(n).stat().st_mtime_ns)
           for n in (1, 2)}
    project.animeko_subject = 554779
    offline_service(monkeypatch)
    provider = ScriptProvider()
    warnings = await pipeline.run_pipeline(project, provider, only=["script"])
    identity = project.root / ".config/character-graph.json"
    assert provider.calls == [] and identity.stat().st_mtime_ns == 0
    assert any("--force" in w for w in warnings)
    assert {n: (paths.script(n).read_bytes(), paths.script(n).stat().st_mtime_ns)
            for n in (1, 2)} == old
    # A translated name changes the actual context digest, without touching config slices.
    pipeline._write_json(paths.glossary, json.dumps({"水之江梅": "梅同学"}))
    os.utime(paths.glossary, ns=(0, 0))
    project.llm.script_concurrency = 2
    provider = ScriptProvider()
    reports = await run_script_only_batch(project, provider)
    assert len(provider.calls) == 4 and provider.peak == 2
    assert all(r.schema_version == 4 for r in reports)
    assert len({r.character_graph_sha256 for r in reports}) == 1
    assert reports[0].character_graph_sha256 != sample_context().graph_sha256


async def test_unbinding_invalidates_once_and_never_creates_clients(project, monkeypatch):
    graph, factories, fetches, clients = offline_service(monkeypatch)
    await run_script_only_batch(project)
    project.animeko_subject = None
    provider = ScriptProvider()
    reports = await run_script_only_batch(project, provider)
    assert len(provider.calls) == 4
    assert all(r.schema_version == 2 for r in reports)
    identity = project.root / ".config/character-graph.json"
    assert json.loads(identity.read_text())["status"] == "unbound"
    stamp = identity.stat().st_mtime_ns
    provider = ScriptProvider()
    await run_script_only_batch(project, provider)
    assert provider.calls == [] and identity.stat().st_mtime_ns == stamp
    assert len(factories) == len(fetches) == len(clients) == graph.attempts == 1


async def test_two_failures_fall_back_once_and_still_deliver(project, monkeypatch):
    graph, factories, fetches, clients = offline_service(monkeypatch, fetch_error=True)
    provider = ScriptProvider()
    reporter = FakeReporter()
    warnings = await pipeline.run_pipeline(
        project, provider, only=["script", "docgen"], reporter=reporter,
    )
    assert (len(fetches), graph.attempts, len(factories)) == (2, 0, 0)
    assert clients[0].is_closed
    assert all(pipeline.Paths(project.root).narration(n).is_file() for n in (1, 2))
    assert all(c["schema"] in (LLMScript, ReviewResponse) for c in provider.calls)
    fallback = [w for w in warnings if "本次未使用人物图谱，已回退原流程" in w]
    assert len(fallback) == 1 and "554779" in fallback[0] and "attempt=2/2" in fallback[0]
    assert any("attempt=2/2" in str(c) for c in reporter.calls)


@pytest.mark.parametrize("error", [OSError("disk"), RuntimeError("bug"), asyncio.CancelledError()])
async def test_unexpected_error_and_cancellation_propagate_before_generation(
    project, monkeypatch, error,
):
    graph, _, _, clients = offline_service(monkeypatch, error=error)
    provider = ScriptProvider()
    with pytest.raises(type(error)):
        await pipeline.run_pipeline(project, provider, only=["script"])
    assert graph.closed and clients[0].is_closed
    assert provider.calls == [] and not pipeline.Paths(project.root).script(1).exists()


async def test_graph_client_and_normal_reviewer_have_separate_ownership(project, monkeypatch):
    project.llm.factual_reviewer = ReviewerConfig(model="independent")
    graph, selections, _, _ = offline_service(monkeypatch)
    reviewer = FakeProvider([{"issues": []}, {"issues": []}])
    closes = []

    async def close():
        closes.append(True)

    reviewer.aclose = close
    monkeypatch.setattr("tenmin.script.llm.build_reviewer_provider", lambda *a: reviewer)
    await pipeline.run_script(project, ScriptProvider(), 1)
    assert graph.closed and closes == [True]
    assert selections[0][1] is True and selections[0][0].model == "independent"
    report = pipeline._load_matching_script_review(pipeline.Paths(project.root), 1)
    assert report["schema_version"] == 4 and report["reviewer_model"] == "independent"
    await pipeline.run_script(project, ScriptProvider(), 2, reviewer=reviewer)
    assert closes == [True]  # injected reviewer stays caller-owned


async def test_never_bound_keeps_legacy_prompt_report_and_inputs(project, monkeypatch):
    project.animeko_subject = None
    _, factories, fetches, clients = offline_service(monkeypatch)
    provider = ScriptProvider()
    await pipeline.run_script(project, provider, 1)
    paths = pipeline.Paths(project.root)
    assert not factories and not fetches and not clients
    assert not (project.root / ".config/character-graph.json").exists()
    assert pipeline._script_inputs(paths, 1) == [
        paths.dialogue(1), paths.signals(1), paths.glossary,
    ]
    artifacts = [paths.script(1), paths.script_review_drafts(1), paths.script_review(1)]
    values = [hashlib.sha256(p.read_bytes()).hexdigest() for p in artifacts]
    values += [hashlib.sha256(c["user"].encode()).hexdigest() for c in provider.calls]
    # Captured from workspace bytes before pipeline integration.
    assert values == LEGACY_DIGESTS


LEGACY_DIGESTS = [
    "23e91b20f1dae1a8dc7c6403443c2ed7cc68c13efb0931ff75b8f906d7dde135",
    "9aa5a77f5e5e8250d7a80c1d94c9a7f2331c51e7c89c5b9c83b38afe743646dd",
    "c1a3e0a64bfb3ec9d985b7facf9a612c3cd3c0793c83132567da691f3874b931",
    "73e1f2a7f82e739822e05d077cce21a898d325b666849b4d8f0b558f381eb60c",
    "b1cabe4d6626ee5ce57fb5aed91319487ebe3310df3f6c5e63f8f82dd39c95db",
]


def test_only_context_identity_is_an_extra_freshness_input(project):
    paths = pipeline.Paths(project.root)
    identity = write_context_identity(
        project.root, status="ready", subject_id=554779, rules_version=RULES_VERSION,
        context_sha256=sample_context().graph_sha256,
    ).path
    assert pipeline._script_inputs(paths, 1) == [
        paths.dialogue(1), paths.signals(1), paths.glossary, identity,
    ]


async def test_prepares_after_all_preflights_before_first_freshness_check(project, monkeypatch):
    events = []
    prepared = ready_graph()
    original_fresh = pipeline._is_fresh

    def preflight(video, *args, **kwargs):
        events.append(video.name)

    async def prepare(cfg, *, on_event):
        assert events == ["E01.mp4", "E02.mp4"]
        events.append("prepared")
        return prepared

    def fresh(outputs, inputs):
        assert "prepared" in events
        events.append("freshness")
        return original_fresh(outputs, inputs)

    def audio(cfg, episode, **kwargs):
        assert pipeline.Paths(cfg.root).script(episode).is_file()

    monkeypatch.setattr(pipeline, "preflight", preflight)
    monkeypatch.setattr(pipeline, "prepare_character_graph", prepare)
    monkeypatch.setattr(pipeline, "_is_fresh", fresh)
    monkeypatch.setattr(pipeline, "run_audio", audio)
    await pipeline.run_pipeline(project, ScriptProvider(), only=["script", "audio"])
    assert events[:4] == ["E01.mp4", "E02.mp4", "prepared", "freshness"]


@pytest.mark.parametrize("change", ["subject", "rules"])
async def test_new_binding_or_rules_invalidates_all_episodes_once(project, monkeypatch, change):
    graph, factories, fetches, _ = offline_service(monkeypatch)
    await run_script_only_batch(project)
    if change == "subject":
        project.animeko_subject = 554780
    else:
        monkeypatch.setattr(service, "RULES_VERSION", service.RULES_VERSION + 1)
    provider = ScriptProvider()
    reports = await run_script_only_batch(project, provider)
    assert len(provider.calls) == 4 and graph.attempts == len(factories) == 2
    assert len(fetches) == (2 if change == "subject" else 1)
    assert {r.character_graph_subject_id for r in reports} == {project.animeko_subject}
    provider = ScriptProvider()
    await run_script_only_batch(project, provider)
    assert provider.calls == [] and graph.attempts == 2


async def test_ready_fallback_ready_switches_invalidate_but_repeated_failure_does_not(
    project, monkeypatch,
):
    offline_service(monkeypatch)
    working_fetch = service.fetch_sources
    await run_script_only_batch(project)
    for name in ("character-graph-554779.json", "character-graph-554779.sources.json"):
        (project.root / "meta" / name).unlink()

    async def broken(*args, **kwargs):
        raise service.GraphFetchError("list", 1, 2)

    monkeypatch.setattr(service, "fetch_sources", broken)
    provider = ScriptProvider()
    reports = await run_script_only_batch(project, provider)
    assert len(provider.calls) == 4 and all(r.schema_version == 2 for r in reports)
    identity = project.root / ".config/character-graph.json"
    assert json.loads(identity.read_text())["status"] == "fallback"
    stamp = identity.stat().st_mtime_ns
    provider = ScriptProvider()
    await run_script_only_batch(project, provider)
    assert provider.calls == [] and identity.stat().st_mtime_ns == stamp
    monkeypatch.setattr(service, "fetch_sources", working_fetch)
    provider = ScriptProvider()
    reports = await run_script_only_batch(project, provider)
    assert len(provider.calls) == 4 and all(r.schema_version == 4 for r in reports)


async def test_force_uses_graph_cache_without_refreshing_sources(project, monkeypatch):
    graph, factories, fetches, _ = offline_service(monkeypatch)
    await run_script_only_batch(project)
    provider = ScriptProvider()
    await run_script_only_batch(project, provider, force=True)
    assert len(provider.calls) == 4
    assert graph.attempts == len(factories) == len(fetches) == 1


async def test_direct_script_reports_missing_roles_without_duplicate_service_attempts(
    project, monkeypatch,
):
    graph, factories, _, clients = offline_service(monkeypatch, error=LLMTransportError("offline"))
    _, warnings = await pipeline.run_script(project, ScriptProvider(), 1)
    assert graph.attempts == 2 and len(factories) == 1 and clients[0].is_closed
    assert sum("身份（role）未提取" in w for w in warnings) == 1
    assert not (project.root / "meta/character-graph-554779.json").exists()
    saved = json.loads(pipeline.Paths(project.root).script_warnings(1).read_text())
    assert saved["warnings"] == warnings
    report = pipeline._load_matching_script_review(pipeline.Paths(project.root), 1)
    assert report["schema_version"] == 4


async def test_identity_write_failure_propagates_before_any_script_api(project, monkeypatch):
    offline_service(monkeypatch)

    def broken(*args, **kwargs):
        raise OSError("identity disk full")

    monkeypatch.setattr(service, "write_context_identity", broken)
    provider = ScriptProvider()
    with pytest.raises(OSError, match="identity disk full"):
        await pipeline.run_pipeline(project, provider, only=["script"])
    assert provider.calls == []


async def test_script_prompt_gets_auto_discovered_aliases(project, monkeypatch):
    sources = sample_sources()
    record = source(133203, "summary", "学生会书记。", "/summary")
    sources = SourceBundle.create(
        subject_id=sources.subject_id, nodes=sources.nodes, records=(record,),
    )
    graph = validate_graph(GraphProposal(facts=(FactProposal(
        character_id=133203, predicate="role", value="学生会书记",
        citations=(Citation(source_id=record.id, quote="学生会书记"),),
    ),), relations=(), dispositions=()), sources)
    prepared = GraphPreparation(
        status="ready", context=project_context(graph, {}), nodes=graph.nodes,
        identity=None, diagnostics=(),
        identity_write=ContextIdentityWrite(path=None, first_created=False),
    )
    path = pipeline.Paths(project.root).dialogue(1)
    path.write_text(path.read_text().replace("对白0：", "书记："))
    provider = ScriptProvider()
    _, warnings = await pipeline.run_script(project, provider, 1, character_graph=prepared)
    assert "- 书记 → 水之江梅" in provider.calls[0]["user"]
    assert "自动别名：水之江梅 ← 书记" in warnings
    assert project.aliases == {}
