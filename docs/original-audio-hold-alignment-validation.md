# 原声留白对齐：Task 3 验证记录

日期：2026-11-28。工作区：`.worktrees/original-audio-hold-alignment`。

## Single final-review wave：完整 PTS 相位验证（最终状态）

最终全分支审查发现逐边新给一个 timebase tick 会累积漂移。最终 guard 对每个选用片段及实际消费帧/边界邻居，用精确 Fraction 计算整条序列 `PTS×timebase − index×rational_period`，要求全部相位 residual 的最大最小差 ≤**一个共同 timebase tick**，并保留严格递增、边界跨 gap、帧数量和 EOF 检查。不是逐边重置容差，也不是只验证平均帧率或首尾。未消费区间仍不要求 CFR；每条消费序列内部必须共享一个 rational clock。

新增真实 FFV1/Matroska、1/1000 timebase、passthrough 媒体负控：前125帧每步41 ms，接125帧每步39 ms，之后40 ms；frame125 在5.125秒，frame250回到10秒。每步都在40±1ms以内，首尾也正确，但内部漂移125ms。RED 时 guard 仍接受；最终 guard 及实际 render_video 都在发布前拒绝，无输出文件。

真实正控：24000/1001 fps，毫秒 PTS=`round(N×1001/24)`，合法41/42ms相邻量化，整条序列相位误差不积累；最终 guard 接受，真实输出时间误差不超过原一帧+1/48000秒。

- RED：`uv run pytest tests/test_render_hold_alignment_media.py -k consumed_pts_phase -q --basetemp=.superpowers/sdd/2026-11-25-original-audio-hold-alignment/scratch/final-red`：**1 failed、1 passed、14 deselected**，0.80 秒。
- GREEN 同筛选，basetemp `scratch/final-green`：**2 passed、14 deselected**，1.62 秒。
- 受影响 timeline/audio/video/media 四文件，basetemp `scratch/final-targeted`：**262 passed、22 skipped**，10.93 秒。
- 最终全量：`PYTEST_ADDOPTS='--basetemp=.superpowers/sdd/2026-11-25-original-audio-hold-alignment/scratch/final-full' uv run pytest tests/ -q`：**4252 passed、61 skipped、1 既有 warning**，43.50 秒。十六项媒体/负控全部执行。
- 最终 E08：41个实际消费 spans 及 required_counts 通过共同相位 guard；18份 primary 输入 hash **0变化**，证据 `scratch/E08.final-guard.json` 与原始 `E08.audit.json`。仍是 **partial 6/8**，没有扩大授权。

`timeline.py` 模块概述已明确普通基准与授权留白替换例外、窗外 baseline 映射及输入不变。完整本轮记录为 `final-fix-report.md`。以下各轮描述为历史，逐边容差的旧描述不代表最终验证规则。未作人工试听或准确率声明。

## Round 2：前置验证的边界覆盖修正（最终行为）

独立复审确认 round 1 的端点 oracle 与 partial E08 裁定已处理，仅 CFR guard 仍有缺口：固定一帧宽数字范围会过滤掉跨窗的大间隙终点，前两帧规则不代表整段可用。

最终 guard 不再按 `[lo-period,hi+period]` 过滤。按真实解码顺序定位 trim 后首帧、source end 的实际后继，纳入真实前驱/后继及全部渲染所需帧；`render_video` 传入与 argv 完全相同的累计输出帧数。逐段验证边界跨越的 PTS 间隙、实际帧数、首帧距离和末帧周期覆盖 EOF。零输出帧片段同渲染一起省略。合法 EOF 不要求不存在的后继帧，但必须有足够实际帧且最后一帧正常周期覆盖终点。

非整数源片段端点与输出累计帧格会产生一帧离散差，guard 校验的是实际 `trim=start` 后消费的 N 帧，而非假定每段独立 source end 取帧数都恰好等于 N；最后消费帧仍限定在 continuous end 的一帧周期内。这没有改变 quote 授权：保留 quote replacement 本身是完整整数帧跨度。没有增加冻结补帧、丢弃对白或放宽 timing tolerance。

