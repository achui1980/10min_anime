"""从图谱里推出对白常用的称呼（会长、某某学姊），只收能唯一对到一个人的。"""

from collections.abc import Iterable, Mapping

from .models import CharacterNode, VerifiedFact

_COUNCIL_TITLES = {
    "副会长": ("学生会副会长", "生徒会副会長"),
    "会长": ("学生会长", "学生会会长", "生徒会長", "生徒会会長"),
    "书记": ("学生会书记", "生徒会書記"),
    "会计": ("学生会会计", "生徒会会計"),
    "庶务": ("学生会庶务", "生徒会庶務"),
    "公关": ("学生会公关", "学生会宣传", "生徒会広報"),
}
_HONORIFICS = ("学姊", "学长", "老师")
_FORMER = ("前", "元")


def _title(role: str) -> str | None:
    for term, suffixes in _COUNCIL_TITLES.items():
        for suffix in suffixes:
            if role.endswith(suffix) and not role.removesuffix(suffix).endswith(_FORMER):
                return term
    return None


def discover_aliases(
    nodes: Iterable[CharacterNode],
    facts: Iterable[object],
    glossary: Mapping[str, str],
    dialogue: Iterable[str],
    manual: Mapping[str, list[str]],
) -> dict[str, list[str]]:
    """返回「显示名 → 称呼」；手写 aliases 已占用的称呼不再给。"""
    nodes = tuple(nodes)
    by_id = {node.id: node for node in nodes}
    owners: dict[str, set[int]] = {}
    for fact in facts:
        if not isinstance(fact, VerifiedFact) or fact.character_id not in by_id:
            continue
        if fact.predicate == "role" and (title := _title(fact.value)):
            owners.setdefault(title, set()).add(fact.character_id)
        elif fact.predicate == "alias":
            node = by_id[fact.character_id]
            parts = fact.value.split()
            # 只有「姓 名」拼起来正是本名时才认得出哪一段是姓；片假名读音与罗马字不算。
            if len(parts) != 2 or "".join(parts) not in (node.name, node.name_cn):
                continue
            surname = (node.name_cn or node.name)[:len(parts[0])]
            sharing = {n.id for n in nodes if (n.name_cn or n.name).startswith(surname)}
            for honorific in _HONORIFICS:
                owners.setdefault(surname + honorific, set()).update(sharing)
    text = "\n".join(dialogue)
    taken = {term.strip() for terms in manual.values() for term in terms}
    found: dict[str, list[str]] = {}
    for term, ids in owners.items():
        if len(ids) != 1 or term in taken or term not in text:
            continue
        node = by_id[next(iter(ids))]
        name = glossary.get(node.name) or node.name_cn or node.name
        found.setdefault(name, []).append(term)
    return found
