# 免截图跨集自动识别 OP/ED 区间设计

日期：2026-12-22  
状态：聊天中的方向与分节设计已确认，本文待用户审阅  
范围：`tenmin run` 与 `tenmin import` 免参考截图的 OP/ED 自动检测、特征缓存与按侧写入策略

## 1. 背景与目标

目前项目定位 OP/ED 有两条路径：

1. **字幕启发式推断**（`src/tenmin/ingest/credits.py`）：依赖演职员关键词聚簇与片头无对白静区兜底。在硬字幕 OCR 认坏职员字、生肉 ASR 不转写演职员表、超长冷开场（>300 秒）或提前插入 ED（后接数分钟正片 C 段）的集数上容易漏检或误判。
2. **人工参考截图 + 音频对齐**（`src/tenmin/ingest/av_match.py`）：要求用户为每部番手动截取 `op.*` / `ed.*` 起点画面并配置或放入目录，存在人工准备门槛；同时搜索窗较窄（OP 300 秒、ED 180 秒），遇到长冷开场或长 C 段会漏检。

前期原型（`docs/poc/smart_oped_poc.py`）在本地 4 部真实番剧（共 15 集 MP4，均无内嵌容器章节）上完成了零截图、零字幕盲测：跨集音频调制特征对角线对齐不仅全自动检出了常规 OP/ED、4 分半钟冷开场后的 OP、提前 6 分钟播放的 ED（保留 5 分钟正片 C 段），还通过主曲聚类滤除了跨集共用的 50 秒剧中插曲，并拒绝了误混入的其他番剧单集与大结局剧情融合式 ED。每部番（3–4 集）首次检测总耗时约 5–7 秒。

本设计的目标是在保留现有手工配置与参考截图能力完全兼容的前提下，把「容器章节直读 + 免截图跨集音频主题曲自动检测」正式接入 `tenmin run` 与 `tenmin import`，实现开箱即用的智能 OP/ED 定位。

### 成功标准

- 用户不提供 `op_reference` / `ed_reference` 且未手填区间时，≥2 集同番正片即可自动检出共同 OP/ED 起止时间，无需手截参考图。
- 支持容器内嵌章节（MKV/MP4 Chapters）：若片源带有明确的 OP/ED 章节标记，单集即可直接提取区间。
- 支持追更场景：历史集音频指纹落盘缓存于 `work/<slug>/meta/audio-themes/`；后续单集追更（即使旧集源视频已从磁盘移走）也能与历史缓存比对识别，且 `tenmin run` 只写回本次运行的目标集，不触发历史集重跑。
- 准确处理特殊集：当全项目已跨集锁定 OP 与 ED 两首主曲，而某集确认缺少其中一侧（如无 OP 集或大结局融合式 ED）时，允许只写入检出的一侧；当样本不足未能锁定双侧主曲时，保守退回字幕推断，避免误关另一侧盲窗。
- 升级或开关 `credits.auto_detect` 不改变任何存量集的 `.config/` 阶段配置切片，老项目零无谓重跑。

## 2. 方案选择

采用：**独立音频主题曲模块 `src/tenmin/ingest/audio_themes.py` + `meta/audio-themes/` 轻量指纹缓存 + 统一优先级链接入 `run` 与 `import`。**

比较过的方案：

1. **独立 `audio_themes.py` + `meta/` 指纹缓存（采用）**：底层复用 `av_match` 的 8kHz 单声道 PCM 读取与 16 频带对数能量包络，上层独立负责容器章节解析、指纹缓存序列化、跨集对角线对齐、主曲连通聚类与微窗边缘精修。模块职责清晰，追更耗时 <2 秒，且 `import --dry-run` 可做到纯内存计算、零磁盘写入。
2. **塞进现有 `av_match.py` 且不建跨集缓存**：每次追更单集都要重新解码历史集首尾音频；若历史集视频已清理则退化为单集无法匹配，`av_match.py` 也会混杂两条不同的定位管线。
3. **引入外部指纹库（Chromaprint / librosa）或联网查询外部章节库**：增加原生二进制/重型科学计算依赖或外网可用性风险，而现有 `ffmpeg + numpy` 管线在实测中已达到同等精度且无新增依赖。

## 3. 架构与数据流

### 3.1 优先级链（按集、按侧）

在 `tenmin run`（`ingest` 前）与 `tenmin import` 中，OP 与 ED 按统一优先级解析：

