"""Main window for the Tenmin desktop GUI."""

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QVBoxLayout,
    QWidget,
)

from tenmin.gui.project_store import ProjectStore


class MainWindow(QMainWindow):
    """Top-level Tenmin application window."""

    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Tenmin")
        content = QWidget(self)
        layout = QVBoxLayout(content)
        self.project_list = QListWidget(content)
        self.discovery_errors = QLabel(content)
        self.discovery_errors.setWordWrap(True)
        layout.addWidget(self.project_list)
        layout.addWidget(self.discovery_errors)
        self.setCentralWidget(content)

    def refresh_projects(self, work_dir: Path) -> None:
        """Refresh the project list and display invalid project configuration errors."""
        store = ProjectStore(work_dir)
        records = store.discover()
        self.project_list.clear()
        for record in records:
            item = QListWidgetItem(f"{record.slug} — {record.show}")
            item.setData(Qt.ItemDataRole.UserRole, record)
            self.project_list.addItem(item)
        self.discovery_errors.setText("\n".join(store.discovery_errors))
