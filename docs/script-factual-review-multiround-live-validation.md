# 多轮事实审稿真实验收（2026-11-04）

## 最新结论：有效初审无新增计费重放后的真实 continuation

**niya、FX 的剩余 review/repair 循环已完成；没有重新付费初审。**
niya第1轮采用、第2轮拒绝后停止；FX第1轮候选被拒绝后停止。
kusuriya3、seitokai的无效初审没有重放或重跑。详细逐轮证据见本文末尾“Continuation”节。

| 项目 | 最新状态 | 修复轮/采用轮 | 实际目标结果 | 累计付费complete/HTTP（含原初审） |
| --- | --- | --- | --- | --- |
| niya E04 | issues_remaining / no_improvement | 2 / 1 | 删除真假千金/抱错断言；仍残留照片待确认及身份/时间推断，非完整通过 | 5 / 6 |
| fx E01 | issues_remaining / no_improvement | 1 / 0 | 候选已改20岁五年后交易，但被新增major否决；final保留旧国中错误 | 3 / 3 |
| kusuriya3 E04 | 原helper失败；初审unknown_beat | 未进入 / 0 | 无有效初审可恢复，原结果保留 | 1 / 2 |
| seitokai E01 | 初审review_failed / excerpt_mismatch | 0 / 0 | 性别和元话语仍在，原结果保留 | 1 / 1 |

新增 **6次付费complete/7 HTTP、159.438s**；全部四例累计 **10次付费complete/12 HTTP、310.440s flow时间**。
2次cached replay只占逻辑complete位置，不增加paidcomplete或HTTP；旧初审已付费各计一次，未把旧wrapper失败当付费0。
tokens仍全部null、费用未知。没有修改正式work，没有悬挂进程。

以下原始运行部分保留为**continuation前的历史快照**，其中“未进入修复/没有final”的niya、FX描述
仅适用于第一次被helper中断时，不是最新结果；原证据文件没有被覆盖。

## 完成状态

**四例一次性付费尝试及证据核对已结束；多轮效果验收未完成、未通过。**
没有任何一例实际进入 repair/recheck，不能回答“多轮是否比单轮修得更好”。
前三例因本次验收 helper 的记录错误中断；第四例是现有审稿流程的初审契约失败。
遵守不重复失败例的限制，未增加调用来补齐或挑选成功结果。

## 输入和边界

- 输入唯一来自 `.superpowers/sdd/2026-11-03-script-factual-review/task6-acceptance/<slug>/original/`。
  niya/kusuriya3 E04；fx/seitokai E01。开始前及结束后，四份 manifest 共60文件 SHA-256 全部一致。
- 使用备份的 ProjectConfig、DialogueTrack、SignalReport、Script；术语表按
  `effective_glossary(备份 zh/glossary.json, 备份 cfg.glossary)` 合成，实际内容独立保存。
  无需读取正式 meta 或访问外部术语服务。
- 内存设置 `factual_review_enabled=true`、`factual_repair_rounds=3`，其余 LLM 配置原样沿用；
  四例均为 `minimax / MiniMax-M3`。既有 `max_attempts=3`、`transport_max_attempts=4` 未增加。
- 每例最多7次 complete，仅一次 flow；没有 pipeline、生成首稿、TTS、render 或正式产物发布。
  备份 cfg.root 虽与正式 root 不同，review 输入均显式由备份文件加载，不依靠它寻找视频。
- 仅新建/编辑本次 workspace helper 和本报告。正式四项目全文件 size/纳秒 mtime 快照前后一致；
  这是元数据一致性验证，未将它描述为正式大视频的逐字节哈希验证。
- Settings 仅供既有 provider 取凭据，未读取打印 `.env` 或 key，未保存请求头。

## 实际结果简表

表内“原始问题”是保存的模型响应，不等于流程正式接受的问题。

| 项目 | 实际停止 | 原始 major/minor | repair / accepted | 目标最终修正 | complete / HTTP | flow耗时 |
| --- | --- | --- | --- | --- | --- | --- |
| niya E04 | helper `AttributeError`，初审返回后中断 | 7 / 8；离线整轮契约通过 | 未进入 / 0 | 未修正；无本次 final | 1 / 1 | 25.637s |
| kusuriya3 E04 | 同一 helper 错误；离线另确认 `unknown_beat` item=16 | 9 / 10；整轮不可用 | 未进入 / 0 | 未修正；无本次 final | 1 / 2 | 31.744s |
| fx E01 | 同一 helper 错误，初审返回后中断 | 3 / 13；离线整轮契约通过 | 未进入 / 0 | 未修正；无本次 final | 1 / 1 | 25.418s |
| seitokai E01 | `review_failed / failed`，`excerpt_mismatch` item=17 | 6 / 13；正式 initial/final issues均为空 | 0 / 0 | 未修正；final逐结构等于before | 1 / 1 | 68.202s |

