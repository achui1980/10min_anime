"""按阶段的配置切片：每个阶段只对「它真正读到的那部分配置」敏感。

切片是解析后的配置（model_dump(mode="json")，sort_keys），所以修改 YAML 注释、
键的顺序或显式写出默认值，不会触发重跑。每集只放本集的 EpisodeConfig。

改 STAGE_FIELDS 时：拿不准就多挂；LLM 阶段逐字段核对以免多付调用费用；
EXCLUDED 收运维旋钮与仅导入使用的字段。此模块不 import pipeline，以免形成循环。
"""

from __future__ import annotations

import json
import os
from collections.abc import Sequence
from hashlib import sha256
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from tenmin import atomic
from tenmin.config import EpisodeConfig, ProjectConfig

SLICE_DIR = ".config"

# 本集的 EpisodeConfig（number / srt / video / op_range / ed_range，以及显式写了的 hardsub）。
EPISODE = "episode"

# signals 全局执行且配置不含集号；ingest 虽也全局执行，却依赖每集的输入。
PROJECT_LEVEL_STAGES = frozenset({"signals"})

# 键顺序跟 pipeline.CLI_STAGES 一致。events 和 alignment 按输入摘要复用，无独立配置切片。
STAGE_FIELDS: dict[str, tuple[str, ...]] = {
    "ingest": ("locale", "ingest", "credits", "asr", "ocr", "glossary", "show", EPISODE),
    # 翻译只读取术语表、provider 构造参数；对白轨是它的上游数据输入。
    "translate": (
        "glossary",
        "llm.provider",
        "llm.model",
        "llm.base_url",
        "llm.thinking",
        "llm.temperature",
        "llm.max_output_tokens",
    ),
    "signals": ("signals",),
    "events": (),
    "script": (
        "llm",
        "validate_script",
        "target_seconds",
        "mode",
        "glossary",
        "aliases",
        "show",
        "render.rate",
        "speaker_labels",
    ),
    "docgen": ("render.rate",),
    "voice": ("render.voice", "render.rate"),
    "alignment": (),
    "timeline": (
        "render.font_size",
        "render.subtitle_font_name",
        "render.width",
        "render.height",
        "render.subtitle_max_lines",
        "render.subtitle_min_seconds",
        "render.subtitle_soft_max_chars",
        "render.drift_tolerance",
        "render.rate",
        EPISODE,
    ),
    "audio": (
        "render.duck_db",
        "render.fade_out_seconds",
        "render.outro_card_seconds",
        "render.audio_codec",
        "render.audio_bitrate",
        "render.limiter_ceiling",
        "render.hold_relative_lu",
        "render.hold_gain_max_db",
        "render.hold_silence_floor_lufs",
        "render.hold_fade_seconds",
        "render.loudness_i",
        "render.loudness_tp",
        "render.loudness_lra",
        EPISODE,
    ),
    "render": (
        "render.video_encoder",
        "render.width",
        "render.height",
        "render.crf",
        "render.preset",
        "render.tune",
        "render.videotoolbox_bitrate",
        "render.fade_out_seconds",
        "render.outro_card_seconds",
        "render.outro_message",
        "render.outro_font_name",
        "render.font_size",
        "render.subtitle_font_name",
        "show",
        EPISODE,
    ),
    "check": ("content_check",),
}

# 运维旋钮与仅导入使用的字段；语义重试与预算返工次数影响采纳的稿子，不在这里。
EXCLUDED: frozenset[str] = frozenset(
    {
        "slug",
        "animeko_subject",
        "events.enabled",  # 写稿新鲜度由本次生效的事件内容决定，含命令行显式启用。
        # timeline 另记实际消费的绑定及连贯性参数，关闭时不改变旧切片。
        "alignment.enabled",
        "alignment.max_backtrack_seconds",
        "credits.op_reference",
        "credits.ed_reference",
        "credits.op_length",
        "credits.auto_detect",
        "llm.timeout_seconds",
        "llm.read_timeout_seconds",
        "llm.total_timeout_seconds",
        "llm.transport_max_attempts",
        "llm.max_attempts",
        "llm.script_concurrency",
        "render.tts_max_attempts",
        "render.tts_concurrency",
        "render.tts_proxy",
        "render.tts_connect_timeout",
        "render.tts_receive_timeout",
        "render.tts_chunk_timeout_seconds",
        "render.ffmpeg_path",
        "render.ffprobe_path",
    }
)

_SUBCONFIGS = frozenset(
    name
    for name, field in ProjectConfig.model_fields.items()
    if isinstance(field.annotation, type) and issubclass(field.annotation, BaseModel)
)


def _episode_payload(episode: EpisodeConfig, *, stage: str) -> dict[str, Any]:
    """本集配置的切片内容。`hardsub` 没写（None）时整个键不出现；`preview_range` 仅在非空时进 ingest。

    EPISODE 记号挂在 ingest、timeline、audio、render 四个阶段上。hardsub 是后加的字段，
    如果 None 也照常写成 `"hardsub": null`，升级之后每一集这四份切片都会多出一行而被改写，
    于是 timeline / audio / render 对全部存量集整套重跑（它们压根不读这个字段）。省掉
    None 让没用这个字段的项目切片逐字节不变；真写了 true/false 时它照常进切片，而 EPISODE
    记号同时挂在 timeline / audio / render 的切片上，所以这一集的 ingest 与这三个阶段都会
    跟着重跑（后三个是陪跑，代价就是这一集一次）。「跟随项目级 ocr.enabled」那一半由
    ingest 切片里的 ocr 子配置负责。`preview_range` 只由 ingest 读取并固化到对白轨，
    因此其它三个阶段一律剥除该键，避免写回预告区间时连带触发成片重渲染。
    """
    dumped = episode.model_dump(mode="json")
    if episode.hardsub is None:
        del dumped["hardsub"]
    if episode.preview_range is None or stage != "ingest":
        del dumped["preview_range"]
    if episode.exclude_ranges is None or stage != "ingest":
        del dumped["exclude_ranges"]
    return dumped


