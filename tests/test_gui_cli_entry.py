import tomllib
from pathlib import Path


def test_tenmin_gui_script_points_to_gui_main():
    project_root = Path(__file__).resolve().parents[1]
    with (project_root / "pyproject.toml").open("rb") as pyproject_file:
        project = tomllib.load(pyproject_file)

    scripts = project["project"]["scripts"]
    assert scripts["tenmin"] == "tenmin.cli:app"
    assert scripts["tenmin-gui"] == "tenmin.gui.app:main"
