import asyncio
import hashlib
import json
from dataclasses import replace

import pytest

from tenmin.config import LLMConfig
from tenmin.models import DialogueLine, DialogueTrack
from tenmin.script.alignment import AlignmentError, CueRef, Part
from tenmin.script.alignment_cache import prepare_alignment
from tenmin.script.llm import LLMError


def row(i, target, text='走吧'):
    return {'id': i, 'parts': [{'text': text, 'dialogue_id': target}]}


class Fake:
    def __init__(self):
        self.reply = {'cues': [row(2, 3), row(1, 1)]}
        self.requests = []
        self.closed = 0

    async def complete(self, system, user, schema):
        self.requests.append(json.loads(user))
        if isinstance(self.reply, BaseException):
            raise self.reply
        return schema.model_validate(self.reply)

    async def aclose(self):
        self.closed += 1


@pytest.fixture
def fake():
    return Fake()


@pytest.fixture
def args(tmp_path, fake):
    def line(t, text='出发', **kw):
        return DialogueLine(idx=9, start=t, end=t + 1, text=text, raw='秘密', **kw)

    track = DialogueTrack(
        episode=1, duration=100, op_range=(0, 5), ed_range=(80, 90),
        preview_range=(90, 100), exclude_ranges=[(40, 42)],
        lines=[line(5), line(6, kind='screen_text'), line(7, kind='monologue'),
               line(8, suspect=True), line(9, ' '), line(4.9), line(79.1), line(95), line(39.1)],
    )
    return {
        'cues': [CueRef(1, 0, 0, '走吧'), CueRef(2, 1, 0, '走吧')], 'track': track,
        'llm': LLMConfig(), 'provider_factory': lambda: fake, 'force': False,
        'cache_path': tmp_path / 'E01.alignment.json',
        'usage_path': tmp_path / 'E01.alignment.usage.json',
        'overrides_path': tmp_path / 'E01.alignment.overrides.json',
    }


async def test_positions_repeated_text_and_lazy_hit(args, fake):
    result = await prepare_alignment(**args)
    assert result.bindings[2][0].dialogue_id == 3
    assert result.bindings[1][0].dialogue_id == 1
    assert not result.warnings
    assert fake.requests == [{'cues': [{'id': 1, 'text': '走吧'}, {'id': 2, 'text': '走吧'}],
                              'dialogue': [{'id': 1, 'text': '出发'}, {'id': 3, 'text': '出发'}]}]
    assert fake.closed == 1
    call, = json.loads(args['usage_path'].read_text())['calls']
    assert call['round'] == 'alignment' and call['ok']
    args['provider_factory'] = lambda: pytest.fail('cache hit')
    args['llm'].timeout_seconds += 1
    assert await prepare_alignment(**args) == result


@pytest.mark.parametrize('bad', [[], [row(1, 1), row(1, 3)], [row(5, 1)], [row(True, 1)],
                                  [row(1, 2)], [row(1, True)], [row(1, '1')], [row(1, 1.0)],
                                  [row(1, 1, '走')], [None], [{'id': 1}],
                                  [{'id': 1, 'parts': row(1, 1)['parts'] + row(1, 3, '')['parts']}]
                                  ])
async def test_local_fallback_preserves_later_split(args, fake, bad):
    split = [{'text': '走', 'dialogue_id': 3}, {'text': '吧', 'dialogue_id': 0}]
    fake.reply = {'cues': [*bad, {'id': 2, 'parts': split}]}
    result = await prepare_alignment(**args)
    assert result.warnings
    assert result.bindings == {1: [Part(text='走吧', dialogue_id=0)], 2: [Part(**p) for p in split]}
    assert (await prepare_alignment(**args)).bindings == result.bindings
    assert len(fake.requests) == 1


async def test_no_dialogue(args):
    args['track'].lines.clear()
    args['provider_factory'] = lambda: pytest.fail('no dialogue')
    assert not (await prepare_alignment(**args)).bindings
    assert not args['cache_path'].exists()


