"""Real Fluent migration seams; temporary projects only, no pipeline resources."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractButton
from qfluentwidgets import (
    CheckBox,
    ComboBox,
    LineEdit,
    PrimaryPushButton,
    PushButton,
    SpinBox,
    TransparentPushButton,
)

from tenmin.gui.episode_dialog import EpisodeDialog
from tenmin.gui.main_window import MainWindow
from tenmin.gui.project_store import ProjectStore
from tenmin.gui.project_wizard import ProjectWizard
from tenmin.gui.widgets.production_panel import ProductionPanel


def test_production_controls_preserve_typed_submission(qtbot, tmp_path):
    panel = ProductionPanel()
    qtbot.addWidget(panel)
    assert isinstance(panel.start_button, PrimaryPushButton)
    panel.set_state(project_selected=True, busy=False, running=False)
    panel.video_edit.setText(str(tmp_path / "中文 视频.mp4"))
    panel.episode_spin.setValue(10)
    assert not panel.force_checkbox.isChecked()
    calls = []
    panel.start_requested.connect(lambda *args: calls.append(args))
    panel.start_button.click()
    assert calls == [(10, tmp_path / "中文 视频.mp4", False)]
    panel.set_state(project_selected=True, busy=True, running=True)
    assert not panel.video_edit.isEnabled()
    assert not panel.start_button.isEnabled()
    assert panel.stop_button.isEnabled()


def test_wizard_provider_values_survive_fluent_combo(qtbot, tmp_path):
    dialog = ProjectWizard(ProjectStore(tmp_path / "work"))
    qtbot.addWidget(dialog)
    assert isinstance(dialog.confirm_button, PrimaryPushButton)
    combo = dialog.provider_combo
    assert combo.currentData() == "minimax"
    for index, value in enumerate(("gemini", "minimax", "openai_compatible")):
        combo.setCurrentIndex(index)
        assert combo.currentData() == value
    for combo, values in ((dialog.source_language_combo, ("ja", "zh", "en")),
                          (dialog.target_language_combo, ("zh", "zh-TW"))):
        for index, value in enumerate(values):
            combo.setCurrentIndex(index)
            assert combo.currentData() == value
    dialog.cancel_button.click()
    assert not (tmp_path / "work").exists()


def test_owned_control_roles_and_advanced_values(qtbot, tmp_path):
    record = ProjectStore(tmp_path).create(slug="show", show="番剧")
    window = MainWindow(tmp_path)
    qtbot.addWidget(window)
    window._select_project(record)
    panel = window.production_panel
    assert isinstance(panel.video_edit, LineEdit)
    assert isinstance(panel.episode_spin, SpinBox)
    assert (panel.episode_spin.minimum(), panel.episode_spin.maximum()) == (1, 999999)
    assert isinstance(panel.force_checkbox, CheckBox)
    assert isinstance(panel.choose_button, PushButton)
    assert isinstance(window.config_form.save_button, PrimaryPushButton)
    assert isinstance(window.config_form.provider_combo, ComboBox)
    for button in (panel.stop_button, window.settings_button, window.add_episode_button,
                   window.import_directory_button, window.project_list.create_button,
                   window.project_list.trash_button, window.task_status.log_button,
                   window.log_panel.expand_button, window.advanced_toggle):
        assert isinstance(button, TransparentPushButton)
    run = window.run_panel
    assert run.isHidden() and not window.advanced_toggle.isChecked()
    window.advanced_toggle.click()
    assert not run.isHidden()
    assert list(run.stage_checkboxes) == [
        "ingest", "translate", "signals", "script", "docgen", "voice", "timeline",
        "audio", "render", "check",
    ]
    assert all(box.isChecked() for box in run.stage_checkboxes.values())
    assert not run.force_checkbox.isChecked()
    assert isinstance(run.start_button, PrimaryPushButton)
    assert isinstance(run.stop_button, TransparentPushButton)
    run.set_episodes([2, 10])
    run.episode_combo.setCurrentIndex(run.episode_combo.findData(10))
    assert run.episode_combo.currentData() == 10
    run.set_episodes([99])
    assert run.episode_combo.currentData() == 99
    run.set_episodes([])
    assert run.episode_combo.currentData() is None
    assert not run.start_button.isEnabled()


@pytest.mark.parametrize("kind", ["project", "episode"])
def test_dialog_keyboard_validation_cancel_and_accept(qtbot, tmp_path, kind):
    dialog = (ProjectWizard(ProjectStore(tmp_path / "work"))
              if kind == "project" else EpisodeDialog())
    qtbot.addWidget(dialog)
    assert isinstance(dialog.confirm_button, PrimaryPushButton)
    assert isinstance(dialog.cancel_button, TransparentPushButton)
    fields = ((dialog.slug_edit, dialog.show_edit, dialog.source_language_combo,
               dialog.target_language_combo, dialog.provider_combo, dialog.model_edit,
               dialog.voice_edit, dialog.rate_edit) if kind == "project"
              else (dialog.number_edit, dialog.video_edit, dialog.srt_edit))
    assert all(field.accessibleName() for field in fields)
    dialog.show()
    fields[0].setFocus()
    qtbot.keyClick(fields[0], Qt.Key.Key_Return)
    assert dialog.isVisible() and dialog.error_label.text()
    assert not (tmp_path / "work").exists()
    if kind == "project":
        assert dialog.source_language_combo.currentData() == "ja"
        assert dialog.target_language_combo.currentData() == "zh"
        dialog.slug_edit.setText("valid")
        dialog.show_edit.setText("中文番剧")
    else:
        dialog.video_edit.setText(str(tmp_path / "中文视频.mp4"))
    qtbot.keyClick(fields[0], Qt.Key.Key_Escape)
    assert dialog.result() == dialog.DialogCode.Rejected
    assert not (tmp_path / "work").exists()
    dialog.show()
    fields[0].setFocus()
    qtbot.keyClick(fields[0], Qt.Key.Key_Return)
    assert dialog.result() == dialog.DialogCode.Accepted
    if kind == "project":
        assert (tmp_path / "work" / "valid" / "project.yaml").is_file()
    else:
        assert dialog.video_path == tmp_path / "中文视频.mp4"


def test_episode_native_chooser_result_enters_original_field(qtbot, monkeypatch, tmp_path):
    dialog = EpisodeDialog()
    qtbot.addWidget(dialog)
    path = str(tmp_path / "中文 字幕.srt")
    monkeypatch.setattr("tenmin.gui.episode_dialog.QFileDialog.getOpenFileName",
                        lambda *args: (path, ""))
    # This replaces only the OS chooser, not our callback or editable field.
    button = next(b for b in dialog.srt_edit.parentWidget().findChildren(PushButton)
                  if b.text() == "选择…")
    button.click()
    assert dialog.srt_edit.text() == path
    dialog.cancel_button.click()
    assert dialog.srt_path is None


def test_wizard_combo_signals_and_disabled_interaction(qtbot, qapp, tmp_path):
    dialog = ProjectWizard(ProjectStore(tmp_path / "work"))
    qtbot.addWidget(dialog)
    dialog.show()
    indices, texts = [], []
    combo = dialog.provider_combo
    combo.currentIndexChanged.connect(indices.append)
    combo.currentTextChanged.connect(texts.append)
    combo.setCurrentIndex(combo.findData("gemini"))
    assert (indices, texts, combo.currentData()) == ([0], ["Gemini"], "gemini")
    combo.setEnabled(False)
    qtbot.mouseClick(combo, Qt.MouseButton.LeftButton)
    assert qapp.activePopupWidget() is None
    assert (indices, texts, combo.currentData()) == ([0], ["Gemini"], "gemini")
    dialog.cancel_button.click()
    assert not (tmp_path / "work").exists()


def test_navigation_real_click_stack_sync_and_no_duplicate_log_load(qtbot, tmp_path, monkeypatch):
    record = ProjectStore(tmp_path).create(slug="show", show="番剧")
    window = MainWindow(tmp_path)
    qtbot.addWidget(window)
    window._select_project(record)
    window.show()
    calls = []
    show_log = window._show_log

    def observe(path):
        calls.append(path)
        show_log(path)

    monkeypatch.setattr(window, "_show_log", observe)
    logs = next(b for b in window.navigation.pivot.findChildren(QAbstractButton)
                if b.text() == "运行日志")
    qtbot.mouseClick(logs, Qt.MouseButton.LeftButton)
    panel = window.log_panel
    window.navigation.set_current("logs")
    qtbot.mouseClick(logs, Qt.MouseButton.LeftButton)
    assert calls == [record.project_file.parent / "gui.log"]
    assert window.log_panel is panel
    window.navigation.stack.setCurrentWidget(window.settings_scroll)
    assert window.navigation.current_key() == "settings"
    assert window.navigation.pivot.currentRouteKey() == "settings"
    window._clear_project()
    assert window.navigation.current_key() == "settings"
    window._select_project(record)
    assert window.navigation.current_key() == "settings"


def test_public_fluent_font_matches_resolved_system_family(qapp, monkeypatch):
    from PySide6.QtGui import QFontInfo
    from qfluentwidgets import getFont

    from tenmin.gui import fluent

    monkeypatch.setattr(fluent, "_initialized", False)
    fluent.initialize_fluent()
    assert getFont().families() == [QFontInfo(qapp.font()).family()]


@pytest.mark.parametrize("field", [
    "start_button", "choose_button", "stop_button", "video_edit", "episode_spin", "force_checkbox",
    "provider_combo", "logs_route",
])
def test_owned_controls_render_visible_keyboard_focus(qtbot, tmp_path, field):
    record = ProjectStore(tmp_path).create(slug="show", show="番剧")
    window = MainWindow(tmp_path)
    qtbot.addWidget(window)
    window._select_project(record)
    window.production_panel.video_edit.setText("/合成片源.mp4")
    window.show()
    window.activateWindow()
    if field == "provider_combo":
        window.navigation.set_current("settings")
        button = window.config_form.provider_combo
    elif field == "logs_route":
        button = next(b for b in window.navigation.pivot.findChildren(QAbstractButton)
                      if b.text() == "运行日志")
    else:
        button = getattr(window.production_panel, field)
    button.setEnabled(True)
    window.settings_button.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.wait(50)
    unfocused = button.grab().toImage()
    button.setFocus(Qt.FocusReason.TabFocusReason)
    qtbot.wait(50)
    assert button.hasFocus()
    assert button.grab().toImage() != unfocused
