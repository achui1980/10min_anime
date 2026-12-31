"""Bounded semantic rejection and real reciprocal teacher/student evidence."""

import json
from pathlib import Path

import pytest

from tenmin.character_graph import service
from tenmin.character_graph.cache import (
    GraphCache,
    digest,
    load_graph_cache,
    save_graph_cache,
    save_sources,
)
from tenmin.character_graph.context import project_context
from tenmin.character_graph.models import (
    CharacterNode,
    Citation,
    GraphContractError,
    GraphProposal,
    RelationProposal,
    SourceBundle,
    SourceRecord,
    canonical_json,
    validate_graph,
)
from tenmin.character_graph.normalize import RoleProposal
from tenmin.config import LLMConfig, ProjectConfig

from .character_graph_fakes import sample_sources, sister_proposal, source
from .test_character_graph_service import FakeProvider


def retained_teacher():
    data = json.loads((Path(__file__).parent / "fixtures/character_graph/teacher-student.json")
                      .read_text(encoding="utf-8"))
    sources = SourceBundle.create(
        subject_id=data["subject_id"],
        nodes=tuple(CharacterNode(**n) for n in data["nodes"]),
        records=tuple(SourceRecord.create(**r) for r in data["records"]),
    )
    return sources, GraphProposal.model_validate(data["proposal"])


def replace_record(sources, proposal, index, **changes):
    """Reidentify intentionally changed evidence and keep citations/accounting exact."""
    old = sources.records[index]
    new = SourceRecord.create(**(old.model_dump(exclude={"id"}) | changes))
    records = tuple(new if r.id == old.id else r for r in sources.records)
    data = proposal.model_dump(mode="json")
    for edge in data["relations"]:
        for citation in edge["citations"]:
            if citation["source_id"] == old.id:
                citation.update(source_id=new.id, quote=new.text)
    for disposition in data["dispositions"]:
        if disposition["source_id"] == old.id:
            disposition["source_id"] = new.id
    return SourceBundle.create(subject_id=sources.subject_id, nodes=sources.nodes,
                               records=records), GraphProposal.model_validate(data)


def test_retained_reciprocal_types_prove_teacher_target_not_owner():
    sources, proposal = retained_teacher()
    graph = validate_graph(proposal, sources)
    edge, = graph.relations
    assert (edge.subject_id, edge.predicate, edge.object_id) == (160256, "teacher_of", 133201)
    assert {c.source_id for c in edge.citations} == {
        "c83c824e8e5860b999791e154f03b86c0002366b4753f76de8ac4d1aed37ba46",
        "00baf95da49c66dbdac6edce983d1fb4664c4c505a90ac8126e159b7efb36906",
    }
    assert {c.quote for c in edge.citations} == {c.quote for c in proposal.relations[0].citations}
    assert not graph.diagnostics
    assert "平冢敏深 teacher_of 陆奥驹絽" in project_context(graph, {}).prompt_block
    assert validate_graph(GraphProposal.model_validate(proposal.model_dump()),
                          SourceBundle.create(subject_id=554779, nodes=sources.nodes[::-1],
                                              records=sources.records[::-1])) == graph


@pytest.mark.parametrize("case", [
    "reverse", "one_citation", "label_only", "wrong_type", "bool_type", "wrong_cn",
    "metadata_label", "wrong_text_target", "wrong_text_owner", "same_side", "bad_json",
    "foreign_api",
])
def test_teacher_direction_without_exact_reciprocal_evidence_stays_unknown(case):
    sources, proposal = retained_teacher()
    data = proposal.model_dump(mode="json")
    if case == "reverse":
        data["relations"][0].update(subject_id=133201, object_id=160256)
        for disposition in data["dispositions"]:
            disposition["relation_keys"] = [[133201, "teacher_of", 160256]]
    elif case == "one_citation":
        data["relations"][0]["citations"].pop()
        data["dispositions"][1].update(status="unknown", relation_keys=[])
    else:
        record = sources.records[0]
        text = json.loads(record.text)
        changes = {}
        if case == "label_only":
            text = "老师"
        elif case == "wrong_type":
            text["relation"]["id"] = 2006
        elif case == "bool_type":
            text["relation"]["id"] = True
        elif case == "wrong_cn":
            text["relation"]["cn"] = "亲属"
        elif case == "metadata_label":
            changes["relation_label"] = "亲属"
        elif case == "wrong_text_target":
            text["character"]["id"] = 133201
        elif case == "wrong_text_owner":
            text["owner_id"] = 160256
        elif case == "same_side":
            changes.update(owner_id=160256, target_id=133201)
            text["character"]["id"] = 133201
        elif case == "foreign_api":
            changes["url"] = "https://example.test/characters/133201/relations"
        changes["text"] = "{" if case == "bad_json" else json.dumps(text, ensure_ascii=False)
        sources, proposal = replace_record(sources, proposal, 0, **changes)
        data = proposal.model_dump(mode="json")
    graph = validate_graph(GraphProposal.model_validate(data), sources)
    assert graph.relations == ()
    diagnostic, = graph.diagnostics
    assert diagnostic.code == "unknown_direction"
    assert all(d.status == "unknown" and not d.relation_keys for d in graph.dispositions)
    assert "teacher_of" not in project_context(graph, {}).prompt_block


