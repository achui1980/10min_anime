"""Offline HTTP-boundary regressions for complete, isolated character acquisition."""

import asyncio
import hashlib
import json

import httpx
import pytest

from tenmin.character_graph.models import GraphContractError
from tenmin.character_graph.sources import GraphFetchError, fetch_sources
from tests.character_graph_fakes import graph_responses, graph_transport

LIST = "https://api.animeko.org/v2/subjects/554779/characters?withActors=true"
DETAIL = "https://api.animeko.org/v2/characters/133203"
REL = "https://next.bgm.tv/p1/characters/133203/relations"


async def fetch(payloads=None, respond=None):
    transport, calls = graph_transport(payloads=payloads, respond=respond)
    async with httpx.AsyncClient(transport=transport) as client:
        bundle = await fetch_sources(554779, client=client)
        assert not client.is_closed
    return bundle, calls


async def test_unique_cast_all_roles_top_level_only_and_external_reference():
    bundle, calls = await fetch()
    assert calls.count("/v2/subjects/554779/characters") == 1
    for cid in (133203, 160270, 160280):
        assert calls.count(f"/v2/characters/{cid}") == 1
        assert calls.count(f"/p1/characters/{cid}/relations") == 1
    assert len(calls) == 7
    nodes = {n.id: n for n in bundle.nodes}
    assert nodes[133203].cast_roles == (1, 2)
    assert nodes[160280].cast_roles == (5,)
    assert nodes[133203].name_cn == "水之江梅中"
    assert nodes[999999].reference_only and nodes[999999].name_cn == "外部中"
    assert nodes[999999].cast_roles == ()
    assert "演员秘密" not in bundle.model_dump_json()
    assert [r.text for r in bundle.records if r.kind == "infobox"] == ["男"]
    assert {r.pointer for r in bundle.records if r.kind == "summary"} == {"/summary"}
    rows = [r for r in bundle.records if r.kind == "relation"]
    assert len(rows) == 3 and len({r.id for r in rows}) == 3
    assert [(r.owner_id, r.target_id, r.relation_label, r.spoiler, r.ended) for r in rows] == [
        (133203, 160270, "亲属", False, False),
        (133203, 999999, "同学", True, False),
        (133203, 160270, "同学", False, True),
    ]
    assert rows[0].url == REL and rows[0].pointer == "/data/0"
    metadata = json.loads(rows[0].text)
    assert {k: v for k, v in metadata.items() if k != "raw_sha256"} == (
        graph_responses()[REL]["data"][0]
    )
    assert "剧透内容" in rows[1].text and "已结束" in rows[2].text


async def test_failed_request_retries_without_refetching_successes():
    transport, calls = graph_transport(fail_first_detail_id=133203)
    events = []
    async with httpx.AsyncClient(transport=transport) as client:
        bundle = await fetch_sources(554779, client=client, on_event=events.append)
    assert calls.count("/v2/characters/133203") == 2
    assert calls.count("/v2/characters/160270") == 1
    assert calls.count("/p1/characters/133203/relations") == 1
    assert bundle.subject_id == 554779
    assert any("554779" in e and "detail" in e and "1/2" in e for e in events)


@pytest.mark.parametrize("failure", ["503", "timeout", "connect"])
async def test_expected_transport_exhaustion_is_two_attempts(failure):
    async def respond(request, calls):
        if str(request.url) == DETAIL:
            if failure == "timeout":
                raise httpx.ReadTimeout("timeout", request=request)
            if failure == "connect":
                raise httpx.ConnectError("connect", request=request)
            return httpx.Response(503)
    transport, calls = graph_transport(respond=respond)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(GraphFetchError) as caught:
            await fetch_sources(554779, client=client)
        assert not client.is_closed
    assert calls.count("/v2/characters/133203") == 2
    assert caught.value.stage == "detail"
    assert caught.value.character_id == 133203 and caught.value.attempts == 2
    assert max(calls.count(p) for p in set(calls) if p != "/v2/characters/133203") == 1


@pytest.mark.parametrize("optional", [{}, {"summary": None, "infobox": None},
                                    {"summary": 12, "infobox": {"unknown": True}}])
async def test_unknown_optional_profile_fields_do_not_retry(optional):
    payloads = graph_responses()
    payloads[DETAIL] = {"character": {"id": 133203, "name": "梅", "nameCn": "梅中"}, **optional}
    bundle, calls = await fetch(payloads)
    assert calls.count("/v2/characters/133203") == 1
    assert not [r for r in bundle.records if r.owner_id == 133203 and r.kind != "relation"]
    assert [n for n in bundle.nodes if n.id == 133203][0].name_cn == "梅中"


