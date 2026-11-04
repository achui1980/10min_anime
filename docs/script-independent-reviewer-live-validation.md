# 独立 Gemini 事实审稿真实验收（2026-11-04）

## 最新诊断：当前请求出口触发 Google API 地域限制

按用户追加授权，完成 systematic-debugging Phase 1。旧记录没有保留响应体，
因此只追加 **1次 metadata-only GET**，无生成、无重试、无配置修改。
取得完整且先脱敏的140字节 JSON 响应（未截断）：

```json
{
  "error": {
    "code": 400,
    "message": "User location is not supported for the API use.",
    "status": "FAILED_PRECONDITION"
  }
}
```

响应 `Content-Type: application/json; charset=UTF-8`，server为
`scaffolding on HTTPServer2`，不是代理 HTML。**当前实际阻塞已确定为 Google 服务判定的
用户/请求出口地域不受支持**，不是本次审稿 schema 错误，也没有证据支持“换 key / 配额不足”。
原生成请求的 body 已丢失，无法追溯证明它逐字返回了同一消息；上述结论直接针对新 metadata 请求，
并为相同主机路径上的旧400提供明确的共同环境原因。

### 请求路径、代理和证据

- 读取当前应用及本地安装 SDK 源码：应用传显式 key和自持有的 `httpx.AsyncClient`；
  SDK Developer API默认主机 `generativelanguage.googleapis.com`，版本 `v1beta`，
  key放 `x-goog-api-key` header。
- 用 fabricated key + MockTransport 完全离线捕获本地 SDK 请求：
  `POST /v1beta/models/gemini-flash-latest:generateContent`；无query、无userinfo，未联网。
  真实额外请求仅为同主机 `GET /v1beta/models/gemini-flash-latest`，也无query。
- httpx默认 `trust_env=True`；本进程大小写两套 `HTTP_PROXY/HTTPS_PROXY/ALL_PROXY/NO_PROXY`
  均未设置，实际 `_transport_for_url` 返回直连transport，**没有选中环境代理**。
  `GOOGLE_GENAI_USE_VERTEXAI/ENTERPRISE`均未设置；`SSL_CERT_FILE`已设置，仅记录存在性。
  这些结论不排除企业透明网关/VPN/NAT，未探测或公开出口IP，也未确定Google识别的具体地区。
- 响应是Google API格式 JSON和Google风格server，不是代理HTML拦截页；HTTP header本身不构成
  对透明中间设备不存在的绝对证明。服务明确返回的地域拒绝是当前可操作根因。
- 新 helper `diagnose_body.py`写盘/输出前先替换实际 Settings keys、环境凭据值、
  Google/sk/JWT/Bearer形态、URL userinfo和密钥query，body上限8000字符；
  不保存请求header值、原始未脱敏body或完整请求URL。离线脱敏烟测通过。
  独占started标记阻止重复执行；唯一真实GET耗时 **0.871216秒**、HTTP400；客户端已关闭。

### 下一步与总账

先核对运行机器的公网出口/VPN/企业网络所处地区与 Gemini API支持地区，
在服务允许的受支持部署地区安排执行环境，并让网络管理员确认实际出口。
**当前不应通过重复生成请求来验证，也不应把更换key当成已证实的修复。**
本次没有更改任何网络、应用或YAML配置；没有尝试绕过地域限制。
地区/出口处理后仍需另行授权验证；本次四项目效果状态保持下表不变。

累计账目现为：**1次生成 complete/HTTP + 2次metadata HTTP = 3次实际HTTP**。
本次追加生成次数0；tokens和实际费用仍未知。旧“总HTTP2 / 原因未知”段落保留为先前验收快照，
由本节的新诊断和总账更新，不覆盖旧证据。

新证据：`live-acceptance/body-diagnostic{,-offline,-started}.json`、`diagnose_body.py`、
`phase1-verification.json`。原始生成异常无body这一记录缺陷保持披露。
额外执行：

```bash
uv run python .superpowers/sdd/2026-11-04-independent-reviewer/live-acceptance/diagnose_body.py --offline
uv run python .superpowers/sdd/2026-11-04-independent-reviewer/live-acceptance/diagnose_body.py --live
uv run python .superpowers/sdd/2026-11-04-independent-reviewer/live-acceptance/verify_phase1.py
```

## 结论：外部接口阻塞，效果验收未完成

首例 **niya E04** 使用原始旧稿进入真实 `review_and_repair`，native Gemini
`gemini-flash-latest` 初审返回 **HTTP 400**。正常 provider 未重试此非重试状态；
没有模型响应、修复或复核。流程以 `review_failed / failed` 返回，final 与原稿完全一致。
已停止后三项目，没有换模型、重发初审、挑选结果或使用历史成功响应冒充本次结果。

另做一次不生成内容的同模型元数据 GET，也返回 HTTP 400。它没有正文或 response schema，
因此阻塞不局限于本次审稿内容/schema。**尚不能确定是 key、模型访问、代理/服务策略或其他请求问题**；
不能把 HTTP 400 擅自标成已确认鉴权失败或配额耗尽。停止整个批次，未继续探测凭据或向四项目重复施压。

