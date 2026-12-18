"""Real paint, RGB ownership and round identity contracts."""

from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtGui import QColor

from tenmin.gui.ocr_preview import PreviewImage, PreviewSnapshot
from tenmin.ocr_observation import OcrFrame, OcrRound


def snapshot(token="vision", pass_name="vision", pts=1.37, index=1):
    round = OcrRound(token, Path("synthetic.mp4"), pass_name, 320, 180,
                     140, 40, 170, "ffmpeg")
    return PreviewSnapshot(round, PreviewImage(OcrFrame(round, index, pts), 320, 180,
                                               bytes([20, 40, 60]) * (320 * 180)),
                           "recognizing")


def widget(qtbot):
    from tenmin.gui.widgets.ocr_preview import OcrPreviewWidget

    result = OcrPreviewWidget()
    qtbot.addWidget(result)
    return result


def test_frame_and_actual_time_are_rendered_together(qtbot):
    view = widget(qtbot)
    assert "等待 OCR 画面" in view.status_label.text()
    assert not view.time_label.text() and view.image is None
    value = snapshot()
    view.render(value)
    assert "Vision 识别" in view.time_label.text()
    assert "00:01.370" in view.time_label.text()
    assert (view.image.width(), view.image.height()) == (320, 180)
    view.image.setPixelColor(0, 0, QColor("red"))
    assert value.image.rgb[:3] == bytes([20, 40, 60])
    view.render(replace(value, image=None, status="no_ocr", round=None))
    assert "本次未执行画面 OCR" in view.status_label.text()
    assert view.image is None and not view.time_label.text()


def test_round_without_pixels_waits_without_inventing_time(qtbot):
    view = widget(qtbot)
    view.render(replace(snapshot(), image=None))
    assert "等待 OCR 画面" in view.status_label.text()
    assert "Vision 识别" in view.status_label.text()
    assert not view.time_label.text() and view.image is None


def test_progress_time_and_seeked_preview_time_are_labeled_honestly(qtbot):
    view = widget(qtbot)
    value = snapshot(pts=.4)
    value = replace(value, image=replace(value.image, observed_pts=.25))
    view.render(value)
    text = view.time_label.text()
    assert "OCR 处理时间 00:00:00.250" in text
    assert "预览画面时间 00:00:00.400" in text
    assert view.image is not None


@pytest.mark.parametrize("size,rect,crop_y,bottom_y", [
    ((400, 300), (0, 37.5, 400, 225), 212, 250),
    ((240, 300), (0, 82.5, 240, 135), 187, 210),
])
def test_letterbox_and_overlay_paint_inside_image(qtbot, size, rect, crop_y, bottom_y):
    view = widget(qtbot)
    value = snapshot()
    view.render(value)
    canvas = view.canvas
    canvas.setFixedSize(*size)
    view.show()
    qtbot.wait(10)
    actual = canvas.image_rect()
    assert (actual.x(), actual.y(), actual.width(), actual.height()) == rect
    pixels = canvas.grab().toImage()
    scale = pixels.width() / canvas.width()  # native Retina grabs use physical pixels
    def color(x, y):
        return pixels.pixelColor(round(x * scale), round(y * scale)).name()

    assert color(50, 10) == "#101820"
    assert color(50, 120) == "#14283c"
    assert color(50, crop_y) != "#14283c"
    assert color(50, bottom_y) != "#14283c"
    assert view.image.pixelColor(50, 170).name() == "#14283c"
    assert value.image.rgb == bytes([20, 40, 60]) * (320 * 180)
    assert "字幕识别区域" in view.legend_label.text()
    assert "筛选下沿" in view.legend_label.text()


def test_new_round_never_relabels_prior_image_and_old_round_cannot_return(qtbot):
    view = widget(qtbot)
    first = snapshot(pts=90)
    view.render(first)
    rapid = snapshot("rapid", "rapid", .4)
    view.render(replace(rapid, image=first.image))
    assert "Vision 识别" in view.time_label.text()
    assert "01:30.000" in view.time_label.text()
    assert "最后画面" in view.time_label.text()
    view.render(rapid)
    assert "RapidOCR 复识别" in view.time_label.text()
    assert "00:00.400" in view.time_label.text()
    view.render(first)
    assert "00:00.400" in view.time_label.text()
    view.render(replace(rapid, status="finished"))
    assert "最后画面" in view.time_label.text()
    assert "正在识别" not in view.status_label.text()


def test_first_poll_of_new_round_can_show_prior_round_owned_pixels(qtbot):
    view = widget(qtbot)
    first = snapshot(pts=90)
    rapid = snapshot("rapid", "rapid", .4)
    view.render(replace(rapid, image=first.image))
    assert view.image is not None
    assert "Vision 识别" in view.time_label.text()
    assert "01:30.000" in view.time_label.text()
    assert "最后画面" in view.time_label.text()


def test_new_round_overlay_uses_prior_pixels_geometry_until_replaced(qtbot):
    view = widget(qtbot)
    first = snapshot(pts=90)
    view.render(first)
    rapid = replace(snapshot("rapid", "rapid", .4).round, crop_y=10,
                    crop_height=170, filter_bottom=20)
    view.render(PreviewSnapshot(rapid, first.image, "recognizing"))
    view.canvas.setFixedSize(320, 180)
    view.show()
    pixels = view.canvas.grab().toImage()
    scale = pixels.width() / view.canvas.width()
    assert pixels.pixelColor(round(50 * scale), round(20 * scale)).name() == "#14283c"
    assert pixels.pixelColor(round(50 * scale), round(140 * scale)).name() != "#14283c"


@pytest.mark.parametrize("status,text", [("stopping", "正在停止"),
    ("stopped", "已停止"), ("failed", "失败"), ("finished", "结束")])
def test_stop_terminal_seal_pixels_but_update_status(qtbot, status, text):
    view = widget(qtbot)
    first = snapshot()
    view.render(first)
    view.render(replace(first, status=status, warning="预览不可用：测试"))
    view.render(snapshot(pts=9, index=2))
    assert "00:01.370" in view.time_label.text()
    assert text in view.status_label.text()
    assert "预览不可用" in view.warning_label.text()