真实负控生成 `select=lt(n\,2)+gte(n\,25)` 的名义 25 fps 视频，PTS 0/.04 后缺到 1.0；source/output `[0,.4]` 修复前静默接受，修复后明确拒绝。另一个仅前两帧后 EOF 的真实视频也拒绝。unit 控制含 start/end 跨窗间隙、短 EOF、合法最后帧覆盖。真实正控 `[0,.16]` 四帧与 `[.013,.15]` 三帧均正常渲染，源帧身份及输出时长检查通过。

- RED 两文件筛选 `-k 'missing_selected_tail or boundary_gaps'`：6 failed、2 passed、77 deselected，0.68 秒。
- GREEN 两文件：65 passed、20 skipped，8.08 秒；随后追加两项真实 EOF 正控。
- 最终 timeline/audio/video/media：**260 passed、22 skipped**，9.97 秒。
- 最终默认全量：**4250 passed、61 skipped、1 既有 warning**，38.75 秒。
- 精确命令及首次过严帧数检查失败的处理见 `task-3-report.md` round 2 节。E08 41 个消费 spans + 实际 output 帧数验证通过；partial **6/8** 不变。

下方 round 1 / 初始验收为历史记录，固定数字邻接范围的描述已由本节实际 index 邻接及帧可用性验证替代。

## Round 1：独立审查后的最终状态（优先于下方首轮记录）

已读取 `task-3-review.md` 和 `progress.md` 的控制方裁定。**E08 仍是 6/8，八窗目标为 partial**；clip 授权及完整对白优先，不改两处拒绝。独立审查发现的 VFR 静默失同步与音频端点 oracle 缺口已在本轮修正；尚未收到本轮修复的独立复审结论。

### 最终渲染策略：先验证实际 PTS，再使用帧计数

这次选择显式执行 CFR 前置条件，而不是把稀疏 VFR 插帧/冻结后冒充成功。`render_video` 在 retained holds + known fps 路径进入原子输出之前调用 `_require_cfr`：

- 用 ffmpeg `showinfo`、`-map 0:v:0`、`-fps_mode passthrough` 解码，读取**整数 PTS 和实际 timebase**，不信任 `r_frame_rate` 或平均帧率作为 CFR 证明。
- 对每个实际消费的 source span 及一帧宽邻接区间，要求至少两帧且相邻 PTS 严格递增、间隔与要求的有理数帧周期差不超过一个源 timebase tick。一个 tick 仅容纳 3753/3754 这类时间基量化，不能容纳丢帧。
- 变帧率/不匹配/无法验证直接 `FFmpegError`，不发布输出、不静默回落到会漂移的路径。正常 CFR 仍走累计帧分配；无留白/未知 fps 的既有 graph 不改。`build_render_args` 是纯参数构造器，直接运行其结果的调用者仍须执行相同前置验证；生产 `render_video` 已强制验证。
- 解码扫描当前为整条源视频，验证范围只覆盖选用 spans；增加一次视频解码及 showinfo 日志内存开销，未做性能标定。不新增 provider、配置或模型字段。

真实 VFR 回归生成 4 秒名义 25 fps 的视频：前 2 秒仅每五帧保留一帧，之后全保留。解码画面签名为 `0,5,10,…,45`，前部 PTS 间距 0.2 秒，`probe_frame_rate` 仍为 25。clip `[0,3]` 和 quote `[1.2,1.6]` 数学上产生 hold `[0.4,0.8]` / 总长 1.2 秒。修复前真实渲染成功（RED：没有抛错误）；修复后拒绝，不生成 output.mp4。这里验证的是**安全拒绝**，不是声称 VFR 输出同步通过。

E08 全片 PTS 检查发现未选用尾部异常：1425.862422→1425.945833→1425.904122 秒，有一处跳帧和一处倒退。它们不在本次选用 source spans 内；选用 spans 的真实 CFR 验证通过。未把整片坏尾部当成所有剪辑不能渲染，也未允许选用区间的异常漏过。

### 最终音频 oracle：真实解码端点与负控

首轮 60 ms inset 仅检查窗口内部内容，不能证明端点；该条结论已撤回。最终 fixture 为 9 秒 CFR 源，quote 位于源帧 `[60,75)` / `[180,195)`，它们不出现在窗外 baseline 播放；旁白为 1.513 / 1.017 / 1.019 秒。第一处仍跨 baseline 切点，密集版本仍有 40 条微片段。真实 `mix_audio` 双遍流程及 `render_video` 均执行，但此专项固定 duck_db=0、hold_gain_max_db=0，去掉 gain envelope 对源信号起止识别的干扰；既有 audio 测试继续验证 ducking/hold gain 行为。

