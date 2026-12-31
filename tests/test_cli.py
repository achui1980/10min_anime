import difflib

import pytest
import yaml
from typer.testing import CliRunner

from tenmin.cli import app
from tenmin.render.ffmpeg import FFmpegError

runner = CliRunner()


def out(result) -> str:
    """click 8.2 起 result.output 只含 stdout，stderr 单独拿。这里合并，避免版本差异。"""
    text = result.output or ""
    try:
        text += result.stderr or ""
    except (ValueError, AttributeError):
        pass
    return text


@pytest.mark.parametrize("engine", [None, "vision", "vision_rapid"])
@pytest.mark.parametrize("corrected", [False, True])
def test_ocr_cli_passes_engine_and_crop_settings(tmp_path, monkeypatch, engine, corrected):
    from tenmin.ingest.ocr_batch import BatchSummary

    video = tmp_path / "episode.mp4"
    video.touch()
    calls = []

    def fake_batch(videos, **kwargs):
        calls.append(kwargs["ocr_config"])
        return BatchSummary(done=list(videos))

    async def fake_corrected(videos, **kwargs):
        return fake_batch(videos, **kwargs)

    monkeypatch.setattr("tenmin.cli.ocr_batch.run_batch", fake_batch)
    monkeypatch.setattr("tenmin.cli.ocr_batch.run_batch_corrected", fake_corrected)
    args = ["ocr", str(video), "--crop-top", "0.6", "--crop-bottom", "0.9"]
    if engine is not None:
        args += ["--engine", engine]
    if corrected:
        args += ["--ai-correct"]

    result = runner.invoke(app, args)

    assert result.exit_code == 0, out(result)
    assert len(calls) == 1
    assert calls[0].engine == (engine or "vision")
    assert calls[0].crop_top == 0.6
    assert calls[0].crop_bottom == 0.9


def test_ocr_cli_rejects_invalid_engine_before_collecting_videos(monkeypatch):
    monkeypatch.setattr(
        "tenmin.cli.ocr_batch.collect_videos", lambda _: pytest.fail("invalid engine reached IO")
    )
    result = runner.invoke(app, ["ocr", "missing.mp4", "--engine", "rapid"])
    assert result.exit_code == 2
    assert "--engine" in out(result)
    assert "vision_rapid" in out(result)


@pytest.fixture
def work(tmp_path):
    return tmp_path / "work"


def test_init_creates_project_yaml(work):
    result = runner.invoke(app, ["init", "saijo", "--work-dir", str(work)])
    assert result.exit_code == 0, out(result)
    path = work / "saijo" / "project.yaml"
    assert path.exists()
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert data["slug"] == "saijo"
    assert data["mode"] == "single_episode"
    assert data["target_seconds"] == 240


def test_init_creates_srt_dir(work):
    runner.invoke(app, ["init", "saijo", "--work-dir", str(work)])
    assert (work / "saijo" / "srt").is_dir()


def test_init_template_carries_content_check_defaults(work):
    from tenmin.config import DEFAULT_CONTENT_CHECK

    result = runner.invoke(app, ["init", "saijo", "--work-dir", str(work)])
    assert result.exit_code == 0, out(result)
    data = yaml.safe_load((work / "saijo" / "project.yaml").read_text(encoding="utf-8"))
    assert data["content_check"] == DEFAULT_CONTENT_CHECK.model_dump(mode="json")
    assert data["events"] == {"enabled": False}
    assert data["alignment"] == {"enabled": False, "max_backtrack_seconds": 5}


def test_init_refuses_to_clobber(work):
    runner.invoke(app, ["init", "saijo", "--work-dir", str(work)])
    result = runner.invoke(app, ["init", "saijo", "--work-dir", str(work)])
    assert result.exit_code != 0
    assert "已存在" in out(result)


def test_run_missing_project_fails(work):
    result = runner.invoke(app, ["run", "nope", "--work-dir", str(work)])
    assert result.exit_code != 0
    assert "project.yaml" in out(result)


def test_run_unknown_stage_fails(work, golden_srt_path):
    _bootstrap(work, golden_srt_path)
    result = runner.invoke(
        app, ["run", "saijo", "--work-dir", str(work), "--only", "nope"]
    )
    assert result.exit_code != 0


def test_run_unknown_from_stage_fails(work, golden_srt_path):
    _bootstrap(work, golden_srt_path)
    result = runner.invoke(
        app, ["run", "saijo", "--work-dir", str(work), "--from", "nope"]
    )
    assert result.exit_code != 0
    assert "未知阶段" in out(result)


def test_run_only_accepts_repeated_flags(work, golden_srt_path):
    """--only 原先只收一个阶段（CLI 传 str），而 run_pipeline 的 only 本来就吃序列。"""
    root = _bootstrap(work, golden_srt_path)
    result = runner.invoke(
        app,
        [
            "run", "saijo", "--work-dir", str(work),
            "--only", "ingest", "--only", "signals",
        ],
    )
    assert result.exit_code == 0, out(result)
    assert (root / "01_dialogue" / "E02.dialogue.json").exists()
    assert (root / "02_signals" / "E02.signals.json").exists()
    assert not (root / "03_script").exists()


def test_run_only_accepts_comma_separated_stages(work, golden_srt_path):
    root = _bootstrap(work, golden_srt_path)
    result = runner.invoke(
        app, ["run", "saijo", "--work-dir", str(work), "--only", "ingest,signals"]
    )
    assert result.exit_code == 0, out(result)
    assert (root / "01_dialogue" / "E02.dialogue.json").exists()
    assert (root / "02_signals" / "E02.signals.json").exists()


def test_run_only_rejects_unknown_stage_among_valid_ones(work, golden_srt_path):
    _bootstrap(work, golden_srt_path)
    result = runner.invoke(
        app, ["run", "saijo", "--work-dir", str(work), "--only", "ingest,nope"]
    )
    assert result.exit_code != 0
    assert "nope" in out(result)


def test_run_only_passes_every_stage_to_the_pipeline(tmp_path, monkeypatch):
    """CLI 校验用的阶段列表与真正传给 run_pipeline 的 only 必须是同一份。"""
    _minimal_project(tmp_path)
    captured: dict[str, object] = {}

    async def fake_pipeline(cfg, provider, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr("tenmin.cli.run_pipeline", fake_pipeline)
    result = runner.invoke(
        app,
        ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "docgen,timeline"],
    )
    assert result.exit_code == 0, out(result)
    assert captured["only"] == ["docgen", "timeline"]


def test_run_without_only_passes_none(tmp_path, monkeypatch):
    _minimal_project(tmp_path)
    captured: dict[str, object] = {}

    async def fake_pipeline(cfg, provider, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr("tenmin.cli.run_pipeline", fake_pipeline)
    monkeypatch.setattr("tenmin.cli.build_tts_engine", lambda cfg: object())
    monkeypatch.setattr("tenmin.cli.build_provider", lambda llm, settings: object())
    result = runner.invoke(app, ["run", "akujo2", "--work-dir", str(tmp_path)])
    assert result.exit_code == 0, out(result)
    assert captured["only"] is None


def test_run_lists_events_in_help_and_stage_choices(tmp_path):
    _minimal_project(tmp_path)
    help_result = runner.invoke(app, ["run", "--help"])
    assert help_result.exit_code == 0, out(help_result)
    assert "events" in out(help_result)
    assert "alignment" in out(help_result)
    result = runner.invoke(app, ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "bad"])
    assert result.exit_code == 2
    assert "signals, events, script" in out(result)