1. **逐集手填区间**（`EpisodeConfig.op_range` / `ed_range`）：任一侧已填时整集保持人工配置，自动检测不介入、不覆盖。
2. **项目级默认区间**（`CreditsConfig.default_op_range` / `default_ed_range`）：任一侧在当前集生效时不写逐集区间，保留项目级统一调整能力。
3. **手工参考截图匹配**（`credits.op_reference` / `ed_reference` 或导入目录发现的 `op.*` / `ed.*`）：提供了参考截图的那一侧沿用现有 `av_match` 画面+音频管线；若截图匹配失败，保留失败结果，**不回落**到免截图自动检测或字幕推断（保持既有契约）。
4. **免截图自动检测**（未提供该侧参考截图且 `credits.auto_detect = True`）：
   - **4a. 容器章节直读**：先用 `ffprobe` 读取视频内嵌章节，命中合法 OP/ED 章节时直接采用（单集可用）。
   - **4b. 跨集音频主题曲对齐**：对章节未覆盖的侧，汇集当前可用集与 `meta/audio-themes/` 历史缓存指纹，做跨集音频自相似对齐与主曲聚类（≥2 集可用）。
5. **字幕启发式推断兜底**（`credits.find_credit_ranges`）：当只有 1 集且无容器章节、或跨集未能锁定双侧主曲导致不写入 `project.yaml` 时，`ingest` 阶段照常走既有字幕盲窗与关键词聚簇推断。

### 3.2 配置项与配置切片约束

`CreditsConfig`（`src/tenmin/config.py`）新增 1 个布尔开关：

```python
auto_detect: bool = True
```

- 默认开启（`True`）；用户可在 `project.yaml` 中设 `credits.auto_detect: false` 关闭免截图自动检测（关闭后手工参考截图与字幕推断仍照常工作）。
- `src/tenmin/config_slices.py` 将 `"credits.auto_detect"` 加入 `EXCLUDED`（与 `op_reference` / `ed_reference` / `op_length` 同级）：它只决定是否把识别出的区间补写进 `EpisodeConfig`，本身不改变已定区间的 `ingest` 行为；排除后升级版本或切换该开关不会使存量 `.config/E{NN}.ingest.json` 失效。

## 4. 算法与缓存设计（`src/tenmin/ingest/audio_themes.py`）

模块分纯计算层与媒体/缓存 IO 层，无新增第三方依赖（仅用标准库 + `numpy` + 现有 `ffmpeg` / `av_match` 封装）。

### 4.1 容器章节探测（`probe_chapters`）

- 调用 `ffprobe -v error -print_format json -show_chapters <video>`（复用 `ffmpeg.capture_run` 与 `PROBE_TIMEOUT_SECONDS`）。
- 标题匹配（NFKC 归一化 + 忽略大小写，要求完整词边界以避免误中 `Shop` / `Stop` / `Red` / `Bed` 等普通单词）：
  - OP：`^(?:op|opening(?:\s+credits)?|オープニング|片[头頭](?:曲)?)(?:\s*[0-9a-z]*)?$`
  - ED：`^(?:ed|ending(?:\s+credits)?|エンディング|片尾(?:曲)?)(?:\s*[0-9a-z]*)?$`
- 合法性过滤：区间长度须在 `[30.0, 150.0]` 秒内，夹紧到 `[0.0, duration]` 后 OP 起点须 `< min(duration * 0.5, 600.0)`，ED 终点须 `> max(duration * 0.5, duration - 600.0)`；同侧命中多段时取首段 OP / 末段 ED。
- 单侧章节确认条件：若文件同时标出合法 OP 与 ED 章节，或标出一侧 OP/ED 章节且文件含 ≥3 个章节并带有明确正片章节名（如 `Part A` / `Part B` / `Aパート` / `Bパート` / `本編` / `アバン` / `Preview` / `次回予告`），视为该容器具备完整章节编目，未标出的一侧算确认缺席；孤立单章节标签不单独触发单侧写入。

### 4.2 搜索窗与特征缓存（`meta/audio-themes/E{NN}.json`）

- **片长下限与搜索窗**：
  - `duration < 180.0` 秒的短视频跳过跨集主题曲检测（非标准正片长度）。
  - 常规正片（`duration >= 840.0` 秒）：片头搜索窗 `[0.0, min(420.0, duration))`（前 7 分钟，覆盖超长冷开场），片尾搜索窗 `[max(0.0, duration - 420.0), duration)`（后 7 分钟，覆盖提前播放 ED + 长 C 段）。
  - 短泡面番（`180.0 <= duration < 840.0` 秒）：片头窗取 `[0.0, duration * 0.45)`，片尾窗取 `[duration * 0.55, duration)`，保证首尾搜索窗永不重叠。
