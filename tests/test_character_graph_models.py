"""Contract tests: evidence/ownership mistakes must never become prompt authority."""

import hashlib
import json

import pytest
from pydantic import ValidationError

from tenmin.character_graph.context import context_digest, project_context
from tenmin.character_graph.models import (
    Citation,
    FactProposal,
    GraphContractError,
    RelationDisposition,
    RelationProposal,
    SourceBundle,
    validate_graph,
)

from .character_graph_fakes import sample_context, sample_sources, sister_proposal, source


def change(model, **changes):
    """Revalidate replacements; model_copy(update=...) deliberately bypasses pydantic."""
    if isinstance(model, SourceBundle):
        return SourceBundle.create(subject_id=model.subject_id,
                                   nodes=changes.get("nodes", model.nodes),
                                   records=changes.get("records", model.records))
    return type(model).model_validate(model.model_dump() | changes)


def with_relation(proposal, **changes):
    return change(proposal, relations=(change(proposal.relations[0], **changes),))


def test_sister_direction_and_source_backfill():
    graph = validate_graph(sister_proposal(), sample_sources())
    edge = graph.relations[0]
    assert (edge.subject_id, edge.predicate, edge.object_id) == (
        160270, "older_sister_of", 133203,
    )
    assert {c.quote for c in edge.citations} == {"梅の姉。", "亲属"}
    assert edge.citations[0].quote == "梅の姉。"
    assert all(c.source == next(r for r in sample_sources().records if r.id == c.source_id)
               for c in edge.citations)
    expected_id = "cg:" + hashlib.sha256(
        b'[160270,"older_sister_of",133203]'
    ).hexdigest()
    assert edge.fact_id == expected_id


def test_generic_relative_cannot_alone_prove_sister():
    graph = validate_graph(sister_proposal(cite_only_generic_relation=True), sample_sources())
    assert graph.relations == ()
    assert [(f.predicate, f.value) for f in graph.facts] == [("gender", "男")]
    assert [d.code for d in graph.diagnostics] == ["unknown_direction"]
    assert any(d.status == "unknown" and not d.relation_keys for d in graph.dispositions)


@pytest.mark.parametrize("case,code", [
    ("missing_character", "unknown_character"),
    ("missing_source", "unknown_source"),
    ("wrong_endpoints", "relation_endpoints"),
    ("empty_quote", "empty_quote"),
    ("wrong_quote", "quote_mismatch"),
    ("wrong_owner", "source_ownership"),
    ("duplicate_fact", "duplicate_fact"),
    ("missing_disposition", "disposition_coverage"),
    ("duplicate_disposition", "disposition_coverage"),
    ("dangling_disposition", "disposition_relation"),
    ("empty_used", "disposition_relation"),
    ("extra_disposition", "disposition_coverage"),
    ("unused_relation", "unaccounted_relation"),
    ("spoiler", "excluded_source"),
    ("ended", "excluded_source"),
    ("actor", "forbidden_source"),
    ("reference_fact", "reference_only_fact"),
    ("ungrounded_value", "unsupported_fact_value"),
])
def test_bad_proposals_fail_closed_without_echoing_text(case, code):
    sources, proposal = sample_sources(), sister_proposal()
    fact = proposal.facts[0]
    if case == "missing_character":
        proposal = change(proposal, facts=(change(fact, character_id=123),))
    elif case == "missing_source":
        proposal = change(proposal, facts=(change(fact, citations=(
            Citation(source_id="private-model-payload", quote="男"),)),))
    elif case == "wrong_endpoints":
        proposal = with_relation(proposal, object_id=160271)
    elif case in {"empty_quote", "wrong_quote"}:
        proposal = change(proposal, facts=(change(fact, citations=(
            Citation(source_id=fact.citations[0].source_id,
                     quote=" " if case == "empty_quote" else "private-model-payload"),)),))
    elif case == "wrong_owner":
        proposal = change(proposal, facts=(change(fact, character_id=160270),))
    elif case == "duplicate_fact":
        proposal = change(proposal, facts=proposal.facts * 2)
    elif case == "missing_disposition":
        proposal = change(proposal, dispositions=proposal.dispositions[:1])
    elif case == "duplicate_disposition":
        proposal = change(proposal, dispositions=proposal.dispositions * 2)
    elif case == "extra_disposition":
        proposal = change(proposal, dispositions=(*proposal.dispositions,
            RelationDisposition(source_id=sources.records[0].id, status="unknown"),))
    elif case in {"dangling_disposition", "empty_used"}:
        keys = () if case == "empty_used" else ((133203, "teacher_of", 160270),)
        proposal = change(proposal, dispositions=(
            change(proposal.dispositions[0], relation_keys=keys), proposal.dispositions[1],))
    elif case == "unused_relation":
        proposal = change(proposal, dispositions=(
            change(proposal.dispositions[0], status="unknown", relation_keys=()),
            proposal.dispositions[1],))
    elif case in {"spoiler", "ended", "actor"}:
        kw = {case: True} if case != "actor" else {"pointer": "/actors/0/infobox/0/value"}
        record = source(**kw)
        sources = change(sources, records=(record, *sources.records[1:]))
        proposal = change(proposal, facts=(change(fact, citations=(
            Citation(source_id=record.id, quote="男"),)),))
    elif case == "reference_fact":
        proposal = change(proposal, facts=(change(fact, character_id=999999),))
    elif case == "ungrounded_value":
        proposal = change(proposal, facts=(
            change(fact, predicate="role", value="private-model-payload"),))
    with pytest.raises(GraphContractError, match=code) as exc:
        validate_graph(proposal, sources)
    assert exc.value.code == code
    assert "private-model-payload" not in str(exc.value)


