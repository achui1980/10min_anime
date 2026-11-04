# 脚本事实审稿与局部修复 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 新生成脚本在交付前经过有界事实审稿、局部修复与复核，保留可追溯报告，发现问题仍继续制作。

**Architecture:** 在现有时长返工之后接入无文件 IO 的事实审稿模块；证据整理与契约模型分别放在同包的小模块。`generate_script` 保持二元组返回，通过每集独立的可选结果列表交给 pipeline 原子发布报告和草稿；不改变现有 provider 实现。

**Tech Stack:** Python >=3.12、Pydantic、现有异步 LLMProvider、pytest/pytest-asyncio、tenmin.atomic；无新依赖。

**Spec:** `docs/superpowers/specs/2026-11-03-script-factual-review-design.md`

## Global Constraints

- **审稿不阻断交付。** 严重事实问题仍存在时继续 docgen、voice、render；未知异常、磁盘错误、取消和中断正常传播。
- `factual_review_enabled: bool = True`；`factual_repair_rounds: int = 1`，允许 0–1。
- 无问题新增一次 complete；有问题最多新增三次 complete，不含 provider 内部既有重试。
- 事实修复后只重算估算与超预算警告，不再触发新的时长改写。
- `evidence_id` 是 `track.lines` 的 1-based 位置；旧 `clip.anchor_lines` 保持 idx/merged_from 语义。
- 不使用原作记忆补证据，不把 glossary 当成人物性别/关系事实，不把仅需看片的问题自动修掉。
- 修复节点顺序、数量及 ID 不变；新增 major 或 major 总数增加时拒绝候选；未严格改善也保留原稿。
- 报告状态只有 clean、issues_remaining、review_failed、disabled；未完成审稿不能标 clean。
- 诊断文件不参与新鲜度，缺报告不触发付费调用；最终 script SHA-256 绑定报告。
- 保留现有 prompt 前缀顺序和 MiniMax/provider 行为；首稿生成失败仍按原语义失败。
- pytest/pipeline 一律裸 `uv run ...`，不得套 rtk；其他 shell 遵循仓库 RTK 约定。
- 自动测试不调用真实模型。真实效果验收仅关注 fx、kusuriya3、niya、seitokai。
- 执行时用独立 worktree。用户原工作区未跟踪文件不移动、不删除。未获明确提交授权前不执行 commit；下文每个任务以可审查 diff 为检查点，获得授权后才逐任务提交。

---

## 文件与职责

| 文件 | 职责 |
| --- | --- |
| `src/tenmin/script/factual_evidence.py`（新） | 确定性证据选择、画面文字补充、源数据摘要 |
| `src/tenmin/script/factual_models.py`（新） | LLM 审稿/patch schema、验证后的问题、过程结果 |
| `src/tenmin/script/factual_review.py`（新） | 结果契约检查、深拷贝 patch、有界调用与候选择优；不负责 IO |
| `src/tenmin/script/prompts/factual_review.md`（新） | 对完整稿审稿及复核共用模板 |
| `src/tenmin/script/prompts/factual_repair.md`（新） | 仅返回获授权节点的完整 LLMBeat 替换列表 |
| `src/tenmin/config.py` | 两个 llm 配置字段 |
| `src/tenmin/script/single.py` | 首稿补充 screen_text、最终审稿接入、结果 sink |
| `src/tenmin/script/usage.py` | 三种调用轮次 |
| `src/tenmin/pipeline.py` | Paths、最终稿/报告/草稿发布及报告路径警告 |
| `tests/test_factual_evidence.py`（新） | 证据身份、筛选、截断与共享素材 |
| `tests/test_factual_review.py`（新） | 模块公开接口、patch 与失败/择优矩阵 |
| `tests/test_pipeline_factual_review.py`（新） | 发布、摘要、继续交付与缓存 |
| 现有 config/single/prompt/pipeline 测试 | 新默认值、禁用路径、旧接口回归 |
| `docs/script-factual-review-validation.md`（新） | 自动检查结果、四项目人工效果与成本记录 |

