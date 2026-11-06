# 项目级人物图谱 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 已绑定 `animeko_subject` 的项目自动建立有来源、方向明确的人物图谱，并在全部脚本轮次中共享；未绑定或构建失败时维持原流程。

**Architecture:** 新建 `tenmin.character_graph` 包，将来源获取、模型规范化、程序验证、成功缓存、提示词投影分别封装。管线在 script 新鲜度判断之前准备一次项目上下文，通过显式参数传给生成和审稿，不在生成器内部联网。图谱审稿使用独立证据命名空间和新版报告，保留无图谱路径及旧报告兼容。

**Tech Stack:** Python、Pydantic、httpx、现有 `LLMProvider` / `build_reviewer_provider`、pytest、仓库原子写入与配置切片工具；不新增第三方依赖。

**Spec:** `docs/superpowers/specs/2026-11-05-character-graph-design.md`

## Global Constraints

- 复用 `ProjectConfig.animeko_subject`；未填写时不新增网络或模型调用，不改变旧提示词及配置切片字节。
- 仅阶段集合包含 script 时准备图谱，包含 `--only script`；没有要求用户维护人物表。
- 整理模型优先独立审稿配置，否则主模型；即使关闭事实审稿也按此规则选择。
- 每个失败的 HTTP 请求最多两次；模型最多两次 `complete`，包含格式/引用纠错。专用整理 provider 的 `max_attempts=1`、`transport_max_attempts=1`，不得叠加隐藏重试。
- 默认最多三个 HTTP 请求在飞。抓取条目全部角色及其详情和关系，不递归抓关系目标的详情，不下载图片。
- 不使用嵌套 actors 资料；剧透关系不送模型；ended 关系不作为当前关系；分页覆盖不明不得发布成功图谱。
- 角色 ID、来源 ID、逐字引文、方向谓词及每条原始关系处理记录必须可校验。引文存在不代表自然语言语义已被程序证明。
- 成功缓存独立于 `meta/animeko-<id>.json`，有效缓存优先；`--force` 不刷新人物 API。预期错误两次耗尽后警告并回退，未知异常、取消、中断及落盘失败传播。
- 自建模型客户端在成功、失败、取消时关闭；注入客户端不关闭。tokens 未返回记为未知。
- 同一次批处理使用同一份已验证、不可变上下文；图谱只说明背景身份关系，不证明本集动作、说话者、时间线或画面。
- 不改变当前候选择优政策；不顺带修复“复核新发现旧错误”的问题。
- `animeko_subject` 保持在 `config_slices.EXCLUDED`。人物上下文身份单独参与 script 新鲜度；首次身份文件 mtime 置 epoch 0，提示已有稿用 `--force` 应用；取消绑定用持久状态使旧稿失效一次。
- 图谱事实 ID 与对白位置 ID、`clip.anchor_lines` 分开；图谱报告用 schema 4，旧版 1/2/3 继续可读，无图谱不输出新字段。
- MiniMax 和默认 Chat Completions 协议保持不变。
- pytest / 项目流水线命令用裸 `uv run ...`，其他 shell 命令按仓库规则使用 `rtk`。未经另行授权不提交、不推送；任务检查点使用 diff，不自动 commit。
- 保留 `.superpowers/` 中唯一历史备份、正式 `work/` 成稿及既有无关未跟踪文件。

## 文件职责和依赖顺序

| 文件 | 职责 |
| --- | --- |
| `src/tenmin/character_graph/models.py` | 来源、候选、已验证图谱、缓存身份和准备结果契约；纯函数验证 |
| `src/tenmin/character_graph/sources.py` | HTTP 获取、逐请求重试、角色资料隔离、关系覆盖清单 |
| `src/tenmin/character_graph/context.py` | 稳定事实 ID、排序投影、内容摘要和只读上下文 |
| `src/tenmin/character_graph/normalize.py` | 两次上限的整理调用、反馈校验错误、模型用量 |
| `src/tenmin/character_graph/cache.py` | 缓存验证、来源/诊断/用量发布、人物身份输入 |
| `src/tenmin/character_graph/service.py` | 有效缓存优先、模型选择、所有权与降级的一次准备入口 |
| `src/tenmin/character_graph/prompts/normalize.md` | 来源约束、方向规则、覆盖记录及未知处理 |
| `src/tenmin/script/single.py` 及三个已有脚本提示词 | 将同一上下文传入生成、返工、审稿、修复、复核 |
| `src/tenmin/script/factual_models.py` / `factual_review.py` | 图谱证据校验、schema 4、旧契约隔离 |
| `src/tenmin/pipeline.py` | 项目级准备、新鲜度输入、直接调用和报告发布 |