@pytest.mark.parametrize("field,value", [("predicate", "sister"), ("confidence", 1),
                                        ("verified_summary", "yes")])
def test_no_free_predicates_or_model_authority(field, value):
    payload = sister_proposal().relations[0].model_dump() | {field: value}
    with pytest.raises(ValidationError):
        RelationProposal.model_validate(payload)


@pytest.mark.parametrize("predicate", ["age", "cast_gender"])
def test_fact_predicates_are_finite(predicate):
    with pytest.raises(ValidationError):
        change(sister_proposal().facts[0], predicate=predicate)


def test_unknown_gender_keeps_source_but_does_not_guess():
    record = source(text="不明")
    sources = change(sample_sources(), records=(record, *sample_sources().records[1:]))
    proposal = change(sister_proposal(), facts=(FactProposal(
        character_id=133203, predicate="gender", value="不明",
        citations=(Citation(source_id=record.id, quote="不明"),)),))
    graph = validate_graph(proposal, sources)
    assert graph.facts == ()
    assert graph.diagnostics[0].code == "unknown_gender"
    assert graph.diagnostics[0].citations[0].source == record
    assert "性别=" not in project_context(graph, {}).prompt_block


def test_explicit_gender_conflicts_are_retained_but_not_projected():
    record = source(text="女", pointer="/infobox/1/value")
    sources = change(sample_sources(), records=(*sample_sources().records, record))
    proposal = change(sister_proposal(), facts=(*sister_proposal().facts, FactProposal(
        character_id=133203, predicate="gender", value="女",
        citations=(Citation(source_id=record.id, quote="女"),)),))
    graph = validate_graph(proposal, sources)
    assert graph.facts == ()
    assert graph.diagnostics[0].code == "gender_conflict"
    assert {c.quote for c in graph.diagnostics[0].citations} == {"男", "女"}
    assert "性别=" not in project_context(graph, {}).prompt_block


def test_reverse_and_unrecognized_direction_stay_unknown():
    proposal = with_relation(sister_proposal(), subject_id=133203, object_id=160270)
    proposal = change(proposal, dispositions=(
        change(proposal.dispositions[0], relation_keys=((133203, "older_sister_of", 160270),)),
        proposal.dispositions[1],))
    graph = validate_graph(proposal, sample_sources())
    assert graph.relations == ()
    assert graph.dispositions[0].status == "unknown" or graph.dispositions[1].status == "unknown"
    assert any(d.code == "unknown_direction" for d in graph.diagnostics)


