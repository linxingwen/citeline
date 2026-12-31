---
name: reference-video-production
description: >-
  Standard operating procedure for producing Reference-Info (参考信息) style
  fact-checked short news videos (《引线简报》) in Citeline: multi-tier sourcing
  and shortlist gate -> closed-book script.json SSOT -> Antigravity multi-agent
  independent review loop -> human approval gate -> Qwen3-TTS-1.7B-Base GPU TTS &
  Qwen3-ASR-0.6B audio pre-check -> offline editorial_html cards & 1080p30
  Canvas render -> deterministic visual/audio/loudness audit and Bilibili publish pack. Use
  whenever generating, reviewing, auditing, or debugging 《引线简报》 episodes.
---

# 《引线简报》制作 SOP（渐进式规范体系）

> **核心定位**：当前对话主模型担任总编导（闭卷选品、通读一手原文、撰写 `script.json` 并驱动独立子智能体多轮核查），Citeline 负责确定性采集、质检、离线报刊卡、`data_cards.py` 图表、`Qwen3-TTS-1.7B-Base` GPU 配音、`Qwen3-ASR-0.6B` / `Qwen3-ForcedAligner-0.6B` CUDA 对齐与 NVENC 渲染。
> **节目定位与质量宪法 SSOT**：见 [docs/yinxian_brief_charter.md](../../../docs/yinxian_brief_charter.md)（四维质量标尺、参考信息四件套与防漂移红线，每次选品、写稿与审片均须回对照核验）。
> **体量与参数 SSOT**：总长 **8–12 分钟**（常规 **7–10 条**，或 **6–8 条**加厚纵横对照与微观算账；靠真新闻条数与信息增量拉长，禁注水），常规单条 **220–450 字**；极简开/闭场、正文严格零 BGM + 默认启用的克制编辑部微 SFX（`-24 ~ -20 dB`）、静态右侧看板娘。声纹、语速、停顿、WPM 目标区间与禁露信源均以 `profiles/yinxian_brief.yaml` 为唯一真相源（**严禁在文案中硬背过时数值**）；脚本最小合法契约见 `docs/script_example.json`。
> **写稿最高优先级**：`自然口播人话 > 事实与算术精确 > 信息密度 > 形式字数`。

## 按阶段加载参考手册（渐进式披露，避免上下文过载）
执行对应步骤前，仅读取该阶段所需的参考文件：
1. **Step 1 选品与补源前**：读 [references/sourcing_and_compliance.md](references/sourcing_and_compliance.md)（4 层信源拓展、一手公开记录与垂直社区互证、海外信源合规、72h 时效与防冷饭契约）。
2. **Step 2 写稿与分镜前**：读 [references/broadcast_craft_and_storyboard.md](references/broadcast_craft_and_storyboard.md)（行业口播标准与反例对照、禁止自写生硬结语、断句/缩句禁区、算术核验、读音核查铁律、`news_photo` 下三分之一标题条、`tts_group` 防提前切卡与图卡格式）。
3. **Step 2 审稿 & Step 3–4 验收前**：读 [references/review_and_audit_protocols.md](references/review_and_audit_protocols.md)（Antigravity 内闭环独立子智能体多轮评审协议与提示词、`visual_audit`/`audio_audit` 全字段检查表、网页端多模态审片与高危切片提示词模板）。

---

## Step 1：采集、分层选品与闭卷核验（零外部云端 LLM）

先读 [references/sourcing_and_compliance.md](references/sourcing_and_compliance.md)，再执行免 LLM 采集：
```powershell
.venv\Scripts\python.exe -m citeline shortlist `
  --sources config/sources.editorial.example.yaml `
  --data-dir data/brief_live --track reference
```
- **分层选品与补源**：从 `config/sources.editorial.example.yaml` 活跃源中精选常规 **7–10 条**（或 **6–8 条**加厚纵横对照与微观算账）跨题材新闻（不限于常规新闻客户端，主动结合一手公开记录与垂直社区线索并回查官方/权威源互证），主题相关条目相邻排布。
- **选品停顿门禁**：`shortlist` 完成后默认**立即停顿**，等制片人拍板当期选题后再进入补抓与写稿（除非用户已明确指定全部选题）。
- **闭卷核验与记忆防重**：对 `raw_text` 不足 150 字的免费权威页面补抓全文入库，主模型通读一手全文并落盘 `data/studio_episodes/<ep>/briefs/t*_brief.json`；严格执行 72 小时时效红线、海外信源双轨合规与 `channel_memory.db` 三态防冷饭门禁（命中须填 `continuity_status` / `continuity_ref` / `delta_fact`）。

