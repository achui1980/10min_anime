from tenmin.gui.app import create_app


def test_create_app_returns_qapplication_and_window(qtbot):
    app, window = create_app()
    assert app is not None
    qtbot.addWidget(window)
    window.show()
    assert window.windowTitle() == "Tenmin"
