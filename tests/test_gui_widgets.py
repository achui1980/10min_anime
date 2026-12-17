from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from tenmin.gui.main_window import MainWindow
from tenmin.gui.project_store import ProjectStore
from tenmin.gui.widgets.episode_list import EpisodeCard
from tenmin.gui.widgets.log_panel import LogPanel
from tenmin.gui.widgets.project_list import ProjectList
from tenmin.gui.widgets.run_panel import RunPanel
from tenmin.pipeline import STAGES


def test_project_selection_refresh_and_actions(tmp_path, qtbot):
    store = ProjectStore(tmp_path)
    record = store.create(slug="show", show="Show")
    panel = ProjectList(store)
    qtbot.addWidget(panel)
    assert not hasattr(panel, "selection_cleared")
    panel.refresh()
    assert panel.item(0).text() == "Show\nshow"
    assert "Show" in panel.item(0).toolTip()
    with qtbot.waitSignal(panel.project_selected) as selected:
        panel.list_widget.setCurrentRow(0)
    assert selected.args == [record]
    with qtbot.waitSignal(panel.create_requested):
        qtbot.mouseClick(panel.create_button, Qt.MouseButton.LeftButton)
    with qtbot.waitSignal(panel.trash_requested) as trash:
        qtbot.mouseClick(panel.trash_button, Qt.MouseButton.LeftButton)
    assert trash.args == [record]
    panel.refresh()
    assert panel.list_widget.currentItem() is not None


def test_episode_card_artifacts_and_status(tmp_path, qtbot):
    mp4 = tmp_path / "E02.mp4"
    mp4.touch()
    card = EpisodeCard(
        episode=2,
        source_status="已登记",
        run_state="失败",
        error_summary="错误",
        mp4=mp4,
        subtitle=tmp_path / "missing.srt",
    )
    qtbot.addWidget(card)
    assert "02" in card.title_label.text()
    assert "已登记" in card.source_label.text()
    assert "失败" in card.state_label.text()
    assert "错误" in card.error_label.text()
    assert card.mp4_button.isEnabled()
    assert card.mp4_button.text() == "打开成片"
    assert card.error_label.wordWrap()
    for button in (
        card.subtitle_button,
        card.narration_button,
        card.script_button,
        card.report_button,
    ):
        assert not button.isEnabled()
    with qtbot.waitSignal(card.artifact_open_requested) as opened:
        qtbot.mouseClick(card.mp4_button, Qt.MouseButton.LeftButton)
    assert opened.args == [mp4]


def test_run_panel_emits_selection_and_disables_active_controls(qtbot):
    panel = RunPanel()
    qtbot.addWidget(panel)
    panel.set_episodes([2, 4])
    assert list(panel.stage_checkboxes) == list(STAGES)
    assert panel.stage_checkboxes["ingest"].text() == "提取对白"
    assert panel.stage_checkboxes["check"].text() == "检查成片"
    panel.episode_combo.setCurrentIndex(1)
    panel.stage_checkboxes[STAGES[0]].setChecked(False)
    panel.force_checkbox.setChecked(True)
    with qtbot.waitSignal(panel.start_requested) as start:
        qtbot.mouseClick(panel.start_button, Qt.MouseButton.LeftButton)
    assert start.args == [4, list(STAGES[1:]), True]
    panel.set_running(True)
    assert not panel.start_button.isEnabled()
    assert panel.stop_button.isEnabled()
    with qtbot.waitSignal(panel.stop_requested):
        qtbot.mouseClick(panel.stop_button, Qt.MouseButton.LeftButton)
    panel.set_running(False)
    assert panel.start_button.isEnabled()
    assert not panel.stop_button.isEnabled()


def test_logs_persist_append_only_and_show_recent_and_full(tmp_path, qtbot):
    log = tmp_path / "gui.log"
    log.write_text("old\n", encoding="utf-8")
    panel = LogPanel(log, recent_lines=2)
    qtbot.addWidget(panel)
    panel.append_stage_started("ingest")
    panel.append_substep("ingest", 1, 2, "读取")
    panel.append_stage_done("ingest")
    assert "old" not in panel.recent_text.toPlainText()
    assert "读取" in panel.recent_text.toPlainText()
    assert "old" in panel.full_text.toPlainText()
    assert log.read_text(encoding="utf-8") == panel.full_text.toPlainText() + "\n"
    assert panel.full_text.isHidden()
    panel.expand_button.click()
    assert not panel.full_text.isHidden()
    reloaded = LogPanel(log, recent_lines=2)
    qtbot.addWidget(reloaded)
    assert reloaded.full_text.toPlainText() == panel.full_text.toPlainText()


