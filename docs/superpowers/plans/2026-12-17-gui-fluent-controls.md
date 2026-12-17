# Fluent Desktop Controls Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the desktop's old buttons, inputs and tabs with consistent Fluent controls and underlined navigation without changing production behavior.

**Architecture:** Add one small GUI-only initialization module and one navigation widget owning a Pivot and page stack. Migrate existing presentation classes in place, retaining their public business signals, field values and safety guards. Existing services, controller, RunState, configuration and pipeline remain authoritative.

**Tech Stack:** Python >=3.12, existing PySide6, PySide6-Fluent-Widgets==1.11.3, pytest/pytest-qt, uv, Ruff.

**Spec:** `docs/superpowers/specs/2026-12-17-gui-fluent-controls-design.md`

## Global Constraints

- 采用 PySide6 对应的 `PySide6-Fluent-Widgets`，不引入其他 Qt Python 绑定。
- 首次迁移以原型已验证的 `PySide6-Fluent-Widgets==1.11.3` 为基线，加入现有桌面依赖所在的主依赖集合并更新锁文件；不同时安装 PyQt 变体，不使用 full／Pro 功能，不绕过或删改其传递依赖声明。不得顺带升级无关依赖。
- 不迁移为网页、不使用无边框窗口：保留系统标题栏、文件选择器及现有模态确认行为。
- 不提供新旧主题切换或双套控件回退；依赖缺失按安装问题报告，不静默换回旧 UI。
- 页面栈是页面选择的唯一状态来源；不要靠仿造整个 QTabWidget API 来保留旧测试。
- 主题与强调色在 GUI 中幂等初始化为浅色和 `#28765B`，不保存第三方主题配置，不创建新的项目配置字段。
- 初始窗口保持 1200×820、最小 1000×700 逻辑像素；保留键盘 Tab、可见焦点、输入框可访问名称、禁用状态；状态不可仅靠颜色表达。
- 一键制作仍先登记再运行，`only=None`，force 默认关闭；可选 check 语义不变。
- 公共任务锁在登记前持有、清理结束后释放；重复提交、导入预览模态期、关闭等待期的业务守卫仍生效，不能只依赖按钮禁用。
- 项目选择代际检查、任务与当前选中项目分离、按任务打开日志、关闭等待清理保持不变。
- 常用设置仍只编辑原有 YAML 字段并保留注释；高级配置仍由 YAML 管理，密钥不进入 UI。
- 所有产物按钮仍检查实际文件，保留字幕、旁白、解说稿与报告入口。
- 不改 CLI、管线、缓存身份、配置模型、产物路径，不覆盖用户尚未提交的文件。
- 此次批准只授权本地开发与验证，不代表用户选择了整个项目的许可证或获得商业授权；不得擅自给项目整体重新许可、购买授权、发布包或推送代码。
- 不直接重装用户主工作区的 `.venv`。CLI 不得因模块导入而初始化 GUI 或导入 Fluent。
- 本项目 pipeline 与 pytest 命令使用裸 `uv run`，不得套 RTK。其他 shell 命令按仓库规则使用 RTK。

---

## Execution Setup and File Boundaries

- [ ] Create a **new** isolated worktree from the approved spec/plan commits; do not reuse the already-merged one-click/workbench feature branches. Record the base commit and start this plan's SDD ledger.
- [ ] Install the current locked environment only in that worktree and run `QT_QPA_PLATFORM=offscreen uv run pytest tests/ -q` as a baseline. Preserve the original checkout and its three modified config/pipeline/test files.