四例共 **4 complete、5 HTTP，flow耗时合计151.002s，调用耗时合计150.972s**。
后台暂停、诊断、恢复未启动例期间的等待不包含在这个合计里，不将合计当端到端会话墙钟。
所有 prompt/completion/cached tokens 为 null，费用未知。HTTP包含既有provider重试，
kusuriya3的一次complete有2 HTTP；本次未采集HTTP级原始返回，不能断言其内部重试原因。

## 每阶段调用时间与0轮解释

| 项目 | complete阶段 | 调用耗时 | wrapper usage.ok | 实际底层结果 | 后续阶段 |
| --- | --- | --- | --- | --- | --- |
| niya | factual_review | 25.631s | false | schema响应保存成功，随后helper finally抛错 | repair/recheck均未发出 |
| kusuriya3 | factual_review | 31.737s | false | schema响应保存成功，随后同一helper错误 | repair/recheck均未发出 |
| fx | factual_review | 25.414s | false | schema响应保存成功，随后同一helper错误 | repair/recheck均未发出 |
| seitokai | factual_review | 68.190s | true | provider返回schema；verify_review整轮拒绝 | repair/recheck均未发出 |

前三例 `usage.ok=false` 指捕获 wrapper 未正常返回，不是HTTP失败或provider未返回；
`returned-01.json` 是其底层已返回的独立证据。它们没有 ReviewRun，所以 rounds 不存在，
不能伪造成三份“0 rounds、clean”的报告，也没有补造 final。
第四例有完整 ReviewRun，`rounds=[] / accepted_rounds=0 / stop_reason=failed`；
原因是初审契约不合法，不是 audit_only、没有问题、无可修复项或达到3轮上限。
每轮 major/minor/accepted 表为空，因为真实没有修复轮。未用离线回放冒充付费连续流程。

## 验收 helper 事故与保留证据

helper Capture 在 `finally` 保存 `provider.last_usage` 时调用 `model_dump()`；
源码 `LLMUsage` 是 frozen dataclass，该方法不存在。首次响应已保存，但 AttributeError
覆盖正常返回，导致 `review_and_repair` 之外的 runner 捕获错误并停止该例。
这是验收工具错误，不能归因为事实审稿生产实现或MiniMax返回失败。

发现后按 systematic-debugging 读取类型定义，离线运行同样表达式复现 AttributeError；
改为 `dataclasses.asdict()` 后验证 JSON 序列化及 null 保留。仅修改 workspace helper。
后台原进程已加载旧代码，修文件不改变它的在飞对象。
暂停标记未能赶在FX启动前写入；FX已经发出初审，因而也受影响。
seitokai只有 preflight-hold 标记、没有 started/payload，才允许新后台进程继续这一未启动例。
`runner.log`、`runner-resume.log`、两个pid启动标记及preflight-hold保留了这一时间线。
未重跑niya/kusuriya3/fx，未覆盖它们的 started/result/returned/usage。

前三例没有 `call-01.json`：失败正发生在写该文件前的usage序列化。
其时间与请求计数从既有 `track_call` 保存的 usage取回，不伪造缺失文件。
第四例完整保存了 payload、returned、call、review、final-script、usage、elapsed、result。

## 人工文本核对：已知目标

下列是本次执行者逐条对照备份原稿、对白和保存响应；未看片，不是用户人工核准。

### niya：照片、真假千金、盖伊抱错

- 原稿beat7/8明确声称童年照、盖伊是假千金、倪亚真千金及照片公开对决。
  对应对白375–386实为心情、将来对手、健康检查、社团参观和一起睡觉，不能支持抱错剧情。
- 返回中将照片/真假千金/公开身份列为major unsupported，离线 `verify_review` 全15项通过。
  这是检出证据，不是修复证据：未发repair，无候选和final，原目标错误未消除。
- 回复理由仍自行沿用“盖伊要挑战倪亚”等说话者归因，同时质疑证据里没有盖伊身份；
  自身解释不完全一致。逐字契约通过不保证推理正确。
- 正常节点beat2王族荣光/世界霸权由113/118支持，本次未否定；
  “满脸温柔”正确归为needs_visual_check，不据文字否定画面。