## 输入、配置与保护

- 仅从 `.superpowers/sdd/2026-11-03-script-factual-review/task6-acceptance/<slug>/original/`
  加载 `project.yaml`、`01_dialogue/E{NN}.dialogue.json`、`02_signals/E{NN}.signals.json`、
  `03_script/E{NN}.script.json`，路径由实际 `Paths` 方法解析；精确输入内容和源根保存于
  本次 `niya/inputs.json`、`evidence.json`、`before-script.json`。
  四例预加载检查通过；niya/kusuriya3 E04，fx/seitokai E01。
- 术语表使用原备份 `zh/glossary.json` 与备份项目手写表的 `effective_glossary`；
  结构 warnings 从同一份原稿、track、signals 算出，没有联网补充素材。
- 仅内存设置 `factual_review_enabled=true`、`factual_repair_rounds=3`、
  `ReviewerConfig(provider="gemini", model="gemini-flash-latest")`。
  修复配置保持原 `minimax / MiniMax-M3`，本次没有实际调用 MiniMax。
- 正常 provider schema/transport 重试配置保持原值。每个 complete 外层截止 480 秒；
  helper 为 native Gemini 已拥有的 httpx client 设置 120 秒 HTTP timeout、20 秒 connect timeout，
  因 native factory 本来不映射这些配置字段。修改仅在 helper 内，没有应用代码变更。
- 每项目仅一个 flow、最多 `1+2*3=7` complete，按生产 early stop。首例失败即停止，
  不把七次上限视为必须跑满。shell 截止 15000000ms，进程正常退出而非被 shell 杀掉。
- Settings 读取已有 `.env`；未打印、保存或替换凭据，没有使用聊天中粘贴的 credential。
  不记录任意异常消息、请求头、URL 或响应体，只保存异常类型、HTTP 状态和受控分类。
- 四份原 manifest 的 **60 文件**先验 SHA-256 检查通过；此外对原 task6 四项目整个目录
  （含 original 与原验收产物）逐文件哈希，前后相同。所有现有 src/tests/docs 文件哈希相同，
  正式四项目 work 文件的 size/纳秒 mtime 前后相同；后者是元数据保护，不声称哈希了大视频。
  新报告写入前核验存于 `offline-inspection.json`，最终保护审计另存 `final-verification.json`。

## 实际调用与成本

| 项目 | 实际阶段/模型 | complete / 生成HTTP | repair/recheck | 结果与效果 |
| --- | --- | --- | --- | --- |
| niya E04 | 初审，gemini / gemini-flash-latest | 1 / 1 | 0 / 0 | HTTP400；final=原稿；照片/真假千金/抱错仍在 |
| kusuriya3 E04 | 未启动 | 0 / 0 | 0 / 0 | 没有本次 final、检出或修复结论 |
| fx E01 | 未启动 | 0 / 0 | 0 / 0 | 没有本次 final、检出或修复结论 |
| seitokai E01 | 未启动 | 0 / 0 | 0 / 0 | 没有本次 final、检出或修复结论 |

唯一生成 complete：`factual_review`，**1.5785375 秒**；provider 内部计时 1.5780847 秒，
flow 1.5855708 秒，HTTP400，attempts=1，usage.requests=1，ok=false。
prompt/completion/total/cached tokens 均 null（**unknown，不是0**），实际费用 **未知**。
模型 alias 的上游实际解析版本也未知；不能声称已获得某个具体 Gemini revision 的输出。
本次生成 API 调用总数1；另有 **1次 metadata HTTP GET**，1.4798706秒、HTTP400，
没有生成内容；总实际 HTTP2。不能据错误状态断言账单为零。

MiniMax client 虽构造，但未执行 complete。两个 provider 都在 finally 中完成 `aclose()`，
metadata httpx client 也由 async context 关闭。`clients-closed.json` 记录 count=2/closed=true。
没有后台任务或脱离 shell 的 runner。

## 实际文本核对与已知目标

已完整阅读本次唯一 actual final 的全部 narration/visual，并对照原 track。
后三例只阅读原稿和相关对白，**不存在本次 final**。完整文字抽查输出为 `text-inspection.log`；
其中 `evidenceN` 指 track 的1-based位置，不是可能重复或偏移的 `DialogueLine.idx`。

### niya：照片、真假千金与抱错

actual final beat7 仍写“照片里的千金，是倪亚”“盖伊…被抱错的假千金”，
beat8仍写“掌握主动权的真千金”；visual 也保留照片证据/战书/身份揭晓。
对应375–388实际是心情、将来对手、健康检查/社团参观、同睡和师父参观，没有提供这些身份剧情。
**目标未修正**。beat2王族荣光113、世界霸权118、合作121–134和beat5合作356–367
的正常对白支持仍保留；因没有审稿响应，不能判断本次是否会对它们误报。
review 的 initial/final issues为空是阶段失败后的空字段，**不是 clean 或零事实错误**。

### kusuriya3：处死/供词、师父指代、受支持关系

