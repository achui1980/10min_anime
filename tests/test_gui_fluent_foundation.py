import os
import subprocess
import sys
from unittest.mock import Mock

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractButton, QLabel, QVBoxLayout, QWidget

from tenmin.gui.widgets.navigation import WorkbenchNavigation


def test_click_and_programmatic_navigation_share_stack(qtbot):
    nav = WorkbenchNavigation()
    qtbot.addWidget(nav)
    pages = {key: QWidget() for key in ("production", "settings", "logs")}
    titles = {"production": "制作与剧集", "settings": "项目设置", "logs": "运行日志"}
    changes = []
    for key, page in pages.items():
        nav.add_page(key, titles[key], page)
    nav.currentChanged.connect(changes.append)
    nav.show()
    button = next(b for b in nav.pivot.findChildren(QAbstractButton) if b.text() == "项目设置")
    qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
    assert nav.current_key() == "settings"
    assert nav.stack.currentWidget() is pages["settings"]
    assert changes == ["settings"]
    nav.set_current("logs")
    nav.set_current("logs")
    assert nav.stack.currentWidget() is pages["logs"]
    assert changes == ["settings", "logs"]


def test_first_page_and_direct_stack_changes_sync_pivot(qtbot):
    nav = WorkbenchNavigation()
    qtbot.addWidget(nav)
    assert nav.current_key() is None
    changes = []
    nav.currentChanged.connect(changes.append)
    first, second = QWidget(), QWidget()
    nav.add_page("production", "制作与剧集", first)
    nav.add_page("settings", "项目设置", second)
    assert nav.current_key() == "production"
    assert nav.pivot.currentRouteKey() == "production"
    assert changes == ["production"]
    nav.stack.setCurrentWidget(second)
    nav.stack.setCurrentWidget(second)
    assert nav.current_key() == "settings"
    assert nav.pivot.currentRouteKey() == "settings"
    assert changes == ["production", "settings"]
    assert nav.layout().contentsMargins().isNull()


def test_unknown_route_does_not_change_selection(qtbot):
    nav = WorkbenchNavigation()
    qtbot.addWidget(nav)
    nav.add_page("production", "制作与剧集", QWidget())
    changes = []
    nav.currentChanged.connect(changes.append)
    with pytest.raises(ValueError):
        nav.set_current("missing")
    assert nav.current_key() == "production"
    assert nav.pivot.currentRouteKey() == "production"
    assert changes == []


@pytest.mark.parametrize("key", ["production", "", "   "])
def test_invalid_or_duplicate_key_does_not_mutate_pages(qtbot, key):
    nav = WorkbenchNavigation()
    qtbot.addWidget(nav)
    first = QWidget()
    nav.add_page("production", "制作与剧集", first)
    rejected = QWidget()
    qtbot.addWidget(rejected)
    changes = []
    nav.currentChanged.connect(changes.append)
    with pytest.raises(ValueError):
        nav.add_page(key, "重复或无效", rejected)
    assert nav.stack.count() == 1
    assert nav.stack.currentWidget() is first
    assert nav.pivot.currentRouteKey() == "production"
    assert rejected.parent() is None
    assert changes == []


def test_fluent_initialization_is_once_and_never_saves(qapp, monkeypatch):
    from qfluentwidgets import Theme

    from tenmin.gui import fluent

    monkeypatch.setattr(fluent, "_initialized", False)
    theme, color = Mock(), Mock()
    families = Mock()
    monkeypatch.setattr(fluent, "setTheme", theme)
    monkeypatch.setattr(fluent, "setThemeColor", color)
    monkeypatch.setattr(fluent, "setFontFamilies", families)
    fluent.initialize_fluent()
    fluent.initialize_fluent()
    theme.assert_called_once_with(Theme.LIGHT, save=False)
    assert color.call_count == 1
    args, kwargs = color.call_args
    assert args[0].name() == "#28765b"
    assert kwargs == {"save": False}
    from PySide6.QtGui import QFontInfo

    families.assert_called_once_with([QFontInfo(qapp.font()).family()], save=False)


def test_failed_initialization_can_be_retried(qapp, monkeypatch):
    from tenmin.gui import fluent

    monkeypatch.setattr(fluent, "_initialized", False)
    theme = Mock()
    color = Mock(side_effect=[RuntimeError("theme failed"), None])
    monkeypatch.setattr(fluent, "setTheme", theme)
    monkeypatch.setattr(fluent, "setThemeColor", color)
    with pytest.raises(RuntimeError, match="theme failed"):
        fluent.initialize_fluent()
    assert not fluent._initialized
    fluent.initialize_fluent()
    assert fluent._initialized
    assert theme.call_count == color.call_count == 2


def test_window_theme_is_idempotent_without_config_files(qtbot, tmp_path, monkeypatch):
    from tenmin.gui import fluent
    from tenmin.gui.theme import apply_workbench_theme

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(fluent, "_initialized", False)
    for text in ("制作与剧集", "运行日志"):
        window = QWidget()
        qtbot.addWidget(window)
        layout = QVBoxLayout(window)
        label = QLabel(text)
        layout.addWidget(label)
        apply_workbench_theme(window)
        font, stylesheet = window.font(), window.styleSheet()
        # GUI initialization must still run before the per-window early return.
        fluent._initialized = False
        apply_workbench_theme(window)
        assert fluent._initialized
        assert label.text() == text
        assert layout.count() == 1
        assert window.font() == font
        assert window.styleSheet() == stylesheet
    assert list(tmp_path.iterdir()) == []


def test_cli_import_does_not_import_gui(tmp_path):
    result = subprocess.run(
        [sys.executable, "-c", "import tenmin.cli, sys; "
         "assert 'qfluentwidgets' not in sys.modules; "
         "assert 'PySide6.QtWidgets' not in sys.modules"],
        cwd=tmp_path, env=os.environ.copy(), capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr


def test_owned_theme_does_not_repaint_fluent_controls(qtbot):
    from qfluentwidgets import LineEdit, PrimaryPushButton

    from tenmin.gui.fluent import initialize_fluent
    from tenmin.gui.theme import apply_workbench_theme

    initialize_fluent()
    window = QWidget()
    qtbot.addWidget(window)
    font = window.font()
    font.setPixelSize(14)
    window.setFont(font)
    layout = QVBoxLayout(window)
    button = PrimaryPushButton("开始制作", window)
    edit = LineEdit(window)
    edit.setText("项目名称")
    for control in (button, edit):
        control.setFixedSize(220, 40)
        layout.addWidget(control)
    nav = WorkbenchNavigation(window)
    nav.add_page("production", "制作与剧集", QWidget())
    layout.addWidget(nav)
    window.show()
    window.clearFocus()
    edit.clearFocus()
    button.clearFocus()
    qtbot.wait(200)
    before = [control.grab().toImage() for control in (button, edit)]
    apply_workbench_theme(window)
    qtbot.wait(200)
    for control, image in zip((button, edit), before, strict=True):
        # Ignore transparent outer corners: they correctly expose the new workspace surface.
        interior = control.rect().adjusted(5, 5, -5, -5)
        assert control.grab().toImage().copy(interior) == image.copy(interior)
    assert nav.pivot.currentRouteKey() == "production"
    selectors = [
        rule.split("{")[0].strip() for rule in window.styleSheet().split("}") if "{" in rule
    ]
    for selector_group in selectors:
        for selector in selector_group.split(","):
            selector = selector.strip()
            assert (
                selector.startswith(("QWidget[", "QLabel["))
                or selector.startswith("ProjectList > QListWidget")
                or selector.startswith("LogPanel > QPlainTextEdit")
            ), selector