---

## Step 2：SSOT 写稿（`script.json`）、分镜与内闭环审稿硬闸门

先读 [references/broadcast_craft_and_storyboard.md](references/broadcast_craft_and_storyboard.md) 与 `docs/script_example.json`，再起草 `script.json`。

### 1. 本阶段核心红线（细则与正反例见参考手册）
- **宪法编辑深度与反纯通稿红线**：目标 ≥70% 章节包含**真实人物/机构/专家原话直引**（区分于 `“两新”`/`“一函两书”` 等短术语引号），并补足微观算账切口（人均/单价/时间差/具体案例）；全期纯单边官方通稿 **≤ 2 条**（`script_eval.py` 自动检测 `editorial_depth_warnings`）。
- **新闻结尾克制**：优先用一手回应、法定后续节点或权威原话自然收束，无则停在最后一条硬事实；**严禁**为刷 `script_eval` 软分而自写悬念/点评结语。
- **自然口播与断句**：严禁电报体缩句、严禁拆断固定词组、严禁涩口短字挤压；单句塞不下拆成两句自然短口播。
- **事实与算术复算**：所有加减、占比、倍数、汇率、时间跨度与主语口径必须显式核验（必要时用 Python 复算）。
- **读音核查双红线**：以 `profiles/yinxian_brief.yaml`（`tts_engine: qwen3_tts`）为准——`compile_tts_spoken_text(..., engine="qwen3_tts")` 自动剥离旧 `<字|PINYIN>` 标签、将 `10年期` 等转写为 `十年期`，并应用 `config/tts_pronunciation.yaml` 的 `replacements:`；日常出片期遇新多音字仅在当期 `spoken_text` 绕过并记入 `data/bugs_todo.md`；**严禁凭直觉错改标准读音**（如 `少子化` 应读三声 shǎo）。
- **开场实景图、防提前切卡与多事件拆组**：`chapters` 的 `label`（5–8 字自然短标）与 `title`（完整标题）自动渲染为 `news_photo` 底部标题条，绑定正文 ≥300 字主报道源；同一 `tts_group` **首句必须与所绑卡片直接对应**，且**章内切入新事件/新群体/新地点时必须立刻开新 `tts_group` 切卡**（防提前切卡及类似 `yinxian12` `03:33` 非师范生、`04:16` 都江堰的漏切卡）。
- **静态数据图卡与反拍平表格墙**：全期为 1–2 条数字密集新闻配 `VisualDataCardSpec`，`series` 必须采用扁平数组格式；`subtitle` 与 `source_attribution` 发布日期必须 1:1 一致，`style: "highlight"` 焦点必须与绑定首句口播对齐（联动 `visual_card_warnings`）；**严禁把原始统计表格拍平成纯文本倾倒在文字卡上**。

### 2. 生成 `review_pack.md` 并执行 Antigravity 内闭环独立评审
```powershell
.venv\Scripts\python.exe -m citeline produce `
  --profile profiles/yinxian_brief.yaml --stage script --reuse-script `
  --brief data/studio_episodes/<ep>/briefs/t1_brief.json `
  --brief data/studio_episodes/<ep>/briefs/t2_brief.json `
  --data-dir data/brief_live --out-dir data/studio_episodes/<ep>/video `
  --episode-title "引线简报 YYYY年MM月DD日"