最终端点测量将输出 PCM 按 96 样本（2 ms）分箱，联合拟合五种正余弦信号，按稳健内部幅度识别每个 quote 和后续旁白的解码 onset/end；检查窗两侧额外各 150 ms，能看到过早开始和延长尾巴。**2 ms 测量分辨率不加进容差**，仍严格比较一帧 + 1/48000 秒。内容/串音 inset 检查保留。

| fixture | 440 Hz 解码起止 | 660 Hz 解码起止 | 1200 Hz 旁白起止 | 1400 Hz 旁白起止 |
|---|---|---|---|---|
| 25 fps 跨切点 / 40 微片段 | 1.513–2.113 | 3.131–3.729 | 2.113–3.129 | 3.731–4.747 |
| 24000/1001 跨切点 | 1.513–2.139 | 3.157–3.781 | 2.139–3.157 | 3.781–4.799 |

25 fps 计划窗为 1.513–2.113 / 3.130–3.730；NTSC 为 1.513–2.138625 / 3.155625–3.781250。最大解码端点误差 **1.750 ms**，小于原容差。独立负控实际生成并解码 ALAC：期望 440 Hz 区间 `[1,2.2]`，分别生成 `[1.05,2.25]`（晚 50 ms）、`[.95,2.15]`（早 50 ms）、`[1,2.15]`（只提前终点 50 ms）。原 inset 对三种都通过，新端点 oracle 对三种都拒绝。

### Round 1 验证

- VFR RED：`uv run pytest tests/test_render_hold_alignment_media.py -k sparse_vfr -q --basetemp=.superpowers/sdd/2026-11-25-original-audio-hold-alignment/scratch/round1-red-vfr`：1 failed（DID NOT RAISE）、6 deselected。
- 负控 RED：同文件 `-k endpoint_oracle`、basetemp `scratch/round1-red-oracle`：3 failed（DID NOT RAISE）、7 deselected。
- 最终媒体 GREEN：同文件 `-q`、basetemp `scratch/round1-green-oracle`：10 passed，8.74 秒。
- timeline/audio/video/media 四文件，basetemp `scratch/round1-targeted-final`：**250 passed、22 skipped**，8.74 秒。
- 首次全量：8 failed、4232 passed、61 skipped；八个 orchestration 测试使用空壳媒体并伪造其余 IO，没有伪造新增 PTS 检查。仅在已有 `_stub_mix_audio_ffmpeg` 里补对应媒体 IO stub；真实前置验证由真实媒体回归覆盖，没有改生产守卫绕过空壳。
- 最终 `uv run pytest tests/ -q --basetemp=.superpowers/sdd/2026-11-25-original-audio-hold-alignment/scratch/round1-full-final`：**4240 passed、61 skipped、1 既有 SDK warning**，36.91 秒。十项新媒体/负控均实际执行。

下方首轮数据是保留的原始 E08 审计证据，不是本轮重新生成的高质量成片或听感验收。未作人工试听、未宣称准确率、未覆盖生产产物。

## 结论

- 合成媒体的六项回归实际执行并通过：25 fps、24000/1001 fps 跨基准切点，以及 25 fps 下额外 40 条微片段；每种分别解码检查音频与画面。
- E08 八处计划引用全部审计，**六处保留、两处撤销，八处全部保留的验收目标未达成**。六处保留窗的数学对白覆盖率均为 100%，独立音频校验全部接受原始 VoiceTrack。
- 八处真实源视频区间均成功解码，帧数符合预期，分别保留画面与 PCM 摘要。源视频、配置、script、dialogue、voice JSON 和 13 个缓存 MP3 共 18 份输入，前后 SHA-256、字节数、mtime_ns 全同。
- 没有人工试听；不据此宣称听感、对白识别准确率或稿件事实准确率通过。

## 合成媒体及实际发现的生产偏差