## Task 1: 建立证据输入与配置契约

**Files:** Create `src/tenmin/script/factual_evidence.py`, `tests/test_factual_evidence.py`; Modify `src/tenmin/config.py::LLMConfig`, `src/tenmin/script/single.py::build_user_prompt`, `src/tenmin/script/prompts/single_episode.md`, `tests/test_config.py`, `tests/test_config_slices.py`, `tests/test_prompt.py`.

**Interfaces:**

```python
# factual_evidence.py（Pydantic 模型均 extra="forbid"）
class EvidenceLine(BaseModel):
    evidence_id: int
    idx: int
    start: float
    end: float
    kind: str
    suspect: bool
    text: str
    truncated: bool = False

class EvidenceBundle(BaseModel):
    source: str
    lines: list[EvidenceLine]
    screen_text_truncated: bool = False

def build_evidence(track: DialogueTrack) -> EvidenceBundle: ...
def build_screen_text_block(track: DialogueTrack) -> str: ...
def evidence_digest(bundle: EvidenceBundle) -> str: ...
```

- [ ] **Step 1: 写失败用例，锁住重复 idx 下的独立证据位置和筛选规则。** 下列用例放入新测试文件；同时参数化覆盖 source=srt/ocr/asr、suspect、中文金额/币种、日期和上限。

```python
from tenmin.models import DialogueLine, DialogueTrack
from tenmin.script.factual_evidence import build_evidence

def test_positions_survive_duplicate_idx_and_filtered_rows():
    def line(idx, text, kind):
        return DialogueLine(idx=idx, start=1, end=2, text=text, raw=text, kind=kind)
    track = DialogueTrack(episode=1, duration=100, lines=[
        line(7, "当时还在读国中", "dialogue"),
        line(7, "大学三年级 20岁", "screen_text"),
        line(8, "制作委员会", "credits"),
        line(9, "现在已经过去五年", "monologue"),
    ])
    evidence = build_evidence(track)
    assert [row.evidence_id for row in evidence.lines] == [1, 2, 4]
    assert [row.idx for row in evidence.lines] == [7, 7, 9]
```

- [ ] **Step 2: 运行红灯。** `uv run pytest tests/test_factual_evidence.py -q`，预期尚无模块导致收集失败。
- [ ] **Step 3: 实现证据选择和配置。** 先 enumerate 再筛选；保留全部非空 SPEECH_KINDS，screen_text 仅按确定性 regex 选择。选用 `SCREEN_LINE_MAX_CHARS = 240`、`SCREEN_TOTAL_MAX_CHARS = 4000`，仅对 screen_text 截断，speech 不截断；计数包含输入正文字符，达到总上限后明示剩余已省略。规则覆盖 `15岁/15歳/15才`、`国中三年级/大学三年级/高校3年生`、`2026年11月3日/2026-11-03`、`30万日元/81万円/4780万日圆/100美元/￥100/$100`；单独数字和普通姓名不入选。摘要使用 sort_keys 的 JSON UTF-8 SHA-256。配置代码为：

```python
factual_review_enabled: bool = True
factual_repair_rounds: int = Field(default=1, ge=0, le=1)
```

- [ ] **Step 4: 接入共享画面文字。** `build_user_prompt` 新增模板参数 `screen_text_block=build_screen_text_block(track)`，模板放在对白轨附近、本集素材范围内；空块为 `""` 且分隔符由块自身提供，不能改变无 screen_text 时其他材料的字节。首稿/返工均经过该函数。将 `_EXAMPLE_SECTION` 的“同一部番第2集”改成“另一部作品的单集示例，只参考结构与格式”。审稿后续直接消费同一个 `build_evidence`，不另写筛选规则。
- [ ] **Step 5: 补齐并运行绿灯。** 配置断言默认 True/1、0可用、-1/2失败；配置切片变动只影响该字段实际挂载的阶段（按现有整个 llm 切片处理，不扩大范围）。模板严格参数校验与 few-shot 摘除前缀测试继续通过。运行 `uv run pytest tests/test_factual_evidence.py tests/test_config.py tests/test_config_slices.py tests/test_prompt.py -q`。
- [ ] **Step 6: 审查任务 diff。** 仅含本任务文件；无屏幕文字的 prompt 比较除明确批准的范例措辞外保持既有顺序。

