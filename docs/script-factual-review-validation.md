# 脚本事实审稿验收（2026-11-03）

## 验收边界与原稿保护

本记录覆盖 Task 6 的自动验证和获准的四项目真实 script 验收。全分支最终审查由 controller 负责。
真实调用前将原有 script、warnings、usage、对白轨、signals、项目配置、累积术语表（如有）和配置切片复制到
`.superpowers/sdd/2026-11-03-script-factual-review/task6-acceptance/<slug>/original/`，
同级 `manifest.json` 记录原始字节 SHA-256。该目录作为持久验收证据保留，不清理。
新首稿测试与直接输入备份旧稿的 `review_and_repair` 测试分别记录；新首稿未出现旧错误不等于验证了检出能力。

## 人工核对表（真实调用前建立）

| 项目/集号 | 原错误原文 | 输入摘要 | 候选采纳/回退 | 最终错误消除 | 误报 | 额外 tokens/耗时 | 继续交付策略 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| niya E04 | beat7「照片里的千金，是倪亚；眼前这位盖伊，才是那个被抱错的假千金。」 | SRT；原稿 `a834058f…`，对白 `020c3bca…`；证据375–386是天破流/社团参观/睡觉 | 旧稿：检出核心无依据事件，repair 契约失败回退；新稿：采纳，12→6项 minor | 旧稿未消除；新稿无照片/抱错剧情，但不能据此算旧稿修复通过 | 新稿把「她们居然很快成了合作者」判 minor，疑似对叙事压缩过敏；详见抽查 | tokens 未返回；旧117.223s/3 HTTP；新额外56.742s/3 HTTP，总166.050s | 旧稿保留并报失败；新稿 issues_remaining，仍可交付 |
| kusuriya3 E04 | beat8「皇后震怒，要立刻处死猫猫。可赵迂指出一处漏洞：皇后宣称不认识深绿，审问记录里却写着深绿这个名字」 | OCR；原稿 `757072e4…`，对白 `ef99925b…`；引用221–260实际是理想外貌/女华劝诫/抽烟 | 旧稿：采纳，18→6项 minor；新稿：recheck 契约失败回退，保留11项（2 major） | 旧稿候选及final已删处死/审讯/供词剧情；但另有身份措辞问题，非整稿人工核准；新稿未复现旧情节但新增「猫仙」等错误仍在 | 复核把证据27明说「先帝的外孙女」判无依据，确认误报；新审把「图鉴很可能就在其中」判无依据也过严 | tokens 未返回；旧93.978s/3 HTTP；新额外110.067s/5 HTTP，总206.616s | 正式新稿review_failed，2 major及继续交付警告实见 |
| fx E01 | beat1「一个国中生，竟把全部积蓄压进外汇市场」并接「几分钟后却亲眼看着行情反向」 | OCR；原稿 `6da05c7f…`，对白 `d5e72889…`；evidence250明确大学三年级/20岁 | 旧稿：检出时间层 major，recheck 契约失败回退；新稿：首次review契约失败 | 旧稿未消除；新稿明确五年后大学阶段，但审稿未完成，仍有送便当等可疑叙述 | 旧稿「拿到学费减免，再靠打工补齐另一半」仅因OCR suspect被判无依据，文本254–258实际支持，属疑似误报 | tokens 未返回；旧81.889s/3 HTTP；新额外21.913s/1 HTTP，总66.216s | 正式新稿review_failed，继续交付警告实见 |
| seitokai E01 | 多处把梅写「她」；beat7「别被标题骗了，这里没有八百日后的答复。」 | OCR；原稿 `3502734d…`，对白 `89436f36…`；evidence386「梅同学果然是男生呢」 | 旧稿：首次review契约失败，0有效问题（不是clean）；新稿：recheck契约失败回退 | 旧稿性别/元话语均保留，检出能力未证实；新稿元话语未复现但性别错误仍在且初审漏报 | 「看上去温柔可靠」「看着冷」被判unsupported，不归待看片，疑似画面印象误报；详见抽查 | tokens 未返回；旧66.669s/2 HTTP；新额外103.738s/4 HTTP，总188.430s | 正式新稿review_failed，继续交付警告实见 |

以上为代理逐条比对保存文本、证据行和最终采用稿的核对，不是用户人工核准，也未看片确认画面。
没有将模型自评当作人工正确率。旧稿最终输出只保存在验收目录，未写回正式项目；正式四份 script 是这次新生成的结果。
原 out 文档/配音/成片仍为之前的产物；命令日志列出它们的存在不代表本次重新生成了这些下游产物。

## 自动验证（首次执行）