| File | Ownership and reason |
| --- | --- |
| `pyproject.toml`, `uv.lock` | Task 1: the one new direct dependency and its necessary resolution |
| `src/tenmin/gui/fluent.py` | Task 1: GUI-only, idempotent public theme/font initialization; no business adapters |
| `src/tenmin/gui/theme.py` | Task 1: keep owned workspace/card/text/state styles, remove broad widget selectors |
| `src/tenmin/gui/widgets/navigation.py` | Task 1: Pivot/page-stack synchronization, no project or log IO |
| `tests/test_gui_fluent_foundation.py` | Task 1: navigation, theme non-persistence and CLI import isolation |
| `docs/third-party-fluent-widgets.md` | Task 1: precise dependency, source and authorization notice |
| Existing GUI presentation modules | Task 2: replace controls and assemble the new navigation |
| Existing GUI tests plus `tests/test_gui_fluent_controls.py` | Task 2: actual interaction/data/guard regression coverage |
| `README.md`, `docs/gui-fluent-validation.md` | Task 2: install/start guidance, measured dependency delta and native evidence/limitations |

Read `docs/gui-workbench-validation.md` before native QA so earlier verification limitations are not accidentally described as resolved.

## Documentation and API Evidence

Context7 library `/zhiyiyo/pyqt-fluent-widgets` was consulted; its current documentation is served when version 1.11.3 is requested. Verify any ambiguous signature against the installed **1.11.3 PySide6 variant**, not a PyQt import. The existing independent prototype is reference material only; do not copy its demo data, comparison page, state selector or mock start/stop into production.

Verified public APIs include `setTheme(Theme.LIGHT, save=False)`, `setThemeColor(QColor("#28765B"), save=False)`, `Pivot.addItem(routeKey, text)`, `Pivot.currentItemChanged`, and `Pivot.setCurrentItem(routeKey)`. Fluent `ComboBox.addItem(text, icon=None, userData=None)` differs from Qt's positional user-data overload: always use **`userData=value`** for configuration values.

### Task 1: Install the pinned dependency and establish theme/navigation boundaries

**Files:**
- Modify: `pyproject.toml`, `uv.lock`, `src/tenmin/gui/theme.py`
- Create: `src/tenmin/gui/fluent.py`, `src/tenmin/gui/widgets/navigation.py`
- Create: `tests/test_gui_fluent_foundation.py`, `docs/third-party-fluent-widgets.md`

**Interfaces:**
- Consumes: `apply_workbench_theme(window: QWidget) -> None`, existing workbench object names/properties and a running QApplication.
- Produces: `initialize_fluent() -> None` in `gui/fluent.py`, called from `apply_workbench_theme` before its per-window idempotency return.
- Produces: `WorkbenchNavigation(QWidget)` with public `pivot: Pivot`, `stack: QStackedWidget`, `currentChanged = Signal(str)`, `add_page(key: str, title: str, page: QWidget) -> None`, `set_current(key: str) -> None`, `current_key() -> str | None`. Duplicate/unknown route keys raise `ValueError` without changing the current page. First added page becomes current. No QTabWidget compatibility methods.

- [ ] **Step 1: Add failing navigation tests before production code.** Create the test file using the following core cases, adding invalid/duplicate-key and direct stack-change cases in the same file:

```python
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QAbstractButton, QWidget

from tenmin.gui.widgets.navigation import WorkbenchNavigation


def test_click_and_programmatic_navigation_share_stack(qtbot):
    nav = WorkbenchNavigation()
    qtbot.addWidget(nav)
    pages = {key: QWidget() for key in ("production", "settings", "logs")}
    titles = {"production": "制作与剧集", "settings": "项目设置", "logs": "运行日志"}
    changes = []
    for key, page in pages.items():
        nav.add_page(key, titles[key], page)
    nav.currentChanged.connect(changes.append)
    nav.show()
    button = next(b for b in nav.pivot.findChildren(QAbstractButton)
                  if b.text() == "项目设置")
    qtbot.mouseClick(button, Qt.MouseButton.LeftButton)
    assert nav.current_key() == "settings"
    assert nav.stack.currentWidget() is pages["settings"]
    assert changes == ["settings"]
    nav.set_current("logs")
    nav.set_current("logs")
    assert nav.stack.currentWidget() is pages["logs"]
    assert changes == ["settings", "logs"]


def test_unknown_route_does_not_change_selection(qtbot):
    nav = WorkbenchNavigation()
    qtbot.addWidget(nav)
    nav.add_page("production", "制作与剧集", QWidget())
    with pytest.raises(ValueError):
        nav.set_current("missing")
    assert nav.current_key() == "production"
```