## Task 2: 定义审稿问题、验证证据与局部替换

**Files:** Create `src/tenmin/script/factual_models.py`, `src/tenmin/script/factual_review.py`, `tests/test_factual_review.py`.

**Consumes:** Task 1 的 `EvidenceBundle`，现有 Script/LLMBeat/DialogueTrack/SignalReport。

**Produces:** 以下函数及模型供后续调用；所有模型 `extra="forbid"`，字段使用 Gemini 可接受的 schema 子集，不向模型暴露程序回填的引文。

```python
class ReviewIssue(BaseModel):
    beat_id: str
    excerpt: str
    field: Literal["narration", "visual"]
    clip_index: int | None = None  # visual 时为 1-based，其余必须 None
    issue_type: Literal["event", "identity", "time_layer", "speculation",
                        "evidence_mismatch", "meta_leak"]
    severity: Literal["major", "minor"]
    verdict: Literal["contradicted", "unsupported", "needs_visual_check"]
    reason: str
    evidence_ids: list[int] = Field(default_factory=list)
    suggestion: str

class ReviewResponse(BaseModel):
    issues: list[ReviewIssue] = Field(default_factory=list)

class BeatPatch(BaseModel):
    beats: list[LLMBeat] = Field(default_factory=list)

class VerifiedIssue(ReviewIssue):
    evidence: list[EvidenceLine]

class ReviewContractError(ValueError):
    pass

def verify_review(response: ReviewResponse, script: Script,
                  evidence: EvidenceBundle) -> list[VerifiedIssue]: ...
def apply_patch(script: Script, patch: BeatPatch,
                issues: list[VerifiedIssue]) -> Script: ...
def choose_candidate(before: list[VerifiedIssue], after: list[VerifiedIssue]
                     ) -> tuple[bool, str]: ...
```

- [ ] **Step 1: 写失败用例。** 新测试文件内建 `script` fixture：show=`测试`、mode=`single_episode`、episodes=[1]、target_seconds=240，5个 Beat，role依次 hook/act/act/climax/outro；每个旁白=`测试旁白`*20，clip为episode1/start=10+40*i/end=40+40*i/visual=`人物交谈`；audio用默认。以 `script.beats[0]` 生成单节点替换 LLMBeat，不从私有函数获得预期结果。核心断言：

```python
before = script.model_dump_json()
result = apply_patch(script, BeatPatch(beats=[replacement]), verified_issues)
assert script.model_dump_json() == before
assert [b.id for b in result.beats] == [b.id for b in script.beats]
assert result.beats[0].narration == replacement.narration
assert result.beats[1:] == script.beats[1:]
```