所有新模型继承项目的严格模型约定；集合用 tuple 或深冻结的值，禁止把可变模型对象直接共享给并发调用。`__init__.py` 只导出外部入口，不导入 provider 或执行 IO。任务 1 定义公共类型，后续任务不得另造同义接口。

### Task 1: 建立图谱契约、方向校验与稳定上下文

**Files:**
- Create: `src/tenmin/character_graph/__init__.py`
- Create: `src/tenmin/character_graph/models.py`
- Create: `src/tenmin/character_graph/context.py`
- Create: `tests/character_graph_fakes.py`
- Create: `tests/test_character_graph_models.py`

**Interfaces:**
- `SourceRecord(id, owner_id, kind, url, pointer, text, target_id=None, relation_label=None, spoiler=False, ended=False)`：kind 为 `summary | infobox | relation`；relation 保留原始行身份，即使不能投影也不能丢。
- `CharacterNode(id, name, name_cn, aliases, cast_roles, reference_only)`；模型不能新增角色 ID 或修改原始姓名。条目外目标只能是 reference-only 节点。
- `SourceBundle(subject_id, nodes, records, inventory_sha256)`；来源 ID 是规范化来源坐标和内容的 SHA-256，不依赖抓取时间。原始关系坐标含 owner ID、页坐标及原始行序号：同一发生位置可复现，接口重排行时允许来源 ID 改变，不声称跨重排稳定。
- `FactProposal(character_id, predicate, value, citations)`、`RelationProposal(subject_id, predicate, object_id, citations)`；`Citation(source_id, quote)`。
- 事实谓词：`gender | role | alias`；关系谓词：`older_sister_of | older_brother_of | younger_sister_of | younger_brother_of | mother_of | father_of | parent_of | teacher_of | classmates_with | relatives_with`。后两种对称谓词按角色 ID 升序归一；不得临时添加自由字符串谓词。
- gender 确定值仅为 `男 | 女`；其他标注保留为 unknown 及原始来源，不能归猜到二者之一。role/alias 使用有逐字来源支持的非空文本。事实键是 `(character_id, predicate, value)`，关系键是 `(subject_id, predicate, object_id)`；`fact_id` 为键的 canonical JSON SHA-256 加 `cg:` 前缀，引用保存在事实记录中，不将抓取时间或行序号混入事实 ID。
- `RelationDisposition(source_id, status, relation_keys, reason)`：status 为 `used | merged | spoiler_excluded | ended_excluded | conflict | unknown`。每条原始关系恰好一份记录；used/merged 必须指向实际采用的关系。
- `GraphProposal(facts, relations, dispositions, unknowns)`；候选不允许提供已验证摘要或自定可信度。
- `VerifiedGraph(subject_id, nodes, facts, relations, dispositions, diagnostics)`：事实/关系由程序分配稳定 `fact_id`，包含程序回填的原始引用。
- `validate_graph(proposal: GraphProposal, sources: SourceBundle) -> VerifiedGraph`；已知契约错误抛 `GraphContractError(code, source_id=None)`，错误消息不回显任意接口或模型文本。
- `CharacterContext(subject_id, graph_sha256, facts, prompt_block)` 和 `project_context(graph: VerifiedGraph, glossary: dict[str, str]) -> CharacterContext`；`context_digest(context) -> str`。摘要包括实际显示译名及投影内容，不包括抓取时间/耗时。

- [ ] **Step 1: 建立最小来源夹具和方向/引用 RED 测试。** `tests/character_graph_fakes.py` 提供 `sample_sources()`：梅 ID 133203 的顶层性别“男”；松 ID 160270 简介“梅の姉。”；一行梅→松“亲属”；一行 spoiler 同学关系；一个 reference-only 节点。提供 `sister_proposal()`，引用松简介，明确 `160270 older_sister_of 133203`，并逐行给出 disposition。

```python
def test_sister_direction_and_source_backfill():
    graph = validate_graph(sister_proposal(), sample_sources())
    edge = graph.relations[0]
    assert (edge.subject_id, edge.predicate, edge.object_id) == (
        160270, "older_sister_of", 133203
    )
    assert edge.citations[0].quote == "梅の姉。"


def test_generic_relative_cannot_alone_prove_sister():
    proposal = sister_proposal(cite_only_generic_relation=True)
    with pytest.raises(GraphContractError, match="insufficient_relation_source"):
        validate_graph(proposal, sample_sources())
```