- **特征提取**：复用 `av_match.read_pcm`（8kHz 单声道 `s16le`）与 `av_match.audio_envelope`（10 帧/秒 × 16 对数频带能量）。单集提取两段共最多 14 分钟音频，耗时约 0.8–1.2 秒。
- **缓存格式与新鲜度**：
  - 路径：`work/<slug>/meta/audio-themes/E{NN}.json`（每集约 15–20 KB），写入统一走 `tenmin.atomic.write_text`。
  - 字段：`schema_version`（`1`）、`episode`、`video_size`、`video_mtime_ns`、`duration`、`head_start`、`head_frames`、`head_b64`、`tail_start`、`tail_frames`、`tail_b64`（矩阵转小端 `float16` 字节 → `zlib.compress` → ASCII `base64`）。
  - 命中与容错：源视频在磁盘存在时，要求 `schema_version == 1` 且 `video_size`、`video_mtime_ns` 一致才复用，否则重提并更新缓存；**源视频已不在磁盘时**，只要缓存 JSON 结构与数组形状合法，仍作为**只读历史参考集**参与跨集比对；缓存损坏（JSON/base64/zlib/维度异常）时忽略该缓存，有源片则重提、无源片则跳过，绝不中断管线。

### 4.3 跨集音频对齐、主曲聚类与边缘精修

1. **粗粒度时变调制块（Patch）**：以 `1.0s`（10 帧）为窗、`0.5s`（5 帧）为步长切片；**每个窗内对 16 个频带分别减去各自窗内时间均值**后再扁平化做 L2 归一化，能量范数 `< 1e-3` 的静音/稳态底噪窗置零。这样两集共同静音的相关度恒为 `0`，只有旋律和节奏包络一致的片段才会产生高余弦相似度。
2. **对角线连续匹配搜索**：对任意两集 $(A, B)$ 的归一化块矩阵算余弦相似度矩阵 $S = P_A P_B^\top$，遍历恒定时间偏移对角线 $k = j - i$：经 3 步滑动均值（阈值 `>= 0.50`）寻找持续时长在 `[55.0, 130.0]` 秒内且原始均值相似度 `>= 0.58` 的最佳斜线段。
   - **片尾固定尾卡防污染**：在 ED 侧，若两集检出段距各自片尾的距离差 `< 1.0` 秒（同距贴片尾，常见于固定时长的下集预告 BGM 或赞助商底卡）且平均相关度 `< 0.75`，若该集合存在非同距高置信配对则剔除弱同距段，防止把片尾预告误当成 ED。
3. **主曲连通聚类（`select_dominant_theme_pairs`）**：将同侧所有候选配对做并查集连通聚类——同一集上的两个检测区间重叠时长占较短区间 `>= 50%` 即归入同一簇。计算每簇总权重 $\sum (\text{score} \times \text{duration})$，只保留总权重最高的主曲簇（权重相同时依次按覆盖集数、平均相关度决胜）。该步直接滤除某两集偶然共用的 50–60 秒剧中插曲或高潮 BGM。
4. **单集共识与微窗边缘精修（`refine_audio_edges`）**：
   - 主曲簇覆盖 ≥2 集时，标记该侧主曲已锁定（`op_locked = True` / `ed_locked = True`）。
   - 对簇内每一集，按配对相关度加权取起点与长度中位数，得到粗区间。
   - 以最佳配对集为参考，补偿粗窗半窗偏移（`5` 帧 = `0.5s`），用 `0.3s`（3 帧）微窗按 `0.1s` 步长向内收缩首尾边界，直到连续 2 帧微窗余弦相似度 `>= 0.65`，消除粗滑窗带来的 0.5–1.5 秒首尾外溢，最终夹紧到 `[0.0, duration]`。

## 5. `tenmin run` 与 `tenmin import` 接入规则

### 5.1 单侧与成对写入判据

因为 `EpisodeConfig.op_range` / `ed_range` 一旦写入任意一侧，`ingest` 的 `in_credit_window` 就会进入手填区间模式并关闭另一侧盲窗，写入判据必须区分「确认缺席的特殊集」与「样本不足」：

- **成对写入**：OP 与 ED 两侧均获得合法区间（经 `round_range` 向下取整到整秒后仍满足 `0 <= start < end <= duration` 且 `op_end <= ed_start`）→ 同时写入 `op_range` 与 `ed_range`。
- **受控单侧写入**：仅一侧获得合法区间、另一侧为 `None` 时，**当且仅当**满足以下任一确认条件才只写入检出的一侧（另一侧保持 `null`）：
  1. 容器章节已满足 4.1 的完整编目确认条件，明确只有这一侧；
  2. 跨集音频检测在全项目范围内已**同时锁定 OP 主曲与 ED 主曲**（`op_locked and ed_locked`），说明常规双曲模板已确立，仅当前集确无另一侧共同主题曲（例如跳过 OP 的叙事集，或大结局剧情融合式 ED）。
