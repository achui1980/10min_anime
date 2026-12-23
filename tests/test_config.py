from pathlib import Path

import pytest
from pydantic import ValidationError

from tenmin.config import (
    DEFAULT_CONTENT_CHECK,
    AsrConfig,
    ContentCheckConfig,
    CreditsConfig,
    EpisodeConfig,
    IngestConfig,
    LLMConfig,
    LocaleConfig,
    OcrConfig,
    ProjectConfig,
    ProjectConfigError,
    RenderConfig,
    Settings,
    SignalsConfig,
    ValidateConfig,
    load_project,
)

SAMPLE = """\
show: 才女的侍从
slug: saijo
mode: single_episode
target_seconds: 240
locale:
  convert_traditional: true
episodes:
  - number: 2
    srt: srt/E02.srt
    op_range: [153.486, 224.681]
glossary:
  伊月: 伊月
llm:
  provider: gemini
  model: gemini-3.6-flash
"""

MINIMAL = """\
show: 某番
slug: demo
episodes:
  - number: 1
    srt: srt/E01.srt
"""


def test_content_check_defaults_are_disabled_and_independent(tmp_path):
    path = tmp_path / "project.yaml"
    path.write_text(MINIMAL, encoding="utf-8")
    cfg = load_project(path)
    assert cfg.content_check.model_dump() == {
        "enabled": False,
        "sample_interval": 1.0,
        "sensitive_threshold": 0.5,
        "adult_threshold": 0.5,
    }
    assert cfg.content_check == DEFAULT_CONTENT_CHECK
    cfg.content_check.enabled = True
    assert not DEFAULT_CONTENT_CHECK.enabled
    assert not ProjectConfig(show="X", slug="x").content_check.enabled


@pytest.mark.parametrize("value", [0, -1, float("nan"), float("inf"), -float("inf")])
def test_content_check_interval_rejects_invalid(value):
    with pytest.raises(ValidationError, match="sample_interval"):
        ContentCheckConfig(sample_interval=value)


@pytest.mark.parametrize("field", ["sensitive_threshold", "adult_threshold"])
@pytest.mark.parametrize("value", [-1e-9, 1 + 1e-9, float("nan"), float("inf")])
def test_content_check_threshold_rejects_invalid(field, value):
    with pytest.raises(ValidationError, match=field):
        ContentCheckConfig(**{field: value})


@pytest.mark.parametrize("value", [0, 1])
def test_content_check_threshold_accepts_endpoints(value):
    cfg = ContentCheckConfig(sensitive_threshold=value, adult_threshold=value)
    assert cfg.sensitive_threshold == cfg.adult_threshold == value


def test_load_content_check_config_and_reject_unknown_key(tmp_path):
    path = tmp_path / "project.yaml"
    path.write_text(
        MINIMAL + "content_check:\n  enabled: true\n  sample_interval: 2.5\n",
        encoding="utf-8",
    )
    cfg = load_project(path)
    assert cfg.content_check.enabled
    assert cfg.content_check.sample_interval == 2.5
    path.write_text(MINIMAL + "content_check:\n  sample_interva: 2\n", encoding="utf-8")
    with pytest.raises(ProjectConfigError, match=r"content_check\.sample_interva"):
        load_project(path)


def test_load_project_full(tmp_path):
    path = tmp_path / "project.yaml"
    path.write_text(SAMPLE, encoding="utf-8")
    cfg = load_project(path)
    assert cfg.show == "才女的侍从"
    assert cfg.slug == "saijo"
    assert cfg.mode == "single_episode"
    assert cfg.target_seconds == pytest.approx(240.0)
    assert cfg.locale.convert_traditional is True
    assert len(cfg.episodes) == 1
    assert cfg.episodes[0].number == 2
    assert cfg.episodes[0].op_range == (153.486, 224.681)
    assert cfg.episodes[0].ed_range is None
    assert cfg.glossary == {"伊月": "伊月"}
    assert cfg.llm.model == "gemini-3.6-flash"


def test_load_project_minimal_applies_defaults(tmp_path):
    path = tmp_path / "project.yaml"
    path.write_text(MINIMAL, encoding="utf-8")
    cfg = load_project(path)
    assert cfg.mode == "single_episode"
    assert cfg.target_seconds == pytest.approx(240.0)
    assert cfg.locale.convert_traditional is True
    assert cfg.glossary == {}
    assert cfg.llm.provider == "minimax"


