# 《引线简报》内闭环独立评审与确定性审计协议（Step 2–4 参考）

> **加载时机**：完成 `--stage script` 准备内闭环审稿前，以及 `--stage audio` / `--stage all` 验收交付前读取；质量标尺见 `docs/yinxian_brief_charter.md`。

---

## 一、Antigravity 内闭环多轮独立评审协议（提交制片人前必做）

### 1. 设计目标与隔离原则
- **目标**：把绝大多数事实、算术、口播、分镜、读音与合规问题在 Antigravity 内闭环消灭，减少制片人高频手动复制粘贴给外部网页端 AI 审稿的摩擦。
- **上下文隔离原则**：主智能体不能“自己审自己”。每一轮评审与复核，必须派出**全新、只读的独立子智能体**，直接阅读 `script.json`、`briefs/t*_brief.json`、`review_pack.md` 及对应一手归档原文，不继承主智能体写稿时的自我辩护上下文。
- **诚实边界**：纯文本子智能体无法真正“听到”TTS 实际语音声调，因此读音核查仅覆盖**词典标准读音、多音字风险标注与同音替字合规性**；即便对单句 `.wav` 使用自动转写（含 `audio_audit.json` 的无声调拼音 ASR）或工具读取，也仅能辅助排查吞字/错词，**不能可靠验证中文纯声调差异**（如 `少子化` 的 `shǎo`/`shào`），纯声调确认与停顿验收仍须在 Step 3 通过 30 秒人耳抽听闭环。

### 2. 三大专业评审视角（默认并行派出 3 个只读子智能体）

| 评审角色 | 必查清单 | 对应文件输入（仓库相对路径） |
| --- | --- | --- |
| **A. 事实、口径与算术核查官** | ① 每句硬事实与数字是否逐一落地一手原文（零库外编造）；② 所有加减、人数拆分、倍数、占比、汇率与时间跨度显式复算；③ 官方通报 / 媒体调查 / 专家观点主语不越界；④ 72h 触发点、防冷饭 `delta_fact`、海外信源 `restricted_visual_sources` 合规；⑤ **章内引文相关性与旧案准入**：核对章内每条引文是否紧扣本章核心议题，严禁混入跨省跨行业跨机理的媒体文末盘点式旧案，主卡标题与口播发生地必须严格一致；⑥ **图卡日期口径一致性**：核对 `visual_cards` 的 `subtitle` 与 `source_attribution` 发布日期无矛盾（防 `2026-12-29` vs `2025-12-29` 跨年笔误）。 | `data/studio_episodes/<ep>/video/script.json`、`data/studio_episodes/<ep>/briefs/t*_brief.json`、`data/studio_episodes/<ep>/video/review_pack.md`、`data/brief_live/`（一手归档原文）、`profiles/yinxian_brief.yaml`、`docs/yinxian_brief_charter.md`、`.agents/skills/reference-video-production/references/sourcing_and_compliance.md` |
| **B. 广电主编与口播编辑** | ① 严抓末尾自写生硬结语（悬念/点评/反问/升华腔，宁留事实自然收束）；② **宪法深度与反纯通稿清单**：对照 `docs/yinxian_brief_charter.md` 与 `editorial_depth_warnings`，核查真实人物/机构原话直引覆盖率（剔除 `“两新”`/`“一函两书”` 等短术语引号）、微观算账切口及全期纯单边官方通稿 ≤ 2 条；③ 逐条复核 `ai_slop_warnings` 四维去味告警（高频悬浮词与 `不仅…而且…` 对称堆砌、句长方差过低 `CV<0.22`、连续四字格堆砌、结尾反问/升华腔），对照 `broadcast_craft_and_storyboard.md` 真人新闻黄金正反对照表逐项改实，同时严防矫枉过正滑向营销号油腻口水；④ 严抓电报体缩句（如 `当班15人`）、固定词组拆断（如 `交易行为`）、短字挤压卡顿（如 `过利息这关`）；⑤ 商誉风险与 `chapters[].label`（5–8 字）/`title` 完整清晰度。 | `data/studio_episodes/<ep>/video/script.json`、`data/studio_episodes/<ep>/video/review_pack.md`、`docs/yinxian_brief_charter.md`、`.agents/skills/reference-video-production/references/broadcast_craft_and_storyboard.md` |
| **C. 分镜卡切与读音质检官** | ① 防提前切卡、多事件拆组与同组原子性：显式 `tts_group` 须控制在 **`<= 2` 句且 `<= 70` 字**（防配音波动与 >18s 冻结卡），首句须与所绑文字卡强匹配（含 `context_clean` 及自动门禁未覆盖的 `editorial_clipping`、`<8` 字首句与红线卡前置铺垫），**章内切入新事件/新群体/新地点时（如 `03:33` 非师范生、`04:16` 都江堰）须核查已开新 `tts_group` 防漏切卡**，排查红线卡前 `<4.5s` 短卡防闪吸并风险，且同组不混绑多信源；② `news_photo` 须绑定正文 ≥300 字主报道源，并确认**非白底机构 Logo、非无关作者人像**；③ `highlight_quote` 是否逐字出自 `raw_text`、口播媒体与信源 100% 一致；④ **图卡与反拍平表格墙**：核查 `visual_cards.series` 扁平格式、`visual_card_warnings`（日期一致 + `highlight` 与首句 1:1 对齐），严禁将原始无表头统计表行直接塞入 `context_clean` 或 `editorial_clipping.highlight_quote`（须改配 `comparison_table` 图卡）；⑤ **防编造声调铁律**：严禁凭记忆臆断声调或错改标准音（记取 `吃空饷 kōng` 误判 `KONG4` 教训）；`qwen3_tts` 走 `config/tts_pronunciation.yaml` 的 `replacements:` 且自动剥离 `<字|PINYIN>` 标签，凡不在词典且未查证标准字典的多音词，只允许标“待查证/人耳复核”；同时扫描紧接中文名词的短英文缩写（如 `Hy模型`），确认 `spoken_text` 已按空格大写字母拆读（`H Y模型`）防音译误读。 | `data/studio_episodes/<ep>/video/script.json`、`data/studio_episodes/<ep>/briefs/t*_brief.json`、`config/tts_pronunciation.yaml`、`data/studio_episodes/<ep>/video/review_pack.md`、`docs/yinxian_brief_charter.md`、`.agents/skills/reference-video-production/references/broadcast_craft_and_storyboard.md` |

