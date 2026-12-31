import hashlib

import pytest

from tenmin.script.single import build_dialogue_block, build_user_prompt, generate_script

from .fakes import FakeProvider
from .test_single import cfg, report, track, valid_llm_script  # noqa: F401


@pytest.mark.parametrize(('with_example', 'digest'), [
    (True, '9caabf24d7b4eca68a8e11851e222242079d55fcc50a8dc0692ec5ad5231f449'),
    (False, 'dcc72ac01af7de5597401997526d42b2ff0eea2774432ea64e54b2eb33330365'),
])
def test_empty_events_preserve_original_prompt(cfg, track, report, with_example, digest):
    prompt = build_user_prompt(cfg, track, report, with_example=with_example, event_block='')
    assert prompt == build_user_prompt(cfg, track, report, with_example=with_example)
    assert '优先考虑从中选 clip' in prompt
    assert hashlib.sha256(prompt.encode()).hexdigest() == digest


@pytest.mark.asyncio
async def test_events_share_material_prefix_and_override_gap_priority(cfg, track, report):
    provider = FakeProvider([valid_llm_script((600, 600, 600)), valid_llm_script()])
    await generate_script(cfg, track, report, provider, event_block='事件样例')
    draft, retry = (call['user'] for call in provider.calls)
    assert draft.count('事件样例') == retry.count('事件样例') == 1
    assert draft.index(build_dialogue_block(track)) < draft.index('## 剧情事件候选')
    assert draft.index('## 剧情事件候选') < draft.index('事件样例') < draft.index('## 参考范例')
    assert retry.startswith(draft.split('## 参考范例', 1)[0])
    for prompt in (draft, retry):
        assert '剧情价值优先' in prompt and '`gap` 仅辅助定位' in prompt
        assert '事件摘要不能充当新证据' in prompt
        assert '优先考虑有叙事作用的间隙' not in prompt
        assert '优先考虑从中选 clip' not in prompt
        assert '优先选与剧情相关的 `gap`' not in prompt