def test_only_events_builds_main_provider_and_hides_old_outputs(tmp_path, monkeypatch):
    root = _minimal_project(tmp_path)
    (root / "07_render").mkdir()
    (root / "07_render/E02.mp4").touch()
    sentinel = object()
    calls = []

    async def fake_pipeline(cfg, provider, **kwargs):
        calls.append((provider, kwargs["only"], kwargs["tts_engine"]))
        return ["event warning"]

    monkeypatch.setattr("tenmin.cli.run_pipeline", fake_pipeline)
    monkeypatch.setattr("tenmin.cli.build_provider", lambda llm, settings: sentinel)
    monkeypatch.setattr("tenmin.cli.build_tts_engine", lambda cfg: pytest.fail("unexpected TTS"))
    result = runner.invoke(app, ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "events"])
    assert result.exit_code == 0, out(result)
    assert calls == [(sentinel, ["events"], None)]
    assert "event warning" in out(result)
    assert "E02.mp4" not in out(result)


def test_run_only_translate_still_builds_a_provider(tmp_path, monkeypatch):
    """translate 也吃 provider。只跑它时漏建 provider 会带着 None 进流水线。"""
    _minimal_project(tmp_path)
    seen: dict[str, object] = {}
    sentinel = object()

    async def fake_pipeline(cfg, provider, **kwargs):
        seen["provider"] = provider
        return []

    monkeypatch.setattr("tenmin.cli.run_pipeline", fake_pipeline)
    monkeypatch.setattr("tenmin.cli.build_provider", lambda llm, settings: sentinel)
    result = runner.invoke(
        app, ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "translate"]
    )
    assert result.exit_code == 0, out(result)
    assert seen["provider"] is sentinel


def _bootstrap(work, golden_srt_path):
    root = work / "saijo"
    (root / "srt").mkdir(parents=True)
    (root / "srt" / "E02.srt").write_bytes(golden_srt_path.read_bytes())
    (root / "project.yaml").write_text(
        yaml.safe_dump(
            {
                "show": "才女的侍从",
                "slug": "saijo",
                "mode": "single_episode",
                "target_seconds": 240,
                "episodes": [{"number": 2, "srt": "srt/E02.srt"}],
            },
            allow_unicode=True,
        ),
        encoding="utf-8",
    )
    return root


def test_run_only_ingest_needs_no_api_key(work, golden_srt_path, monkeypatch):
    monkeypatch.delenv("TENMIN_GEMINI_API_KEY", raising=False)
    root = _bootstrap(work, golden_srt_path)
    result = runner.invoke(
        app, ["run", "saijo", "--work-dir", str(work), "--only", "ingest"]
    )
    assert result.exit_code == 0, out(result)
    assert (root / "01_dialogue" / "E02.dialogue.json").exists()


def test_run_script_stage_without_api_key_fails(work, golden_srt_path, monkeypatch):
    monkeypatch.delenv("TENMIN_GEMINI_API_KEY", raising=False)
    root = _bootstrap(work, golden_srt_path)
    path = root / "project.yaml"
    path.write_text(
        path.read_text(encoding="utf-8") + "\nllm:\n  provider: gemini\n", encoding="utf-8"
    )
    # Settings also reads .env; a developer's real credentials must not affect this test.
    monkeypatch.chdir(work.parent)
    result = runner.invoke(app, ["run", "saijo", "--work-dir", str(work)])
    assert result.exit_code != 0
    assert "TENMIN_GEMINI_API_KEY" in out(result)


def test_inspect_prints_summary(work, golden_srt_path):
    _bootstrap(work, golden_srt_path)
    runner.invoke(app, ["run", "saijo", "--work-dir", str(work), "--only", "ingest"])
    runner.invoke(app, ["run", "saijo", "--work-dir", str(work), "--only", "signals"])
    result = runner.invoke(
        app, ["inspect", "saijo", "--work-dir", str(work), "--episode", "2"]
    )
    assert result.exit_code == 0, out(result)
    text = out(result)
    assert "对白轨" in text
    assert "无字幕间隙" in text
    assert "153.486" in text


def test_inspect_shows_suspect_lines(work, golden_srt_path):
    _bootstrap(work, golden_srt_path)
    runner.invoke(app, ["run", "saijo", "--work-dir", str(work), "--only", "ingest"])
    runner.invoke(app, ["run", "saijo", "--work-dir", str(work), "--only", "signals"])
    result = runner.invoke(
        app, ["inspect", "saijo", "--work-dir", str(work), "--episode", "2", "--suspect"]
    )
    assert result.exit_code == 0, out(result)
    assert "80-08" in out(result)


def test_inspect_without_ingest_fails(work, golden_srt_path):
    _bootstrap(work, golden_srt_path)
    result = runner.invoke(
        app, ["inspect", "saijo", "--work-dir", str(work), "--episode", "2"]
    )
    assert result.exit_code != 0


def _minimal_project(tmp_path):
    root = tmp_path / "akujo2"
    (root / "srt").mkdir(parents=True)
    (root / "project.yaml").write_text(
        "show: 我是不才恶女\n"
        "slug: akujo2\n"
        "episodes:\n"
        "- number: 2\n"
        "  srt: srt/E02.srt\n",
        encoding="utf-8",
    )
    return root


def test_init_template_carries_render_defaults(tmp_path):
    result = runner.invoke(app, ["init", "akujo2", "--work-dir", str(tmp_path)])

    assert result.exit_code == 0
    data = yaml.safe_load(
        (tmp_path / "akujo2" / "project.yaml").read_text(encoding="utf-8")
    )
    assert data["render"]["voice"] == "zh-CN-YunxiNeural"
    assert data["render"]["rate"] == "+0%"
    assert data["render"]["video_encoder"] == "libx264"
    assert data["render"]["duck_db"] == -24.0
    assert data["llm"]["provider"] == "minimax"
    assert data["llm"]["model"] == "MiniMax-M3"
    assert data["render"]["font_size"] == 52
    assert data["render"]["fade_out_seconds"] == 1.5
    assert data["render"]["outro_card_seconds"] == 3.0
    assert data["render"]["outro_message"] == "解说结束，谢谢观看"


def test_init_does_not_create_a_video_dir(work):
    """源片不会被拷进 work/，register_episode 只记它的绝对路径。

    一个空的 work/<slug>/video/ 夹在 01_dialogue/…07_render/ 中间，读起来就是
    「源片放这里」，而 project.yaml 里明明指向别的盘，纯属自相矛盾的误导。
    想用相对路径手动放片的人自己 mkdir 就行，没有任何代码依赖这个目录预先存在。
    """
    result = runner.invoke(app, ["init", "saijo", "--work-dir", str(work)])
    assert result.exit_code == 0, out(result)
    assert (work / "saijo" / "srt").is_dir()
    assert not (work / "saijo" / "video").exists()