def test_log_write_errors_propagate(tmp_path, qtbot):
    panel = LogPanel(tmp_path / "absent" / "gui.log")
    qtbot.addWidget(panel)
    with qtbot.waitSignal(panel.error_occurred) as error:
        with pytest.raises(OSError):
            panel.append_stage_started("ingest")
    assert "gui.log" in error.args[0]
    assert "ingest" not in panel.full_text.toPlainText()


def test_log_preserves_existing_unterminated_line(tmp_path, qtbot):
    log = tmp_path / "gui.log"
    log.write_text("old", encoding="utf-8")
    panel = LogPanel(log)
    qtbot.addWidget(panel)
    panel.append_stage_started("ingest")
    assert log.read_text(encoding="utf-8").splitlines() == ["old", "开始阶段：ingest"]


def test_log_preserves_message_newlines_and_terminates_only_when_needed(tmp_path, qtbot):
    log = tmp_path / "gui.log"
    panel = LogPanel(log, recent_lines=3)
    qtbot.addWidget(panel)
    panel.append("第一行\r\n\r\n第三行\r\n")
    panel.append("第四行\n")
    panel.append("第五行")
    assert log.read_bytes() == "第一行\r\n\r\n第三行\r\n第四行\n第五行\n".encode()
    assert panel.full_text.toPlainText() == "第一行\n\n第三行\n第四行\n第五行"
    assert panel.recent_text.toPlainText() == "第三行\n第四行\n第五行"
    reloaded = LogPanel(log, recent_lines=3)
    qtbot.addWidget(reloaded)
    assert reloaded.full_text.toPlainText() == panel.full_text.toPlainText()
    assert reloaded.recent_text.toPlainText() == panel.recent_text.toPlainText()


def test_log_appends_incrementally_without_reading_file(tmp_path, qtbot, monkeypatch):
    log = tmp_path / "gui.log"
    log.write_text("first\nunfinished", encoding="utf-8")
    panel = LogPanel(log, recent_lines=3)
    qtbot.addWidget(panel)
    original_open = Path.open

    def append_only(path, mode="r", *args, **kwargs):
        if path == log:
            assert mode == "a"
        return original_open(path, mode, *args, **kwargs)

    def no_full_reset(_text):
        pytest.fail("append rebuilt the full log widget")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", append_only)
        patch.setattr(panel.full_text, "setPlainText", no_full_reset)
        for message in ("one", "two\nthree", "four", "five"):
            panel.append(message)

    assert panel.recent_text.toPlainText().splitlines() == ["three", "four", "five"]
    assert panel.recent_text.document().blockCount() <= 3
    expected = ["first", "unfinished", "one", "two", "three", "four", "five"]
    assert panel.full_text.toPlainText().splitlines() == expected
    assert log.read_text(encoding="utf-8").splitlines() == expected


@pytest.mark.parametrize("initial", ["", "old\n\n", "old"])
def test_log_incremental_views_preserve_blank_and_multiline_events(initial, tmp_path, qtbot):
    log = tmp_path / "gui.log"
    log.write_text(initial, encoding="utf-8")
    panel = LogPanel(log, recent_lines=3)
    qtbot.addWidget(panel)
    for message in ("", "first\n", "second\r\nthird", ""):
        panel.append(message)
        lines = log.read_text(encoding="utf-8").splitlines()
        assert panel.full_text.toPlainText() == "\n".join(lines)
        assert panel.recent_text.toPlainText() == "\n".join(lines[-3:])


def test_main_window_selection_and_discovery_errors(tmp_path, qtbot):
    store = ProjectStore(tmp_path)
    record = store.create(slug="show", show="Show")
    record.project_file.write_text(
        "slug: show\nshow: Show\nepisodes:\n  - number: 2\n    video: source.mp4\n  - number: 3\n",
        encoding="utf-8",
    )
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "project.yaml").write_text("bad: value\n", encoding="utf-8")
    window = MainWindow()
    qtbot.addWidget(window)
    window.refresh_projects(tmp_path)
    assert "project.yaml" in window.discovery_errors.text()
    window.project_list.list_widget.setCurrentRow(0)
    assert len(window.episode_cards) == 2
    assert "已登记" in window.episode_cards[0].source_label.text()
    assert "未登记" in window.episode_cards[1].source_label.text()
    assert window.navigation.stack.currentWidget() is window.episodes_page
    assert window.log_panel.log_path == record.project_file.parent / "gui.log"
    assert window.run_panel.episode_combo.count() == 2
    window.log_panel.log_path = tmp_path / "absent" / "gui.log"
    with pytest.raises(OSError):
        window.log_panel.append_stage_started("ingest")
    assert "gui.log" in window.detail_error.text()