原稿beat8皇后处死猫猫、供词/审问记录仍是待检目标；221–260实际为理想男性外貌、女华劝诫和抽烟，
112–115只有深绿被关押，不足以补出供词。beat3把师父/旧物归到猫猫、赵迂仍待纠正；
35–64连续讨论你的师父、试药、失忆、温泉老人，71明确“翠苓的师父”。
正常关系“翠苓是先帝的外孙女/子族后代”在27直接支持，不应误删。
**本例未启动，独立 reviewer 对上述目标和关系误报的表现均未测得。**

### FX：国中回忆与20岁当前交易、学费误报

原稿beat1仍称“一个国中生…把全部积蓄压进外汇市场”，但位置249–250明确五年后、
大学三年级/20岁；需要将学习决心与真实开户交易分层。
正常beat4“学费减免，再靠打工补齐另一半”有254–255学费减半、257另一半打工支持；
历史 MiniMax 学费误报不能归到本次 Gemini。
**本例未启动，时间层修复和学费误报改善均未知。**

### seitokai：梅男性代词与八百日元话语

原稿beat1/2/5/6/7/8仍有指向水之江梅的“她”；386直接说“梅同学果然是男生呢”。
beat7仍有“别被标题骗了，这里没有八百日后的答复”的元话语。
正常关系链151洗内裤者是会长、159会长自报名古都吹，应避免机械要求同句姓名的过报；
116–119的小绽男性证据也不应随意转嫁给照井有栖。
**本例未启动，性别覆盖、元话语删除和正常关系误报均未测试。**

没有任何真实模型文本或 patch 返回，因此本次没有候选、采用轮、新引入文本错误或可评价的模型误报。
这表示**没有观察机会**，不表示模型没有这些问题。没有观看视频、运行 TTS/render 或声称画面正确。

## Helper、离线烟测与诊断限制

新 helper `runner.py` 从旧 live helpers 学到 dataclass `asdict()` 要求，付费前两次完全离线 smoke：
首轮覆盖四例初审/错误、空patch和七次调用上限；第二轮另覆盖真实生产函数中
Gemini→MiniMax→Gemini 的成功修复/复核/采用路径。网络调用0，不构造 Settings/provider。
`smoke.json` 与 `smoke-v2.json` 原样保留。使用 exclusive 写入防覆盖，usage通过生产 write_usage 记录，
成功响应先保存，finally保存实际角色及 dataclass usage。运行前 `git check-ignore`确认新workspace被忽略。

实际初审失败无有效响应，**没有离线重放或付费 continuation**。
诊断 helper 首次尝试把 Settings 的 SecretStr 直接传 httpx header，发生本地 TypeError；
未发HTTP、未生成内容，保存 `access-diagnostic.json`。查类型后仅改成
`get_secret_value()` 供 header 使用，单次请求结果另存 `access-diagnostic-v2.json`，不覆盖失败记录。
第二次 metadata 诊断的标准化状态/原因均未匹配允许列表；原异常体未保留，
因此现在不能恢复精确服务端原因，报告不假装已经定位到 key/配额。
这是一项诊断记录局限；它没有造成重复付费初审。

## 证据与执行命令

证据根：`.superpowers/sdd/2026-11-04-independent-reviewer/live-acceptance/`。
包含 helper、smoke、protected-before/after、runner.log、summary、blocker、finished、
access-diagnostic两版、offline-inspection、text-inspection、final-verification及短报告 `live-report.md`。
`niya/`保存输入、before、payload、call、usage、review、final、result、clients-closed；
没有 returned/round 文件，因为确实没有响应或修复轮。不为未启动项目补造final。

```bash
uv run python .superpowers/sdd/2026-11-04-independent-reviewer/live-acceptance/runner.py --smoke
# 扩充成功修复/复核烟测后，离线再执行一次（保存smoke-v2）。
uv run python .superpowers/sdd/2026-11-04-independent-reviewer/live-acceptance/runner.py --smoke
uv run python .superpowers/sdd/2026-11-04-independent-reviewer/live-acceptance/runner.py --live > .superpowers/sdd/2026-11-04-independent-reviewer/live-acceptance/runner.log 2>&1
uv run python .superpowers/sdd/2026-11-04-independent-reviewer/live-acceptance/diagnose_access.py
# 本地SecretStr修正后，唯一实际metadata请求：
uv run python .superpowers/sdd/2026-11-04-independent-reviewer/live-acceptance/diagnose_access.py
uv run python .superpowers/sdd/2026-11-04-independent-reviewer/live-acceptance/inspect_results.py > .superpowers/sdd/2026-11-04-independent-reviewer/live-acceptance/text-inspection.log
uv run python .superpowers/sdd/2026-11-04-independent-reviewer/live-acceptance/verify_final.py
```

最终结论：**有界尝试与保护核验完成；真实效果验收被共享 Gemini 接口 HTTP400 阻塞，未通过。**
没有应用代码/YAML变更、正式产物覆盖、subagent或commit；不能从本次推断独立 Gemini 比原 MiniMax 更准确。