def test_load_project_missing_file(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_project(tmp_path / "nope.yaml")


def test_credit_references_default_to_none():
    credits = CreditsConfig()
    assert credits.op_reference is None
    assert credits.ed_reference is None


def test_load_project_accepts_credit_reference_paths_without_reading_them(tmp_path):
    absolute = tmp_path / "external" / "ending.jpg"
    path = tmp_path / "project.yaml"
    path.write_text(
        MINIMAL + f"credits:\n  op_reference: refs/opening.png\n  ed_reference: {absolute}\n",
        encoding="utf-8",
    )

    cfg = load_project(path)

    assert cfg.credits.op_reference == Path("refs/opening.png")
    assert cfg.credits.ed_reference == absolute
    assert cfg.root == tmp_path


def test_credit_references_accept_explicit_null():
    credits = CreditsConfig(op_reference=None, ed_reference=None)
    assert credits.op_reference is None
    assert credits.ed_reference is None


def test_load_project_rejects_unknown_mode(tmp_path):
    path = tmp_path / "project.yaml"
    path.write_text(MINIMAL.replace("slug: demo", "slug: demo\nmode: whatever"), encoding="utf-8")
    with pytest.raises(ProjectConfigError) as excinfo:
        load_project(path)
    assert "project.yaml 里 mode 的值不合法" in str(excinfo.value)


def test_episode_srt_path_resolves_against_project_dir(tmp_path):
    path = tmp_path / "project.yaml"
    path.write_text(MINIMAL, encoding="utf-8")
    cfg = load_project(path)
    assert cfg.root == tmp_path
    assert cfg.srt_path(cfg.episodes[0]) == tmp_path / "srt" / "E01.srt"


def test_settings_reads_env(monkeypatch):
    monkeypatch.setenv("TENMIN_GEMINI_API_KEY", "fake-key")
    assert Settings().gemini_api_key.get_secret_value() == "fake-key"


def test_settings_missing_key_is_none(monkeypatch):
    monkeypatch.delenv("TENMIN_GEMINI_API_KEY", raising=False)
    assert Settings(_env_file=None).gemini_api_key is None


def test_project_config_is_constructible_in_memory():
    cfg = ProjectConfig(show="X", slug="x", episodes=[{"number": 1, "srt": "a.srt"}])
    assert cfg.episodes[0].srt.name == "a.srt"


def test_llm_config_base_url_defaults_to_none():
    cfg = LLMConfig()
    assert cfg.provider == "minimax"
    assert cfg.model == "MiniMax-M3"
    assert cfg.base_url is None


def test_llm_config_accepts_minimax_provider():
    cfg = LLMConfig(provider="minimax", model="MiniMax-M3")
    assert cfg.provider == "minimax"
    assert cfg.model == "MiniMax-M3"
    assert cfg.base_url is None


def test_llm_config_accepts_base_url_override():
    cfg = LLMConfig(provider="minimax", base_url="https://proxy.test/v1")
    assert cfg.base_url == "https://proxy.test/v1"


def test_llm_config_rejects_unknown_provider():
    with pytest.raises(ValidationError):
        LLMConfig(provider="openai")


def test_llm_config_thinking_defaults_to_disabled():
    """MiniMax-M3 默认关闭深度思考，省掉 <think> 推理块的耗时（结果本来就被丢弃）。"""
    cfg = LLMConfig()
    assert cfg.thinking == "disabled"


def test_llm_config_accepts_adaptive_thinking():
    cfg = LLMConfig(provider="minimax", thinking="adaptive")
    assert cfg.thinking == "adaptive"


def test_llm_config_rejects_unknown_thinking():
    with pytest.raises(ValidationError):
        LLMConfig(thinking="always")


def test_load_project_with_minimax_llm(tmp_path):
    path = tmp_path / "project.yaml"
    path.write_text(
        MINIMAL + "llm:\n  provider: minimax\n  model: MiniMax-M3\n"
        "  base_url: https://proxy.test/v1\n",
        encoding="utf-8",
    )
    cfg = load_project(path)
    assert cfg.llm.provider == "minimax"
    assert cfg.llm.model == "MiniMax-M3"
    assert cfg.llm.base_url == "https://proxy.test/v1"


def test_settings_reads_minimax_env(monkeypatch):
    monkeypatch.setenv("TENMIN_MINIMAX_API_KEY", "mm-key")
    assert Settings().minimax_api_key.get_secret_value() == "mm-key"


def test_settings_missing_minimax_key_is_none(monkeypatch):
    monkeypatch.delenv("TENMIN_MINIMAX_API_KEY", raising=False)
    assert Settings(_env_file=None).minimax_api_key is None


def test_settings_keys_are_independent(monkeypatch):
    monkeypatch.setenv("TENMIN_GEMINI_API_KEY", "g-key")
    monkeypatch.delenv("TENMIN_MINIMAX_API_KEY", raising=False)
    settings = Settings(_env_file=None)
    assert settings.gemini_api_key.get_secret_value() == "g-key"
    assert settings.minimax_api_key is None


def test_llm_config_accepts_openai_compatible_provider():
    cfg = LLMConfig(
        provider="openai_compatible",
        model="deepseek-chat",
        base_url="https://api.deepseek.com/v1",
    )
    assert cfg.provider == "openai_compatible"
    assert cfg.model == "deepseek-chat"
    assert cfg.base_url == "https://api.deepseek.com/v1"


def test_settings_reads_openai_compatible_env(monkeypatch):
    monkeypatch.setenv("TENMIN_OPENAI_COMPATIBLE_API_KEY", "oc-key")
    assert Settings().openai_compatible_api_key.get_secret_value() == "oc-key"


def test_render_config_defaults():
    cfg = RenderConfig()
    assert cfg.voice == "zh-CN-YunxiNeural"
    assert cfg.rate == "+0%"
    assert cfg.video_encoder == "libx264"
    assert cfg.duck_db == -24.0
    assert cfg.font_size == 52
    assert cfg.fade_out_seconds == 1.5
    assert cfg.outro_card_seconds == 3.0
    assert cfg.outro_message == "解说结束，谢谢观看"


def test_quality_knob_defaults():
    assert ValidateConfig().hold_clip_max_gap_seconds == 3.0
    assert ValidateConfig().retry_stretch_max == 1.5
    cfg = RenderConfig()
    assert (
        cfg.subtitle_soft_max_chars,
        cfg.hold_relative_lu,
        cfg.hold_gain_max_db,
        cfg.hold_silence_floor_lufs,
        cfg.hold_fade_seconds,
    ) == (36, 3.0, 6.0, -40.0, 0.1)
    assert (cfg.loudness_i, cfg.loudness_tp, cfg.loudness_lra) == (-14.0, -1.5, 11.0)


@pytest.mark.parametrize(
    ("model", "field", "value"),
    [
        (ValidateConfig, "hold_clip_max_gap_seconds", -1),
        (ValidateConfig, "retry_stretch_max", 0),
        (RenderConfig, "subtitle_soft_max_chars", 0),
        (RenderConfig, "hold_relative_lu", -1),
        (RenderConfig, "hold_gain_max_db", -1),
        (RenderConfig, "hold_silence_floor_lufs", 1),
        (RenderConfig, "hold_fade_seconds", -1),
        (RenderConfig, "loudness_i", 0),
        (RenderConfig, "loudness_tp", 1),
        (RenderConfig, "loudness_lra", 0),
    ],
)
def test_quality_knobs_reject_out_of_bounds(model, field, value):
    with pytest.raises(ValidationError):
        model.model_validate({field: value})


def test_project_config_has_render_defaults():
    cfg = ProjectConfig(show="剧名", slug="slug")
    assert cfg.render.voice == "zh-CN-YunxiNeural"


def test_project_config_reads_render_block():
    cfg = ProjectConfig.model_validate(
        {
            "show": "剧名",
            "slug": "slug",
            "render": {"voice": "zh-CN-XiaoxiaoNeural", "duck_db": -9.0},
        }
    )
    assert cfg.render.voice == "zh-CN-XiaoxiaoNeural"
    assert cfg.render.duck_db == -9.0
    # 没写的字段仍取默认值
    assert cfg.render.video_encoder == "libx264"


def test_video_path_resolves_relative_to_root(tmp_path):
    cfg = ProjectConfig.model_validate(
        {
            "show": "剧名",
            "slug": "slug",
            "episodes": [{"number": 2, "srt": "srt/E02.srt", "video": "video/E02.mkv"}],
        }
    ).bind_root(tmp_path)
    assert cfg.video_path(cfg.episodes[0]) == tmp_path.resolve() / "video/E02.mkv"


def test_video_path_passes_absolute_through(tmp_path):
    absolute = tmp_path / "elsewhere" / "E02.mkv"
    cfg = ProjectConfig.model_validate(
        {
            "show": "剧名",
            "slug": "slug",
            "episodes": [{"number": 2, "srt": "srt/E02.srt", "video": str(absolute)}],
        }
    ).bind_root(tmp_path)
    assert cfg.video_path(cfg.episodes[0]) == absolute


def test_config_path_points_at_project_yaml(tmp_path):
    cfg = ProjectConfig.model_validate(
        {"show": "剧名", "slug": "slug", "episodes": []}
    ).bind_root(tmp_path)
    assert cfg.config_path == tmp_path.resolve() / "project.yaml"


def test_config_path_matches_the_file_load_project_read(tmp_path):
    path = tmp_path / "project.yaml"
    path.write_text(MINIMAL, encoding="utf-8")
    assert load_project(path).config_path == path.resolve()


def test_video_path_without_video_raises():
    cfg = ProjectConfig.model_validate(
        {"show": "剧名", "slug": "slug", "episodes": [{"number": 2, "srt": "srt/E02.srt"}]}
    )
    with pytest.raises(ValueError) as exc:
        cfg.video_path(cfg.episodes[0])
    assert "第 2 集没有配置 video" in str(exc.value)


def test_episode_config_video_defaults_to_none():
    episode = EpisodeConfig(number=2, srt=Path("srt/E02.srt"))
    assert episode.video is None


# --- 约束与 validator ---


@pytest.mark.parametrize("bad", [0, 0.0, -1, -240.0])
def test_target_seconds_must_be_positive(bad):
    """target_seconds <= 0 会让 script 阶段的时长预算直接失去意义，必须挡在配置层。"""
    with pytest.raises(ValidationError):
        ProjectConfig(show="X", slug="x", target_seconds=bad)


def test_target_seconds_accepts_positive():
    assert ProjectConfig(show="X", slug="x", target_seconds=1.0).target_seconds == 1.0


@pytest.mark.parametrize("field", ["op_range", "ed_range"])
def test_credit_range_rejects_reversed_bounds(field):
    with pytest.raises(ValidationError) as exc:
        EpisodeConfig(number=1, srt=Path("a.srt"), **{field: (200.0, 100.0)})
    assert "起点" in str(exc.value)


@pytest.mark.parametrize("field", ["op_range", "ed_range"])
def test_credit_range_rejects_equal_bounds(field):
    with pytest.raises(ValidationError):
        EpisodeConfig(number=1, srt=Path("a.srt"), **{field: (100.0, 100.0)})


@pytest.mark.parametrize("field", ["op_range", "ed_range"])
def test_credit_range_rejects_negative_bounds(field):
    with pytest.raises(ValidationError) as exc:
        EpisodeConfig(number=1, srt=Path("a.srt"), **{field: (-1.0, 100.0)})
    assert "负数" in str(exc.value)


@pytest.mark.parametrize("field", ["op_range", "ed_range"])
def test_credit_range_accepts_valid(field):
    episode = EpisodeConfig(number=1, srt=Path("a.srt"), **{field: (0.0, 90.0)})
    assert getattr(episode, field) == (0.0, 90.0)


# --- Settings 的 API key 是 SecretStr ---


def test_api_keys_are_secret_str(monkeypatch):
    monkeypatch.delenv("TENMIN_GEMINI_API_KEY", raising=False)
    settings = Settings(
        _env_file=None,
        gemini_api_key="g-secret",
        minimax_api_key="m-secret",
        openai_compatible_api_key="o-secret",
    )
    assert settings.gemini_api_key.get_secret_value() == "g-secret"
    assert settings.minimax_api_key.get_secret_value() == "m-secret"
    assert settings.openai_compatible_api_key.get_secret_value() == "o-secret"


def test_api_keys_do_not_leak_into_repr():
    """误把 Settings 打进日志/异常时不能泄露 key。"""
    settings = Settings(_env_file=None, gemini_api_key="g-secret")
    assert "g-secret" not in repr(settings)
    assert "g-secret" not in str(settings.gemini_api_key)


# --- IngestConfig ---


def test_ingest_config_defaults():
    cfg = IngestConfig()
    assert cfg.merge_max_gap == pytest.approx(0.3)
    assert cfg.merge_max_chars == 40
    assert cfg.merge_max_line_seconds == pytest.approx(4.0)


def test_project_config_has_ingest_block():
    cfg = ProjectConfig.model_validate(
        {"show": "剧名", "slug": "slug", "ingest": {"merge_max_chars": 60}}
    )
    assert cfg.ingest.merge_max_chars == 60
    assert cfg.ingest.merge_max_gap == pytest.approx(0.3)


# --- CreditsConfig ---


def test_credits_config_defaults():
    cfg = CreditsConfig()
    assert cfg.op_search_start == pytest.approx(30.0)
    assert cfg.op_search_end == pytest.approx(300.0)
    assert cfg.credit_head_window == pytest.approx(300.0)
    assert cfg.op_span_min == pytest.approx(40.0)
    assert cfg.op_span_max == pytest.approx(120.0)
    assert cfg.ed_cluster_tail_seconds == pytest.approx(120.0)
    assert cfg.ed_keyword_window_seconds == pytest.approx(80.0)
    assert cfg.cluster_max_gap == pytest.approx(35.0)
    assert cfg.op_min_silent_span == pytest.approx(60.0)
    assert cfg.op_max_silent_span == pytest.approx(120.0)
    assert cfg.title_overlap_threshold == pytest.approx(0.6)
    assert cfg.title_card_max_len == 24
    assert cfg.name_list_min_cjk == 6
    assert cfg.name_list_many_segments == 4
    assert cfg.name_list_many_min_cjk == 4
    assert cfg.latin_ratio_threshold == pytest.approx(0.6)
    assert cfg.latin_min_len == 6


def test_project_config_has_credits_block():
    cfg = ProjectConfig.model_validate(
        {"show": "剧名", "slug": "slug", "credits": {"op_span_max": 200.0}}
    )
    assert cfg.credits.op_span_max == pytest.approx(200.0)
    assert cfg.credits.op_span_min == pytest.approx(40.0)


# --- SignalsConfig ---


def test_signals_config_defaults():
    cfg = SignalsConfig()
    assert cfg.min_gap_seconds == pytest.approx(3.0)
    assert cfg.gap_strong_seconds == pytest.approx(15.0)
    assert cfg.gap_medium_seconds == pytest.approx(8.0)
    assert cfg.low_density_ratio == pytest.approx(0.4)
    assert cfg.low_density_min_seconds == pytest.approx(2.0)
    assert cfg.low_density_strength == 3
    assert cfg.shift_window_seconds == pytest.approx(30.0)
    assert cfg.shift_z_threshold == pytest.approx(1.5)
    assert cfg.shift_strength == 2
    assert cfg.min_separation == pytest.approx(2.0)
    assert cfg.summary_max_chars == 30


def test_signals_strength_fields_respect_model_bounds():
    """强度字段的取值范围必须跟 models.Signal/Highlight 的 Field(ge=1, le=5) 一致。"""
    with pytest.raises(ValidationError):
        SignalsConfig(low_density_strength=6)
    with pytest.raises(ValidationError):
        SignalsConfig(shift_strength=0)


def test_project_config_has_signals_block():
    cfg = ProjectConfig.model_validate(
        {"show": "剧名", "slug": "slug", "signals": {"min_gap_seconds": 10.0}}
    )
    assert cfg.signals.min_gap_seconds == pytest.approx(10.0)
    assert cfg.signals.summary_max_chars == 30


# --- RenderConfig 新增字段 ---


def test_render_config_new_defaults():
    cfg = RenderConfig()
    assert cfg.crf == "20"
    assert cfg.preset == "medium"
    assert cfg.width == 1920
    assert cfg.height == 1080
    assert cfg.videotoolbox_bitrate == "6000k"
    assert cfg.audio_codec == "aac"
    assert cfg.audio_bitrate == "192k"
    assert cfg.subtitle_font_name == "Lantinghei SC"
    assert cfg.outro_font_name == "Lantinghei SC"
    assert cfg.tts_max_attempts == 3
    assert cfg.tts_concurrency == 4
    assert cfg.tts_proxy is None
    assert cfg.drift_tolerance == pytest.approx(0.5)
    assert cfg.ffmpeg_path == "ffmpeg"
    assert cfg.ffprobe_path == "ffprobe"


# --- LLMConfig 新增字段 ---


def test_llm_config_new_defaults():
    cfg = LLMConfig()
    assert cfg.temperature is None
    assert cfg.max_output_tokens is None
    assert cfg.timeout_seconds == pytest.approx(120.0)
    assert cfg.max_attempts == 3
    assert cfg.budget_tolerance == pytest.approx(0.12)


def test_factual_review_defaults():
    cfg = LLMConfig()
    assert cfg.factual_review_enabled is True
    assert cfg.factual_repair_rounds == 1


def test_load_factual_review_overrides(tmp_path):
    path = tmp_path / "project.yaml"
    path.write_text(
        MINIMAL + "llm:\n  factual_review_enabled: false\n  factual_repair_rounds: 0\n",
        encoding="utf-8",
    )
    cfg = load_project(path)
    assert cfg.llm.factual_review_enabled is False
    assert cfg.llm.factual_repair_rounds == 0


@pytest.mark.parametrize("rounds", [-1, 4])
def test_factual_repair_rounds_are_bounded(rounds):
    with pytest.raises(ValidationError, match="factual_repair_rounds"):
        LLMConfig(factual_repair_rounds=rounds)


@pytest.mark.parametrize("rounds", [2, 3])
def test_factual_repair_rounds_accept_multiround(rounds):
    assert LLMConfig(factual_repair_rounds=rounds).factual_repair_rounds == rounds


def test_llm_config_timeout_and_retry_defaults():
    """三个超时字段各管一格，两类重试分开计数。"""
    cfg = LLMConfig()
    assert cfg.read_timeout_seconds == pytest.approx(120.0)
    assert cfg.total_timeout_seconds == pytest.approx(1200.0)
    assert cfg.transport_max_attempts == 4


def test_llm_config_script_concurrency_defaults_to_serial():
    """默认 1 = 完全不预取。依据见 config.py 里那段注释（默认 provider 是 gemini，
    而它那条路上没有传输层退避）。"""
    assert LLMConfig().script_concurrency == 1
    with pytest.raises(ValidationError):
        LLMConfig(script_concurrency=0)


def test_llm_config_rejects_non_positive_timeouts():
    for field in ("read_timeout_seconds", "total_timeout_seconds"):
        with pytest.raises(ValidationError):
            LLMConfig(**{field: 0})


def test_llm_config_transport_max_attempts_one_disables_retry():
    assert LLMConfig(transport_max_attempts=1).transport_max_attempts == 1
    with pytest.raises(ValidationError):
        LLMConfig(transport_max_attempts=0)


def test_default_llm_is_a_plain_llm_config():
    """llm.py 的各个默认参数取自这个共享实例，跟 DEFAULT_RENDER 那几个同一形态。"""
    from tenmin.config import DEFAULT_LLM

    assert DEFAULT_LLM == LLMConfig()


# --- 项目级手填的 OP/ED 默认区间 -------------------------------------------


def test_credits_default_ranges_default_to_none():
    """不填时必须是 None —— 那是「走系统默认的启发式推断」这一级的入口。"""
    cfg = CreditsConfig()
    assert cfg.default_op_range is None
    assert cfg.default_ed_range is None


def test_credits_default_ed_range_allows_open_end():
    """ED 终点允许 null，表示「到片尾」。

    片长逐集不同（saijo 实测 1316-1510 秒），而 ED 起点是稳定结构，
    所以项目级默认必须能只钉起点。
    """
    cfg = CreditsConfig(default_ed_range=(1290.0, None))
    assert cfg.default_ed_range == (1290.0, None)


def test_credits_default_op_range_requires_both_ends():
    """OP 终点不许 null。

    OP 的终点不是片尾，写成 null 会让 OP 区间吞掉整集 —— signals 会把全片
    当 credits 扣掉、in_credit_window 会对全片开放激进规则。这个脚枪要在
    加载期就挡住，而不是等看成片才发现。
    """
    with pytest.raises(ValidationError):
        CreditsConfig(default_op_range=(300.0, None))


@pytest.mark.parametrize("field", ["default_op_range", "default_ed_range"])
def test_credits_default_ranges_reject_inverted(field):
    with pytest.raises(ValidationError):
        CreditsConfig(**{field: (390.0, 300.0)})


@pytest.mark.parametrize("field", ["default_op_range", "default_ed_range"])
def test_credits_default_ranges_reject_negative(field):
    with pytest.raises(ValidationError):
        CreditsConfig(**{field: (-1.0, 300.0)})


def test_credits_default_ranges_load_from_yaml(tmp_path):
    path = tmp_path / "project.yaml"
    path.write_text(
        """
show: 某番
slug: demo
credits:
  default_op_range: [300, 390]
  default_ed_range: [1290, null]
episodes:
  - number: 1
    srt: srt/E01.srt
""".strip(),
        encoding="utf-8",
    )
    cfg = load_project(path)
    assert cfg.credits.default_op_range == (300.0, 390.0)
    assert cfg.credits.default_ed_range == (1290.0, None)


def test_asr_config_defaults():
    from tenmin.config import AsrConfig

    cfg = AsrConfig()
    assert cfg.model == "mlx-community/whisper-large-v3-turbo"
    assert cfg.language == "ja"


def test_project_config_carries_an_asr_section():
    from tenmin.config import AsrConfig, ProjectConfig

    cfg = ProjectConfig(show="测试番", slug="test")
    assert isinstance(cfg.asr, AsrConfig)
    assert cfg.asr.language == "ja"


def test_asr_section_is_overridable_from_yaml_shaped_data():
    from tenmin.config import ProjectConfig

    cfg = ProjectConfig.model_validate(
        {"show": "测试番", "slug": "test", "asr": {"language": "en", "model": "tiny"}}
    )
    assert cfg.asr.language == "en"
    assert cfg.asr.model == "tiny"


# --- 硬字幕 OCR ---------------------------------------------------------------


def test_ocr_config_defaults():
    """默认值出自 spec 那次实测（ANi《我是不才惡女》第 11 集），改它要有新的实测。"""
    cfg = OcrConfig()
    assert cfg.engine == "vision"
    assert (
        cfg.enabled,
        cfg.sample_fps,
        cfg.crop_top,
        cfg.crop_bottom,
        cfg.center_tolerance,
        cfg.similarity,
        cfg.min_frames,
        cfg.language,
    ) == (False, 4.0, 0.72, None, 0.08, 0.6, 2, "zh-Hans")


def test_project_config_carries_an_ocr_section():
    cfg = ProjectConfig(show="测试番", slug="test")
    assert isinstance(cfg.ocr, OcrConfig)
    assert cfg.ocr.enabled is False


@pytest.mark.parametrize("engine", ["vision", "vision_rapid"])
def test_ocr_engine_loads_from_project_yaml(tmp_path, engine):
    path = _write(tmp_path, MINIMAL + f"ocr:\n  engine: {engine}\n")
    assert load_project(path).ocr.engine == engine


@pytest.mark.parametrize("engine", ["rapid", "", None])
def test_ocr_engine_rejects_invalid_values(engine):
    with pytest.raises(ValidationError):
        OcrConfig(engine=engine)


def test_invalid_ocr_engine_names_its_yaml_field(tmp_path):
    path = _write(tmp_path, MINIMAL + "ocr:\n  engine: rapid\n")
    with pytest.raises(ProjectConfigError, match=r"ocr\.engine"):
        load_project(path)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("crop_top", 0),
        ("crop_top", 1),
        ("crop_top", -0.1),
        ("crop_bottom", 0),
        ("crop_bottom", 1.1),
        ("center_tolerance", 0),
        ("center_tolerance", 0.51),
        ("similarity", 0),
        ("similarity", 1.01),
        ("sample_fps", 0),
        ("sample_fps", -4),
        ("min_frames", 0),
    ],
)
def test_ocr_config_rejects_out_of_range_values(field, value):
    with pytest.raises(ValidationError):
        OcrConfig.model_validate({field: value})


