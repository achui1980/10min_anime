"""Application entry point for the Tenmin desktop GUI."""

import sys

from PySide6.QtWidgets import QApplication

from tenmin.gui.main_window import MainWindow


def create_app() -> tuple[QApplication, MainWindow]:
    """Create the Qt application and its main window."""
    app = QApplication.instance() or QApplication(sys.argv)
    window = MainWindow()
    return app, window


def main() -> int:
    """Run the Tenmin desktop GUI."""
    app, window = create_app()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