源片是 64×64、8 秒 CFR 视频：Y 值 `16 + N` 唯一标识每个源帧；源音频在两段引用区间内分别为 440 / 660 Hz。旁白是实际生成的 48 kHz PCM，时长 1.013 / 1.017 / 1.019 秒，分别为 1000 / 1200 / 1400 Hz。这些音频不调用 TTS、不联网。

两处 hold 原值 0.4 / 0.6 秒；引用分别为源帧 `[30,60)` / `[120,135)`。25 fps 时工作窗口为 `[1.013,2.213]`、`[3.230,3.830]`，后续旁白落点 2.213 / 3.830 秒；总长 4.849 秒。NTSC 时引用长度为 1.25125 / 0.625625 秒；工作窗口为 `[1.013,2.26425]`、`[3.28125,3.906875]`，总长 4.925875 秒。非密集场景的第一处窗口跨越基准剪辑切点。

测试通过真实 `mix_audio`（含单窗测量、双遍响度处理、编码后体检）和 `render_video`（含 ASS 烧字、mux）输出临时媒体。采用 ALAC 和无损 x264 避免把有损压缩噪声误认作时间错误。

检查内容：

1. 整个引用窗口内部的指定音调幅度 >0.04，其他引用音调及三种旁白音调 <0.002。
2. 后续旁白落点前 50–10 ms 的对应音调 <0.003，落点后 10–50 ms >0.04。短窗采用联合正弦/余弦最小二乘分离频谱泄漏；这是信号检查，不是听感检查。
3. 引用的**每个源帧**按原顺序出现在输出，检查开始与结束 PTS、最后一帧结束时间。容差固定为 **一帧 + 1/48000 秒**：25 fps 为 0.040020833 秒，NTSC 为 0.041729167 秒，没有因失败扩大。
4. 解码音轨总长与 Timeline 相差 ≤0.001 秒（既有参数的毫秒序列化边界），旁白原始时长不吸附帧格。
5. 音频独立校验接受延长窗口及原 VoiceTrack；手改源映射撤销对应窗，提前旁白同时破坏两个窗的真实边界时撤销两个窗；延迟使用最终 offsets 2213 / 3830 ms。

**RED 发现：** Task 2 的 Timeline 数学坐标连续，但 render 对拆分片段独立 `trim`，非整帧旁白端点让片段逐段向上取帧。第二引用完整序列从 3.280 秒开始，比计划 3.230 秒晚 **0.050 秒**，超出 0.040020833 秒上限。额外 40 个微片段回归又揭示 concat 对单帧片段推导时长不足：最后画面结束 4.600 秒，较 Timeline 4.849 秒短 **0.249 秒**。

**最小生产偏差修复：** 本任务原计划仅测试/文档，实际额外修改 `render/video.py::build_render_args`。仅当存在 hold_windows 且传入已知 frame_rate 时：

- 按累计输出边界 `ceil(end×fps) - ceil(start×fps)` 分配帧数，复用 planner 的 ULP 纠正，不逐段累加取整；零帧微片段省略。
- 从实际源起点以 9 位小数 trim，再按分配帧数截取；引用整数帧跨度保留全部引用帧。
- 各片段及最终 concat 后用 `N/(fps*TB)` 重建 CFR 时钟。最终重建避免单帧片段造成时间戳收缩。
- 没有冻结/黑场填充、没有调整 MP3 速度、没有修改音频校验及阈值。无 hold / 未知 fps 保留原 graph。

窗外的数学映射仍由 Task 2 保留；实际离散画面无法精确切在 MP3 非整帧端点，本分支按累计输出帧格采样，边界画面可有一帧量化差。这一验证以 CFR 为前提，未验证任意 VFR、源帧相位及任意手改 Timeline。音频原声 trim 仍按毫秒参数执行。

## E08：真实素材离线回放

输入根目录 `/Users/portz/js/10min_anime/work/seitokai`，源视频取 project.yaml 的 E08 video 字段。MP3 相对路径解析到该 PRIMARY 项目的 `04_voice/E08`。只在内存副本中改为绝对路径供读取，磁盘 voice JSON 没有修改。

