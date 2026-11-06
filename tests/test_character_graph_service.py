"""Offline preparation contract: bounded calls, evidence, cache and ownership."""

import asyncio
import json
import os
from types import SimpleNamespace

import pytest

from tenmin.character_graph import service
from tenmin.character_graph.cache import (
    GraphCache,
    digest,
    load_graph_cache,
    write_context_identity,
)
from tenmin.character_graph.context import project_context
from tenmin.character_graph.models import GraphProposal, validate_graph
from tenmin.config import LLMConfig, ProjectConfig, ReviewerConfig
from tenmin.script.llm import LLMConfigurationError, LLMSchemaError, LLMTransportError, LLMUsage

from .character_graph_fakes import sample_sources, sister_proposal


async def test_concurrent_contract_failure_keeps_request_stage_and_attempt(tmp_path, monkeypatch):
    import httpx

    from tests.character_graph_fakes import graph_responses

    cfg = ProjectConfig(show="test", slug="test", animeko_subject=554779).bind_root(tmp_path)
    payloads = graph_responses()
    url = "https://next.bgm.tv/p1/characters/133203/relations"
    payloads[url]["data"][0]["relation"] = {}
    events = []
    second_relation = asyncio.Event()
    later_detail = asyncio.Event()
    relation_calls = 0

    async def respond(request):
        nonlocal relation_calls
        if request.url.path == "/v2/characters/133203":
            await second_relation.wait()
        if request.url.path == "/v2/characters/160280":
            later_detail.set()
        if str(request.url) == url:
            relation_calls += 1
            if relation_calls == 2:
                second_relation.set()
                await later_detail.wait()
        return httpx.Response(200, json=payloads[str(request.url)])

    client = httpx.AsyncClient(transport=httpx.MockTransport(respond))
    monkeypatch.setattr(service, "_make_client", lambda: (client, True))
    result = await service.prepare_character_graph(cfg, on_event=events.append)
    assert result.status == "fallback" and client.is_closed
    assert "stage=relations attempt=2/2" in result.diagnostics[-1]
    assert "code=invalid_relation_label" in result.diagnostics[-1]


async def test_provider_factory_failure_does_not_inherit_http_attempt(tmp_path, monkeypatch):
    import httpx

    from tests.character_graph_fakes import graph_transport

    cfg = ProjectConfig(show="test", slug="test", animeko_subject=554779).bind_root(tmp_path)
    transport, _ = graph_transport(fail_first_detail_id=133203)
    client = httpx.AsyncClient(transport=transport)
    monkeypatch.setattr(service, "_make_client", lambda: (client, True))

    def fail(*args, **kwargs):
        raise LLMConfigurationError("missing_key")

    monkeypatch.setattr(service, "_make_provider", fail)
    result = await service.prepare_character_graph(cfg)
    assert result.status == "fallback" and client.is_closed
    assert "stage=normalize attempt=0/2" in result.diagnostics[-1]


def bad_quote():
    data = sister_proposal().model_dump(mode="json")
    data["facts"][0]["citations"][0]["quote"] = "无此引文"
    return GraphProposal.model_validate(data)


class FakeProvider:
    def __init__(self, proposals):
        self.proposals = iter(proposals)
        self.calls = []
        self.last_usage = None
        self.closed = False

    async def complete(self, system, user, schema):
        self.calls.append((system, user, schema))
        self.last_usage = LLMUsage(prompt_tokens=10 * len(self.calls), requests=1)
        value = next(self.proposals)
        if isinstance(value, BaseException):
            raise value
        return value

    async def aclose(self):
        self.closed = True