Run: `QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_fluent_foundation.py -q`.
Expected: collection fails because the new navigation module does not exist; preserve the real RED output in the task report.

- [ ] **Step 2: Add only `PySide6-Fluent-Widgets==1.11.3` to main dependencies and resolve/install in the isolated worktree.** Run `rtk uv lock`, inspect the lock diff for unrelated version changes, then `rtk uv sync --locked`. If resolution requires changing the supported Python floor or broadly upgrading Qt, stop and present the concrete resolver evidence rather than relaxing constraints. Record before/after package inventories and the necessary dependency delta, including platform markers and PyObjC impact. Do not equate the prototype's 166-package environment with the actual increment.

- [ ] **Step 3: Implement the navigation contract with one state source.** Add pages to the stack and a `key -> QWidget` mapping; Pivot changes request `stack.setCurrentWidget(mapping[key])`. The stack's `currentChanged` handler finds the corresponding key, calls `pivot.setCurrentItem(key)` and emits `currentChanged(key)` once. Repeating the current selection emits nothing. Programmatic changes to a registered stack page must follow that same handler. Keep layouts margin-free and do not load projects or logs in this class.

```python
def set_current(self, key: str) -> None:
    if key not in self._pages:
        raise ValueError(f"未知页面：{key}")
    self.stack.setCurrentWidget(self._pages[key])

def current_key(self) -> str | None:
    page = self.stack.currentWidget()
    return next((key for key, value in self._pages.items() if value is page), None)
```

- [ ] **Step 4: Add GUI-only initialization and remove stylesheet collisions.** Use public theme APIs with `save=False`; keep one module-level initialization guard, set only after successful initialization. Existing per-window workbench initialization stays idempotent. Explicitly style owned workbench containers/labels, not generic `QWidget`, `QGroupBox`, `QPushButton`, `QToolButton`, input/checkbox/tab classes or rules matching Fluent descendants. Keep status text plus symbols and the existing owned list/log treatment. This intermediate commit may show native controls in the old pages; Task 2 replaces them, without reintroducing the removed broad QSS.

```python
from PySide6.QtGui import QColor
from qfluentwidgets import Theme, setTheme, setThemeColor

_initialized = False

def initialize_fluent() -> None:
    global _initialized
    if _initialized:
        return
    setTheme(Theme.LIGHT, save=False)
    setThemeColor(QColor("#28765B"), save=False)
    _initialized = True
```

Extend the foundation tests: spy on the initializer's two public calls and assert exactly one call each across two invocations, both with `save=False`; restore the guard after the test. Construct two themed widgets and assert reapplying a theme does not alter their content or create files in a temporary working directory. In a fresh subprocess run `import tenmin.cli, sys; assert 'qfluentwidgets' not in sys.modules; assert 'PySide6.QtWidgets' not in sys.modules`. Inspect the application theme's selector scope alongside real Fluent child widgets; an empty stylesheet assertion alone is not visual proof.

- [ ] **Step 5: Document authorization and run foundation regression.** The third-party notice records exact distribution/version, upstream PySide6 branch and LICENSE/README links, upstream GPLv3/commercial statement, local-development-only scope and required owner authorization review before commercial use/distribution. It must not choose a license for Tenmin or claim a commercial license has been acquired.

Run `QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_fluent_foundation.py tests/test_gui_app.py tests/test_gui_cli_entry.py -q`, `rtk uv run ruff check src/tenmin/gui tests/test_gui_fluent_foundation.py`, and `rtk git diff --check`. Confirm `rtk uv lock --check`. Record outputs and commit only Task 1 paths with message `feat(gui): add Fluent theme and navigation foundation`.