def slice_path(root: Path, stage: str, episode: int | None) -> Path:
    """项目级阶段写 `.config/<stage>.json`，其余写 `.config/E{NN}.<stage>.json`。"""
    if stage in PROJECT_LEVEL_STAGES:
        return Path(root) / SLICE_DIR / f"{stage}.json"
    if episode is None:
        raise ValueError(f"{stage} 阶段的配置切片是按集的，必须给集号")
    return Path(root) / SLICE_DIR / f"E{episode:02d}.{stage}.json"


def slice_payload(cfg: ProjectConfig, stage: str, episode: EpisodeConfig | None) -> str:
    """序列化这个阶段读到的解析后配置，格式稳定且保留 Unicode。"""
    dumped = cfg.model_dump(mode="json", exclude={"episodes"})
    if cfg.llm.factual_reviewer is None:
        del dumped["llm"]["factual_reviewer"]
    data: dict[str, Any] = {}
    for entry in STAGE_FIELDS[stage]:
        if entry == EPISODE:
            if episode is None:
                raise ValueError(f"{stage} 阶段的切片含本集配置，必须给 episode")
            data[EPISODE] = _episode_payload(episode, stage=stage)
        elif "." in entry:
            top, leaf = entry.split(".", 1)
            data.setdefault(top, {})[leaf] = dumped[top][leaf]
        elif entry in _SUBCONFIGS:
            data[entry] = {
                key: value
                for key, value in dumped[entry].items()
                if f"{entry}.{key}" not in EXCLUDED
            }
        else:
            data[entry] = dumped[entry]
    if not cfg.speaker_labels.enabled:
        data.pop("speaker_labels", None)
    if "credits" in data and isinstance(data["credits"], dict):
        if cfg.credits.default_preview_range is None:
            data["credits"].pop("default_preview_range", None)
        if not cfg.credits.exclude_ranges:
            data["credits"].pop("exclude_ranges", None)
    return json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def write_slice(path: Path, payload: str) -> None:
    """逐字节不变就保住 mtime；新建切片回填 epoch 0，避免升级重跑旧产物。

    升级前已改但尚未运行的配置在首次生成切片时不会失效旧产物，需 --force。
    删除 .config 后重建切片同样回填 epoch 0。
    """
    existed = path.exists()
    preserved = None
    if existed and path.name.endswith(".script.json"):
        # Only backfill newly introduced defaults, never hide an actual setting change.
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            new = json.loads(payload)
            defaults = {"factual_review_enabled": True, "factual_repair_rounds": 1}
            missing = defaults.keys() - old["llm"].keys()
            if missing and all(
                type(new["llm"][key]) is type(defaults[key])
                and new["llm"][key] == defaults[key] for key in missing
            ):
                old["llm"].update({key: defaults[key] for key in missing})
                if old == new:
                    stat = path.stat()
                    preserved = (stat.st_atime_ns, stat.st_mtime_ns)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
    if atomic.write_text_if_changed(path, payload):
        if not existed:
            os.utime(path, ns=(0, 0))
        elif preserved is not None:
            os.utime(path, ns=preserved)


def write_slices(cfg: ProjectConfig, episodes: Sequence[EpisodeConfig]) -> None:
    """项目级阶段写一份，其余阶段按传入的集各写一份。"""
    for stage, fields in STAGE_FIELDS.items():
        if not fields:
            continue
        if stage in PROJECT_LEVEL_STAGES:
            write_slice(slice_path(cfg.root, stage, None), slice_payload(cfg, stage, None))
            continue
        for episode in episodes:
            write_slice(
                slice_path(cfg.root, stage, episode.number),
                slice_payload(cfg, stage, episode),
            )


def stamp_path(root: Path, stage: str) -> Path:
    """全局阶段（ingest / signals）「上次跑完」的戳子。判据见 pipeline._is_fresh_stamped。"""
    return Path(root) / SLICE_DIR / f"{stage}.done"


def output_digests(outputs: Sequence[Path]) -> dict[str, str]:
    """按路径记录产物的字节身份，避免恢复旧备份时旧戳子掩盖变更。"""
    return {str(path): sha256(path.read_bytes()).hexdigest() for path in outputs}


def invalidate_stamp(path: Path) -> None:
    """开跑前留下不完整标记；失败后不能退回按产物 mtime 判新鲜。"""
    atomic.write_text(path, "")


def touch_stamp(path: Path, outputs: Sequence[Path]) -> None:
    """阶段成功跑完后原子落盘产物身份；mtime 记录这次运行完成的时间。"""
    atomic.write_text(path, json.dumps(output_digests(outputs), sort_keys=True) + "\n")