@pytest.fixture
def configured_service(tmp_path, monkeypatch):
    def configure(proposals=None, *, reviewer=None, fetch_error=None, owned=True):
        cfg = ProjectConfig(show="test", slug="test", animeko_subject=554779,
                            llm=LLMConfig(factual_review_enabled=False,
                                          factual_reviewer=reviewer)).bind_root(tmp_path)
        provider = FakeProvider(proposals or [sister_proposal()])
        selections, fetches, clients = [], [], []

        def make_provider(config, *, reviewer):
            selections.append((config, reviewer))
            return provider, owned

        def make_client():
            class Client:
                closed = False

                async def aclose(self):
                    self.closed = True
            client = Client()
            clients.append(client)
            return client, owned

        async def fetch(subject_id, *, client, on_event=None):
            fetches.append(subject_id)
            if fetch_error:
                raise fetch_error
            return sample_sources()

        monkeypatch.setattr(service, "_make_provider", make_provider)
        monkeypatch.setattr(service, "_make_client", make_client)
        monkeypatch.setattr(service, "fetch_sources", fetch)
        return SimpleNamespace(
            cfg=cfg, provider=provider, selections=selections, fetches=fetches, clients=clients,
            prepare=lambda: service.prepare_character_graph(cfg),
            success_cache=tmp_path / "meta/character-graph-554779.json",
            usage_path=tmp_path / "meta/character-graph-554779.usage.json",
        )
    return configure


async def test_second_contract_failure_falls_back_and_keeps_usage(configured_service, caplog):
    run = configured_service([bad_quote(), bad_quote()])
    result = await run.prepare()
    assert result.status == "fallback" and result.context is None
    assert len(run.provider.calls) == 2
    assert not run.success_cache.exists()
    assert "本次未使用人物图谱，已回退原流程" in caplog.text
    calls = json.loads(run.usage_path.read_text())["calls"]
    assert [c["prompt_tokens"] for c in calls] == [10, 20]
    assert all(c["ok"] and c["round"] == "character_graph" for c in calls)
    assert len(result.diagnostics) == 2


async def test_second_attempt_repairs_with_sources_and_finite_feedback(configured_service):
    run = configured_service([bad_quote(), sister_proposal()])
    result = await run.prepare()
    assert result.status == "ready"
    assert len(run.provider.calls) == 2
    assert all(c[2] is GraphProposal for c in run.provider.calls)
    assert "quote_mismatch" in run.provider.calls[1][1]
    assert "无此引文" not in run.provider.calls[1][1]
    assert "梅の姉。" in run.provider.calls[1][1]
    assert "剧透内容" not in run.provider.calls[1][1]
    assert run.success_cache.is_file()
    assert run.provider.closed and run.clients[0].closed


async def test_unbound_has_no_factories_network_or_files(configured_service, tmp_path):
    run = configured_service()
    run.cfg.animeko_subject = None
    result = await run.prepare()
    assert result.status == "unbound" and result.context is None
    assert result.identity_write.path is None
    assert not run.selections and not run.fetches and not run.clients
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("reviewer", [None, ReviewerConfig(model="independent")])
async def test_selection_is_reviewer_first_and_dedicated(configured_service, reviewer):
    run = configured_service(reviewer=reviewer)
    result = await run.prepare()
    config, is_reviewer = run.selections[0]
    assert result.status == "ready"
    assert is_reviewer == (reviewer is not None)
    assert config.model == ("independent" if reviewer else "MiniMax-M3")
    assert config.max_attempts == config.transport_max_attempts == 1
    original = reviewer or run.cfg.llm
    assert original.max_attempts == 3 and original.transport_max_attempts == 4


async def test_cache_hit_reprojects_current_glossary_without_clients(configured_service):
    run = configured_service()
    run.cfg.glossary = {"水之江梅": "初始手写名"}
    first = await run.prepare()
    original_cache = run.success_cache.read_bytes()
    cache = json.loads(original_cache)
    graph = validate_graph(sister_proposal(), sample_sources())
    canonical_digest = project_context(graph, {}).graph_sha256
    assert cache["context_sha256"] == canonical_digest
    assert cache["context_sha256"] != cache["graph_sha256"]
    assert cache["context_sha256"] != first.context.graph_sha256
    run.cfg.glossary = {"水之江梅": "新译名"}
    run.selections.clear()
    run.fetches.clear()
    run.clients.clear()
    second = await run.prepare()
    assert second.status == "ready" and "新译名" in second.context.prompt_block
    assert second.context.graph_sha256 != first.context.graph_sha256
    assert run.success_cache.read_bytes() == original_cache
    assert load_graph_cache(run.success_cache, first.identity) is not None
    assert not run.selections and not run.fetches and not run.clients