def test_arbitrary_japanese_prose_is_not_treated_as_machine_proof():
    summary = source(160270, "summary", "梅より先に生まれた姉であるらしい。", "/summary")
    sources = change(sample_sources(), records=(sample_sources().records[0], summary,
                                               *sample_sources().records[2:]))
    edge = sister_proposal().relations[0]
    proposal = with_relation(sister_proposal(), citations=(edge.citations[0], Citation(
        source_id=summary.id, quote=summary.text)))
    graph = validate_graph(proposal, sources)
    assert graph.relations == ()
    assert any(d.code == "unknown_direction" for d in graph.diagnostics)


def test_opposite_kinship_directions_are_conflicts_not_two_facts():
    proposal = sister_proposal()
    # Both candidates need independent direction evidence to be conflict authority.
    reverse_profile = source(133203, "summary", "松の姉。", "/summary")
    sources = change(sample_sources(), records=(*sample_sources().records, reverse_profile))
    reverse = change(proposal.relations[0], subject_id=133203, object_id=160270,
                     citations=(proposal.relations[0].citations[0], Citation(
                         source_id=reverse_profile.id, quote=reverse_profile.text)))
    proposal = change(proposal, relations=(*proposal.relations, reverse), dispositions=(
        change(proposal.dispositions[0], relation_keys=(
            (160270, "older_sister_of", 133203), (133203, "older_sister_of", 160270))),
        proposal.dispositions[1],))
    graph = validate_graph(proposal, sources)
    assert graph.relations == ()
    assert any(d.code == "relation_conflict" for d in graph.diagnostics)
    assert any(d.status == "conflict" for d in graph.dispositions)


def test_reflexive_edge_is_diagnostic():
    record = source(kind="relation", text="亲属", target_id=133203, relation_label="亲属",
                    pointer="/pages/0/rows/2")
    sources = change(sample_sources(), records=(*sample_sources().records, record))
    edge = RelationProposal(subject_id=133203, predicate="relatives_with", object_id=133203,
                            citations=(Citation(source_id=record.id, quote="亲属"),))
    proposal = change(sister_proposal(), relations=(*sister_proposal().relations, edge),
                      dispositions=(*sister_proposal().dispositions, RelationDisposition(
                          source_id=record.id, status="used",
                          relation_keys=((133203, "relatives_with", 133203),)),))
    graph = validate_graph(proposal, sources)
    assert len(graph.relations) == 1
    assert any(d.code == "reflexive_relation" for d in graph.diagnostics)


def test_symmetric_edges_merge_sources_and_keep_each_disposition():
    sources = sample_sources()
    first = sources.records[2]
    other = source(160270, "relation", "亲属", "/pages/1/rows/0", target_id=133203,
                   relation_label="亲属")
    sources = change(sources, records=(*sources.records, other))
    proposal = change(sister_proposal(), relations=tuple(RelationProposal(
        subject_id=r.owner_id, predicate="relatives_with", object_id=r.target_id,
        citations=(Citation(source_id=r.id, quote=r.text),)) for r in (first, other)),
        dispositions=(
            RelationDisposition(source_id=first.id, status="used",
                                relation_keys=((133203, "relatives_with", 160270),)),
            sister_proposal().dispositions[1],
            RelationDisposition(source_id=other.id, status="merged",
                                relation_keys=((160270, "relatives_with", 133203),)),))
    graph = validate_graph(proposal, sources)
    assert len(graph.relations) == 1
    assert (graph.relations[0].subject_id, graph.relations[0].object_id) == (133203, 160270)
    assert {c.source_id for c in graph.relations[0].citations} == {first.id, other.id}
    assert len(graph.dispositions) == 3


@pytest.mark.parametrize("status", ["spoiler_excluded", "ended_excluded"])
def test_exclusion_status_must_match_source_flags(status):
    proposal = change(sister_proposal(), relations=(), dispositions=(
        change(sister_proposal().dispositions[0], status=status, relation_keys=()),
        sister_proposal().dispositions[1],))
    with pytest.raises(GraphContractError, match="disposition_exclusion"):
        validate_graph(proposal, sample_sources())