def test_main_window_shows_log_read_errors_without_opening_log_tab(tmp_path, qtbot):
    record = ProjectStore(tmp_path).create(slug="show", show="Show")
    (record.project_file.parent / "gui.log").write_bytes(b"\xff")
    window = MainWindow()
    qtbot.addWidget(window)
    window.refresh_projects(tmp_path)
    window.project_list.list_widget.setCurrentRow(0)
    assert "日志" in window.detail_error.text()


def test_refresh_clears_detail_when_selected_project_disappears(tmp_path, qtbot):
    record = ProjectStore(tmp_path).create(slug="show", show="Show")
    record.project_file.write_text(
        "slug: show\nshow: Show\nepisodes:\n  - number: 2\n    video: source.mp4\n",
        encoding="utf-8",
    )
    window = MainWindow()
    qtbot.addWidget(window)
    window.refresh_projects(tmp_path)
    window.project_list.list_widget.setCurrentRow(0)
    assert len(window.episode_cards) == 1
    assert window.log_panel is not None
    window.refresh_projects(tmp_path)
    assert len(window.episode_cards) == 1
    assert window.log_panel is not None

    record.project_file.unlink()
    window.project_list.refresh()

    assert window.project_list.list_widget.currentItem() is None
    assert not window.episode_cards
    assert window.run_panel.episode_combo.count() == 0
    assert not window.run_panel.start_button.isEnabled()
    assert window.log_panel is None
    assert window.settings_label.text() == "请选择项目"


def test_production_inputs_are_accessible_editable_and_keep_full_path(qtbot):
    from tenmin.gui.widgets.production_panel import ProductionPanel

    panel = ProductionPanel()
    qtbot.addWidget(panel)
    panel.set_state(project_selected=True, busy=False, running=False)
    path = "/很长的中文视频路径/" * 20 + "第10集.mp4"
    panel.video_edit.setText(path)
    assert panel.video_edit.toolTip() == path
    assert not panel.video_edit.isReadOnly()
    for control in (panel.video_edit, panel.choose_button, panel.episode_spin,
                    panel.force_checkbox, panel.start_button, panel.stop_button):
        assert control.accessibleName()
        assert control.toolTip()
    assert not panel.force_checkbox.isChecked()
    assert panel.minimumSizeHint().width() < 700


def test_workbench_theme_is_window_scoped_and_keeps_system_font(qtbot, qapp):
    from PySide6.QtGui import QFontInfo
    from PySide6.QtWidgets import QWidget
    from qfluentwidgets import PrimaryPushButton

    from tenmin.gui.theme import apply_workbench_theme
    from tenmin.gui.widgets.production_panel import ProductionPanel

    window = ProductionPanel()
    other = QWidget()
    qtbot.addWidget(window)
    qtbot.addWidget(other)
    app_font, app_palette, app_style = qapp.font(), qapp.palette(), qapp.styleSheet()
    other_font, other_palette = other.font(), other.palette()
    apply_workbench_theme(window)
    window.ensurePolished()
    window.start_button.ensurePolished()
    assert qapp.font() == app_font
    assert qapp.palette() == app_palette
    assert qapp.styleSheet() == app_style
    assert other.font() == other_font
    assert other.palette() == other_palette
    assert window.font().family() == app_font.family()
    assert QFontInfo(window.font()).pixelSize() >= 13
    # Fluent's own control metrics, not the removed broad native-button QSS.
    assert isinstance(window.start_button, PrimaryPushButton)
    reference = PrimaryPushButton("开始制作")
    qtbot.addWidget(reference)
    reference.ensurePolished()
    assert window.start_button.minimumSizeHint() == reference.minimumSizeHint()
    assert (
        window.start_button.minimumSizeHint().height() > window.start_button.fontMetrics().height()
    )
    assert window.styleSheet()