```
> 注：`--brief` 为可重复参数（`action="append"`），每条选题均须单独传一次 `--brief <path>`，严禁单次 `--brief` 后跟多个路径。
- `script.json` 为唯一真相源（仅显式 `--import-vo` 才允许由 `vo_lines.txt` 反向同步）；同阶段自动生成 `review_pack.md`（顶部汇总 `strict_editorial_eval` 得分、阻断项、合规与 `news_photo` 选源告警、全量分章高危读音清单）、`handoff/01_script_review.md`（含轮次 diff、`decisions.md` 锁定项与「往期关联纸条」）并初始化 `handoff/decisions.md`。
- **内闭环多轮独立评审（呈报制片人前必做）**：按 [references/review_and_audit_protocols.md](references/review_and_audit_protocols.md) 派出独立只读子智能体，从**事实/算术与合规、广电口播与编辑、分镜/卡切与读音**三个专业视角审稿挑刺 → 主智能体针对性修订并把已拍板取舍记入 `decisions.md`、重跑 `--stage script --reuse-script` → 派出**全新上下文的独立子智能体**复核确认无新增 `P0` 阻断与回归。
- **审稿停顿硬门禁**：内闭环收敛后，汇总汇报 `strict_editorial_eval` 得分、内闭环评审结论、`review_pack.md`、`handoff/01_script_review.md`、`visual_cards` 定义及全量高危读音/选源告警，**立即暂停等待制片人放行，严禁偷跑配音或渲染**。

---

## Step 3：审批放行、音频预检（`--stage audio`）→ 全量渲染（`--stage all`）

1. **审批锁 + 增量配音与音频预检**：
   ```powershell
   .venv\Scripts\python.exe -m citeline produce `
     --profile profiles/yinxian_brief.yaml --stage audio --reuse-script --approve-script `
     --brief data/studio_episodes/<ep>/briefs/t1_brief.json `
     --brief data/studio_episodes/<ep>/briefs/t2_brief.json `
     --data-dir data/brief_live --out-dir data/studio_episodes/<ep>/video `
     --episode-title "引线简报 YYYY年MM月DD日"
   ```
   - 写入 SHA-256 绑定 `approval.json`，按 `profiles/yinxian_brief.yaml`（`tts_engine`、`tts_ref_wav`、`tts_ref_text`、`tts_x_vector_only`、`tts_temperature`、`tts_subtalker_temperature`、`tts_top_p`、`tts_pause_ms`、`asr_engine`）与 `config/tts_pronunciation.yaml`（`replacements:` / `watchwords:`）增量合成 `vo.wav`（`tts_cache/` 单句缓存，`[2.1, 8.5]` 字/秒异常自动重试；**单句/单块 TTS 检出硬断拍（`≥ 0.55s`）或明显句内劈词（`≥ 0.20s`）时自动换 seed 重配自愈（上限 2 次，择优保留并记录）**；内置比例式 `max_new_tokens` 防卡死、`qwen3_tts_cli.py` 尾音预垫/宽松呼吸切边与演播室 EQ/`-16 LUFS`），并通过 `CITELINE_GPU_PYTHON` CUDA 批量运行 `Qwen3-ASR-0.6B` 产出 `audio_audit.json`（含 `tts_engine`/`asr_backend`、RMS 断拍/语速异常 `items` + 拼音 ASR 异常 `asr_anomalies`），并在标准输出返回 `wpm_audit` 与 `high_risk_pronunciation_wavs`。
   - **高危读音切片抽听**：核对 `audio_audit.json`（同时查 `items` 与顶层 `asr_anomalies`）及 `high_risk_pronunciation_wavs`；默认不批量直读整段 `vo.wav`，将高危 `tts_cache/` 切片路径与抽听清单交由用户人耳确认（自动转写与工具读取均无法可靠验证中文纯声调差异）；极短单句切片（≤12s）仅在用户明确要求、或定向排查用户已反馈的吞字/截尾故障时允许单条 `read_file` 核听（每次 ≤3 条，严禁批量读取）。
