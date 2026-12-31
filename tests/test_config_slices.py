"""按阶段的配置切片：映射完整性、排除表、切片内容与落盘。"""

from __future__ import annotations

import json
import os
from hashlib import sha256
from pathlib import Path

import pytest
from pydantic import BaseModel

from tenmin.config import EpisodeConfig, ProjectConfig
from tenmin.config_slices import (
    EPISODE,
    EXCLUDED,
    PROJECT_LEVEL_STAGES,
    STAGE_FIELDS,
    slice_path,
    slice_payload,
    write_slice,
    write_slices,
)
from tenmin.pipeline import STAGES, resolve_stages


def test_multiround_default_slice_bytes_preserve_current_baseline(tmp_path):
    cfg = ProjectConfig(slug="test", show="测试")
    payload = slice_payload(cfg, "script", None)
    # SHA captured from actual workspace bytes before the multiround config change.
    assert sha256(payload.encode()).hexdigest() == (
        "b7d2eadd7af3a154f59f9188d6361ddb6ac2163285b66cc57405fc9b2f192257"
    )
    path = tmp_path / "E01.script.json"
    write_slice(path, payload)
    os.utime(path, ns=(10**18, 10**18))
    write_slice(path, slice_payload(cfg, "script", None))
    assert path.stat().st_mtime_ns == 10**18
    cfg.llm.factual_repair_rounds = 3
    write_slice(path, slice_payload(cfg, "script", None))
    assert path.stat().st_mtime_ns > 10**18
    assert json.loads(path.read_text())["llm"]["factual_repair_rounds"] == 3


def _subconfig(name: str) -> type[BaseModel] | None:
    annotation = ProjectConfig.model_fields[name].annotation
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return annotation
    return None


def _leaves() -> set[str]:
    """ProjectConfig 的全部叶子字段（episodes 单独由 EPISODE 记号负责）。"""
    out: set[str] = set()
    for name in ProjectConfig.model_fields:
        if name == "episodes":
            continue
        sub = _subconfig(name)
        if sub is None:
            out.add(name)
        else:
            out |= {f"{name}.{field}" for field in sub.model_fields}
    return out


def _covered(entry: str) -> set[str]:
    if entry == EPISODE:
        return set()
    if "." in entry:
        return {entry}
    sub = _subconfig(entry)
    if sub is None:
        return {entry}
    return {f"{entry}.{field}" for field in sub.model_fields} - EXCLUDED


def test_the_stage_table_covers_exactly_the_pipeline_stages():
    assert list(STAGE_FIELDS) == resolve_stages(include_events=True)


def test_events_use_content_identity_instead_of_a_config_slice(tmp_path):
    cfg = _cfg(tmp_path)
    before = _payloads(cfg)
    slice_payload_disabled = before["script"]
    assert 'events' not in slice_payload_disabled
    assert cfg.events.enabled is False
    cfg.events.enabled = True
    assert _payloads(cfg) == before
    assert before["events"] == "{}\n"


def test_every_config_leaf_is_mapped_or_excluded():
    mapped = set().union(*(_covered(e) for fields in STAGE_FIELDS.values() for e in fields))
    assert _leaves() - mapped - EXCLUDED == set()


def test_alignment_is_accounted_for_by_consumption_not_stage_slices(tmp_path):
    cfg = _cfg(tmp_path)
    before = _payloads(cfg)
    assert before['alignment'] == '{}\n'
    assert 'alignment' not in before['timeline']
    cfg.alignment.enabled = True
    cfg.alignment.max_backtrack_seconds = 0
    assert _payloads(cfg) == before


def test_the_tables_only_name_real_fields():
    leaves = _leaves()
    assert EXCLUDED <= leaves
    for stage, fields in STAGE_FIELDS.items():
        for entry in fields:
            if entry == EPISODE:
                continue
            assert entry in ProjectConfig.model_fields or entry in leaves, (stage, entry)


def test_no_stage_names_an_excluded_field_explicitly():
    explicit = {e for fields in STAGE_FIELDS.values() for e in fields if "." in e}
    assert explicit & EXCLUDED == set()