- ffmpeg / ffprobe：9.0.1，macOS，libass / libx264 可用。
- 视频时长 **1426.003125 秒**，帧率 **24000/1001**。
- 原计划时间轴（未对齐、未撤销）：232.944000 秒，其中 hold 21.000000 秒；八处旧覆盖率全为 0。
- 新时间轴：**230.128833333 秒**，hold **18.184833333 秒**，41 个 segments。
- 音频独立检查：6/6 接受，0 条音频校验 warning；原始 VoiceTrack 的 hold_after 不改。
- 临时低清全片预览：视频 **5518 帧、230.146583 秒、24000/1001 CFR**；音轨 **230.133979 秒、48 kHz**。视频相对 Timeline +0.017750 秒，音频 +0.005146 秒；音频解码/编码时长量化没有伪装成精确 sample 相等。

时间单位均为秒；source 是实际播放源 span，不是仅引文字幕范围。所有 hold_index 为 0。

| beat / 引文 | 同集授权 clip | 对白区间 | 实际 source | 新窗口 | 原→新静音 | 覆盖 / 校验 |
|---|---|---|---|---|---|---|
| beat1 就是出轨！ | 812.3–828.3 | 824.595–825.846 | 824.573750–827.576750 | 7.944000–10.947000 | 3→3.003000 | 100% / 接受 |
| beat2 那可真是… | 186.2–210.732 | 208.730–210.732 | 无 | 无 | 2.5→0 | 0% / 撤销 |
| beat3 我都装四袋了说 | 382.2–404.7 | 402.173–404.676 | 402.151750–404.695958 | 66.699000–69.243208 | 2.5→2.544208 | 100% / 接受 |
| beat4 会长启动姊姊模式了 | 540.8–582.854 | 579.600–582.854 | 无 | 无 | 2.5→0 | 0% / 撤销 |
| beat5 鸡…是我害的吗 | 637.2–687.5 | 655.927–658.679 | 655.905250–658.699708 | 111.915208–114.709667 | 2.5→2.794458 | 100% / 接受 |
| beat6 我们都是工作伙伴耶 | 918.2–948.7 | 929.950–931.702 | 929.929000–932.932000 | 161.533667–164.536667 | 3→3.003000 | 100% / 接受 |
| beat7 就是又冷又寂寞的意思 | 1229.75–1268.85 | 1238.008–1241.512 | 1237.986750–1241.531958 | 191.464667–195.009875 | 2.5→3.545208 | 100% / 接受 |
| beat8 那就打扰了 | 1383.7–1419.7 | 1389.409–1392.663 | 1389.388000–1392.682958 | 215.313875–218.608833 | 2.5→3.294958 | 100% / 接受 |

两处撤销原因均为「完整对白及帧边界不在本节点同集 clip 授权内」：

- beat2 外扩需要 `[208.708500,210.752208333]`；超过 clip 末端 **0.020208333 秒**。向内 clip 末端为 210.710500，会丢对白 **0.021500 秒**。
- beat4 外扩需要 `[579.579000,582.873958333]`；超过 clip 末端 **0.019958333 秒**。向内 clip 末端为 582.832250，会丢对白 **0.021750 秒**。

没有为凑八处而扩大 clip、截掉对白或放宽授权。审核脚本把「八处全保留」失败与「八处审计完成」区分；首次运行的目标断言确实失败，最终仍明确报告 retained=6。

### 源解码和输出检查

保留窗的 source 原声由真实 `build_mix_args` 的原声 concat 分支解码，与整集独立解码后按源区间取出的 PCM 比较。允许 ±480 样本内搜索**测量**相位，不改变产品时间；记录最佳 lag 及相关系数。frame count 是实际解码计数；两处撤销窗计的是外扩需求 span，**不是声称已播放**。

| beat | 实际/预期源帧 | 源 PCM 样本 | 输出窗 PCM 样本 | 波形 lag 样本 | 波形相关系数 | 预览窗起/止误差 ms | 低清帧 MAE (8-bit) |
|---|---|---|---|---|---|---|---|
| 1 | 72/72 | 144144 | 144144 | -71 | 0.999997091 | +22.291667 / +22.291667 | 13.170486 |
| 2 | 49/49 | 98098 | 无 | 无 | 无 | 无 | 无 |
| 3 | 61/61 | 122122 | 122122 | -33 | 0.999980467 | +34.333333 / +34.333333 | 11.550820 |
| 4 | 79/79 | 158158 | 无 | 无 | 无 | 无 | 无 |
| 5 | 67/67 | 134134 | 134134 | -32 | 0.999962985 | +29.958333 / +29.958333 | 9.538619 |
| 6 | 72/72 | 144144 | 144144 | +60 | 0.999813131 | +2.708333 / +2.708333 | 11.510764 |
| 7 | 85/85 | 170170 | 170170 | +28 | 0.999652111 | +18.291667 / +18.291667 | 3.343824 |
| 8 | 79/79 | 158158 | 158158 | +69 | 0.999793770 | +26.250000 / +26.250000 | 4.593829 |

