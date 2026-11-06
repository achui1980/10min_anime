"""Offline character graph fixtures shared by later feature tasks."""

import copy

import httpx

from tenmin.character_graph.context import CharacterContext, project_context
from tenmin.character_graph.models import (
    CharacterNode,
    Citation,
    FactProposal,
    GraphProposal,
    RelationDisposition,
    RelationProposal,
    SourceBundle,
    SourceRecord,
    validate_graph,
)


def source(owner_id=133203, kind="infobox", text="男", pointer="/infobox/0/value", **kw):
    if kind == "infobox":
        kw.setdefault("field_key", "性别")
        kw.setdefault("field_pointer", pointer.rsplit("/", 1)[0] + "/key")
    return SourceRecord.create(
        owner_id=owner_id, kind=kind, text=text,
        url=f"https://example.test/characters/{owner_id}", pointer=pointer, **kw,
    )


def sample_sources() -> SourceBundle:
    return SourceBundle.create(
        subject_id=554779,
        nodes=(
            CharacterNode(id=133203, name="水之江梅", name_cn="水之江梅", aliases=("梅",)),
            CharacterNode(id=160270, name="水之江松", name_cn="水之江松", aliases=("松",)),
            CharacterNode(id=160271, name="有栖", name_cn="有栖"),
            CharacterNode(id=160272, name="来理栖", name_cn="来理栖"),
            CharacterNode(id=999999, name="外部人物", reference_only=True),
        ),
        records=(
            source(),
            source(160270, "summary", "梅の姉。", "/summary"),
            source(kind="relation", text="亲属", pointer="/pages/0/rows/0",
                   target_id=160270, relation_label="亲属"),
            source(kind="relation", text="同学", pointer="/pages/0/rows/1",
                   target_id=160271, relation_label="同学", spoiler=True),
        ),
    )


def sister_proposal(*, cite_only_generic_relation=False) -> GraphProposal:
    records = sample_sources().records
    gender, summary, relative, spoiler = records
    citations = (Citation(source_id=relative.id, quote=relative.text),)
    if not cite_only_generic_relation:
        citations += (Citation(source_id=summary.id, quote=summary.text),)
    key = (160270, "older_sister_of", 133203)
    return GraphProposal(
        facts=(FactProposal(character_id=133203, predicate="gender", value="男",
                            citations=(Citation(source_id=gender.id, quote="男"),)),),
        relations=(RelationProposal(subject_id=key[0], predicate=key[1], object_id=key[2],
                                    citations=citations),),
        dispositions=(
            RelationDisposition(source_id=relative.id, status="used", relation_keys=(key,)),
            RelationDisposition(source_id=spoiler.id, status="spoiler_excluded"),
        ),
    )


def sample_context() -> CharacterContext:
    return project_context(validate_graph(sister_proposal(), sample_sources()), {})


def graph_responses():
    """Fresh endpoint-shaped payloads; actors deliberately contradict character facts."""
    names = {133203: "水之江梅", 160270: "水之江松", 160280: "旁白"}
    entries = [
        {"role": role, "character": {"id": cid, "name": names[cid], "nameCn": names[cid]},
         "actors": [{"id": 88, "name": "演员秘密", "gender": "女"}]}
        for cid, role in [(133203, 1), (133203, 2), (160270, 2), (160280, 5)]
    ]
    payloads = {"https://api.animeko.org/v2/subjects/554779/characters?withActors=true": entries}
    for cid, name in names.items():
        payloads[f"https://api.animeko.org/v2/characters/{cid}"] = {
            "character": {"id": cid, "name": name, "nameCN": name + "中"},
            "summary": "梅の姉。" if cid == 160270 else "",
            "infobox": [{"key": "性别", "value": "男"}] if cid == 133203 else [],
            "actors": [{"summary": "演员秘密", "infobox": [{"key": "性别", "value": "女"}]}],
        }
        payloads[f"https://next.bgm.tv/p1/characters/{cid}/relations"] = {
            "data": [], "total": 0,
        }
    payloads["https://next.bgm.tv/p1/characters/133203/relations"] = {
        "data": [
            {"character": {"id": 160270, "name": "水之江松"},
             "relation": {"id": 7, "name": "亲属"}, "comment": "原始注释：姉弟",
             "spoiler": False, "ended": False},
            {"character": {"id": 999999, "name": "外部人物", "nameCN": "外部中"},
             "relation": "同学", "comment": "剧透内容", "spoiler": True, "ended": False},
            {"character": {"id": 160270, "name": "水之江松"},
             "relation": "同学", "comment": "已结束", "spoiler": False, "ended": True},
        ], "total": 3,
    }
    return payloads


def graph_transport(*, fail_first_detail_id=None, payloads=None, respond=None):
    """Real HTTPX transport, exact URL allowlist, optional per-request failure injection."""
    payloads = copy.deepcopy(graph_responses() if payloads is None else payloads)
    calls = []

    async def handler(request):
        url = str(request.url)
        assert url in payloads, f"unexpected graph URL: {url}"
        assert request.method == "GET"
        calls.append(request.url.path)
        if respond is not None:
            response = await respond(request, calls)
            if response is not None:
                return response
        if (request.url.path == f"/v2/characters/{fail_first_detail_id}"
                and calls.count(request.url.path) == 1):
            return httpx.Response(503)
        return httpx.Response(200, json=payloads[url])

    return httpx.MockTransport(handler), calls
