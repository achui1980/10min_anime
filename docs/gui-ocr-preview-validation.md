# GUI OCR 预览验证记录（2026-12-18）

## 结论与范围

GUI 在实际任务区低频显示完整 OCR 观察画面、对应真实媒体时间、识别轮次和区域标记。
这只是现有 CLI OCR 处理/进度的显示附件，不是独立或重新实现的 OCR 流程；允许预览滞后，
不把逐帧严格同步当成新的使用要求。
自动化、合成媒体关联及 Cocoa 控件渲染已验证；**激活的 OS 窗口操作、真实番剧整集 OCR
速度及准确率未验证**。没有调用收费模型、下载模型、使用用户素材或修改原 checkout。

初次 Task 3 实现只改 GUI 显示/生命周期、测试和说明。公共观察点、任务级解码服务与 worker
清理来自前两任务。用户随后明确要求修正已有实现中不必要的严格同帧要求，因此本次另作
最小服务修正：取消预览 PTS 与 OCR PTS 的严格相等检查，分开保留并显示两种时间；未改变
OCR/Rapid 算法、媒体取消、pipeline/config/CLI 或依赖锁。

### 用户要求对历史设计的修正

历史 spec/plan 的「严格同帧关联，否则拒绝」要求已被用户撤销，不反向编辑历史文档。
GUI 是现有 CLI 采样/识别进度的附件：原来每 N 源帧的采样和 OCR 不重做；独立加载预览
画面允许正常 seek 偏差。`PreviewImage.observed_pts` 保存原 OCR 处理时间，`image.frame.pts`
保存真实解码画面时间；有差异时明确显示两者，不伪造时间，也不因偏差把正常预览判为失败。
仍保留实际任务/轮次/序号身份、有效 RGB/有限真实时间、最新覆盖、限频和精确资源清理。

## 显示与生命周期

- `OcrPreviewWidget.render(PreviewSnapshot)` 在 GUI 线程创建并复制 `QImage` 像素，绘制层
  按比例居中 letterbox 完整画面，不修改 `PreviewImage.rgb` 或 OCR 输入。
- 区域与画面真实时间一律取 **image.frame.round / image.frame.pts**，OCR 进度时间取
  **image.observed_pts**，不是较新的 snapshot.round 或未经证明的帧号换算。
  新 Rapid 轮可能暂留 Vision 图；此时图像标签仍为 Vision 的最后画面。旧轮/更旧帧被拒绝。
- 绿色区域是实际字幕裁剪区域；黄虚线是独立文字筛选下沿，不是物理裁剪边界或 OCR 文字框。
- `MainWindow` 500ms timer 轮询实际任务，额外用单调时钟限图片变更至每秒两次。
  Stop 状态可立即更新且冻结已显示图片；终态保留图片，不继续接受更新。
- 接受新任务才 reset；拒绝/无效提交和侧栏切换不清空或串图。控制器释放 `_worker` 前只保留
  最后 immutable snapshot，不保留旧 worker 作历史，也不改变原 worker_finished/锁释放条件。
- 等待时不编造时间；无观察轮且 ingest 完成/复用时标「本次未执行画面 OCR」；结束的轮保留
  「最后画面」，AI 校对或其它阶段不再声称该轮正在识别。
- 预览无图片时为紧凑文字；有图时右侧仍可滚动到实时记录、阶段列表和运行日志，最小尺寸
  保持 1000×700，初始 1200×820。不是所有控件都必须同时在同一屏内。

## 自动化与实际媒体关联

新增 `tests/test_gui_ocr_preview_widget.py` / `tests/test_gui_ocr_preview_integration.py`
覆盖真实 widgets、两种比例的实际 paint 像素、独立 RGB 内存、Retina 坐标、轮次回前段、
旧像素保留、限频、Stop 迟到图、terminal、缓存、新接受/拒绝、跨项目、长历史与日志可达。
另有真实 `PipelineWorker` → observation/session → GUI → 清理/控制器释放回归，不调用模型。

覆盖 GUI/OCR/Rapid/ffmpeg/Stop/服务/媒体测试首次为 **403 passed, 1 skipped**；完整套件首次
为 **4794 passed, 62 skipped, 1 warning**（既有 google.genai Python 3.14 弃用警告）。后续小型
显示边界和新增回归后的最终完整运行为 **4797 passed, 62 skipped, 1 warning in 100.44s**；
最终新增 focused native 测试为 **20 passed in 8.06s**。完整输出见本 worktree 的 Task 3 report。

前两任务的 `tests/test_ocr_preview_media.py` 已在覆盖及全量运行中重新执行：8 帧、320×180，
实际 PTS `[0, .1, .4, .5, .8, .9, 1.2, 1.3]`；包括容器 start offset 5、Rapid 中点 .25 实际
取到 .4、轮次回前段、独立全帧 RGB 对比、原识别字节/参数/cue/SRT 等价。修正后原 .25→.4
预览不再拒绝，测试验证两种真实时间和对应画面；非法 RGB/缺少或非有限画面时间仍拒绝。
这些是合成媒体证明，不是自然番剧素材效果证明。真实 child/worker 夹具在启动前安装精确
所有权清理，采用有界等待；原 Stop/锁回归保持通过。

