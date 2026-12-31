import asyncio
import hashlib
import json

import pytest

from tenmin.config import LLMConfig
from tenmin.models import DialogueLine, DialogueTrack
from tenmin.script.event_cache import EventError, prepare_events
from tenmin.script.events import format_events
from tenmin.script.llm import LLMError
from tests.fakes import FakeProvider


def candidate(**changes):
    return {
        'title': '误会', 'type': '反转', 'setup': '以为得奖', 'payoff': '只是抽签',
        'why': '预期落差', 'uncertain': False, 'score': 8, 'hook': 10, 'ids': [2, 3], 'key': 3,
    } | changes


@pytest.fixture
def args(tmp_path):
    lines = [DialogueLine(idx=77, start=i, end=i+1, text=text, raw=text)
             for i, text in enumerate(['禁1', '我得奖了？', '只是抽签。', '禁2', '禁3', '禁4',
                                       '禁5', '禁6', '  '])]
    lines[1].kind = 'monologue'
    lines[5].suspect = True
    lines[6].kind = 'screen_text'
    track = DialogueTrack(episode=2, duration=9, lines=lines, op_range=(0.5, 1),
                          ed_range=(3, 4), preview_range=(4, 5), exclude_ranges=[(7, 8)])
    return {
        'path': tmp_path / 'E02.events.json', 'track': track, 'glossary': {}, 'aliases': {},
        'character_context': None, 'llm': LLMConfig(), 'usage': [], 'force': False,
    }


async def test_positions_and_cache(args):
    rows = [candidate(score=1), candidate(key_timestamp=888, evidence=[]), candidate(title='同分'),
            *(candidate(ids=[3, i]) for i in (1, 4, 5, 6, 7, 8, 9, 99, 3)),
            candidate(key=1), candidate(ids=[2]), candidate(ids=[]), None]
    provider = FakeProvider([{'events': rows}])
    result = await prepare_events(provider=provider, **args)
    track = args['track']
    event, = result.events
    assert event.key_timestamp == track.lines[event.key-1].start
    assert event.title == '误会' and event.evidence[1].text == '只是抽签。'
    assert event.evidence[1].idx == 77 and result.warnings and not result.cached
    assert '禁' not in provider.calls[0]['user']
    assert '77' in format_events(result.events, track)
    hit = await prepare_events(provider=provider, **args)
    assert hit.cached and hit.events == result.events
    assert len(provider.calls) == 1
    assert [u.round for u in args['usage']] == ['events']


async def test_render_key_idx_instead_of_first_evidence_idx(args):
    args['track'].lines[2].idx = 91
    result = await prepare_events(provider=FakeProvider([{'events': [candidate()]}]), **args)
    block = format_events(result.events, args['track'])
    assert '关键台词 idx=91 ' in block and '「只是抽签。」' in block


async def test_rebind_evidence_even_with_matching_checksum(args):
    provider = FakeProvider([{'events': [candidate()]}] * 2)
    first = await prepare_events(provider=provider, **args)
    path = args['path']
    data = json.loads(path.read_text())

    def checksum():
        payload = json.dumps(data['events'], sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload.encode()).hexdigest()

    assert checksum() == data['events_sha256']
    data['events'][0]['evidence'][0]['text'] = '伪造'
    data['events_sha256'] = checksum()
    path.write_text(json.dumps(data))
    refreshed = await prepare_events(provider=provider, **args)
    assert not refreshed.cached and refreshed.events == first.events
    assert len(provider.calls) == 2


async def test_no_dialogue(args):
    args['track'].lines.clear()
    result = await prepare_events(provider=FakeProvider([]), **args)
    assert not result.events and not args['path'].exists() and not args['usage']
    assert format_events([], args['track']) == ''


