"""Stable prompt projection; glossary changes display only, never evidence."""

from __future__ import annotations

import hashlib

from pydantic import StrictInt

from .models import VerifiedFact, VerifiedGraph, VerifiedRelation, _FrozenModel, canonical_json


class CharacterContext(_FrozenModel):
    subject_id: StrictInt | None
    graph_sha256: str
    facts: tuple[VerifiedFact | VerifiedRelation, ...]
    prompt_block: str


def context_digest(context: CharacterContext) -> str:
    """Hash subject, projected facts/evidence and actual display text, excluding itself."""
    return hashlib.sha256(canonical_json(
        context.model_dump(mode="json", exclude={"graph_sha256"}),
    ).encode("utf-8")).hexdigest()


def project_context(
    graph: VerifiedGraph | None, glossary: dict[str, str],
) -> CharacterContext:
    """Return an immutable snapshot. None produces an empty prompt block."""
    facts = ()
    block = ""
    subject_id = None
    if graph is not None:
        subject_id = graph.subject_id
        names = {n.id: glossary.get(n.name) or n.name_cn or n.name for n in graph.nodes}
        facts = tuple(sorted((*graph.facts, *graph.relations), key=lambda f: f.fact_id))
        lines = ["### 人物身份与关系", "以下为背景身份资料，不证明本集动作、对白说话者或画面。"]
        for fact in facts:
            if isinstance(fact, VerifiedFact):
                label = {"gender": "性别", "role": "身份", "alias": "别名"}[fact.predicate]
                text = f"{names[fact.character_id]}：{label}={fact.value}"
            else:
                text = f"{names[fact.subject_id]} {fact.predicate} {names[fact.object_id]}"
            evidence = "；".join(f"来源 {c.source_id}「{c.quote}」" for c in fact.citations)
            lines.append(f"[{fact.fact_id}] {text}；{evidence}")
        block = "\n".join(lines)
    result = CharacterContext(subject_id=subject_id, graph_sha256="",
                              facts=facts, prompt_block=block)
    return CharacterContext(subject_id=subject_id, graph_sha256=context_digest(result),
                            facts=facts, prompt_block=block)
