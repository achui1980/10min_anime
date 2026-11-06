"""Final review regressions: offline replay of retained production HTTP bodies.

Sanitized retained fixtures ship beside the tests; see their README for provenance
and redactions. No request can leave MockTransport's exact allowlist.
"""

import copy
import json
from pathlib import Path

import httpx
import pytest

from tenmin.character_graph.models import (
    CharacterNode,
    Citation,
    FactProposal,
    GraphProposal,
    SourceBundle,
    validate_graph,
)
from tenmin.character_graph.sources import _profile, _relation_page, fetch_sources

RETAINED = Path(__file__).resolve().parent / "fixtures/character_graph"


def retained(index):
    return json.loads((RETAINED / f"{index:03d}.json").read_text(encoding="utf-8"))


def test_real_relation_cn_description_and_occurrence_coordinates():
    raw = retained(3)
    body, url = raw["body"], raw["url"]
    records, refs, total, _, next_url = _relation_page(
        body, 133201, url, url, set(), set(), None, 0,
    )
    assert total == 3 and next_url is None
    assert [r.relation_label for r in records] == ["老师", "同学", "同学"]
    assert [r.pointer for r in records] == ["/data/0", "/data/1", "/data/2"]
    assert [r.target_id for r in records] == [160256, 133203, 160288]
    assert all(r.url == url for r in records)
    assert all(n.reference_only for n in refs)
    for record, row in zip(records, body["data"], strict=True):
        evidence = json.loads(record.text)
        assert evidence["relation"]["cn"] == row["relation"]["cn"]
        assert evidence["relation"]["desc"] == row["relation"]["desc"]
        assert "viceVersaTo" not in evidence["relation"]
        assert "info" not in evidence["character"]


@pytest.mark.parametrize("index,alias", [(2, "陆奥小麻吕"), (4, "古都吹 寿子")])
def test_real_object_infobox_preserves_field_value_meanings_and_original_pointers(index, alias):
    raw = retained(index)
    body = raw["body"]
    cid = body["character"]["id"]
    node, records = _profile(body, cid, CharacterNode(id=cid, name="unused"), raw["url"])
    gender = next(r for r in records if r.pointer == "/infobox/fields/2/values/0/v")
    assert gender.text == "女" and gender.field_key == "性别"
    assert gender.field_pointer == "/infobox/fields/2/key"
    aliases = [r for r in records if r.field_key == "别名"]
    assert alias in [r.text for r in aliases]
    assert all(r.field_pointer == "/infobox/fields/1/key" for r in aliases)
    assert any(r.value_label == "日文名" for r in aliases)
    assert node.aliases == ()  # No expansion of finite direction authority.
    assert all("actors" not in r.pointer for r in records)
    assert "SANITIZED_ACTOR_" not in "".join(r.model_dump_json() for r in records)
    for record in records:
        value = body
        for token in record.pointer.strip("/").split("/"):
            value = value[int(token)] if isinstance(value, list) else value[token]
        assert record.text == value


@pytest.mark.parametrize("infobox", [
    None, {}, {"fields": None}, {"fields": "bad"},
    {"fields": [None, {"key": "性别", "values": None},
                {"key": "性别", "values": [None, {"v": {}}, {"v": ""}]}]},
])
def test_real_detail_missing_or_malformed_fields_stay_unknown(infobox):
    raw = retained(2)
    raw["body"]["infobox"] = infobox
    cid = raw["body"]["character"]["id"]
    _, records = _profile(raw["body"], cid, CharacterNode(id=cid, name="unused"), raw["url"])
    assert [r.kind for r in records] == ["summary"]


@pytest.mark.parametrize("key", ["别名", "喜欢的对象", "unknown", None])
def test_non_gender_field_cannot_authorize_gender(key):
    payload = {"character": {"id": 133203, "name": "梅"},
               "infobox": [{"key": key, "value": "男"}]}
    node, records = _profile(payload, 133203, CharacterNode(id=133203, name="梅"), "url")
    bundle = SourceBundle.create(subject_id=1, nodes=(node,), records=tuple(records))
    graph = validate_graph(GraphProposal(facts=(FactProposal(
        character_id=133203, predicate="gender", value="男",
        citations=(Citation(source_id=records[0].id, quote="男"),),
    ),)), bundle)
    assert graph.facts == ()
    assert [d.code for d in graph.diagnostics] == ["unknown_gender"]


def test_unrelated_opposite_sex_value_does_not_suppress_explicit_gender():
    payload = {"character": {"id": 133203, "name": "梅"}, "infobox": {"fields": [
        {"key": "性别", "values": [{"v": "男"}]},
        {"key": "别名", "values": [{"v": "女", "k": "昵称"}]},
    ]}}
    node, records = _profile(payload, 133203, CharacterNode(id=133203, name="梅"), "url")
    assert len(records) == 2
    bundle = SourceBundle.create(subject_id=1, nodes=(node,), records=tuple(records))
    graph = validate_graph(GraphProposal(facts=(FactProposal(
        character_id=133203, predicate="gender", value="男",
        citations=(Citation(source_id=records[0].id, quote="男"),),
    ),)), bundle)
    assert [(f.predicate, f.value) for f in graph.facts] == [("gender", "男")]
    assert graph.diagnostics == ()


async def test_retained_body_http_replay_keeps_nested_actors_out():
    detail, relations = retained(2), retained(3)
    cid = detail["body"]["character"]["id"]
    assert cid == 133201
    listing = retained(1)
    # Only the cast member with both completed retained responses can be replayed.
    listing_body = [r for r in listing["body"] if r["character"]["id"] == cid]
    payloads = {listing["url"]: listing_body, detail["url"]: detail["body"],
                relations["url"]: relations["body"]}
    calls = []

    def respond(request):
        calls.append(str(request.url))
        return httpx.Response(200, json=copy.deepcopy(payloads[str(request.url)]))

    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
        bundle = await fetch_sources(554779, client=client)
    assert len(calls) == len(set(calls)) == 3
    assert len([r for r in bundle.records if r.kind == "relation"]) == 3
    assert any(r.text == "女" and r.field_key == "性别" for r in bundle.records)
    assert all("actors" not in r.pointer for r in bundle.records)
    assert "SANITIZED_ACTOR_" not in bundle.model_dump_json()
