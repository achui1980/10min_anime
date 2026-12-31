import asyncio
import json

import pytest
from typer.testing import CliRunner

from tenmin import cli, pipeline
from tenmin.config import load_project
from tenmin.models import DialogueLine, DialogueTrack, SignalReport
from tenmin.pipeline import Paths, run_pipeline, run_script
from tenmin.script.events import EventError
from tests.fakes import FakeProvider, FakeReporter
from tests.test_pipeline import fake_script_response


def project(tmp_path, numbers=(2,)):
    root = tmp_path / 'demo'
    root.mkdir()
    config = root / 'project.yaml'
    config.write_text('show: 测试\nslug: demo\ntarget_seconds: 240\n'
                      'llm: {factual_review_enabled: false}\nepisodes:\n' + ''.join(
                          f'- number: {n}\n  video: {n}.mp4\n' for n in numbers))
    paths = Paths(root)
    for n in numbers:
        track = DialogueTrack(episode=n, duration=1000, lines=[
            DialogueLine(idx=i, start=i, end=i+1, text=text, raw=text)
            for i, text in [(7, '门锁了'), (9, '钥匙还在里面')]
        ])
        artifacts = [(paths.dialogue(n), track), (paths.signals(n), SignalReport(episode=n))]
        for path, model in artifacts:
            path.parent.mkdir(exist_ok=True)
            path.write_text(model.model_dump_json())
    return load_project(config), paths


ROW = {'title': '密室疑问', 'type': '线索', 'setup': '锁门', 'payoff': '未解', 'why': '矛盾',
       'uncertain': True, 'score': 8, 'hook': 7, 'ids': [1, 2], 'key': 2}
REPLY = {'events': [ROW, dict(ROW, key=1, title='关门', score=5)]}
BAD = {'events': [dict(ROW, key=3)]}


def test_cli_events_persist_and_rerank_without_signals(tmp_path, monkeypatch):
    _, paths = project(tmp_path)
    paths.signals(2).unlink()
    provider = FakeProvider([REPLY, BAD])
    monkeypatch.setattr(cli, 'build_provider', lambda *_: provider)
    args = ['run', 'demo', '--work-dir', str(tmp_path), '--only', 'events']
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert '密室疑问' in result.output and '未命中' in result.output
    assert not paths.script(2).exists()
    name = json.loads(paths.events(2).read_text())['events'][1]['id']
    paths.events_overrides(2).write_text(json.dumps({name: {'score': 9}}))
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 0, result.output
    assert all(x in result.output for x in ['缓存命中', str(paths.events(2)), '存疑', '门锁了',
                                            'score=9', 'hook=7', '00:00:07', f'1. {name}'])
    assert result.output.index('关门') < result.output.index('密室疑问')
    result = CliRunner().invoke(cli.app, [*args, '--force'])
    assert result.exit_code == 1 and '无效' in result.output
    assert not paths.script(2).exists()


async def test_fresh_script_skips_after_event_preparation_and_keeps_warnings(tmp_path):
    cfg, p = project(tmp_path, (1, 2))
    cfg.events.enabled = True
    cfg.llm.script_concurrency = 2
    main = FakeProvider([REPLY, fake_script_response(1), REPLY, fake_script_response(2)])
    reporter = FakeReporter()

    async def run():
        reporter.calls.clear()
        warnings = await run_pipeline(cfg, main, only=['script'], reporter=reporter)
        stages = [c[0] for c in reporter.calls if c[0].startswith('stage_') and c[1] == 'script']
        return stages, warnings

    stages, _ = await run()
    assert stages == ['stage_start', 'stage_done'] * 2
    p.events_overrides(2).write_text('{"unknown":{"score":1}}')
    stages, warnings = await run()
    assert any('未知事件 ID unknown' in w for w in warnings)
    assert stages == ['stage_skip'] * 2
    assert len(main.calls) == 4


@pytest.mark.parametrize('review_enabled', [True, False])
async def test_events_only_uses_reviewer_for_graph_roles_once(tmp_path, monkeypatch, review_enabled):
    from tenmin.character_graph import service
    from tenmin.character_graph.cache import save_sources
    from tenmin.character_graph.normalize import RoleProposal
    from tenmin.config import ReviewerConfig
    from tests.character_graph_fakes import sample_sources

    cfg, p = project(tmp_path)
    sources = sample_sources()
    cfg.animeko_subject = sources.subject_id
    cfg.llm.factual_review_enabled = review_enabled
    cfg.llm.factual_reviewer = ReviewerConfig(model='independent')
    save_sources(p.root / 'meta' / f'character-graph-{sources.subject_id}.sources.json', sources)
    monkeypatch.setattr(service, '_make_client', lambda: pytest.fail('unexpected fetch'))
    roles = FakeProvider([RoleProposal()])

    def make_provider(config, *, reviewer):
        assert reviewer and config.model == 'independent'
        return roles, False

    monkeypatch.setattr(service, '_make_provider', make_provider)
    main = FakeProvider([REPLY])
    for _ in range(2):
        await run_pipeline(cfg, main, only=['events'], reviewer=FakeProvider([]))
    assert [call['schema'] for call in roles.calls] == [RoleProposal]
    assert len(main.calls) == 1 and p.events(2).exists() and not p.script(2).exists()