补充参数化 RED：不存在 ID/来源、错误端点、空或不匹配引文、重复 fact、遗漏/重复 disposition、used 指向不存在关系、声优来源、spoiler/ended 被采用。用两条不同明确性别来源制造冲突：保留诊断，确定事实投影不包含该性别。引用校验只验证可程序判断的条件，不编写正则来假装理解所有日文亲属语义。

- [ ] **Step 2: 运行 RED。** `uv run pytest tests/test_character_graph_models.py -q`；预期新包/契约缺失导致失败。
- [ ] **Step 3: 实现纯契约和投影。** 来源所有权规则：事实须引用同一角色资料；关系引用原始关系时端点集合匹配，精确亲属谓词还必须引用端点之一的明确资料文本，只有通用标签时拒绝。多引用不允许掺入无关角色。程序可验证的显式矛盾（同一角色互斥 gender、同一有向边自反、相反亲属方向并存）进入诊断并从确定投影移除；无法判语义的方向记 unknown。显示译名优先使用 manual glossary，不能借此创建性别事实。

投影格式固定，模型输入明确来源权限：

```text
### 人物身份与关系
以下为背景身份资料，不证明本集动作、对白说话者或画面。
[cg:<digest>] 水之江梅：性别=男；来源 <source_id>「男」
[cg:<digest>] 水之江松 older_sister_of 水之江梅；来源 <source_id>「梅の姉。」
```

`None` 上下文投影为空字符串；排序、摘要通过 canonical JSON（UTF-8、键排序、固定 separators）计算。对称边去重仍保留全部来源处理记录。

- [ ] **Step 4: GREEN 并补稳定性断言。** 相同 SourceRecord 集合（保留原始坐标）以不同容器顺序输入时得到相同 fact ID/context；来源坐标发生变化时重新验证引用，不要求含来源的 context 摘要不变。译名改变使上下文摘要变化；未知资料不补猜；有栖与来理栖保持不同 ID；投影返回值不能反向修改图谱。测试工具提供 `sample_context()`，固定为 `project_context(validate_graph(sister_proposal(), sample_sources()), {})`，供后续任务复用。运行 `uv run pytest tests/test_character_graph_models.py -q`。
- [ ] **Step 5: 检查本任务 diff。** `rtk git diff --check`；记录测试和公开类型，无自动提交。

### Task 2: 获取完整条目人物来源并落实逐请求两次上限

**Files:**
- Create: `src/tenmin/character_graph/sources.py`
- Create: `tests/test_character_graph_sources.py`
- Extend: `tests/character_graph_fakes.py`

**Interfaces:**
- Consumes: Task 1 的 `SourceBundle` / `SourceRecord` / `CharacterNode`。
- Produces: `async fetch_sources(subject_id: int, *, client: httpx.AsyncClient, on_event: Callable[[str], None] | None = None) -> SourceBundle`。
- `GraphFetchError(stage, character_id=None, attempts=2)` 是耗尽后的预期来源异常；JSON/契约不合法用 `GraphContractError`。网络并发常量为 3，单请求 timeout 为 30 秒，两次上限常量为 2。

- [ ] **Step 1: 用真实 httpx MockTransport 写 RED。** 列表返回重复梅 ID、松、旁白及外部关系目标；详情同时包含角色顶层性别“男”和 actors 内相反性别。断言一次列表请求、每个唯一角色两个请求、不抓外部目标详情、保留全部角色类型、不保留演员资料。

```python
@pytest.mark.asyncio
async def test_failed_request_retries_without_refetching_successes():
    transport, calls = graph_transport(fail_first_detail_id=133203)
    async with httpx.AsyncClient(transport=transport) as client:
        bundle = await fetch_sources(554779, client=client)
    assert calls.count("/v2/characters/133203") == 2
    assert calls.count("/v2/characters/160270") == 1
    assert bundle.subject_id == 554779
```

`graph_transport` 在测试工具中定义，返回条目列表、顶层角色详情及关系对象 `{data: [...], total: N}`；未知 URL 立即令测试失败。另测两次 503/超时耗尽、缺少可选 summary/infobox 时保留未知且不重试、必需身份/覆盖字段非法时最多两次、取消/未知异常传播，以及实测在飞请求数从未超过 3。