def test_init_tells_user_how_to_register_an_episode(work):
    """原文案是「把字幕放进 …/srt、源视频放进 …/video」，而源片压根不进 work/。"""
    result = runner.invoke(app, ["init", "saijo", "--work-dir", str(work)])
    text = out(result)
    assert "tenmin run saijo --episode" in text
    assert "--srt" in text and "--video" in text
    assert "源视频放进" not in text


def test_init_template_follows_the_model_defaults(work, monkeypatch):
    """模板不许跟 config.py 平行维护：改模型的默认值，init 生成的 yaml 必须跟着变。

    原实现是手抄一份字面量的 PROJECT_TEMPLATE dict，改 RenderConfig 的默认值时
    这份拷贝不会动，`tenmin init` 生成的 project.yaml 就静默落后于代码。
    """
    from pydantic import Field

    from tenmin.config import LLMConfig, ProjectConfig, RenderConfig

    class ShiftedRender(RenderConfig):
        font_size: int = 77
        outro_message: str = "改过的片尾语"

    class ShiftedLLM(LLMConfig):
        model: str = "改过的模型名"

    class ShiftedProject(ProjectConfig):
        llm: ShiftedLLM = Field(default_factory=ShiftedLLM)
        render: ShiftedRender = Field(default_factory=ShiftedRender)

    monkeypatch.setattr("tenmin.cli.ProjectConfig", ShiftedProject)
    result = runner.invoke(app, ["init", "saijo", "--work-dir", str(work)])
    assert result.exit_code == 0, out(result)

    data = yaml.safe_load((work / "saijo" / "project.yaml").read_text(encoding="utf-8"))
    assert data["render"]["font_size"] == 77
    assert data["render"]["outro_message"] == "改过的片尾语"
    assert data["llm"]["model"] == "改过的模型名"


def test_init_output_round_trips_through_load_project(work):
    """init 生成的 yaml 必须能被 load_project 原样读回来，且逐字段等于模型默认值。"""
    from tenmin.config import ProjectConfig, load_project

    result = runner.invoke(app, ["init", "saijo", "--work-dir", str(work)])
    assert result.exit_code == 0, out(result)

    cfg = load_project(work / "saijo" / "project.yaml")
    expected = ProjectConfig(show="saijo", slug="saijo")
    assert cfg.model_dump() == expected.model_dump()


def test_init_output_has_no_keys_the_models_do_not_know(work):
    """独立于 pydantic 的 extra 设置，直接查生成的 yaml 里有没有模型不认识的键。

    config.py 的模型现在是 extra="forbid"（能 load 回来就说明每个键都认识），这条留着
    做一道不依赖 pydantic 配置的独立检查。
    """
    from tenmin.config import LLMConfig, LocaleConfig, ProjectConfig, RenderConfig

    runner.invoke(app, ["init", "saijo", "--work-dir", str(work)])
    data = yaml.safe_load((work / "saijo" / "project.yaml").read_text(encoding="utf-8"))

    assert data == ProjectConfig(show="saijo", slug="saijo").model_dump(mode="json")
    assert set(data) <= set(ProjectConfig.model_fields)
    assert set(data["llm"]) <= set(LLMConfig.model_fields)
    assert set(data["render"]) <= set(RenderConfig.model_fields)
    assert set(data["locale"]) <= set(LocaleConfig.model_fields)


def test_init_leaves_episodes_empty(work):
    """模板不许预置示例 episode。

    register_episode 是「读回 cfg.episodes 再整份写回」的，示例条目会被当成一集真的
    番留在 yaml 里：`tenmin run <slug> --episode 1 --srt X --video Y` 之后 episodes
    变成 [示例 E02, 真的 E01]，接着批处理模式（不带 --episode）就会去跑那个指向
    srt/E02.srt 的幽灵条目并崩掉。
    """
    runner.invoke(app, ["init", "saijo", "--work-dir", str(work)])
    data = yaml.safe_load((work / "saijo" / "project.yaml").read_text(encoding="utf-8"))
    assert data["episodes"] == []


def test_init_yaml_explains_how_to_register_episodes(work):
    """episodes 是空的，那「怎么加一集」必须在文件里说清楚。"""
    runner.invoke(app, ["init", "saijo", "--work-dir", str(work)])
    text = (work / "saijo" / "project.yaml").read_text(encoding="utf-8")
    assert "tenmin run saijo --episode" in text
    assert "--srt" in text and "--video" in text


def test_build_project_template_returns_a_fresh_object_each_call():
    """原实现是 dict(PROJECT_TEMPLATE) 浅拷贝：嵌套的 episodes/render/llm 与模块级
    常量共享同一个对象，任何对嵌套字段的改写都会污染全局。"""
    from tenmin.cli import build_project_template
    from tenmin.config import RenderConfig

    first = build_project_template("a")
    second = build_project_template("b")

    first["episodes"].append({"number": 99})
    first["render"]["font_size"] = 999
    first["llm"]["model"] = "污染"

    assert second["episodes"] == []
    assert second["render"]["font_size"] == RenderConfig().font_size
    assert second["llm"]["model"] != "污染"

    third = build_project_template("c")
    assert third["episodes"] == []
    assert third["render"]["font_size"] == RenderConfig().font_size


def test_build_project_template_values_all_come_from_the_models():
    """逐字段比对：模板里出现的每个值都必须等于对应模型的默认值。

    这条挡的是「后来人图省事又塞回一个字面量」。
    """
    from tenmin.cli import build_project_template
    from tenmin.config import LLMConfig, LocaleConfig, RenderConfig

    template = build_project_template("saijo")
    for section, model in (
        ("llm", LLMConfig()),
        ("render", RenderConfig()),
        ("locale", LocaleConfig()),
    ):
        for key, value in template[section].items():
            assert value == getattr(model, key), f"{section}.{key}"


def test_run_passes_tts_engine_when_voice_wanted(tmp_path, monkeypatch):
    _minimal_project(tmp_path)
    sentinel = object()
    monkeypatch.setattr("tenmin.cli.build_tts_engine", lambda cfg: sentinel)
    captured: dict[str, object] = {}

    async def fake_pipeline(cfg, provider, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr("tenmin.cli.run_pipeline", fake_pipeline)

    result = runner.invoke(
        app, ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "voice"]
    )

    assert result.exit_code == 0
    assert captured["tts_engine"] is sentinel


def test_run_skips_tts_engine_when_voice_not_wanted(tmp_path, monkeypatch):
    _minimal_project(tmp_path)

    def boom(cfg):
        raise AssertionError("只跑 docgen 不该造 TTS engine")

    monkeypatch.setattr("tenmin.cli.build_tts_engine", boom)
    captured: dict[str, object] = {}

    async def fake_pipeline(cfg, provider, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr("tenmin.cli.run_pipeline", fake_pipeline)

    result = runner.invoke(
        app, ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "docgen"]
    )

    assert result.exit_code == 0
    assert captured["tts_engine"] is None


def test_run_reports_ffmpeg_error(tmp_path, monkeypatch):
    _minimal_project(tmp_path)

    async def boom(cfg, provider, **kwargs):
        raise FFmpegError("你的 ffmpeg 没编 libass")

    monkeypatch.setattr("tenmin.cli.run_pipeline", boom)

    result = runner.invoke(
        app, ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "render"]
    )

    assert result.exit_code == 1
    assert "没编 libass" in result.output