真实波形最大 |lag| 71 样本 = **1.479167 ms**，这是实际观察到的偏差，**不能宣称一音频采样精度通过**。原声分支仍逐段毫秒 trim，重采样及累计量化参与；本任务没有调整 audio.py。低清预览比较的是候选帧窗的最小 MAE（源直缩 16×9 对输出 160×90 再缩 16×9，且输出含烧字和有损编码）；它是定位辅助，不是逐像素相等证明或准确率评估。严格逐帧签名和 timing 验证来自无损合成媒体。

### 输入身份与证据

所有前后输入身份及八处 source PCM/画面 SHA-256 完整记录在工作树 scratch 的 `E08.audit.json`；其中包含 13 个 MP3 的完整路径与 hash，source span 原始数值以及两处拒绝原因。

| 输入 | 字节数 | SHA-256（前后相同） |
|---|---:|---|
| 源 E08 MP4 | 353598366 | `b64c6635c65301b928552c343f45be8aa5c09e0e228edbd4826c56e78cafaf6e` |
| project.yaml | 4895 | `cb6a47228b8c1c526298e5a45bd760f518b6a580ea916b9538198de96c075ed1` |
| E08.script.json | 23612 | `174ca1e36b3fb9419ef0e3d34e9de832e019aecc05de8f7aa24050b4bd377dd4` |
| E08.dialogue.json | 143921 | `d008dad08f6301974e30457651d14ccd461d3afe609a81672503d3ef8f7cd44a` |
| E08.voice.json | 5258 | `f6f25923cf2b90f45af6ce81d9d248e82d2299cbaa88e4f347d53170078e7d66` |

证据目录：`.superpowers/sdd/2026-11-25-original-audio-hold-alignment/scratch/`：
`audit_e08.py`、`E08.audit.json`、`E08.timeline.json`、`E08.origin.f32`、`E08.source.f32`、`E08.mixed.m4a`、`E08.ass`、`E08.preview.mp4`。所有输出只在该 worktree；没有覆盖生产成片。

## 执行记录

在该 worktree 中执行：

- 基线 `uv run pytest tests/test_render_timeline.py tests/test_render_audio.py -q`：190 passed、2 skipped。
- 首次正确构造的媒体 RED：第二处 quote 晚 50 ms；随后密集微片段 RED：总画面短 249 ms。
- 修复后 `uv run pytest tests/test_render_hold_alignment_media.py -q`：6 passed，7.56 秒。
- `uv run pytest tests/test_render_timeline.py tests/test_render_audio.py tests/test_render_hold_alignment_media.py -q`：199 passed、2 skipped，7.90 秒；六项新媒体测试全部执行，两个 skip 是既有 render 标记 limiter 用例。
- `uv run pytest tests/ -q --basetemp=.superpowers/sdd/2026-11-25-original-audio-hold-alignment/scratch/pytest-full`：**4230 passed、61 skipped、1 warning**，43.42 秒。警告为既有 google.genai Python 3.14 `_UnionGenericAlias` 弃用提示。
- `rtk uv run ruff check src/tenmin/render/video.py tests/test_render_hold_alignment_media.py tests/test_render_audio.py`：通过；`rtk git diff --check`：通过。
- `rtk proxy .venv/bin/python .superpowers/sdd/2026-11-25-original-audio-hold-alignment/scratch/audit_e08.py`：最终完成八处审计与实际源解码、预览，身份断言通过；八处全保留目标依然未达成。

uv 提示继承的 PRIMARY `VIRTUAL_ENV` 与 worktree 不一致，并明确忽略它；实际使用 worktree `.venv`。按用户要求没有独立审查子代理；本任务仅自审，不能将其说成独立全分支审查完成。