@pytest.mark.parametrize('reply, error', [({'cues': [row(1, 0)]}, AlignmentError),
                                         ({}, AlignmentError), (LLMError(), LLMError),
                                         (AssertionError(), AssertionError),
                                         (asyncio.CancelledError(), asyncio.CancelledError)])
async def test_failed_call(args, fake, reply, error):
    fake.reply = reply
    with pytest.raises(error):
        await prepare_alignment(**args)
    assert fake.closed == 1
    assert not args['cache_path'].exists()
    assert not json.loads(args['usage_path'].read_text())['calls'][0]['ok']


async def test_provider_configuration_error(args):
    def invalid_config():
        raise ValueError('缺少 llm.base_url')

    args['provider_factory'] = invalid_config
    with pytest.raises(AlignmentError, match='base_url'):
        await prepare_alignment(**args)
    assert not args['usage_path'].exists()


async def test_force_failure_invalidates_prior_success(args, fake):
    await prepare_alignment(**args)
    fake.reply = LLMError()
    with pytest.raises(LLMError):
        await prepare_alignment(**(args | {'force': True}))
    fake.reply = {'cues': [row(1, 3)]}
    assert (await prepare_alignment(**args)).bindings[1][0].dialogue_id == 3


async def test_identity_and_damage(args, fake):
    result = await prepare_alignment(**args)
    path = args['cache_path']
    data = json.loads(path.read_text())
    assert data['digest'] == result.digest
    data['cues'][0]['parts'][0]['dialogue_id'] = 3
    path.write_text(json.dumps(data))
    assert await prepare_alignment(**args) == result
    data['cues'][0]['parts'][0]['dialogue_id'] = 2
    payload = json.dumps(data['cues'], sort_keys=True, ensure_ascii=False)
    data['cues_sha256'] = hashlib.sha256(payload.encode()).hexdigest()
    path.write_text(json.dumps(data))
    assert await prepare_alignment(**args) == result
    path.write_bytes(b'bad')
    assert await prepare_alignment(**args) == result
    assert len(fake.requests) == 4
    track = args['track']
    for obj, name, value in [(track, 'episode', 2), (track.lines[0], 'end', 6.1),
                             (track.lines[0], 'text', '出门'), (track, 'ed_range', (81, 90)),
                             (args['llm'], 'temperature', 0.1), (args['llm'], 'model', 'new')]:
        setattr(obj, name, value)
        new = await prepare_alignment(**args)
        assert new.digest != result.digest
        result = new


@pytest.mark.parametrize('change', [{'chunk': 2}, {'ordinal': 1}, {'text': '快走'}])
async def test_cue_identity_invalidates_cache(args, fake, change):
    original = await prepare_alignment(**args)
    cue = replace(args['cues'][1], **change)
    args['cues'][1] = cue
    fake.reply = {'cues': [row(1, 1), row(2, 3, cue.text)]}
    updated = await prepare_alignment(**args)
    assert updated.digest != original.digest
    assert len(fake.requests) == 2


async def test_overrides_are_independent(args, fake):
    result = await prepare_alignment(**args)
    machine = args['cache_path'].read_bytes()
    path = args['overrides_path']
    for data in ['bad', json.dumps({'digest': 'old', 'cues': [row(1, 0)]}),
                 json.dumps({'digest': result.digest, 'cues': [row(1, 0), row(1, 3), row(2, 2)]})]:
        path.write_text(data)
        got = await prepare_alignment(**args)
        assert got.warnings and got.bindings == result.bindings
    path.write_text(json.dumps({'digest': result.digest, 'cues': [row(1, 0), row(2, 3, '改')]}))
    manual = path.read_bytes()
    for force in (False, True):
        got = await prepare_alignment(**(args | {'force': force}))
        assert got.warnings and got.bindings[1][0].dialogue_id == 0
        assert got.bindings[2] == result.bindings[2]
        assert args['cache_path'].read_bytes() == machine and path.read_bytes() == manual
    path.unlink()
    assert await prepare_alignment(**args) == result
    assert len(fake.requests) == 2
