"""Bounded, injected-client acquisition of character-only source evidence.

Pagination follows explicit JSON ``next`` links only. It never guesses offsets or
assumes a first page is complete. A failed page retries in isolation; successful
pages and successful requests for other characters are never fetched again.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable
from typing import TypeVar

import httpx

from .models import (
    CharacterNode,
    GraphContractError,
    SourceBundle,
    SourceRecord,
    canonical_json,
)

CONCURRENCY = 3
TIMEOUT_SECONDS = 30.0
MAX_ATTEMPTS = 2
API_BASE = "https://api.animeko.org/v2"
RELATION_BASE = "https://next.bgm.tv/p1"
T = TypeVar("T")


def _reject_json_constant(value):
    raise GraphContractError("invalid_json")


class GraphFetchError(RuntimeError):
    """An expected request failure exhausted its own bounded attempts."""

    def __init__(self, stage: str, character_id: int | None = None, attempts: int = 2):
        self.stage = stage
        self.character_id = character_id
        self.attempts = attempts
        super().__init__(f"character_graph_fetch:{stage}:{character_id}:{attempts}")


class GraphRequestContractError(GraphContractError):
    """Keep the failing request's coordinates independent of other workers' events."""

    def __init__(self, error: GraphContractError, stage: str, character_id: int | None,
                 attempts: int):
        super().__init__(error.code, error.source_id)
        self.stage, self.character_id, self.attempts = stage, character_id, attempts


def _integer(value, code, *, positive=False):
    if type(value) is not int or value < (1 if positive else 0):
        raise GraphContractError(code)
    return value


def _identity(value, expected_id=None):
    if not isinstance(value, dict):
        raise GraphContractError("invalid_character")
    cid = _integer(value.get("id"), "invalid_character_id", positive=True)
    if expected_id is not None and cid != expected_id:
        raise GraphContractError("character_id_mismatch")
    name = value.get("name")
    if not isinstance(name, str) or not name.strip():
        raise GraphContractError("invalid_character_name")
    return cid, name


def _name_cn(character):
    return next((character[k] for k in ("nameCn", "nameCN")
                 if isinstance(character.get(k), str) and character[k].strip()), "")


def _cast(payload):
    if not isinstance(payload, list):
        raise GraphContractError("invalid_cast_list")
    nodes = {}
    for row in payload:
        if not isinstance(row, dict):
            raise GraphContractError("invalid_cast_row")
        cid, name = _identity(row.get("character"))
        role = _integer(row.get("role"), "invalid_cast_role")
        previous = nodes.get(cid)
        roles = tuple(sorted({role, *(previous.cast_roles if previous else ())}))
        nodes[cid] = CharacterNode(id=cid, name=name, name_cn=_name_cn(row["character"]),
                                   cast_roles=roles)
    return nodes


def _profile(payload, cid, node, url):
    if not isinstance(payload, dict):
        raise GraphContractError("invalid_detail")
    _, name = _identity(payload.get("character"), cid)
    character = payload["character"]
    projected = CharacterNode(id=cid, name=name, name_cn=_name_cn(character),
                              cast_roles=node.cast_roles)
    records = []
    summary = payload.get("summary")
    if isinstance(summary, str) and summary.strip():
        records.append(SourceRecord.create(owner_id=cid, kind="summary", url=url,
                                            pointer="/summary", text=summary))
    infobox = payload.get("infobox")
    def field(value, pointer, key, key_pointer, label=None, label_pointer=None):
        if isinstance(value, str) and value.strip():
            records.append(SourceRecord.create(
                owner_id=cid, kind="infobox", url=url, pointer=pointer, text=value,
                field_key=key if isinstance(key, str) else None,
                field_pointer=key_pointer if isinstance(key, str) else None,
                value_label=label if isinstance(label, str) else None,
                value_label_pointer=label_pointer if isinstance(label, str) else None,
            ))

    if isinstance(infobox, list):
        for i, item in enumerate(infobox):
            if not isinstance(item, dict):
                continue
            field(item.get("value"), f"/infobox/{i}/value",
                  item.get("key"), f"/infobox/{i}/key")
    elif isinstance(infobox, dict) and isinstance(infobox.get("fields"), list):
        for i, item in enumerate(infobox["fields"]):
            if not isinstance(item, dict) or not isinstance(item.get("values"), list):
                continue
            for j, value in enumerate(item["values"]):
                if not isinstance(value, dict):
                    continue
                base = f"/infobox/fields/{i}"
                field(value.get("v"), f"{base}/values/{j}/v", item.get("key"),
                      f"{base}/key", value.get("k"), f"{base}/values/{j}/k")
    return projected, records


def _next_url(value, current, base, seen):
    if not isinstance(value, str) or not value.strip():
        raise GraphContractError("relation_coverage_gap")
    try:
        candidate = httpx.URL(current).join(value)
    except httpx.InvalidURL as exc:
        raise GraphContractError("invalid_relation_next") from exc
    origin = httpx.URL(base)
    if (candidate.scheme, candidate.host, candidate.port, candidate.path) != (
        origin.scheme, origin.host, origin.port, origin.path,
    ) or candidate.userinfo or candidate.fragment:
        raise GraphContractError("invalid_relation_next")
    result = str(candidate)
    if result in seen:
        raise GraphContractError("relation_page_loop")
    return result


def _occurrence_evidence(row):
    """Finite evidence whitelist; opaque raw subtrees contribute only a digest.

    A raw digest commits the complete original occurrence (including omitted
    metadata) without making nested profiles available as citation text.
    """
    projected = {}
    for key in ("id", "type", "order", "owner_id", "target_id"):
        if type(row.get(key)) is int:
            projected[key] = row[key]
    for key in ("comment", "label", "remark", "createdAt", "updatedAt"):
        if isinstance(row.get(key), str):
            projected[key] = row[key]
    comments = row.get("comments")
    if isinstance(comments, str) or (
        isinstance(comments, list) and all(isinstance(item, str) for item in comments)
    ):
        projected["comments"] = comments
    for key in ("spoiler", "ended"):
        if key in row:
            projected[key] = row[key]  # Already validated as bool by the caller.
    relation = row["relation"]
    if isinstance(relation, str):
        projected["relation"] = relation
    else:
        projected["relation"] = {key: value for key, value in relation.items()
                                  if (key == "id" and type(value) is int)
                                   or (key in {"name", "cn", "desc", "label", "comment", "remark"}
                                      and isinstance(value, str))}
    source = row.get("source")
    if isinstance(source, dict) and type(source.get("id")) is int:
        projected["source"] = {"id": source["id"]}
    target = row["character"]
    projected["character"] = {"id": target["id"], "name": target["name"]}
    for key in ("nameCn", "nameCN"):
        if isinstance(target.get(key), str):
            projected["character"][key] = target[key]
    projected["raw_sha256"] = hashlib.sha256(canonical_json(row).encode("utf-8")).hexdigest()
    return projected


def _relation_page(payload, cid, url, base, seen, pages, total, count):
    if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
        raise GraphContractError("invalid_relation_page")
    declared = _integer(payload.get("total"), "invalid_relation_total")
    if total is not None and declared != total:
        raise GraphContractError("relation_total_changed")
    rows = payload["data"]
    if count + len(rows) > declared:
        raise GraphContractError("relation_count_overflow")
    # Compare multisets of raw rows, independent of next links and row order.
    # Sorting retains multiplicity and does not change original occurrence pointers.
    fingerprint = canonical_json(sorted(canonical_json(row) for row in rows))
    if fingerprint in pages or (not rows and count < declared):
        raise GraphContractError("relation_page_no_progress")
    records, references = [], []
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise GraphContractError("invalid_relation_row")
        target = row.get("character")
        target_id, name = _identity(target)
        label = row.get("relation")
        if isinstance(label, dict):
            label = next((label[k] for k in ("cn", "name")
                          if isinstance(label.get(k), str) and label[k].strip()), None)
        if not isinstance(label, str) or not label.strip():
            raise GraphContractError("invalid_relation_label")
        for flag in ("spoiler", "ended"):
            if flag in row and type(row[flag]) is not bool:
                raise GraphContractError("invalid_relation_flag")
        projected = _occurrence_evidence(row)
        records.append(SourceRecord.create(
            owner_id=cid, kind="relation", url=url, pointer=f"/data/{i}",
            text=canonical_json(projected), target_id=target_id, relation_label=label,
            spoiler=row.get("spoiler", False), ended=row.get("ended", False),
        ))
        references.append(CharacterNode(id=target_id, name=name, name_cn=_name_cn(target),
                                         reference_only=True))
    next_link = payload.get("next")
    next_url = None
    if count + len(rows) < declared:
        next_url = _next_url(next_link, url, base, seen | {url})
    elif next_link is not None:
        # A declared continuation contradicts completed coverage.
        raise GraphContractError("relation_unexpected_next")
    return records, references, declared, fingerprint, next_url


async def fetch_sources(
    subject_id: int, *, client: httpx.AsyncClient,
    on_event: Callable[[str], None] | None = None,
) -> SourceBundle:
    """Fetch every unique cast member, retaining original relation occurrences.

    The caller owns ``client``. Callback/programming errors and cancellation
    propagate, after all workers are drained. No provider or disk I/O occurs.
    """
    _integer(subject_id, "invalid_subject_id", positive=True)
    slots = asyncio.Semaphore(CONCURRENCY)

    async def request(url: str, stage: str, cid: int | None, decode: Callable[[object], T]) -> T:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            if on_event is not None:
                on_event(f"character_graph subject={subject_id} stage={stage} "
                         f"character={cid} attempt={attempt}/{MAX_ATTEMPTS}")
            try:
                async with slots:
                    response = await client.get(
                        url, timeout=TIMEOUT_SECONDS, follow_redirects=False,
                    )
                response.raise_for_status()
                try:
                    payload = response.json(parse_constant=_reject_json_constant)
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    raise GraphContractError("invalid_json") from exc
                return decode(payload)
            except GraphContractError as exc:
                if attempt == MAX_ATTEMPTS:
                    raise GraphRequestContractError(exc, stage, cid, attempt) from exc
            except (httpx.RequestError, httpx.HTTPStatusError) as exc:
                if attempt == MAX_ATTEMPTS:
                    raise GraphFetchError(stage, cid, attempt) from exc
        raise AssertionError("unreachable request attempts")

    nodes = await request(f"{API_BASE}/subjects/{subject_id}/characters?withActors=true",
                          "list", None, _cast)

    async def details(cid):
        url = f"{API_BASE}/characters/{cid}"
        return await request(url, "detail", cid, lambda data: _profile(data, cid, nodes[cid], url))

    async def relations(cid):
        base = f"{RELATION_BASE}/characters/{cid}/relations"
        url = base
        seen, pages = set(), set()
        total, count = None, 0
        records, references = [], []
        while url is not None:
            result = await request(url, "relations", cid, lambda data, page_url=url,
                                   page_total=total, page_count=count: _relation_page(
                data, cid, page_url, base, seen, pages, page_total, page_count,
            ))
            rows, refs, total, fingerprint, next_url = result
            records.extend(rows)
            references.extend(refs)
            count += len(rows)
            seen.add(url)
            pages.add(fingerprint)
            url = next_url
        return records, references

    # Fixed workers bound both scheduling and HTTP concurrency, even for large casts.
    jobs = iter((kind, cid) for cid in sorted(nodes) for kind in ("detail", "relations"))
    profiles, relation_results = {}, {}

    async def worker():
        for kind, cid in jobs:
            if kind == "detail":
                profiles[cid] = await details(cid)
            else:
                relation_results[cid] = await relations(cid)

    tasks = [asyncio.create_task(worker()) for _ in range(min(CONCURRENCY, len(nodes) * 2))]
    try:
        await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    records = []
    for cid in sorted(profiles):
        nodes[cid], profile_records = profiles[cid]
        records.extend(profile_records)
        relation_records, references = relation_results[cid]
        records.extend(relation_records)
        for reference in references:
            nodes.setdefault(reference.id, reference)
    return SourceBundle.create(subject_id=subject_id,
                               nodes=tuple(nodes[cid] for cid in sorted(nodes)),
                               records=tuple(records))