@pytest.mark.parametrize("url,bad", [
    (LIST, {}), (LIST, [{"role": 1, "character": {"id": True, "name": "梅"}}]),
    (LIST, [{"role": True, "character": {"id": 133203, "name": "梅"}}]),
    (DETAIL, {"character": {"id": 1, "name": "梅"}}),
    (DETAIL, {"character": {"id": 133203}}),
    (REL, {"data": [], "total": True}), (REL, {"data": [], "total": -1}),
    (REL, {"data": [], "total": "0"}), (REL, {"data": []}),
    (REL, {"data": {}, "total": 0}),
    (REL, {"data": [{}], "total": 1}),
])
async def test_invalid_identity_or_coverage_is_contract_error_after_two_requests(url, bad):
    payloads = graph_responses()
    payloads[url] = bad
    transport, calls = graph_transport(payloads=payloads)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(GraphContractError):
            await fetch_sources(554779, client=client)
    assert calls.count(httpx.URL(url).path) == 2


async def test_invalid_json_retries_only_its_request():
    async def respond(request, calls):
        if str(request.url) == DETAIL:
            return httpx.Response(200, content=b"not json")
    transport, calls = graph_transport(respond=respond)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(GraphContractError, match="invalid_json"):
            await fetch_sources(554779, client=client)
    assert calls.count("/v2/characters/133203") == 2


@pytest.mark.parametrize("error", [asyncio.CancelledError, RuntimeError])
async def test_cancellation_and_programming_errors_propagate_without_retry(error):
    async def respond(request, calls):
        if str(request.url) == DETAIL:
            raise error("stop")
    transport, calls = graph_transport(respond=respond)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(error):
            await fetch_sources(554779, client=client)
    assert calls.count("/v2/characters/133203") == 1
    before = len(calls)
    await asyncio.sleep(0)
    assert len(calls) == before


async def test_all_requests_share_three_slots_and_explicit_thirty_second_timeout():
    active = peak = 0
    async def respond(request, calls):
        nonlocal active, peak
        assert request.extensions["timeout"] == {
            "connect": 30.0, "read": 30.0, "write": 30.0, "pool": 30.0,
        }
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.001)
        finally:
            active -= 1
    await fetch(respond=respond)
    assert peak == 3 and active == 0


async def test_verified_next_two_pages_and_duplicate_occurrences_survive():
    payloads = graph_responses()
    row = payloads[REL]["data"][0]
    payloads[REL] = {"data": [row, row], "total": 3, "next": "?page=2"}
    payloads[REL + "?page=2"] = {"data": [dict(row, comment="第二页")], "total": 3}
    bundle, calls = await fetch(payloads)
    rows = [r for r in bundle.records if r.kind == "relation"]
    assert len(rows) == 3 and rows[0].id != rows[1].id
    assert rows[0].text == rows[1].text
    assert rows[1].url == REL and rows[1].pointer == "/data/1"
    assert rows[2].url == REL + "?page=2" and rows[2].pointer == "/data/0"
    assert calls.count("/p1/characters/133203/relations") == 2


@pytest.mark.parametrize("next_link", [None, "https://evil.test/p1/characters/133203/relations",
    "/p1/characters/160270/relations", "http://next.bgm.tv/p1/characters/133203/relations",
    "https://user:pass@next.bgm.tv/p1/characters/133203/relations?page=2", "#loop"])
async def test_unverifiable_next_or_gap_fails_closed(next_link):
    payloads = graph_responses()
    payloads[REL]["total"] = 4
    if next_link is not None:
        payloads[REL]["next"] = next_link
    transport, calls = graph_transport(payloads=payloads)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(GraphContractError):
            await fetch_sources(554779, client=client)
    assert calls.count("/p1/characters/133203/relations") <= 2