@pytest.mark.parametrize("damage", ["missing", "tampered", "graph_digest"])
async def test_context_commitment_corruption_rejects_success_cache(configured_service, damage):
    run = configured_service([sister_proposal(), sister_proposal()])
    first = await run.prepare()
    payload = json.loads(run.success_cache.read_text())
    if damage == "missing":
        payload.pop("context_sha256", None)
    elif damage == "tampered":
        payload["context_sha256"] = "0" * 64
    else:
        payload["context_sha256"] = payload["graph_sha256"]
    run.success_cache.write_text(json.dumps(payload))
    assert load_graph_cache(run.success_cache, first.identity) is None
    assert (await run.prepare()).status == "ready"
    assert len(run.provider.calls) == 2 and len(run.fetches) == 1


@pytest.mark.parametrize("error", [LLMTransportError("offline"), RuntimeError("bug"),
                                  OSError("disk"), asyncio.CancelledError()])
async def test_expected_fallback_unknown_and_cancel_propagate_and_close(configured_service, error):
    run = configured_service([error, error])
    if isinstance(error, LLMTransportError):
        assert (await run.prepare()).status == "fallback"
        assert len(run.provider.calls) == 2
    else:
        with pytest.raises(type(error)):
            await run.prepare()
    assert run.provider.closed and run.clients[0].closed


async def test_injected_shared_resources_are_not_closed(configured_service):
    run = configured_service(owned=False)
    assert (await run.prepare()).status == "ready"
    assert not run.provider.closed and not run.clients[0].closed


@pytest.mark.parametrize("change", ["model", "rules", "subject", "sampling", "api_type"])
async def test_identity_change_rebuilds_but_compatible_sources_reused(
    configured_service, monkeypatch, change,
):
    run = configured_service([sister_proposal(), sister_proposal()])
    first = await run.prepare()
    if change == "model":
        run.cfg.llm.model = "new-model"
    elif change == "rules":
        monkeypatch.setattr(service, "RULES_VERSION", service.RULES_VERSION + 1)
    elif change == "subject":
        run.cfg.animeko_subject = 554780

        async def fetch(subject_id, **kwargs):
            run.fetches.append(subject_id)
            sources = sample_sources()
            return type(sources).create(subject_id=subject_id, nodes=sources.nodes,
                                        records=sources.records)
        monkeypatch.setattr(service, "fetch_sources", fetch)
    elif change == "sampling":
        run.cfg.llm.temperature = 0.7
    else:
        run.cfg.llm.factual_reviewer = ReviewerConfig(
            provider="openai_compatible", model=run.cfg.llm.model,
            api_type="responses", base_url="https://model.test/v1",
        )
    second = await run.prepare()
    assert second.status == "ready" and first.identity != second.identity
    assert len(run.provider.calls) == 2
    assert len(run.fetches) == (2 if change == "subject" else 1)


async def test_operational_configuration_does_not_invalidate_success(configured_service):
    run = configured_service()
    first = await run.prepare()
    run.cfg.llm.timeout_seconds = 42
    run.cfg.llm.max_attempts = 9
    run.cfg.llm.transport_max_attempts = 7
    run.cfg.llm.factual_review_enabled = True
    second = await run.prepare()
    assert first.identity == second.identity
    assert len(run.provider.calls) == 1 and len(run.fetches) == 1


@pytest.mark.parametrize("damage", ["json", "source_digest", "graph_digest", "quote",
                                    "backfilled_source", "coverage", "node"])