def test_ocr_config_requires_crop_bottom_below_crop_top():
    with pytest.raises(ValidationError):
        OcrConfig(crop_top=0.72, crop_bottom=0.72)


@pytest.mark.parametrize(
    ("field", "value"),
    [("center_tolerance", 0.5), ("similarity", 1.0), ("min_frames", 1)],
)
def test_ocr_config_accepts_its_inclusive_upper_and_lower_bounds(field, value):
    """`≤ 0.5` / `≤ 1` / `≥ 1` 是闭区间，写成开区间会把合法的边界值拒掉。"""
    assert getattr(OcrConfig.model_validate({field: value}), field) == value


def test_a_bad_ocr_value_names_its_field_path(tmp_path):
    path = _write(tmp_path, MINIMAL + "ocr:\n  crop_top: 1.5\n")
    with pytest.raises(ProjectConfigError) as excinfo:
        load_project(path)
    assert "project.yaml 里 ocr.crop_top 的值不合法" in str(excinfo.value)


def test_episode_hardsub_defaults_to_following_the_project():
    assert EpisodeConfig(number=1).hardsub is None


@pytest.mark.parametrize(
    ("project_enabled", "episode_hardsub", "expected"),
    [
        (False, None, False),
        (True, None, True),
        (True, False, False),
        (False, True, True),
    ],
)
def test_hardsub_enabled_lets_an_episode_override_the_project(
    project_enabled, episode_hardsub, expected
):
    cfg = ProjectConfig(show="测试番", slug="test", ocr=OcrConfig(enabled=project_enabled))
    episode = EpisodeConfig(number=11, video=Path("/v/e11.mp4"), hardsub=episode_hardsub)
    assert cfg.hardsub_enabled(episode) is expected