def test_multiple_citations_cannot_smuggle_unrelated_owner():
    record = source(160271, "summary", "梅の姉。", "/summary")
    sources = change(sample_sources(), records=(*sample_sources().records, record))
    proposal = with_relation(sister_proposal(), citations=(
        *sister_proposal().relations[0].citations,
        Citation(source_id=record.id, quote=record.text)))
    with pytest.raises(GraphContractError, match="source_ownership"):
        validate_graph(proposal, sources)


def test_source_ids_bind_coordinates_content_and_flags():
    record = source()
    assert record.id == source().id
    assert len(record.id) == 64
    for changed in (source(pointer="/infobox/1/value"), source(text="女"), source(spoiler=True)):
        assert changed.id != record.id
    changed = change(record, text="女")
    sources = change(sample_sources(), records=(changed, *sample_sources().records[1:]))
    with pytest.raises(GraphContractError, match="source_identity"):
        validate_graph(sister_proposal(), sources)


@pytest.mark.parametrize("field", ["nodes", "records"])
def test_source_inventory_rejects_duplicate_ids(field):
    sources = sample_sources()
    sources = change(sources, **{field: getattr(sources, field) * 2})
    with pytest.raises(GraphContractError, match="duplicate_" + field):
        validate_graph(sister_proposal(), sources)


def test_order_independent_ids_inventory_and_context():
    sources, proposal = sample_sources(), sister_proposal()
    other = SourceBundle.create(subject_id=sources.subject_id, nodes=sources.nodes[::-1],
                                records=sources.records[::-1])
    assert other.inventory_sha256 == sources.inventory_sha256
    reordered = change(proposal, dispositions=proposal.dispositions[::-1],
                       relations=(change(proposal.relations[0],
                                         citations=proposal.relations[0].citations[::-1]),))
    a = project_context(validate_graph(proposal, sources), {})
    b = project_context(validate_graph(reordered, other), {})
    assert a == b
    assert context_digest(a) == context_digest(b) == a.graph_sha256
    assert "以下为背景身份资料，不证明本集动作、对白说话者或画面。" in a.prompt_block
    assert "水之江梅：性别=男" in a.prompt_block
    assert "水之江松 older_sister_of 水之江梅" in a.prompt_block


def test_names_change_digest_but_do_not_create_identity_facts():
    graph = validate_graph(sister_proposal(), sample_sources())
    a, b = project_context(graph, {}), project_context(graph, {"水之江梅": "Ume"})
    assert context_digest(a) != context_digest(b)
    assert "Ume：性别=男" in b.prompt_block
    assert graph.nodes[0].name == "水之江梅"
    assert context_digest(project_context(graph, {"未出现": "unused"})) == context_digest(a)
    assert {n.id for n in graph.nodes if n.name in {"有栖", "来理栖"}} == {160271, 160272}
    assert all(f.character_id != 999999 for f in graph.facts)


def test_context_none_is_empty_and_shared_fixture_matches():
    assert project_context(None, {}).prompt_block == ""
    graph = validate_graph(sister_proposal(), sample_sources())
    assert sample_context() == project_context(graph, {})


def test_all_shared_collections_are_immutable_and_json_roundtrip_safe():
    sources, proposal = sample_sources(), sister_proposal()
    graph = validate_graph(proposal, sources)
    context = project_context(graph, {})
    for model in (sources, proposal, graph, context):
        assert type(model).model_validate_json(model.model_dump_json()) == model
        for value in model.__dict__.values():
            assert not isinstance(value, (list, dict, set))
    with pytest.raises(ValidationError):
        graph.nodes[0].name = "changed"
    with pytest.raises((AttributeError, TypeError)):
        context.facts.append(graph.facts[0])
    dumped = json.loads(context.model_dump_json())
    dumped["facts"].clear()
    assert context.facts
    assert graph.facts