- [ ] **Step 2: 运行 RED。** `uv run pytest tests/test_character_graph_sources.py -q`。
- [ ] **Step 3: 实现获取和来源投影。** 仅请求 spec 中三个端点；顶层详情从 `detail['summary']`、`detail['infobox']` 及 `detail['character']` 姓名取值，显式构造白名单 payload，不递归遍历 JSON。兼容 `nameCn` / `nameCN`。保留 relation 中 `spoiler`、`ended`、原始标签/注释和 owner/target ID；排除记录仍进入覆盖清单，但不进入模型可用文本。

单请求重试仅包住预期网络/HTTP/解码契约失败，不重跑已完成角色批次，不捕获 CancelledError 或编程错误。`total` 必须为非负整数且非 bool。若 total 超过 data 数量：仅在实际返回明确 next 链接且同源、路径仍为该角色 relations 时追页，并检测环和重复页；没有可验证续页信息则抛覆盖缺口错误，不猜 offset 参数。最终计数和原始行清单必须匹配。

- [ ] **Step 4: GREEN 和缺口回归。** 测试同源 next 两页成功、跨源 next 拒绝、无 next 的 total 缺口、分页环、重复 ID、空列表成功。运行 `uv run pytest tests/test_character_graph_sources.py tests/test_character_graph_models.py -q`。
- [ ] **Step 5: 检查 diff 并记录实际分页适配边界。** 不把“当前接口一页返回”写成永久完整性假设。

### Task 3: 有界模型整理、成功缓存和一次准备服务

**Files:**
- Create: `src/tenmin/character_graph/normalize.py`
- Create: `src/tenmin/character_graph/cache.py`
- Create: `src/tenmin/character_graph/service.py`
- Create: `src/tenmin/character_graph/prompts/normalize.md`
- Modify: `src/tenmin/script/usage.py`（新增 round kind）
- Create: `tests/test_character_graph_service.py`

**Interfaces:**
- `GraphIdentity(subject_id, schema_version, rules_version, provider, model, config_sha256)`；schema/rules 初始版本均 1。config 摘要包括影响整理的 provider/model/API 类型、采样/输出配置，排除 key、timeout、重试和测量值。
- `GraphCache(identity, sources, graph, source_sha256, graph_sha256)`；缓存必须可从内含来源重新调用 `validate_graph`，不能仅相信缓存中的 verified 标签。
- `ContextIdentityWrite(path: Path | None, first_created: bool)`；path 为实际存在的身份文件，首次未绑定且无历史文件时为 None。
- `GraphPreparation(status, context, identity, diagnostics, identity_write: ContextIdentityWrite)`：status 为 `unbound | ready | fallback`。`ready` 必须有 context，其余必须没有；这是“已准备”的结果，和未准备的 `None` 不同。
- `async normalize_graph(sources, *, provider, model_config, usage, on_event=None) -> VerifiedGraph`：传入 provider 必须为专用单次配置或测试注入的单次 provider。
- `async prepare_character_graph(cfg: ProjectConfig, *, on_event=None) -> GraphPreparation`：外部生产入口；内部通过可替换的私有工厂/HTTP client seam 测试，不增添面向 CLI 的配置开关。
- `load_graph_cache(path, identity) -> GraphCache | None`；`save_graph_cache(path, cache) -> None`；`write_context_identity(root, *, status, subject_id, rules_version, context_sha256) -> ContextIdentityWrite`。准备服务在返回前独占调用身份写入；管线只消费结果，不重复写入。

- [ ] **Step 1: 建立 RED 状态机测试。** 使用 FakeProvider 返回 Task 1 proposal；每次调用记录 schema/修复反馈，`last_usage` 给不同数值。预期模型第一次引用错误、第二次正确时恰好两次；连续错误两次后 fallback，不能产生成功缓存。

```python
@pytest.mark.asyncio
async def test_second_contract_failure_falls_back_and_keeps_usage(tmp_path, caplog):
    service = configured_service(tmp_path, proposals=[bad_quote(), bad_quote()])
    result = await service.prepare()
    assert result.status == "fallback"
    assert service.model_calls == 2
    assert not service.success_cache.exists()
    assert "本次未使用人物图谱，已回退原流程" in caplog.text
    assert len(service.saved_usage) == 2
```

`configured_service` 是本测试文件的夹具包装：通过 monkeypatch 替换 service 私有工厂及 `fetch_sources`，调用真实 `prepare_character_graph`，不在生产类加入测试状态。`bad_quote()` 返回 `sister_proposal()` 的深拷贝，将首条 citation.quote 改为来源中不存在的“无此引文”，其余字段不变。再测无 ID 的工厂/网络 spy 均零调用；有效缓存零调用；审稿关闭但配置 reviewer 时仍选择 reviewer；无 reviewer 选择主模型。