def test_hardsub_loads_from_yaml(tmp_path):
    path = _write(
        tmp_path,
        "show: 某番\nslug: demo\nocr:\n  enabled: true\nepisodes:\n"
        "  - number: 1\n    video: /v/e01.mp4\n"
        "  - number: 2\n    video: /v/e02.mp4\n    hardsub: false\n",
    )
    cfg = load_project(path)
    assert [cfg.hardsub_enabled(e) for e in cfg.episodes] == [True, False]


# --- 生肉入口：一集可以只有视频 -------------------------------------------


def test_episode_may_have_only_a_video():
    episode = EpisodeConfig(number=11, video=Path("/tmp/e11.mp4"))
    assert episode.srt is None
    assert episode.video == Path("/tmp/e11.mp4")


def test_episode_may_have_only_an_srt():
    episode = EpisodeConfig(number=11, srt=Path("srt/E11.srt"))
    assert episode.video is None


def test_a_prefilled_episode_with_only_credit_ranges_loads(tmp_path):
    """先写进 yaml 的 op/ed 可以在登记视频之前加载。"""
    path = tmp_path / "project.yaml"
    path.write_text(
        MINIMAL + "  - number: 3\n    op_range: [10, 100]\n    ed_range: [1300, 1420]\n",
        encoding="utf-8",
    )
    cfg = load_project(path)
    prefilled = next(e for e in cfg.episodes if e.number == 3)
    assert prefilled.has_source is False
    assert prefilled.op_range == (10.0, 100.0)
    assert next(e for e in cfg.episodes if e.number == 1).has_source is True