再参数化未知beat、错原文、visual索引0/越界、重复/不存在 evidence_id、contradicted无证据、重复patch、改未授权节点、仅visual待查节点被修改，均抛 ReviewContractError。
- [ ] **Step 2: 运行红灯。** `uv run pytest tests/test_factual_review.py -q`，预期导入或缺函数失败。
- [ ] **Step 3: 实现契约验证。** excerpt 去首尾空白后必须非空且在指定字段逐字出现；不模糊归位。contradicted必须有有效证据，unsupported允许空证据（缺乏依据不能伪造证据），needs_visual_check同样允许空。去重问题按 `(beat_id, field, clip_index, excerpt, issue_type, verdict)`，重复问题拒绝；证据只从 bundle 回填。所有不合约情况使本轮失败，不能丢掉坏问题后把空列表标 clean。
- [ ] **Step 4: 实现深拷贝 patch。** 授权集合只取 contradicted/unsupported 节点；拒空替换（有请求修复但无修改）、重复/越权ID。显式把 LLMBeat 的扁平音频字段转成内部 AudioDirection，沿用 `single.to_script` 的映射规则，但不从 factual_review 反向 import single 形成循环；可在本模块以 LLMBeat.model_dump 与 AudioDirection.model_fields 完成映射。仅替换目标节点，保留其他节点和顶层字段；不要搬 LLM 未提供的旧估算字段，下一任务统一重算。
- [ ] **Step 5: 实现保守择优与测试。** 比较可修复问题；needs_visual_check计入未解决报告但不靠删掉此类项赢得选择。major的新问题以 `(beat_id, field, clip_index, excerpt规范空白, issue_type, sorted(evidence_ids))` 匹配；仅reason/suggestion重写不算新增，相同问题严重度升级为major算新增。无法匹配的major保守视为新增拒绝。对无新增major候选，比较 `(major数, major中contradicted数, minor可修复问题数)`，严格字典序下降才接受。测试改善/相等/恶化、减少旧major但新增另一major、模型仅改理由、visual待查数变化。
- [ ] **Step 6: 运行绿灯与审查。** `uv run pytest tests/test_factual_evidence.py tests/test_factual_review.py -q`；确认没有文件 IO 或宽泛 except Exception。

## Task 3: 有界审稿、修复、复核及成本记录

**Files:** Modify `src/tenmin/script/factual_models.py`, `src/tenmin/script/factual_review.py`, `src/tenmin/script/usage.py`, `tests/test_factual_review.py`; Create 两份 factual prompt。

**Consumes:** Task 2 的验证、patch 和选择函数；现有 validate_script、apply_estimates、track_call。

**Produces:**

```python
class ReviewRun(BaseModel):
    schema_version: int = 1
    episode: int
    status: Literal["clean", "issues_remaining", "review_failed", "disabled"]
    provider: str
    model: str
    input_sha256: str
    before: Script
    candidate: Script | None = None
    final: Script
    initial_issues: list[VerifiedIssue] = Field(default_factory=list)
    candidate_issues: list[VerifiedIssue] = Field(default_factory=list)
    final_issues: list[VerifiedIssue] = Field(default_factory=list)
    repair_attempted: bool = False
    recheck_completed: bool = False
    candidate_accepted: bool = False
    selection_reason: str
    errors: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    candidate_warnings: list[str] = Field(default_factory=list)

async def review_and_repair(
    cfg: ProjectConfig, track: DialogueTrack, report: SignalReport,
    provider: LLMProvider, script: Script, *,
    glossary: Mapping[str, str],
    stage_warnings: list[str], usage: list[UsageRecord] | None = None,
    on_step: Callable[[str], None] | None = None,
) -> ReviewRun: ...
```

- [ ] **Step 1: 写调用链失败用例。** 使用 FakeProvider，输入/输出均真实Pydantic schema，不改共享假provider“偷偷返回clean”。无问题：responses仅 `[ReviewResponse(issues=[])]`，断言len(calls)==1且run.final等于入稿；有问题：responses `[bad_review, BeatPatch(beats=[replacement]), clean_review]`，断言三次schema顺序为 ReviewResponse/BeatPatch/ReviewResponse，最终其他节点原样。轨道与SignalReport由本文件fixture构造，duration=300、空OP/ED，避免依赖其他番fixture。
- [ ] **Step 2: 运行红灯。** `uv run pytest tests/test_factual_review.py -q`。
- [ ] **Step 3: 编写 prompt 与调用主线。** 审稿输入完整 speech/筛选screen_text、source/suspect/截断说明、术语表、完整当前稿和该稿结构警告；复核输入候选全文与前次问题，仍查整稿。修复输入同一证据bundle、原稿和VerifiedIssue，要求只输出授权 LLMBeat。prompt明确只依赖给定素材，普通口语夸张不等于事实错误；区分无依据与需看片。输入摘要使用证据bundle、有效glossary、审稿前稿的规范JSON，不仅hash对白。调用模式：