def test_character_graph_binding_keeps_all_existing_stage_slices_identical(tmp_path):
    cfg = _cfg(tmp_path)
    before = _payloads(cfg)
    cfg.animeko_subject = 554779
    assert _payloads(cfg) == before
    assert "animeko_subject" in EXCLUDED


def test_the_output_changing_retry_knobs_are_not_excluded():
    assert "llm.validation_retries" not in EXCLUDED
    assert "llm.budget_rewrite_rounds" not in EXCLUDED


def test_every_episode_field_reaches_ingest():
    assert EPISODE in STAGE_FIELDS["ingest"]


def _cfg(tmp_path: Path) -> ProjectConfig:
    return ProjectConfig.model_validate(
        {
            "show": "才女的侍从",
            "slug": "saijo",
            "episodes": [{"number": 2, "srt": "srt/E02.srt", "op_range": [150, 220]}],
        }
    ).bind_root(tmp_path)


def _with(cfg: ProjectConfig, field: str, value: object) -> ProjectConfig:
    top, _, leaf = field.partition(".")
    if not leaf:
        return cfg.model_copy(update={top: value})
    sub = getattr(cfg, top)
    return cfg.model_copy(update={top: sub.model_copy(update={leaf: value})})


def _bump(value: object, field: str = "") -> object:
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + 1
    if isinstance(value, float):
        return value + 1.0
    if isinstance(value, str):
        return value + "x"
    if value is None:
        return 1 if field == "animeko_subject" else "http://proxy.test:8080"
    raise TypeError(value)


def _payloads(cfg: ProjectConfig) -> dict[str, str]:
    episode = cfg.episodes[0]
    return {
        stage: slice_payload(cfg, stage, None if stage in PROJECT_LEVEL_STAGES else episode)
        for stage in STAGE_FIELDS
    }


def _changed(before: ProjectConfig, after: ProjectConfig) -> set[str]:
    old, new = _payloads(before), _payloads(after)
    return {stage for stage in old if old[stage] != new[stage]}