下列性能与原生截图均为同帧限制修正前的既有证据，不为此修正再增加验收脚本或重跑媒体
矩阵。其几何/任务生命周期结果仍有参考价值，但不声称它们验证了更新后的双时间文案。
修正后的服务/真实微视频/实际 widget 与清理测试结果单列于 Task 3 report。
修正后的 focused GREEN：**4 passed, 47 deselected in 1.50s**；完整套件：
**4799 passed, 62 skipped, 1 warning in 98.53s**。一次既有真实子进程启动等待曾超时，
其隔离重跑及最终完整套件均通过；未为此改取消逻辑或加宽等待时间。

## 三次交替合成性能记录

独立测量脚本和媒体仅在本地忽略的证据目录中：

```text
.superpowers/sdd/2026-12-18-gui-ocr-preview/task-3-performance.py
.superpowers/sdd/2026-12-18-gui-ocr-preview/task-3-performance/results.json
```

环境：macOS、Python 3.14.6、Qt Cocoa。相同微视频、真实 ffmpeg 取帧，固定识别替身每帧
等待 .15 秒并返回相同台词，无 Vision/ONNX 模型。比较 **无观察** 与 **服务+真实显示控件**，
不是完整 pipeline 或 MainWindow 的性能基准。最终测量串行完成，没有与测试并行。

输入 SHA-256：`ace4589e0d7550521122ed1e16453bcfe2c104779cec5e20cf61b26473d986f5`。
六份 SRT SHA-256 全同：`fa47269634b0da084910d340f334b0ddf58fa6ad0f559c7e1c63839b60f4af8c`。

| 次数 | 无观察秒 | 有预览秒 | 无/有子进程 CPU 秒 | 无/有进程 CPU 秒 |
| --- | ---: | ---: | ---: | ---: |
| 1 | 1.39494 | 1.38491 | .13088 / .21081 | .04265 / .04256 |
| 2 | 1.41315 | 1.39265 | .14066 / .20770 | .02645 / .04212 |
| 3 | 1.39396 | 1.39746 | .13580 / .21268 | .02774 / .03797 |

每次有预览：8 个观察帧、2 次解码启动/2 次成功/2 次显示；6 个请求未启动（最新覆盖或轮末
丢弃的合计，不宣称全部是解码错误）。成功但未显示为 0，警告为 0；观察到的保留 RGB 为
172,800 字节，显示的 PTS 为 0 和 .5，实际图片变更间隔分别 .57736/.58809/.58935 秒。
总子进程 4→6，观察到的线程峰值 3→6，所有精确记录的 child 已回收。

`getrusage` 原始进程 RSS 高水位每对无/有：160317440/162398208、162496512/163119104、
163463168/164069376；子进程高水位 31637504/31703040、31703040/31703040、
31866880/31866880。**这是累计高水位，不是独立每次 RSS 增量或精确瞬时内存测量**。
观察服务的一在飞/一待处理上限由服务/Stop 测试验证；这些微视频数字不能外推整集速度、
真实原生识别耗时或准确率，也不能把略快的两次读成「预览加速」。

## 原生视觉证据与 OS 限制

真实 Cocoa MainWindow、DPR 2、两种请求尺寸均读回准确大小；等待、Vision、Rapid、正在停止、
已停止、结束、失败、跨项目及展开阶段后的长历史共 18 个场景。截图由已显示控件的
`QWidget.grab()` 取得，只验 Qt 渲染，不含 OS 标题栏，不等于已激活 OS 窗口操作。

```text
.superpowers/sdd/2026-12-18-gui-ocr-preview/task-3-native.py
.superpowers/sdd/2026-12-18-gui-ocr-preview/task-3-native/results.json
.superpowers/sdd/2026-12-18-gui-ocr-preview/task-3-native/<state>-<1200|1000>.png
```

人工查看图像比例/边界、轮次/时间/状态与停止入口；两尺寸的 `history-bottom` 抓图及 Qt
坐标检查均确认运行日志按钮位于可视 viewport，实时记录保留最后 200 条且可独立滚动。
脚本首次在展开阶段同一时刻就定位日志，布局尚未结算导致未到达；改为布局结算后定位，
最终都可达，未扩大窗口或修改生产布局以掩盖问题。

Orca `computer capabilities` 可用；对精确自建窗口 `pid:17942` 执行 `get-app-state` 返回
`permission_denied: Accessibility permission is required`；随后只读 permissions 却报告
Accessibility 与 screenshots 均 granted，openedSettings/launchedHelper 均 false。未改权限、
未重启工具、未使用 restore-window。因此 **OS 辅助功能树、物理/后台输入、激活窗口验收
仍未验证**，不将 native grabs/offscreen tests 冒充这些验收。