- beat5承认更厉害/不认输/合作有356–367直接对话支持。模型因无speaker对整句判unsupported；
  人物归属仍需画面确认，但不能把核心承认/不认输/合作对白一并视为缺失，记录为过宽、疑似过报。

### kusuriya3：处死猫猫、编造供词、师父指代

- 原稿beat8的皇后处死、复活药收买皇后、供词和审问记录剧情均在响应中被点名major unsupported。
  原锚定221–260实际是理想外貌、女华劝诫和抽烟；112–115仅支持深绿被关押，不能补出供词。
- 但响应第16项开始引用不存在的beat10（原稿只有beat1–9），还引用稿件根本没有的
  “猫猫和赵迂都是先帝的血脉”等句子。离线契约为 `unknown_beat item=16`，整轮不可用。
  这不是新增到final的剧情，因为没有patch；是审稿响应虚构被审对象。
- 师父指代仍未真正解决：35–64为“你的师父”、失忆/半身麻痹、温泉老人，
  71明确“翠苓的师父”，75继续问师父蝗虫研究。回复却称71的研究者不能与失忆老人混同，
  其区分缺乏这段连续对白的支持。51的“赵迂”与52不能简单当作赵迂正在说明师父。
  原稿将旧物及师父安到猫猫/赵迂头上仍在；本次没有采用纠正。
- 正常关系“翠苓是先帝外孙女/子族后代”在27直接明说，回复未否定这一核心事实；
  针对beat7质疑的是追加的宫内死亡/藏匿事件，不能算外孙女误报。
- 104图鉴、109–110收缴有明文支持，回复主要质疑未标speaker的猫猫归属；
  不把图鉴存在和收缴本身统计为误报。69–70的为国除害/救姐姐被较长“赴死准备”问题包住，
  应只删无依据部分，不能以整句issue抹去支持的动机。

### fx：国中回忆与现今大学交易

- 249“过了5年”、250“大学三年级/20岁”与实际开户交易支持明确时间层。
  回复对beat1国中生当前入市及后续行情反转报major contradicted，离线整轮16项通过。
  该目标检出，但没有repair/final，不能说成年/大学措辞已修正。
- **确认文本层误报**：beat4“学费减免，再靠打工补齐另一半”被报contradicted，
  回复自身又引用257“靠打工来赚另一半学费”；254–255明说学费减半。
  同义压缩不是证据冲突。这与历史单轮学费误报一致，尚未改善。
- 324“24000圆”、325“五分钟”未被否定；父亲“一个月收入”未有单位依据，质疑合理。
  319明说“秒薪1000圆”，原稿“日薪一千”确实改错数量级，本次报minor contradicted合理。
- beat6“开始失去…攒下的积蓄”被报major contradicted，理由自行强化成“全部积蓄”，
  原句没有“全部”，351–352又直接说“我那些拼命存下来的钱”。
  至少不是明确反证，记录为过报/严重度过高；不因模型报major就接受它的解释。

### seitokai：梅性别及八百日元话语

- 386“梅同学果然是男生呢”直接支持目标性别。原稿beat1/2/5/6/7/8多个“她”指向梅。
  本次原始19项**没有明确引用386核对梅的性别**，还在理由中继续用“她”。
  目标身份漏报；final=before，所有旧女性代词保留。
- beat7“别被标题骗了，这里没有八百日后的答复”被准确列为minor unsupported/meta_leak；
  但整轮被拒、没有修复，元话语最终保留。
- 第17项 excerpt实际上是beat7第5个clip，却返回 `clip_index=4`（第4个clip是整理工作/观察成员），
  引文本身存在于稿件，但定位错误；真实流程 `excerpt_mismatch item=17`。
  不修响应后再调用、不局部保留前16项绕过整轮契约。
- 回复把119附近“他是学生会的公关小绽”并到照井有栖，进一步声称照井是男性；
  名称/身份连接并不由引文支持，不能用这一新错误替代梅的性别修复。
- **确认关系证据过报**：回复否认“会长正在洗内裤”与古都吹寿子的结合，
  却承认151直接说洗内裤的人是会长、159会长随后自报姓名；
  对这一直接角色链机械要求同句姓名，把支持关系判major unsupported过严。
- 正常国语满分/文学奖事实未被单独否定；回复把“怎么看都是优等生”的反差开场判contradicted，
  是叙事修辞过敏。书记任命/观察成员/帮忙未被否定，不能把这些问题计成它们的误报。

## 未授权改动与最终稿

