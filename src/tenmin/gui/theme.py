"""Window-scoped workbench styling; keep native widgets and the system font."""

from PySide6.QtGui import QFont, QFontInfo
from PySide6.QtWidgets import QWidget

WORKSPACE = "#F4F6F3"
SIDEBAR = "#EEF1EB"
CARD = "#FFFFFF"
TEXT = "#25332C"
PRIMARY = "#28765B"
DIVIDER = "#E4E9E3"

_STYLESHEET = f"""
QWidget {{ color: {TEXT}; }}
QWidget[workbench="true"] {{ background-color: {WORKSPACE}; }}
QWidget[surface="sidebar"] {{ background-color: {SIDEBAR}; }}
QWidget[surface="card"], QGroupBox {{
    background-color: {CARD}; border: 1px solid {DIVIDER}; border-radius: 12px;
}}
QLabel {{ background: transparent; border: none; }}
QLabel[textRole="title"] {{ font-size: 24px; font-weight: 600; }}
QLabel[textRole="heading"] {{ font-weight: 600; }}
QLabel[textRole="secondary"] {{ color: #53645A; }}
QLabel[textRole="error"], QLabel[status="failed"] {{ color: #A12D35; }}
QLabel[status="running"], QLabel[status="completed"], QLabel[status="success"] {{
    color: {PRIMARY}; font-weight: 600;
}}
QLabel[status="reused"] {{ color: #435E70; }}
QLabel[status="check_incomplete"], QLabel[status="warnings"] {{ color: #80551A; }}
QLabel[status="pending"], QLabel[status="stopped"] {{ color: #53645A; }}
QPushButton, QToolButton {{
    background-color: {CARD}; border: 1px solid #B6C5BB; border-radius: 8px;
    min-height: 32px; padding: 0 12px;
}}
QPushButton:hover, QToolButton:hover {{ background-color: #E8F0E9; border-color: {PRIMARY}; }}
QPushButton:pressed, QToolButton:pressed {{ background-color: #DAE8DE; }}
QPushButton[actionRole="primary"] {{
    background-color: {PRIMARY}; color: white; border-color: {PRIMARY}; font-weight: 600;
}}
QPushButton[actionRole="primary"]:hover {{ background-color: #206047; }}
QPushButton[actionRole="primary"]:pressed {{ background-color: #194D39; }}
QPushButton[actionRole="danger"] {{ color: #A12D35; border-color: #C78D92; }}
QPushButton[actionRole="danger"]:hover {{ background-color: #FBECEE; }}
QLineEdit, QSpinBox, QComboBox, QPlainTextEdit {{
    background-color: {CARD}; border: 1px solid #B6C5BB; border-radius: 8px;
    padding: 4px 8px; selection-background-color: {PRIMARY}; selection-color: white;
}}
QLineEdit, QSpinBox, QComboBox {{ min-height: 32px; }}
QPushButton:focus, QToolButton:focus, QLineEdit:focus, QSpinBox:focus,
QComboBox:focus, QPlainTextEdit:focus, QListWidget:focus {{ border: 2px solid {PRIMARY}; }}
QCheckBox {{ min-height: 32px; spacing: 8px; }}
QCheckBox:focus {{ outline: 2px solid {PRIMARY}; }}
QPushButton:disabled, QToolButton:disabled {{
    background-color: #E8EDE7; color: #607066; border-color: #CCD5CD;
}}
QLineEdit:disabled, QSpinBox:disabled, QComboBox:disabled {{
    background-color: #E8EDE7; color: #607066;
}}
QCheckBox:disabled {{ color: #607066; }}
QListWidget {{ background-color: {SIDEBAR}; border: none; border-radius: 8px; }}
QListWidget::item {{ padding: 12px 8px; border-left: 3px solid transparent; }}
QListWidget::item:hover {{ background-color: #E4ECE2; }}
QListWidget::item:selected {{
    color: {TEXT}; background-color: #DCEBDD; border-left: 3px solid {PRIMARY};
}}
QGroupBox {{ margin-top: 16px; padding: 16px; }}
QGroupBox::title {{ subcontrol-origin: margin; left: 16px; padding: 0 4px; }}
QTabWidget::pane {{ border: 1px solid {DIVIDER}; border-radius: 10px; }}
QTabBar::tab {{ padding: 8px 16px; min-height: 24px; }}
QTabBar::tab:selected {{ color: {PRIMARY}; border-bottom: 2px solid {PRIMARY}; }}
QTabBar::tab:focus {{ border: 2px solid {PRIMARY}; }}
QScrollArea {{ border: none; background-color: {WORKSPACE}; }}
"""


def apply_workbench_theme(window: QWidget) -> None:
    """Apply once to this window only, without mutating QApplication defaults."""
    if window.property("workbenchThemeApplied"):
        return
    font = QFont(window.font())
    if QFontInfo(font).pixelSize() < 13:
        font.setPixelSize(13)
    window.setFont(font)
    window.setProperty("workbench", True)
    window.setStyleSheet(_STYLESHEET)
    window.setProperty("workbenchThemeApplied", True)