async def test_corrupted_success_never_trusts_verified_labels(configured_service, damage):
    run = configured_service([sister_proposal(), sister_proposal()])
    await run.prepare()
    payload = json.loads(run.success_cache.read_text())
    if damage == "json":
        run.success_cache.write_text("{")
    else:
        if damage == "source_digest":
            payload["source_sha256"] = "0" * 64
        elif damage == "graph_digest":
            payload["graph_sha256"] = "0" * 64
        elif damage == "coverage":
            payload["graph"]["dispositions"] = []
        elif damage == "node":
            payload["graph"]["nodes"][0]["name"] = "invented"
        else:
            citation = payload["graph"]["facts"][0]["citations"][0]
            if damage == "quote":
                citation["quote"] = "无此引文"
            else:
                citation["source"]["text"] = "invented"
        if damage not in {"source_digest", "graph_digest"}:
            payload["graph_sha256"] = digest(payload["graph"])
        run.success_cache.write_text(json.dumps(payload))
    assert (await run.prepare()).status == "ready"
    assert len(run.provider.calls) == 2 and len(run.fetches) == 1


@pytest.mark.parametrize("damage", ["complete", "schema", "subject", "digest", "inventory"])
async def test_incomplete_or_incompatible_sources_refetched(configured_service, damage):
    run = configured_service([sister_proposal(), sister_proposal()])
    await run.prepare()
    run.success_cache.unlink()
    path = run.success_cache.with_suffix(".sources.json")
    payload = json.loads(path.read_text())
    if damage == "complete":
        payload["complete"] = False
    elif damage == "schema":
        payload["schema_version"] += 1
    elif damage == "subject":
        payload["subject_id"] = 1
    elif damage == "digest":
        payload["source_sha256"] = "0" * 64
    else:
        payload["sources"]["records"].pop()
        payload["source_sha256"] = digest(payload["sources"])
    path.write_text(json.dumps(payload))
    assert (await run.prepare()).status == "ready"
    assert len(run.fetches) == 2


async def test_failed_refresh_does_not_overwrite_old_success(configured_service):
    run = configured_service([sister_proposal(), bad_quote(), bad_quote()])
    await run.prepare()
    before = run.success_cache.read_bytes()
    run.cfg.llm.model = "replacement"
    assert (await run.prepare()).status == "fallback"
    assert run.success_cache.read_bytes() == before


async def test_missing_usage_is_null_not_zero(configured_service, monkeypatch):
    run = configured_service()

    async def complete(*args):
        return sister_proposal()
    monkeypatch.setattr(run.provider, "complete", complete)
    await run.prepare()
    call = json.loads(run.usage_path.read_text())["calls"][0]
    assert all(call[field] is None for field in (
        "prompt_tokens", "completion_tokens", "cached_tokens", "requests",
    ))


@pytest.mark.parametrize("error", [LLMSchemaError("unsafe model output"),
                                  LLMConfigurationError("missing key")])
async def test_model_errors_remain_bounded_and_failed_usage_saved(configured_service, error):
    run = configured_service([error, error])
    assert (await run.prepare()).status == "fallback"
    calls = json.loads(run.usage_path.read_text())["calls"]
    assert len(calls) == 2 and not any(c["ok"] for c in calls)
    assert "unsafe model output" not in run.usage_path.with_suffix(".json").read_text()


@pytest.mark.parametrize("error", [OSError("disk"), RuntimeError("bug"), asyncio.CancelledError()])
async def test_fetch_unknown_and_cancel_close_client_without_provider(configured_service, error):
    run = configured_service(fetch_error=error)
    with pytest.raises(type(error)):
        await run.prepare()
    assert run.clients[0].closed and not run.selections


async def test_real_http_exhaustion_is_two_requests_no_model(
    configured_service, monkeypatch, caplog,
):
    import httpx

    from tenmin.character_graph.sources import fetch_sources

    run = configured_service()
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503)
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(service, "fetch_sources", fetch_sources)
    monkeypatch.setattr(service, "_make_client", lambda: (client, True))
    assert (await run.prepare()).status == "fallback"
    assert len(calls) == 2 and not run.selections
    assert client.is_closed
    assert "stage=list attempt=2/2" in caplog.text