def test_has_source_is_true_for_either_source():
    assert EpisodeConfig(number=1, srt=Path("srt/E01.srt")).has_source is True
    assert EpisodeConfig(number=1, video=Path("/v/e01.mkv")).has_source is True
    assert EpisodeConfig(number=1).has_source is False


def test_srt_path_is_none_for_a_video_only_episode(tmp_path):
    cfg = ProjectConfig(
        show="测试番",
        slug="test",
        episodes=[EpisodeConfig(number=11, video=tmp_path / "e11.mp4")],
    ).bind_root(tmp_path)
    assert cfg.srt_path(cfg.episodes[0]) is None


def test_srt_path_still_resolves_a_relative_srt(tmp_path):
    """可选化不许顺手把「相对 project.yaml 解析」这条既有语义弄没。"""
    cfg = ProjectConfig(
        show="测试番",
        slug="test",
        episodes=[EpisodeConfig(number=11, srt=Path("srt/E11.srt"))],
    ).bind_root(tmp_path)
    assert cfg.srt_path(cfg.episodes[0]) == tmp_path / "srt" / "E11.srt"


# --- 严格校验：拼错的键必须报错，不能静默退回默认值 --------------------------


def _write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "project.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_unknown_field_names_its_full_path_and_a_suggestion(tmp_path):
    path = _write(tmp_path, MINIMAL + "render:\n  font_sise: 99\n")
    with pytest.raises(ProjectConfigError) as excinfo:
        load_project(path)
    message = str(excinfo.value)
    assert "project.yaml 里 render.font_sise 不是已知字段" in message
    assert "是不是想写 font_size" in message


