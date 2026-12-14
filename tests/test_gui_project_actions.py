import subprocess
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox

from tenmin.gui import project_store
from tenmin.gui.main_window import MainWindow
from tenmin.gui.project_store import ProjectStore


@pytest.fixture
def project(tmp_path: Path) -> tuple[ProjectStore, Path]:
    store = ProjectStore(tmp_path / "work")
    record = store.create(slug="saijo", show="Saijo")
    return store, record.project_file.parent


def test_trash_requires_explicit_confirmation(project, monkeypatch):
    store, directory = project
    calls = []
    monkeypatch.setattr(project_store, "_move_to_trash", calls.append, raising=False)

    with pytest.raises(PermissionError):
        store.move_to_trash(directory)

    assert directory.is_dir()
    assert calls == []


def test_confirmed_trash_uses_resolved_project_path(project, monkeypatch):
    store, directory = project
    calls = []
    monkeypatch.setattr(project_store, "_move_to_trash", calls.append, raising=False)

    store.move_to_trash(directory, confirmed=True)

    assert calls == [directory.resolve()]


def test_trash_rejects_outside_and_escaping_symlink(project, tmp_path, monkeypatch):
    store, directory = project
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "project.yaml").write_text("show: Outside\nslug: outside\n")
    link = store.work_dir / "escape"
    link.symlink_to(outside, target_is_directory=True)
    calls = []
    monkeypatch.setattr(project_store, "_move_to_trash", calls.append, raising=False)

    for path in (outside, link, store.work_dir, directory / "project.yaml"):
        with pytest.raises(ValueError):
            store.move_to_trash(path, confirmed=True)
    assert calls == []


def test_trash_rejects_symlink_to_another_project(project, monkeypatch):
    store, _ = project
    target_record = store.create(slug="target", show="Target")
    target = target_record.project_file.parent
    link = store.work_dir / "alias"
    link.symlink_to(target, target_is_directory=True)
    calls = []
    monkeypatch.setattr(project_store, "_move_to_trash", calls.append, raising=False)

    with pytest.raises(ValueError):
        store.move_to_trash(link, confirmed=True)

    assert target.is_dir()
    assert target_record.project_file.is_file()
    assert calls == []


def test_trash_rejects_directory_without_project_yaml(project, monkeypatch):
    store, _ = project
    directory = store.work_dir / "not-a-project"
    directory.mkdir()
    calls = []
    monkeypatch.setattr(project_store, "_move_to_trash", calls.append, raising=False)

    with pytest.raises(ValueError):
        store.move_to_trash(directory, confirmed=True)
    assert calls == []


def test_trash_rejects_nested_project_directory(project, monkeypatch):
    store, _ = project
    directory = store.work_dir / "nested" / "project"
    directory.mkdir(parents=True)
    (directory / "project.yaml").write_text("show: Nested\nslug: nested\n")
    calls = []
    monkeypatch.setattr(project_store, "_move_to_trash", calls.append, raising=False)

    with pytest.raises(ValueError):
        store.move_to_trash(directory, confirmed=True)
    assert calls == []


def test_trash_helper_rejects_non_macos(project, monkeypatch):
    store, directory = project
    monkeypatch.setattr(sys, "platform", "linux")

    with pytest.raises(RuntimeError, match="macOS"):
        store.move_to_trash(directory, confirmed=True)
    assert directory.is_dir()


def test_trash_helper_passes_path_as_separate_argument(project, monkeypatch):
    store, directory = project
    unusual = directory.with_name('项目 "quoted"; $example')
    directory.rename(unusual)
    calls = []
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: calls.append((a, kw)))

    store.move_to_trash(unusual, confirmed=True)

    args, kwargs = calls[0]
    assert args[0][-1] == str(unusual.resolve())
    assert str(unusual.resolve()) not in args[0][-2]
    assert kwargs["check"] is True
    assert not kwargs.get("shell", False)


def test_trash_helper_surfaces_subprocess_failure(project, monkeypatch):
    store, directory = project
    monkeypatch.setattr(sys, "platform", "darwin")

    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(1, args[0], stderr="Finder denied access")

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises((OSError, RuntimeError, subprocess.CalledProcessError)):
        store.move_to_trash(directory, confirmed=True)


def test_cancel_trash_keeps_selection_and_project(project, qtbot, monkeypatch):
    store, directory = project
    window = MainWindow()
    qtbot.addWidget(window)
    window.refresh_projects(store.work_dir)
    window.project_list.list_widget.setCurrentRow(0)
    calls = []
    monkeypatch.setattr(project_store, "_move_to_trash", calls.append, raising=False)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.No
    )

    qtbot.mouseClick(window.project_list.trash_button, Qt.MouseButton.LeftButton)

    assert calls == []
    assert directory.is_dir()
    assert window.project_list.count() == 1
    assert window._record is not None


def test_confirm_trash_refreshes_and_clears_project(project, qtbot, monkeypatch):
    store, directory = project
    window = MainWindow()
    qtbot.addWidget(window)
    window.refresh_projects(store.work_dir)
    window.project_list.list_widget.setCurrentRow(0)
    moved = []

    def fake_trash(path):
        moved.append(path)
        path.rename(path.parent.parent / "trashed")

    monkeypatch.setattr(project_store, "_move_to_trash", fake_trash, raising=False)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Yes
    )

    qtbot.mouseClick(window.project_list.trash_button, Qt.MouseButton.LeftButton)

    assert moved == [directory.resolve()]
    assert window.project_list.count() == 0
    assert window._record is None
    assert window.settings_label.text() == "请选择项目"


def test_trash_failure_is_visible_and_keeps_project(project, qtbot, monkeypatch):
    store, directory = project
    window = MainWindow()
    qtbot.addWidget(window)
    window.refresh_projects(store.work_dir)
    window.project_list.list_widget.setCurrentRow(0)
    monkeypatch.setattr(
        QMessageBox, "question", lambda *args, **kwargs: QMessageBox.StandardButton.Yes
    )

    def fail(path):
        raise OSError("permission denied")

    monkeypatch.setattr(project_store, "_move_to_trash", fail, raising=False)
    qtbot.mouseClick(window.project_list.trash_button, Qt.MouseButton.LeftButton)

    assert "permission denied" in window.detail_error.text()
    assert directory.is_dir()
    assert window.project_list.count() == 1
