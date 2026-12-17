"""Project creation dialog for the desktop GUI."""

from __future__ import annotations

import re

from PySide6.QtWidgets import (
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import ComboBox, LineEdit, PrimaryPushButton, TransparentPushButton

from tenmin.gui.fluent import initialize_fluent
from tenmin.gui.project_store import ProjectRecord, ProjectStore
from tenmin.gui.theme import enable_action_focus

_SAFE_SLUG = re.compile(r"[a-z0-9][a-z0-9_-]*\Z")
_RATE = re.compile(r"[+-]\d+%\Z")
_PROVIDERS = (
    ("Gemini", "gemini"),
    ("MiniMax", "minimax"),
    ("OpenAI-compatible", "openai_compatible"),
)
_SOURCE_LANGUAGES = (("Japanese", "ja"), ("Chinese", "zh"), ("English", "en"))
_TARGET_LANGUAGES = (("Simplified Chinese", "zh"), ("Traditional Chinese", "zh-TW"))


class ProjectWizard(QDialog):
    """Collect project metadata and create it only after successful validation."""

    def __init__(self, store: ProjectStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        initialize_fluent()
        self.store = store
        self.record: ProjectRecord | None = None
        self.setWindowTitle("新建项目")

        self.slug_edit = LineEdit(self)
        self.slug_edit.setPlaceholderText("例如: my-show")
        self.show_edit = LineEdit(self)
        self.source_language_combo = ComboBox(self)
        self.target_language_combo = ComboBox(self)
        self.provider_combo = ComboBox(self)
        self.model_edit = LineEdit(self)
        self.voice_edit = LineEdit(self)
        self.rate_edit = LineEdit(self)
        for label, value in _SOURCE_LANGUAGES:
            self.source_language_combo.addItem(label, userData=value)
        for label, value in _TARGET_LANGUAGES:
            self.target_language_combo.addItem(label, userData=value)
        for label, value in _PROVIDERS:
            self.provider_combo.addItem(label, userData=value)
        self.source_language_combo.setCurrentIndex(
            self.source_language_combo.findData("ja")
        )
        self.target_language_combo.setCurrentIndex(
            self.target_language_combo.findData("zh")
        )
        self.provider_combo.setCurrentIndex(self.provider_combo.findData("minimax"))
        self.model_edit.setText("MiniMax-M3")
        self.voice_edit.setText("zh-CN-YunxiNeural")
        self.rate_edit.setText("+0%")

        self.language_help = QLabel(
            "源语言和目标语言仅供参考；当前项目配置没有这两个字段，选择不会影响流水线。",
            self,
        )
        self.language_help.setWordWrap(True)
        self.error_label = QLabel(self)
        self.error_label.setWordWrap(True)
        self.confirm_button = PrimaryPushButton("确认", self)
        self.cancel_button = TransparentPushButton("取消", self)
        enable_action_focus(
            self.confirm_button, self.cancel_button, self.provider_combo,
            self.source_language_combo, self.target_language_combo,
        )
        self.confirm_button.setDefault(True)
        actions = QHBoxLayout()
        actions.addStretch()
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.confirm_button)

        fields = QFormLayout()
        for label, control in (
            ("项目 slug", self.slug_edit), ("番剧名称", self.show_edit),
            ("源语言（显示）", self.source_language_combo),
            ("目标语言（显示）", self.target_language_combo),
            ("LLM 提供方", self.provider_combo), ("模型", self.model_edit),
            ("配音", self.voice_edit), ("语速", self.rate_edit),
        ):
            control.setAccessibleName(label)
            fields.addRow(label, control)
        layout = QVBoxLayout(self)
        layout.addLayout(fields)
        layout.addWidget(self.language_help)
        layout.addWidget(self.error_label)
        layout.addLayout(actions)
        self.confirm_button.clicked.connect(self.accept)
        self.cancel_button.clicked.connect(self.reject)

    def accept(self) -> None:
        slug = self.slug_edit.text().strip()
        show = self.show_edit.text().strip()
        model = self.model_edit.text().strip()
        voice = self.voice_edit.text().strip()
        rate = self.rate_edit.text().strip()
        provider = self.provider_combo.currentData()
        source_language = self.source_language_combo.currentData()
        target_language = self.target_language_combo.currentData()

        if not _SAFE_SLUG.fullmatch(slug):
            self.error_label.setText(
                "项目 slug 只能以小写字母或数字开头，并包含小写字母、数字、- 或 _"
            )
            return
        if (self.store.work_dir / slug).exists() or (self.store.work_dir / slug).is_symlink():
            self.error_label.setText(f"项目 slug 已存在：{slug}")
            return
        if not show:
            self.error_label.setText("番剧名称不能为空")
            return
        if not model:
            self.error_label.setText("模型不能为空")
            return
        if not voice:
            self.error_label.setText("配音不能为空")
            return
        if provider not in {value for _, value in _PROVIDERS}:
            self.error_label.setText("请选择受支持的 LLM 提供方")
            return
        if source_language not in {value for _, value in _SOURCE_LANGUAGES}:
            self.error_label.setText("请选择源语言")
            return
        if target_language not in {value for _, value in _TARGET_LANGUAGES}:
            self.error_label.setText("请选择目标语言")
            return
        if not _RATE.fullmatch(rate):
            self.error_label.setText("语速必须是带正负号的百分比，例如 +0% 或 -10%")
            return

        try:
            self.record = self.store.create(
                slug=slug,
                show=show,
                source_language=source_language,
                target_language=target_language,
                provider=provider,
                model=model,
                voice=voice,
                rate=rate,
            )
        except (FileExistsError, OSError, ValueError) as error:
            self.error_label.setText(f"无法创建项目：{error}")
            return
        super().accept()