### Task 2: Migrate all owned controls and connect real application navigation

**Files:**
- Modify: `src/tenmin/gui/main_window.py`, `src/tenmin/gui/config_form.py`, `src/tenmin/gui/project_wizard.py`, `src/tenmin/gui/episode_dialog.py`
- Modify: `src/tenmin/gui/widgets/production_panel.py`, `project_list.py`, `episode_list.py`, `run_panel.py`, `task_status.py`, `log_panel.py` in that same widgets directory
- Create: `tests/test_gui_fluent_controls.py`, `docs/gui-fluent-validation.md`
- Modify: `tests/test_gui_workbench.py`, `tests/test_gui_widgets.py`, `tests/test_gui_forms.py`, `tests/test_gui_production.py`, `tests/test_gui_workflow_integration.py`, and any other existing GUI test actually using the removed Tab interface
- Modify: `README.md`; adjust `gui/fluent.py`/`theme.py` only for documented public font or explicitly owned visual corrections found during this task

**Interfaces:**
- Consumes: Task 1's `WorkbenchNavigation` contract and GUI theme initialization.
- Produces: `MainWindow.navigation: WorkbenchNavigation`; route keys exactly `production`, `settings`, `logs`, pointing to the existing `episodes_page`, `settings_scroll`, `log_page` objects. Remove `detail_tabs`; migrate callers/tests instead of preserving a dummy Tab facade.
- Existing widget business signals, named form fields, validation values, file-existence checks, controller/RunState subscriptions and all task safety guards remain unchanged.
- Owned dialogs expose `confirm_button` (PrimaryPushButton) and `cancel_button` (TransparentPushButton), connected to existing `accept`/`reject` paths. Preserve Enter acceptance and Escape rejection; invalid acceptance must remain in the dialog and not write files.

- [ ] **Step 1: Add RED tests for the real migration seams.** In `tests/test_gui_fluent_controls.py` test controls as used by the app, not an isolated showcase:

```python
from PySide6.QtCore import Qt
from qfluentwidgets import PrimaryPushButton
from tenmin.gui.widgets.production_panel import ProductionPanel
from tenmin.gui.project_wizard import ProjectWizard
from tenmin.gui.project_store import ProjectStore


def test_production_controls_preserve_typed_submission(qtbot, tmp_path):
    panel = ProductionPanel()
    qtbot.addWidget(panel)
    assert isinstance(panel.start_button, PrimaryPushButton)
    panel.set_state(project_selected=True, busy=False, running=False)
    panel.video_edit.setText(str(tmp_path / "中文 视频.mp4"))
    panel.episode_spin.setValue(10)
    assert not panel.force_checkbox.isChecked()
    calls = []
    panel.start_requested.connect(lambda *args: calls.append(args))
    panel.start_button.click()
    assert calls == [(10, tmp_path / "中文 视频.mp4", False)]
    panel.set_state(project_selected=True, busy=True, running=True)
    assert not panel.video_edit.isEnabled()
    assert not panel.start_button.isEnabled()
    assert panel.stop_button.isEnabled()


def test_wizard_provider_values_survive_fluent_combo(qtbot, tmp_path):
    dialog = ProjectWizard(ProjectStore(tmp_path / "work"))
    qtbot.addWidget(dialog)
    assert isinstance(dialog.confirm_button, PrimaryPushButton)
    combo = dialog.provider_combo
    assert combo.currentData() == "minimax"
    for index, value in enumerate(("gemini", "minimax", "openai_compatible")):
        combo.setCurrentIndex(index)
        assert combo.currentData() == value
    dialog.cancel_button.click()
    assert not (tmp_path / "work").exists()
```

The provider order above matches the current wizard. Preserve that order and the default `minimax`. `ProjectStore` construction does not create its work directory, so cancellation must leave that directory absent.