2. **离线出图、强制对齐与 NVENC 渲染**：
   ```powershell
   .venv\Scripts\python.exe -m citeline produce `
     --profile profiles/yinxian_brief.yaml --stage all --reuse-script --skip-tts --cover --approve-script `
     --brief data/studio_episodes/<ep>/briefs/t1_brief.json `
     --brief data/studio_episodes/<ep>/briefs/t2_brief.json `
     --data-dir data/brief_live --out-dir data/studio_episodes/<ep>/video `
     --episode-title "引线简报 YYYY年MM月DD日"
   ```
   - 离线 `editorial_html` 报刊卡（含 `news_photo` 下三分之一标题条、繁转简、IDF 锚定、透明浮卡、公告 `contain` 防裁字）+ **全屏静态原件/图卡默认克制缓推微运镜（Ken Burns，高亮叠完后整体缩放，确保高亮框与正文像素零漂移）** + **正文严格零 BGM、默认启用克制编辑部微 SFX（`-24 ~ -20 dB`）** + `align_manifest_subtitles(..., backend="auto")`（同步将句内劈词 `prosody_splits` 追加写入 `audio_audit.json` 并汇入 `02_video_review.md` B 栏）+ 双遍 EBU R128 响度归一化（`target_lufs` 见 profile）+ `h264_nvenc`（回退 `libx264`）输出 1080p30 成片、4:3+16:9 双安全区封面与 `publish_pack/publish_ready.md`。
   - 仅改图/改卡不改音频时，使用热重渲：`.venv\Scripts\python.exe -m citeline rerender --out-dir data/studio_episodes/<ep>/video`。
   - **封面保护红线**：首次出片可带 `--cover` 生成默认封面；若本期已定稿自定义封面，后续任何 `produce --stage all --reuse-script --skip-tts` 复渲**必须完全去掉 `--cover`**（`produce_cmd.py` 只要收到 `--cover` 就会无条件覆写 `cover_<stem>.png` 与 `_4x3.png`，除非有意重绘并传全 `--cover-line1`/`--cover-line2`/`--cover-bg`）。

---

## Step 4：确定性防呆门禁 + 交付验收（交付前必过）

按 [references/review_and_audit_protocols.md](references/review_and_audit_protocols.md) 逐项核验：
1. **视觉防呆硬门禁**：核查 `manifest.json["visual_audit"]`，确认 `passed == true`——`cross_chapter_violations`、`stuck_card_warnings`、`dirty_text_warnings`、`overflow_warnings`、`missing_highlight_warnings`、`empty_card_warnings`、`invalid_chart_warnings`、`bad_photo_warnings`、`early_card_switch_warnings` 全部为空（并同步审视参考项 `orphan_line_warnings`）；`passed` 不为 `true` 严禁宣称完成。
2. **语速与响度核验**：确认 `wpm_audit.within_target == true`（区间对齐 `profiles/yinxian_brief.yaml`），核对 `loudness_audit`（整合响度约 `-16.0 LUFS`，真峰值 `≤ -1.0 dBFS`）。
3. **结案必交内容**：原样贴出 `visual_audit`、`wpm_audit`、`loudness_audit`；附上 `handoff/02_video_review.md`（A 栏审画面、B 栏 30 秒人耳抽听表）；**验收并直接展示 `publish_pack/publish_ready.md` 核心可复制发布文案（标题/分区/标签/简介/置顶评论/动态）**；静态封面 PNG 可直接 `read_file` 核验双安全区无裁切。
4. **省额度网页端多模态审片交接**：默认不用 `read_file` 直读 `.mp4`；明确告知成片路径并附上 `references/review_and_audit_protocols.md` 中的结构化网页端审片提示词，回传时间戳后直接定位修复。封版后按需补充 `handoff/03_engine_retro.md`。

---

## Step 5：B 站托管与双阶段记忆补录

- **B 站直连托管**：走 `citeline ops check` / `login` / `publish` / `analytics`（单进程去代理直连；遵守 `PublishGuard` 防重发锁与真实 `bvid` 核验）。
- **双阶段记忆入库与核销闭环**：
  - 阶段一（成片预入库）：`produce` 生成 `02_video_review.md` 时自动将本期按单条新闻粒度预入库 `data/memory/channel_memory.db`（`bvid` 先留空），次日 `shortlist` 立即生效防重；
  - 阶段二（发片补录 BV 与旧案核销）：拿到真实 BV 号后执行 `.venv\Scripts\python.exe -m citeline memory set-bvid --show jianbao --episode-num <N> --bvid <BV...>` 批量补录，并用 `citeline memory stats` 确认零缺失 BV 期次；若本期报道明确追踪并结案了往期未结 `claim`，执行 `citeline memory resolve` 核销旧案；后续运行 `citeline ops analytics` 同步播放、互动及 CTR/完播率等归因指标。
- **参考文稿基准库**：`bedtimenews/bedtimenews-archive-contents`（刷新命令：`.venv\Scripts\python.exe -m citeline sync-benchmark --show reference --reference-episodes 150`）。