def test_role_and_alias_require_verbatim_value_and_owned_profile():
    record = source(text="生徒会長、別名ウメ", pointer="/summary", kind="summary")
    sources = change(sample_sources(), records=(*sample_sources().records, record))
    facts = tuple(FactProposal(character_id=133203, predicate=p, value=v,
                              citations=(Citation(source_id=record.id, quote=record.text),))
                  for p, v in (("role", "生徒会長"), ("alias", "ウメ")))
    graph = validate_graph(change(sister_proposal(), facts=facts), sources)
    assert {f.value for f in graph.facts} == {"生徒会長", "ウメ"}


def test_proposal_unknowns_survive_as_non_prompt_diagnostics():
    graph = validate_graph(change(sister_proposal(), unknowns=("方向不明",)), sample_sources())
    assert any(d.code == "proposal_unknown" and d.reason == "方向不明" for d in graph.diagnostics)
    assert "方向不明" not in project_context(graph, {}).prompt_block


def test_gender_substring_in_arbitrary_prose_is_not_explicit_gender():
    record = source(text="男性ではないかもしれない", pointer="/summary", kind="summary")
    sources = change(sample_sources(), records=(record, *sample_sources().records[1:]))
    proposal = change(sister_proposal(), facts=(FactProposal(
        character_id=133203, predicate="gender", value="男",
        citations=(Citation(source_id=record.id, quote=record.text),)),))
    graph = validate_graph(proposal, sources)
    assert graph.facts == ()
    assert any(d.code == "unknown_gender" for d in graph.diagnostics)


def test_empty_citations_cannot_create_facts():
    proposal = change(sister_proposal(), facts=(
        change(sister_proposal().facts[0], citations=()),))
    with pytest.raises(GraphContractError, match="missing_citations"):
        validate_graph(proposal, sample_sources())


def test_source_coordinate_change_requires_new_citation_but_keeps_fact_id():
    old = sample_sources()
    record = source(pointer="/infobox/7/value")
    sources = change(old, records=(record, *old.records[1:]))
    with pytest.raises(GraphContractError, match="unknown_source"):
        validate_graph(sister_proposal(), sources)
    proposal = change(sister_proposal(), facts=(change(sister_proposal().facts[0], citations=(
        Citation(source_id=record.id, quote="男"),)),))
    before = validate_graph(sister_proposal(), old)
    after = validate_graph(proposal, sources)
    assert before.facts[0].fact_id == after.facts[0].fact_id
    assert context_digest(project_context(before, {})) != context_digest(project_context(after, {}))


def test_inventory_digest_mismatch_fails_closed():
    sources = sample_sources().model_copy(update={"inventory_sha256": "0" * 64})
    with pytest.raises(GraphContractError, match="inventory_identity"):
        validate_graph(sister_proposal(), sources)


def test_relation_cannot_use_actor_data_even_as_exact_clause():
    record = source(160270, "relation", "亲属", "/actors/0/relations/0",
                    target_id=133203, relation_label="亲属")
    sources = change(sample_sources(), records=(*sample_sources().records, record))
    with pytest.raises(GraphContractError, match="forbidden_source"):
        validate_graph(sister_proposal(), sources)


def test_quote_cannot_turn_a_negated_clause_into_direction_authority():
    record = source(160270, "summary", "梅の姉。でもこれは誤情報。", "/summary")
    sources = change(sample_sources(), records=(sample_sources().records[0], record,
                                               *sample_sources().records[2:]))
    proposal = with_relation(sister_proposal(), citations=(
        sister_proposal().relations[0].citations[0],
        Citation(source_id=record.id, quote="梅の姉。")))
    graph = validate_graph(proposal, sources)
    assert graph.relations == ()
    assert any(d.code == "unknown_direction" for d in graph.diagnostics)


@pytest.mark.parametrize("flag,status", [("spoiler", "spoiler_excluded"),
                                         ("ended", "ended_excluded")])
def test_excluded_relation_rows_are_retained_without_adoption(flag, status):
    sources = sample_sources()
    record = source(kind="relation", text="亲属", pointer="/pages/0/rows/2",
                    target_id=999999, relation_label="亲属", **{flag: True})
    sources = change(sources, records=(*sources.records, record))
    proposal = change(sister_proposal(), dispositions=(*sister_proposal().dispositions,
        RelationDisposition(source_id=record.id, status=status)))
    graph = validate_graph(proposal, sources)
    assert len(graph.dispositions) == 3
    assert next(d for d in graph.dispositions if d.source_id == record.id).status == status