@pytest.mark.asyncio
async def test_consumption_and_force(tmp_path):
    cfg, p = project(tmp_path)
    script = fake_script_response()
    main = FakeProvider([script, REPLY, script, script, script, script, script])

    async def write(force=False):
        await run_pipeline(cfg, main, only=['script'], force=force)

    await write()
    assert not list(p.root.rglob('*events*'))
    await run_pipeline(cfg, main, only=['events'])
    cfg.events.enabled = True
    await write()
    assert '密室疑问' in main.calls[2]['user']
    await write()
    assert len(main.calls) == 3
    await write(True)
    assert len(main.calls) == 4
    name = json.loads(p.events(2).read_text())['events'][0]['id']
    p.events_overrides(2).write_text(json.dumps({name: {'hook': 2}}))
    with pytest.raises(AssertionError):
        await run_pipeline(cfg, FakeProvider([]), only=['script'])
    await write()
    assert 'hook=2' in main.calls[-1]['user']
    p.events_overrides(2).unlink()
    await write()
    assert 'hook=7' in main.calls[-1]['user']
    cfg.events.enabled = False
    await write()
    await write()
    assert len(main.calls) == 7 and main.calls[-1]['user'] == main.calls[0]['user']


@pytest.mark.asyncio
async def test_fallback_then_retry_and_direct_script(tmp_path):
    cfg, p = project(tmp_path)
    cfg.events.enabled = True
    script = fake_script_response()
    main = FakeProvider([REPLY, script, BAD, script, REPLY, script])
    await run_script(cfg, main, 2)
    assert '密室疑问' in main.calls[1]['user']
    old = p.events(2).read_bytes()
    warnings = await run_pipeline(cfg, main, only=['events', 'script'], force=True)
    assert any('无效' in w for w in warnings)
    assert '密室疑问' not in main.calls[3]['user'] and old == p.events(2).read_bytes()
    assert not json.loads(p.events_usage(2).read_text())['calls'][0]['ok']
    await run_pipeline(cfg, main, only=['script'])
    assert len(main.calls) == 6 and '密室疑问' in main.calls[-1]['user']
    assert [r['round'] for r in json.loads(p.events_usage(2).read_text())['calls']] == ['events']


@pytest.mark.asyncio
async def test_missing_and_invalid(tmp_path):
    cfg, p = project(tmp_path)
    with pytest.raises(EventError):
        await run_pipeline(cfg, FakeProvider([BAD]), only=['events'])
    p.dialogue(2).unlink()
    with pytest.raises(FileNotFoundError, match=r'E02.*--only ingest'):
        await run_pipeline(cfg, FakeProvider([]), only=['events'])


@pytest.mark.asyncio
@pytest.mark.parametrize('translate', [False, True])
async def test_bounded_preparation_after_translate(tmp_path, monkeypatch, translate):
    cfg, _ = project(tmp_path, (1, 2, 3))
    cfg.llm.script_concurrency = 2
    cfg.events.enabled = True
    order = []
    original = pipeline._with_speakers

    async def speakers(cfg, graph, track, *args):
        order.append(f'e{track.episode}')
        await asyncio.sleep(0)
        return await original(cfg, graph, track, *args)

    async def translate_one(cfg, provider, number):
        order.append(f't{number}')
        return None, []

    async def write(cfg, provider, episode, **kwargs):
        order.append(f's{episode}')
        return None, []

    monkeypatch.setattr(pipeline, '_with_speakers', speakers)
    monkeypatch.setattr(pipeline, 'run_translate', translate_one)
    monkeypatch.setattr(pipeline, 'run_script', write)
    stages = ['translate', 'script'] if translate else ['script']
    await run_pipeline(cfg, FakeProvider([REPLY] * 3), only=stages)
    if translate:
        assert order == ['t1', 'e1', 's1', 't2', 'e2', 's2', 't3', 'e3', 's3']
    else:
        assert order == ['e1', 'e2', 's1', 's2', 'e3', 's3']


@pytest.mark.asyncio
async def test_disabled_preserves_script_preflight(tmp_path):
    cfg, paths = project(tmp_path, (1, 2))
    paths.dialogue(1).unlink()
    with pytest.raises(FileNotFoundError, match='E01'):
        await run_script(cfg, FakeProvider([]), 2)