def test_unknown_field_inside_an_episode_names_the_list_index(tmp_path):
    path = _write(
        tmp_path,
        "show: 某番\nslug: demo\nepisodes:\n"
        "  - number: 1\n    srt: srt/E01.srt\n    op_rang: [1, 2]\n",
    )
    with pytest.raises(ProjectConfigError) as excinfo:
        load_project(path)
    message = str(excinfo.value)
    assert "episodes[0].op_rang 不是已知字段" in message
    assert "是不是想写 op_range" in message


def test_unknown_top_level_field_is_rejected(tmp_path):
    path = _write(tmp_path, MINIMAL + "targt_seconds: 200\n")
    with pytest.raises(ProjectConfigError) as excinfo:
        load_project(path)
    assert "targt_seconds 不是已知字段，是不是想写 target_seconds" in str(excinfo.value)


def test_a_bad_value_names_the_field(tmp_path):
    path = _write(tmp_path, MINIMAL + "target_seconds: -1\n")
    with pytest.raises(ProjectConfigError) as excinfo:
        load_project(path)
    assert "project.yaml 里 target_seconds 的值不合法" in str(excinfo.value)


def test_a_yaml_syntax_error_is_a_project_config_error(tmp_path):
    path = _write(tmp_path, "show: [没闭合\nslug: demo\n")
    with pytest.raises(ProjectConfigError) as excinfo:
        load_project(path)
    assert "project.yaml 不是合法的 YAML" in str(excinfo.value)