def test_a_payload_is_sorted_json_of_resolved_values(tmp_path):
    cfg = _cfg(tmp_path)
    payload = slice_payload(cfg, "voice", cfg.episodes[0])
    assert json.loads(payload) == {"render": {"rate": "+0%", "voice": "zh-CN-YunxiNeural"}}
    assert payload == (
        json.dumps(json.loads(payload), ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    )


def test_a_whole_subconfig_entry_drops_the_excluded_knobs(tmp_path):
    cfg = _cfg(tmp_path)
    data = json.loads(slice_payload(cfg, "script", cfg.episodes[0]))
    assert "timeout_seconds" not in data["llm"]
    assert "script_concurrency" not in data["llm"]
    assert data["llm"]["validation_retries"] == 2
    assert data["llm"]["budget_rewrite_rounds"] == 1


def test_adding_default_ocr_engine_only_changes_legacy_ingest_slice(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    current = _payloads(cfg)
    original_dump = ProjectConfig.model_dump

    def legacy_dump(self, **kwargs):
        data = original_dump(self, **kwargs)
        del data["ocr"]["engine"]
        return data

    monkeypatch.setattr(ProjectConfig, "model_dump", legacy_dump)
    legacy = _payloads(cfg)
    assert {stage for stage in current if current[stage] != legacy[stage]} == {"ingest"}
    assert json.loads(current["ingest"])["ocr"]["engine"] == "vision"


def test_import_references_preserve_legacy_ingest_payload(tmp_path):
    cfg = _cfg(tmp_path)
    payload = slice_payload(cfg, "ingest", cfg.episodes[0])
    legacy = json.loads(payload)
    legacy["credits"].pop("op_reference", None)
    legacy["credits"].pop("ed_reference", None)
    assert payload == json.dumps(legacy, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    assert {"credits.op_reference", "credits.ed_reference"} <= EXCLUDED


def test_import_reference_changes_preserve_all_slice_bytes_and_mtimes(tmp_path):
    cfg = _cfg(tmp_path)
    write_slices(cfg, cfg.episodes)
    paths = list((tmp_path / ".config").iterdir())
    for path in paths:
        os.utime(path, ns=(10**18, 10**18))
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths}
    updated = _with(cfg, "credits.op_reference", Path("refs/opening.png"))
    updated = _with(updated, "credits.ed_reference", tmp_path / "ending.jpg")

    assert _payloads(updated) == _payloads(cfg)
    write_slices(updated, updated.episodes)

    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in paths} == before


@pytest.mark.parametrize("change", [None, "enabled", "rounds", "model", "already_present",
                                  "partial", "non_script", "malformed"])
def test_only_default_factual_key_introduction_preserves_legacy_mtime(tmp_path, change):
    cfg = _cfg(tmp_path)
    path = slice_path(tmp_path, "script", 2)
    payload = slice_payload(cfg, "script", cfg.episodes[0])
    legacy = json.loads(payload)
    del legacy["llm"]["factual_review_enabled"]
    del legacy["llm"]["factual_repair_rounds"]
    if change == "already_present":
        legacy["llm"]["factual_review_enabled"] = False
        legacy["llm"]["factual_repair_rounds"] = 1
    if change == "partial":
        legacy["llm"]["factual_repair_rounds"] = 1
    if change == "non_script":
        path = slice_path(tmp_path, "translate", 2)
    path.parent.mkdir(exist_ok=True)
    path.write_text("{" if change == "malformed" else json.dumps(legacy), encoding="utf-8")
    os.utime(path, ns=(10**18, 10**18))
    if change == "enabled":
        cfg.llm.factual_review_enabled = False
    elif change == "rounds":
        cfg.llm.factual_repair_rounds = 0
    elif change == "model":
        cfg.llm.model = "changed-model"
    if change in {"enabled", "rounds", "model"}:
        payload = slice_payload(cfg, "script", cfg.episodes[0])
    write_slice(path, payload)
    assert (path.stat().st_mtime_ns == 10**18) is (change in {None, "partial"})
    # Once normalized, an actual option change must invalidate, even back to defaults.
    if change is None:
        cfg.llm.factual_review_enabled = False
        write_slice(path, slice_payload(cfg, "script", cfg.episodes[0]))
        assert path.stat().st_mtime_ns != 10**18


def test_the_episode_token_embeds_this_episodes_config(tmp_path):
    cfg = _cfg(tmp_path)
    data = json.loads(slice_payload(cfg, "ingest", cfg.episodes[0]))
    assert data[EPISODE] == {
        "number": 2,
        "srt": "srt/E02.srt",
        "video": None,
        "op_range": [150.0, 220.0],
        "ed_range": None,
    }


def test_a_per_episode_stage_needs_an_episode(tmp_path):
    with pytest.raises(ValueError):
        slice_payload(_cfg(tmp_path), "ingest", None)


@pytest.mark.parametrize("field", sorted(EXCLUDED))
def test_changing_an_excluded_knob_changes_no_slice(tmp_path, field):
    cfg = _cfg(tmp_path)
    top, _, leaf = field.partition(".")
    current = getattr(getattr(cfg, top), leaf) if leaf else getattr(cfg, top)
    assert _changed(cfg, _with(cfg, field, _bump(current, field))) == set()


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("render.crf", "18", {"render"}),
        ("render.font_size", 60, {"timeline", "render"}),
        ("render.voice", "zh-CN-XiaoxiaoNeural", {"voice"}),
        ("render.rate", "+10%", {"script", "docgen", "voice", "timeline"}),
        ("render.duck_db", -6.0, {"audio"}),
        ("render.fade_out_seconds", 2.0, {"audio", "render"}),
        ("llm.validation_retries", 5, {"script"}),
        ("llm.factual_review_enabled", False, {"script"}),
        ("llm.factual_repair_rounds", 0, {"script"}),
        ("llm.budget_tolerance", 0.2, {"script"}),
        ("llm.model", "gemini-x", {"translate", "script"}),
        ("credits.op_span_min", 30.0, {"ingest"}),
        ("asr.language", "en", {"ingest"}),
        ("ocr.enabled", True, {"ingest"}),
        ("ocr.engine", "vision_rapid", {"ingest"}),
        ("ocr.crop_top", 0.7, {"ingest"}),
        ("ocr.crop_bottom", 0.95, {"ingest"}),
        ("content_check.enabled", True, {"check"}),
        ("content_check.sample_interval", 2.0, {"check"}),
        ("content_check.sensitive_threshold", 0.7, {"check"}),
        ("content_check.adult_threshold", 0.7, {"check"}),
        ("signals.min_gap_seconds", 5.0, {"signals"}),
        ("validate_script.max_beats", 7, {"script"}),
        ("target_seconds", 200.0, {"script"}),
        ("glossary", {"伊月": "伊月君"}, {"ingest", "translate", "script"}),
        ("show", "别的番", {"ingest", "script", "render"}),
    ],
)
def test_a_config_change_reaches_exactly_the_stages_that_read_it(
    tmp_path, field, value, expected
):
    cfg = _cfg(tmp_path)
    assert _changed(cfg, _with(cfg, field, value)) == expected


