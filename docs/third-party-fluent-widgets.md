# Fluent Widgets 第三方依赖与授权边界

本地桌面迁移固定使用 **`PySide6-Fluent-Widgets==1.11.3`**，Python 导入名为
`qfluentwidgets`。使用 PySide6 对应发行包，不同时安装 PyQt5、PyQt6、PySide2
变体，不启用 `full` extra 或 Pro 功能。窗口仍使用系统标题栏。

## 来源与许可证

- [PyPI 精确版本](https://pypi.org/project/PySide6-Fluent-Widgets/1.11.3/)
- [上游 PySide6 分支](https://github.com/zhiyiYo/PyQt-Fluent-Widgets/tree/PySide6)
- [上游 LICENSE 全文](https://github.com/zhiyiYo/PyQt-Fluent-Widgets/blob/PySide6/LICENSE)
- [上游 README 授权声明](https://github.com/zhiyiYo/PyQt-Fluent-Widgets/blob/PySide6/README.md#license)

上游 README 声明采用 GPLv3／商业双授权：非商业用途采用 GPLv3，商业用途要求购买
商业许可证。以上为上游声明的记录，不代替法律审查。分支链接会随上游更新；安装身份
由上述精确版本及 `uv.lock` 中的发行物摘要固定。

**本次批准仅限本地开发与验证。** 这不代表为 Tenmin 整体选择了许可证，也不代表已取得
商业授权。商业使用或对外分发前，必须由项目所有者审查适用授权、第三方及传递依赖义务，
确认所需授权后才能继续；如存在冲突，应停止该使用／发布路径。本迁移不购买授权、
不重新许可项目、不发布包或推送代码。

## 安装影响与边界

该发行包引入 `darkdetect` 和 `PySideSix-Frameless-Window`；后者的上游声明在 macOS
引入 `pycocoa` 与 `pyobjc`，在 Windows 引入 `pywin32`。这些传递依赖不因 Tenmin
保留原生窗口边框而被删改。`pyobjc` 又按操作系统版本引入各框架绑定。

2026-12-17 在隔离的 macOS 开发 worktree 实测：已安装发行包从 **62 增至 222**，
净增 **160**，其中 **156** 个为 PyObjC 发行包；无既有包移除或版本变化。
这是该环境的安装结果，不是跨平台固定增量，也不是原型环境总数 166 的复述。
全平台锁文件从 120 增至 282 个包（含未在该系统安装的受标记依赖与可选依赖）；
Python 下限仍为 3.12，既有 PySide6 6.12.1 等锁定版本未变化。

仅修改隔离 worktree 的环境，不重装用户原工作区环境，不改变 OCR／ASR extras 或
证书。主题只在 GUI 路径初始化，使用公开 API 且 `save=False`；CLI 导入不加载 Fluent
或 QtWidgets。导航组件只做页面选择，不承担项目或任务业务。