### 3. 多轮收敛流程（标准 2 轮，最多 3 轮）
1. **Round 1（首轮独立评审）**：默认并行派出以上 3 个只读子智能体，按统一格式返回分级问题清单：
   - `P0 阻断必改`（事实/算术错、合规风险、提前切卡、错改标准音、商誉隐患）
   - `P1 强烈建议`（生硬自写结语、电报体缩句、韵律卡顿、标题残缺）
   - `P2 可选微调`（措辞润色）
2. **主智能体定点修订**：逐条采纳修改或以一手原文驳回；将已确定的口径/取舍写入 `data/studio_episodes/<ep>/handoff/decisions.md` 防止来回拉扯；重跑 `--stage script --reuse-script` 刷新 `review_pack.md` 与 `01_script_review.md`。
3. **Round 2（全新上下文独立复核）**：派出**新的只读子智能体**对照最新 `script.json`、本轮改动与 `decisions.md` 复核：① 所有 `P0` 与采纳的 `P1` 是否真正关闭；② 修改是否引入新的断句、算术、读音或卡切回归。
4. **收敛与升级制片人**：
   - 收敛条件：`strict_editorial_eval` 阻断项 = 0，且复核子智能体无新增 `P0` 必改项 → 汇总评审纪要呈报制片人拍板。
   - 止损规则：若连续 2 轮在同一主观风格问题上分歧，停止内耗，直接把两版方案与权衡呈报制片人定夺。

### 4. 可复用子智能体派单提示词模板
```text
你是独立只读审稿员，本轮担任【事实、口径与算术核查官 / 广电主编与口播编辑 / 分镜卡切与读音质检官】。
禁止修改任何文件。请直接读取以下文件并逐条核查：
- 脚本：data/studio_episodes/<ep>/video/script.json
- 简报与审稿包：data/studio_episodes/<ep>/briefs/t*_brief.json、data/studio_episodes/<ep>/video/review_pack.md
- 一手归档与配置（按角色按需读取）：data/brief_live/（按 item_id 查原文）、profiles/yinxian_brief.yaml、config/tts_pronunciation.yaml
- 规范参考：.agents/skills/reference-video-production/references/broadcast_craft_and_storyboard.md（角色 A 同步读 sourcing_and_compliance.md）
- 锁定决策：data/studio_episodes/<ep>/handoff/decisions.md（若存在，禁止无新证据推翻已锁定项）

请仅输出三部分：
1. 【P0 阻断必改】每条写明：[line_id / tts_group / chapter_id] 原句 -> 问题与一手依据/验算过程 -> 建议改法
2. 【P1 强烈建议】同上格式（重点抓自写生硬结语、电报体缩句、词组拆断、韵律卡顿、提前切卡）
3. 【P2 可选微调 & 诚实边界】指出未读全文或需人耳确认声调的高危点；若无问题请直说“无新增阻断项”。
```

---

## 二、Step 3–4 确定性音频与渲染审计全字段检查表

