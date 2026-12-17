from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QGroupBox, QLabel

from tenmin.config import load_project
from tenmin.gui.config_form import CommonConfigForm, apply_common_config
from tenmin.gui.project_store import ProjectStore
from tenmin.gui.project_wizard import ProjectWizard
from tenmin.pipeline import load_round_trip


def test_apply_common_config_preserves_comments_and_unexposed_values(tmp_path: Path):
    project_file = tmp_path / "project.yaml"
    project_file.write_text(
        "show: Example\n"
        "slug: example\n"
        "target_seconds: 300  # preserve this comment\n"
        "llm:\n"
        "  provider: minimax\n"
        "  model: old-model\n"
        "  temperature: 0.4\n"
        "render:\n"
        "  voice: old-voice\n"
        "  rate: '+0%'\n"
        "  subtitle_font_name: Old Font\n"
        "  crf: '18'\n"
        "ocr:\n"
        "  enabled: false\n"
        "  language: ja\n",
        encoding="utf-8",
    )

    apply_common_config(
        project_file,
        llm_provider="gemini",
        llm_model="new-model",
        voice="new-voice",
        rate="+15%",
        hardsub=True,
        subtitle_font_name="New Font",
    )

    config = load_project(project_file)
    text = project_file.read_text(encoding="utf-8")
    assert config.llm.provider == "gemini"
    assert config.llm.model == "new-model"
    assert config.render.voice == "new-voice"
    assert config.render.rate == "+15%"
    assert config.render.subtitle_font_name == "New Font"
    assert config.ocr.enabled is True
    assert config.llm.temperature == 0.4
    assert config.render.crf == "18"
    assert config.ocr.language == "ja"
    assert "target_seconds: 300  # preserve this comment" in text


@pytest.mark.parametrize(
    ("llm_provider", "rate"),
    [("unsupported", "+15%"), ("gemini", "fast")],
)
def test_apply_common_config_does_not_write_invalid_updates(
    tmp_path: Path, llm_provider: str, rate: str
):
    project_file = tmp_path / "project.yaml"
    project_file.write_text("show: Example\nslug: example\n", encoding="utf-8")
    original = project_file.read_bytes()

    with pytest.raises(ValueError):
        apply_common_config(
            project_file,
            llm_provider=llm_provider,
            llm_model="new-model",
            voice="new-voice",
            rate=rate,
            hardsub=False,
            subtitle_font_name="New Font",
        )

    assert project_file.read_bytes() == original


def test_common_config_form_saves_selected_values(qtbot, tmp_path: Path):
    record = ProjectStore(tmp_path).create(slug="sample", show="Sample")
    record.project_file.write_text(
        "show: Sample\nslug: sample\n"
        "target_seconds: 321  # keep unrelated creative setting\n",
        encoding="utf-8",
    )
    form = CommonConfigForm(record.project_file)
    qtbot.addWidget(form)
    form.provider_combo.setCurrentIndex(form.provider_combo.findData("openai_compatible"))
    form.model_edit.setText("custom-model")
    form.voice_edit.setText("custom-voice")
    form.rate_edit.setText("-5%")
    form.hardsub_checkbox.setChecked(True)
    form.subtitle_font_edit.setText("Custom Font")

    qtbot.mouseClick(form.save_button, Qt.MouseButton.LeftButton)

    config = load_project(record.project_file)
    assert config.llm.provider == "openai_compatible"
    assert config.llm.model == "custom-model"
    assert config.render.voice == "custom-voice"
    assert config.render.rate == "-5%"
    assert config.ocr.enabled is True
    assert config.render.subtitle_font_name == "Custom Font"
    assert config.target_seconds == 321
    assert "# keep unrelated creative setting" in record.project_file.read_text(encoding="utf-8")
    _, data = load_round_trip(record.project_file)
    assert set(data) == {"show", "slug", "target_seconds", "llm", "render", "ocr"}
    assert set(data["llm"]) == {"provider", "model"}
    assert set(data["render"]) == {"voice", "rate", "subtitle_font_name"}
    assert set(data["ocr"]) == {"enabled"}
    assert {group.title() for group in form.findChildren(QGroupBox)} == {
        "解说模型", "配音", "字幕与片源",
    }
    assert any("YAML" in label.text() for label in form.findChildren(QLabel))