def test_context_identity_mtime_transitions_and_tombstone(tmp_path):
    def write(status, subject_id=554779, sha=None):
        return write_context_identity(tmp_path, status=status, subject_id=subject_id,
                                      rules_version=1, context_sha256=sha)
    assert write("unbound", None).path is None
    first = write("ready", sha="a" * 64)
    assert first.first_created and first.path.stat().st_mtime_ns == 0
    assert not write("ready", sha="a" * 64).first_created
    assert first.path.stat().st_mtime_ns == 0
    fallback = write("fallback")
    mtime = fallback.path.stat().st_mtime_ns
    assert mtime > 0
    assert write("fallback").path.stat().st_mtime_ns == mtime
    tombstone = write("unbound", None)
    new_mtime = tombstone.path.stat().st_mtime_ns
    assert new_mtime > mtime
    assert write("unbound", None).path.stat().st_mtime_ns == new_mtime
    assert json.loads(tombstone.path.read_text()) == {
        "status": "unbound", "subject_id": None, "rules_version": 1, "context_sha256": None,
    }


async def test_service_owns_identity_for_ready_fallback_unbound(configured_service):
    run = configured_service([sister_proposal(), bad_quote(), bad_quote()])
    first = await run.prepare()
    assert first.identity_write.first_created
    path = first.identity_write.path
    payload = json.loads(path.read_text())
    assert payload["context_sha256"] == first.context.graph_sha256
    assert payload["status"] == "ready" and path.stat().st_mtime_ns == 0
    run.cfg.llm.model = "new"
    assert (await run.prepare()).status == "fallback"
    assert json.loads(path.read_text())["context_sha256"] is None
    run.cfg.animeko_subject = None
    assert (await run.prepare()).status == "unbound"
    assert json.loads(path.read_text())["status"] == "unbound"


async def test_accumulated_glossary_and_manual_priority(configured_service, tmp_path):
    run = configured_service()
    folder = tmp_path / "zh"
    folder.mkdir()
    (folder / "glossary.json").write_text(json.dumps({"水之江梅": "累积名"}))
    assert "累积名" in (await run.prepare()).context.prompt_block
    run.cfg.glossary["水之江梅"] = "手写名"
    assert "手写名" in (await run.prepare()).context.prompt_block
    assert len(run.provider.calls) == 1


async def test_write_failures_propagate_after_resources_closed(configured_service, monkeypatch):
    run = configured_service()
    original = service.atomic.write_text

    def write(path, text):
        if path.name.endswith(".usage.json"):
            raise OSError("full disk")
        original(path, text)
    monkeypatch.setattr(service.atomic, "write_text", write)
    with pytest.raises(OSError, match="full disk"):
        await run.prepare()
    assert run.provider.closed and run.clients[0].closed
    assert not run.success_cache.exists()


def test_cache_read_oserror_propagates(tmp_path, monkeypatch):
    from pathlib import Path

    path = tmp_path / "cache.json"
    path.write_text("{}")

    def read(*args, **kwargs):
        raise PermissionError("denied")
    monkeypatch.setattr(Path, "read_text", read)
    with pytest.raises(PermissionError):
        load_graph_cache(path, None)


async def test_context_is_immutable_and_preparation_status_validated(configured_service):
    from pydantic import ValidationError

    run = configured_service()
    result = await run.prepare()
    with pytest.raises(ValidationError):
        result.context.prompt_block = "changed"
    with pytest.raises(ValidationError):
        service.GraphPreparation(status="fallback", context=result.context, identity=None,
                                 diagnostics=(), identity_write=result.identity_write)