Update the workbench test to click `settings_button`, assert `navigation.current_key() == "settings"` and the real stack widget, save settings to a temporary real YAML, then `navigation.set_current("production")`. Add task-log navigation while a different project is selected: assert the route is `logs` and LogPanel still targets the task's project. Record failing output with `QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_fluent_controls.py tests/test_gui_workbench.py -q` before replacing controls.

- [ ] **Step 2: Replace control construction in place using this role map.** Retain existing callbacks/field names and avoid wrapper classes for APIs already compatible:

| Existing location/action | New control |
| --- | --- |
| Production start, config save, both owned-dialog confirmations | `PrimaryPushButton` |
| Production/dialog file choosers | `PushButton` |
| Header settings, add/import, new project, trash, stop, log/open/full-log toggle, owned-dialog cancel | `TransparentPushButton` |
| Episode primary open-MP4 | `PushButton` with the existing actual-file enabled condition |
| Other episode artifacts and advanced expand/collapse | `TransparentPushButton` |
| Advanced explicit-stage start | `PrimaryPushButton`; stop remains `TransparentPushButton` |
| Existing editable text/spin/combo/check fields throughout the listed files | `LineEdit`, `SpinBox`, `ComboBox`, `CheckBox` |

Keep QListWidget's identity/data behavior and existing read-only log editors; the spec does not require swapping every Qt container. Preserve stage checkbox dictionary keys, checked defaults, force defaults and spin range 1..999999. Use checkable Fluent buttons for the existing advanced toggle; do not remove its business guard. Replace owned QDialogButtonBox with a horizontal action row, default confirm button and cancel; do not replace native QMessageBox/QFileDialog.

```python
from qfluentwidgets import ComboBox, PrimaryPushButton, TransparentPushButton

# Value-bearing choices must use the named parameter, never addItem(label, value).
self.provider_combo = ComboBox()
for label, value in (("Gemini", "gemini"), ("MiniMax", "minimax"),
                     ("OpenAI-compatible", "openai_compatible")):
    self.provider_combo.addItem(label, userData=value)
self.confirm_button = PrimaryPushButton("确认")
self.cancel_button = TransparentPushButton("取消")
self.confirm_button.setDefault(True)
self.confirm_button.clicked.connect(self.accept)
self.cancel_button.clicked.connect(self.reject)
```

Verify installed ComboBox `findData/currentData`, clear/repopulate, index/text change signals and disabled behavior against every existing call site, especially source/target language and provider selection. Preserve exact existing label text where tests/business copy depends on it. Do not “fix” compatibility by changing persisted values into display text.

- [ ] **Step 3: Assemble navigation and migrate every jump/test.** Replace the old tab container with the navigation widget, register the three existing page objects, and connect `navigation.currentChanged` once. Change `_destination_changed` to consume route key `str`; load the selected project's log only for route `logs`. `_open_task_log` must select the logs route and then retain its existing task-specific path correction, even if the logs page was already selected. Settings header uses `set_current("settings")`. Audit `detail_tabs`, `QTabWidget`, `setCurrentWidget`, `_destination_changed`, `_open_task_log` under GUI/tests and migrate genuine removed-Tab consumers; leave unrelated stack code alone. Check route selection after clearing/switching projects and ensure log loads are not doubled by Pivot/stack feedback.

```python
self.navigation = WorkbenchNavigation()
self.navigation.add_page("production", "制作与剧集", self.episodes_page)
self.navigation.add_page("settings", "项目设置", self.settings_scroll)
self.navigation.add_page("logs", "运行日志", self.log_page)
self.settings_button.clicked.connect(lambda: self.navigation.set_current("settings"))
self.navigation.currentChanged.connect(self._destination_changed)
```

- [ ] **Step 4: Complete behavioral regression tests and public font handling.** Extend the tests with this explicit matrix; reuse existing fixtures rather than cloning the queue/controller harness:

| Area | Required assertions |
| --- | --- |
| Forms/dialogs | Provider and language userData/defaults, editable text and numeric range, checkbox toggles, Enter/Escape, invalid confirm remains open, cancel makes no project/episode change, native chooser result still enters the original field |
| Settings | Save existing six settings to temporary YAML, preserving comments/unrelated fields; no new model keys, no secret fields |
| Navigation | Actual Pivot click and header jump, repeated route no duplicate processing, stack-to-Pivot sync, task log A while selected B, selection clear/change preserves the active route contract |
| Production | Existing only=None/force tests, no paid resources, busy and direct-signal rejection unchanged, imported-preview modal lifetime, stop and close cleanup unchanged |
| Status/artifacts | Existing RunState tests remain green; unavailable files disabled, all five actual-file actions retain their emitted Paths, advanced stages default folded and retain checked keys |
| Theme/accessibility | Visible focus and keyboard Tab sequence, accessible form names, long-path tooltip, no theme files written on startup, enabled/disabled controls remain visually distinct |

Use the system font and documented public Fluent font entry points only; consult Context7/upstream for any newly used API before coding it. Do not modify site-packages or private functions. Explicitly record any remaining Segoe UI fallback warning and the affected control; do not claim a complete fix from hiding warnings.

- [ ] **Step 5: Run all GUI tests, then the full suite and lint.** Run `QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_*.py -q` and `QT_QPA_PLATFORM=offscreen uv run pytest tests/ -q`. Run `rtk uv run ruff check src/tenmin/gui tests/test_gui_*.py`, `rtk git diff --check`, and `rtk uv lock --check`. Queue-based tests must drain/cancel workers in `finally` before Qt widget teardown; never weaken mutual-exclusion assertions to make a styling migration pass.

- [ ] **Step 6: Native visual/interaction acceptance and documentation.** Load the native desktop automation skill when performing GUI input. Launch only the isolated worktree's GUI against temporary fixture projects; do not process real media or use paid providers. For synthetic running/success/failure states, drive existing context/events from a separate development-only harness, clearly label them in evidence and keep demo state controls out of production.

At both 1200×820 and 1000×700, inspect production/settings/logs, an empty project and a populated project with long Chinese names/paths and many episodes. Verify primary/normal/light button hover/pressed/disabled states, editable inputs, combo popup values, both owned dialogs and native file chooser/confirmation boundaries. Exercise keyboard Tab/Enter/Escape and scroll to all actions. Capture native evidence for ready/running/success/failure/empty and record the actual capture/input method. If OS-level focus/physical scroll/large-font checks are unavailable, list them as unverified, not passed; widget grabs and offscreen tests do not establish physical-input acceptance.

Write `docs/gui-fluent-validation.md` with commit/environment/version, actual lock/install delta, commands and outputs, screenshots/paths, behavioral/native results, font warnings and explicit remaining limitations. Update README desktop install/start guidance for the new locked dependency, retained optional extras, and the third-party notice. Do not recommend `--no-sync` to users whose environment has not yet installed the new dependency. Re-run any covering tests after corrections discovered during native QA, then commit the Task 2 paths with message `feat(gui): migrate desktop controls to Fluent`.

## Plan Self-Review and Integration Gate

- [x] Spec sections 1–3 map to Task 1 navigation/dependency and Task 2 role migration; theme/typography/window constraints map to Task 1 step 4 and Task 2 steps 4/6.
- [x] Spec dependency/authorization requirements map to Task 1 steps 2/5 and Task 2 documentation; safety contracts map to unchanged services plus Task 2's explicit regression matrix.
- [x] No placeholders, undefined cross-task interfaces or duplicate sources of page state; all route keys and field names match the contracts above.
- [ ] Each task receives its own spec/quality review; after both tasks, review the entire branch including dependency/license notice and native limitations.
- [ ] Run fresh full-suite/lint/diff verification on the final branch and present local merge/push-PR/keep choices. User approval of this plan does not itself authorize a merge, push or release.