- [ ] **Step 2: 运行 RED。** `uv run pytest tests/test_character_graph_service.py -q`。
- [ ] **Step 3: 实现 normalize 和 provider 所有权。** 专用配置副本：

```python
one_shot = selected_config.model_copy(update={
    "max_attempts": 1,
    "transport_max_attempts": 1,
})
```

reviewer 配置用现有 `build_reviewer_provider`，主配置用 `build_provider`；不修改正常生成/审稿实例。两次外层循环每次恰好一次 complete（schema 为 GraphProposal），第一次契约失败把有限错误代码及原始来源重发给模型纠正。提示词写明所有 relation source 必须有 disposition、明确方向、不能读取 actors、不能用原作记忆补事实；数据区用明确界限包裹。每次通过 `track_call(..., 'character_graph', ...)` 记账，网络调用成功但后验契约不合格的 usage 保留，再在诊断中标契约失败。模型异常/资料契约耗尽为 fallback，未知异常与磁盘异常不捕获；owned provider 和 HTTP client 使用 finally 关闭。

- [ ] **Step 4: 实现缓存原子发布和身份输入。** 路径固定：成功 `meta/character-graph-<id>.json`；来源 `meta/character-graph-<id>.sources.json`；诊断 `.diagnostics.json`；用量 `.usage.json`，均与成功文件同 stem。先发布来源/诊断/用量，最后成功缓存；失败不得覆盖已有成功文件为“新成功”。损坏/身份不符缓存视为 miss，读取普通文件，重新验 schema、来源摘要、图谱摘要及引用。来源缓存记录 subject/schema 身份及完整覆盖；兼容且完整可重用，否则重抓；删除成功与来源文件可刷新。换模型/规则重做整理但可复用匹配来源。

身份输入为 `.config/character-graph.json`，内容仅 `status / subject_id / rules_version / context_sha256`，不含模型耗时或错误文本。ready 摘要取实际 context，fallback 摘要为 null；从来未绑定不建文件，曾存在则取消绑定写 unbound 墓碑。复用 `write_slice` 的内容相同不碰 mtime/首次 epoch 0 语义，并返回是否首次创建供日志提示 `--force`。首次文件创建不能伪装成一次现有稿失效。

成功缓存保存源名图谱而非手工译名投影；每次准备（包括缓存命中）用当前有效 glossary 调用 `project_context`，随后计算并写入实际 context 摘要。修改手工译名不重新请求资料或整理模型，但必须改变实际投影和身份输入，不能继续使用旧译名摘要。

- [ ] **Step 5: GREEN 覆盖缓存及生命周期。** 测试换条目/模型/规则、缓存 JSON/摘要/引文损坏、来源不全、模型第二次成功、HTTP 耗尽零整理调用、无 tokens 仍为 null、success/failure/cancel 均关闭自建客户端、注入测试客户端不关闭、IOError/RuntimeError/取消传播。身份测试比较纳秒 mtime：同内容不变；首次为 0；ready→fallback→unbound 各改变一次，重复同状态不变。运行本任务和前两任务测试。
- [ ] **Step 6: 检查 diff、记录调用上限证据。** 不使用真实 API 做日常测试。

### Task 4: 接入生成与全部返工提示词，保持空上下文旧字节

**Files:**
- Modify: `src/tenmin/script/single.py`
- Modify: `src/tenmin/script/prompts/single_episode.md`
- Modify: `src/tenmin/script/prompts/factual_review.md`
- Modify: `src/tenmin/script/prompts/factual_repair.md`
- Modify: `src/tenmin/script/factual_review.py`（上下文传递；证据契约由任务 5 完成）
- Modify: `tests/test_prompt.py`
- Modify: `tests/test_single.py`
- Create: `tests/test_character_graph_prompts.py`

**Interfaces:**
- `build_user_prompt(..., *, with_example=True, glossary=None, character_context: CharacterContext | None = None) -> str`。
- `generate_script(..., *, ..., character_context: CharacterContext | None = None)` 返回值不变；`review_and_repair` 同样增加可选 keyword；内部 `_review_prompt` 和 repair prompt renderer 收相同参数。
- 消费 Task 1 的 context，不在这些函数中创建、刷新图谱或访问网络。

- [ ] **Step 1: 先捕获旧字节再写 RED。** 用当前固定无图谱 fixture 记录首稿/去范例返工/初审/修复/复核五份 prompt digest，保存为测试常量并注明输入来源；不在执行测试时从生产函数动态生成 expected。现有 `test_no_screen_text_preserves_existing_prompt_bytes` 必须继续保留其历史布局验证，不用无条件更新旧摘要掩盖回归。

