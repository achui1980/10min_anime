"""Main window for the Tenmin desktop GUI."""

from pathlib import Path

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QMainWindow,
    QScrollArea,
    QSplitter,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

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
        self.project_list = ProjectList(ProjectStore(Path("work")), self)
        self.discovery_errors = self.project_list.discovery_errors
        self.project_list.project_selected.connect(self._select_project)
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
        self.project_list.refresh()

    def refresh_projects(self, work_dir: Path) -> None:
        """Refresh the project list and display invalid project configuration errors."""
        self.project_list.store = ProjectStore(work_dir)
        self.project_list.refresh()

    def _project_selection_changed(
        self, current: QListWidgetItem | None, _previous: QListWidgetItem | None
    ) -> None:
        if current is None:
            self._clear_project()

    def _clear_project(self) -> None:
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
        self.settings_label.setText(f"{config.show}\n{record.project_file}")
        for episode in config.episodes:
            card = EpisodeCard(
                episode.number, source_status="已登记" if episode.has_source else "未登记"
            )
            card.artifact_open_requested.connect(self.artifact_open_requested.emit)
            self.episode_layout.insertWidget(self.episode_layout.count() - 1, card)
            self.episode_cards.append(card)
        self.run_panel.set_episodes(episode.number for episode in config.episodes)
        try:
            self.log_panel = LogPanel(config.root / "gui.log", parent=self.log_page)
        except (OSError, UnicodeError) as error:
            self.log_error.setText(f"无法读取日志：{error}")
            self.detail_error.setText(self.log_error.text())
        else:
            self.log_panel.error_occurred.connect(self.log_error.setText)
            self.log_panel.error_occurred.connect(self.detail_error.setText)
            self.log_layout.addWidget(self.log_panel)
