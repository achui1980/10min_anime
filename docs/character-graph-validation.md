# 人物图谱验证记录

## 整理改为代码提取（2026-12-31）

下文凡描述「LLM 整理整份来源」的内容均为历史记录。刷新后的 Seitokai 来源（62 角色、461 条记录、约 21 万字符）让 MiniMax-M3 两次整理都失败（`disposition_coverage`、`relation_endpoints`）。现在性别、别名、关系由代码提取，LLM 只从角色简介摘身份（逐字校验）；`RULES_VERSION` 升到 4，提示词投影去掉来源引文。稿件准确率是否改善仍未验证。

## 最终修复波：离线状态更新（2026-11-06）

**F1–F4 和 P3 已实现离线修复；实际 graph-backed live 验收仍未验证。** 下文 2026-11-05 的真实调用记录保留为历史失败证据，不把回放结果改写成新的真实验收。此轮没有联网、模型调用或单集重跑。

- F1：保留真实关系响应 `sources/003.json` 的三行成功解析 `relation.cn`，安全证据保留 `cn/desc`、原始 `/data/{i}` 和 URL；`viceVersaTo` 不推导方向，目标预览/嵌套 actor 不作人物事实。
- F2/F3：两份保留详情 `002.json`、`004.json` 的顶层 `{fields:[{key,values:[{v,k?}]}]}` 逐值回放；空值跳过且原始索引不重编号，字段名/字段指针/值指针/子标签保留。确定性别及冲突只认 `性别`/`性別` 字段，未知标签保持未知；别名证据不自动变成方向姓名别名。缺失或畸形可选字段保持未知，不因其重试。
- 来源缓存 schema 与规则版本升至 2，使旧的缺字段缓存失效。关系有限方向及审稿原子句边界保持现有范围。
- F4：v4 报告保存实际 companion drafts 字节 SHA；加载检查其元数据、初审 before、每轮 best/candidate、顶层候选及最终稿一致性，将 beat/field/clip/excerpt/完整 `source_narration` 绑定到对应稿。实际 script SHA 匹配仍不足以绕过绑定。v1–3 原路径保持；缺少新摘要/保留稿的旧 v4 拒绝关联，不触发模型调用。
- P3：HTTP 契约异常携带本请求 stage/attempt；并发事件不再决定失败身份。provider factory 失败报告 normalize 0/2，表示尚未开始 complete。

新增回放只覆盖已有完整响应的单个角色（133201）的列表子集、详情及关系；另独立回放 133202 详情。没有伪造其余 33 个角色资料或完整 live 来源分母。真实梅性别、松→梅方向、全角色处置及稿件修复收益仍需另行授权验收。

本轮最终全离线套件：`uv run pytest tests/ -q -m 'not llm'` → **4135 passed, 41 skipped, 1 deselected**；provider 回归 **200 passed**；范围 Ruff 与 diff 检查通过。仅现有 Google SDK warning。详细 RED/GREEN、最终检查结果及保护核对见 `.superpowers/sdd/2026-11-05-character-graph/final-fix-report.md` 与同目录 `final-fix-*.txt`。此前列出的 4097/200 是历史记录，不是本轮新结果。

## 历史验收结论（2026-11-05）

**离线契约检查通过；Seitokai 真实图谱验收阻塞。** 实际 API 可访问，但来源适配与返回形态不符。两集各执行一次生产生成流程，均使用明确的图谱 fallback；不能据此宣称人物图谱改善了准确率。

| 结论层 | 实际结果 |
| --- | --- |
| 来源覆盖 | 条目列表 34 行、34 个不同角色；详情仅完成 2/34；关系完整解析 0/34，尚无全条目关系总数 |
| 程序契约 | 4097 离线测试通过；真实来源校验失败，未发布成功来源/图谱缓存，无 schema 4 实测报告 |
| 人物事实语义 | 列表保留有栖/来理栖不同 ID；梅男性及松→梅姐姐关系未形成已验证图谱事实 |
| 实际最终稿质量 | E01 候选被拒、错误保留；E03 审稿契约失败、原稿保留；不是 clean，也不是事实正确保证 |

