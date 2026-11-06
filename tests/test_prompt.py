import pytest

from tenmin.script.prompt import PROMPTS_DIR, load_prompt, render_prompt


def test_render_replaces_placeholder():
    assert render_prompt("你好 {{name}}", name="世界") == "你好 世界"


def test_render_replaces_all_occurrences():
    assert render_prompt("{{a}}-{{a}}", a="x") == "x-x"


def test_render_leaves_json_braces_untouched():
    template = 'schema: {"beats": [{"id": 1}]} 目标 {{target}}'
    out = render_prompt(template, target="240")
    assert '{"beats": [{"id": 1}]}' in out
    assert "240" in out


def test_render_missing_variable_raises():
    with pytest.raises(KeyError) as exc:
        render_prompt("你好 {{name}}", other="x")
    assert "name" in str(exc.value)


def test_render_rejects_unused_kwargs():
    """原来这里锁的是反的行为（「多传的变量被忽略」）。那正是要修的 bug：
    模板里的占位符名字敲错时，整段内容会静默丢失。见下面「模板校验必须是双向的」那一组。"""
    from tenmin.script.prompt import PromptTemplateError

    with pytest.raises(PromptTemplateError):
        render_prompt("固定文本", unused="x")


def test_load_prompt_reads_file():
    text = load_prompt("single_episode.md")
    assert "Hook 开场" in text
    assert "{{episode_number}}" in text


def test_load_prompt_missing_file_raises():
    with pytest.raises(FileNotFoundError):
        load_prompt("nope.md")


def test_single_episode_prompt_declares_all_placeholders():
    text = load_prompt("single_episode.md")
    for name in (
        "show",
        "episode_number",
        "target_seconds",
        "duration_readable",
        "duration_seconds",
        "glossary_block",
        "highlight_block",
        "dialogue_block",
        "screen_text_block",
        "character_context_block",
        "example_block",
    ):
        assert f"{{{{{name}}}}}" in text, name


def test_golden_example_asset_exists_and_has_seven_beats():
    path = PROMPTS_DIR / "examples" / "saijo_e02.md"
    assert path.exists(), (
        "黄金样本 few-shot 资产缺失。它是人工挑出来的，不能由代码重新生成 —— "
        "少了它 build_user_prompt 拼不出范例段"
    )
    text = path.read_text(encoding="utf-8")
    for label in (
        "Hook 开场",
        "阶段一：入职即地狱",
        "阶段二：假平民认证局",
        "阶段三：钱包、女厕与金发死对头",
        "阶段四：投喂式遛大小姐",
        "阶段五：泡澡、监视与真心话",
        "收尾：修罗场引爆",
    ):
        assert label in text, label


def test_golden_example_asset_has_silent_highlight_markers():
    text = (PROMPTS_DIR / "examples" / "saijo_e02.md").read_text(encoding="utf-8")
    assert text.count("★") >= 6


def test_golden_example_asset_has_holds():
    text = (PROMPTS_DIR / "examples" / "saijo_e02.md").read_text(encoding="utf-8")
    assert text.count("留白") >= 6


def test_golden_example_asset_has_no_ocr_garbage():
    text = (PROMPTS_DIR / "examples" / "saijo_e02.md").read_text(encoding="utf-8")
    assert "80-08" not in text
    assert "浙谷339" not in text


# --- 模板校验必须是双向的 ---


def test_render_rejects_a_variable_the_template_never_uses():
    """md 里把 {{dialogue_block}} 写错成 {{dialog_block}} 时，传进来的 dialogue_block
    原来被**静默忽略**：模型收到一份没有字幕轨的 prompt，照样凭空编时间戳生成，要到
    validate 层才可能发现。打字错没有任何合法用途，所以报错而不是 warning。"""
    from tenmin.script.prompt import PromptTemplateError

    with pytest.raises(PromptTemplateError) as exc:
        render_prompt("只用了 {{dialog_block}}", "fake.md", dialogue_block="正文", dialog_block="x")
    assert "dialogue_block" in str(exc.value)
    assert "fake.md" in str(exc.value)


def test_render_unused_variable_error_lists_the_placeholders_it_did_find():
    from tenmin.script.prompt import PromptTemplateError

    with pytest.raises(PromptTemplateError) as exc:
        render_prompt("{{a}}", "fake.md", a="1", b="2")
    assert "{{a}}" in str(exc.value)


