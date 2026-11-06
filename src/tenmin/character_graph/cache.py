"""Validated success/source caches and content-only freshness identity."""

import hashlib
import json
import stat
from pathlib import Path
from typing import Literal

from pydantic import ValidationError

from tenmin import atomic
from tenmin.config_slices import write_slice

from .context import project_context
from .models import (
    Citation,
    FactProposal,
    GraphContractError,
    GraphProposal,
    RelationDisposition,
    RelationProposal,
    SourceBundle,
    VerifiedGraph,
    _FrozenModel,
    canonical_json,
    validate_graph,
)

SCHEMA_VERSION = 2
RULES_VERSION = 3


def digest(value):
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


class GraphIdentity(_FrozenModel):
    subject_id: int
    schema_version: int
    rules_version: int
    provider: str
    model: str
    config_sha256: str


class GraphCache(_FrozenModel):
    identity: GraphIdentity
    sources: SourceBundle
    graph: VerifiedGraph
    source_sha256: str
    graph_sha256: str
    # Canonical source names only; project glossary changes do not invalidate this cache.
    context_sha256: str


class ContextIdentityWrite(_FrozenModel):
    path: Path | None
    first_created: bool


def _reject_constant(value):
    raise GraphContractError("invalid_json_constant")


def read_json(path):
    """Missing/nonregular is a miss; permissions and other disk errors propagate."""
    try:
        mode = path.stat().st_mode
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(mode):
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"), parse_constant=_reject_constant)
    except (json.JSONDecodeError, UnicodeDecodeError, GraphContractError):
        return None


def validate_sources(sources):
    """Validate inventory identity and ownership without inventing relationships."""
    dispositions = tuple(RelationDisposition(
        source_id=r.id,
        status="spoiler_excluded" if r.spoiler else "ended_excluded" if r.ended else "unknown",
    ) for r in sources.records if r.kind == "relation")
    validate_graph(GraphProposal(dispositions=dispositions), sources)


def _revalidate(cache):
    if cache.identity.subject_id != cache.sources.subject_id:
        raise GraphContractError("cache_subject")
    if cache.source_sha256 != digest(cache.sources.model_dump(mode="json")):
        raise GraphContractError("cache_source_digest")
    if cache.graph_sha256 != digest(cache.graph.model_dump(mode="json")):
        raise GraphContractError("cache_graph_digest")
    def citations(items):
        return tuple(Citation(source_id=c.source_id, quote=c.quote) for c in items)
    proposal = GraphProposal(
        facts=tuple(FactProposal(character_id=f.character_id, predicate=f.predicate,
                                 value=f.value, citations=citations(f.citations))
                    for f in cache.graph.facts),
        relations=tuple(RelationProposal(subject_id=r.subject_id, predicate=r.predicate,
                                         object_id=r.object_id, citations=citations(r.citations))
                        for r in cache.graph.relations),
        dispositions=cache.graph.dispositions,
    )
    rebuilt = validate_graph(proposal, cache.sources)
    if rebuilt.model_dump(exclude={"diagnostics"}) != cache.graph.model_dump(
        exclude={"diagnostics"},
    ):
        raise GraphContractError("cache_graph_contract")
    if cache.context_sha256 != project_context(cache.graph, {}).graph_sha256:
        raise GraphContractError("cache_context_digest")
    # Rejected facts are diagnostic-only, never prompt facts. Still verify their provenance.
    records = {r.id: r for r in cache.sources.records}
    for diagnostic in cache.graph.diagnostics:
        for citation in diagnostic.citations:
            source = records.get(citation.source_id)
            if (source != citation.source or source is None or source.spoiler or source.ended
                    or not citation.quote.strip() or citation.quote not in source.text):
                raise GraphContractError("cache_diagnostic_source")


def load_graph_cache(path: Path, identity: GraphIdentity) -> GraphCache | None:
    data = read_json(path)
    if data is None:
        return None
    try:
        cache = GraphCache.model_validate(data)
        if cache.identity != identity:
            return None
        _revalidate(cache)
    except (ValidationError, GraphContractError):
        return None
    return cache


def save_graph_cache(path: Path, cache: GraphCache) -> None:
    _revalidate(cache)
    atomic.write_text(path, canonical_json(cache.model_dump(mode="json")) + "\n")


class SourceCache(_FrozenModel):
    subject_id: int
    schema_version: int
    complete: Literal[True]
    sources: SourceBundle
    source_sha256: str


def load_sources(path, subject_id):
    data = read_json(path)
    if data is None:
        return None
    try:
        cache = SourceCache.model_validate(data)
        if (cache.subject_id != subject_id or cache.sources.subject_id != subject_id
                or cache.schema_version != SCHEMA_VERSION
                or cache.source_sha256 != digest(cache.sources.model_dump(mode="json"))):
            return None
        validate_sources(cache.sources)
    except (ValidationError, GraphContractError):
        return None
    return cache.sources


def save_sources(path, sources):
    validate_sources(sources)
    cache = SourceCache(subject_id=sources.subject_id, schema_version=SCHEMA_VERSION,
                        complete=True, sources=sources,
                        source_sha256=digest(sources.model_dump(mode="json")))
    atomic.write_text(path, canonical_json(cache.model_dump(mode="json")) + "\n")


def write_context_identity(
    root: Path, *, status: Literal["unbound", "ready", "fallback"], subject_id: int | None,
    rules_version: int, context_sha256: str | None,
) -> ContextIdentityWrite:
    path = root / ".config/character-graph.json"
    existed = path.exists()
    if status == "unbound" and not existed:
        return ContextIdentityWrite(path=None, first_created=False)
    payload = canonical_json({
        "status": status, "subject_id": subject_id,
        "rules_version": rules_version, "context_sha256": context_sha256,
    }) + "\n"
    write_slice(path, payload)
    return ContextIdentityWrite(path=path, first_created=not existed)
