"""Task-owned, latest-only full-frame OCR observation (no Qt/image models)."""

from __future__ import annotations

import math
import re
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from contextvars import copy_context
from dataclasses import dataclass, replace

from tenmin.media_cancel import checkpoint, owned_popen
from tenmin.ocr_observation import OcrFrame, OcrPreviewWarning, OcrRound, OcrRoundEnded

_INTERVAL = 0.5
_DECODE_TIMEOUT = 2.0
_SEEK_EPSILON = 0.0001  # seek/filter rounding only, never a preview acceptance tolerance
_SHOWINFO = re.compile(r"\[Parsed_showinfo_\d+ @ [^\]]+\].*?n:\s*\d+\s+pts:\s*\S+\s+pts_time:(\S+)")


@dataclass(frozen=True)
class PreviewImage:
    frame: OcrFrame
    width: int
    height: int
    rgb: bytes
    observed_pts: float | None = None

    def __post_init__(self) -> None:
        if (not 0 < self.width <= 640 or self.height <= 0
                or len(self.rgb) != self.width * self.height * 3
                or not math.isfinite(self.frame.pts)
                or (self.observed_pts is not None and not math.isfinite(self.observed_pts))):
            raise ValueError("无效的预览 RGB 尺寸、字节或时间")
        object.__setattr__(self, "rgb", memoryview(self.rgb).tobytes())


@dataclass(frozen=True)
class PreviewSnapshot:
    round: OcrRound | None = None
    image: PreviewImage | None = None
    status: str = "waiting"
    warning: str | None = None


