"""GUI-only Fluent initialization; never persist third-party theme settings."""

from PySide6.QtGui import QColor
from qfluentwidgets import Theme, setTheme, setThemeColor

_initialized = False


def initialize_fluent() -> None:
    global _initialized
    if _initialized:
        return
    setTheme(Theme.LIGHT, save=False)
    setThemeColor(QColor("#28765B"), save=False)
    _initialized = True