def _graceful(result) -> bool:
    """CliRunner 对「typer.Exit(1)」和「异常逃到顶层」都给 exit_code == 1，
    只能靠 result.exception 区分：优雅退出是 SystemExit，裸 traceback 是原异常本身。"""
    return result.exception is None or isinstance(result.exception, SystemExit)


def test_run_reports_script_validation_error(tmp_path, monkeypatch):
    """ScriptValidationError 是 RuntimeError 子类，不在原捕获列表里，
    于是 LLM 出的剧本过不了校验时用户看到一整页 traceback。"""
    from tenmin.script.validate import ScriptValidationError

    _minimal_project(tmp_path)

    async def boom(cfg, provider, **kwargs):
        raise ScriptValidationError("剧本只有 2 个 beat，少于 3 个")

    monkeypatch.setattr("tenmin.cli.run_pipeline", boom)
    monkeypatch.setattr("tenmin.cli.build_provider", lambda llm, settings: object())

    result = runner.invoke(
        app, ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "script"]
    )

    assert result.exit_code == 1
    assert _graceful(result), repr(result.exception)
    assert "少于 3 个" in out(result)


def test_run_reports_http_status_error(tmp_path, monkeypatch):
    """provider 的 response.raise_for_status() 抛的 httpx.HTTPStatusError（429/5xx）
    原先直接冒到顶层。"""
    import httpx

    _minimal_project(tmp_path)
    request = httpx.Request("POST", "https://api.example.com/v1/chat/completions")
    response = httpx.Response(429, request=request, text="rate limited")

    async def boom(cfg, provider, **kwargs):
        raise httpx.HTTPStatusError(
            "Client error '429 Too Many Requests'", request=request, response=response
        )

    monkeypatch.setattr("tenmin.cli.run_pipeline", boom)
    monkeypatch.setattr("tenmin.cli.build_provider", lambda llm, settings: object())

    result = runner.invoke(
        app, ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "script"]
    )

    assert result.exit_code == 1
    assert _graceful(result), repr(result.exception)
    assert "429" in out(result)


def test_run_reports_http_transport_error(tmp_path, monkeypatch):
    """连不上/读超时走的是 httpx.TransportError，跟 HTTPStatusError 一样该被兜住。"""
    import httpx

    _minimal_project(tmp_path)

    async def boom(cfg, provider, **kwargs):
        raise httpx.ConnectError("[Errno 61] Connection refused")

    monkeypatch.setattr("tenmin.cli.run_pipeline", boom)
    monkeypatch.setattr("tenmin.cli.build_provider", lambda llm, settings: object())

    result = runner.invoke(
        app, ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "script"]
    )

    assert result.exit_code == 1
    assert _graceful(result), repr(result.exception)
    assert "Connection refused" in out(result)


def test_run_closes_the_provider_connection_pool(tmp_path, monkeypatch):
    """provider 现在持有一个 httpx.AsyncClient，跑完必须有人收尾。"""
    _minimal_project(tmp_path)
    closed: list[bool] = []

    class FakeProviderWithPool:
        async def aclose(self):
            closed.append(True)

    async def ok(cfg, provider, **kwargs):
        return []

    monkeypatch.setattr("tenmin.cli.run_pipeline", ok)
    monkeypatch.setattr(
        "tenmin.cli.build_provider", lambda llm, settings: FakeProviderWithPool()
    )

    result = runner.invoke(
        app, ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "script"]
    )

    assert result.exit_code == 0, out(result)
    assert closed == [True]


def test_run_closes_the_provider_even_when_the_pipeline_blows_up(tmp_path, monkeypatch):
    _minimal_project(tmp_path)
    closed: list[bool] = []

    class FakeProviderWithPool:
        async def aclose(self):
            closed.append(True)

    async def boom(cfg, provider, **kwargs):
        raise FileNotFoundError("缺少对白轨产物")

    monkeypatch.setattr("tenmin.cli.run_pipeline", boom)
    monkeypatch.setattr(
        "tenmin.cli.build_provider", lambda llm, settings: FakeProviderWithPool()
    )

    result = runner.invoke(
        app, ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "script"]
    )

    assert result.exit_code == 1
    assert _graceful(result), repr(result.exception)
    assert closed == [True]


def test_run_reports_llm_error(tmp_path, monkeypatch):
    """LLMError 是 RuntimeError 子类（不在 ValueError 那条网里），provider 抛的
    「HTTP 4xx 带响应体」「业务错误码」「连续 N 次不合 schema」全走它。"""
    from tenmin.script.llm import LLMError

    _minimal_project(tmp_path)

    async def boom(cfg, provider, **kwargs):
        raise LLMError("LLM 接口返回 HTTP 401：响应体：invalid api key")

    monkeypatch.setattr("tenmin.cli.run_pipeline", boom)
    monkeypatch.setattr("tenmin.cli.build_provider", lambda llm, settings: object())

    result = runner.invoke(
        app, ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "script"]
    )

    assert result.exit_code == 1
    assert _graceful(result), repr(result.exception)
    assert "invalid api key" in out(result)


def test_run_reports_error_type_when_message_is_empty(tmp_path, monkeypatch):
    """httpx 的传输类异常经常 str() 为空，光 secho(str(error)) 会印一行空红字。"""
    import httpx

    _minimal_project(tmp_path)

    async def boom(cfg, provider, **kwargs):
        raise httpx.ReadTimeout("")

    monkeypatch.setattr("tenmin.cli.run_pipeline", boom)
    monkeypatch.setattr("tenmin.cli.build_provider", lambda llm, settings: object())

    result = runner.invoke(
        app, ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "script"]
    )

    assert result.exit_code == 1
    assert _graceful(result), repr(result.exception)
    assert "ReadTimeout" in out(result)


def test_run_reports_pydantic_validation_error(tmp_path, monkeypatch):
    """pydantic 的 ValidationError 是 ValueError 子类，已被现有捕获列表覆盖——
    这条只是把这个「已经没事」的事实钉住，免得后来人把 ValueError 换成更窄的类型。"""
    from pydantic import ValidationError

    from tenmin.models import Beat

    _minimal_project(tmp_path)
    try:
        Beat.model_validate({})
    except ValidationError as exc:
        captured = exc

    assert isinstance(captured, ValueError)

    async def boom(cfg, provider, **kwargs):
        raise captured

    monkeypatch.setattr("tenmin.cli.run_pipeline", boom)

    result = runner.invoke(
        app, ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "docgen"]
    )

    assert result.exit_code == 1
    assert _graceful(result), repr(result.exception)


def test_run_prints_mp4_path(tmp_path, monkeypatch):
    root = _minimal_project(tmp_path)
    mp4 = root / "07_render" / "E02.mp4"
    mp4.parent.mkdir(parents=True)
    mp4.write_bytes(b"")

    async def fake_pipeline(cfg, provider, **kwargs):
        return []

    monkeypatch.setattr("tenmin.cli.run_pipeline", fake_pipeline)

    result = runner.invoke(
        app, ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "render"]
    )

    assert result.exit_code == 0
    assert "成品视频" in result.output
    assert str(mp4) in result.output


