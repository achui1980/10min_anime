"""Common project settings exposed by the desktop GUI."""

from __future__ import annotations

import re
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

from PySide6.QtCore import Signal
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from tenmin.config import ProjectConfig
from tenmin.pipeline import dump_round_trip, load_round_trip

_PROVIDERS = (
    ("Gemini", "gemini"),
    ("MiniMax", "minimax"),
    ("OpenAI-compatible", "openai_compatible"),
)
_RATE_PATTERN = re.compile(r"[+-]\d+%\Z")


def _section(data: MutableMapping[str, Any], name: str) -> MutableMapping[str, Any]:
    value = data.get(name)
    if value is None:
        value = {}
        data[name] = value
    if not isinstance(value, MutableMapping):
        raise ValueError(f"project.yaml 的 {name} 必须是配置映射")
    return value


def apply_common_config(
    project_file: Path,
    *,
    llm_provider: str,
    llm_model: str,
    voice: str,
    rate: str,
    hardsub: bool,
    subtitle_font_name: str,
) -> ProjectConfig:
    """Validate and atomically update only the common GUI settings."""
    project_file = Path(project_file)
    if not llm_model.strip() or not voice.strip() or not subtitle_font_name.strip():
        raise ValueError("模型、配音和字幕字体不能为空")
    if not _RATE_PATTERN.fullmatch(rate):
        raise ValueError("语速必须是带正负号的百分比，例如 +0% 或 -10%")

    round_trip, data = load_round_trip(project_file)
    if not isinstance(data, MutableMapping):
        raise ValueError("project.yaml 顶层必须是配置映射")

    llm = _section(data, "llm")
    render = _section(data, "render")
    ocr = _section(data, "ocr")
    llm["provider"] = llm_provider
    llm["model"] = llm_model
    render["voice"] = voice
    render["rate"] = rate
    render["subtitle_font_name"] = subtitle_font_name
    ocr["enabled"] = hardsub

    config = ProjectConfig.model_validate(data)
    dump_round_trip(project_file, round_trip, data)
    return config


class CommonConfigForm(QWidget):
    """Editable form for the small set of project-wide GUI settings."""

    saved = Signal()

    def __init__(self, project_file: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.project_file = Path(project_file)
        self.provider_combo = QComboBox(self)
        for label, value in _PROVIDERS:
            self.provider_combo.addItem(label, value)
        self.model_edit = QLineEdit(self)
        self.voice_edit = QLineEdit(self)
        self.rate_edit = QLineEdit(self)
        self.hardsub_checkbox = QCheckBox("片源为硬字幕", self)
        self.subtitle_font_edit = QLineEdit(self)
        self.status_label = QLabel(self)
        self.status_label.setWordWrap(True)
        self.save_button = QPushButton("保存项目设置", self)
        self.save_button.setProperty("actionRole", "primary")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(16)
        explanation = QLabel(
            "保存后回写当前项目 YAML；其他高级参数继续在 YAML 中修改。"
            "API key 使用 .env 或环境变量。",
            self,
        )
        explanation.setWordWrap(True)
        explanation.setProperty("textRole", "secondary")
        layout.addWidget(explanation)
        for title, rows in (
            ("解说模型", (("LLM 提供方", self.provider_combo), ("模型", self.model_edit))),
            ("配音", (("声音", self.voice_edit), ("语速", self.rate_edit))),
            ("字幕与片源", (("字幕字体", self.subtitle_font_edit), ("", self.hardsub_checkbox))),
        ):
            group = QGroupBox(title, self)
            fields = QFormLayout(group)
            fields.setSpacing(8)
            fields.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
            for label, control in rows:
                control.setAccessibleName(f"{title} · {label or '片源为硬字幕'}")
                fields.addRow(label, control)
            layout.addWidget(group)
        self.rate_edit.setToolTip("带正负号的百分比，例如 +0% 或 -10%")
        self.hardsub_checkbox.setToolTip("片源画面含硬字幕时启用 OCR，识别方式由项目 YAML 配置决定")
        layout.addWidget(self.status_label)
        layout.addWidget(self.save_button)
        layout.addStretch()
        self.save_button.clicked.connect(self.save)
        self._load_values()

    def _load_values(self) -> None:
        _, data = load_round_trip(self.project_file)
        config = ProjectConfig.model_validate(data)
        self.provider_combo.setCurrentIndex(
            self.provider_combo.findData(config.llm.provider)
        )
        self.model_edit.setText(config.llm.model)
        self.voice_edit.setText(config.render.voice)
        self.rate_edit.setText(config.render.rate)
        self.hardsub_checkbox.setChecked(config.ocr.enabled)
        self.subtitle_font_edit.setText(config.render.subtitle_font_name)

    def save(self) -> None:
        try:
            provider = self.provider_combo.currentData()
            if provider not in {value for _, value in _PROVIDERS}:
                raise ValueError("请选择受支持的 LLM 提供方")
            model = self.model_edit.text().strip()
            voice = self.voice_edit.text().strip()
            font_name = self.subtitle_font_edit.text().strip()
            if not model or not voice or not font_name:
                raise ValueError("模型、配音和字幕字体不能为空")
            apply_common_config(
                self.project_file,
                llm_provider=provider,
                llm_model=model,
                voice=voice,
                rate=self.rate_edit.text().strip(),
                hardsub=self.hardsub_checkbox.isChecked(),
                subtitle_font_name=font_name,
            )
        except (OSError, ValueError) as error:
            self.status_label.setText(f"无法保存：{error}")
            return
        self.status_label.setText("设置已保存")
        self.saved.emit()
