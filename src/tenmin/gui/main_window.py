"""Main window for the Tenmin desktop GUI."""

from dataclasses import replace
from pathlib import Path
from time import monotonic

from PySide6.QtCore import Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import PushButton, TransparentPushButton

from tenmin.gui.artifacts import find_artifacts
from tenmin.gui.config_form import CommonConfigForm
from tenmin.gui.episode_dialog import EpisodeDialog
from tenmin.gui.episode_service import EpisodeService
from tenmin.gui.fluent import initialize_fluent
from tenmin.gui.import_preview_worker import ImportPreviewWorker
from tenmin.gui.ocr_preview import PreviewSnapshot
from tenmin.gui.pipeline_controller import PipelineController
from tenmin.gui.project_store import ProjectRecord, ProjectStore
from tenmin.gui.project_wizard import ProjectWizard
from tenmin.gui.run_state import RunContext, RunState
from tenmin.gui.theme import apply_workbench_theme, enable_action_focus
from tenmin.gui.widgets.episode_list import EpisodeCard
from tenmin.gui.widgets.log_panel import LogPanel
from tenmin.gui.widgets.navigation import WorkbenchNavigation
from tenmin.gui.widgets.production_panel import ProductionPanel
from tenmin.gui.widgets.project_list import ProjectList
from tenmin.gui.widgets.run_panel import RunPanel
from tenmin.gui.widgets.task_status import TaskStatusPanel
from tenmin.importer import render_preview