@pytest.mark.parametrize('bad', [True, '9', -1, 10.1, float('nan'), float('inf'), None])
async def test_invalid_scores_and_overrides(args, bad):
    provider = FakeProvider([{'events': [candidate(score=bad), candidate(key=2, score=0)]}])
    result = await prepare_events(provider=provider, **args)
    event, = result.events
    assert result.warnings and event.key == 2
    path = args['path'].with_suffix('.overrides.json')
    text = json.dumps({event.id: {'score': 9, 'hook': bad}, 'unknown': {'score': 5}})
    path.write_text(text)
    hit = await prepare_events(provider=provider, **args)
    assert hit.cached and len(hit.warnings) >= 2 and path.read_text() == text
    assert (hit.events[0].score, hit.events[0].hook) == (9, 10)
    path.unlink()
    assert (await prepare_events(provider=provider, **args)).events == [event]


async def test_refresh_failure_and_recovery(args):
    good = {'events': [candidate()]}
    provider = FakeProvider([good, {'events': [candidate(key=999)]}, good, {}, good])
    await prepare_events(provider=provider, **args)
    path = args['path']
    old, stamp = path.read_bytes(), path.stat().st_mtime_ns
    for _ in range(2):
        with pytest.raises(EventError):
            await prepare_events(provider=provider, **(args | {'force': True}))
        assert path.read_bytes() == old
        assert not (await prepare_events(provider=provider, **args)).cached
        assert path.stat().st_mtime_ns == stamp
    assert [u.ok for u in args['usage']] == [True, False, True, False, True]


@pytest.mark.parametrize(('error', 'expected'), [
    (LLMError, EventError), (RuntimeError, RuntimeError), (OSError, OSError),
    (asyncio.CancelledError, asyncio.CancelledError),
])
async def test_provider_failure(args, error, expected):
    class Broken:
        async def complete(self, *params):
            raise error('failed')

    with pytest.raises(expected) as caught:
        await prepare_events(provider=Broken(), **args)
    assert type(caught.value) is expected
    assert not args['usage'][0].ok and not args['path'].exists()


async def test_recheck_and_changed_inputs(args):
    provider = FakeProvider([{'events': [candidate()]}] * 6)
    first = await prepare_events(provider=provider, **args)
    path = args['path']
    data = json.loads(path.read_text())
    data['events'][0]['evidence'][0]['text'] = '伪造'
    path.write_text(json.dumps(data))
    assert (await prepare_events(provider=provider, **args)).events == first.events
    path.write_bytes(b'\xff')
    assert not (await prepare_events(provider=provider, **args)).cached
    args['llm'].temperature = 0.2
    assert not (await prepare_events(provider=provider, **args)).cached
    args['track'].lines[2].speaker = '路人（推测）'
    assert not (await prepare_events(provider=provider, **args)).cached
    args['track'].lines[2].text = '换了台词'
    assert (await prepare_events(provider=provider, **args)).events[0].id != first.events[0].id
    assert len(provider.calls) == 6


async def test_mystery_and_ranking(args):
    args['track'].lines[1].text = '谁拿走了钥匙？'
    args['track'].lines[2].text = '门从外面锁上了。'
    provider = FakeProvider([{'events': [candidate(title='门锁', type='线索', setup='钥匙消失',
        payoff='未解', why='疑点', uncertain=True), candidate(title='钥匙', type='悬念',
        setup='寻找钥匙', payoff='未解', why='动机未知', key=2, score=7)]}])
    result = await prepare_events(provider=provider, **args)
    first, second = result.events
    path = args['path'].with_suffix('.overrides.json')
    path.write_text(json.dumps({first.id: {'score': 1}, second.id: {'hook': 0}}))
    hit = await prepare_events(provider=provider, **args)
    assert [e.key for e in hit.events] == [2, 3] and hit.events[0].hook == 0
    block = format_events(hit.events, args['track'])
    assert '存疑' in block and '门从外面锁上了。' in block
    assert '谁拿走了钥匙？' in provider.calls[0]['user']