def test_render_missing_variable_error_names_the_template_and_the_candidates():
    """原来只 `raise KeyError(name)`：光一个变量名，既不知道是哪份模板，也不知道
    调用点到底传了什么。"""
    with pytest.raises(KeyError) as exc:
        render_prompt("你好 {{name}}", "greeting.md", nome="x")
    message = str(exc.value)
    assert "name" in message
    assert "greeting.md" in message
    assert "nome" in message


def test_template_errors_land_in_the_cli_error_funnel():
    """模板与调用点对不上是打字错，但用户该看到一行红字而不是 traceback。
    KeyError 不在 cli.PIPELINE_ERRORS 里，ValueError 在。"""
    from tenmin.script.prompt import PromptTemplateError

    assert issubclass(PromptTemplateError, ValueError)
    assert issubclass(PromptTemplateError, KeyError)


# --- 资源加载 ---


def test_load_prompt_is_cached():
    """范例是 3KB 的常驻资产，每次拼 prompt 都读一遍盘没有意义。"""
    load_prompt.cache_clear()
    first = load_prompt("single_episode.md")
    second = load_prompt("single_episode.md")
    assert first is second
    assert load_prompt.cache_info().hits >= 1


def test_load_prompt_cache_can_be_cleared():
    """加了缓存就必须留一个清缓存的口子，否则想改模板内容的测试没法写。"""
    load_prompt("single_episode.md")
    load_prompt.cache_clear()
    assert load_prompt.cache_info().currsize == 0


def test_load_prompt_refuses_to_escape_the_prompts_dir():
    with pytest.raises(ValueError, match="prompts"):
        load_prompt("../single.py")


def test_no_screen_text_preserves_existing_prompt_bytes():
    import hashlib

    from tenmin.config import ProjectConfig
    from tenmin.models import DialogueLine, DialogueTrack, SignalReport
    from tenmin.script.single import build_user_prompt

    track = DialogueTrack(episode=1, duration=100, lines=[
        DialogueLine(idx=7, start=1, end=2, text="原始对白", raw="原始对白"),
    ])
    prompt = build_user_prompt(
        ProjectConfig(show="测试", slug="test"), track,
        SignalReport(episode=1), with_example=False,
    )
    # Exclude the intentionally added writing guidance from the historical byte baseline.
    template = load_prompt("single_episode.md")
    guidance = "### 素材含糊时的自然话术\n" + template.split(
        "### 素材含糊时的自然话术\n", 1,
    )[1].split("### 留白（holds）", 1)[0]
    assert prompt.count(guidance) == 1
    assert hashlib.sha256(prompt.replace(guidance, "", 1).encode()).hexdigest() == (
        "555d239bcdd92bd2325090faf41737341914103829716414a05bde93c5f0f91b"
    )


@pytest.mark.parametrize(
    "source", ["srt", "ocr", "asr"], ids=["source-srt", "source-ocr", "source-asr"],
)
def test_screen_facts_are_shared_by_draft_and_followup_without_changing_anchors(source):
    from tenmin.config import ProjectConfig
    from tenmin.models import DialogueLine, DialogueTrack, SignalReport
    from tenmin.script.factual_evidence import build_screen_text_block
    from tenmin.script.single import build_user_prompt

    track = DialogueTrack(episode=1, duration=100, source=source, lines=[
        DialogueLine(idx=7, start=1, end=2, text="原始对白", raw="原始对白", merged_from=[8]),
        DialogueLine(idx=7, start=3, end=4, text="大学三年级 20岁", raw="大学三年级 20岁",
                     kind="screen_text", suspect=True),
        DialogueLine(idx=9, start=5, end=6, text="普通姓名", raw="普通姓名", kind="screen_text"),
    ])
    cfg, report = ProjectConfig(show="测试", slug="test"), SignalReport(episode=1)
    first = build_user_prompt(cfg, track, report)
    followup = build_user_prompt(cfg, track, report, with_example=False)
    block = build_screen_text_block(track)
    assert block in first and block in followup
    assert source.upper() in block
    assert "识别可能出错" in block
    assert "suspect" in block and "true" in block
    assert '"evidence_id": 2' in block and '"idx": 7' in block
    assert "普通姓名" not in first
    assert "7(+8) | 1.0 - 2.0" in first
    assert first.index("## 对白轨") < first.index(block) < first.index("## 参考范例")
    prefix = first[:first.index("## 参考范例")]
    assert followup.startswith(prefix)
    assert "另一部作品的单集示例，只参考结构与格式" in first
    assert "同一部番第 2 集" not in first