```python
response = await track_call(
    usage, provider, cfg.llm, "factual_review",
    provider.complete(system, user, ReviewResponse),
)
```

三轮分别用 factual_review/factual_repair/factual_recheck。只需把字符串加入 RoundKind，不改track_call内部await/last_usage顺序。disabled直接深拷贝并返回status=disabled、0调用；repair_rounds=0或全是待看片项只审一次。
- [ ] **Step 4: 修复候选结构与复核。** apply_patch后 `validate_script(candidate, {episode: track}, {episode: report}, cfg=cfg.validate_script, rate=cfg.render.rate)`，再apply_estimates；若validate自动更改未授权节点的创作字段（narration、clips、audio、label、role），视为候选越权拒绝，避免“局部修复”顺带改变其他节点；程序重算的估算和is_silent_highlight不属于创作修改。保留校验前候选现场（若校验失败）供报告诊断；成功时candidate保存实际提交复核的版本。复核通过契约验证后调用choose_candidate；被拒绝则run.final和warnings回到原稿，候选warning仅存candidate_warnings历史。
- [ ] **Step 5: 补失败矩阵并实现窄降级。** 审稿、修复、复核分别抛LLMError/ReviewContractError，均保留原稿、status=review_failed并写明完成阶段；修复ScriptValidationError同理。用本地 RaisesProvider 子类 `raise self.error` 验证 RuntimeError、asyncio.CancelledError、KeyboardInterrupt传播（KeyboardInterrupt宜同步辅助测试，避免pytest事件循环被打断）。严禁捕获整个ValueError或Exception；必要的Pydantic验证错误仅在审稿契约入口包装。失败调用usage.ok=False；返回后才发现契约错误的调用usage.ok=True，报告记失败。错误摘要仅使用异常类型和受控原因，不落请求头/密钥/完整provider响应体。
- [ ] **Step 6: 运行绿灯与审查。** `uv run pytest tests/test_factual_review.py tests/test_llm.py -q`；测试至少覆盖无问题1次、有问题3次、修复失败2次、只审1次、disabled0次、复核更差回退、未知异常传播、每次调用用量记录正确。

## Task 4: 接入生成器并保持既有生成回归

**Files:** Modify `src/tenmin/script/single.py::generate_script`, `tests/test_single.py`, `tests/test_pipeline.py`, `tests/fakes.py`（仅在需要显式schema分派时），新增测试放 `tests/test_factual_review.py`。

**Consumes:** `review_and_repair`、`ReviewRun`。

**Produces:** 原返回接口不变，增加可选keyword参数：

```python
review_runs: list[ReviewRun] | None = None
```

- [ ] **Step 1: 写接入失败用例。** 新建启用审稿的fixture，设置budget_rewrite_rounds=0、target_seconds接近假稿估算；预置draft/审稿/patch/复核，断言最终返回事实修复稿、sink恰好一份、返回warnings对应采用版本。另一用例先超预算返工再审稿，断言schema顺序 LLMScript/LLMScript/ReviewResponse，不在事实修复之后继续budget调用。
- [ ] **Step 2: 运行红灯。** `uv run pytest tests/test_single.py tests/test_factual_review.py -q`。
- [ ] **Step 3: 插入唯一接入点。** 放在预算循环结束后、warnings.extend(stage_warnings)之前，调用后取run.final/run.warnings并append到sink；即便没有sink也照常审稿。传有效glossary（参数为None才回退cfg.glossary，空映射不能被覆盖）。最终needs_rewrite检查使用事实修复后的稿子。历史重试过程信息留在warnings，但审稿输入只用当前stage_warnings。
- [ ] **Step 4: 处理进度和旧测试。** 原draft进度上限加启用审稿的最多1或3轮，审稿轮使用同一单调计数；使用Task 3接口的on_step，每次实际调用前回调“事实审稿/事实修复/事实复核”，由single的闭包更新reporter.substep。旧首稿/预算/provider回归fixture明确设置factual_review_enabled=False；新测试显式验证默认开启。EpisodeAwareProvider若用于新集成测试，responder按传入schema显式区分；不要让所有旧调用隐式变clean。
- [ ] **Step 5: 加并发隔离用例。** asyncio.gather生成两集，每集独立sink/usage列表，schema感知假provider按prompt集号返回两集不同issue，断言未串稿/串报告，last_usage读取仍由原track_call负责。
- [ ] **Step 6: 运行绿灯与审查。** `uv run pytest tests/test_single.py tests/test_factual_review.py tests/test_prompt.py tests/test_pipeline.py -q`。检查返回tuple长度不变，原结构失败仍抛，disabled旧调用次数不变。