@pytest.mark.parametrize(
    ("field", "value", "expected"),
    [
        ("validate_script.hold_clip_max_gap_seconds", 4.0, {"script"}),
        ("render.subtitle_soft_max_chars", 30, {"timeline"}),
        ("render.hold_relative_lu", 2, {"audio"}),
        ("render.hold_gain_max_db", 5, {"audio"}),
        ("render.hold_silence_floor_lufs", -42, {"audio"}),
        ("render.hold_fade_seconds", 0.2, {"audio"}),
        ("render.loudness_i", -16, {"audio"}),
        ("render.loudness_tp", -2, {"audio"}),
        ("render.loudness_lra", 9, {"audio"}),
    ],
)
def test_quality_field_affects_its_first_consumer(tmp_path, field, value, expected):
    cfg = _cfg(tmp_path)
    assert _changed(cfg, _with(cfg, field, value)) == expected


def test_an_episode_change_reaches_ingest_and_the_source_video_stages(tmp_path):
    cfg = _cfg(tmp_path)
    moved = cfg.episodes[0].model_copy(update={"op_range": (140.0, 220.0)})
    assert _changed(cfg, cfg.model_copy(update={"episodes": [moved]})) == {
        "ingest",
        "timeline",
        "audio",
        "render",
    }


def test_an_unset_hardsub_leaves_the_episode_slice_byte_identical(tmp_path):
    """hardsub 是后加的字段。没写它（None）的集，切片里不许多出这个键 —— 否则升级之后
    timeline / audio / render 的切片全部被改写，存量集白白整套重跑。"""
    cfg = _cfg(tmp_path)
    data = json.loads(slice_payload(cfg, "render", cfg.episodes[0]))
    assert "hardsub" not in data[EPISODE]


def test_a_declared_hardsub_reaches_ingest(tmp_path):
    cfg = _cfg(tmp_path)
    declared = cfg.episodes[0].model_copy(update={"hardsub": True})
    changed = _changed(cfg, cfg.model_copy(update={"episodes": [declared]}))
    assert "ingest" in changed
    data = json.loads(slice_payload(cfg, "ingest", declared))
    assert data[EPISODE]["hardsub"] is True


def test_slice_paths(tmp_path):
    assert slice_path(tmp_path, "check", 2) == tmp_path / ".config" / "E02.check.json"
    assert slice_path(tmp_path, "script", 2) == tmp_path / ".config" / "E02.script.json"
    assert slice_path(tmp_path, "signals", None) == tmp_path / ".config" / "signals.json"
    with pytest.raises(ValueError):
        slice_path(tmp_path, "script", None)


def test_check_slice_contains_only_content_check_config(tmp_path):
    cfg = _cfg(tmp_path)
    assert json.loads(slice_payload(cfg, "check", cfg.episodes[0])) == {
        "content_check": cfg.content_check.model_dump(mode="json")
    }


def test_a_new_slice_is_backdated_to_epoch_zero(tmp_path):
    path = tmp_path / ".config" / "E02.voice.json"
    write_slice(path, "{}\n")
    assert path.stat().st_mtime_ns == 0


