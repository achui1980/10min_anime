"""Main window for the Tenmin desktop GUI."""

from pathlib import Path

from PySide6.QtCore import QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from tenmin.gui.artifacts import find_artifacts
from tenmin.gui.pipeline_controller import PipelineController
from tenmin.gui.project_store import ProjectRecord, ProjectStore
from tenmin.gui.widgets.episode_list import EpisodeCard
from tenmin.gui.widgets.log_panel import LogPanel
from tenmin.gui.widgets.project_list import ProjectList
from tenmin.gui.widgets.run_panel import RunPanel


class MainWindow(QMainWindow):
    """Top-level Tenmin application window."""

    artifact_open_requested = Signal(object)

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Tenmin")
        self.controller = PipelineController(self)
        self._record: ProjectRecord | None = None
        self._states: dict[tuple[Path, int], tuple[str, str]] = {}
        self.project_list = ProjectList(ProjectStore(Path("work")), self)
        self.discovery_errors = self.project_list.discovery_errors
        self.project_list.project_selected.connect(self._select_project)
        self.project_list.trash_requested.connect(self._trash_project)
        self.detail_tabs = QTabWidget(self)
        self.episodes_page = QWidget(self)
        episodes_layout = QHBoxLayout(self.episodes_page)
        self.episode_container = QWidget(self.episodes_page)
        self.episode_layout = QVBoxLayout(self.episode_container)
        self.episode_layout.addStretch()
        scroll = QScrollArea(self.episodes_page)
        scroll.setWidgetResizable(True)
        scroll.setWidget(self.episode_container)
        episodes_layout.addWidget(scroll, 1)
        self.run_panel = RunPanel(parent=self.episodes_page)
        self.run_panel.start_requested.connect(self._start_run)
        self.run_panel.stop_requested.connect(self.controller.stop)
        episodes_layout.addWidget(self.run_panel)
        self.detail_tabs.addTab(self.episodes_page, "剧集")
        self.settings_label = QLabel("请选择项目", self)
        self.settings_label.setWordWrap(True)
        self.detail_tabs.addTab(self.settings_label, "项目设置")
        self.log_page = QWidget(self)
        self.log_layout = QVBoxLayout(self.log_page)
        self.log_error = QLabel(self.log_page)
        self.log_error.setWordWrap(True)
        self.log_layout.addWidget(self.log_error)
        self.log_panel: LogPanel | None = None
        self.detail_tabs.addTab(self.log_page, "日志")
        self.episode_cards: list[EpisodeCard] = []
        self.detail_error = QLabel(self)
        self.detail_error.setWordWrap(True)
        detail = QWidget(self)
        detail_layout = QVBoxLayout(detail)
        detail_layout.addWidget(self.detail_error)
        detail_layout.addWidget(self.detail_tabs)
        splitter = QSplitter(self)
        splitter.addWidget(self.project_list)
        splitter.addWidget(detail)
        splitter.setStretchFactor(1, 1)
        self.setCentralWidget(splitter)
        self.project_list.list_widget.currentItemChanged.connect(self._project_selection_changed)
        self.artifact_open_requested.connect(self._open_artifact)
        self.controller.running_changed.connect(self._running_changed)
        self.controller.stage_started.connect(self._stage_started)
        self.controller.stage_skipped.connect(lambda stage: self._log(f"跳过阶段：{stage}"))
        self.controller.stage_done.connect(lambda stage: self._log(f"完成阶段：{stage}"))
        self.controller.substep.connect(
            lambda stage, current, total, label: self._log(f"{stage} {current}/{total}：{label}")
        )
        self.controller.episode_started.connect(
            lambda number, index, total: self._log(f"开始第 {number} 集 ({index}/{total})")
        )
        self.controller.episode_done.connect(
            lambda number, index, total: self._log(f"完成第 {number} 集 ({index}/{total})")
        )
        self.controller.succeeded.connect(self._succeeded)
        self.controller.failed.connect(self._failed)
        self.controller.rejected.connect(self.detail_error.setText)
        self.controller.stopped.connect(self._stopped)
        self.project_list.refresh()

    def refresh_projects(self, work_dir: Path) -> None:
        """Refresh the project list and display invalid project configuration errors."""
        self.project_list.store = ProjectStore(work_dir)
        self.project_list.refresh()

    def _trash_project(self, record: ProjectRecord) -> None:
        answer = QMessageBox.question(
            self,
            "移至废纸篓",
            f"确定将项目 {record.slug} 移至废纸篓吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            self.project_list.store.move_to_trash(record.project_file.parent, confirmed=True)
        except (OSError, RuntimeError, ValueError) as error:
            self.detail_error.setText(f"无法移动项目到废纸篓：{error}。请检查权限后重试。")
            return
        self.project_list.refresh()

    def _project_selection_changed(
        self, current: QListWidgetItem | None, _previous: QListWidgetItem | None
    ) -> None:
        if current is None:
            self._clear_project()

    def _clear_project(self) -> None:
        self._record = None
        for card in self.episode_cards:
            self.episode_layout.removeWidget(card)
            card.deleteLater()
        self.episode_cards.clear()
        self.run_panel.set_episodes([])
        self.settings_label.setText("请选择项目")
        self.detail_error.clear()
        self.log_error.clear()
        if self.log_panel is not None:
            self.log_layout.removeWidget(self.log_panel)
            self.log_panel.deleteLater()
            self.log_panel = None

    def _select_project(self, record: ProjectRecord) -> None:
        self._clear_project()
        try:
            config = self.project_list.store.load(record)
        except (OSError, ValueError) as error:
            self.detail_error.setText(f"无法加载项目：{error}")
            return
        self._record = record
        self.settings_label.setText(f"{config.show}\n{record.project_file}")
        self._populate_cards(config)
        self.run_panel.set_episodes(episode.number for episode in config.episodes)
        self._running_changed(self.controller.running)
        try:
            self.log_panel = LogPanel(config.root / "gui.log", parent=self.log_page)
        except (OSError, UnicodeError) as error:
            self.log_error.setText(f"无法读取日志：{error}")
            self.detail_error.setText(self.log_error.text())
        else:
            self.log_panel.error_occurred.connect(self.log_error.setText)
            self.log_panel.error_occurred.connect(self.detail_error.setText)
            self.log_layout.addWidget(self.log_panel)

    def _populate_cards(self, config) -> None:
        for card in self.episode_cards:
            self.episode_layout.removeWidget(card)
            card.deleteLater()
        self.episode_cards.clear()
        for episode in config.episodes:
            state, error = self._states.get(
                (self._record.project_file, episode.number), ("尚无运行记录", "")
            )
            artifacts = find_artifacts(config, episode.number)
            card = EpisodeCard(
                episode.number, source_status="已登记" if episode.has_source else "未登记",
                run_state=state, error_summary=error, **vars(artifacts),
            )
            card.artifact_open_requested.connect(self.artifact_open_requested.emit)
            self.episode_layout.insertWidget(self.episode_layout.count() - 1, card)
            self.episode_cards.append(card)

    def _refresh_cards(self) -> None:
        if self._record is None:
            return
        try:
            config = self.project_list.store.load(self._record)
            self._populate_cards(config)
            current = self.run_panel.episode_combo.currentData()
            self.run_panel.set_episodes(episode.number for episode in config.episodes)
            index = self.run_panel.episode_combo.findData(current)
            if index >= 0:
                self.run_panel.episode_combo.setCurrentIndex(index)
        except (OSError, ValueError) as error:
            self.detail_error.setText(f"无法重新加载项目：{error}")

    def _running_changed(self, running: bool) -> None:
        self.run_panel.set_running(running)
        self.run_panel.episode_combo.setEnabled(not running)
        self.run_panel.force_checkbox.setEnabled(not running)
        for checkbox in self.run_panel.stage_checkboxes.values():
            checkbox.setEnabled(not running)
        self.project_list.create_button.setEnabled(not running)
        self.project_list.trash_button.setEnabled(
            not running and self.project_list.list_widget.currentItem() is not None
        )

    def _start_run(self, episode, stages, force) -> None:
        if self._record is None:
            return
        if self.controller.start_project_run(self._record.project_file, episode, stages, force):
            self._set_state("运行中")
            self._log("开始运行")

    def _set_state(self, state: str, error: str = "") -> None:
        if self.controller.project_file is not None and self.controller.episode is not None:
            self._states[(self.controller.project_file, self.controller.episode)] = (state, error)
            self._refresh_cards()

    def _stage_started(self, stage: str) -> None:
        self._set_state(f"运行中：{stage}")
        self._log(f"开始阶段：{stage}")

    def _log(self, message: str) -> None:
        if self.controller.project_file is None:
            return
        try:
            if self._record and self._record.project_file == self.controller.project_file:
                if self.log_panel is not None:
                    self.log_panel.append(message)
            else:
                log_path = self.controller.project_file.parent / "gui.log"
                with log_path.open("a", encoding="utf-8") as stream:
                    stream.write(message + "\n")
        except (OSError, UnicodeError) as error:
            self.log_error.setText(f"无法写入日志：{error}")

    def _succeeded(self, outcome) -> None:
        if "check" in outcome.stages and outcome.episode not in outcome.check_results:
            state = "完成（检查未成功）"
        elif outcome.warnings:
            state = "完成（有警告）"
        else:
            state = "成功"
        self._set_state(state)
        self._log(f"运行{state}")
        for warning in outcome.warnings:
            self._log(f"警告：{warning}")

    def _failed(self, message: str) -> None:
        self.detail_error.setText(message)
        self._set_state("失败", message)
        self._log(message)

    def _stopped(self) -> None:
        self._set_state("已停止")
        self._log("运行已停止")

    def _open_artifact(self, path: Path) -> None:
        path = Path(path)
        if not path.is_file() or not QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(path.resolve()))
        ):
            self.detail_error.setText(f"无法打开文件：{path}")