def test_unsupported_edge_keeps_valid_facts_relations_and_shared_disposition():
    sources, proposal = sample_sources(), sister_proposal()
    relative = sources.records[2]
    unsupported = RelationProposal(subject_id=160270, predicate="teacher_of", object_id=133203,
        citations=(Citation(source_id=relative.id, quote=relative.text),))
    proposal = proposal.model_copy(update={
        "relations": (*proposal.relations, unsupported),
        "dispositions": (proposal.dispositions[0].model_copy(update={
            "relation_keys": ((160270, "older_sister_of", 133203),
                              (160270, "teacher_of", 133203)),
        }), proposal.dispositions[1]),
    })
    graph = validate_graph(proposal, sources)
    assert [(f.predicate, f.value) for f in graph.facts] == [("gender", "男")]
    assert [r.predicate for r in graph.relations] == ["older_sister_of"]
    disposition = next(d for d in graph.dispositions if d.source_id == relative.id)
    assert disposition.status == "used"
    assert disposition.relation_keys == ((160270, "older_sister_of", 133203),)
    diagnostic, = graph.diagnostics
    assert diagnostic.code == "unknown_direction"
    assert diagnostic.citations[0].source == relative


@pytest.mark.parametrize("case,code", [
    ("missing_citation", "unknown_source"), ("wrong_endpoint", "relation_endpoints"),
    ("tamper", "source_identity"), ("quote", "quote_mismatch"),
    ("coverage", "disposition_coverage"), ("accounting", "unaccounted_relation"),
    ("spoiler", "excluded_source"), ("ended", "excluded_source"),
])
def test_semantically_unsupported_edge_still_runs_hard_contract_checks(case, code):
    sources, proposal = retained_teacher()
    data = proposal.model_dump(mode="json")
    data["relations"][0]["predicate"] = "older_sister_of"
    for disposition in data["dispositions"]:
        disposition["relation_keys"][0][1] = "older_sister_of"
    if case == "missing_citation":
        data["relations"][0]["citations"][0]["source_id"] = "nonexistent"
    elif case == "wrong_endpoint":
        sources = SourceBundle.create(subject_id=554779, records=sources.records,
            nodes=(*sources.nodes, CharacterNode(id=133203, name="水之江梅")))
        data["relations"][0]["object_id"] = 133203
    elif case in {"tamper", "spoiler", "ended"}:
        changes = {"text": "tampered"} if case == "tamper" else {case: True}
        record = sources.records[0].model_copy(update=changes)
        if case != "tamper":
            sources, proposal = replace_record(sources, GraphProposal.model_validate(data),
                                                0, **changes)
            data = proposal.model_dump(mode="json")
        else:
            sources = SourceBundle.create(subject_id=554779, nodes=sources.nodes,
                                           records=(record, sources.records[1]))
    elif case == "quote":
        data["relations"][0]["citations"][0]["quote"] = "invented"
    elif case == "coverage":
        data["dispositions"].pop()
    elif case == "accounting":
        data["dispositions"][0].update(status="unknown", relation_keys=[])
    with pytest.raises(GraphContractError, match=code):
        validate_graph(GraphProposal.model_validate(data), sources)


def test_partial_graph_cache_roundtrip_and_old_rules_miss(tmp_path):
    sources, proposal = retained_teacher()
    # Keep one valid teacher edge and one unsupported kinship edge over the same sources.
    unsupported = proposal.relations[0].model_copy(update={"predicate": "older_sister_of"})
    proposal = proposal.model_copy(update={
        "relations": (*proposal.relations, unsupported),
        "dispositions": tuple(d.model_copy(update={"relation_keys": (
            *d.relation_keys, (160256, "older_sister_of", 133201),
        )}) for d in proposal.dispositions),
    })
    graph = validate_graph(proposal, sources)
    identity = service._identity(554779, LLMConfig())
    cache = GraphCache(identity=identity, sources=sources, graph=graph,
        source_sha256=digest(sources.model_dump(mode="json")),
        graph_sha256=digest(graph.model_dump(mode="json")),
        context_sha256=project_context(graph, {}).graph_sha256)
    path = tmp_path / "graph.json"
    save_graph_cache(path, cache)
    assert load_graph_cache(path, identity) == cache
    old = cache.model_copy(update={"identity": identity.model_copy(update={"rules_version": 2})})
    save_graph_cache(path, old)
    assert load_graph_cache(path, identity) is None


