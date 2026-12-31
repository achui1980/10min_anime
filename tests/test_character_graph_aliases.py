from tenmin.character_graph.aliases import discover_aliases
from tenmin.character_graph.models import CharacterNode, VerifiedFact

NODES = (
    CharacterNode(id=1, name="古都吹寿子", name_cn="古都吹寿子"),
    CharacterNode(id=2, name="陸奥こまろ", name_cn="陆奥驹絽"),
    CharacterNode(id=3, name="照井有栖", name_cn="照井有栖"),
    CharacterNode(id=4, name="照井来理栖", name_cn="照井来理栖"),
)


def fact(character_id, predicate, value):
    return VerifiedFact(fact_id=f"cg:{character_id}:{predicate}:{value}", character_id=character_id,
                        predicate=predicate, value=value, citations=())


def test_unique_council_title_in_dialogue_becomes_alias():
    facts = (fact(1, "role", "学生会长"), fact(3, "role", "学生会会计"))
    found = discover_aliases(NODES, facts, {}, ["会长，妳果然在这里吗"], {})
    assert found == {"古都吹寿子": ["会长"]}


def test_japanese_council_title_maps_to_chinese_term():
    found = discover_aliases(NODES, (fact(1, "role", "生徒会書記"),), {}, ["书记呢"], {})
    assert found == {"古都吹寿子": ["书记"]}


def test_title_held_by_two_or_former_holder_is_skipped():
    two = (fact(1, "role", "学生会长"), fact(2, "role", "学生会长"))
    assert discover_aliases(NODES, two, {}, ["会长"], {}) == {}
    former = (fact(1, "role", "前学生会长"),)
    assert discover_aliases(NODES, former, {}, ["会长"], {}) == {}


def test_unique_surname_honorific_uses_glossary_display_name():
    facts = (fact(2, "alias", "陸奥 こまろ"), fact(3, "alias", "照井 有栖"))
    found = discover_aliases(
        NODES, facts, {"陸奥こまろ": "小麻吕"}, ["陆奥学姊！", "照井学姊"], {},
    )
    # 照井 has two characters, so it stays unresolved.
    assert found == {"小麻吕": ["陆奥学姊"]}


def test_manual_alias_wins():
    facts = (fact(1, "role", "学生会长"),)
    assert discover_aliases(NODES, facts, {}, ["会长"], {"陆奥驹絽": ["会长"]}) == {}