## 新鲜离线验证

```bash
uv run pytest tests/ -q -m 'not llm'
# 4097 passed, 41 skipped, 1 deselected, 1 warning in 28.50s
uv run pytest tests/test_llm.py tests/test_independent_reviewer.py -q
# 200 passed, 1 warning in 2.63s
```

范围 Ruff：对 `git diff --name-only -- '*.py'` 中全部修改文件，加上 `src/tenmin/character_graph/`、`tests/character_graph_fakes.py` 和所有 `tests/test_*graph*.py` 执行 `uv run ruff check`，结果 `All checks passed!`。`rtk git diff --check` 通过。pytest 使用裸 `uv run`；没有替换既有 MiniMax/Chat Completions 路由及请求体断言。唯一 warning 为现有 Google SDK `_UnionGenericAlias` 弃用提示。

覆盖包括无绑定零调用和旧 prompt/config 字节、全角色/外部节点/actor 隔离、分页及排除、逐行 disposition、冲突和方向未知、缓存重验/身份新鲜度、重试上限/清理/异常传播、五类提示词、证据命名空间、schema 4/旧报告和管线一次准备。这些是自动测试覆盖范围，**不是这次真实来源完整率**。

## 隔离与调用方法

本地证据根（简称 `scratch`）：

```text
.superpowers/sdd/2026-11-05-character-graph/task-7-acceptance-20261105/
```

新建目录内 `.gitignore` 忽略全部验收数据。runner 与分析程序只在这里，不进入生产包。执行前独占创建：

- `edited-before.json`：AGENTS.md 原字节及新验证文档原先不存在的记录。
- `protected-before.json`：整个 `work/seitokai`、既有三个 `seitokai-*` 历史 scratch 的文件 SHA-256、size、纳秒 mtime，以及 `.env` 摘要（不复制环境文件内容）。涵盖正式 E01/E03 script、对白/信号、YAML、glossary 和唯一历史备份。
- `production-before.json`：src/tests 文件 SHA，供结束核对前六任务代码未变。

隔离 root 是 `scratch/isolated/`；复制 E01/E03 对白、信号、正式稿（放 `originals/`），有关 glossary 存在时复制。原配置通过 `load_project` 读取，解析后副本写 `config-resolved.json`，所有新增身份、usage、稿件、报告均写隔离 root。没有运行 ingest、写正式 YAML、重渲染或写正式稿。

唯一 live 命令：

```bash
uv run python .superpowers/sdd/2026-11-05-character-graph/task-7-acceptance-20261105/live.py
```

runner 调用正式 `prepare_character_graph`，将同一个返回结果显式传给两次正式 `pipeline.run_script`；后者执行 `generate_script`、预算、事实审稿/修复/复核及正式发布，最后由 `_load_matching_script_review` 验证报告与实际稿 SHA 匹配。装饰器仅保存 complete 输入/输出、用量和客户端关闭证据；HTTP response hook 保存真实返回体，不改返回数据，不补造图谱。

主生成/修复：MiniMax-M3，现成 Settings 的 MiniMax key，仅 `https://api.minimax.cn/v1`。独立审稿及图谱整理配置：`gpt-6-luna`，Responses，`http://localhost:4141/v1`，**仅进程内占位 key**。真实 key 未发送本地，未写入证据；Settings 凭据扫描匹配数为 0。全部 provider schema/transport attempts 设为 1，图谱仍由生产层最多两次整理、每 HTTP 请求最多两次；原有语义校验重试上限 2、预算返工上限 1，事实修复上限 1。不因质量失败额外重跑。

## 来源/API 阻塞与覆盖清单

5 个已完成 HTTP 响应均为 200：列表一次、详情两次、同一角色关系两次。事件记录有 7 个请求尝试入口，其中两个在失败收摊时未得到响应；不把它们计作成功。列表 role 数量为 1→5、2→24、4→4、5→1，所有角色都计入清单。

真实关系 `133201/relations`：`total=3`、`data` 长度 3，标签在 `relation.cn`，而 `sources._relation_page` 只取 `relation.name`。两次真实响应均无法解析，抛 `GraphContractError(invalid_relation_label)`；对保存的返回体离线调用原解析器复现相同错误，没有追加联网。