async def test_partial_semantics_prepares_ready_once_and_reuses_cache(tmp_path, monkeypatch):
    sources = sample_sources()
    sources = SourceBundle.create(subject_id=sources.subject_id, nodes=sources.nodes,
                                  records=(sources.records[0], sources.records[2],
                                           source(160270, "summary", "姐姐。", "/summary")))
    save_sources(tmp_path / "meta/character-graph-554779.sources.json", sources)
    provider = FakeProvider([RoleProposal()])
    monkeypatch.setattr(service, "_make_provider", lambda *a, **k: (provider, True))

    def no_network():
        pytest.fail("valid retained source cache must not open a client")

    monkeypatch.setattr(service, "_make_client", no_network)
    cfg = ProjectConfig(show="offline", slug="offline", animeko_subject=554779).bind_root(tmp_path)
    first = await service.prepare_character_graph(cfg)
    assert first.status == "ready"
    assert {f.predicate for f in first.context.facts} == {"gender", "relatives_with"}
    assert len(provider.calls) == 1 and provider.closed
    second = await service.prepare_character_graph(cfg)
    assert second.context == first.context and len(provider.calls) == 1


def test_unrecognized_source_url_stays_semantically_unknown():
    sources, proposal = retained_teacher()
    sources, proposal = replace_record(sources, proposal, 0, url="https://[invalid")
    graph = validate_graph(proposal, sources)
    assert not graph.relations
    assert [d.code for d in graph.diagnostics] == ["unknown_direction"]


@pytest.mark.parametrize("status", ["used", "merged"])
def test_generic_only_reverse_brother_cannot_suppress_supported_sister(status):
    sources, proposal = sample_sources(), sister_proposal()
    relative = sources.records[2]
    reverse = RelationProposal(subject_id=133203, predicate="older_brother_of", object_id=160270,
        citations=(Citation(source_id=relative.id, quote=relative.text),))
    proposal = proposal.model_copy(update={
        "relations": (*proposal.relations, reverse),
        "dispositions": (proposal.dispositions[0].model_copy(update={
            "status": status,
            "relation_keys": ((160270, "older_sister_of", 133203),
                              (133203, "older_brother_of", 160270)),
        }), proposal.dispositions[1]),
    })
    graph = validate_graph(proposal, sources)
    assert [(r.subject_id, r.predicate, r.object_id) for r in graph.relations] == [
        (160270, "older_sister_of", 133203),
    ]
    diagnostic, = graph.diagnostics
    assert diagnostic.code == "unknown_direction"
    assert diagnostic.citations[0].source == relative
    assert diagnostic.fact_ids != (graph.relations[0].fact_id,)
    disposition = next(d for d in graph.dispositions if d.source_id == relative.id)
    assert disposition.status == status
    assert disposition.relation_keys == ((160270, "older_sister_of", 133203),)
    assert [f.value for f in graph.facts] == ["男"]


@pytest.mark.parametrize("index", [0, 1])
@pytest.mark.parametrize("endpoint,valid", [
    ("matching", True), ("other", False), ("bool", False), ("string", False),
    ("missing", False), ("null", False), ("list", False),
])
def test_teacher_explicit_source_endpoint_must_match_owner(index, endpoint, valid):
    sources, proposal = retained_teacher()
    record = sources.records[index]
    row = json.loads(record.text)
    row["source"] = {
        "matching": {"id": record.owner_id}, "other": {"id": 999999},
        "bool": {"id": True}, "string": {"id": str(record.owner_id)},
        "missing": {}, "null": None, "list": [],
    }[endpoint]
    sources, proposal = replace_record(sources, proposal, index,
                                        text=canonical_json(row))
    graph = validate_graph(proposal, sources)
    if valid:
        edge, = graph.relations
        assert (edge.subject_id, edge.predicate, edge.object_id) == (160256, "teacher_of", 133201)
        assert not graph.diagnostics
    else:
        assert not graph.relations
        assert [d.code for d in graph.diagnostics] == ["unknown_direction"]
        assert all(d.status == "unknown" and not d.relation_keys for d in graph.dispositions)