def test_duplicate_top_level_keys_are_rejected(tmp_path):
    """PyYAML 默认让后写的静默盖掉先写的：两段 render: 只剩第二段生效。"""
    path = _write(
        tmp_path,
        "show: 某番\nslug: demo\nrender:\n  font_size: 40\nrender:\n  crf: '18'\n",
    )
    with pytest.raises(ProjectConfigError) as excinfo:
        load_project(path)
    message = str(excinfo.value)
    assert "render" in message
    assert "出现了两次" in message
    assert "第 3 行" in message
    assert "第 5 行" in message


def test_duplicate_nested_keys_are_rejected(tmp_path):
    path = _write(
        tmp_path, "show: 某番\nslug: demo\nrender:\n  font_size: 40\n  font_size: 50\n"
    )
    with pytest.raises(ProjectConfigError) as excinfo:
        load_project(path)
    assert "font_size" in str(excinfo.value)


def test_duplicate_merge_keys_are_rejected_with_both_line_numbers(tmp_path):
    path = _write(
        tmp_path,
        "show: 某番\nslug: demo\nrender:\n"
        "  <<: &base {font_size: 50}\n  <<: {width: 1280}\n",
    )
    with pytest.raises(ProjectConfigError) as excinfo:
        load_project(path)
    message = str(excinfo.value)
    assert "project.yaml" in message
    assert "<<" in message
    assert "出现了两次" in message
    assert "第 4 行" in message
    assert "第 5 行" in message


