"""Owned surfaces/text and an opt-in keyboard-focus correction for owned actions."""

from PySide6.QtGui import QFont, QFontInfo
from PySide6.QtWidgets import QAbstractButton, QCheckBox, QWidget

from tenmin.gui.fluent import initialize_fluent

WORKSPACE = "#F4F6F3"
SIDEBAR = "#EEF1EB"
CARD = "#FFFFFF"
TEXT = "#25332C"
PRIMARY = "#28765B"
DIVIDER = "#E4E9E3"

_STYLESHEET = f"""
QWidget[workbench="true"] {{ background-color: {WORKSPACE}; color: {TEXT}; }}
QWidget[surface="sidebar"] {{ background-color: {SIDEBAR}; color: {TEXT}; }}
QWidget[surface="card"] {{
    background-color: {CARD}; border: 1px solid {DIVIDER}; border-radius: 12px;
}}
QLabel[textRole="title"] {{ color: {TEXT}; font-size: 24px; font-weight: 600; }}
QLabel[textRole="heading"] {{ color: {TEXT}; font-weight: 600; }}
QLabel[textRole="secondary"] {{ color: #53645A; }}
QLabel[textRole="error"], QLabel[status="failed"] {{ color: #A12D35; }}
QLabel[status="running"], QLabel[status="completed"], QLabel[status="success"] {{
    color: {PRIMARY}; font-weight: 600;
}}
QLabel[status="reused"] {{ color: #435E70; }}
QLabel[status="check_incomplete"], QLabel[status="warnings"] {{ color: #80551A; }}
QLabel[status="pending"], QLabel[status="stopped"] {{ color: #53645A; }}
LogPanel > QPlainTextEdit {{
    color: {TEXT};
    background-color: {CARD}; border: 1px solid #B6C5BB; border-radius: 8px;
    padding: 4px 8px; selection-background-color: {PRIMARY}; selection-color: white;
}}
ProjectList > QListWidget {{
    color: {TEXT}; background-color: {SIDEBAR}; border: none; border-radius: 8px;
}}
ProjectList > QListWidget::item {{ padding: 12px 8px; border-left: 3px solid transparent; }}
ProjectList > QListWidget::item:hover {{ background-color: #E4ECE2; }}
ProjectList > QListWidget::item:selected {{
    color: {TEXT}; background-color: #DCEBDD; border-left: 3px solid {PRIMARY};
}}
ProjectList > QListWidget:focus, LogPanel > QPlainTextEdit:focus {{
    border: 2px solid {PRIMARY};
}}
"""


def enable_action_focus(*buttons: QAbstractButton) -> None:
    """Opt owned actions/choices into visible focus, retaining Fluent's other states.

    Fluent 1.11.3 paints identical focused/unfocused buttons on this host. A local,
    property-scoped rule is necessary because each Fluent control owns its QSS;
    a parent rule cannot override it. Unmarked third-party descendants are untouched.
    """
    for button in buttons:
        if button.property("tenminActionFocus"):
            continue
        button.setProperty("tenminActionFocus", True)
        rule = (
            'QCheckBox[tenminActionFocus="true"]:focus:enabled { border: 2px solid #153C2E; }'
            if isinstance(button, QCheckBox) else
            'QPushButton[tenminActionFocus="true"]:focus:enabled { border: 2px solid #153C2E; }'
        )
        button.setStyleSheet(button.styleSheet() + "\n" + rule)


def apply_workbench_theme(window: QWidget) -> None:
    """Initialize Fluent, then apply owned styles and the system font once per window."""
    initialize_fluent()
    if window.property("workbenchThemeApplied"):
        return
    font = QFont(window.font())
    if QFontInfo(font).pixelSize() < 13:
        font.setPixelSize(13)
    window.setFont(font)
    window.setProperty("workbench", True)
    window.setStyleSheet(_STYLESHEET)
    window.setProperty("workbenchThemeApplied", True)