没有任何真实patch，因此没有新增/删除节点、clip改时、音频改动或授权外修改。
seitokai离线比较 `final == before` 完整结构为true；`offline-collateral-check.json`轮次为空。
前三例无final，不创建伪final，不将原稿保留当已完成的“最佳稿择优”。
受支持关系、金额误报和未经支持的角色归因保存在响应及本节，不以issue数量判质量。

## 与已有 same-original 单轮记录对照

来源：`docs/script-factual-review-validation.md` 的旧稿表和 Final-fix follow-up，
对应task6-acceptance和final-fix-acceptance，不混入新生成首稿。
这些是不同时间、不同随机返回和已有prompt/实现状态的历史尝试，**不是同次控制实验或准确率统计**。

| 项目 | 历史同原稿单轮观察 | 本次rounds=3尝试 | 可支持的结论 |
| --- | --- | --- | --- |
| niya | task6旧稿repair失败；final-fix 3 complete/66.919s采纳，照片/抱错已删除，仍12minor | 1complete/helper中断，15项原始响应，未修复 | 没有本次多轮增益；历史那次已修目标不能移植成本次通过 |
| kusuriya3 | task6旧稿3complete/93.978s采纳并删除处死/供词；身份问题仍在；final-fix初审被shell中断 | 1complete/helper中断，另有虚构beat10契约错误 | 检出措辞不能补造修复链；本次师父指代仍未解决 |
| fx | task6复核失败回退；final-fix 3complete/562.851s候选改成年/大学但新major被拒，final旧稿 | 1complete/helper中断，国中目标检出、学费误报复现 | 仍没采用修正，没有第二/三轮证据 |
| seitokai | task6旧稿初审失败；final-fix初审检出多处女性代词但有漏报，repair被shell中断 | 1complete/68.202s初审定位契约失败；梅性别未明确检出、元话语已报 | 本次身份覆盖不稳定，无法说多轮改善 |

## 保存位置和核验

证据根：`.superpowers/sdd/2026-11-04-factual-review-multiround/live-acceptance/`。
各例保存started、step、payload、returned、evidence、glossary、warnings、usage、elapsed、result。
第四例额外有完整review/final/call；前三例缺失原因已明确，不覆盖旧目录补造证据。
离线 `offline-initial-assessment.json`标明offline_only；总审计在`final-audit.json`。
本workspace另有`live-report.md`短汇总及全部helper。

已执行：

```bash
uv run python .superpowers/sdd/2026-11-04-factual-review-multiround/live_runner.py --launch
# 修记录层后，只继续唯一没有started/payload的seitokai；前三例跳过。
uv run python .superpowers/sdd/2026-11-04-factual-review-multiround/live_runner.py --resume-unstarted
uv run python .superpowers/sdd/2026-11-04-factual-review-multiround/assess_saved.py
uv run python .superpowers/sdd/2026-11-04-factual-review-multiround/evidence_check.py
uv run python .superpowers/sdd/2026-11-04-factual-review-multiround/finalize_evidence.py
rtk proxy pgrep -fl live_runner.py
```

最后进程查询无输出。没有悬挂runner，没有追加付费重试，没有commit。
**主要concerns：helper事故使三例未完成；初审未知节点/错clip索引；身份漏报及关系/学费过报。
本次没有观察到任何多轮行为，所有token和真实费用未知。**

## Continuation：严格重放有效初审（同日，按用户补充授权）

### Helper修正和完全离线烟测

新helper：`.superpowers/sdd/2026-11-04-factual-review-multiround/continue_live.py`。
只处理niya E04、FX E01；`prepared()`再次把原保存ReviewResponse过`verify_review`，
核对当前加载的before/evidence/glossary/warnings及完整LLM配置与初次证据相同。
首次逻辑complete必须为ReviewResponse、system/user逐字等于原`payload-01.json`，
返回保存schema实例的深拷贝，不调用inner provider。
其`last_usage=LLMUsage(requests=0)`，prompt/completion/cached仍为None；
`mode=cached_initial_replay`和`new_paid_complete=0`写进payload/call记录。
后续仅允许factual_repair/factual_recheck，真实调用现有MiniMax provider，未改变重试配置。
每例最多7个逻辑complete（1 replay+6 paid），累计付费最多原初审1+新增6=7。