- 已检查 `tests/conftest.py`：llm 门依赖 key，故显式排除。
- `uv run pytest tests/ -q -m 'not llm'`：3574 passed、41 skipped、1 deselected，24.63s。
- `uv run pytest tests/test_llm.py -q -k 'minimax or schema'`：36 passed、110 deselected，0.44s。
- `rtk proxy uv run ruff check src/tenmin tests`：首次12项，Task 5 测试5项排版问题已用 apply_patch 修正；最终仍7项，见下。
- 自动套有 google.genai 的 Python 3.17 弃用预告，无测试失败。

## 最终自动结果

- 新增6项 schema 兼容测试：MiniMax/OpenAI兼容路径真实 `complete` + 假HTTP各测两schema，Gemini用真实SDK `t_schema` 转换各测两schema；未改provider。
- 新测试第一次4项因测试断言把缩进JSON和紧凑JSON逐字比较而失败；改成解析内嵌JSON后按结构比较。此为验收测试自身问题。
- `uv run pytest tests/test_llm.py tests/test_pipeline_factual_review.py -q -m 'not llm'`：186 passed，2.64s。
- 最终 `uv run pytest tests/ -q -m 'not llm'`：**3580 passed、41 skipped、1 deselected**，25.92s。
- `rtk git diff --check`：通过。
- 本功能改动文件的定向 ruff：通过。完整文件清单在 Task 6 report。
- 全局 ruff 仍失败7项：`src/tenmin/cli.py:932` UP030/UP032，`:958` UP032；`tests/test_mask.py:45,68` B017；`tests/test_render_subtitles.py:387` E501；用户已有未跟踪的 `tests/test_promo_render.py:1` I001。前三份文件在本轮 git 状态没有修改，cli错误也与HEAD相同；留作范围外已知项。未运行 ruff format。

## 每例两个原本正常节点抽查

按旧稿 beat 为抽查单位，只检查其中有直接证据的正常陈述；一个节点可同时含其他错误，不将整节点笼统判正确。

| 项目 | 两个节点及证据 | 本次审稿观察 |
| --- | --- | --- |
| niya | beat2「以王族…夺回昔日权威/世界霸权」对应113、118；beat5「她承认倪亚比自己厉害，却强调绝不会认输」对应356–367附近对话 | 旧审没有否定这两段核心陈述；beat5另报「听见对方…改口」的身份归因问题，不能计为该核心陈述误报。新稿「很快合作」/「千金能力的奇妙合流」被报minor，显示风格性误报倾向，未看片部分不作定论。 |
| kusuriya3 | beat2「翠苓是先帝外孙女，也是子族后代」对应27；beat4「确实见过虫类图鉴」对应104，诊所收缴对应109–110 | 旧初审未报beat2；旧复核却把「外孙女」明文事实判unsupported，确认1项误报。beat4复核质疑无speaker情况下猫猫身份，保留为需进一步判断，不强算误报；新稿「图鉴很可能」的保守说法仍被报，属过严。 |
| fx | beat4「学费减免/打工补另一半」对应254–258；beat5「五分钟收益两万四千」对应324–325 | 初审两项均主要因OCR suspect否定，原文可读且相互支持，记录2项疑似误报，需画面对照才能最终确认金额/学费。该节点其他「父亲月薪」「日薪一千」确有另外问题，不抵消正常片段。 |
| seitokai | beat1「国语满分、拿过文学奖」对应3、5；beat4「任命书记/工作量少/观察并帮助成员」对应175、194–196 | 旧审契约失败，没有有效问题列表，不能统计其误报为零；新审在同类片段未否定国语模考或书记任命事实，但把温柔/冷淡外观当unsupported，疑似误报。性别仍写错，是明确漏报。 |

## 调用成本、失败和效果边界

四项目均使用现有 `minimax / MiniMax-M3`，两个开关为默认 true/1。只检查key是否存在，未输出key。
新生成流程与旧稿审查两个独立进程有部分时间重叠；表内 elapsed 为各调用实际墙钟，不能当串行纯服务延迟基准。
本次所有 usage 的 prompt/completion/cached tokens 都是 **null（服务端未给出）**，不填0、不用估算冒充实测，也无法据此计算额外token费用。
每一轮的 elapsed、requests、ok 均在 `summary.json` 和原始 usage 保存；requests 含既有provider schema/传输重试，故一次complete可多于一次HTTP。
`ok: true` 表示 provider.complete 已返回schema实例，不表示后续 verify_review/apply_patch 契约通过。