## Task 5: 发布报告、草稿与继续交付集成

**Files:** Modify `src/tenmin/pipeline.py::_ARTIFACTS`, `Paths`, `run_script`, `tests/test_pipeline.py::FROZEN_LAYOUT`; Create `tests/test_pipeline_factual_review.py`。

**Consumes:** 每集 `list[ReviewRun]`，现有 `_write_json` 原子写入函数。

**Produces:**

```python
# _ARTIFACTS 新增：
"script_review": ("03_script", ".review.json"),
"script_review_drafts": ("03_script", ".review-drafts.json"),

# Paths 新增相应显式方法，均接收 episode: int -> Path。
```

- [ ] **Step 1: 写落盘失败用例。** 在tmp_path建真实对话/信号JSON，调用run_script，打开script/review/review-drafts。报告script_sha256必须等于 `hashlib.sha256(paths.script(1).read_bytes()).hexdigest()`；drafts的final反序列化后等于script，before不同于已接受candidate。初稿若失败不生成假clean；usage依旧写。
- [ ] **Step 2: 运行红灯。** `uv run pytest tests/test_pipeline_factual_review.py -q`。
- [ ] **Step 3: 实现发布和序列化。** `run_script`创建本地review_runs并传入generate_script。写script时只序列化一次，摘要覆盖正式文件的确切UTF-8字节（包括现有写入函数所添加的末尾换行）。report不含整份草稿，将ReviewRun的before/candidate/final拆到drafts，其他字段及input_sha256写report；两文件都带schema_version/episode/input_sha256/script_sha256/provider/model。先script，随后drafts，最后report；每个都走既有atomic函数，不声称跨文件事务原子性。写入失败直接抛，旧report凭摘要失配不得认为有效。
- [ ] **Step 4: 实现关联检查与警告。** 在pipeline增加私有 `_load_matching_script_review(paths: Paths, episode: int) -> dict | None`：仅普通文件、合法schema_version/episode/status、script_sha256与当前script字节一致才返回；报告损坏/缺失/不符返回None，不调用LLM。run_script发布后使用此函数确认关联并生成含报告路径的major/未完成警告；disabled每次真实重跑覆盖旧report并写当前drafts。若sink意外不是恰好一份，抛RuntimeError暴露接线错误，不能伪造结果。不要修改script新鲜度输入/输出集合。
- [ ] **Step 5: 写继续交付/缓存/磁盘故障测试。** 使用run_pipeline、假provider与monkeypatch后续stage spy，记录issues_remaining和review_failed时docgen/voice/render仍执行；spy明确接收现有函数签名。第二次缓存运行缺/坏report仍不调用模型；生成器monkeypatch若只是为测试别的阶段，明确填disabled ReviewRun而非生产接线放宽。测试旧clean被disabled覆盖、修改script后report失效、写report OSError传播、两集结果分离。FROZEN_LAYOUT只添加两路径，旧条目不变。
- [ ] **Step 6: 运行绿灯与审查。** `uv run pytest tests/test_pipeline_factual_review.py tests/test_pipeline.py tests/test_config_wiring.py tests/test_config_slices.py -q`；确认warning写入最终warnings.json，CLI原通道可显示，不另加阻塞/确认逻辑。