@pytest.mark.asyncio
async def test_speaker_usage_once_and_original_track(tmp_path, monkeypatch):
    from tenmin.script.usage import track_call

    cfg, p = project(tmp_path)
    track = DialogueTrack.model_validate_json(p.dialogue(2).read_bytes())
    track.source = 'asr'
    p.dialogue(2).write_text(track.model_dump_json())
    p.zh_lines(2).parent.mkdir()
    p.zh_lines(2).write_text('{"episode":2,"lines":[{"id":1,"zh":"别的文字"}]}')
    main = FakeProvider([REPLY, fake_script_response()])
    labels = FakeProvider(['说话人（推测）'])

    async def speakers(cfg, graph, track, glossary, usage, warnings):
        track.lines[0].speaker = await track_call(
            usage, labels, cfg.llm, 'speakers', labels.complete('', ''),
        )
        return track

    monkeypatch.setattr(pipeline, '_with_speakers', speakers)
    await run_pipeline(cfg, main, only=['events', 'script'])
    for call in main.calls:
        assert '说话人（推测）' in call['user'] and '门锁了' in call['user']
        assert '别的文字' not in call['user']
    assert [r['round'] for r in json.loads(p.events_usage(2).read_text())['calls']] == [
        'speakers', 'events',
    ]
    assert [r['round'] for r in json.loads(p.script_usage(2).read_text())['calls']] == ['draft']


@pytest.mark.asyncio
async def test_unexpected_error_drains_prefetched_extraction(tmp_path):
    cfg, p = project(tmp_path, (1, 2, 3))
    cfg.llm.script_concurrency = 2
    cfg.events.enabled = True
    started = asyncio.Event()
    cancelled = asyncio.Event()

    class Broken:
        async def complete(self, system, user, schema):
            if '第 1 集' in user:
                await started.wait()
                raise RuntimeError('unexpected')
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                raise

    with pytest.raises(RuntimeError, match='unexpected'):
        await asyncio.wait_for(run_pipeline(cfg, Broken(), only=['script']), timeout=3)
    assert cancelled.is_set()
    assert not p.events_usage(3).exists()
    for n in (1, 2):
        assert not json.loads(p.events_usage(n).read_text())['calls'][0]['ok']
        assert not p.script(n).exists()


@pytest.mark.asyncio
async def test_explicit_from_events_needs_signals_only_for_script(tmp_path, monkeypatch):
    cfg, p = project(tmp_path)
    monkeypatch.setattr(pipeline, 'preflight', lambda *args, **kwargs: None)
    p.signals(2).unlink()
    main = FakeProvider([REPLY])
    with pytest.raises(FileNotFoundError, match='signals'):
        await run_pipeline(cfg, main, from_stage='events')
    assert p.events(2).exists() and not p.script(2).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('disable', [False, True])
async def test_partial_publication_cannot_reuse_previous_event_identity(
    tmp_path, monkeypatch, disable,
):
    cfg, p = project(tmp_path)
    cfg.events.enabled = True
    original = fake_script_response()
    changed = original.model_copy(deep=True)
    changed.beats[0].label = '第二版开场'
    main = FakeProvider([REPLY, original, changed, original])
    await run_pipeline(cfg, main, only=['script'])
    first = p.script(2).read_bytes()
    if disable:
        cfg.events.enabled = False
    else:
        name = json.loads(p.events(2).read_text())['events'][0]['id']
        p.events_overrides(2).write_text(json.dumps({name: {'score': 1}}))

    write = pipeline._write_json

    def fail_warnings(path, text):
        if path == p.script_warnings(2):
            raise OSError('diagnostic failed')
        write(path, text)

    with monkeypatch.context() as patch:
        patch.setattr(pipeline, '_write_json', fail_warnings)
        with pytest.raises(OSError, match='diagnostic failed'):
            await run_pipeline(cfg, main, only=['script'])
    assert '第二版开场' in p.script(2).read_text()
    cfg.events.enabled = True
    p.events_overrides(2).unlink(missing_ok=True)
    await run_pipeline(cfg, main, only=['script'])
    assert p.script(2).read_bytes() == first
    await run_pipeline(cfg, main, only=['script'])
    assert len(main.calls) == 4


@pytest.mark.asyncio
async def test_from_events_checks_signals_even_with_fresh_script(tmp_path, monkeypatch):
    cfg, p = project(tmp_path)
    monkeypatch.setattr(pipeline, 'preflight', lambda *args, **kwargs: None)
    main = FakeProvider([REPLY, fake_script_response()])
    await run_pipeline(cfg, main, only=['events', 'script'])
    p.signals(2).unlink()
    with pytest.raises(FileNotFoundError, match='signals'):
        await run_pipeline(cfg, main, from_stage='events')
    assert len(main.calls) == 2


def test_cli_events_only_omits_script_graph_progress(tmp_path, monkeypatch):
    project(tmp_path)
    monkeypatch.setattr(cli, 'build_provider', lambda *_: FakeProvider([REPLY]))
    prepare = pipeline.prepare_character_graph

    async def graph(cfg, *, on_event):
        on_event('正在准备人物图谱')
        on_event('本次未使用人物图谱，已回退原流程')
        return await prepare(cfg, on_event=on_event)

    monkeypatch.setattr(pipeline, 'prepare_character_graph', graph)
    result = CliRunner().invoke(cli.app, [
        'run', 'demo', '--work-dir', str(tmp_path), '--episode', '2', '--only', 'events',
    ])
    assert result.exit_code == 0, result.output
    assert '本次未使用人物图谱' in result.output
    assert 'script 本次未使用人物图谱' not in result.output and '0/0' not in result.output
