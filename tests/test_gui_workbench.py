"""Workbench layout/empty/settings contracts using only temporary projects."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QScrollArea

from tenmin.gui.main_window import MainWindow
from tenmin.gui.project_store import ProjectStore


def test_empty_workbench_guides_without_fabricated_tasks(tmp_path, qtbot):
    window = MainWindow(tmp_path)
    qtbot.addWidget(window)
    window.show()
    assert window.project_list.count() == 0
    assert "新建" in window.empty_guidance.text()
    assert window.empty_guidance.isVisible()
    assert window.task_state.context is None
    assert "等待开始" in window.task_status.summary_label.text()
    assert not window.production_panel.start_button.isEnabled()
    assert not window.episode_cards


@pytest.mark.parametrize("size", [(1200, 820), (1000, 700)])
def test_workspace_scrolls_and_keeps_settings_reachable(tmp_path, qtbot, size):
    record = ProjectStore(tmp_path).create(slug="show", show="很长的中文番剧名称" * 8)
    window = MainWindow(tmp_path)
    qtbot.addWidget(window)
    window.project_list.list_widget.setCurrentRow(0)
    window.resize(*size)
    window.show()
    assert (window.minimumWidth(), window.minimumHeight()) == (1000, 700)
    assert (window.width(), window.height()) == size
    assert window.show_title.toolTip() == record.show
    assert "视频" in window.empty_guidance.text() and window.empty_guidance.isVisible()
    assert not window.production_panel.start_button.isEnabled()
    assert window.run_panel.isHidden()
    assert window.production_panel.video_edit.width() >= 120
    assert isinstance(window.production_scroll, QScrollArea)
    assert isinstance(window.status_scroll, QScrollArea)
    assert window.status_scroll.widget() is window.task_status
    assert window.task_status.mapTo(window, window.task_status.rect().topLeft()).x() > (
        window.production_panel.mapTo(window, window.production_panel.rect().topLeft()).x()
    )
    window.settings_button.click()
    assert window.detail_tabs.currentWidget() is window.settings_scroll
    assert window.settings_scroll.widget() is window.settings_page
    form = window.config_form
    form.model_edit.setText("saved-model")
    form.save_button.click()
    assert form.status_label.text() == "设置已保存"
    assert ProjectStore(tmp_path).load(record).llm.model == "saved-model"
    window.detail_tabs.setCurrentWidget(window.episodes_page)
    window.production_panel.video_edit.setFocus()
    qtbot.keyClick(window.production_panel.video_edit, Qt.Key.Key_Tab)
    assert window.focusWidget() is window.production_panel.choose_button