### 1. `--stage audio` 音频预检清单
- **标准输出 JSON**：核对 `wpm_audit`（语速是否在 `profiles/yinxian_brief.yaml` 目标区间）与 `high_risk_pronunciation_wavs`（每条高危多音字对应的 `tts_cache/<key>.wav` 路径）。
- **核对 `data/studio_episodes/<ep>/video/audio_audit.json`（两套顶层字段缺一不可）**：
  - `tts_engine` 与 `asr_backend`：默认应为 `qwen3_tts` 与 `qwen3_asr`（通过 `CITELINE_GPU_PYTHON` CUDA 批量转写，较旧 `faster-whisper base` 显著降低同音误报；若回退会在 `asr_backend` 显式标出）。
  - `flagged_count` 与 `items[]`：仅收录 RMS 断拍（`dropout.flagged == true`、`dropout.excess_dead_air_sec`）或异常语速（`cps < 2.1` 或 `> 8.5`）的句子（其子字段 `items[].asr` 仅在同句同时触发断拍/语速异常时才附带）；
  - `asr_flagged_count` 与 **`asr_anomalies[]`**（顶层独立列表）：收录全片所有无声调拼音 ASR 对账差异（即使 `flagged_count == 0` 也必须核查），重点排查疑似吞字、多读与明显异音，过滤正常的数字阿拉伯/中文写法差异。
- 将 `audio_audit.json` 异常切片与 `high_risk_pronunciation_wavs` 路径交给制片人完成 30 秒人耳抽听确认后，再执行 `--stage all` 渲染或针对性改词重配。
- **自动化审计的诚实边界（防假绿）**：`Qwen3-ASR-0.6B` 由 LLM 驱动，存在靠语言模型先验脑补被截尾字（`asr_flagged_count == 0` 仍漏报丢字）的盲区；`detect_tail_cutoff` 亦可能漏过软 EOS 衰减截尾。因此全片最长句子（`> 28` 字或时长 `> 7.5s`）即使审计全绿，仍须纳入 B 栏 30 秒人耳抽听必查项。

### 2. `--stage all` 字幕精对齐、`manifest.json["visual_audit"]` 与声学门禁
- **字幕精对齐追加检查（`prosody_splits`）**：`--stage all` 运行 `align_manifest_subtitles` 后才会检测句内劈词停顿（如两字词中间出现异常断拍），将其追加写入 `audio_audit.json["prosody_splits"]`，并与高危读音、RMS 断拍、异常 CPS、`asr_anomalies` 统一汇入 `handoff/02_video_review.md` B 栏。
交付回复中必须**原样贴出**以下三组真实指标，缺一不可：
1. **`manifest.json["visual_audit"]`**（`passed` 必须为 `true`）：
   - 9 项阻断级检查（全部必须为空 `[]`）：
     1. `cross_chapter_violations`（跨章节串卡）
     2. `stuck_card_warnings`（单卡异常卡死过久）
     3. `dirty_text_warnings`（脏文本/记者编辑署名/重复导语）
     4. `overflow_warnings`（卡片文字溢出/裁切）
     5. `missing_highlight_warnings`（红线卡缺失高亮）
     6. `empty_card_warnings`（空卡）
     7. `invalid_chart_warnings`（全零/非法嵌套图卡）
     8. `bad_photo_warnings`（白底 Logo / 大白边废图）
     9. `early_card_switch_warnings`（多句合组首句不匹配致提前切卡）
   - 1 项参考级提示：`orphan_line_warnings`（末行孤字，虽不直接阻断 `passed`，仍应逐条审视并尽量清零）。
2. **`wpm_audit`**：确认 `within_target == true`（区间以 `profiles/yinxian_brief.yaml` 为准）。
3. **`loudness_audit`**：确认 EBU R128 整合响度约 `-16.0 LUFS`，真峰值 `≤ -1.0 dBFS`。

---

## 三、网页端多模态审片交接提示词模板（省额度默认）

遵循 `AGENTS.md` 省额度红线，默认禁止用 `read_file` 直读 `.mp4` 或整段 `.wav`。需要终版音画验收时，明确告知用户文件路径，并附上以下可直接复制的提示词：

```text
请作为广电级成片终审质检员，审看我上传的《引线简报》成片（以及可选封面图）。
重点核查以下 6 项：
1. 【开场图与标题条】每章切入的 news_photo 底部标题条是否清晰完整、无裁切错位，且与口播主题一致；
2. 【卡片切点与音画同步】是否存在“话还在讲上一件事、画面已提前切出下一张文字卡”的提前切卡，或跨章串卡；
3. 【报刊卡与图卡排版】红下划线是否与当前口播 1:1 对位、续卡是否干净无重复报头且与主卡亮度一致（统一亮白无明显发灰跳变）、有无末行孤字/底部溢出/图表数字与口播口径不一致；
4. 【版面安全区】底部章节进度条高亮是否与当前新闻同步，右上角是否保持留白以避让 B 站水印，封面（如有）是否避开右下角时长与贴纸区；
5. 【字幕与断句】字幕是否存在劈断固定词组（如“交易行为”）、错别字或明显声画延迟；
6. 【口播观感】是否存在明显异常停顿、卡顿、爆音或机器味断拍（注：中文纯声调多音字请标注“疑似需人耳复核”，不要武断判全对）。

请严格按以下 Markdown 表格返回全部问题（若某维度无问题可不列，最后给出“通过 / 微调后通过 / 打回”总评）：
| 时间戳 (MM:SS) | 所在章节/卡片 | 问题类别 | 画面/字幕/声音原状 | 严重度 (P0/P1/P2) | 修改建议 |
| --- | --- | --- | --- | --- | --- |
```