离线`--smoke`没有构造Settings/provider、没有联网；临时目录在workspace内且结束移除。
覆盖两例的生产review_and_repair：有效初审重放、空patch契约失败、模拟LLMError失败；
确认失败保存ReviewRun/final/usage/result，final保留原稿；dataclass用asdict保存、失败不串上次usage。
另验证wrapper成功返回schema、6次付费上限、第8次逻辑调用拒绝、exclusive文件拒绝覆盖，
重放requests=0且计为ok、付费模拟requests=2正确保存；正式work快照与原60哈希不变。
烟测结果：`continuation-smoke.json`，passed=true/network_calls=0。

`--launch`仅在烟测通过、continuation目录不存在、两份初审仍有效时运行。
后台进程逐例执行，目录或started存在就跳过，不因查询timeout重复请求；
独立落盘到`live-acceptance/continuation/{niya,fx}/`，不覆盖原helper事故证据。
首次ReviewResponse再次在生产函数内部验证，没有绕过整轮契约。

### 调用账目与逐轮停止

下表major/minor为**流程有效问题**，不是人工准确率。

| 项目/轮 | before major/minor | recheck major/minor | 采用 | 停止/继续 | paid repair秒/HTTP | paid recheck秒/HTTP |
| --- | --- | --- | --- | --- | --- | --- |
| niya 第1轮 | 7/8（其中1 minor待看片） | 0/12（其中1 minor待看片） | 是 | 仍有可修复项，继续第2轮 | 22.292 / 1 | 25.478 / 1 |
| niya 第2轮 | 0/12（其中1 minor待看片） | 0/11（全为可修复） | 否 | no_improvement，final保留第1轮 | 18.811 / 1 | 34.506 / 2 |
| fx 第1轮 | 3/13 | 1/16（其中1 minor待看片） | 否 | 新major否决，no_improvement，final保留before | 32.202 / 1 | 26.071 / 1 |

niya第2轮虽然总问题12→11，但可修复问题都是11个minor，评分从(0,0,11)到(0,0,11)，
没有严格改善；去掉待看片项不能单独赢得采用。代码按既有规则停止，没有为了跑满3轮继续花费。
FX虽major3→1，也因该唯一major是新的问题key而否决，不能用数目下降宣称修复采用。
两例没有LLM异常、patch契约异常或recheck定位异常，errors均空；停止是实际择优规则。

niya cached replay 0.001004s/0HTTP、FX replay 0.000898s/0HTTP，仅本地重放耗时。
niya新增4paidcomplete/5HTTP，continuation耗时101.138s；FX新增2paidcomplete/2HTTP，58.300s。
加原初审，niya5paidcomplete/6HTTP/126.775s；FX3paidcomplete/3HTTP/83.718s。
两例合计8paidcomplete/9HTTP/210.493s；四例（含不恢复的两例）合计10paidcomplete/12HTTP/310.440s。
累计实际付费调用时间310.332s，与flow时间差为本地处理/保存；不包含会话等待及两次启动间隔。
原wrapper的usage.ok=false仍保留，已保存底层schema是成功返回证据；该初审HTTP仍照实计费一次。
continuation所有paid usage.ok=true只说明provider返回schema，不说明人工事实质量。
tokens全部null，不填0、无法算费用。

### niya：第1轮修正目标，第2轮无实际采用增益

第1轮final的beat7/8已删“照片里的千金是倪亚”“盖伊被抱错的假千金”“真千金”及
照片公开对决/全校身份揭晓的确定断言。已核对final文本及clip，不只是问题列表下降。
beat6“明天的对战节目”改为健康检查/社团参观，与381直接一致。
这证明本次核心**真假千金/抱错断言被撤回**。

但不能把整个照片目标判完全修复：final仍有“关于照片及其真正含义…需结合画面确认”，
beat7音效note由“照片战书落桌/真假身份反转”改成“照片线索浮现/照片含义待看片确认”，
继续向用户暗示素材里确有照片线索；原375–386没有照片支持。
beat6仍写“学院首席学生”并加疑似亲属关系，beat8仍写“主动迎战挑战的人”，
beat7仍把末尾健康检查对话归给盖伊/倪亚对立。身份、动作及时间层问题没有清零。
第1轮复核只将相关推断列minor，漏过照片余留；不能因模型没有major就宣称整稿正确。

第2轮候选去掉部分“千金”称谓、室友动机、学院首席学生及主动迎战，
但未去照片待确认，且把更多人物改成“有人/对方”，复核又转向visual字段。
候选被拒，最终仍为第1轮，第二轮实际多付2complete/3HTTP，没有采用层面的增益。

