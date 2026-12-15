"""Development-only native preview. All projects, files and events are synthetic.

Run from the repository root with ``uv run python tests/manual/gui_workbench_preview.py``.
No model or media engine runs; project/artifact writes stay in the temporary store.
"""

import argparse
import signal
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication

from tenmin.gui.episode_service import EpisodeService
from tenmin.gui.main_window import MainWindow
from tenmin.gui.project_store import ProjectStore
from tenmin.pipeline import Paths


class PreviewPool:
    """Hold real GUI workers; run only the offline fake coroutine when requested."""

    def __init__(self):
        self.workers = []

    def start(self, worker):
        self.workers.append(worker)

    def drain(self):
        while self.workers:
            self.workers.pop(0).run()

    def cancel(self):
        for worker in self.workers:
            worker.request_stop()
        self.drain()


async def synthetic_pipeline(_cfg, _provider, **kwargs):
    reporter = kwargs["reporter"]
    for stage in ("ingest", "signals", "translate", "script", "docgen", "voice",
                  "timeline", "audio", "render"):
        reporter.stage_done(stage)
    return []


@contextmanager
def preview_window(state="ready", width=1200, height=820, large_font=False):
    """Keep the temporary store and fake resource boundaries alive until exit."""
    pool = PreviewPool()
    with (
        TemporaryDirectory(prefix="tenmin-synthetic-preview-") as temporary,
        patch("tenmin.gui.pipeline_controller.default_pool", return_value=pool),
        patch("tenmin.gui.pipeline_controller.build_provider", return_value=None),
        patch("tenmin.gui.pipeline_controller.build_tts_engine", return_value=None),
        patch("tenmin.gui.pipeline_controller.run_pipeline", synthetic_pipeline),
    ):
        root = Path(temporary)
        if state != "empty":
            record = ProjectStore(root).create(
                slug="a-very-long-synthetic-anime-project-slug-for-native-preview",
                show="这是一个很长的中文番剧名称：十分钟看番剧工作台合成事件视觉验收特别篇",
            )
            source = root / ("很长的可编辑片源目录名" * 4) / "第10集 · 合成视频占位文件.mp4"
            source.parent.mkdir()
            source.touch()
            for number in range(1, 25):
                EpisodeService(record.project_file).register(episode=number, video=source)
            paths = Paths(record.project_file.parent)
            for path in (paths.video(10), paths.subtitles(10), paths.narration(10),
                         paths.script(10), paths.check_dir(10) / "report.html"):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("合成占位文件，不是真实产物。", encoding="utf-8")
        window = MainWindow(root)
        window.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        window.setWindowTitle("Tenmin · 合成事件视觉验收")
        if large_font:
            font = QFont(window.font())
            font.setPixelSize(18)
            window.setFont(font)
            # Existing styled descendants can retain their polished font. Exercise
            # genuinely larger controls, not just a changed root QFont.
            window.setStyleSheet(window.styleSheet() + "\nQWidget { font-size: 18px; }")
        window.resize(width, height)
        if state != "empty":
            window.project_list.list_widget.setCurrentRow(0)
            window.production_panel.video_edit.setText(str(source))
            window.production_panel.episode_spin.setValue(10)
            if state != "ready":
                window.production_panel.start_button.click()
                events = pool.workers[0].signals
                events.stage_skipped.emit("ingest")
                events.stage_done.emit("signals")
                events.stage_started.emit("script")
                events.substep.emit("script", 2, 5, "合成事件：等待模型响应，不会调用模型")
                if state == "success":
                    pool.drain()
                elif state == "failed":
                    # The worker emits the genuine failure terminal, then cleanup.
                    async def fail(_cfg, _provider, **_kwargs):
                        raise ValueError("合成错误：模型服务暂不可用，请查看日志后重试。")
                    with patch("tenmin.gui.pipeline_controller.run_pipeline", fail):
                        pool.drain()
        window.controller.stop_requested.connect(lambda: QTimer.singleShot(0, pool.drain))
        try:
            yield window
        finally:
            pool.cancel()
            window.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", choices=["ready", "running", "success", "failed", "empty"],
                        default="ready")
    parser.add_argument("--width", type=int, default=1200)
    parser.add_argument("--height", type=int, default=820)
    parser.add_argument("--large-font", action="store_true")
    args = parser.parse_args()
    app = QApplication.instance() or QApplication(sys.argv[:1])
    signal.signal(signal.SIGTERM, lambda *_: app.quit())
    heartbeat = QTimer()
    heartbeat.timeout.connect(lambda: None)  # Let Python handle SIGTERM; never advances progress.
    heartbeat.start(250)
    with preview_window(args.state, args.width, args.height, args.large_font) as window:
        window.show()
        return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