class MainWindow(QMainWindow):
    """Top-level Tenmin application window."""

    artifact_open_requested = Signal(object)

    def __init__(self, work_dir: Path = Path("work")) -> None:
        super().__init__()
        initialize_fluent()
        self.setWindowTitle("Tenmin")
        self.resize(1200, 820)
        self.setMinimumSize(1000, 700)
        self.controller = PipelineController(self)
        self.task_state = RunState()
        self._preview_context: RunContext | None = None
        self._preview_last_change = float("-inf")
        self._preview_frozen = False
        self._record: ProjectRecord | None = None
        self._states: dict[tuple[Path, int], tuple[str, str]] = {}
        self.work_dir = Path(work_dir)
        self.import_thread: ImportPreviewWorker | None = None
        self._import_preview_active = False
        self._import_service: EpisodeService | None = None
        self._close_after_worker_finished = False
        self._selection_generation = 0
        self._import_generation = 0
        self.project_list = ProjectList(ProjectStore(self.work_dir), self)
        self.discovery_errors = self.project_list.discovery_errors
        self.project_list.project_selected.connect(self._select_project)
        self.project_list.create_requested.connect(self._create_project)
        self.project_list.trash_requested.connect(self._trash_project)
        self.navigation = WorkbenchNavigation(self)
        self.episodes_page = QWidget(self)
        episodes_layout = QHBoxLayout(self.episodes_page)
        episodes_layout.setContentsMargins(8, 8, 8, 8)
        episodes_layout.setSpacing(16)
        center = QWidget(self.episodes_page)
        center_layout = QVBoxLayout(center)
        center_layout.setContentsMargins(0, 0, 0, 0)
        center_layout.setSpacing(16)
        self.production_panel = ProductionPanel(center)
        self.production_panel.start_requested.connect(self._start_production)
        self.production_panel.stop_requested.connect(self.controller.stop)
        center_layout.addWidget(self.production_panel)
        management = QHBoxLayout()
        episode_title = QLabel("剧集管理", center)
        episode_title.setProperty("textRole", "heading")
        management.addWidget(episode_title, 1)
        self.episode_container = QWidget(self.episodes_page)
        self.episode_layout = QVBoxLayout(self.episode_container)
        self.episode_layout.setContentsMargins(0, 0, 0, 0)
        self.episode_layout.setSpacing(16)
        self.add_episode_button = TransparentPushButton("添加剧集", self.episode_container)
        self.import_directory_button = TransparentPushButton("导入目录", self.episode_container)
        self.add_episode_button.clicked.connect(self._add_episode)
        self.import_directory_button.clicked.connect(self._import_directory)
        management.addWidget(self.add_episode_button)
        management.addWidget(self.import_directory_button)
        center_layout.addLayout(management)
        self.empty_guidance = QLabel(center)
        self.empty_guidance.setWordWrap(True)
        self.empty_guidance.setProperty("textRole", "secondary")
        center_layout.addWidget(self.empty_guidance)
        self.episode_layout.addStretch()
        center_layout.addWidget(self.episode_container)
        self.run_panel = RunPanel(parent=self.episodes_page)
        self.run_panel.start_requested.connect(self._start_run)
        self.run_panel.stop_requested.connect(self.controller.stop)
        self.advanced_toggle = TransparentPushButton("高级：分阶段运行", self.episodes_page)
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.toggled.connect(self.run_panel.setVisible)
        self.run_panel.hide()
        center_layout.addWidget(self.advanced_toggle)
        center_layout.addWidget(self.run_panel)
        center_layout.addStretch()
        self.production_scroll = self._scroll(center)
        self.task_status = TaskStatusPanel(self.episodes_page)
        self.task_status.log_requested.connect(self._open_task_log)
        self.status_scroll = self._scroll(self.task_status)
        self.status_scroll.setMinimumWidth(240)
        workspace = QSplitter(self.episodes_page)
        workspace.setChildrenCollapsible(False)
        workspace.addWidget(self.production_scroll)
        workspace.addWidget(self.status_scroll)
        workspace.setStretchFactor(0, 1)
        workspace.setSizes([600, 280])
        episodes_layout.addWidget(workspace)
        self.navigation.add_page("production", "制作与剧集", self.episodes_page)
        self.settings_page = QWidget(self)
        self.settings_layout = QVBoxLayout(self.settings_page)
        self.settings_label = QLabel("请选择项目", self.settings_page)
        self.settings_label.setWordWrap(True)
        self.settings_layout.addWidget(self.settings_label)
        self.config_form: CommonConfigForm | None = None
        self.settings_scroll = self._scroll(self.settings_page)
        self.navigation.add_page("settings", "项目设置", self.settings_scroll)
        self.log_page = QWidget(self)
        self.log_layout = QVBoxLayout(self.log_page)
        self.log_identity = QLabel(self.log_page)
        self.log_identity.setWordWrap(True)
        self.log_identity.setTextFormat(Qt.TextFormat.PlainText)
        self.log_layout.addWidget(self.log_identity)
        self.log_error = QLabel(self.log_page)
        self.log_error.setWordWrap(True)
        self.log_layout.addWidget(self.log_error)
        self.log_panel: LogPanel | None = None
        self.navigation.add_page("logs", "运行日志", self.log_page)
        self.episode_cards: list[EpisodeCard] = []
        self.detail_error = QLabel(self)
        self.detail_error.setWordWrap(True)
        detail = QWidget(self)
        detail_layout = QVBoxLayout(detail)
        detail_layout.setContentsMargins(16, 16, 16, 16)
        detail_layout.setSpacing(16)
        header = QHBoxLayout()
        heading = QVBoxLayout()
        self.show_title = QLabel("选择番剧，开始制作", detail)
        self.show_title.setProperty("textRole", "title")
        self.show_title.setTextFormat(Qt.TextFormat.PlainText)
        self.show_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.show_description = QLabel("选择视频，确认集数，即可开始制作。", detail)
        self.show_description.setWordWrap(True)
        self.show_description.setProperty("textRole", "secondary")
        self.show_description.setTextFormat(Qt.TextFormat.PlainText)
        heading.addWidget(self.show_title)
        heading.addWidget(self.show_description)
        header.addLayout(heading, 1)
        self.settings_button = TransparentPushButton("项目设置", detail)
        enable_action_focus(
            self.settings_button, self.add_episode_button, self.import_directory_button,
            self.advanced_toggle,
            *self.navigation.pivot.findChildren(PushButton),
        )
        self.settings_button.setAccessibleName("打开当前番剧的项目设置")
        self.settings_button.clicked.connect(
            lambda: self.navigation.set_current("settings")
        )
        header.addWidget(self.settings_button)
        detail_layout.addLayout(header)
        self.detail_error.setProperty("textRole", "error")
        detail_layout.addWidget(self.detail_error)
        detail_layout.addWidget(self.navigation, 1)
        splitter = QSplitter(self)
        splitter.addWidget(self.project_list)
        splitter.addWidget(detail)
        splitter.setChildrenCollapsible(False)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([240, 960])
        self.setCentralWidget(splitter)
        self.navigation.currentChanged.connect(self._destination_changed)
        self.project_list.list_widget.currentItemChanged.connect(self._project_selection_changed)
        self.artifact_open_requested.connect(self._open_artifact)
        self.controller.running_changed.connect(self._running_changed)
        self.controller.run_prepared.connect(self._prepared)
        self.controller.stop_requested.connect(self._stop_requested)
        self.controller.worker_finished.connect(self._worker_finished)
        self.controller.stage_started.connect(self._stage_started)
        self.controller.stage_skipped.connect(self._stage_skipped)
        self.controller.stage_done.connect(self._stage_done)
        self.controller.substep.connect(self._substep)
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
        self.preview_timer = QTimer(self)
        self.preview_timer.setInterval(500)
        self.preview_timer.timeout.connect(self._poll_preview)
        self.preview_timer.start()
        apply_workbench_theme(self)
        self.setTabOrder(self.production_panel.video_edit, self.production_panel.choose_button)
        self.setTabOrder(self.production_panel.choose_button, self.production_panel.episode_spin)
        self.setTabOrder(self.production_panel.episode_spin, self.production_panel.force_checkbox)
        self.setTabOrder(self.production_panel.force_checkbox, self.production_panel.start_button)
        self.setTabOrder(self.production_panel.start_button, self.production_panel.stop_button)
        self.project_list.refresh()
        self._clear_project()
        self._running_changed(False)

    def _scroll(self, widget: QWidget) -> QScrollArea:
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setWidget(widget)
        scroll.setMinimumWidth(0)
        return scroll

    def refresh_projects(self, work_dir: Path) -> None:
        """Refresh the project list and display invalid project configuration errors."""
        self.work_dir = Path(work_dir)
        self.project_list.store = ProjectStore(self.work_dir)
        self.project_list.refresh()

    def _create_project(self) -> None:
        if self._submission_busy():
            return
        wizard = ProjectWizard(self.project_list.store, parent=self)
        if wizard.exec() != QDialog.DialogCode.Accepted or wizard.record is None:
            return
        self.project_list.refresh()
        for row in range(self.project_list.count()):
            item = self.project_list.item(row)
            if item.data(Qt.ItemDataRole.UserRole).project_file == wizard.record.project_file:
                self.project_list.list_widget.setCurrentItem(item)
                break

    def _add_episode(self) -> None:
        if self._record is None or self._submission_busy():
            return
        record = self._record
        generation = self._selection_generation
        dialog = EpisodeDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        if (
            generation != self._selection_generation or self._submission_busy()
        ):
            self.detail_error.setText("项目已切换或正在运行，请重新登记剧集。")
            return
        try:
            EpisodeService(record.project_file).register(
                episode=dialog.episode_number, video=dialog.video_path, srt=dialog.srt_path,
            )
        except (OSError, ValueError) as error:
            self.detail_error.setText(f"无法登记剧集：{error}。请检查文件和集号后重试。")
            return
        self._refresh_cards()

    def _import_directory(self) -> None:
        if self._record is None or self._submission_busy():
            return
        generation = self._selection_generation
        directory = QFileDialog.getExistingDirectory(self, "选择导入目录")
        if not directory:
            return
        if generation != self._selection_generation or self._submission_busy():
            self.detail_error.setText("项目已切换或正在运行，请重新选择导入目录。")
            return
        self._import_service = EpisodeService(self._record.project_file)
        self._import_generation = self._selection_generation
        worker = ImportPreviewWorker(self._import_service, Path(directory), self)
        self.import_thread = worker
        worker.plan_ready.connect(self._preview_finished)
        worker.failed.connect(self._preview_failed)
        worker.finished.connect(self._preview_thread_finished)
        self._running_changed(self.controller.running)
        worker.start()

    def _preview_finished(self, plan) -> None:
        if self._import_service is not None:
            self._import_preview_ready(self._import_service, plan, self._import_generation)

    def _preview_failed(self, error: Exception) -> None:
        self.detail_error.setText(f"无法预览导入：{error}。请检查目录和配置后重试。")

    def _preview_thread_finished(self) -> None:
        worker = self.import_thread
        self.import_thread = None
        self._import_service = None
        if worker is not None:
            worker.deleteLater()
        self._running_changed(self.controller.running)

    def _import_preview_ready(
        self, service: EpisodeService, plan, generation: int | None = None,
    ) -> None:
        if generation is None:
            generation = self._selection_generation
        if (
            self._record is None or self._record.project_file != service.project_file
            or self.controller.running or generation != self._selection_generation
            or self.controller.workers_pending or self._close_after_worker_finished
        ):
            self.detail_error.setText("项目已切换或正在运行，导入预览已取消；请重新预览。")
            return
        # Worker completion can arrive inside a modal dialog's nested event loop.
        # Keep submissions blocked until confirmation and application both exit.
        self._import_preview_active = True
        self._running_changed(self.controller.running)
        try:
            cfg = service.load()
            lines = render_preview(plan, op_length=cfg.credits.op_length)
            lines.extend(f"警告：{warning}" for warning in plan.warnings)
            text = "\n".join(lines)
            if not plan.items:
                QMessageBox.information(self, "导入预览", text)
                return
            answer = QMessageBox.question(
                self, "确认导入", text + "\n\n确认导入？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
            if (
                self._record is None or self._record.project_file != service.project_file
                or self.controller.running or generation != self._selection_generation
                or self.controller.workers_pending or self._close_after_worker_finished
            ):
                self.detail_error.setText("项目已切换或正在运行，导入已取消；请重新预览。")
                return
            service.apply_import_plan(plan)
            self._refresh_cards()
        except Exception as error:
            self.detail_error.setText(f"无法导入：{error}。请检查文件和配置后重试。")
            return
        finally:
            self._import_preview_active = False
            self._running_changed(self.controller.running)

    def closeEvent(self, event) -> None:
        if self.import_thread is not None or self._import_preview_active:
            self.detail_error.setText("导入预览仍在运行，请等待完成后关闭。")
            event.ignore()
            return
        if self._close_after_worker_finished:
            event.ignore()
            return
        if self.controller.running:
            answer = QMessageBox.question(
                self, "停止流水线",
                "流水线仍在运行。关闭将请求取消并等待清理完成，是否继续？",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.controller.stop()
        if self.controller.workers_pending:
            self._close_after_worker_finished = True
            self._running_changed(self.controller.running)
            event.ignore()
            return
        super().closeEvent(event)

    def _worker_finished(self) -> None:
        self._running_changed(self.controller.running)
        if self._close_after_worker_finished and not self.controller.workers_pending:
            self._close_after_worker_finished = False
            self.close()

    def _trash_project(self, record: ProjectRecord) -> None:
        if self._submission_busy():
            return
        answer = QMessageBox.question(
            self,
            "移至废纸篓",
            f"确定将项目 {record.slug} 移至废纸篓吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self._submission_busy():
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
        self._selection_generation += 1
        self.production_panel.clear()
        self._record = None
        self.show_title.setText("选择番剧，开始制作")
        self.show_title.setToolTip("")
        self.show_description.setText("选择视频，确认集数，即可开始制作。")
        self.empty_guidance.setText("请先在左侧选择番剧；还没有项目时，点击「新建项目」。")
        self.empty_guidance.show()
        self.settings_button.setEnabled(False)
        for card in self.episode_cards:
            self.episode_layout.removeWidget(card)
            card.deleteLater()
        self.episode_cards.clear()
        self.run_panel.set_episodes([])
        if self.config_form is not None:
            self.settings_layout.removeWidget(self.config_form)
            self.config_form.deleteLater()
            self.config_form = None
        self.settings_label.show()
        self.settings_label.setText("请选择项目")
        self.detail_error.clear()
        self.log_error.clear()
        self.log_identity.clear()
        if self.log_panel is not None:
            self.log_layout.removeWidget(self.log_panel)
            self.log_panel.deleteLater()
            self.log_panel = None
        self._running_changed(self.controller.running)

    def _select_project(self, record: ProjectRecord) -> None:
        self._clear_project()
        try:
            config = self.project_list.store.load(record)
        except (OSError, ValueError) as error:
            self.detail_error.setText(f"无法加载项目：{error}")
            return
        self._record = record
        self.show_title.setText(config.show)
        self.show_title.setToolTip(config.show)
        self.show_description.setText(f"{config.slug} · 选择视频，确认集数，即可开始制作。")
        self.settings_button.setEnabled(True)
        try:
            self.config_form = CommonConfigForm(record.project_file, self.settings_page)
        except (OSError, ValueError) as error:
            self.detail_error.setText(f"无法加载项目设置：{error}")
        else:
            self.settings_label.hide()
            self.settings_layout.addWidget(self.config_form)
            self.config_form.saved.connect(self._refresh_cards)
        self._populate_cards(config)
        self.run_panel.set_episodes(episode.number for episode in config.episodes)
        self._running_changed(self.controller.running)
        self._show_log(config.root / "gui.log")

    def _destination_changed(self, key: str) -> None:
        if key == "logs" and self._record is not None:
            self._show_log(self._record.project_file.parent / "gui.log")

    def _open_task_log(self, path: Path) -> None:
        """Use the single log destination without changing selected-show identity."""
        self.navigation.set_current("logs")
        self._show_log(path)

    def _show_log(self, path: Path) -> None:
        path = Path(path).resolve()
        if self.log_panel is not None and self.log_panel.log_path == path:
            return
        if self.log_panel is not None:
            self.log_layout.removeWidget(self.log_panel)
            self.log_panel.deleteLater()
            self.log_panel = None
        context = self.task_state.context
        show = (
            context.show if context is not None
            and path == (context.project_file.parent / "gui.log").resolve()
            else self._record.show if self._record is not None else "运行任务"
        )
        self.log_identity.setText(f"{show}\n{path}")
        self.log_identity.setToolTip(str(path))
        self.log_error.clear()
        try:
            self.log_panel = LogPanel(path, parent=self.log_page)
        except (OSError, UnicodeError) as error:
            self.log_error.setText(f"无法读取日志：{error}")
            self.detail_error.setText(self.log_error.text())
        else:
            self.log_panel.error_occurred.connect(self.log_error.setText)
            self.log_panel.error_occurred.connect(self.detail_error.setText)
            self.log_layout.addWidget(self.log_panel)

    def _populate_cards(self, config) -> None:
        self.empty_guidance.setText("还没有剧集。选择视频并点击「开始制作」，或添加剧集、导入目录。")
        self.empty_guidance.setVisible(not config.episodes)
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
            self._running_changed(self.controller.running)
        except (OSError, ValueError) as error:
            self.detail_error.setText(f"无法重新加载项目：{error}")

    def _running_changed(self, running: bool) -> None:
        self._render_task_status()
        busy = running or self._submission_busy()
        self.production_panel.set_state(
            project_selected=self._record is not None, busy=busy, running=running,
        )
        self.run_panel.set_running(running)
        if busy and not running:
            self.run_panel.start_button.setEnabled(False)
        self.run_panel.episode_combo.setEnabled(not busy)
        self.run_panel.force_checkbox.setEnabled(not busy)
        for checkbox in self.run_panel.stage_checkboxes.values():
            checkbox.setEnabled(not busy)
        self.project_list.create_button.setEnabled(not busy)
        self.project_list.trash_button.setEnabled(
            not busy and self.project_list.list_widget.currentItem() is not None
        )
        self.add_episode_button.setVisible(self._record is not None)
        self.import_directory_button.setVisible(self._record is not None)
        self.add_episode_button.setEnabled(not busy and self._record is not None)
        self.import_directory_button.setEnabled(not busy and self._record is not None)
        if self.config_form is not None:
            self.config_form.setEnabled(not busy)

    def _start_run(self, episode, stages, force) -> None:
        if self._record is None or self._submission_busy():
            return
        if self.controller.start_project_run(self._record.project_file, episode, stages, force):
            self._set_state("运行中")
            self._log("开始运行")

    def _submission_busy(self) -> bool:
        return (
            self.controller.running or self.controller.workers_pending
            or self.import_thread is not None or self._import_preview_active
            or self._close_after_worker_finished
        )

    def _start_production(self, episode: int, video: Path, force: bool) -> None:
        if self._record is None:
            self.detail_error.setText("请先选择项目。")
            return
        if self._submission_busy():
            self.detail_error.setText("已有任务正在运行或清理，请等待结束后重试。")
            return
        with self.controller.reserve_submission() as reserved:
            if not reserved:
                return
            try:
                EpisodeService(self._record.project_file).register(
                    episode=episode, video=video.resolve(),
                )
            except (OSError, ValueError) as error:
                self.detail_error.setText(f"无法登记剧集：{error}。请检查文件和集号后重试。")
                return
            self.detail_error.clear()
            self._refresh_cards()
            self._start_run(episode, None, force)

    def _set_state(self, state: str, error: str = "") -> None:
        if self.controller.project_file is not None and self.controller.episode is not None:
            self._states[(self.controller.project_file, self.controller.episode)] = (state, error)
            self._refresh_cards()

    def _stage_started(self, stage: str) -> None:
        if self._owns_task():
            self.task_state.stage_started(stage)
            self._render_task_status()
        self._set_state(f"运行中：{stage}")
        self._log(f"开始阶段：{stage}")

    def _owns_task(self) -> bool:
        return (
            self.task_state.context is not None
            and self.controller.run_context is self.task_state.context
        )

    def _prepared(self, context: RunContext) -> None:
        self.task_state.begin(context)
        self._preview_context = context
        self._preview_last_change = float("-inf")
        self._preview_frozen = False
        self.task_status.preview_widget.reset()
        self.detail_error.clear()
        self.task_status.render(self.task_state)

    def _poll_preview(self) -> None:
        """Poll immutable task data; state updates never wait on media decoding."""
        if self._preview_context is None or not self._owns_task():
            return
        view = self.task_status.preview_widget
        snapshot = self.controller.preview_snapshot() or PreviewSnapshot()
        phase = self.task_state.phase
        terminal = phase in {"success", "warnings", "check_incomplete", "failed", "stopped"}
        if self._preview_frozen or phase == "stopping":
            snapshot = view.snapshot
        elif snapshot.image is not view.snapshot.image:
            now = monotonic()
            if now - self._preview_last_change < .5:
                snapshot = replace(snapshot, image=view.snapshot.image)
            else:
                self._preview_last_change = now
        if phase == "stopping" or terminal:
            status = phase if phase in {"stopping", "stopped", "failed"} else "completed"
            snapshot = replace(snapshot, status=status)
            self._preview_frozen = True
        elif snapshot.round is None:
            ingest = self.task_state.stages.get("ingest")
            if ingest is None or ingest.status in {"completed", "reused"}:
                snapshot = replace(snapshot, status="no_ocr")
        view.render(snapshot)

    def _render_task_status(self) -> None:
        self.task_state.set_cleanup(
            self.controller.workers_pending and not self.controller.running
        )
        self.task_status.render(self.task_state)
        self._poll_preview()

    def _stop_requested(self) -> None:
        if self._owns_task():
            self.task_state.request_stop()
            self._render_task_status()

    def _stage_done(self, stage: str) -> None:
        if self._owns_task():
            self.task_state.stage_done(stage)
            self._render_task_status()
        self._log(f"完成阶段：{stage}")

    def _stage_skipped(self, stage: str) -> None:
        if self._owns_task():
            self.task_state.stage_skipped(stage)
            self._render_task_status()
        self._log(f"跳过阶段：{stage}")

    def _substep(self, stage: str, current: int, total: int, label: str) -> None:
        if self._owns_task():
            self.task_state.substep(stage, current, total, label)
            self._render_task_status()
        self._log(f"{stage} {current}/{total}：{label}")

    def _log(self, message: str) -> None:
        if self.controller.project_file is None:
            return
        try:
            log_path = (self.controller.project_file.parent / "gui.log").resolve()
            if self.log_panel is not None and self.log_panel.log_path == log_path:
                self.log_panel.append(message)
            else:
                with log_path.open("a", encoding="utf-8") as stream:
                    stream.write(message + "\n")
        except (OSError, UnicodeError) as error:
            self.log_error.setText(f"无法写入日志：{error}")

    def _succeeded(self, outcome) -> None:
        if not self._owns_task():
            return
        self.task_state.finish(
            result="success", warnings=tuple(outcome.warnings),
            check_succeeded=outcome.episode in outcome.check_results,
        )
        self._render_task_status()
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
        if not self._owns_task():
            return
        self.task_state.finish(result="failed", message=message)
        self._render_task_status()
        self._set_state("失败", message)
        self._log(message)

    def _stopped(self) -> None:
        if not self._owns_task():
            return
        self.task_state.finish(result="stopped")
        self._render_task_status()
        self._set_state("已停止")
        self._log("运行已停止")

    def _open_artifact(self, path: Path) -> None:
        path = Path(path)
        if not path.is_file() or not QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(path.resolve()))
        ):
            self.detail_error.setText(f"无法打开文件：{path}")