class OcrPreviewSession:
    """One lazy copied-context worker, one pending request, one displayed image.

    Decode starts are gated by BOTH the last start and publication. Consequently
    completed images never need another retained image slot to await publication.
    Stop seals immediately; only close joins. No scope-wide cancellation on close.
    """

    def __init__(self, *, decoder: Callable[[OcrFrame], PreviewImage] | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self._decoder = decoder or self._decode
        self._clock = clock
        self._guard = threading.Lock()
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._pending: OcrFrame | None = None
        self._snapshot = PreviewSnapshot()
        self._closed = False
        self._active = False
        self._last_start = self._last_publish = -math.inf
        self._child: subprocess.Popen | None = None
        self._error: BaseException | None = None

    def accept(self, event: object) -> None:
        with self._guard:
            if self._closed:
                return
            if isinstance(event, OcrRound):
                self._snapshot = replace(self._snapshot, round=event, status="recognizing",
                                         warning=None)
                self._active = True
                self._pending = None
                if self._thread is None:
                    try:
                        context = copy_context()
                        self._thread = threading.Thread(target=context.run, args=(self._work,),
                                                        name="tenmin-ocr-preview")
                        self._thread.start()
                    except Exception as error:
                        self._thread = None
                        self._active = False
                        self._warn(str(error))
            elif (isinstance(event, (OcrFrame, OcrRoundEnded, OcrPreviewWarning))
                  and event.round == self._snapshot.round):
                if isinstance(event, OcrFrame) and self._active and math.isfinite(event.pts):
                    self._pending = event
                elif isinstance(event, OcrRoundEnded):
                    self._pending = None
                    self._active = False
                    self._snapshot = replace(self._snapshot, status=event.status)
                elif isinstance(event, OcrPreviewWarning):
                    self._warn(event.message)
            self._wake.set()

    def _warn(self, detail: str) -> None:
        # Called with the guard. Keep original diagnostics, one warning per round.
        if self._snapshot.warning is None:
            self._snapshot = replace(self._snapshot, warning=f"预览不可用：{detail}")

    def poll(self) -> PreviewSnapshot:
        with self._guard:
            return self._snapshot

    def request_stop(self) -> None:
        self._seal("stopping")

    def _seal(self, status: str | None) -> None:
        with self._guard:
            self._closed = True
            self._pending = None
            if status is not None:
                self._snapshot = replace(self._snapshot, status=status)
            elif self._snapshot.status in ("waiting", "recognizing"):
                self._snapshot = replace(self._snapshot, status="finished")
            child = self._child
            self._wake.set()
        # No join or spawn lock on the Stop/UI path. This handle belongs ONLY here.
        if child is not None:
            self._kill(child)

    def close(self) -> None:
        self._seal(None)
        if self._thread is not None:
            self._thread.join()
        if self._error is not None:
            raise self._error

    @staticmethod
    def _kill(child: subprocess.Popen) -> None:
        try:
            if child.poll() is None:
                child.kill()
        except ProcessLookupError:
            pass

    def _work(self) -> None:
        try:
            while True:
                with self._guard:
                    if self._closed:
                        return
                    self._wake.clear()
                    delay = max(self._last_start, self._last_publish) + _INTERVAL - self._clock()
                    frame = self._pending if delay <= 1e-9 else None
                    if frame is not None:
                        self._pending = None
                        self._last_start = self._clock()
                if frame is None:
                    self._wake.wait(max(.001, delay) if self._pending is not None else None)
                    continue
                checkpoint()
                try:
                    image = self._decoder(frame)
                    if image.frame.round != frame.round or image.frame.index != frame.index:
                        raise ValueError("预览图片与观察帧身份不一致")
                    image = replace(image, observed_pts=frame.pts)
                except Exception as error:
                    with self._guard:
                        if (not self._closed and self._active
                                and frame.round == self._snapshot.round):
                            self._warn(str(error))
                    continue
                checkpoint()
                with self._guard:
                    if not self._closed and self._active and frame.round == self._snapshot.round:
                        self._snapshot = replace(self._snapshot, image=image)
                        self._last_publish = self._clock()
        except Exception as error:
            with self._guard:
                self._warn(str(error))
                self._closed = True
                self._pending = None
                self._wake.set()
        except BaseException as error:
            # In particular CancelledError must reach worker.run AFTER thread cleanup.
            with self._guard:
                self._error = error
                self._closed = True
                self._pending = None
                self._wake.set()

    def _decode(self, frame: OcrFrame) -> PreviewImage:
        source = frame.round
        if source.source_width <= 0 or source.source_height <= 0:
            raise ValueError("源画面尺寸无效")
        width = min(640, source.source_width)
        height = max(1, round(source.source_height * width / source.source_width))
        size = width * height * 3
        # copyts preserves decoded PTS; start_at_zero removes only the container
        # start offset, giving the same media-relative axis as Vision. Input seek
        # is merely an optimization. Normal seeks may land on another source frame:
        # retain OCR processing time separately from the decoded preview's showinfo.
        filters = (f"select='gte(t,{frame.pts - _SEEK_EPSILON:.9f})',trim=end_frame=1,"
                   f"scale={width}:{height},format=rgb24,showinfo")
        argv = [source.ffmpeg_path, "-nostdin", "-nostats", "-hide_banner", "-v", "info",
                "-copyts", "-start_at_zero", "-ss", f"{max(0, frame.pts - _SEEK_EPSILON):.9f}",
                "-i", str(source.video), "-map", "0:v:0", "-an", "-sn", "-vf", filters,
                "-frames:v", "1", "-fps_mode", "passthrough", "-f", "rawvideo",
                "-pix_fmt", "rgb24", "-"]
        with owned_popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE) as child:
            with self._guard:
                self._child = child
                closed = self._closed
            if closed:
                self._kill(child)
            raw = bytearray()
            lines: deque[str] = deque(maxlen=30)
            pts: list[float] = []  # at most two: a second showinfo invalidates output
            reader_errors: list[Exception] = []

            def pixels() -> None:
                try:
                    while chunk := child.stdout.read(65536):
                        raw.extend(chunk[:max(0, size + 1 - len(raw))])
                        if len(raw) > size:
                            self._kill(child)
                except (OSError, ValueError) as error:
                    reader_errors.append(error)

            def diagnostics() -> None:
                try:
                    while line := child.stderr.readline(8192):
                        text = line.decode("utf-8", errors="replace")
                        lines.append(text)
                        match = _SHOWINFO.search(text)
                        if match is not None and len(pts) < 2:
                            pts.append(float(match[1]))
                except (OSError, ValueError) as error:
                    reader_errors.append(error)

            readers = [threading.Thread(target=pixels, name="tenmin-preview-rgb"),
                       threading.Thread(target=diagnostics, name="tenmin-preview-stderr")]
            started = []
            timed_out = False
            try:
                for reader in readers:
                    reader.start()
                    started.append(reader)
                try:
                    child.wait(timeout=_DECODE_TIMEOUT)
                except subprocess.TimeoutExpired:
                    timed_out = True
            finally:
                self._kill(child)
                child.wait()
                for reader in started:
                    reader.join()
                with self._guard:
                    self._child = None
            checkpoint()
            detail = "".join(lines)
            if timed_out:
                raise RuntimeError(f"预览解码超过 2 秒：\n{detail}")
            if (child.returncode != 0 or reader_errors or len(raw) != size or len(pts) != 1
                    or not math.isfinite(pts[0])):
                raise ValueError(f"预览输出无效（OCR 处理时间 {frame.pts}，画面时间 {pts}，"
                                 f"RGB {len(raw)}/{size}，退出 {child.returncode}）：\n{detail}")
            return PreviewImage(replace(frame, pts=pts[0]), width, height, raw, frame.pts)