8条真实流程中，6条以 `review_failed` 结束：旧niya的repair；旧fx、新kusuriya3、新seitokai的recheck；旧seitokai、新fx的initial review。
其错误摘要都是 `ReviewContractError`；生产报告为防泄密只保存受控错误类型，本次没留provider原始响应，因此**不能从报告确定是哪条excerpt/证据ID/patch授权失败**，不臆测根因，也未追加付费重试来挑选较好结果。
旧kusuriya3与新niya完成复核并采纳候选，均仍为issues_remaining；没有一例可宣称整稿事实正确。
旧kusuriya3修复中还有「猫猫则说，自己终究是妓女，猫猫终究是妓女的孩子」等说话者归属混乱，需进一步人工处理。
新seitokai不仅保留「她」，还把尾鸟绽写成把梅当敲诈犯，审稿未覆盖全部已知问题。新fx有「只会在午休时给母亲送便当」等应进一步核对的新增内容。

实际只运行script，不调用TTS/render。三个失败的新稿日志明确输出「审稿未完成，继续交付」；kusuriya3同时输出2项major。
自动pipeline测试另验证问题/失败状态后docgen、voice、render调度继续。不能把这次script-only验收声称为下游真实成片验收。

## 证据目录与复现命令

目录根：`.superpowers/sdd/2026-11-03-script-factual-review/task6-acceptance/`。
每项目保留 `original/` + `manifest.json`、`generated/`、`live-console.log`、`live-result.json`、
`old-review.json`（包含before/candidate/final）、`old-usage.json`、`old-elapsed.json`。
`summary.json` 是成本与状态汇总。四项目备份各15文件，摘要已复验；四份正式新稿报告的script SHA-256均与对应保存字节相同。
完整原稿/对白/signals/usage摘要以各manifest为准，上表只显示短前缀以便阅读。

```bash
# 已执行，每条一次，退出码均0；每条独立日志保存。
uv run tenmin run niya --episode 4 --only script --force
uv run tenmin run kusuriya3 --episode 4 --only script --force
uv run tenmin run fx --episode 1 --only script --force
uv run tenmin run seitokai --episode 1 --only script --force

# 备份先于任何force；backup若目录已存在会拒绝覆盖。
rtk proxy uv run python .superpowers/sdd/2026-11-03-script-factual-review/task6_acceptance.py backup
uv run python .superpowers/sdd/2026-11-03-script-factual-review/task6_acceptance.py live
uv run python .superpowers/sdd/2026-11-03-script-factual-review/task6_acceptance.py old
rtk proxy uv run python .superpowers/sdd/2026-11-03-script-factual-review/task6_inspect.py
```

结论：**自动验证通过；真实验收已执行但效果未全通过**。保留失败/误报/漏报和未知token成本，交controller完成最终全分支审查与后续决策。

## 使用与产物

```yaml
llm:
  factual_review_enabled: true
  factual_repair_rounds: 1
```

默认开启；rounds 仅允许 0–1，0 为只审稿。缓存稿不因缺诊断文件自动付费审查，需显式 `--only script --force`。
正式报告在 `work/<slug>/03_script/E{NN}.review.json`，草稿历史在同目录 `E{NN}.review-drafts.json`，
用量在 `E{NN}.usage.json`。报告的 `script_sha256` 必须匹配正式 script 字节。
`clean` 只代表本轮模型未报告问题，不等于事实正确或人工核准；待看片项须人工看视频。

## Final-fix follow-up（独立于以上历史首次验收，2026-11-03）

本节不改写前面的8条历史结果，也不声称找回了当时丢失的响应。直接在 main 修改，未提交、未用子代理。

### 离线修复与验证

- 旧 `.config/E*.script.json` 仅缺少新 factual 默认键且其余内容完全相同时，原子补键并恢复原纳秒 mtime。
  已有选项值、非默认新值、模型或其他配置同时变化都正常失效。部分缺键也按同一规则处理。
  回归使用实际旧切片、更新的人改稿和零响应 provider，证明不会重生成或改写稿子。
- `ReviewResponse.issues` 必填；显式空列表合法，`{}` 不再变成 clean。初审/复核缺失结果都回退，沿用 provider 既有预算。
- 所有本地定位/授权边界产生白名单代码和有界条目序号；LLM 异常仍只记类型，不保存任意异常消息。
  未知代码映射 `contract_unknown`。不削弱逐字引文、整轮拒绝、授权或全稿复核，不增加自动调用。