## Task 6: 全分支检查与四项目效果验收记录

**Files:** Create `docs/script-factual-review-validation.md`; 修正前五任务范围内实际发现的问题。

- [ ] **Step 1: 运行全量自动检查。** `uv run pytest tests/ -q`，再 `rtk proxy uv run ruff check src/tenmin tests`。保存实际passed/skipped/failure摘要；若环境有真实API key，先检查llm测试门避免在自动验证中误发真实调用，可用 `uv run pytest tests/ -q -m 'not llm'` 跑纯自动套，并在记录中明确排除。不运行ruff format。
- [ ] **Step 2: 明确确认MiniMax回归。** 从test_llm输出或单独 `uv run pytest tests/test_llm.py -q -k minimax` 确认现有测试均通过；若全量已明确验证无需重复。新增schema也用已有provider schema兼容测试路径检查，不能修改provider行为来迁就本功能。
- [ ] **Step 3: 先建可回溯人工验收记录。** 文档为四行表，列：项目/集号、原错误原文、输入摘要、候选采纳/回退、最终错误是否消除、误报、额外tokens/耗时、继续交付策略。记录原始已生成script/对白/usage摘要与原文片段，复制到临时验收目录后再做force，不能先覆盖唯一旧稿再找对照。
- [ ] **Step 4: 用真实API检验已批准的四例。** 在明确执行真实验收的阶段，逐集运行以下命令；只包含script阶段避免额外TTS/render成本。保留控制台日志和三种调用usage，不拿新首稿恰好不犯错等价为“已验证能查出旧错误”。对旧稿审稿能力用review_and_repair直接输入备份旧script、同份track/report和项目配置，在临时验收脚本中调用而非引入新生产CLI。

```bash
uv run tenmin run niya --episode 4 --only script --force
uv run tenmin run kusuriya3 --episode 4 --only script --force
uv run tenmin run fx --episode 1 --only script --force
uv run tenmin run seitokai --episode 1 --only script --force
```

人工逐条核对：niya照片/真假千金/抱错身份；kusuriya3皇后处死/供词审讯；fx国中回忆/大学现时；seitokai性别/元话语。每例另抽两个原本正常节点检查误报。未运行的项明确写“未运行”和原因，不填通过。
- [ ] **Step 5: 全分支代码审查。** 对照spec检查窄异常捕获、ID两套口径、未授权节点不变、候选新major拒绝、未复核不采纳、摘要字节一致、诊断不触发付费调用、共享provider用量时序。按仓库约定独立审查代理审阅整个分支diff；修复发现后仅重跑相关测试，最后确认状态。
- [ ] **Step 6: 交付结果。** 汇总自动结果、真实验收结果与未决问题，给出 `.review.json` / `.review-drafts.json` 路径和两配置字段用法。若执行环境不具备API，报告为“实现及自动测试完成，真实效果未验证”，不得声称检测准确率或人工核准。

## 计划自审映射

| 设计要求 | 任务 |
| --- | --- |
| 配置默认开启、0–1轮、切片 | 1、4、5 |
| 证据位置身份、screen_text筛选/截断、source/suspect | 1、2、3 |
| 无依据/矛盾/需看片、引用回填、glossary限制 | 2、3 |
| 仅授权节点patch、深拷贝、结构体检 | 2、3 |
| 整体复核、新major拒绝、多维严格择优 | 2、3 |
| 原生成返回接口、prompt前缀、修复后不再budget | 1、4 |
| 1/3次预算、usage、并发独立sink | 3、4 |
| 报告/草稿、SHA、disabled/失败状态、原子写 | 5 |
| 继续制作、未知异常/取消传播、缓存不额外调用 | 3、5 |
| MiniMax不变、四项目人工误报与成本检查 | 6 |