def test_reference_only_target_can_have_sourced_generic_edge():
    record = source(kind="relation", text="亲属", pointer="/pages/0/rows/2",
                    target_id=999999, relation_label="亲属")
    sources = change(sample_sources(), records=(*sample_sources().records, record))
    key = (133203, "relatives_with", 999999)
    edge = RelationProposal(subject_id=key[0], predicate=key[1], object_id=key[2],
                            citations=(Citation(source_id=record.id, quote="亲属"),))
    proposal = change(sister_proposal(), relations=(*sister_proposal().relations, edge),
                      dispositions=(*sister_proposal().dispositions, RelationDisposition(
                          source_id=record.id, status="used", relation_keys=(key,))))
    graph = validate_graph(proposal, sources)
    assert any(r.object_id == 999999 for r in graph.relations)
    assert not any(f.character_id == 999999 for f in graph.facts)


def test_proposal_cannot_replace_source_nodes_or_inject_trust():
    from tenmin.character_graph.models import GraphProposal

    for fields in ({"nodes": []}, {"confidence": 1}, {"verified_summary": "invented"}):
        with pytest.raises(ValidationError):
            GraphProposal.model_validate(fields)


def test_duplicate_directed_edge_is_rejected():
    proposal = change(sister_proposal(), relations=sister_proposal().relations * 2)
    with pytest.raises(GraphContractError, match="duplicate_relation"):
        validate_graph(proposal, sample_sources())


def test_source_and_proposal_inputs_cannot_retain_mutable_collection_aliases():
    from tenmin.character_graph.models import CharacterNode, GraphProposal

    aliases = ["梅"]
    node = CharacterNode(id=133203, name="水之江梅", aliases=aliases)
    facts = list(sister_proposal().facts)
    proposal = GraphProposal(facts=facts)
    aliases.clear()
    facts.clear()
    assert node.aliases == ("梅",)
    assert len(proposal.facts) == 1
    assert isinstance(proposal.facts[0].citations, tuple)


@pytest.mark.parametrize("proposed_value", ["男", "女"])
def test_source_gender_conflict_cannot_be_hidden_by_omitting_proposal(proposed_value):
    female = source(text="女", pointer="/infobox/1/value")
    sources = change(sample_sources(), records=(*sample_sources().records, female))
    record = sources.records[0] if proposed_value == "男" else female
    proposal = change(sister_proposal(), facts=(FactProposal(
        character_id=133203, predicate="gender", value=proposed_value,
        citations=(Citation(source_id=record.id, quote=proposed_value),)),))
    graph = validate_graph(proposal, sources)
    assert graph.facts == ()
    diagnostic, = (d for d in graph.diagnostics if d.code == "gender_conflict")
    assert {c.source_id for c in diagnostic.citations} == {sources.records[0].id, female.id}
    assert {c.quote for c in diagnostic.citations} == {"男", "女"}
    assert "性别=" not in project_context(graph, {}).prompt_block
    reordered = change(sources, records=sources.records[::-1])
    assert validate_graph(proposal, reordered) == graph


@pytest.mark.parametrize("flag", ["spoiler", "ended"])
def test_excluded_gender_source_does_not_override_usable_evidence(flag):
    female = source(text="女", pointer="/infobox/1/value", **{flag: True})
    sources = change(sample_sources(), records=(*sample_sources().records, female))
    graph = validate_graph(sister_proposal(), sources)
    assert [f.value for f in graph.facts] == ["男"]
    assert not any(d.code == "gender_conflict" for d in graph.diagnostics)


