"""Main window for the Tenmin desktop GUI."""

from PySide6.QtWidgets import QMainWindow


class MainWindow(QMainWindow):
    """Top-level Tenmin application window."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Tenmin")
