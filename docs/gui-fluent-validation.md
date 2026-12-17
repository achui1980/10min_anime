# Fluent 桌面迁移验证（2026-12-17）

## 结论与版本

**功能回归通过；Cocoa 窗口渲染已抽查，但完整原生物理输入验收未完成。**
不能把本文的离屏测试或 `QWidget.grab()` 当作 OS 键盘、焦点、辅助功能或物理滚轮验收。

- 分支：`feat/gui-fluent-controls`；Task 1 基线：`a82d854`。本文与 Task 2 源码同一提交，
  其提交可由 `git log -1 --format=%H -- src/tenmin/gui/main_window.py` 定位。
- 隔离目录：`/Users/portz/.local/share/opencode/worktree/8f6b3f/gui-fluent-controls`。
  未在原 checkout 或其环境中执行安装、编辑、制作或证书操作。
- macOS 26.7.1 / arm64；Python 3.14.6；PySide6 / Qt 6.12.1；
  `PySide6-Fluent-Widgets==1.11.3`。原生矩阵平台读回 `cocoa`、DPR 2，非 offscreen。
- 不改 controller、RunState、服务、配置模型、CLI、流水线和缓存身份；没有收费调用、
  OCR、真实整集处理或媒体质量验证。所有 QA 项目、视频及产物都是临时占位文件。
- 未合并、推送、发布、购买授权或选择 Tenmin 的整体许可证。

## 安装与依赖增量

Task 2 没有再次解析升级、安装或修改 `pyproject.toml` / `uv.lock`。承接 Task 1 的锁和隔离环境。
以下是 Task 1 保留的前后 inventory / lock 语义比较，不是把原型环境总量当作增量：

| 项目 | 观测 |
| --- | --- |
| 锁包数 | 120 → 282，新增 162；原有包版本无变化，只有 tenmin 的依赖元数据改变 |
| 实装发行包 | 62 → 222，新增 160、无移除、无既有第三方包版本变化 |
| macOS 新增 | Fluent 1.11.3、darkdetect 0.8.0、PySideSix-Frameless-Window 0.8.2、pycocoa 25.12.4，以及 156 个 PyObjC 12.2.2 发行包 |
| 保持不变 | Qt 6.12.1、Python >=3.12、OCR / ASR / rapidocr / content-check extras 定义 |
| 平台标记 | pycocoa / pyobjc 仅 darwin；pywin32 仅 win32；PyObjC 自身保留 platform_release 门槛 |

未安装其他 Qt Python 绑定或 full / Pro extra，未绕过传递依赖。新依赖可能增加安装体积；
本次未测量独立下载字节数、磁盘净增量或冷启动性能，不能推算为固定跨平台体积。
详细 inventory 在本地证据目录的 `task-1-packages-before.json` / `task-1-packages-after.json`。
授权边界见[第三方说明](third-party-fluent-widgets.md)。README 给出了先同步锁定依赖、
启动时保留必要 extras 的说明，不建议未安装新依赖的用户跳过同步。

## 实现与兼容性证据

- `MainWindow.navigation` 注册 `production`、`settings`、`logs`，仍使用原来的三个 page 对象。
  删除 `detail_tabs`，不留假 Tab 接口。页面栈是唯一选择状态；重复路由不重复处理日志。
  `_open_task_log` 先进入日志路由，再保持原来的任务项目路径修正，选中 B 也可查看任务 A。
- 一键制作 / 保存 / 自有对话框确认为强调按钮；视频选择和成片入口为普通按钮；其他次要、
  停止、废纸篓及高级入口为轻量按钮。保留 QListWidget 身份数据及只读日志编辑器。
- 所有 ComboBox 的配置值使用 `userData=`；提供方顺序仍是 Gemini / MiniMax /
  OpenAI-compatible，默认值 `minimax`。语言默认仍为 `ja` / `zh`，不新增持久化语言字段。
  `findData`、`currentData`、索引 / 文本信号、清空再填、禁用交互均有真实控件覆盖。
- 两个自有对话框公开 `confirm_button` / `cancel_button`，确认设为 default；Enter 经原校验，
  非法输入不关闭、不落盘；Escape / 取消不登记或创建项目。原生 QFileDialog / QMessageBox 不替换。
- 原来的六个设置只写 `llm.provider/model`、`render.voice/rate/subtitle_font_name`、
  `ocr.enabled`；测试核对真实临时 YAML 的键、注释和无关字段，没有 secret / 新模型键。
- 保留视频、集号、force、阶段 dictionary 键 / 默认勾选、1..999999 范围、公有信号、
  文件存在检查，以及登记前互斥、模态导入、代际切换、关闭等清理守卫。
  原有 queue 测试继续用 `finally` / `drain_workers_after` 排空 workers，没有弱化互斥断言。