def test_project_wizard_exposes_fields_and_creates_using_valid_values(qtbot, tmp_path: Path):
    class RecordingStore(ProjectStore):
        calls: list[dict[str, str]]

        def __init__(self, work_dir: Path) -> None:
            super().__init__(work_dir)
            self.calls = []

        def create(self, **values: str):
            self.calls.append(values)
            return super().create(**values)

    store = RecordingStore(tmp_path)
    wizard = ProjectWizard(store)
    qtbot.addWidget(wizard)

    for field in (
        wizard.slug_edit,
        wizard.show_edit,
        wizard.source_language_combo,
        wizard.target_language_combo,
        wizard.provider_combo,
        wizard.model_edit,
        wizard.voice_edit,
        wizard.rate_edit,
    ):
        assert field is not None
    assert "仅供参考" in wizard.language_help.text()
    assert "不会影响" in wizard.language_help.text()

    wizard.slug_edit.setText("sample-show")
    wizard.show_edit.setText("Sample Show")
    wizard.source_language_combo.setCurrentIndex(
        wizard.source_language_combo.findData("ja")
    )
    wizard.target_language_combo.setCurrentIndex(
        wizard.target_language_combo.findData("zh")
    )
    wizard.provider_combo.setCurrentIndex(wizard.provider_combo.findData("gemini"))
    wizard.model_edit.setText("gemini-flash-latest")
    wizard.voice_edit.setText("zh-CN-XiaoxiaoNeural")
    wizard.rate_edit.setText("+10%")

    qtbot.mouseClick(
        wizard.confirm_button,
        Qt.MouseButton.LeftButton,
    )

    assert wizard.result() == wizard.DialogCode.Accepted
    record = store.discover()[0]
    config = store.load(record)
    assert (record.slug, record.show) == ("sample-show", "Sample Show")
    assert config.llm.provider == "gemini"
    assert config.llm.model == "gemini-flash-latest"
    assert config.render.voice == "zh-CN-XiaoxiaoNeural"
    assert config.render.rate == "+10%"
    assert store.calls == [
        {
            "slug": "sample-show",
            "show": "Sample Show",
            "source_language": "ja",
            "target_language": "zh",
            "provider": "gemini",
            "model": "gemini-flash-latest",
            "voice": "zh-CN-XiaoxiaoNeural",
            "rate": "+10%",
        }
    ]
    assert "source_language" not in record.project_file.read_text(encoding="utf-8")
    assert "target_language" not in record.project_file.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("slug_edit", "../bad"),
        ("show_edit", " "),
        ("model_edit", ""),
        ("rate_edit", "fast"),
    ],
)
def test_project_wizard_rejects_invalid_values_without_creating(
    qtbot, tmp_path: Path, field: str, value: str
):
    wizard = ProjectWizard(ProjectStore(tmp_path))
    qtbot.addWidget(wizard)
    wizard.slug_edit.setText("valid-slug")
    wizard.show_edit.setText("Valid Show")
    wizard.model_edit.setText("valid-model")
    getattr(wizard, field).setText(value)

    wizard.accept()

    assert wizard.result() != wizard.DialogCode.Accepted
    assert list(tmp_path.iterdir()) == []


def test_project_wizard_rejects_unsupported_provider(qtbot, tmp_path: Path):
    wizard = ProjectWizard(ProjectStore(tmp_path))
    qtbot.addWidget(wizard)
    wizard.slug_edit.setText("valid-slug")
    wizard.show_edit.setText("Valid Show")
    wizard.model_edit.setText("valid-model")
    wizard.provider_combo.addItem("Unsupported", userData="unsupported")
    wizard.provider_combo.setCurrentIndex(wizard.provider_combo.count() - 1)

    wizard.accept()

    assert wizard.result() != wizard.DialogCode.Accepted
    assert list(tmp_path.iterdir()) == []


def test_project_wizard_rejects_duplicate_slug(qtbot, tmp_path: Path):
    store = ProjectStore(tmp_path)
    store.create(slug="taken", show="Existing")
    wizard = ProjectWizard(store)
    qtbot.addWidget(wizard)
    wizard.slug_edit.setText("taken")
    wizard.show_edit.setText("Another Show")
    wizard.model_edit.setText("valid-model")

    wizard.accept()

    assert wizard.result() != wizard.DialogCode.Accepted
    assert (tmp_path / "taken" / "project.yaml").is_file()
    assert len(store.discover()) == 1