@pytest.mark.parametrize("mode", ["loop", "duplicate", "total_change", "overflow", "empty"])
async def test_bad_page_chain_preserves_successful_pages_without_batch_retry(mode):
    payloads = graph_responses()
    row = payloads[REL]["data"][0]
    payloads[REL] = {"data": [row], "total": 3, "next": "?page=2"}
    second = {"data": [dict(row, comment="第二页")], "total": 3, "next": "?page=3"}
    if mode == "loop":
        second["next"] = REL
    elif mode == "duplicate":
        second = dict(payloads[REL])
    elif mode == "total_change":
        second["total"] = 2
    elif mode == "overflow":
        second["data"] *= 3
    else:
        second["data"] = []
    payloads[REL + "?page=2"] = second
    transport, calls = graph_transport(payloads=payloads)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(GraphContractError):
            await fetch_sources(554779, client=client)
    assert calls.count("/p1/characters/133203/relations") == 3


async def test_empty_subject_list_is_successful_and_makes_no_character_requests():
    bundle, calls = await fetch({LIST: []})
    assert bundle.nodes == bundle.records == ()
    assert calls == ["/v2/subjects/554779/characters"]


async def test_source_bundle_is_deterministic_despite_request_completion_order():
    first, _ = await fetch()
    async def respond(request, calls):
        if str(request.url) == DETAIL:
            await asyncio.sleep(0.002)
    second, _ = await fetch(respond=respond)
    assert first == second


async def test_relation_occurrence_metadata_is_lossless_but_target_actor_profile_is_not_evidence():
    payloads = graph_responses()
    row = payloads[REL]["data"][0]
    row.update({"source": {"id": 133203}, "type": 17, "remark": "原始备注",
                "custom": {"votes": [1, 2]}, "actors": [{"name": "演员秘密"}]})
    row["character"]["actors"] = [{"summary": "演员秘密"}]
    row["character"]["summary"] = "外部详情不作事实"
    bundle, _ = await fetch(payloads)
    record = [r for r in bundle.records if r.kind == "relation"][0]
    metadata = json.loads(record.text)
    assert metadata["source"] == {"id": 133203}
    assert metadata["type"] == 17 and metadata["remark"] == "原始备注"
    assert "custom" not in metadata  # Unknown containers are raw identity only, not evidence.
    assert len(metadata["raw_sha256"]) == 64
    assert "演员秘密" not in bundle.model_dump_json()
    assert "外部详情不作事实" not in bundle.model_dump_json()


async def test_redirect_is_never_followed_even_when_injected_client_enables_it():
    async def respond(request, calls):
        return httpx.Response(302, headers={"Location": "https://evil.test/image.jpg"})
    transport, calls = graph_transport(respond=respond)
    async with httpx.AsyncClient(transport=transport, follow_redirects=True) as client:
        with pytest.raises(GraphFetchError) as caught:
            await fetch_sources(554779, client=client)
    assert calls == ["/v2/subjects/554779/characters"] * 2
    assert caught.value.stage == "list" and caught.value.character_id is None


async def test_failed_second_page_retries_without_refetching_first_page():
    payloads = graph_responses()
    rows = payloads[REL]["data"]
    payloads[REL] = {"data": rows[:1], "total": 3, "next": "?page=2"}
    payloads[REL + "?page=2"] = {"data": rows[1:], "total": 3}
    second_requests = 0
    async def respond(request, calls):
        nonlocal second_requests
        if str(request.url) == REL + "?page=2":
            second_requests += 1
            if second_requests == 1:
                return httpx.Response(503)
    bundle, calls = await fetch(payloads, respond)
    assert len([r for r in bundle.records if r.kind == "relation"]) == 3
    assert second_requests == 2
    assert calls.count("/p1/characters/133203/relations") == 3


async def test_cancelled_parent_drains_inflight_requests():
    started = asyncio.Event()
    active = 0
    async def respond(request, calls):
        nonlocal active
        if request.url.path.startswith("/v2/subjects/"):
            return None
        active += 1
        started.set()
        try:
            await asyncio.Event().wait()
        finally:
            active -= 1
    transport, calls = graph_transport(respond=respond)
    async with httpx.AsyncClient(transport=transport) as client:
        task = asyncio.create_task(fetch_sources(554779, client=client))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert active == 0 and not client.is_closed
    assert all(calls.count(path) == 1 for path in calls)


async def test_repeated_page_with_different_next_link_is_not_new_coverage():
    payloads = graph_responses()
    row = payloads[REL]["data"][0]
    payloads[REL] = {"data": [row], "total": 3, "next": "?page=2"}
    payloads[REL + "?page=2"] = {"data": [row], "total": 3, "next": "?page=3"}
    # A third request would incorrectly treat duplicated page contents as coverage.
    transport, calls = graph_transport(payloads=payloads)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(GraphContractError, match="relation_page_no_progress"):
            await fetch_sources(554779, client=client)
    assert calls.count("/p1/characters/133203/relations") == 3