```python
def test_character_context_is_shared_before_example(cfg, track, report):
    context = sample_context()
    first = build_user_prompt(cfg, track, report, character_context=context)
    followup = build_user_prompt(
        cfg, track, report, with_example=False, character_context=context
    )
    assert first.count(context.prompt_block) == 1
    assert followup.count(context.prompt_block) == 1
    assert first.index(context.prompt_block) < first.index("另一部作品")
```

集成 FakeProvider 按 schema 返回首稿、超预算稿返工、ReviewResponse/GraphReviewResponse、BeatPatch、复核；捕获每轮 prompt，断言相同 context 内容/摘要。任务 5 完成前可以先验证 review renderer，而不是提前伪造新的审稿成功结果。

- [ ] **Step 2: 运行 RED。** `uv run pytest tests/test_character_graph_prompts.py tests/test_prompt.py -q`。
- [ ] **Step 3: 实现可选块注入。** 整节（含自己的空行）通过 `{{character_context_block}}` 插在本集素材区、few-shot 之前；None 值逐字节为空。提示词明确图谱的背景权限、本集对白的事件权限，保留已提交的自然话术规则；修复只修改已授权节点，不能因图谱顺带改其他节点。首次生成和去范例返工的共同前缀仍一致。
- [ ] **Step 4: GREEN。** 检查结构重试、预算返工、初审、每次修复/复核均收到同一快照；调用者修改原始 glossary 不影响已经准备的 context。运行 `uv run pytest tests/test_character_graph_prompts.py tests/test_prompt.py tests/test_single.py -q`。
- [ ] **Step 5: 检查 diff。** 不修改 provider 协议，不修改结构重试/时长预算上限。

### Task 5: 图谱审稿证据与 schema 4 报告兼容

**Files:**
- Modify: `src/tenmin/script/factual_models.py`
- Modify: `src/tenmin/script/factual_review.py`
- Modify: `tests/test_factual_review.py`
- Modify: `tests/test_pipeline_factual_review.py`
- Create: `tests/test_character_graph_review.py`

**Interfaces:**
- 新增 `GraphReviewIssue(ReviewIssue)` 的 `graph_fact_ids: list[str]` 和 `GraphReviewResponse(issues: list[GraphReviewIssue])`，旧 ReviewResponse 不增字段。
- `GraphVerifiedIssue` 附 `graph_evidence`：由程序从 CharacterContext 回填的完整事实/来源。共享函数使用显式类型联合，不把所有字段降为 Any。
- `verify_review(..., *, character_context=None)`：无图谱仍走原契约；有图谱校验独立事实 ID。背景身份矛盾可仅凭 graph 引用，事件/时间线/说话者的 contradicted 仍要求本集对白证据，`needs_visual_check` 不因图谱升级。
- ReviewRun / 持久报告 schema 4 增 `character_graph_sha256`、subject ID，并支持图谱 issue/round 历史；旧版 1/2/3 输出/加载规则保持。图谱 enabled 但事实审稿 disabled 时同样记录已用于生成的快照，状态仍 disabled。

- [ ] **Step 1: 写 RED 证据及历史测试。** fixture 角色事实 `cg:male` 支持“她”与梅男性身份矛盾；unknown ID、把 cg ID 塞进 evidence_ids、拿 teacher 背景证明“老师在本集说了这句”均拒绝。验证 quote 从 context 回填而非信任模型。

```python
def test_graph_evidence_never_occupies_dialogue_ids():
    issues = verify_review(
        male_pronoun_response(graph_fact_ids=["cg:male"], evidence_ids=[]),
        male_pronoun_script(), sample_dialogue_evidence(),
        character_context=male_context(),
    )
    assert issues[0].evidence == []
    assert issues[0].graph_evidence[0].value == "男"
```

以上 helper 定义在本测试文件，用 Task 1 sample_context 构造受控事实；script 的原文必须确有该 excerpt。再测有图谱的 accepted/rejected/后轮失败 history、disabled 状态，及旧 1/2/3 报告 fixture 原样可读。