正常关系/对白抽查：王族荣光113、世界霸权118在两轮候选和final均保留且未否定。
三人合作有121–134、366直接支持；第2轮复核把“三人一起干”连同“各怀算盘”
整句报unsupported，但理由自己承认“愿意帮忙/没问题”，记录为过宽。
beat1第2轮已按建议改“少女/长得相似”，复核仍以“没有明确称千金/没确认就是长女”
报问题，而候选并没说千金或就是长女，是确认的文本层误报。
“同桌落座，待核对人物站位”被报unsupported，理由承认三人和坐下来对白，
剩余画面座次宜待看片，不宜让明确的检查提示演变成可修复事实问题。
原拍摄后认可/不会输/合作的356–367支持内容保留，身份speaker仍待画面确认。

### FX：候选撤回国中当前入市，但复核误读导致保留原错稿

第1轮候选beat1为：
“国中三年级…fifteen岁时便暗下决心，要靠FX赚回两千万日元。五年后，20岁的她才真正踏入外汇市场…”
明确将决心/学习与20岁实际开户分开；候选实质修正了原稿“一个国中生把全部积蓄压进市场”
和后续当前交易时间层。混入英文fifteen是新可读性瑕疵，但不等于提前交易。

复核唯一major对该句称“暗下决心要靠FX赚回”提前了实际入市：
其证据132–133正是“等我学到20岁/区区2000万…赚回来”，
候选下一句也明确“五年后20岁才真正踏入”。这是把未来计划误读为已发生交易，
文本层确认误报，且severity=major导致候选整体被拒。
问题key里的excerpt及evidence集合都与旧major不同，既有新增major守卫正常否决；
没有修改生产择优函数、改模型响应或再次请求绕开。
**final逐结构等于原before，原国中错误未真正从最终采用稿删除。**

候选同时把日薪1000修为秒薪1000，删父亲一个月收入、止损设定，保持5分钟24000；
学费减免/另一半打工改成同义的“打工赚取另一半学费”，并不是纠正原来的事实错。
复核未再否定候选学费，但原初审明确的学费误报因此驱动一次无必要的文字变动。
这些候选修正也都未进入final。五分钟24000金额本身两次均未被否定。

其他确认过报：复核否定“分析认为上涨→买入→上涨是顺着判断”，
却引用304–309完整支持；称“母亲让继续读书”不连续所以contradicted，
108–109明说该句，叙事压缩不要求连续同句；称父亲上班族身份无据，327直接有该身份。
对“积蓄来源+损失多少待看片”的谨慎句再判contradicted，理由自己承认来源而仅担心读者印象，
没有实际反证。动作“手忙脚乱”仍被报unsupported而不是needs_visual_check；
表现及作者修辞过敏继续扩大minor列表。

### 授权边界、证据完整性及最终核验

每轮候选与当前best按节点id核对，去掉纯派生估算和is_silent_highlight后比较：
niya第1轮改变beat1/3/4/5/6/7/8，第2轮beat1/2/4/5/6/7/8；
FX第1轮改变beat1–7。**均在各轮contradicted/unsupported授权节点集合内**，
节点id/顺序不变，没有授权外改动，final确实等于逐轮实际采纳的best。
两例所有clip起止时间保持不变；niya获授权节点中的hold引文及音效note变化已记录，
其中照片note余留作为质量问题记录，不隐瞒为“只有旁白改变”。

独立证据：`live-acceptance/continuation/<slug>/started.json`、step/payload/call/returned、
`usage.json`、完整`review.json`、`final-script.json`、`result.json`；
`continuation/audit.json`包含每轮major/minor、采用/复核完成旗标、改动节点及总账。
原初审payload/returned/usage/result和旧final-audit原样保留；replay明确标cached、requests=0。
60份original哈希验证一致、正式work元数据快照一致。
后台`finished.json`已发布，最终进程查询无continue_live.py/live_runner.py进程。

最新结论：**恢复目标已执行完成，真实事实质量验收仍未全通过。**
niya仅第1轮对核心抱错断言有采用收益，第二轮没有采用增益；FX被major误报挡住有效候选，final仍错。
不把历史单轮同原稿的成功结果或此次minor下降当准确率；
与历史final-fix niya一次修复已删目标相比，本次没有证明第二轮额外改善。

```bash
uv run python .superpowers/sdd/2026-11-04-factual-review-multiround/continue_live.py --smoke
uv run python .superpowers/sdd/2026-11-04-factual-review-multiround/continue_live.py --launch
uv run python .superpowers/sdd/2026-11-04-factual-review-multiround/inspect_continuation.py
```