def test_single_merge_key_still_loads_and_allows_explicit_override(tmp_path):
    path = _write(
        tmp_path,
        "show: 某番\nslug: demo\nrender:\n"
        "  <<: &base {font_size: 50, width: 1280}\n  font_size: 60\n",
    )
    cfg = load_project(path)
    assert cfg.render.font_size == 60
    assert cfg.render.width == 1280


def test_merge_key_and_literal_quoted_key_can_coexist(tmp_path):
    path = _write(
        tmp_path,
        "show: 某番\nslug: demo\nglossary:\n"
        "  <<: &names {甲: 甲}\n  '<<': 合并符号\n",
    )
    assert load_project(path).glossary == {"甲": "甲", "<<": "合并符号"}


def test_project_config_error_is_a_value_error():
    """cli.PIPELINE_ERRORS 靠 ValueError 那条网兜住它。"""
    assert issubclass(ProjectConfigError, ValueError)


@pytest.mark.parametrize(
    ("model", "required"),
    [
        (ProjectConfig, {"show": "某番", "slug": "demo"}),
        (EpisodeConfig, {"number": 1, "srt": "srt/E01.srt"}),
        (LocaleConfig, {}),
        (LLMConfig, {}),
        (IngestConfig, {}),
        (CreditsConfig, {}),
        (SignalsConfig, {}),
        (ValidateConfig, {}),
        (RenderConfig, {}),
        (AsrConfig, {}),
        (OcrConfig, {}),
    ],
    ids=lambda value: getattr(value, "__name__", None),
)
def test_every_config_model_forbids_extra_fields(model, required):
    with pytest.raises(ValidationError):
        model.model_validate({**required, "no_such_field": 1})


def test_settings_still_ignores_unrelated_env_vars(monkeypatch):
    """.env 里常年住着别的程序的变量，Settings 不许跟着变严。"""
    monkeypatch.setenv("TENMIN_SOMETHING_ELSE", "x")
    Settings()


def test_credits_auto_detect_defaults_true_and_accepts_bool(tmp_path: Path):
    yaml_path = tmp_path / "project.yaml"
    yaml_path.write_text("show: 测试番\nslug: test\n", encoding="utf-8")
    cfg = load_project(yaml_path)
    assert cfg.credits.auto_detect is True

    yaml_path.write_text(
        "show: 测试番\nslug: test\ncredits:\n  auto_detect: false\n",
        encoding="utf-8",
    )
    cfg_off = load_project(yaml_path)
    assert cfg_off.credits.auto_detect is False


def test_preview_range_accepts_closed_and_open_end_and_rejects_inverted(tmp_path: Path):
    assert EpisodeConfig(number=1).preview_range is None
    assert CreditsConfig().default_preview_range is None

    ep_closed = EpisodeConfig(number=1, preview_range=(1400.2, 1425.0))
    assert ep_closed.preview_range == (1400.2, 1425.0)

    ep_open = EpisodeConfig(number=1, preview_range=(1400.2, None))
    assert ep_open.preview_range == (1400.2, None)

    credits = CreditsConfig(default_preview_range=(1410.0, None))
    assert credits.default_preview_range == (1410.0, None)

    yaml_path = tmp_path / "project.yaml"
    yaml_path.write_text(
        "show: 测试番\nslug: demo\n"
        "credits:\n  default_preview_range: [1400.0, null]\n"
        "episodes:\n  - number: 1\n    video: e01.mp4\n    preview_range: [1405.2, null]\n",
        encoding="utf-8",
    )
    loaded = load_project(yaml_path)
    assert loaded.credits.default_preview_range == (1400.0, None)
    assert loaded.episodes[0].preview_range == (1405.2, None)

    for bad_range in [
        (1425.0, 1400.0),
        (1400.0, 1400.0),
        (-1.0, 1400.0),
        (float("nan"), None),
        (1400.0, float("inf")),
        (True, None),
        (0.0, True),
    ]:
        with pytest.raises(ValidationError):
            EpisodeConfig(number=1, preview_range=bad_range)
        with pytest.raises(ValidationError):
            CreditsConfig(default_preview_range=bad_range)


def test_project_example_yaml_matches_defaults_and_documents_preview_range():
    example_path = Path(__file__).resolve().parent.parent / "project.example.yaml"
    raw = example_path.read_text(encoding="utf-8")
    assert "#   preview_range: null" in raw
    assert "default_preview_range: null" in raw
    assert "auto_detect: true" in raw
    cfg = load_project(example_path)
    assert cfg.credits.auto_detect is True
    assert cfg.credits.default_preview_range is None


