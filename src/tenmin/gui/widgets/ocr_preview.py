"""GUI-thread-only full-frame presentation; pixels keep their own round identity."""

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPen
from PySide6.QtWidgets import QLabel, QVBoxLayout, QWidget

from tenmin.gui.ocr_preview import PreviewSnapshot
from tenmin.timecode import format_timestamp

_PASSES = {"vision": "Vision 识别", "rapid": "RapidOCR 复识别"}
_STATUS = {"waiting": "等待 OCR 画面", "no_ocr": "本次未执行画面 OCR",
           "recognizing": "正在识别", "finished": "该轮识别结束",
           "stopping": "正在停止", "stopped": "已停止", "failed": "失败",
           "completed": "任务结束"}


class _PreviewCanvas(QWidget):
    def __init__(self, owner: "OcrPreviewWidget") -> None:
        super().__init__(owner)
        self.owner = owner
        self.setMinimumHeight(150)
        self.setMaximumHeight(240)
        self.setAccessibleName("完整 OCR 观察画面与字幕识别区域")

    def image_rect(self) -> QRectF:
        image = self.owner.image
        if image is None:
            return QRectF()
        scale = min(self.width() / image.width(), self.height() / image.height())
        width, height = image.width() * scale, image.height() * scale
        return QRectF((self.width() - width) / 2, (self.height() - height) / 2,
                      width, height)

    def paintEvent(self, event) -> None:
        painter = QPainter(self)
        try:
            painter.fillRect(self.rect(), QColor("#101820"))
            image = self.owner.image
            metadata = self.owner.snapshot.image
            if image is None or metadata is None:
                return
            rect = self.image_rect()
            painter.drawImage(rect, image, QRectF(image.rect()))
            # Overlay is derived from the IMAGE round, never the latest session round.
            source = metadata.frame.round
            y_scale = rect.height() / source.source_height
            painter.setClipRect(rect)
            area = QRectF(rect.x(), rect.y() + source.crop_y * y_scale,
                          rect.width(), source.crop_height * y_scale)
            painter.fillRect(area, QColor(40, 200, 170, 45))
            painter.setPen(QPen(QColor("#28c8aa"), 2))
            painter.drawRect(area)
            if source.filter_bottom is not None:
                y = rect.y() + source.filter_bottom * y_scale
                painter.setPen(QPen(QColor("#ffcf66"), 2, Qt.PenStyle.DashLine))
                painter.drawLine(rect.left(), y, rect.right(), y)
        finally:
            painter.end()


class OcrPreviewWidget(QWidget):
    """Read-only owned QImage plus paired actual PTS, with stale-round rejection."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.title_label = QLabel("最近处理画面", self)
        self.title_label.setProperty("textRole", "secondary")
        layout.addWidget(self.title_label)
        self.canvas = _PreviewCanvas(self)
        layout.addWidget(self.canvas)
        for name in ("time_label", "status_label", "legend_label", "warning_label"):
            label = QLabel(self)
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            setattr(self, name, label)
            layout.addWidget(label)
        self.legend_label.setProperty("textRole", "secondary")
        self.warning_label.setProperty("textRole", "secondary")
        self.reset()

    def reset(self) -> None:
        """Only the accepted-task owner calls this, never project navigation."""
        self.image: QImage | None = None
        self.snapshot = PreviewSnapshot()
        self._retired: set[str] = set()
        self._ended: set[str] = set()
        self._sealed = False
        self._labels()

    def render(self, snapshot: PreviewSnapshot) -> None:
        old = self.snapshot
        current, incoming = old.round, snapshot.round
        if self._sealed:
            if snapshot.status not in {"stopping", "stopped", "failed", "completed"}:
                return
            snapshot = PreviewSnapshot(current, old.image, snapshot.status, old.warning)
        elif incoming is not None:
            if incoming.token in self._retired:
                return
            if incoming.token in self._ended and snapshot.status == "recognizing":
                return
            if current is not None and incoming != current:
                self._retired.add(current.token)
            candidate = snapshot.image
            # A prior-round image may be retained, but may not replace newer pixels.
            if candidate is not None and candidate.frame.round != incoming:
                self._retired.add(candidate.frame.round.token)
                if old.image is not None:
                    candidate = old.image
            if (candidate is not None and old.image is not None
                    and candidate.frame.round == old.image.frame.round
                    and candidate.frame.index < old.image.frame.index):
                candidate = old.image
            snapshot = PreviewSnapshot(incoming, candidate, snapshot.status, snapshot.warning)
        if snapshot.image is not old.image:
            try:
                pixels = snapshot.image
                self.image = None if pixels is None else QImage(
                    pixels.rgb, pixels.width, pixels.height, pixels.width * 3,
                    QImage.Format.Format_RGB888,
                ).copy()
            except Exception as error:
                snapshot = PreviewSnapshot(snapshot.round, old.image, snapshot.status,
                                           f"预览不可用：{error}")
        self.snapshot = snapshot
        if incoming is not None and snapshot.status in {"finished", "failed", "stopped"}:
            self._ended.add(incoming.token)
        if snapshot.status in {"stopping", "stopped", "failed", "completed"}:
            self._sealed = True
        self._labels()

    def _labels(self) -> None:
        snapshot = self.snapshot
        pixels = snapshot.image
        text = _STATUS.get(snapshot.status, snapshot.status)
        if snapshot.round is None and snapshot.status in {"completed", "failed", "stopped"}:
            text = f"本次未执行画面 OCR · {text}"
        if snapshot.round is not None and snapshot.status == "recognizing":
            if pixels is None:
                text = "等待 OCR 画面"
            text = f"{_PASSES.get(snapshot.round.pass_name, snapshot.round.pass_name)} · {text}"
        self.status_label.setText(text)
        if pixels is None:
            self.time_label.clear()
            self.legend_label.clear()
        else:
            source = pixels.frame.round
            label = _PASSES.get(source.pass_name, source.pass_name)
            last = snapshot.status != "recognizing" or source != snapshot.round
            observed = pixels.observed_pts if pixels.observed_pts is not None else pixels.frame.pts
            time_text = f"{label} · OCR 处理时间 {format_timestamp(observed)}"
            if observed != pixels.frame.pts:
                time_text += f" · 预览画面时间 {format_timestamp(pixels.frame.pts)}"
            self.time_label.setText(time_text + (" · 最后画面" if last else ""))
            legend = "绿色：字幕识别区域（不是 OCR 文字框）"
            if source.filter_bottom is not None:
                legend += "；黄虚线：筛选下沿"
            self.legend_label.setText(legend)
        self.warning_label.setText(snapshot.warning or "")
        self.warning_label.setVisible(bool(snapshot.warning))
        self.canvas.setVisible(pixels is not None)
        self.canvas.update()