def test_run_srt_without_video_fails(work, golden_srt_path):
    """只有字幕出不了片（视频是 render 阶段的硬需求），所以 --srt 必须配 --video。

    两处刻意的收紧，别放松回去：
    - 用**已注册**的第 2 集。传一个没注册的集号时「第 N 集还没有注册」那条提示里
      恰好带着 `--srt <srt路径> --video <视频路径>` 字样，于是「输出里有 --video」
      在校验被整条删掉之后照样成立（实测把那条 if 改成 `if False` 全绿）。
    - 断言具体那句话，而不只是 flag 名字，理由同上。
    """
    _bootstrap(work, golden_srt_path)
    result = runner.invoke(
        app,
        [
            "run",
            "saijo",
            "--work-dir",
            str(work),
            "--episode",
            "2",
            "--srt",
            str(golden_srt_path),
        ],
    )
    assert result.exit_code == 1
    assert "传 --srt 时必须同时传 --video" in out(result)


def test_run_srt_video_without_episode_fails(work, golden_srt_path, tmp_path):
    _bootstrap(work, golden_srt_path)
    fake_video = tmp_path / "E01.mp4"
    fake_video.write_bytes(b"fake")
    result = runner.invoke(
        app,
        [
            "run",
            "saijo",
            "--work-dir",
            str(work),
            "--srt",
            str(golden_srt_path),
            "--video",
            str(fake_video),
        ],
    )
    assert result.exit_code != 0
    assert "--episode" in out(result)


def test_run_episode_not_registered_fails(work, golden_srt_path):
    _bootstrap(work, golden_srt_path)
    result = runner.invoke(
        app,
        ["run", "saijo", "--work-dir", str(work), "--episode", "99"],
    )
    assert result.exit_code != 0
    assert "没有注册" in out(result)


def test_run_registers_new_episode_and_updates_yaml(work, golden_srt_path, tmp_path):
    _bootstrap(work, golden_srt_path)
    fake_video = tmp_path / "E01_source.mp4"
    fake_video.write_bytes(b"fake video bytes")

    result = runner.invoke(
        app,
        [
            "run",
            "saijo",
            "--work-dir",
            str(work),
            "--episode",
            "1",
            "--srt",
            str(golden_srt_path),
            "--video",
            str(fake_video),
            "--only",
            "ingest",
        ],
    )

    assert result.exit_code == 0, out(result)
    assert (work / "saijo" / "srt" / "E01.srt").exists()
    # 源片不再被整份拷进项目目录，project.yaml 直接记它的绝对路径。
    assert not (work / "saijo" / "video" / "E01.mp4").exists()

    reloaded = yaml.safe_load((work / "saijo" / "project.yaml").read_text(encoding="utf-8"))
    entry = next(e for e in reloaded["episodes"] if e["number"] == 1)
    assert entry["video"] == str(fake_video.resolve())