- [ ] **Step 2: 运行 RED。** `uv run pytest tests/test_character_graph_review.py -q`。
- [ ] **Step 3: 实现严格分支。** graph context 有值时才选择 GraphReviewResponse 和 schema 4；input SHA 包含 context 摘要。所有 initial/candidate/final/round issues 保留引用，候选身份键仅在图谱分支扩展排序后的 graph_fact_ids，不改变 new-major 拒绝/评分原则。报告 version guard 拒绝旧版携带 graph 字段，也拒绝 v4 缺摘要、unknown fact、图谱历史不一致。v4 可有独立 reviewer 或主模型自审；不能沿用“version >= 3 必有 reviewer”判断，改成显式身份对校验。
- [ ] **Step 4: GREEN 和真实编排离线测试。** 通过生产 review_and_repair 走 review→repair→recheck；确认引用同一 context、旧对白 ID/clip anchor 完全不改、不同集 usage 不串、失败回退及异常传播不变。运行 `uv run pytest tests/test_character_graph_review.py tests/test_factual_review.py tests/test_pipeline_factual_review.py tests/test_independent_reviewer.py -q`。
- [ ] **Step 5: 检查 diff。** 报告载入器既校验 schema/状态，也继续绑定实际 script SHA。

### Task 6: 项目级管线准备、新鲜度及降级继续交付

**Files:**
- Modify: `src/tenmin/pipeline.py`
- Modify: `tests/test_pipeline.py`
- Modify: `tests/test_config_slices.py`
- Create: `tests/test_pipeline_character_graph.py`

**Interfaces:**
- `run_script(..., *, ..., character_graph: GraphPreparation | None = None)`；None 表示尚未准备，明确 unbound/fallback 禁止再次准备。
- `run_pipeline` 在已有媒体 preflight 之后、第一次 `_launch_scripts` 新鲜度判断之前，只在 script 属于 wanted 时调用准备服务一次；把结果显式传给全部集。
- `_script_inputs(paths, episode)` 追加存在的 `.config/character-graph.json`；不加入原始来源、usage、诊断、成功缓存 mtime。
- `run_script` 直接入口在生成调用前获得一次准备结果，不要求先 ingest；服务负责写入身份输入，已传准备结果不再调用服务或重复写身份。图谱独立客户端的所有权由服务负责，正常 reviewer 的原有所有权保留。

- [ ] **Step 1: 写 RED 管线测试。** 使用真实 Paths/配置/微型对白、fake 媒体边界及 schema-aware FakeProvider，避免隐藏 fake 自行返回 clean。

```python
@pytest.mark.asyncio
async def test_batch_prepares_graph_once_and_shares_snapshot(project, monkeypatch):
    prepared = ready_graph()
    calls = install_preparation_spy(monkeypatch, prepared)
    results = await run_script_only_batch(project)
    assert calls == [project.animeko_subject]
    assert {r.character_graph_sha256 for r in results} == {
        prepared.context.graph_sha256
    }
```

这些 helper 放在本测试文件：`run_script_only_batch` 调用真实 run_pipeline 的 script-only 模式并读取两集报告，`install_preparation_spy` 仅替换准备入口，`ready_graph` 使用 Task 1 受控 graph。另测无 ID、非 script 阶段、直接 run_script、审稿关闭、已传 fallback、脚本并发窗口多集、准备失败仍产生交付物及警告。

- [ ] **Step 2: 运行 RED。** `uv run pytest tests/test_pipeline_character_graph.py -q`。
- [ ] **Step 3: 接入服务和输入。** 不移动原媒体 preflight 到付费调用之后；不要为预填无来源集构建无用图谱。新身份文件首次存在时警告旧稿需 force，保留 epoch 0；内容变化/换绑定/fallback 状态改变正常失效。曾绑定后取消绑定保留 unbound 文件为输入，使旧稿失效一次；从未绑定则没有额外输入文件。日志通过现有 reporter/警告渠道显示 subject/失败环节/第几次/降级，不把重复失败详情塞进身份摘要。

报告发布仍为 script→drafts→report 各自原子写；v4 使用明确 graph 元数据和实际 script digest，独立 reviewer 字段只在实际存在时写入。图谱诊断缺失不额外触发已完成稿的付费审稿。不要改 animeko_subject 的 EXCLUDED 或旧名表写入策略。

- [ ] **Step 4: GREEN 新鲜度/异常测试。** 覆盖有效缓存零调用；同上下文身份 mtime 不变；首次升级旧稿不自动重跑；第二次内容变化会重跑；取消绑定仅一次；fetch/model 两次失败继续原生成；IO/unknown/cancel 传播；新的图谱身份被所有并发集使用。运行 `uv run pytest tests/test_pipeline_character_graph.py tests/test_pipeline.py tests/test_config_slices.py tests/test_pipeline_factual_review.py -q`。
- [ ] **Step 5: 检查 diff 和无 ID 字节回归。** 对比旧配置切片、旧 prompt、无图谱 report 字节；不得通过修改 expected 把兼容缺陷变绿。