编码前查询 Context7：Fluent 的控件、ComboBox 和公开字体入口；Qt 的模态对话框、
合成输入与局部 QSS 级联。服务没有精确 1.11.3 / 6.12.1 文档，返回了当前文档；
再用本地锁定的 PySide6 发行包 `inspect` 核对关键签名和实现：

```text
ComboBox.addItem(self, text, icon=..., userData=None)
setFontFamilies(families: List[str], save=False)
clear(): items.clear(); _currentIndex = -1
```

Fluent 的 clear 不等同于 QComboBox 的信号序列；现有 `set_episodes` 本来就显式更新按钮状态，
予以保留，而不是依赖被清空时触发信号。

### 字体、尺寸和焦点修正

公开 `setFontFamilies([QFontInfo(QApplication.font()).family()], save=False)` 使用系统解析后的字体。
主窗口及自有对话框在构建子控件前初始化，不改 site-packages、私有函数或下载字体。
主题 / 字体初始化仍幂等且不保存配置；CLI fresh-process 导入隔离测试继续通过。

系统字体下原生矩阵中的强调按钮 `minimumSizeHint().height()` 是 **30**，不是旧宽泛 QSS 的 32。
旧断言现在检查真实 Fluent 类型、与未受工作台样式影响的同文案 Fluent 参考按钮尺寸一致、
并给字体保留空间；没有为了满足旧尺寸重新添加 broad CSS。

真实离屏像素测试发现按钮、ComboBox、CheckBox 和 Pivot 路由按钮在获得焦点时原本画面不变。
`enable_action_focus` 仅给明确选中的自有实例加 `tenminActionFocus` 属性及本控件局部的
`:focus:enabled` 深绿边框；未标记的上游子控件不受影响。保留 Fluent 普通 / 悬停 / 按下 /
禁用绘制，未恢复全局按钮或输入 QSS。文本和数值输入沿用原本已有的焦点样式。
八种实际控件的焦点前后像素比较通过，但**这不证明 OS 键盘焦点验收通过**。

## 自动化测试（最终源码）

所有 pytest / pipeline 命令按项目要求使用裸 `uv run`，没有 RTK 包裹。

```text
$ QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_fluent_controls.py tests/test_gui_workbench.py -q
21 passed in 3.74s

$ QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_*.py -q
253 passed in 10.69s

$ QT_QPA_PLATFORM=offscreen uv run pytest tests/ -q
4633 passed, 62 skipped, 1 warning in 52.54s

$ rtk uv run ruff check src/tenmin/gui tests/test_gui_*.py
All checks passed!

$ rtk git diff --check
[exit 0; no output]

$ rtk uv lock --check
Resolved 282 packages in 8ms
[exit 0]
```

RED / GREEN 证据保存在本地 `task-2-*.log`：

| 轮次 | 命令范围 | 实际结果 |
| --- | --- | --- |
| 控件和真实路由 RED | `test_gui_fluent_controls.py test_gui_workbench.py -q` | 5 failed, 1 passed：旧 QPushButton、缺 confirm_button、缺 navigation |
| 同范围 GREEN | 同上 | 6 passed in 1.64s |
| 可访问名称 / 字体 RED | `test_gui_fluent_controls.py -q` | 3 failed, 5 passed：两个对话框缺 accessibleName，字体仍为上游默认族 |
| 扩展 GREEN | Fluent controls / foundation / forms / workbench | 34 passed in 2.85s |
| 按钮焦点 RED | controls `-k keyboard_focus -q` | 3 failed：焦点前后实际像素相同 |
| 选择控件焦点 RED | 同筛选扩展到选择项 | 3 failed, 5 passed：CheckBox、ComboBox、路由按钮 |
| 最终 GREEN | 全部 GUI / 全部默认测试 | 见上方完整结果，覆盖所有新焦点用例 |

包含一轮焦点修正尝试的下划线样式没有改变 CheckBox 像素，真实结果为 1 failed, 15 passed；
改为明确的局部焦点边框后通过。过程中一次 Ruff 超长行也已修正；没有隐去失败证据。

## Cocoa 渲染与合成事件检查

证据根目录（本地忽略文件，不作为发布资产）：

```text
.superpowers/sdd/2026-12-17-gui-fluent-controls/
  native_matrix.py
  task-2-native-results.json
  task-2-native-matrix.log
  task-2-native-captures/
```

实际命令：

```bash
rtk proxy uv run python .superpowers/sdd/2026-12-17-gui-fluent-controls/native_matrix.py
```