def test_run_passes_progress_reporter(tmp_path, monkeypatch):
    from tenmin.progress import ProgressReporter

    _minimal_project(tmp_path)
    captured: dict[str, object] = {}

    async def fake_pipeline(cfg, provider, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr("tenmin.cli.run_pipeline", fake_pipeline)
    result = runner.invoke(
        app, ["run", "akujo2", "--work-dir", str(tmp_path), "--only", "docgen"]
    )
    assert result.exit_code == 0, out(result)
    assert isinstance(captured["reporter"], ProgressReporter)


# --- 生肉入口：只传 --video 也能登记一集 -----------------------------------
# 两条都跑真的 register_episode，只把 run_pipeline 换成假的：要测的正是「CLI 的
# 校验放行之后，登记这一步真的能在没有 srt 的情况下走完」，而把 register_episode
# 也换成假的就只测到了 if 条件本身。
# 反方向那条（只传 --srt 必须失败）在 test_run_srt_without_video_fails。


def test_run_accepts_a_video_without_an_srt(work, golden_srt_path, tmp_path, monkeypatch):
    _bootstrap(work, golden_srt_path)
    video = tmp_path / "e11.mp4"
    video.write_bytes(b"fake")

    async def fake_pipeline(cfg, provider, **kwargs):
        return []

    monkeypatch.setattr("tenmin.cli.run_pipeline", fake_pipeline)
    result = runner.invoke(
        app,
        [
            "run", "saijo", "--work-dir", str(work),
            "--episode", "11", "--video", str(video),
            # 限到 ingest 只为绕开 script 阶段的 API key 检查（它在登记之后、
            # run_pipeline 之前），跟本条要测的登记行为无关。
            "--only", "ingest",
        ],
    )

    assert result.exit_code == 0, out(result)
    reloaded = yaml.safe_load(
        (work / "saijo" / "project.yaml").read_text(encoding="utf-8")
    )
    entry = next(e for e in reloaded["episodes"] if e["number"] == 11)
    assert "srt" not in entry
    assert entry["video"] == str(video.resolve())


def test_run_still_requires_episode_when_registering_only_a_video(
    work, golden_srt_path, tmp_path
):
    """--video 单飞也一样要说这是第几集，否则登记进不去 project.yaml。"""
    _bootstrap(work, golden_srt_path)
    video = tmp_path / "e11.mp4"
    video.write_bytes(b"fake")

    result = runner.invoke(
        app, ["run", "saijo", "--work-dir", str(work), "--video", str(video)]
    )

    assert result.exit_code == 1
    # 断言整句而不只是 `"--episode" in out(result)`：松散形式是假绿 —— 把文案改回旧的
    # 「传 --srt/--video 时必须同时传 --episode」照样过，而这条测试走的正是 --video
    # 单飞那条路，「别点用户压根没用的 --srt」就是这句文案唯一的存在理由。光看 flag
    # 名更是被 _find_episode 的「没有注册」提示等其它含 --episode 的输出满足过。
    assert "传 --video 时必须同时传 --episode" in out(result)


# --- 读配置与登记也在错误网里：一行中文红字，不出 traceback ----------------


def _broken_project(work, text: str) -> None:
    root = work / "saijo"
    root.mkdir(parents=True)
    (root / "project.yaml").write_text(text, encoding="utf-8")


def test_run_reports_a_yaml_syntax_error_without_a_traceback(work):
    _broken_project(work, "show: [没闭合\nslug: saijo\n")
    result = runner.invoke(app, ["run", "saijo", "--work-dir", str(work), "--only", "ingest"])
    assert result.exit_code == 1
    assert _graceful(result), repr(result.exception)
    assert "不是合法的 YAML" in out(result)


def test_run_reports_an_unknown_field_without_a_traceback(work):
    _broken_project(work, "show: 某番\nslug: saijo\nrender:\n  font_sise: 99\n")
    result = runner.invoke(app, ["run", "saijo", "--work-dir", str(work), "--only", "ingest"])
    assert result.exit_code == 1
    assert _graceful(result), repr(result.exception)
    assert "render.font_sise 不是已知字段" in out(result)
    assert "font_size" in out(result)


def test_run_rejects_duplicate_merge_keys_before_copying_srt(work, golden_srt_path, tmp_path):
    text = (
        "show: 某番\nslug: saijo\nrender:\n"
        "  <<: &base {font_size: 50}\n  <<: {width: 1280}\n"
    )
    _broken_project(work, text)
    root = work / "saijo"
    video = tmp_path / "e03.mkv"
    video.write_bytes(b"fake")

    result = runner.invoke(
        app,
        [
            "run", "saijo", "--work-dir", str(work), "--episode", "3",
            "--srt", str(golden_srt_path), "--video", str(video), "--only", "ingest",
        ],
    )

    assert result.exit_code == 1
    assert _graceful(result), repr(result.exception)
    assert "<<" in out(result) and "出现了两次" in out(result)
    assert (root / "project.yaml").read_text(encoding="utf-8") == text
    assert not (root / "srt" / "E03.srt").exists()


def test_run_reports_a_missing_srt_without_a_traceback(work, golden_srt_path, tmp_path):
    root = _bootstrap(work, golden_srt_path)
    before = (root / "project.yaml").read_text(encoding="utf-8")
    video = tmp_path / "e03.mkv"
    video.write_bytes(b"fake")
    result = runner.invoke(
        app,
        [
            "run", "saijo", "--work-dir", str(work),
            "--episode", "3", "--srt", str(tmp_path / "nope.srt"), "--video", str(video),
            "--only", "ingest",
        ],
    )
    assert result.exit_code == 1
    assert _graceful(result), repr(result.exception)
    assert "找不到要登记的字幕文件" in out(result)
    assert (root / "project.yaml").read_text(encoding="utf-8") == before


def test_inspect_reports_a_broken_project_without_a_traceback(work):
    _broken_project(work, "show: 某番\nslug: saijo\nrender:\n  font_sise: 99\n")
    result = runner.invoke(app, ["inspect", "saijo", "--work-dir", str(work), "--episode", "2"])
    assert result.exit_code == 1
    assert _graceful(result), repr(result.exception)
    assert "render.font_sise 不是已知字段" in out(result)


# --- 预填集条目的 CLI 行为 ---------------------------------------------------


def _bootstrap_with_prefilled(work, golden_srt_path):
    root = work / "saijo"
    (root / "srt").mkdir(parents=True)
    (root / "srt" / "E02.srt").write_bytes(golden_srt_path.read_bytes())
    (root / "project.yaml").write_text(
        "show: 才女的侍从\nslug: saijo\nepisodes:\n"
        "- number: 2\n  srt: srt/E02.srt\n"
        "- number: 3\n  op_range: [10.0, 100.0]\n",
        encoding="utf-8",
    )
    return root


def test_batch_run_tells_the_user_it_skipped_a_prefilled_episode(work, golden_srt_path):
    root = _bootstrap_with_prefilled(work, golden_srt_path)
    result = runner.invoke(app, ["run", "saijo", "--work-dir", str(work), "--only", "ingest"])
    assert result.exit_code == 0, out(result)
    assert "第 3 集还没有 video，已跳过" in out(result)
    assert (root / "01_dialogue" / "E02.dialogue.json").exists()
    assert not (root / "01_dialogue" / "E03.dialogue.json").exists()


def test_default_batch_with_only_prefilled_episodes_needs_no_api_key(work, monkeypatch):
    monkeypatch.delenv("TENMIN_GEMINI_API_KEY", raising=False)
    root = work / "saijo"
    root.mkdir(parents=True)
    (root / "project.yaml").write_text(
        "show: 才女的侍从\nslug: saijo\nepisodes:\n"
        "- number: 3\n  op_range: [10.0, 100.0]\n",
        encoding="utf-8",
    )

    result = runner.invoke(app, ["run", "saijo", "--work-dir", str(work)])

    assert result.exit_code == 0, out(result)
    assert "第 3 集还没有 video，已跳过" in out(result)
    assert "TENMIN_GEMINI_API_KEY" not in out(result)


def test_batch_run_does_not_list_stale_deliverables_for_prefilled_episode(
    work, golden_srt_path
):
    root = _bootstrap_with_prefilled(work, golden_srt_path)
    active_table = root / "out" / "E02.解说方案.md"
    stale_table = root / "out" / "E03.解说方案.md"
    stale_narration = root / "out" / "E03.narration.txt"
    stale_video = root / "07_render" / "E03.mp4"
    active_table.parent.mkdir()
    stale_video.parent.mkdir()
    for path in (active_table, stale_table, stale_narration, stale_video):
        path.write_bytes(b"stale")

    result = runner.invoke(app, ["run", "saijo", "--work-dir", str(work), "--only", "ingest"])

    assert result.exit_code == 0, out(result)
    text = out(result)
    assert "第 3 集还没有 video，已跳过" in text
    assert f"对照表：{active_table}" in text
    assert f"对照表：{stale_table}" not in text
    assert f"配音文本：{stale_narration}" not in text
    assert f"成品视频：{stale_video}" not in text


def test_running_a_prefilled_episode_without_a_video_asks_for_one(work, golden_srt_path):
    _bootstrap_with_prefilled(work, golden_srt_path)
    result = runner.invoke(
        app, ["run", "saijo", "--work-dir", str(work), "--episode", "3", "--only", "ingest"]
    )
    assert result.exit_code == 1
    assert _graceful(result), repr(result.exception)
    assert "--video" in out(result)


def test_inspect_lists_a_prefilled_episode_as_unregistered(work, golden_srt_path):
    _bootstrap_with_prefilled(work, golden_srt_path)
    result = runner.invoke(
        app, ["inspect", "saijo", "--work-dir", str(work), "--episode", "3"]
    )
    assert result.exit_code == 0, out(result)
    assert "未登记视频" in out(result)
    assert "--video" in out(result)


def test_registering_keeps_the_init_header_comments(work, tmp_path, monkeypatch):
    """init 生成的说明不能被 register_episode 冲掉。"""
    from tenmin.cli import PROJECT_TEMPLATE_HEADER

    runner.invoke(app, ["init", "saijo", "--work-dir", str(work)])
    path = work / "saijo" / "project.yaml"
    before = path.read_text(encoding="utf-8")
    video = tmp_path / "e02.mkv"
    video.write_bytes(b"fake")

    async def fake_pipeline(cfg, provider, **kwargs):
        return []

    monkeypatch.setattr("tenmin.cli.run_pipeline", fake_pipeline)
    result = runner.invoke(
        app,
        [
            "run", "saijo", "--work-dir", str(work),
            "--episode", "2", "--video", str(video), "--only", "ingest",
        ],
    )

    assert result.exit_code == 0, out(result)
    after = path.read_text(encoding="utf-8")
    assert "#     preview_range: null" in PROJECT_TEMPLATE_HEADER
    assert after.startswith(PROJECT_TEMPLATE_HEADER.format(slug="saijo"))
    removed = [
        line
        for line in difflib.ndiff(before.splitlines(), after.splitlines())
        if line.startswith("- ")
    ]
    assert "- episodes: []" in removed
    # ruamel 将显式 null 规范化为空值；其余配置在登记后必须语义不变。
    before_data = yaml.safe_load(before)
    after_data = yaml.safe_load(after)
    before_data.pop("episodes")
    after_data.pop("episodes")
    assert after_data == before_data


def _ocr_project_with_dialogue(work, *, hardsub_line: str = "") -> None:
    """一个声明了硬字幕的项目，外加一份已落盘的 OCR 来源对白轨（不跑 ingest）。"""
    from tenmin.models import DialogueLine, DialogueTrack

    root = work / "akujo"
    (root / "01_dialogue").mkdir(parents=True)
    (root / "project.yaml").write_text(
        "show: 我是不才恶女\nslug: akujo\nocr:\n  enabled: true\n"
        f"episodes:\n- number: 11\n  video: /v/e11.mp4\n{hardsub_line}",
        encoding="utf-8",
    )
    track = DialogueTrack(
        episode=11,
        source="ocr",
        duration=1430.0,
        lines=[DialogueLine(idx=1, start=1.0, end=2.0, text="我们走吧", raw="我們走吧")],
    )
    (root / "01_dialogue" / "E11.dialogue.json").write_text(
        track.model_dump_json(indent=2), encoding="utf-8"
    )


def test_inspect_shows_the_dialogue_source_and_the_hardsub_declaration(work):
    _ocr_project_with_dialogue(work)
    result = runner.invoke(
        app, ["inspect", "akujo", "--work-dir", str(work), "--episode", "11", "--suspect"]
    )
    assert result.exit_code == 0, out(result)
    assert "来源：ocr（画面 OCR），硬字幕：已声明" in out(result)


def test_inspect_follows_an_episode_level_hardsub_override(work):
    _ocr_project_with_dialogue(work, hardsub_line="  hardsub: false\n")
    result = runner.invoke(
        app, ["inspect", "akujo", "--work-dir", str(work), "--episode", "11", "--suspect"]
    )
    assert result.exit_code == 0, out(result)
    assert "硬字幕：未声明" in out(result)


def test_inspect_labels_a_native_subtitle_source(work, golden_srt_path):
    _bootstrap(work, golden_srt_path)
    runner.invoke(app, ["run", "saijo", "--work-dir", str(work), "--only", "ingest"])
    result = runner.invoke(
        app, ["inspect", "saijo", "--work-dir", str(work), "--episode", "2", "--suspect"]
    )
    assert result.exit_code == 0, out(result)
    assert "来源：srt（原生字幕），硬字幕：未声明" in out(result)


def test_inspect_displays_preview_range_when_present(work):
    from tenmin.models import DialogueLine, DialogueTrack, SignalReport

    root = work / "fx"
    (root / "01_dialogue").mkdir(parents=True)
    (root / "02_signals").mkdir(parents=True)
    (root / "e01.mp4").write_bytes(b"video")
    (root / "project.yaml").write_text(
        "show: FX战士\nslug: fx\nepisodes:\n  - number: 1\n    video: e01.mp4\n",
        encoding="utf-8",
    )
    track = DialogueTrack(
        episode=1,
        source="srt",
        duration=1425.0,
        op_range=(10.0, 100.0),
        ed_range=(1310.0, 1400.0),
        preview_range=(1400.2, 1425.0),
        lines=[DialogueLine(idx=1, start=105.0, end=108.0, text="正片对白", raw="正片对白")],
    )
    (root / "01_dialogue" / "E01.dialogue.json").write_text(
        track.model_dump_json(indent=2), encoding="utf-8"
    )
    report = SignalReport(episode=1, median_char_rate=4.5)
    (root / "02_signals" / "E01.signals.json").write_text(
        report.model_dump_json(indent=2), encoding="utf-8"
    )
    result = runner.invoke(
        app, ["inspect", "fx", "--work-dir", str(work), "--episode", "1"]
    )
    assert result.exit_code == 0, out(result)
    text = out(result)
    assert "  下集预告：(1400.2, 1425.0)（自动推断）" in text

    # 未检出下集预告时同样无条件打印 None（自动推断）；手填超界导致解析为 None 时显示（逐集手填）
    track_none = track.model_copy(update={"preview_range": None})
    (root / "01_dialogue" / "E01.dialogue.json").write_text(
        track_none.model_dump_json(indent=2), encoding="utf-8"
    )
    res_none = runner.invoke(
        app, ["inspect", "fx", "--work-dir", str(work), "--episode", "1"]
    )
    assert res_none.exit_code == 0, out(res_none)
    assert "  下集预告：None（自动推断）" in out(res_none)

    (root / "project.yaml").write_text(
        "show: FX战士\nslug: fx\nepisodes:\n  - number: 1\n    video: e01.mp4\n"
        "    preview_range: [1500.0, null]\n",
        encoding="utf-8",
    )
    res_manual_oob = runner.invoke(
        app, ["inspect", "fx", "--work-dir", str(work), "--episode", "1"]
    )
    assert res_manual_oob.exit_code == 0, out(res_manual_oob)
    assert "  下集预告：None（逐集手填）" in out(res_manual_oob)


# --- tenmin import ------------------------------------------------------------


def _import_project(tmp_path, episodes="episodes: []\n"):
    root = tmp_path / "work" / "saijo"
    (root / "srt").mkdir(parents=True)
    (root / "project.yaml").write_text(
        "show: 才女的侍从\nslug: saijo\n" + episodes, encoding="utf-8"
    )
    return root


def _import_season(tmp_path, golden_srt_path, stems):
    season = tmp_path / "season"
    season.mkdir()
    for stem in stems:
        (season / f"{stem}.mkv").write_bytes(b"fake video")
        (season / f"{stem}.srt").write_bytes(golden_srt_path.read_bytes())
    return season


@pytest.fixture
def import_env(monkeypatch):
    """假管线（记下每次的 episode）+ 假 provider/TTS + 固定片长。返回 episode 记录。"""
    episodes: list[object] = []

    async def fake_pipeline(cfg, provider, **kwargs):
        assert kwargs.get('cli_auto_alignment') is True
        episodes.append(kwargs.get("episode"))
        return []

    def fake_probe(path, *, ffprobe):
        return 1420.0

    monkeypatch.setattr("tenmin.cli.run_pipeline", fake_pipeline)
    monkeypatch.setattr("tenmin.cli.build_provider", lambda llm, settings: object())
    monkeypatch.setattr("tenmin.cli.build_tts_engine", lambda cfg: object())
    monkeypatch.setattr("tenmin.pipeline.probe_duration", fake_probe)
    return episodes


def _import_args(tmp_path, season, *extra):
    return ["import", "saijo", str(season), "--work-dir", str(tmp_path / "work"), *extra]


def test_import_yes_registers_and_runs_only_the_imported_episodes(
    tmp_path, golden_srt_path, import_env
):
    root = _import_project(tmp_path, "episodes:\n- number: 2\n  srt: srt/E02.srt\n")
    season = _import_season(tmp_path, golden_srt_path, ["Show E01", "Show E02", "Show E03"])

    result = runner.invoke(app, _import_args(tmp_path, season, "--yes"))

    assert result.exit_code == 0, out(result)
    assert import_env == [1, 3]
    assert "已登记跳过" in out(result)
    data = yaml.safe_load((root / "project.yaml").read_text(encoding="utf-8"))
    by_number = {e["number"]: e for e in data["episodes"]}
    assert sorted(by_number) == [1, 2, 3]
    assert by_number[1]["op_range"] == [153.0, 224.0]
    assert by_number[1]["ed_range"] == [1348.0, 1416.0]
    assert by_number[1]["video"] == str((season / "Show E01.mkv").resolve())
    assert "video" not in by_number[2]
    assert (root / "srt" / "E01.srt").is_file()
    assert (root / "srt" / "E03.srt").is_file()


def test_import_dry_run_has_no_side_effects(tmp_path, golden_srt_path, import_env):
    root = _import_project(tmp_path)
    season = _import_season(tmp_path, golden_srt_path, ["Show E01"])
    before = (root / "project.yaml").read_text(encoding="utf-8")

    result = runner.invoke(app, _import_args(tmp_path, season, "--dry-run"))

    assert result.exit_code == 0, out(result)
    assert "OP：153.5–224.7 秒" in out(result)
    assert "dry-run" in out(result)
    assert import_env == []
    assert (root / "project.yaml").read_text(encoding="utf-8") == before
    assert list((root / "srt").iterdir()) == []
    assert not (root / ".config").exists()


def test_import_without_yes_on_a_non_tty_refuses(tmp_path, golden_srt_path, import_env):
    root = _import_project(tmp_path)
    season = _import_season(tmp_path, golden_srt_path, ["Show E01"])
    before = (root / "project.yaml").read_text(encoding="utf-8")

    result = runner.invoke(app, _import_args(tmp_path, season))

    assert result.exit_code == 1
    assert "--yes" in out(result)
    assert import_env == []
    assert (root / "project.yaml").read_text(encoding="utf-8") == before


def test_import_declined_confirmation_changes_nothing(
    tmp_path, golden_srt_path, import_env, monkeypatch
):
    monkeypatch.setattr("tenmin.cli._stdin_is_interactive", lambda: True)
    root = _import_project(tmp_path)
    season = _import_season(tmp_path, golden_srt_path, ["Show E01"])
    before = (root / "project.yaml").read_text(encoding="utf-8")

    result = runner.invoke(app, _import_args(tmp_path, season), input="n\n")

    assert result.exit_code == 0, out(result)
    assert "已取消" in out(result)
    assert import_env == []
    assert (root / "project.yaml").read_text(encoding="utf-8") == before
    assert list((root / "srt").iterdir()) == []


def test_import_accepted_confirmation_imports(tmp_path, golden_srt_path, import_env, monkeypatch):
    monkeypatch.setattr("tenmin.cli._stdin_is_interactive", lambda: True)
    root = _import_project(tmp_path)
    season = _import_season(tmp_path, golden_srt_path, ["Show E01"])

    result = runner.invoke(app, _import_args(tmp_path, season), input="y\n")

    assert result.exit_code == 0, out(result)
    assert import_env == [1]
    assert (root / "srt" / "E01.srt").is_file()


def test_import_with_nothing_importable_asks_nothing(tmp_path, golden_srt_path, import_env):
    root = _import_project(tmp_path)
    season = tmp_path / "season"
    season.mkdir()
    (season / "Show E01.mkv").write_bytes(b"fake video")
    before = (root / "project.yaml").read_text(encoding="utf-8")

    result = runner.invoke(app, _import_args(tmp_path, season))

    assert result.exit_code == 0, out(result)
    assert "没有可导入的集" in out(result)
    assert "未配对视频" in out(result)
    assert import_env == []
    assert (root / "project.yaml").read_text(encoding="utf-8") == before


def test_import_a_bad_episode_does_not_block_the_good_ones(tmp_path, golden_srt_path, import_env):
    _import_project(tmp_path)
    season = _import_season(
        tmp_path, golden_srt_path, ["Show E01", "Show E02", "Show EP02 v2", "Show NCOP"]
    )
    (season / "Show E09.mkv").write_bytes(b"fake video")

    result = runner.invoke(app, _import_args(tmp_path, season, "--yes"))

    assert result.exit_code == 0, out(result)
    assert import_env == [1]
    assert "重复" in out(result)
    assert "非正片跳过" in out(result)


def test_import_rejects_a_missing_directory(tmp_path, import_env):
    _import_project(tmp_path)

    result = runner.invoke(app, _import_args(tmp_path, tmp_path / "nope", "--yes"))

    assert result.exit_code == 1
    assert "找不到目录" in out(result)


def test_import_rejects_a_missing_srt_dir(tmp_path, golden_srt_path, import_env):
    _import_project(tmp_path)
    season = _import_season(tmp_path, golden_srt_path, ["Show E01"])

    result = runner.invoke(
        app, _import_args(tmp_path, season, "--srt-dir", str(tmp_path / "subs"), "--yes")
    )

    assert result.exit_code == 1
    assert "找不到目录" in out(result)


def test_import_pairs_from_srt_dir(tmp_path, golden_srt_path, import_env):
    root = _import_project(tmp_path)
    season = tmp_path / "season"
    season.mkdir()
    (season / "Show E01.mkv").write_bytes(b"fake video")
    subs = tmp_path / "subs"
    subs.mkdir()
    (subs / "Show E01.zh-Hans.srt").write_bytes(golden_srt_path.read_bytes())

    result = runner.invoke(app, _import_args(tmp_path, season, "--srt-dir", str(subs), "--yes"))

    assert result.exit_code == 0, out(result)
    assert import_env == [1]
    assert (root / "srt" / "E01.srt").read_bytes() == golden_srt_path.read_bytes()


def test_import_missing_project_fails(tmp_path):
    result = runner.invoke(
        app, ["import", "nope", str(tmp_path), "--work-dir", str(tmp_path / "work")]
    )

    assert result.exit_code == 1
    assert "project.yaml" in out(result)


def test_import_reports_pipeline_errors_as_one_line(
    tmp_path, golden_srt_path, import_env, monkeypatch
):
    _import_project(tmp_path)
    season = _import_season(tmp_path, golden_srt_path, ["Show E01"])

    async def broken_pipeline(cfg, provider, **kwargs):
        raise ValueError("第 1 集的对白轨坏了")

    monkeypatch.setattr("tenmin.cli.run_pipeline", broken_pipeline)

    result = runner.invoke(app, _import_args(tmp_path, season, "--yes"))

    assert result.exit_code == 1
    assert "第 1 集的对白轨坏了" in out(result)


def test_import_corrupt_screenshot_fails_before_any_side_effects(
    tmp_path, golden_srt_path, import_env, monkeypatch
):
    from tenmin.render.ffmpeg import FFmpegError

    root = _import_project(tmp_path)
    season = _import_season(tmp_path, golden_srt_path, ["Mystery", "Show E01"])
    (season / "op.png").write_bytes(b"corrupt")
    before = (root / "project.yaml").read_bytes()
    providers = []

    def provider(*args):
        providers.append(args)
        raise AssertionError("损坏截图应在构造 provider 前失败")

    def broken_image(*args, **kwargs):
        raise FFmpegError("无效图片\n详细错误")

    monkeypatch.setattr("tenmin.cli.build_provider", provider)
    monkeypatch.setattr("tenmin.ingest.av_match.image_hash", broken_image)
    result = runner.invoke(app, _import_args(tmp_path, season, "--yes"))

    assert result.exit_code == 1
    assert "参考截图读不出来" in out(result)
    assert "换一张或删掉它再导入" in out(result)
    assert "详细错误" not in out(result)
    assert providers == []
    assert import_env == []
    assert (root / "project.yaml").read_bytes() == before
    assert list((root / "srt").iterdir()) == []