async def test_non_json_numeric_constant_is_contract_failure_with_two_attempts():
    async def respond(request, calls):
        if str(request.url) == REL:
            return httpx.Response(200, content=b'{"data": [], "total": 0, "x": NaN}')
    transport, calls = graph_transport(respond=respond)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(GraphContractError, match="invalid_json"):
            await fetch_sources(554779, client=client)
    assert calls.count("/p1/characters/133203/relations") == 2


@pytest.mark.parametrize("container", ["relation", "source", "custom"])
async def test_nested_actor_containers_never_enter_relation_evidence(container):
    payloads = graph_responses()
    row = payloads[REL]["data"][0]
    row[container] = {"id": 7, "name": "亲属", "comment": "原始关系注释",
                      "actors": [{"summary": "演员生平秘密", "gender": "女"}]}
    bundle, calls = await fetch(payloads)
    assert "演员生平秘密" not in bundle.model_dump_json()
    record = [r for r in bundle.records if r.kind == "relation"][0]
    evidence = json.loads(record.text)
    assert evidence["comment"] == "原始注释：姉弟"
    if container == "relation":
        assert evidence["relation"] == {
            "id": 7, "name": "亲属", "comment": "原始关系注释",
        }
    assert record.url == REL and record.pointer == "/data/0"
    assert (record.owner_id, record.target_id) == (133203, 160270)
    assert calls.count("/p1/characters/133203/relations") == 1


@pytest.mark.parametrize("key", ["nameCn", "nameCN"])
async def test_optional_target_name_objects_are_unknown_without_retry(key):
    payloads = graph_responses()
    payloads[REL]["data"][1]["character"][key] = {
        "actors": [{"summary": "演员姓名秘密"}],
    }
    bundle, calls = await fetch(payloads)
    assert "演员姓名秘密" not in bundle.model_dump_json()
    assert calls.count("/p1/characters/133203/relations") == 1


async def test_raw_occurrence_digest_preserves_identity_without_exposing_opaque_profiles():
    payloads = graph_responses()
    row = payloads[REL]["data"][0]
    row["custom"] = {"actors": [{"summary": "演员秘密一"}]}
    first, _ = await fetch(payloads)
    first_record = [r for r in first.records if r.kind == "relation"][0]
    expected = hashlib.sha256(json.dumps(
        row, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode()).hexdigest()
    assert json.loads(first_record.text)["raw_sha256"] == expected
    row["custom"]["actors"][0]["summary"] = "演员秘密二"
    second, _ = await fetch(payloads)
    second_record = [r for r in second.records if r.kind == "relation"][0]
    assert first_record.id != second_record.id
    assert first_record.pointer == second_record.pointer == "/data/0"
    assert "演员秘密" not in first.model_dump_json() + second.model_dump_json()


async def test_reordered_duplicate_page_cannot_satisfy_total_coverage():
    payloads = graph_responses()
    a, b = payloads[REL]["data"][:2]
    payloads[REL] = {"data": [a, b], "total": 4, "next": "?page=2"}
    payloads[REL + "?page=2"] = {"data": [b, a], "total": 4}
    requests = []
    async def respond(request, calls):
        requests.append(str(request.url))
    transport, _ = graph_transport(payloads=payloads, respond=respond)
    async with httpx.AsyncClient(transport=transport) as client:
        with pytest.raises(GraphContractError, match="relation_page_no_progress"):
            await fetch_sources(554779, client=client)
    assert requests.count(REL) == 1
    assert requests.count(REL + "?page=2") == 2


async def test_page_replay_comparison_keeps_multiplicity_and_original_row_coordinates():
    payloads = graph_responses()
    a, b = payloads[REL]["data"][:2]
    payloads[REL] = {"data": [a, a, b], "total": 6, "next": "?page=2"}
    payloads[REL + "?page=2"] = {"data": [b, b, a], "total": 6}
    bundle, _ = await fetch(payloads)
    rows = [r for r in bundle.records if r.kind == "relation"]
    assert len(rows) == len({r.id for r in rows}) == 6
    assert [(r.url, r.pointer) for r in rows] == [
        (REL, "/data/0"), (REL, "/data/1"), (REL, "/data/2"),
        (REL + "?page=2", "/data/0"), (REL + "?page=2", "/data/1"),
        (REL + "?page=2", "/data/2"),
    ]