| 原始行（owner 133201） | target | 实际 cn 标签 | disposition 结果 |
| --- | --- | --- | --- |
| `/data/0` | 160256 平塚敏深 | 老师 | 解析前阻塞，无生产 disposition |
| `/data/1` | 133203 水之江梅 | 同学 | 解析前阻塞，无生产 disposition |
| `/data/2` | 160288 蓮間暁子 | 同学 | 解析前阻塞，无生产 disposition |

这三行均非 spoiler/ended；第二次响应是同一页重试，不能算六条独立关系。完整关系获取/逐行规范化验收**未完成**，其他 33 角色关系未知。没有把未知行写成采用事实。

第二个已确认适配缺口：两份真实详情的顶层 infobox 是 `{template, fields:[{key,values:[{v}]}]}`，而 `_profile` 仅接受 `list[{value}]`，离线回放只产生 summary，丢失全部 infobox 字段。声优资料在 `character.actors` 中，回放没有泄露到 SourceRecord；这一有限观察不能替代完整 34 角色的无污染验收。

图谱整理 complete **0 次**，来源 bundle/成功图谱未发布，context 为 None。只发布 fallback 身份、失败诊断、空整理 usage。有效缓存未建立，第二次零调用缓存复用验收阻塞；没有再次 prepare 以免重复失败案例。

日志附带问题：最终显示 `stage=detail attempt=1/2`，但实际是 relations 第二次解析失败。`service.event` 用共享可变 stage/attempt，被并发详情事件覆盖。账本已延期的 Task 3 P3 是 provider-factory 失败继承 HTTP attempt；本次未触发 factory，但观察到同一计数设计的相邻误报。两个现象分别记录，生产代码未改。

## 人物事实与方向语义审查

| 要求 | 已观察证据 | 本次结论 |
| --- | --- | --- |
| 梅是男性 | 关系返回的目标预览 `character.info` 写“性别 男”；E03 对白位置 372/386 为“弟弟” | 原始证据支持男性，但预览不是已验证事实，梅详情未完成，无确定图谱性别 |
| 松 older_sister_of 梅 | 列表松 160270；E03 对白 424 自称“阿梅的姊姊…水之江松”，372/386 为弟弟 | 剧情对白支持姐姐→弟弟，不能声称已验证图谱边；松详情/关系均未完成 |
| 有栖与来理栖 | 列表有栖 133206、来理栖 160280，不同节点 | 列表 ID 区分通过；后续整理与稿件身份区分未通过端到端验收 |
| 声优无污染 | 已完成两份详情含嵌套演员资料，原 `_profile` 回放仅取角色 summary | 部分隔离检查通过；没有模型图谱输出可检查 |

方向标签或互逆 ID 不能代替语义解释。现有确定方向规则非常窄：仅接受角色自身完整文本恰好为目标唯一姓名加日文 `の姉。` 等有限句式；其他文本可能变成 `unknown_direction`。本次没有真实方向边，不能把 fixture“梅の姉。”的绿灯宣传为中文简介处理能力。

## 调用次数、用量及清理

| 案例 | 生成/语义重试 | 预算返工 | 初审 | 修复 | 复核 | 合计 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| E01 | 2 | 1 | 1 | 1 | 1 | 6 |
| E03 | 3 | 0（已在容差） | 1 | 0（审稿契约失败） | 0 | 4 |
| 图谱 | — | — | — | — | — | 0 |

10 次 complete 均返回 provider schema 对象；这与后续生产契约是否接受是两件事。每次底层 `requests=1`。MiniMax 7 次调用 token 字段全部 null（未知），不能报告为零或可计算总费用。本地审稿 3 次分别为：

| 阶段 | input tokens | output tokens | total | cached |
| --- | ---: | ---: | ---: | ---: |
| E01 初审 | 39481 | 6609 | 46090 | 0 |
| E01 复核 | 44530 | 12122 | 56652 | 0 |
| E03 初审 | 37881 | 8838 | 46719 | 0 |