### Task 7: 全量验证、正式说明与隔离 Seitokai 验收

**Files:**
- Create: `docs/character-graph-validation.md`
- Modify: `AGENTS.md`（新包职责、绑定激活、缓存与失败策略）
- Tests: 前六任务全部测试、现有 MiniMax/provider 回归。

**Interfaces:**
- 消费正式 prepare/generate/review/report 接口；验收 runner 仅放新的忽略 scratch 目录，不把实验程序加入生产包。
- 文档区分来源覆盖、程序契约、人物事实语义、实际最终稿质量四项结论。

- [ ] **Step 1: 跑离线全量和范围 lint。**

```bash
uv run pytest tests/ -q -m 'not llm'
uv run pytest tests/test_llm.py tests/test_independent_reviewer.py -q
```

使用已配置的 Ruff 对本功能全部修改 Python 文件运行检查；`rtk git diff --check`。失败按测试名记录并修复；不能把未返回 tokens 写成 0。MiniMax/default Chat Completions 测试必须保留原请求体/路由断言，不用新 mock 掩盖协议变化。

- [ ] **Step 2: 在新的忽略目录保存验收输入和摘要。** 读取 `work/seitokai` 当前配置、E01/E03 对白/信号/正式 script 及关联 glossary，记录 SHA 和纳秒 mtime；创建隔离 root 的配置及输入副本。所有图谱来源/缓存/身份/usage/生成和报告仅写隔离 root。模型密钥通过现成 Settings 读取，不写入文件；本地 Responses 仅用占位 key，禁止把真实 MiniMax key 发送本地。
- [ ] **Step 3: 使用正式入口验收。** 绑定 554779，第一次准备记录34角色等实际抓取计数、所有关系行 disposition，第二次复用验证零网络/模型调用。对隔离 E01/E03 跑新生成→预算→审稿→一轮修复/复核，保存原稿/候选/最终稿、提示词与用量，两个案例各执行一次，不因效果差自动多次重跑。若真实服务不可用，记录阻塞和完成范围，不用离线绿灯替代效果验收。
- [ ] **Step 4: 阅读并记录结果。** 核对梅男性、松 older_sister_of 梅方向、有栖/来理栖不同 ID、声优无污染；检查原始关系每行有处置且未知未冒充事实。逐段阅读 E01/E03 新稿及修复，分别记录“检出/修复提出/候选采纳/最终保留问题”；不把 model clean 当作正确性证明。结束重算正式稿和唯一历史备份摘要，要求无变化，关闭客户端。
- [ ] **Step 5: 更新正式说明并完成全改动审查。** `AGENTS.md` 按 writing-for-agents 技能只写当前功能权威约束；验证文档写实际命令、结果、失败及效果边界，实验数据保留本地。按 requesting-code-review / 当前执行方式完成任务及最终审查；有新修复再跑覆盖测试和必要全量。未经用户另行授权不 commit/push，也不删除含唯一备份的 scratch。

## 自审覆盖表

| Spec 要求 | 实现任务 / 关键验证 |
| --- | --- |
| 激活、无 ID 兼容、only script、直接入口 | 3、4、6：零调用、旧字节、一次准备 |
| 全角色、外部引用、actor 隔离、分页、spoiler/ended | 1、2：MockTransport 与覆盖清单 |
| 来源、方向、有限谓词、冲突、逐行 disposition | 1、3：纯验证与两次整理 |
| 缓存身份、原子发布、手动刷新、两次上限、日志降级 | 2、3、6：调用计数、摘要、IO/cancel |
| 所有权、用量、共享不可变快照 | 3、4、5、6：关闭、未知 tokens、并发 |
| 所有脚本轮次与前缀布局 | 4、5：五类 prompt 及生产编排 |
| 两套证据命名空间、schema 4、旧报告 | 5、6：严格版本/历史/实际稿 SHA |
| 内容新鲜度、首次 epoch 0、取消绑定、EXCLUDED | 3、6：mtime 与旧稿保护 |
| 原 provider 协议及 Seitokai 真实边界 | 7：离线全量、原协议断言、隔离验收 |

执行时若计划细节与设计冲突，以 Spec 为准并记入执行账本。尤其不能用“引文能匹配”替代方向语义审查，也不能静默把分页缺口或未处理关系视为成功。