- **样本不足不写**：若只有 1 集且无章节，或全项目仅锁出一侧主曲（如总共 2 集且每集换不同 ED 导致 `ed_locked == False`）且另一侧也无有效来源，则**两侧都不写**，保留 `op_range: null, ed_range: null`，交由 `ingest` 字幕推断兜底。

### 5.2 `tenmin run` 行为（`pipeline.py`）

- 在 `run_pipeline` 写阶段配置切片前（当 `stages` 含 `"ingest"` 时）执行 `auto_match_credits(cfg, target_numbers)`：
  1. 若 `default_op_range` / `default_ed_range` 任一非空，直接跳过。
  2. 先对所有 `has_source` 的已登记集（不限于 `target_numbers`）以及 `meta/audio-themes/E*.json` 中的历史集收集可用指纹：当 `credits.auto_detect` 开启且存在缺少参考截图的侧时，为磁盘上存在的已登记视频读取或生成 `meta/audio-themes/E{NN}.json` 缓存（哪怕只有 1 集也先把缓存建好，方便下次追更第 2 集时直接比对）。
  3. **只修改本次运行的 `target_numbers` 中 `op_range` 与 `ed_range` 均为空的集**；已跑过的非目标历史集只提供参考指纹，绝不回头改写其 `project.yaml` 配置。
  4. `_write_credit_ranges` 扩展为接收 `op_range: tuple[float, float] | None` 与 `ed_range: tuple[float, float] | None`（至少一个非 `None`），只向 YAML 写入非 `None` 的键，写入前再次校验磁盘上该集两字段均为空。
  5. 写入成功后打印清晰摘要（标明来源为「章节」/「跨集音频」/「截图+音频」，单侧写入时注明另一侧未检出共同主题曲），并重新 `load_project`；若因单集样本不足或单侧未锁定而未写入，仅在配置了截图却失败、或 ≥2 集仍未能锁定时给出简短提示，单集无截图首次运行时安静交由字幕推断（不刷多余报错）。

### 5.3 `tenmin import` 行为（`importer.py`）

- **严格守住 `--dry-run` 与取消确认零写入契约**：
  - `build_import_plan` 全程只读：读取已有的 `meta/audio-themes/E{NN}.json` 与项目内已登记集的缓存/音频，对本次待导入视频在**内存**中计算章节与首尾包络并保存在 `ImportPlan` 内部，**绝不在用户确认前向 `meta/` 写任何文件**。
  - 用户确认导入（或 `--yes`）进入 `apply_import_plan` 后，先把本次内存算好的新集指纹原子落盘到 `meta/audio-themes/E{NN}.json`，再调用 `register_episode` 写入 `project.yaml`，使随后紧接着启动的 `run_pipeline` 直接命中缓存、不重复解码音频。
- **`register_episode` 契约扩展**：新增关键字参数 `allow_single_range: bool = False`（默认 `False` 保持既有调用方与单测「只传一半抛 `ValueError`」行为不变）；`apply_import_plan` 在满足 5.1 受控单侧写入条件时传 `allow_single_range=True`。
- **预览展示（`RangePreview` / `render_preview`）**：
  - `op_source` / `ed_source` 取值扩展为 `"av"`（画面+音频）、`"chapter"`（容器章节）、`"audio"`（跨集音频）、`"subtitle"`（字幕推断）。
  - `RangePreview.write` 类型扩展为 `tuple[tuple[float, float] | None, tuple[float, float] | None] | None`（非 `None` 时至少一侧非 `None`）。
  - 当某侧未配截图且免截图检测**未能锁定该侧主曲**（如单集导入无章节且无历史缓存，或全剧每集换曲导致该侧未锁定）时，该侧平滑回退到 `track.op_range` / `track.ed_range`（`"subtitle"`），与既有导入体验完全一致；反之，若跨集已同时锁定双侧主曲而仅当前集未检出某一侧，该侧保持 `None`（来源标为 `"audio"`、不回退字幕推断，避免把特殊集片尾剧情对白误推成 ED），触发受控单侧写入并在预览中明确显示 `将写入单侧区间：op_range [38.0, 129.0]（本集未检出共同 ED，ed_range 保持为空）`。