async def test_relation_contract_fetch_exhaustion_has_attempt_and_stage(
    configured_service, monkeypatch, caplog,
):
    from tenmin.character_graph.models import GraphContractError

    run = configured_service()

    async def fetch(subject_id, *, on_event, **kwargs):
        from tenmin.character_graph.sources import GraphRequestContractError

        on_event("character_graph subject=554779 stage=relations character=1 attempt=1/2")
        on_event("character_graph subject=554779 stage=relations character=1 attempt=2/2")
        raise GraphRequestContractError(
            GraphContractError("relation_coverage_gap"), "relations", 1, 2,
        )
    monkeypatch.setattr(service, "fetch_sources", fetch)
    assert (await run.prepare()).status == "fallback"
    assert "stage=relations attempt=2/2" in caplog.text


def test_cache_round_trip_retains_diagnostic_only_conflicts(tmp_path):
    from tenmin.character_graph.cache import save_graph_cache
    from tenmin.character_graph.models import Citation, FactProposal, SourceBundle

    sources = sample_sources()
    proposal = sister_proposal()
    # A value supported as text but not as a definite gender stays diagnostic-only.
    from .character_graph_fakes import source
    gender = source(text="性别男")
    sources = SourceBundle.create(subject_id=sources.subject_id, nodes=sources.nodes,
                                   records=(gender, *sources.records[1:]))
    proposal = proposal.model_copy(update={"facts": (FactProposal(
        character_id=133203, predicate="gender", value="男",
        citations=(Citation(source_id=gender.id, quote="性别男"),),
    ),), "unknowns": ("unmapped label",)})
    graph = validate_graph(proposal, sources)
    identity = service._identity(554779, LLMConfig())
    cache = GraphCache(identity=identity, sources=sources, graph=graph,
                       source_sha256=digest(sources.model_dump(mode="json")),
                       graph_sha256=digest(graph.model_dump(mode="json")),
                       context_sha256=project_context(graph, {}).graph_sha256)
    path = tmp_path / "cache.json"
    save_graph_cache(path, cache)
    assert load_graph_cache(path, identity) == cache
    assert not cache.graph.facts
    assert {d.code for d in cache.graph.diagnostics} == {"unknown_gender", "proposal_unknown"}


def test_nonregular_cache_is_not_read(tmp_path):
    path = tmp_path / "pipe"
    os.mkfifo(path)
    assert load_graph_cache(path, None) is None


def test_nonfinite_json_cache_is_a_miss(tmp_path):
    from tenmin.character_graph.cache import read_json

    path = tmp_path / "bad.json"
    path.write_text('{"bad":NaN}')
    assert read_json(path) is None


@pytest.mark.parametrize("reviewer", [False, True])
@pytest.mark.parametrize("response_kind", ["http_failure", "schema_failure"])
async def test_production_factory_does_not_stack_real_provider_requests(
    tmp_path, monkeypatch, reviewer, response_kind,
):
    import httpx
    from pydantic import SecretStr

    from tenmin.config import Settings
    from tenmin.script.llm import OpenAICompatibleProvider

    requests, providers, configs = [], [], []

    def handler(request):
        requests.append(request)
        if response_kind == "schema_failure":
            data = {"choices": [{"delta": {"content": '{"invalid":true}'},
                                 "finish_reason": "stop"}]}
            return httpx.Response(200, text=f"data: {json.dumps(data)}\n\ndata: [DONE]\n\n",
                                  headers={"content-type": "text/event-stream"})
        return httpx.Response(503, text="offline")

    def factory(config, settings):
        configs.append(config)
        provider = OpenAICompatibleProvider(
            api_key=settings.openai_compatible_api_key.get_secret_value(),
            model=config.model, base_url=config.base_url,
            max_attempts=config.max_attempts,
            transport_max_attempts=config.transport_max_attempts,
        )
        provider._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        providers.append(provider)
        return provider

    async def fetch(*args, **kwargs):
        return sample_sources()

    selected = {"provider": "openai_compatible", "model": "offline",
                "base_url": "https://model.test/v1"}
    llm = LLMConfig(**selected)
    if reviewer:
        llm.factual_reviewer = ReviewerConfig(**selected)
    cfg = ProjectConfig(show="test", slug="test", animeko_subject=554779,
                        llm=llm).bind_root(tmp_path)
    monkeypatch.setattr(service, "fetch_sources", fetch)
    monkeypatch.setattr(service, "Settings", lambda: Settings(
        _env_file=None, openai_compatible_api_key=SecretStr("fake"),
    ))
    factory_name = "build_reviewer_provider" if reviewer else "build_provider"
    monkeypatch.setattr(service, factory_name, factory)
    result = await service.prepare_character_graph(cfg)
    assert result.status == "fallback"
    assert len(requests) == 2 and len(providers) == 1
    assert configs[0].max_attempts == configs[0].transport_max_attempts == 1
    assert providers[0]._client is None  # Real aclose released its owned transport.


