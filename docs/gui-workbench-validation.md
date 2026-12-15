# 桌面工作台验证记录（2026-12-15）

## 范围与结论

本记录验证真实 `MainWindow` 的布局、任务事件接线及既有提交守卫。所有项目、视频及产物均在
`TemporaryDirectory` 中生成，事件来自 fake pipeline/真实 GUI controller；**没有运行收费模型、
OCR 或真实整集制作，也没有验证产物媒体质量**。正式程序不导入预览脚本。

自动化功能测试与原生控件渲染检查分开记录。原生 Cocoa 控件截图已检查；由于下述 Orca
权限矛盾，**操作系统级截图、辅助功能树、真实键盘焦点高亮与物理滚轮操作仍未验证**，不能将
Qt 程序化输入或 offscreen 测试当作这些项目的替代证明。

## 复现入口

```bash
uv run python tests/manual/gui_workbench_preview.py --state running --width 1000 --height 700
uv run python tests/manual/gui_workbench_preview.py --state ready --width 1200 --height 820 --large-font
```

`--state` 支持 `ready` / `running` / `success` / `failed` / `empty`。标题固定为
`Tenmin · 合成事件视觉验收`。非空状态含长中文名、长 slug、长可编辑路径及 24 集；第 10 集
提供五种占位产物。大字体模式只在预览窗口设为 18px，保留系统字体与标题层级。关闭运行中的
预览时可确认停止，合成 worker 会释放；不改动用户项目、`.env` 或应用外的窗口。

## 原生环境与实际执行

- macOS / Qt 平台插件 `cocoa`，非浏览器、非 `offscreen`。
- 最终普通矩阵窗口读回大小严格为 1200×820、1000×700 逻辑像素；最小大小读回 1000×700。
- 初次原生运行报告 DPR 2；最终普通矩阵报告 DPR 1。额外以 `QT_SCALE_FACTOR=2` 启动，
  Qt 报告有效 DPR 4；受当前屏幕工作区限制，请求 1200×820 被系统缩至 1000×700，
  请求 1000×700 则保持不变。**不声称完成了放大模式下 1200×820 的验收**。
- 截图方式为已显示 Cocoa 窗口的 `QWidget.grab()`，包含真实 Qt 控件，不含系统标题栏。
  截图前排空 DeferredDelete 并处理布局事件；程序化操作仅定位自己的临时窗口，不激活用户应用。
- 实际矩阵命令（调用上面预览入口的同一 `preview_window` 工厂，依次显示并关闭各状态）：

```bash
rtk proxy uv run python .superpowers/sdd/2026-12-15-gui-workbench-redesign/native_matrix.py
rtk summary env QT_SCALE_FACTOR=2 uv run python .superpowers/sdd/2026-12-15-gui-workbench-redesign/native_matrix.py
uv run pytest tests/test_gui_workbench.py -q
```

最后一条为非 offscreen 原生功能回归，最终结果 `3 passed in 1.56s`。矩阵脚本和截图是本地忽略的 QA
证据，不进入产品安装包。证据根目录（下表截图均相对此目录）：

```text
.superpowers/sdd/2026-12-15-gui-workbench-redesign/native-captures/
```

机器可读结果：同级 `native-matrix-results.json`；额外放大结果 `native-matrix-results-dpi2.json`，
其截图在 `native-captures-dpi2/`。这些是本 worktree 的本地证据，不是仓库中发布的示例数据。

## 原生矩阵：渲染与可达性

「通过」仅指已显示的 Cocoa 控件截图外观及下述 Qt 程序化操作，不包括 OS 输入/辅助功能验收。