复用 `tests/manual/gui_workbench_preview.py` 的临时项目及 fake pipeline 工厂，**运行 / 成功 /
失败是明确的合成事件**，生产代码没有 demo 状态开关。退出上下文会取消并排空合成 workers。
窗口设置 `WA_ShowWithoutActivating`，不请求接管用户前台；截图是已显示 Cocoa 控件的
`QWidget.grab()`，不包含系统标题栏。DeferredDelete、布局及 Pivot 动画完成后再采集。
首轮 40ms 采集曾拍到动画中旧位置的下划线，等待 350ms 后的最终截图导航位置正确；
这是采集时机修正，不是改生产导航的信号逻辑。

| 内容 | 1200×820 / 1000×700 的证据与边界 |
| --- | --- |
| ready / running / success / failed / empty | 各自 `状态-1200.png` / `状态-1000.png`，实际尺寸读回匹配；状态有文字和符号，禁用开始与启用停止可区分 |
| 长中文名 / 路径 | populated fixture 有 24 集；路径输入宽 461 / 261 逻辑像素，编辑与 tooltip 回归通过，长标题保留 tooltip |
| 多集 / 高级 / 产物 | `last-episode-*`、`advanced-*`、`artifacts-*`，通过 Qt ensureWidgetVisible 滚到操作；不是物理滚轮证明 |
| 设置 / 日志 | `settings-top-*`、`settings-save-*`、`logs-状态-*`、`full-logs-状态-*`；临时 YAML 保存成功，日志路径可见 |
| 空库 / 空项目 | `empty-*`、`empty-project-*`，以及 settings / logs 对应截图；不伪造任务或剧集 |
| 两个自有对话框 | `dialog-project-*` / `dialog-episode-*` 及 invalid 版本，字段可读，非法确认留在表单；Qt 合成 Escape 拒绝 |
| 普通 / 强调 / 轻量状态 | `hover-角色-*`、`down-角色-*`、`disabled-角色-*`：QTest mouseMove / setDown / setEnabled 的渲染抽查，不是物理输入验收 |
| 较大字体 | `large-font-*` / `large-font-bottom-*`，开发 harness 的 18px 局部覆盖，底部动作可滚动到达；不是 OS 文本缩放验收 |
| 原生文件 / 确认边界 | 真 QFileDialog / QMessageBox 经定时 reject 返回取消 / 非 Yes；未实际选择文件、删除数据，也未获得系统 sheet 的视觉验收 |

### 仍未通过的原生交互门

加载了 `orca-computer-use` 和本机 `orca skills get computer-use`，实际对临时 Python GUI：

```text
orca computer get-app-state --app pid:55010 --screenshot-scale 1 --json
→ permission_denied: Accessibility permission is required for Orca Computer Use.
orca computer permissions --id accessibility --json
→ accessibility: granted; screenshots: granted; openedSettings: false; launchedHelper: false
orca computer get-app-state --app pid:55010 --screenshot-scale 1 --json
→ 同一 permission_denied
```

原始 JSON 为 `task-2-orca-observe.json`、`task-2-orca-permissions.json`、
`task-2-orca-observe-retry.json`。没有修改 OS 权限、无限重试或加 `--restore-window`。
live preview 与矩阵进程已退出。

背景窗口的三种按钮焦点请求在结果 JSON 中均为 `false`，ComboBox 弹出后也没有保持为
可见 active popup（`popup_visible: false`）。因此 `requested-focus-*` 和 `provider-popup-*`
**不是焦点高亮 / 展开菜单的验收证明**。提供方 / 语言值与禁用语义由自动测试覆盖，但菜单
在真实激活窗口里的视觉、OS Tab / Enter / Escape、系统标题栏、辅助功能树 / 读屏、物理
hover / press / scroll、OS 大字体 / 高 DPI 矩阵和原生文件选择完成路径仍需人工补验。
这承接而非消除了旧工作台验证记录中的权限限制。

## 警告与输出归属

- 全量唯一 Python warning 来自 `google/genai/types.py:42` 的 `_UnionGenericAlias` 在
  Python 3.14 下弃用（计划 3.17 删除），与 Task 1 已有结果一致；未顺带升级依赖或过滤 warning。
- 初始 RED / 焦点探针曾捕获 Qt missing `Sans Serif` 的 alias-population 警告（约 109–119ms），
  发生在首个控件窗口构造期间；没有足够证据精确归到某一个上游内部子控件。
- 最终 Cocoa 矩阵没有观察到 `Segoe UI` 或 `Sans Serif` 警告，中文截图可读。
  由于 popup 未能保持展开，不能声称上游所有菜单 / 子控件的字体回退都已修复。
- QFluentWidgets 导入仍打印上游 Pro 推广信息；没有隐藏、修改或安装 Pro。
  offscreen 的尺寸提示能力通知只说明离屏插件限制，不能算原生失败，也不能证明原生通过。
- 没有 blanket warning suppression、私有 monkeypatch 或 site-packages 修改。