def test_an_unchanged_slice_is_not_touched(tmp_path):
    path = tmp_path / ".config" / "E02.voice.json"
    write_slice(path, "{}\n")
    os.utime(path, ns=(10**18, 10**18))

    write_slice(path, "{}\n")

    assert path.stat().st_mtime_ns == 10**18


def test_a_changed_slice_gets_a_normal_mtime(tmp_path):
    path = tmp_path / ".config" / "E02.voice.json"
    write_slice(path, "{}\n")

    write_slice(path, '{"a": 1}\n')

    assert path.stat().st_mtime_ns > 0
    assert path.read_text(encoding="utf-8") == '{"a": 1}\n'


def test_write_slices_writes_one_file_per_stage_and_episode(tmp_path):
    cfg = _cfg(tmp_path)
    write_slices(cfg, cfg.episodes)
    names = sorted(p.name for p in (tmp_path / ".config").iterdir())
    expected = ["signals.json", *(f"E02.{s}.json" for s in STAGES if s != "signals")]
    assert names == sorted(expected)


def test_registering_another_episode_leaves_this_episodes_slices_alone(tmp_path):
    cfg = _cfg(tmp_path)
    write_slices(cfg, cfg.episodes)
    before = {p.name: p.read_bytes() for p in (tmp_path / ".config").iterdir()}

    cfg.episodes.append(EpisodeConfig(number=11, video=Path("/v/e11.mkv")))
    write_slices(cfg, cfg.episodes)

    after = {p.name: p.read_bytes() for p in (tmp_path / ".config").iterdir()}
    assert {name: after[name] for name in before} == before
    assert "E11.ingest.json" in after


def test_credits_auto_detect_is_excluded_from_stage_slices(tmp_path: Path):
    from tenmin.config import CreditsConfig

    base = _cfg(tmp_path)
    toggled = base.model_copy(update={"credits": CreditsConfig(auto_detect=False)})
    assert "credits.auto_detect" in EXCLUDED
    assert slice_payload(base, "ingest", base.episodes[0]) == slice_payload(
        toggled, "ingest", toggled.episodes[0]
    )
    assert _payloads(base) == _payloads(toggled)


def test_preview_range_only_enters_ingest_slice_when_non_none(tmp_path: Path):
    from tenmin.config import CreditsConfig

    base_cfg = ProjectConfig(
        show="测试",
        slug="demo",
        episodes=[EpisodeConfig(number=1, video=Path("e01.mp4"))],
    ).bind_root(tmp_path)
    ingest_default = json.loads(slice_payload(base_cfg, "ingest", base_cfg.episodes[0]))
    render_default = json.loads(slice_payload(base_cfg, "render", base_cfg.episodes[0]))
    assert "default_preview_range" not in ingest_default["credits"]
    assert "preview_range" not in ingest_default["episode"]
    assert "preview_range" not in render_default["episode"]

    ep_set_cfg = base_cfg.model_copy(
        update={
            "episodes": [
                EpisodeConfig(
                    number=1,
                    video=Path("e01.mp4"),
                    preview_range=(1405.2, 1425.0),
                )
            ]
        }
    )
    assert _changed(base_cfg, ep_set_cfg) == {"ingest"}

    set_cfg = ep_set_cfg.model_copy(
        update={"credits": CreditsConfig(default_preview_range=(1400.0, None))}
    )
    assert _changed(base_cfg, set_cfg) == {"ingest"}

    ingest_set = json.loads(slice_payload(set_cfg, "ingest", set_cfg.episodes[0]))
    timeline_set = json.loads(slice_payload(set_cfg, "timeline", set_cfg.episodes[0]))
    audio_set = json.loads(slice_payload(set_cfg, "audio", set_cfg.episodes[0]))
    render_set = json.loads(slice_payload(set_cfg, "render", set_cfg.episodes[0]))

    assert ingest_set["credits"]["default_preview_range"] == [1400.0, None]
    assert ingest_set["episode"]["preview_range"] == [1405.2, 1425.0]
    assert "preview_range" not in timeline_set["episode"]
    assert "preview_range" not in audio_set["episode"]
    assert "preview_range" not in render_set["episode"]


