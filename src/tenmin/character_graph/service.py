"""Prepare one immutable project snapshot; expected failures degrade explicitly."""

import logging
from collections.abc import Callable
from typing import Literal

import httpx
from pydantic import model_validator

from tenmin import atomic
from tenmin.config import ProjectConfig, Settings
from tenmin.script.llm import (
    LLMConfigurationError,
    LLMError,
    build_provider,
    build_reviewer_provider,
)
from tenmin.translate.glossary import effective_glossary

from .cache import (
    RULES_VERSION,
    SCHEMA_VERSION,
    ContextIdentityWrite,
    GraphCache,
    GraphIdentity,
    digest,
    load_graph_cache,
    load_sources,
    read_json,
    save_graph_cache,
    save_sources,
    write_context_identity,
)
from .context import CharacterContext, project_context
from .models import GraphContractError, _FrozenModel, canonical_json
from .normalize import normalize_graph
from .sources import GraphFetchError, GraphRequestContractError, fetch_sources

log = logging.getLogger(__name__)


class GraphPreparation(_FrozenModel):
    status: Literal["unbound", "ready", "fallback"]
    context: CharacterContext | None
    identity: GraphIdentity | None
    diagnostics: tuple[str, ...]
    identity_write: ContextIdentityWrite

    @model_validator(mode="after")
    def _context_status(self):
        if (self.status == "ready") != (self.context is not None):
            raise ValueError("ready requires context; other statuses forbid context")
        return self


def _make_provider(config, *, reviewer):
    # These are known factory validation failures; unrelated ValueError must propagate.
    if config.provider == "openai_compatible" and not config.base_url:
        raise LLMConfigurationError("missing_base_url")
    factory = build_reviewer_provider if reviewer else build_provider
    return factory(config, Settings()), True


def _make_client():
    return httpx.AsyncClient(), True


def _identity(subject_id, config):
    fields = ("provider", "model", "base_url", "thinking", "temperature", "max_output_tokens")
    payload = {key: getattr(config, key) for key in fields}
    payload["api_type"] = getattr(config, "api_type", "chat_completions")
    return GraphIdentity(subject_id=subject_id, schema_version=SCHEMA_VERSION,
                         rules_version=RULES_VERSION, provider=config.provider, model=config.model,
                         config_sha256=digest(payload))


async def prepare_character_graph(
    cfg: ProjectConfig, *, on_event: Callable[[str], None] | None = None,
) -> GraphPreparation:
    subject_id = cfg.animeko_subject
    diagnostics = []

    def finish(status, context=None, identity=None):
        written = write_context_identity(
            cfg.root, status=status, subject_id=subject_id, rules_version=RULES_VERSION,
            context_sha256=context.graph_sha256 if context else None,
        )
        if written.first_created:
            message = "人物图谱身份输入首次创建；已有文稿应用人物图谱请使用 --force"
            log.info(message)
            if on_event is not None:
                on_event(message)
        return GraphPreparation(status=status, context=context, identity=identity,
                                diagnostics=tuple(diagnostics), identity_write=written)

    if subject_id is None:
        return finish("unbound")
    selected = cfg.llm.factual_reviewer or cfg.llm
    one_shot = selected.model_copy(update={"max_attempts": 1, "transport_max_attempts": 1})
    identity = _identity(subject_id, one_shot)
    path = cfg.root / "meta" / f"character-graph-{subject_id}.json"
    cached = load_graph_cache(path, identity)

    def context(graph):
        accumulated = read_json(cfg.root / "zh/glossary.json")
        return project_context(graph, effective_glossary(
            accumulated if isinstance(accumulated, dict) else {}, cfg.glossary,
        ))

    if cached is not None:
        return finish("ready", context(cached.graph), identity)
    usage = []
    provider = client = None
    provider_owned = client_owned = False
    graph = None
    stage = "sources"
    attempt = 0

    def event(message):
        nonlocal attempt, stage
        log.info(message)
        # HTTP workers run concurrently: their events are observations, never
        # authority for another request's failure. Normalization is sequential.
        if "stage=normalize" in message and "attempt=" in message:
            stage = message.split("stage=")[1].split()[0]
            attempt = int(message.split("attempt=")[1].split("/")[0])
        if "code=" in message:
            diagnostics.append(message)
        if on_event is not None:
            on_event(message)

    try:
        sources = load_sources(path.with_suffix(".sources.json"), subject_id)
        if sources is None:
            client, client_owned = _make_client()
            sources = await fetch_sources(subject_id, client=client, on_event=event)
            if sources.subject_id != subject_id:
                raise GraphContractError("source_subject")
            save_sources(path.with_suffix(".sources.json"), sources)
        stage = "normalize"
        attempt = 0  # Factory failure precedes any normalization complete call.
        provider, provider_owned = _make_provider(
            one_shot, reviewer=cfg.llm.factual_reviewer is not None,
        )
        graph = await normalize_graph(sources, provider=provider, model_config=one_shot,
                                      usage=usage, on_event=event)
    except (GraphFetchError, GraphContractError, LLMError) as exc:
        if isinstance(exc, (GraphFetchError, GraphRequestContractError)):
            stage, attempt = exc.stage, exc.attempts
        code = exc.code if isinstance(exc, GraphContractError) else type(exc).__name__
        message = (f"character_graph subject={subject_id} stage={stage} attempt={attempt}/2 "
                   f"code={code} 本次未使用人物图谱，已回退原流程")
        if stage == "normalize" and diagnostics:
            diagnostics[-1] = message
        else:
            diagnostics.append(message)
        log.warning(message)
        if on_event is not None:
            on_event(message)
    finally:
        try:
            if provider_owned:
                await provider.aclose()
        finally:
            if client_owned:
                await client.aclose()
    atomic.write_text(path.with_suffix(".diagnostics.json"), canonical_json({
        "subject_id": subject_id, "diagnostics": diagnostics,
        "graph_diagnostics": (
            [d.model_dump(mode="json") for d in graph.diagnostics] if graph else []
        ),
    }) + "\n")
    atomic.write_text(path.with_suffix(".usage.json"), canonical_json({
        "subject_id": subject_id, "calls": [u.model_dump(mode="json") for u in usage],
    }) + "\n")
    if graph is None:
        return finish("fallback", identity=identity)
    projected = context(graph)
    save_graph_cache(path, GraphCache(
        identity=identity, sources=sources, graph=graph,
        source_sha256=digest(sources.model_dump(mode="json")),
        graph_sha256=digest(graph.model_dump(mode="json")),
        context_sha256=project_context(graph, {}).graph_sha256,
    ))
    return finish("ready", projected, identity)