async def test_sidecars_are_published_before_success_cache(configured_service, monkeypatch):
    run = configured_service()
    writes = []
    original = service.atomic.write_text

    def write(path, text, **kwargs):
        writes.append(path.name)
        original(path, text, **kwargs)
    monkeypatch.setattr(service.atomic, "write_text", write)
    assert (await run.prepare()).status == "ready"
    assert writes[:4] == [
        "character-graph-554779.sources.json", "character-graph-554779.diagnostics.json",
        "character-graph-554779.usage.json", "character-graph-554779.json",
    ]


async def test_normalize_rejects_non_one_shot_config_without_model_call():
    from tenmin.character_graph.normalize import normalize_graph

    provider = FakeProvider([sister_proposal()])
    with pytest.raises(ValueError, match="single-attempt"):
        await normalize_graph(sample_sources(), provider=provider,
                              model_config=LLMConfig(), usage=[])
    assert not provider.calls


async def test_factory_configuration_failure_closes_http_and_saves_empty_usage(
    configured_service, monkeypatch, caplog,
):
    run = configured_service()

    def factory(*args, **kwargs):
        raise LLMConfigurationError("missing key")
    monkeypatch.setattr(service, "_make_provider", factory)
    assert (await run.prepare()).status == "fallback"
    assert run.clients[0].closed and not run.provider.calls
    assert json.loads(run.usage_path.read_text())["calls"] == []
    assert "本次未使用人物图谱，已回退原流程" in caplog.text


async def test_missing_base_url_is_expected_configuration_fallback(
    tmp_path, monkeypatch,
):
    async def fetch(*args, **kwargs):
        return sample_sources()
    monkeypatch.setattr(service, "fetch_sources", fetch)
    cfg = ProjectConfig(show="test", slug="test", animeko_subject=554779,
                        llm=LLMConfig(provider="openai_compatible")).bind_root(tmp_path)
    assert (await service.prepare_character_graph(cfg)).status == "fallback"


async def test_cache_hit_preserves_success_and_identity_nanosecond_mtime(configured_service):
    run = configured_service()
    first = await run.prepare()
    before = run.success_cache.stat().st_mtime_ns
    identity_mtime = first.identity_write.path.stat().st_mtime_ns
    second = await run.prepare()
    assert run.success_cache.stat().st_mtime_ns == before
    assert second.identity_write.path.stat().st_mtime_ns == identity_mtime
    assert second.context == first.context and not second.identity_write.first_created


async def test_first_creation_force_notice_reaches_callback_once(configured_service, caplog):
    run = configured_service()
    events = []
    with caplog.at_level("INFO"):
        await service.prepare_character_graph(run.cfg, on_event=events.append)
        await service.prepare_character_graph(run.cfg, on_event=events.append)
    assert sum("--force" in event for event in events) == 1
    assert "--force" in caplog.text


async def test_normalize_attempts_are_logged_without_callback(configured_service, caplog):
    run = configured_service([bad_quote(), sister_proposal()])
    with caplog.at_level("INFO"):
        assert (await run.prepare()).status == "ready"
    assert "stage=normalize attempt=1/2 code=quote_mismatch" in caplog.text
    assert "stage=normalize attempt=2/2" in caplog.text
