"""Evidence contracts and finite validation, not a Japanese semantic verifier.

Direction support recognizes whole, exact clauses of the form
``<endpoint source name/alias>の<kin term>。`` on the subject's own profile,
and the finite reciprocal API teacher/student pair. Other evidence stays unknown;
API label spelling alone never establishes direction.
All collection fields are tuples, including nested keys and backfilled evidence.
"""

from __future__ import annotations

import hashlib
import json
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, StrictInt

FactPredicate = Literal["gender", "role", "alias"]
RelationPredicate = Literal[
    "older_sister_of", "older_brother_of", "younger_sister_of", "younger_brother_of",
    "mother_of", "father_of", "parent_of", "teacher_of", "classmates_with", "relatives_with",
]
RelationKey = tuple[int, RelationPredicate, int]
DispositionStatus = Literal[
    "used", "merged", "spoiler_excluded", "ended_excluded", "conflict", "unknown",
]
SYMMETRIC = frozenset({"classmates_with", "relatives_with"})
# Finite literal clauses, not a general natural-language parser.
_DIRECTION_TERMS = {
    "older_sister_of": ("姉",), "older_brother_of": ("兄",),
    "younger_sister_of": ("妹",), "younger_brother_of": ("弟",),
    "mother_of": ("母",), "father_of": ("父",), "parent_of": ("親",),
    "teacher_of": ("先生", "教師"),
}
_RANK = {
    "older_sister_of": "older", "older_brother_of": "older",
    "younger_sister_of": "younger", "younger_brother_of": "younger",
    "mother_of": "parent", "father_of": "parent", "parent_of": "parent",
}
_SEX_ALTERNATIVES = frozenset({
    frozenset({"older_sister_of", "older_brother_of"}),
    frozenset({"younger_sister_of", "younger_brother_of"}),
    frozenset({"mother_of", "father_of"}),
})


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False)