已知部分合计 input 121892、output 27569、total 149461；不包含未知的 MiniMax 用量。来源 HTTP 客户端关闭，4 个生成/审稿 provider 及其持有 HTTP 客户端全部关闭（5 条清理记录）。未构造图谱 provider。

## 实际稿件阅读：检出、提出、采纳、保留问题

阅读了两集隔离 before/final 全部 16 段旁白及画面描述、E01 候选 8 段、模型原始审稿与复核；对照相关对白。未看片，不作镜头或全片准确率结论。

### E01

- 检出：初审 10 项（8 unsupported、1 contradicted、1 needs_visual_check，全部 minor）；没有检出开头把梅写成“才女/她”的核心性别错误。审稿 reason/suggestion 也沿用了“她”。
- 修复提出：7 个节点发生候选变化，删“唯一能救评价”、修资料事件顺序、删“替会长隐瞒”、删“不是靠背答案”、收窄预算项目、去掉一句说话者归属、删当众确认婚事等。候选仍保留“才女/她”，且将书记任命提前后又在下一段重复。
- 候选采纳：复核 18 项（14 unsupported、2 contradicted、2 needs_visual_check），可修复项 16 比原来的 9 多，`no_improvement`，accepted_rounds=0。最终稿逐对象等于 before；不是已修复交付。
- 最终保留：beat1 女性身份及唯一方法断言；beat2 资料顺序和“自称惯犯”；beat3 隐瞒动机；beat4 背答案断言和梅“她”；beat5 预算混指及心软动机；beat6 多处具体说话者/动作未证；beat7 失声、兔子影片窗口与指代问题；beat8 当众确认婚事。294.2 秒对目标 240 秒，超 ±12% 容差。
- 复核也新发现多个旧稿已有说话者问题，例如“还自称惯犯”在 before/candidate 同时存在。该现象与既有候选择优边界相符，不在本任务改政策。

### E03

- 检出（原始响应）：11 项，其中有尾鸟绽/梅性别代词、泳装、姐姐/弟弟对象、动机等；**程序接受 0 项**。第 7 项（1-based）把 beat7 的“古都吹太贺只能尴尬承认刚才忘了说”定位成 beat6，`excerpt_mismatch item=7`，整轮拒绝。
- 修复提出/候选采纳：未进入修复，候选不存在，accepted_rounds=0。配置一轮是上限，不能为填满流程而伪造修复。
- 最终保留：beat1 水量和药用途推断；beat2 水虿情节的说话者/画面待核；beat3 泳装误写和男女代词混用；beat4 退烧及说话者推断；beat5 用药动作需看片、梅仍写“她”；beat6/7 将会长称“古都吹太贺”，人物混淆；beat7 姐弟主方向正确但又写“检查姐姐”；beat8 三个人物与“十年前”资料归属仍可疑，不能证明有栖/来理栖分清。233.1 秒在预算容差内，但不代表事实正确。
- `review_failed` 报告的空 final_issues 表示整轮未通过，不是未发现错误或 clean。

## 发布、证据与后续边界

两集生产报告加载器均确认与隔离 script SHA 匹配；因图谱 fallback，报告正确使用 schema 3 而不是 schema 4。E01 script SHA `059cb783a2fdb999d60685b441781b8db272f9c6f9faaaf9a278c4449d3f4c6b`；E03 为 `7f739c16b6cb8bd6bca91244ae67c3a311e61d8d0dd544b6d6a94b2116bdf86b`。

本地文件：`checks.json` 和四份检查日志；`live.py`；`calls/*-input/output.json`；`sources/*.json`；`preparation-first.json`；`live-result.json`；`analysis.json`；`audit.json`；逐段 `reading.md`；`isolated/03_script/` 完整稿/候选/报告/usage；结束保护核对与 artifact SHA 清单。原始演员资料仅用于本地来源审计，不投影为人物事实。

本轮只交付验收与说明。阻塞的来源适配、有限方向规则的真实覆盖及 E03 契约失败需要另行处理；修复后须重新授权新的独立验收，不能把本轮失败案例不断重跑来挑成功样本。评估始终分别报告来源覆盖、程序契约、人物语义、最终稿采纳与残留问题。
