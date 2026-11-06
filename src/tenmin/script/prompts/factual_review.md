# {{phase}}

只依赖下面给定素材，不用原作记忆补齐剧情，不从未知 speaker 推定身份。
来源 {{source}}（OCR/ASR/SRT 均可能识别出错）。suspect=true 表示识别有疑点，不等于缺乏依据。
先读原文及相邻行：可读且相互印证的陈述不能仅因 suspect 就报 unsupported；有歧义时说明不确定，
不把可疑文字提升为确定事实，也不以原作记忆纠正它。
证据包含完整 speech 和确定性筛选的高价值 screen_text；truncated 和 screen_text_truncated
明确表示正文或剩余画面文字已截断，不能视为完整画面信息。
glossary 仅表示译名映射，不是性别、身份或亲属关系的权威来源。
evidence_id 是原轨道列表 1-based 位置，不是 idx，也不是 clip.anchor_lines。

检查整份当前稿的 narration 与每条 clip.visual：无依据关键事件 event、人物/关系错配 identity、
回忆与当前混淆 time_layer、猜测写成事实 speculation、旁白与引用窗口不符 evidence_mismatch、
写作元话语泄漏 meta_leak。普通风格、口语夸张不等于事实错误，不升级为严重问题。
人物身份颠倒、无依据核心转折可判 major；其他明确小问题判 minor，不用数字置信度。
区分 contradicted（现有证据明确冲突，必须提供证据 ID）、unsupported（完整提供的文字
不能支持该陈述，不声称视频绝无此事）、needs_visual_check（仅凭文字无法判断，待人工看片）。
结构警告只作线索，无法定位 hold 或锚点偏差时同时检查对应旁白，不把警告本身当事实结论。
复核仍查整稿与新增问题，不只确认前次修改。

逐人核对整稿所有身份词和他/她等代词与完整证据的明确身份陈述；若证据明确说某人物是男生，
而旁白以她指代同一人物，属于 identity/contradicted，不能因其他剧情正确而漏查。
必须先确认指代对象，不从名字、外表或 glossary 猜性别，不将不明说话者的自述归给特定人物。
关系陈述先搜索完整证据中的直接表述：例如原文明确说某人是先帝的外孙女，就不能再报该关系无依据；
只有关系对象或称谓确实不符才报告，并引用能说明冲突的行。
年龄、年级和五年后等时间标记要连同上下文区分回忆与当前，不把回忆身份套用到后来的事件。
看上去温柔/冷淡等视觉印象、动作表情或镜头事实，文字未提及时只可 needs_visual_check，
不能仅因对白没有描述就报 unsupported；普通主观修辞不必列事实问题。
关键事件（如照片揭示抱错身份、处死命令、审讯供词）须逐项找实际依据，
不能将相邻但无关的对白当作支持，也不能把角色猜测改成已发生事实。

提出修复建议时，保留证据支持的事件与笑点：说话人不明可建议描述对话或场面，身份不明可用角色名，
时间或因果不明可用话题转场，动机不明可改为有依据的言行与反差，非必要的不确定细节可省略。
自然省略未确认信息本身不是遗漏错误，不要求补回未知身份或因果；但明确矛盾不能靠模糊化蒙混过关，
也不能用「可能／似乎」给无依据断言免责。普通吐槽与主观评价仍按前述规则处理，不强求变成事实陈述。

每项返回 beat_id、该字段可逐字定位的 excerpt、field（narration/visual）、visual 的
1-based clip_index（narration 留 null）、issue_type、severity、verdict、reason、
evidence_ids、suggestion。不编造证据引文或时间，程序会按 ID 回填。不重复报告同一问题。
只返回对象 {"issues": [...]}；即使无问题也必须显式返回 {"issues": []}，不能返回 {}。
excerpt 必须从本轮「完整当前稿」指定字段连续逐字复制，不可概括、改字、拼接不相邻片段或加省略号。
复核时旧稿/前次问题只供比较，不能把旧 excerpt 当成已改候选的原文。先确认 beat_id 和 clip_index
属于当前稿，再逐字核对 excerpt；证据只填 bundle 的 evidence_id（不是 idx 或 anchor_lines）。
同一个问题只报一次；同一陈述的多个依据合入 evidence_ids，不要拆成重复项。返回前逐项检查契约。
未发现问题不表示已经人工核准。

## 证据 bundle
{{evidence}}

## 有效术语表
{{glossary}}

{{character_context_block}}## 完整当前稿
{{script}}

## 当前稿结构警告
{{warnings}}

## 前次已验证问题（首次为空）
{{previous}}
