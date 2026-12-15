from pathlib import Path

import pytest
from PySide6.QtCore import Qt

from tenmin.gui.main_window import MainWindow
from tenmin.gui.project_store import ProjectRecord, ProjectStore


def test_discovery_finds_only_valid_project_dirs_in_sorted_order(tmp_path: Path):
    for slug in ("zeta", "alpha"):
        project_dir = tmp_path / slug
        project_dir.mkdir()
        (project_dir / "project.yaml").write_text(
            f"show: {slug.title()}\nslug: {slug}\n", encoding="utf-8"
        )
    (tmp_path / "missing-config").mkdir()
    (tmp_path / "not-a-project.yaml").write_text("show: ignored\nslug: ignored\n")

    records = ProjectStore(tmp_path).discover()

    assert [record.slug for record in records] == ["alpha", "zeta"]


def test_discovery_ignores_symlink_to_project_in_workdir(tmp_path: Path):
    store = ProjectStore(tmp_path)
    record = store.create(slug="saijo", show="Saijo")
    (tmp_path / "alias").symlink_to(tmp_path / "saijo", target_is_directory=True)

    assert store.discover() == [record]


def test_discovery_surfaces_invalid_project_config(tmp_path: Path):
    project_dir = tmp_path / "broken"
    project_dir.mkdir()
    (project_dir / "project.yaml").write_text("show: [invalid\n", encoding="utf-8")
    store = ProjectStore(tmp_path)

    assert store.discover() == []
    assert len(store.discovery_errors) == 1
    assert "broken/project.yaml" in store.discovery_errors[0]


def test_discovery_surfaces_non_file_project_yaml(tmp_path: Path):
    project_dir = tmp_path / "broken"
    project_dir.mkdir()
    (project_dir / "project.yaml").mkdir()
    store = ProjectStore(tmp_path)

    assert store.discover() == []
    assert len(store.discovery_errors) == 1
    assert "project.yaml" in store.discovery_errors[0]


def test_create_uses_project_template_and_informational_languages(tmp_path: Path):
    store = ProjectStore(tmp_path)

    record = store.create(
        slug="saijo",
        show="Saijo",
        source_language="ja",
        target_language="zh",
        provider="minimax",
        model="MiniMax-M3",
        voice="zh-CN-YunxiNeural",
        rate="+0%",
    )
    config = store.load(record)

    assert record.project_file == tmp_path / "saijo" / "project.yaml"
    assert record.project_file.is_file()
    assert (tmp_path / "saijo" / "srt").is_dir()
    assert config.show == "Saijo"
    assert config.slug == "saijo"
    assert config.episodes == []
    assert config.llm.provider == "minimax"
    assert config.llm.model == "MiniMax-M3"
    assert config.render.voice == "zh-CN-YunxiNeural"
    assert config.render.rate == "+0%"
    assert "source_language" not in record.project_file.read_text(encoding="utf-8")
    assert "target_language" not in record.project_file.read_text(encoding="utf-8")


def test_load_binds_project_root_to_config_directory(tmp_path: Path):
    store = ProjectStore(tmp_path)
    record = store.create(slug="saijo", show="Saijo")

    config = store.load(record)

    assert config.root == (tmp_path / "saijo").resolve()


def test_create_rejects_existing_project_directory_without_overwriting(tmp_path: Path):
    project_dir = tmp_path / "saijo"
    project_dir.mkdir()
    existing_file = project_dir / "keep.txt"
    existing_file.write_text("keep", encoding="utf-8")

    with pytest.raises(FileExistsError):
        ProjectStore(tmp_path).create(slug="saijo", show="Saijo")

    assert existing_file.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("slug", ["../outside", "nested/project", "", ".", "UPPER"])
def test_create_rejects_unsafe_slug_without_writing(tmp_path: Path, slug: str):
    store = ProjectStore(tmp_path)

    with pytest.raises(ValueError):
        store.create(slug=slug, show="Unsafe")

    assert list(tmp_path.iterdir()) == []


def test_main_window_refresh_shows_projects_and_surfaces_errors(qtbot, tmp_path: Path):
    project_dir = tmp_path / "saijo"
    project_dir.mkdir()
    (project_dir / "project.yaml").write_text(
        "show: Saijo\nslug: saijo\n", encoding="utf-8"
    )
    broken_dir = tmp_path / "broken"
    broken_dir.mkdir()
    (broken_dir / "project.yaml").write_text("not: [valid\n", encoding="utf-8")
    window = MainWindow()
    qtbot.addWidget(window)

    window.refresh_projects(tmp_path)

    assert window.project_list.count() == 1
    item = window.project_list.item(0)
    assert item.text() == "saijo — Saijo"
    assert item.data(Qt.ItemDataRole.UserRole) == ProjectRecord(
        slug="saijo", show="Saijo", project_file=project_dir / "project.yaml"
    )
    assert "broken/project.yaml" in window.discovery_errors.text()