def _digest(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


class GraphContractError(ValueError):
    """Safe machine-readable failure; source identity is an attribute, never echoed."""

    def __init__(self, code: str, source_id: str | None = None):
        self.code = code
        self.source_id = source_id
        super().__init__(code)


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class SourceRecord(_FrozenModel):
    id: str
    owner_id: StrictInt
    kind: Literal["summary", "infobox", "relation"]
    url: str
    pointer: str
    text: str
    field_key: str | None = None
    field_pointer: str | None = None
    value_label: str | None = None
    value_label_pointer: str | None = None
    target_id: StrictInt | None = None
    relation_label: str | None = None
    spoiler: bool = False
    ended: bool = False

    @classmethod
    def create(
        cls, *, owner_id: int, kind: Literal["summary", "infobox", "relation"],
        url: str, pointer: str, text: str, target_id: int | None = None,
        relation_label: str | None = None, spoiler: bool = False, ended: bool = False,
        field_key: str | None = None, field_pointer: str | None = None,
        value_label: str | None = None, value_label_pointer: str | None = None,
    ) -> SourceRecord:
        fields = {"owner_id": owner_id, "kind": kind, "url": url, "pointer": pointer,
                  "text": text, "target_id": target_id, "relation_label": relation_label,
                  "spoiler": spoiler, "ended": ended, "field_key": field_key,
                  "field_pointer": field_pointer, "value_label": value_label,
                  "value_label_pointer": value_label_pointer}
        return cls(id=_digest(fields), **fields)


class CharacterNode(_FrozenModel):
    id: StrictInt
    name: str
    name_cn: str = ""
    aliases: tuple[str, ...] = ()
    cast_roles: tuple[int, ...] = ()
    reference_only: bool = False


class SourceBundle(_FrozenModel):
    subject_id: StrictInt
    nodes: tuple[CharacterNode, ...]
    records: tuple[SourceRecord, ...]
    inventory_sha256: str

    @classmethod
    def create(
        cls, *, subject_id: int, nodes: tuple[CharacterNode, ...],
        records: tuple[SourceRecord, ...],
    ) -> SourceBundle:
        return cls(subject_id=subject_id, nodes=nodes, records=records,
                   inventory_sha256=_inventory_digest(subject_id, nodes, records))


def _inventory_digest(subject_id, nodes, records):
    return _digest({
        "subject_id": subject_id,
        "nodes": [n.model_dump(mode="json") for n in sorted(nodes, key=lambda n: n.id)],
        "records": [r.model_dump(mode="json") for r in sorted(records, key=lambda r: r.id)],
    })


class Citation(_FrozenModel):
    source_id: str
    quote: str


class FactProposal(_FrozenModel):
    character_id: StrictInt
    predicate: FactPredicate
    value: str
    citations: tuple[Citation, ...]


class RelationProposal(_FrozenModel):
    subject_id: StrictInt
    predicate: RelationPredicate
    object_id: StrictInt
    citations: tuple[Citation, ...]


class RelationDisposition(_FrozenModel):
    source_id: str
    status: DispositionStatus
    relation_keys: tuple[RelationKey, ...] = ()
    reason: str = ""


class GraphProposal(_FrozenModel):
    facts: tuple[FactProposal, ...] = ()
    relations: tuple[RelationProposal, ...] = ()
    dispositions: tuple[RelationDisposition, ...] = ()
    unknowns: tuple[str, ...] = ()


class VerifiedCitation(Citation):
    source: SourceRecord


class VerifiedFact(FactProposal):
    fact_id: str
    citations: tuple[VerifiedCitation, ...]


class VerifiedRelation(RelationProposal):
    fact_id: str
    citations: tuple[VerifiedCitation, ...]


class GraphDiagnostic(_FrozenModel):
    code: str
    fact_ids: tuple[str, ...] = ()
    citations: tuple[VerifiedCitation, ...] = ()
    reason: str = ""


class VerifiedGraph(_FrozenModel):
    subject_id: StrictInt
    nodes: tuple[CharacterNode, ...]
    facts: tuple[VerifiedFact, ...]
    relations: tuple[VerifiedRelation, ...]
    dispositions: tuple[RelationDisposition, ...]
    diagnostics: tuple[GraphDiagnostic, ...]


def _key(subject_id, predicate, object_id) -> RelationKey:
    if predicate in SYMMETRIC:
        subject_id, object_id = sorted((subject_id, object_id))
    return subject_id, predicate, object_id


def _citations(citations, records, owners, *, fact=False) -> tuple[VerifiedCitation, ...]:
    if not citations:
        raise GraphContractError("missing_citations")
    result = set()
    for citation in citations:
        record = records.get(citation.source_id)
        if record is None:
            raise GraphContractError("unknown_source", citation.source_id)
        if record.spoiler or record.ended:
            raise GraphContractError("excluded_source", record.id)
        if not citation.quote.strip():
            raise GraphContractError("empty_quote", record.id)
        if citation.quote not in record.text:
            raise GraphContractError("quote_mismatch", record.id)
        if record.kind == "relation" and {record.owner_id, record.target_id} != owners:
            raise GraphContractError("relation_endpoints", record.id)
        if record.owner_id not in owners or (fact and record.kind == "relation"):
            raise GraphContractError("source_ownership", record.id)
        result.add(VerifiedCitation(source_id=record.id, quote=citation.quote, source=record))
    return tuple(sorted(result, key=lambda c: (c.source_id, c.quote)))


def _teacher_row(citation, owner_id, target_id, relation_id, label) -> bool:
    """Recognize one cited Bangumi type, not a model interpretation or free label.

    In this API the relation describes the target relative to the URL owner:
    2012/老师 targets the teacher; its reciprocal 2011/学生 targets the student.
    Both independently retained occurrences are required by the caller.
    """
    record = citation.source
    if (record.kind != "relation" or record.owner_id != owner_id
            or record.target_id != target_id or record.relation_label != label):
        return False
    try:
        url = urlsplit(record.url)
    except ValueError:
        return False
    if (url.scheme != "https" or url.netloc != "next.bgm.tv" or url.fragment
            or url.path != f"/p1/characters/{owner_id}/relations"):
        return False
    try:
        row = json.loads(record.text)
    except (ValueError, RecursionError):
        return False
    if not isinstance(row, dict):
        return False
    relation, target = row.get("relation"), row.get("character")
    if not isinstance(relation, dict) or not isinstance(target, dict):
        return False
    # Optional explicit coordinates must agree with the acquired row envelope.
    if any(key in row and (type(row[key]) is not int or row[key] != value)
           for key, value in (("owner_id", owner_id), ("target_id", target_id))):
        return False
    if "source" in row:
        source = row["source"]
        if (not isinstance(source, dict) or type(source.get("id")) is not int
                or source["id"] != owner_id):
            return False
    return (type(relation.get("id")) is int and relation["id"] == relation_id
            and relation.get("cn") == label
            and type(target.get("id")) is int and target["id"] == target_id
            and canonical_json(relation) in citation.quote)


def _direction_supported(edge, nodes) -> bool:
    if edge.predicate in SYMMETRIC:
        # Exact generic labels only; finer labels must not silently become generic proof.
        labels = {"classmates_with": {"同学", "同級生"}, "relatives_with": {"亲属", "親族"}}
        return any(c.source.kind == "relation" and c.source.relation_label in labels[edge.predicate]
                   for c in edge.citations)
    if edge.predicate == "teacher_of" and (
        any(_teacher_row(c, edge.object_id, edge.subject_id, 2012, "老师")
            for c in edge.citations)
        and any(_teacher_row(c, edge.subject_id, edge.object_id, 2011, "学生")
                for c in edge.citations)
    ):
        return True
    target = nodes[edge.object_id]
    names = (target.name, target.name_cn, *target.aliases)
    # A literal name identifies an endpoint only if no other inventory node owns it.
    unique_names = {name for name in names if name and not any(
        n.id != target.id and name in (n.name, n.name_cn, *n.aliases) for n in nodes.values()
    )}
    clauses = {f"{name}の{term}。" for name in unique_names
               for term in _DIRECTION_TERMS[edge.predicate]}
    return any(c.source.kind != "relation" and c.source.owner_id == edge.subject_id
               and c.quote == c.source.text and c.quote in clauses for c in edge.citations)


def _incompatible(a: VerifiedRelation, b: VerifiedRelation) -> bool:
    if {a.subject_id, a.object_id} != {b.subject_id, b.object_id}:
        return False
    ar, br = _RANK.get(a.predicate), _RANK.get(b.predicate)
    if ar is None or br is None:
        return False
    same_direction = a.subject_id == b.subject_id
    if same_direction:
        return (frozenset({a.predicate, b.predicate}) in _SEX_ALTERNATIVES
                or (ar == "older" and br == "younger")
                or (ar == "younger" and br == "older"))
    return ar == br or ("parent" in {ar, br})


def _gender_field(record: SourceRecord) -> bool:
    # Explicit structured field authority only; alias/partner/unknown labels
    # cannot prove gender even when their entire value is a sex word.
    return record.kind == "infobox" and record.field_key in {"性别", "性別"}


def validate_graph(proposal: GraphProposal, sources: SourceBundle) -> VerifiedGraph:
    """Validate contracts, backfill evidence, diagnose conflicts, then sort deterministically."""
    nodes = {n.id: n for n in sources.nodes}
    records = {r.id: r for r in sources.records}
    if len(nodes) != len(sources.nodes):
        raise GraphContractError("duplicate_nodes")
    if len(records) != len(sources.records):
        raise GraphContractError("duplicate_records")
    for record in sources.records:
        if record.id != _digest(record.model_dump(exclude={"id"})):
            raise GraphContractError("source_identity", record.id)
        if record.owner_id not in nodes or (
            record.kind == "relation" and record.target_id not in nodes
        ):
            raise GraphContractError("unknown_character", record.id)
        if "actors" in record.pointer.split("/") or (
            record.kind == "summary" and record.pointer != "/summary"
        ) or (
            record.kind == "infobox" and not record.pointer.startswith("/infobox/")
        ):
            raise GraphContractError("forbidden_source", record.id)
    # Inventory digest is checked after individual evidence to keep failures actionable.
    if sources.inventory_sha256 != _inventory_digest(
        sources.subject_id, sources.nodes, sources.records,
    ):
        raise GraphContractError("inventory_identity")

    diagnostics = []
    facts = {}
    for fact in proposal.facts:
        if fact.character_id not in nodes:
            raise GraphContractError("unknown_character")
        if nodes[fact.character_id].reference_only:
            raise GraphContractError("reference_only_fact")
        citations = _citations(fact.citations, records, {fact.character_id}, fact=True)
        key = (fact.character_id, fact.predicate, fact.value)
        if key in facts:
            raise GraphContractError("duplicate_fact")
        if not fact.value.strip() or not all(fact.value in c.quote for c in citations):
            raise GraphContractError("unsupported_fact_value")
        facts[key] = VerifiedFact(**fact.model_dump(exclude={"citations"}),
                                  fact_id="cg:" + _digest(key), citations=citations)
    rejected_facts = set()
    for fact in facts.values():
        if fact.predicate != "gender":
            continue
        if fact.value not in {"男", "女"} or not all(
            _gender_field(c.source) and c.source.text.strip() == fact.value
            and c.quote.strip() == fact.value for c in fact.citations
        ):
            code = "unknown_gender"
            group = (fact,)
        else:
            continue
        rejected_facts.update(f.fact_id for f in group)
        diagnostics.append(GraphDiagnostic(
            code=code, fact_ids=tuple(sorted(f.fact_id for f in group)),
            citations=tuple(sorted({c for f in group for c in f.citations},
                                   key=lambda c: (c.source_id, c.quote))),
        ))

    # A proposal may omit contradictory evidence. Consult the supplied inventory,
    # using the same finite whole-infobox-value rule as certain gender support.
    gender_owners = {f.character_id for f in facts.values() if f.predicate == "gender"}
    for owner_id in sorted(gender_owners):
        explicit = tuple(r for r in records.values() if r.owner_id == owner_id
                         and _gender_field(r) and not r.spoiler and not r.ended
                         and r.text.strip() in {"男", "女"})
        if {r.text.strip() for r in explicit} != {"男", "女"}:
            continue
        group = tuple(f for f in facts.values()
                      if f.character_id == owner_id and f.predicate == "gender")
        rejected_facts.update(f.fact_id for f in group)
        diagnostics.append(GraphDiagnostic(
            code="gender_conflict", fact_ids=tuple(sorted(f.fact_id for f in group)),
            citations=tuple(VerifiedCitation(source_id=r.id, quote=r.text, source=r)
                            for r in sorted(explicit, key=lambda r: r.id)),
        ))

    relations = {}
    for edge in proposal.relations:
        owners = {edge.subject_id, edge.object_id}
        if not owners <= nodes.keys():
            raise GraphContractError("unknown_character")
        citations = _citations(edge.citations, records, owners)
        key = _key(edge.subject_id, edge.predicate, edge.object_id)
        if key in relations:
            if edge.predicate not in SYMMETRIC:
                raise GraphContractError("duplicate_relation")
            citations = tuple(sorted(set(relations[key].citations + citations),
                                     key=lambda c: (c.source_id, c.quote)))
        relations[key] = VerifiedRelation(subject_id=key[0], predicate=key[1], object_id=key[2],
                                          fact_id="cg:" + _digest(key), citations=citations)

    raw_relations = {r.id: r for r in sources.records if r.kind == "relation"}
    dispositions = {d.source_id: d for d in proposal.dispositions}
    if (len(dispositions) != len(proposal.dispositions)
            or dispositions.keys() != raw_relations.keys()):
        raise GraphContractError("disposition_coverage")
    accounted = set()
    for disposition in proposal.dispositions:
        record = raw_relations[disposition.source_id]
        status = disposition.status
        if record.spoiler and status != "spoiler_excluded":
            raise GraphContractError("disposition_exclusion", record.id)
        if record.ended and not record.spoiler and status != "ended_excluded":
            raise GraphContractError("disposition_exclusion", record.id)
        if ((status == "spoiler_excluded" and not record.spoiler)
                or (status == "ended_excluded" and not record.ended)):
            raise GraphContractError("disposition_exclusion", record.id)
        keys = tuple(sorted({_key(*k) for k in disposition.relation_keys}))
        if status in {"used", "merged"}:
            if not keys:
                raise GraphContractError("disposition_relation", record.id)
            for key in keys:
                if key not in relations or not any(
                    c.source_id == record.id for c in relations[key].citations
                ):
                    raise GraphContractError("disposition_relation", record.id)
                accounted.add((record.id, key))
        elif keys:
            raise GraphContractError("disposition_relation", record.id)
        dispositions[record.id] = RelationDisposition(
            source_id=record.id, status=status, relation_keys=keys, reason=disposition.reason,
        )
    for key, edge in relations.items():
        if any(c.source.kind == "relation" and (c.source_id, key) not in accounted
               for c in edge.citations):
            raise GraphContractError("unaccounted_relation")

    # Semantic insufficiency is local to an edge. Only reach this cleanup after
    # every citation, endpoint and raw-row accounting contract has passed.
    # Unsupported candidates cannot supply contradictory semantic authority.
    supported = {key: edge for key, edge in relations.items()
                 if edge.subject_id != edge.object_id and _direction_supported(edge, nodes)}
    rejected = {}
    for key, edge in relations.items():
        code = None
        if edge.subject_id == edge.object_id:
            code = "reflexive_relation"
        elif key not in supported:
            code = "unknown_direction"
        elif any(_incompatible(edge, other) for other_key, other in supported.items()
                 if other_key != key):
            code = "relation_conflict"
        if code:
            rejected[key] = "unknown" if code == "unknown_direction" else "conflict"
            diagnostics.append(GraphDiagnostic(code=code, fact_ids=(edge.fact_id,),
                                               citations=edge.citations))
    for source_id, disposition in dispositions.items():
        if disposition.status not in {"used", "merged"}:
            continue
        kept = tuple(k for k in disposition.relation_keys if k not in rejected)
        if kept:
            status = disposition.status
        else:
            status = ("conflict" if any(rejected[k] == "conflict"
                                       for k in disposition.relation_keys) else "unknown")
        dispositions[source_id] = RelationDisposition(
            source_id=source_id, status=status, relation_keys=kept,
            reason=disposition.reason if kept else "validation_excluded",
        )
    diagnostics.extend(
        GraphDiagnostic(code="proposal_unknown", reason=u) for u in proposal.unknowns
    )
    return VerifiedGraph(
        subject_id=sources.subject_id, nodes=tuple(sorted(nodes.values(), key=lambda n: n.id)),
        facts=tuple(f for _, f in sorted(facts.items()) if f.fact_id not in rejected_facts),
        relations=tuple(e for k, e in sorted(relations.items()) if k not in rejected),
        dispositions=tuple(dispositions[k] for k in sorted(dispositions)),
        diagnostics=tuple(sorted(diagnostics, key=lambda d: canonical_json(d.model_dump()))),
    )