@pytest.mark.parametrize("field", ["name", "name_cn", "aliases"])
@pytest.mark.parametrize("object_id", [133203, 160271])
def test_shared_source_name_cannot_authorize_either_endpoint(field, object_id):
    sources = sample_sources()
    shared = ("梅",) if field == "aliases" else "梅"
    nodes = tuple(change(n, **{field: shared}) if n.id == 160271 else n for n in sources.nodes)
    sources = change(sources, nodes=nodes)
    summary = sources.records[1]
    edge = RelationProposal(subject_id=160270, predicate="older_sister_of", object_id=object_id,
                            citations=(Citation(source_id=summary.id, quote=summary.text),))
    proposal = change(sister_proposal(), relations=(edge,), dispositions=(
        change(sister_proposal().dispositions[0], status="unknown", relation_keys=()),
        sister_proposal().dispositions[1],))
    graph = validate_graph(proposal, sources)
    assert graph.relations == ()
    diagnostic, = (d for d in graph.diagnostics if d.code == "unknown_direction")
    assert diagnostic.citations[0].source == summary
    assert "older_sister_of" not in project_context(graph, {}).prompt_block


@pytest.mark.parametrize("left,right,left_term,right_term", [
    ("older_sister_of", "older_brother_of", "姉", "兄"),
    ("younger_sister_of", "younger_brother_of", "妹", "弟"),
    ("mother_of", "father_of", "母", "父"),
])
def test_same_direction_sex_specific_conflicts_withhold_both_edges(
    left, right, left_term, right_term,
):
    sources = sample_sources()
    profiles = tuple(source(160270, "infobox", f"梅の{term}。", f"/infobox/{i}/value")
                     for i, term in enumerate((left_term, right_term)))
    sources = change(sources, records=(*sources.records, *profiles))
    edges = tuple(RelationProposal(subject_id=160270, predicate=predicate, object_id=133203,
                                   citations=(Citation(source_id=r.id, quote=r.text),))
                  for predicate, r in zip((left, right), profiles, strict=True))
    proposal = change(sister_proposal(), relations=edges, dispositions=(
        change(sister_proposal().dispositions[0], status="unknown", relation_keys=()),
        sister_proposal().dispositions[1],))
    graph = validate_graph(proposal, sources)
    assert graph.relations == ()
    conflicts = tuple(d for d in graph.diagnostics if d.code == "relation_conflict")
    assert len(conflicts) == 2
    assert {c.source_id for d in conflicts for c in d.citations} == {r.id for r in profiles}
    assert left not in project_context(graph, {}).prompt_block
    assert right not in project_context(graph, {}).prompt_block


def test_review_sister_brother_conflict_updates_used_disposition():
    brother = source(160270, "infobox", "梅の兄。", "/infobox/0/value")
    sources = change(sample_sources(), records=(*sample_sources().records, brother))
    edge = RelationProposal(subject_id=160270, predicate="older_brother_of", object_id=133203,
                            citations=(Citation(source_id=brother.id, quote=brother.text),))
    proposal = change(sister_proposal(), relations=(*sister_proposal().relations, edge))
    graph = validate_graph(proposal, sources)
    assert graph.relations == ()
    disposition = next(d for d in graph.dispositions if d.source_id == sources.records[2].id)
    assert disposition.status == "conflict"
    assert disposition.relation_keys == ()


@pytest.mark.parametrize("specific,term", [("mother_of", "母"), ("father_of", "父")])
def test_parent_and_sex_specific_parent_are_compatible(specific, term):
    sources = sample_sources()
    profiles = tuple(source(160270, "infobox", f"梅の{word}。", f"/infobox/{i}/value")
                     for i, word in enumerate((term, "親")))
    sources = change(sources, records=(*sources.records, *profiles))
    edges = tuple(RelationProposal(subject_id=160270, predicate=predicate, object_id=133203,
                                   citations=(Citation(source_id=r.id, quote=r.text),))
                  for predicate, r in zip((specific, "parent_of"), profiles, strict=True))
    proposal = change(sister_proposal(), relations=edges, dispositions=(
        change(sister_proposal().dispositions[0], status="unknown", relation_keys=()),
        sister_proposal().dispositions[1],))
    graph = validate_graph(proposal, sources)
    assert {r.predicate for r in graph.relations} == {specific, "parent_of"}
    assert not any(d.code == "relation_conflict" for d in graph.diagnostics)
