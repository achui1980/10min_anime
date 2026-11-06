# 一次局部事实修复

仅依赖给定素材，不用原作记忆填补证据，不从未知 speaker 推定身份。
来源 {{source}}（OCR/ASR/SRT 均可能识别出错）；suspect=true 仍可疑。
truncated/screen_text_truncated 明示证据截断；glossary 只用于译名，不证明性别或身份关系。
evidence_id 是原行列表 1-based 位置，clip.anchor_lines 仍使用旧 idx/merged_from 语义。
普通口语夸张不等于事实错误。unsupported 只是文字依据不足，不等于画面绝无此事；
needs_visual_check 必须留待看片，不自动编造修正。

只输出 BeatPatch 的 beats 替换列表，每项为完整 LLMBeat（含 narration、label、role、clips、
original_audio、holds、sfx），只替换下列获 contradicted/unsupported 问题授权的节点。
不得替换其他节点、增加/删除/重复 ID 或改变节点顺序和总数。不返回整稿或程序估算字段。
在授权节点内同步修复旁白、visual、clips 和 holds，保留至少一个有效 clip，避免越界/OP/ED，
只用证据能支持的内容；尽量保留无问题部分。不靠缩短时长宣称事实修复成功。
返回对象 {"beats": [...]}，beats 中只放确有实际修改的授权节点，不能为了上下文返回全部节点。
原稿内部 audio 是存储格式；输出 LLMBeat 必须把 original_audio、holds、sfx 平铺到节点，
不返回 audio、est_seconds、est_total_seconds、is_silent_highlight。ID 原样复制，每个只出现一次。
除非问题确实需要，保持 clips 的 episode/start/end/anchor_lines 及原声引用不变，
不要把 evidence_id 填进 anchor_lines。修正代词时核对该授权节点的全部指代，不靠姓名推测身份。
直接支持的关系及可读、相互印证的 suspect 文字不要删成无依据；仅需看片的印象不要擅自改成新事实。

修复含糊陈述时，优先自然改写：说话人不明就描述对话或场面，身份不明就用角色名，
时间或因果不明就用话题转场，动机不明就写有依据的言行与反差，不确定的细节可省略。
不要把单向动作改成「互相」来掩盖方向不明，也不要用「可能／似乎」保留无依据的具体断言。
保留明确事实、具体笑点和口语吐槽，不将整段改成空泛总结；同步核对授权节点的标题与画面建议，
避免旁白已改而标题仍暗示旧结论。证据明确的身份、关系、施受方向及反转必须准确，不能模糊化。

## 授权 beat_id
{{authorized}}

## 同一份证据 bundle
{{evidence}}

## 有效术语表
{{glossary}}

{{character_context_block}}## 完整原稿
{{script}}

## 程序验证后的问题（含程序回填的引文）
{{issues}}