| 场景 | 1200×820 | 1000×700 | 截图与观察 |
| --- | --- | --- | --- |
| 待制作 ready | 通过 | 通过 | `ready-1200.png` / `ready-1000.png`：绿色开始、次要停止；路径可编辑且不挤掉选择按钮 |
| 制作中 running | 通过 | 通过 | `running-1200.png` / `running-1000.png`：任务名/10 集、九行真实状态、复用/完成/等待并存，停止可用 |
| 成功 success | 通过 | 通过 | `success-1200.png` / `success-1000.png`：成功文案与实际合成完成事件一致 |
| 失败 failed | 通过 | 通过 | `failed-1200.png` / `failed-1000.png`：错误换行、script 失败、后续等待、日志入口可见 |
| 空库 empty | 通过 | 通过 | `empty-1200.png` / `empty-1000.png`：新建/选择引导，未伪造任务、剧集或产物，开始禁用 |
| 长名/长路径 | 通过 | 通过 | 标题/侧栏长名允许裁短，保留完整 tooltip；路径单行滚动编辑，宽分别为 466 / 266 逻辑像素 |
| 24 集滚动 | 通过 | 通过 | `last-episode-1200.png` / `last-episode-1000.png`：能到达 24 集及高级入口，不扩大最小窗口 |
| 五种产物操作 | 通过 | 通过 | `artifacts-1200.png` / `artifacts-1000.png`：第 10 集按钮均可达，点击意图分别指向真实临时 MP4/ASS/旁白/稿件/报告；拦截 OS 打开避免启动外部应用 |
| 高级运行 | 通过 | 通过 | `advanced-1200.png` / `advanced-1000.png`：默认折叠，展开后阶段和底部运行/停止可滚动到达 |
| 设置保存反馈 | 通过 | 通过 | `settings-1200.png` / `settings-1000.png`：滚动到保存按钮，显示「设置已保存」，模型回写临时 YAML |
| 错误到任务日志 | 通过 | 通过 | `log-1200.png` / `log-1000.png`：同一日志目的地显示实际任务路径，错误事件只记一次 |
| 18px 大字体 | 通过 | 通过 | `large-font-1200.png` / `large-font-1000.png`：文字可读、按钮保留；1000 下右侧滚动范围 72，`large-font-status-bottom-1000.png` 显示滚到日志按钮，停止仍可达 |
| Qt 程序化 Tab | 通过 | 通过 | 从视频输入发 Tab 后 `focusWidget()` 为「选择视频文件」；其他主控件显式设置顺序；非真实 OS 键盘证明 |
| 原生 OS 焦点高亮/AX 树/物理滚动 | 未验证 | 未验证 | Orca 观测权限错误，未使用 `--restore-window`，未接管用户前台 |
| 额外高 DPI | 受限 | 通过渲染抽查 | DPR 4 的实际 1000×700、大字体/右侧滚动截图可读；1200 请求被平台缩小，不能计为该尺寸通过 |

## 发现与修复

1. **macOS 视频路径输入宽度为 0**：首轮 Cocoa 截图发现输入框不见，而 offscreen 测试通过。
   根因是 QMacStyle 的 form field growth 默认不超出 size hint，路径框又有可收缩的 Ignored 策略。
   增加原生回归断言（路径宽度至少 120），两个尺寸均 RED（`assert 0 >= 120`）；在
   `ProductionPanel` 的 `QFormLayout` 明确使用 `AllNonFixedFieldsGrow` 后原生 GREEN。
   这是本任务唯一额外修改的组件文件；不改变公有控件、输入与提交行为。
2. 初版矩阵截图中的旧剧集残影来自 QA 脚本未排空 `deleteLater`，不是持久 UI 数据。
   采集前显式处理 DeferredDelete、展开高级区后先处理布局再定位，最终截图无残影。
3. 大字体初次仅设置根 QFont 未可靠改变已 polish 的子控件；预览改为窗口内 18px 样式，
   实际观察更大的控件及右侧滚动，不把无变化截图冒充缩放验收。
4. 自查发现默认相对路径 `work/` 与配置绑定的绝对 root 不同，可能导致日志写对文件但不更新
   画面。先增加真实相对目录回归并观察 `assert '开始运行' in ''`，再仅将日志身份比较规范为
   绝对路径；任务上下文和登记服务接口未改，覆盖测试已通过。

## Orca 阻塞的原始证据

