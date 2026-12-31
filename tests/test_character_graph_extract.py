"""Deterministic graph extraction; the model is only asked for roles."""

import pytest

from tenmin.character_graph.context import project_context
from tenmin.character_graph.models import CharacterNode, SourceBundle, validate_graph
from tenmin.character_graph.normalize import RoleProposal, extract_facts, extract_roles
from tenmin.config import LLMConfig
from tenmin.script.llm import LLMTransportError

from .character_graph_fakes import sample_sources, sister_proposal, source
from .test_character_graph_relation_fix import retained_teacher
from .test_character_graph_service import FakeProvider, one_shot


def bundle(*records, nodes=None):
    base = sample_sources()
    return SourceBundle.create(subject_id=base.subject_id, nodes=nodes or base.nodes,
                               records=records)


def graph_of(sources):
    return validate_graph(extract_facts(sources), sources)


def test_sample_sources_match_the_reference_proposal():
    graph = graph_of(sample_sources())
    expected = validate_graph(sister_proposal(), sample_sources())
    assert graph == expected


def test_gender_alias_from_infobox_only_for_cast_nodes():
    sources = bundle(
        source(text="男"),
        source(160270, text="不明"),
        source(999999, text="女"),
        source(160271, text="栖栖", pointer="/infobox/1/value", field_key="别名"),
        source(160272, text="女", spoiler=True),
    )
    facts = {(f.character_id, f.predicate, f.value) for f in graph_of(sources).facts}
    assert facts == {(133203, "gender", "男"), (160271, "alias", "栖栖")}


def test_generic_relations_and_exclusions():
    rows = [
        source(kind="relation", text="同学", pointer="/pages/0/rows/0",
               target_id=160271, relation_label="同学"),
        source(160271, "relation", "同学", "/pages/0/rows/0",
               target_id=133203, relation_label="同学"),
        source(kind="relation", text="配偶", pointer="/pages/0/rows/1",
               target_id=160272, relation_label="配偶"),
        source(kind="relation", text="亲属", pointer="/pages/0/rows/2",
               target_id=160270, relation_label="亲属", ended=True),
    ]
    graph = graph_of(bundle(*rows))
    edge, = graph.relations
    assert (edge.subject_id, edge.predicate, edge.object_id) == (
        133203, "classmates_with", 160271)
    assert len(edge.citations) == 2
    assert sorted(d.status for d in graph.dispositions) == [
        "ended_excluded", "unknown", "used", "used"]


def test_reciprocal_teacher_rows():
    sources, _ = retained_teacher()
    edge, = graph_of(sources).relations
    assert edge.predicate == "teacher_of" and len(edge.citations) == 2
    one_sided = SourceBundle.create(subject_id=sources.subject_id, nodes=sources.nodes,
                                    records=sources.records[:1])
    assert not graph_of(one_sided).relations


def role_sources():
    nodes = (
        CharacterNode(id=133203, name="水之江梅"),
        CharacterNode(id=160270, name="水之江松"),
        CharacterNode(id=999999, name="外部人物", reference_only=True),
    )
    return bundle(
        source(kind="summary", text="学生会书记。[mask]前学生会长[/mask]",
               pointer="/summary"),
        source(160270, "summary", "保健室老师", "/summary"),
        source(999999, "summary", "局外人", "/summary"),
        nodes=nodes,
    )


async def roles(provider):
    events = []
    result = await extract_roles(role_sources(), provider=provider,
                                 model_config=one_shot(), usage=[], on_event=events.append)
    return result, events


async def test_roles_use_short_refs_and_drop_unquoted_values():
    provider = FakeProvider([RoleProposal(roles=(
        {"ref": "c1", "role": "学生会书记"},
        {"ref": "c1", "role": "学生会书记"},
        {"ref": "c1", "role": "前学生会长"},
        {"ref": "c2", "role": "校长"},
        {"ref": "c9", "role": "保健室老师"},
    ))])
    (facts, unknowns), _ = await roles(provider)
    user = provider.calls[0][1]
    assert "c1 | 水之江梅 | 学生会书记。" in user and "c2 | 水之江松 | 保健室老师" in user
    assert "前学生会长" not in user and "局外人" not in user
    assert role_sources().records[0].id not in user
    fact, = facts
    assert (fact.character_id, fact.predicate, fact.value) == (133203, "role", "学生会书记")
    assert unknowns == ("role_dropped:c1", "role_dropped:c2", "role_dropped:c9")


async def test_roles_without_summaries_skip_the_model():
    provider = FakeProvider([])
    assert await extract_roles(bundle(source()), provider=provider,
                               model_config=one_shot(), usage=[]) == ((), ())
    assert not provider.calls


async def test_roles_retry_once_then_raise():
    provider = FakeProvider([LLMTransportError("offline")] * 2)
    with pytest.raises(LLMTransportError):
        await roles(provider)
    assert len(provider.calls) == 2


async def test_roles_reject_stacked_retries():
    provider = FakeProvider([])
    with pytest.raises(ValueError, match="single-attempt"):
        await extract_roles(role_sources(), provider=provider, model_config=LLMConfig(),
                            usage=[])


def test_prompt_block_carries_conclusions_without_evidence():
    block = project_context(graph_of(sample_sources()), {}).prompt_block
    assert "水之江梅：性别=男" in block
    assert "来源 " not in block and "梅の姉。" not in block