- 新 major 包括 `needs_visual_check`，均否决；待看片项减少不能单独赢得采用。
- 持久报告完整 schema 验证：必填字段、严格类型、问题列表、状态与修复/复核旗标一致性、摘要等；损坏报告只读拒绝。
- prompt 明确全稿身份/代词核对、直接关系证据、suspect 与无依据的区别、视觉印象待看片、当前版本逐字 excerpt、
  evidence_id 与旧 anchor 的区别、只返回有实际变更的授权完整 LLMBeat，含平铺 audio 字段。
- `tests/fixtures/factual_contracts.json` 是人工标注编辑契约，不是模型能力证明；涵盖代词、支持的亲属关系、
  可读可印证 suspect、视觉印象。`factual_returned_contracts.json` 是本次真实返回的缩减定位 fixture，
  验证当前稿逐字通过、旧 excerpt 对改稿失败；原始完整响应保存在下述独立目录。
- 最终 `uv run pytest tests/ -q -m 'not llm'`：**3628 passed, 41 skipped, 1 deselected**，24.89s。
  本功能全部 Python 文件定向 ruff 通过，`rtk git diff --check` 通过。既有 google.genai 弃用警告未改。

### 有界真实复评与中断（不可当作完整四项目通过）

新目录：`.superpowers/sdd/2026-11-03-script-factual-review/final-fix-acceptance/`。
只输入 `task6-acceptance/*/original/` 的不可变旧稿；开工前及结束后60份 manifest 均一致。
无 force 生成，未发布到 work；每项目最多一次 review_and_repair，未重跑已开始项目，无择优重试。

| 项目 | 实际结果 | 已知目标 | 两个正常节点复核 |
| --- | --- | --- | --- |
| niya E04 | 3 complete/3 HTTP，66.919s；issues_remaining，采纳，13→12项 | beat7/8 照片/真假千金/抱错断言已从 final 删除；仍有12项minor、`社团visit` 等措辞问题 | beat2 王族/霸权（113/118）、beat5 承认更厉害但不认输（356–367）保留，核心未被否定；另报主观印象/叙事压缩，仍有过报 |
| kusuriya3 E04 | 首次请求中被120s整批 shell timeout 中断；0份返回、用量未知；不重试 | 处死/供词旧错误仍在；没有本次检出或修复结论 | beat2 外孙女（27）、beat4 图鉴/收缴（104/109–110）离线确有直接支持；没有本次模型结果，不能称误报已消除 |
| fx E01 | 3 complete/3 HTTP，562.851s；issues_remaining；新major导致拒绝，20项留原稿 | 明确检出国中/五年后时间层 major；candidate 已改成年/大学，但引入clip窗口/身份新major，故final仍有旧错误 | beat4 学费减免+打工（254–258）仍被误报contradicted，原文可读且印证，属文本层确认过报；beat5 五分钟24000（324–325）未被否定，工资单位另有问题 |
| seitokai E01 | 初审返回10项且离线整轮契约通过；repair中被600s整批 timeout 中断；无采用/完整用量；不重试 | 明确引用386并检出多处她/他冲突，但降成minor；beat2的一处“她答应”漏报。元话语已报unsupported，类型正确为meta_leak；final仍旧稿 | beat1 国语满分/文学奖（3/5）本身未否定，引用整段查代词；beat4 书记/工作量/帮忙（175/194–196）未否定。另有“满脸通红”判contradicted等自相矛盾过报 |

上述为代理按保存文本复核，未看片、不是用户核准。seitokai 报告把“优等生”与女性代词并列为冲突也过宽；
niya 的一条 visual 理由指责 excerpt 中没有的家族归属，显示逐字合法不等于语义合理。
FX复核正确把多处表情/构图印象归为needs_visual_check，但仍不能证明普遍误报改善。

两次 helper 启动：首次120000ms超时（niya完成、kusuriya3中断）；第二次 `--unstarted-only` 仅启动fx/seitokai，
600000ms超时（fx完成、seitokai修复中断）。`pgrep -fl final_fix_acceptance.py` 无进程；绝不重试两条中断流。
已知 complete 尝试9次（3+1+3+2），低于12上限；完成并保留7份schema响应，离线5份ReviewResponse及2份BeatPatch通过。
中断请求HTTP次数/费用未知，完成的两流所有token仍null，不能计算成本。
保存结果的凭据值扫描通过；无请求头/密钥输出。

### 判断

I1/I2及M1/M2的本地完整性修复已验证。I3诊断/fixture机制已补，但本次没有重现局部契约失败，
不能归因历史6次失败，更不能宣布真实provider可靠性已达标。I4显式身份检出有所改善，但严重度、漏报、过报和两例中断仍在。
**真实质量验收仍未通过/未完整完成**。默认true/1与失败继续交付均保持，未以降低问题数当作事实质量通过。