## 6. 错误处理与源码卫生

- **媒体探测/解码容错**：单集 `ffprobe` 章节探测或 `ffmpeg` PCM 解码抛 `FFmpegError` / `OSError` 时，仅将该集对应侧标为未检出并记录原因，其余集照常比对；`FFmpegBinaryError`（`ffmpeg_path` / `ffprobe_path` 可执行文件不存在）照旧原样外抛，绝不静默吞掉配置错误。
- **异片混入防护**：若某集视频与同项目其他集完全无共同主曲（如误把别的番剧集数拷进目录），主曲聚类后该集在 OP 与 ED 主曲簇中均无配对（两侧均为 `None`），自动跳过写入并提示未检出共同主题曲，绝不强行套用其他集的时间戳。
- **遵守仓库源码卫生测试（`tests/test_source_hygiene.py`）**：
  - `src/` 下不使用 `assert`（不变量检查用显式条件判断抛 `ValueError`）。
  - 所有文件写入统一走 `tenmin.atomic.write_text` / `write_text_if_changed`，文本读取显式带 `encoding="utf-8"`，不使用裸二进制 `open()`（特征数组用 `base64` 存入 UTF-8 JSON）。
  - 注释只解释设计与业务原因，不写行号交叉引用或任务代号。

## 7. 测试计划

1. **单元测试 `tests/test_audio_themes.py`（默认全量运行，无需真实番剧）**：
   - 容器章节解析：标准 OP/ED 标题识别、防误判词边界（`Shop`/`Stop`/`Red` 拒绝）、时长与位置越界过滤、完整章节编目 vs 孤立单章节判定。
   - 合成包络对齐与边缘精修：不同冷开场偏移（如 E01 在 `5s`、E02 在 `275s`）的 90 秒合成调制包络精准检出起止；共同静音段相关度为 0 不误配；片尾同距短尾卡防污染；`select_dominant_theme_pairs` 在「3 集 90 秒真 ED + 2 集 55 秒共用插曲」下准确选出真 ED 并令缺席的大结局集返回 `None`。
   - 缓存读写与追更回退：命中缓存跳过解码、视频 `mtime_ns`/`size` 变化失效重提、源视频删除后只读复用历史缓存、损坏缓存自愈不崩。
   - 短视频边界：`duration < 180s` 跳过、`180s <= duration < 840s` 首尾搜索窗按 45%/55% 分割不重叠。
2. **管线与导入集成测试（`tests/test_pipeline.py`、`tests/test_importer.py`、`tests/test_config_slices.py`）**：
   - `credits.auto_detect` 进 `EXCLUDED`，切换开关与旧切片逐字节一致。
   - 优先级链验证：手填 > 项目默认 > 参考截图（截图失败不回落 `audio_themes`）> 章节 > 跨集音频 > 字幕推断。
   - 追更行为验证：先跑 E01 生成 `meta/` 缓存，再单集跑 `--episode 2` 时只写回 E02 的 `project.yaml`，E01 配置与产物不被触碰。
   - 单侧写入判据：`op_locked and ed_locked` 时特殊集允许单侧写回；仅单侧锁定（`op_locked and not ed_locked`）时拒绝单侧写回；`register_episode` 默认仍拒绝半边区间，`allow_single_range=True` 才允许。
   - `import --dry-run` 与取消确认时 `meta/audio-themes/` 零文件写入；确认导入后直接复用内存计算好的缓存。
3. **本地合成媒体 IO 回归（标 `@pytest.mark.render`）**：
   - 用 `ffmpeg` `lavfi` 生成带章节元数据与合成多频段音轨的短视频，端到端验证 `probe_chapters` 与音频特征提取。
4. **文档同步**：
   - 实现完成后同步更新 `AGENTS.md` 中 `config.py`（`CreditsConfig` 字段说明）、`importer.py` 与 `pipeline.py` 的对应段落，并清理前期临时探针 `docs/poc/smart_oped_poc.py`（或按用户意愿处置）。

## 8. 范围之外

- 单集无内嵌章节、无参考截图且无同番历史缓存时的纯单集 OP/ED 音频盲猜（单集内部无法仅靠音频区分主题曲与剧中插曲，仍走既有字幕推断或手工配置）。
- 同一项目目录横跨多季换 OP/ED 时同时提取两套以上不同主题曲（当前主曲聚类锁定项目内占比最高的一套主 OP/ED；换曲集若未命中主曲则留空不误填，多季分曲留待后续按集号连续性扩展）。
- 自动截取或保存画面帧用于视觉二次校验。
