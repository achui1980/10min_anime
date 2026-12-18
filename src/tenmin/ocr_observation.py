"""Opt-in task-local OCR metadata. Sinks must be nonblocking; no images or GUI."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4


@dataclass(frozen=True)
class OcrRound:
    token: str
    video: Path
    pass_name: str
    source_width: int
    source_height: int
    crop_y: int
    crop_height: int
    filter_bottom: float | None
    ffmpeg_path: str


@dataclass(frozen=True)
class OcrFrame:
    round: OcrRound
    index: int
    pts: float


@dataclass(frozen=True)
class OcrRoundEnded:
    round: OcrRound
    status: str


@dataclass(frozen=True)
class OcrPreviewWarning:
    round: OcrRound
    message: str


_sink: ContextVar[Callable[[object], None] | None] = ContextVar("ocr_observer", default=None)


@contextmanager
def observe_ocr(sink: Callable[[object], None]) -> Iterator[None]:
    token = _sink.set(sink)
    try:
        yield
    finally:
        _sink.reset(token)


def observation_enabled() -> bool:
    return _sink.get() is not None


def publish_ocr(event: object) -> None:
    sink = _sink.get()
    if sink is not None and isinstance(
        event, (OcrRound, OcrFrame, OcrRoundEnded, OcrPreviewWarning),
    ):
        try:
            sink(event)
        except Exception:
            pass  # Observation must not change recognition; BaseException escapes.


@contextmanager
def _ocr_round(
    video: Path, pass_name: str, width: int, height: int,
    crop_height: int, crop_bottom: float | None, ffmpeg_path: str,
) -> Iterator[OcrRound | None]:
    if not observation_enabled():
        yield None
        return
    round = OcrRound(uuid4().hex, video, pass_name, width, height,
                     height - crop_height, crop_height,
                     None if crop_bottom is None else height * crop_bottom, ffmpeg_path)
    status = "failed"
    try:
        publish_ocr(round)
        yield round
        status = "finished"
    except (asyncio.CancelledError, KeyboardInterrupt):
        status = "stopped"
        raise
    finally:
        publish_ocr(OcrRoundEnded(round, status))