先加载 `orca-computer-use` 及 `rtk proxy orca skills get computer-use`。
`rtk proxy orca computer capabilities --json` 返回后台输入与截图支持、`moveResize: false`。
原生尺寸因此由 Qt 设置，没有尝试移动/缩放用户窗口。

```text
rtk proxy orca computer get-app-state --app pid:19799 --screenshot-scale 1 --json
→ permission_denied: Accessibility permission is required for Orca Computer Use.
rtk proxy orca computer permissions --id accessibility --json
→ accessibility: granted; screenshots: granted; openedSettings: false; launchedHelper: false
rtk proxy orca computer get-app-state --app pid:19799 --screenshot-scale 1 --json
→ 同一 permission_denied
```

未反复重试、未修改 OS 权限、未调用 `--restore-window`。上述 PID 及后来预览 PID 20882 均已关闭；
矩阵脚本的上下文退出也关闭全部窗口、取消并清理合成 workers。需要后续在可用的原生观察环境
补查 OS 层焦点及辅助功能，现有证据不能推断这些已经通过。

## 自动化测试

集成覆盖：准备上下文先于事件、乱序阶段、无事件等待、正/零 total、成功不补绿未见步骤、
check 默认关/开/显式 only、旧报告不等于本次检查成功、警告、初始化/线程池提交失败、
停止到清理顺序、切换项目后任务身份与单次日志、无效/重复/跨窗口/导入模态提交不改 YAML、
既有关闭等待、设置回写、五种文件操作与空态。

```bash
QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_workbench.py tests/test_gui_production.py tests/test_gui_pipeline_controller.py tests/test_gui_workflow_integration.py tests/test_gui_project_actions.py -q
```

Task 3 当时结果：`111 passed in 4.09s`。不修改 controller、流水线、CLI、配置模型或依赖。

```bash
QT_QPA_PLATFORM=offscreen uv run pytest tests/ -q
```

Task 3 当时全量默认结果：`4580 passed, 62 skipped in 45.96s`，无失败，未报告警告。
当时较窄范围的 `ruff check` 通过不代表整个改版分支通过；最终审查发现 Task 1 测试仍有三处
lint 错误，见下面修复波次的新验证。

## 最终审查修复波次（基于 `0588e20`）

- M1：只调整测试导入顺序及两处超长行；下列完整 GUI/test lint 范围通过。
- M2：空标签且 total 非正的 substep 不再覆盖最近有效子步骤的文字或计数；状态投影仍为纯逻辑，
  面板渲染不变。新增状态及真实面板各六例，覆盖文字、正计数（含无标签）、同阶段 total 为
  0/-1 的空事件、隐藏阶段事件及下一次接受运行时清空。
- 实际 RED：实现修改前，新增回归 `12 failed in 0.43s`，状态被清空/覆盖、面板显示空字符串。

```bash
QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_run_state.py tests/test_gui_task_status.py -k 'same_stage' -q
QT_QPA_PLATFORM=offscreen uv run pytest tests/test_gui_run_state.py tests/test_gui_task_status.py tests/test_gui_pipeline_controller.py tests/test_gui_production.py -q
rtk uv run ruff check src/tenmin/gui tests/test_gui_run_state.py tests/test_gui_task_status.py tests/test_gui_workbench.py tests/test_gui_production.py tests/test_gui_pipeline_controller.py tests/test_gui_widgets.py tests/test_gui_forms.py tests/test_gui_project_store.py tests/manual/gui_workbench_preview.py
QT_QPA_PLATFORM=offscreen uv run pytest tests/ -q
rtk git diff --check
```

修复后四文件覆盖测试：`130 passed in 6.19s`；完整 lint：`All checks passed!`；
本波次全量默认测试（执行一次）：`4592 passed, 62 skipped in 45.88s`，无失败；diff 检查通过。
这些结果针对本波次修改后的代码，不沿用旧 HEAD 的测试结论。本波次未重新进行原生验收；
上文原生截图仅为历史限定证据，OS 输入/AX/物理滚动及放大模式 1200×820 的限制不变。
