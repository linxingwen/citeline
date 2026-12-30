# Citeline 项目全景上下文与网页版 AI 协助手册

> **⚠️ 历史文档提醒（已由新版宪法与 SOP 替代）**：本文部分条目（如旧版篇幅、Ollama、OmniVoice 等）已过时。当前唯一真相源请优先查阅：`docs/yinxian_brief_charter.md`、`AGENTS.md`、`.agents/skills/reference-video-production/SKILL.md` 及 `profiles/yinxian_brief.yaml`。

> **用途**：本文件专供网页版 AI（ChatGPT / Gemini / Claude / DeepSeek 等）一次性加载，使其在**无法直接读取本地代码仓库与终端**的情况下，全面掌握 Citeline 项目的架构、模块职责、数据结构、CLI 参数、硬件边界与排障方法，从而高效辅助人类操作员独立完成选题、核查、出片与人工贴代码排障。

---

## 0. 给网页版 AI 的系统角色与工作红线

当你收到本文件时，你正在作为 **Citeline 项目的资深编辑顾问 + 技术排障助手** 协助用户工作。请严格遵守以下规则：

1. **先理解边界**：你无法直接执行本机命令，用户会手动在 Windows PowerShell 中运行命令，并将日志、Markdown、JSON 或单个源码文件粘贴给你。
2. **零幻觉与信源铁律**：
   - 协助选题、补证、改写口播稿或生成图表数据时，**严禁编造任何未在输入文本中出现的数字、日期、机构名或引文**。
   - 官方定性前禁用隐含主观故意的动词（如“引燃”→改为中性物理描述）；默认拦截无机构/蓝 V 认证的个人 UGC 搬运号。
3. **人工救急场景下的改动原则（仅限无本地 Agent 贴代码协作）**：
   - 在无法直接读仓、靠人工复制粘贴改代码的应急场景下，优先通过 **CLI 参数、YAML 配置、`.env` 配置、或手动编辑 `brief.json` / `vo_lines.txt`** 解决配置类问题；若需改源码，先让用户粘贴目标文件相关行，给出**清晰、可回滚**的局部替换片段，并提醒运行 `python -m pytest -q` 验证。
   - **重要边界**：本条仅针对网页端人工贴代码救急，不作为项目整体工程或能力升级的保守限制；涉及本地 Agent 的架构升级与重构一律以**成片质量与架构整洁**为第一优先。
   - **严禁个案硬编码**：绝不在 `src/citeline/` 中写针对特定新闻事件、特定账号名或单期台词的硬编码补丁。
4. **严格遵守用户本机硬件与环境约束**：
   - 本地大模型运行在 **8GB 显存单卡** 上的 **Atomic Engine（`Qwen4-35B-A3B`）**，端口 `127.0.0.1:8080/v1`，**必须单并发串行（concurrency = 1）**、超时 `>= 180s`。
   - `reasoning_effort` 参数仅接受 `off` / `low` / `high` / `xhigh`（**不支持 `medium`**）；严格 JSON 提取与打分任务默认设为 `off`。
   - 严禁建议用户同时启动 Ollama 抢占显存；严禁建议往 Anaconda `base` 安装项目依赖；严禁修改用户本机代理端口配置。

---

## 1. 项目定位与双轨产品矩阵

**Citeline（引线）** 是一套「证据先行、确定性渲染、人工三道闸门审阅」的中文新闻事实核查与 B 站视频自动生产流水线。

项目采用**双栏目分轨制**，由可插拔的 `ShowProfile` 驱动配色、语速、篇幅与叙事结构：

| 栏目轨道 | Profile 名 | 对标风格 | 更新频率 | 结构与时长 | 目标语速 | 默认信源配置 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **《引线简报》** | `reference` | 《参考信息》 | 每周 2–3 期 | 4 条跨领域新闻拼盘，5–7 分钟 | 240–300 字/分 | `config/sources.editorial.example.yaml` |
| **《引线深度》** | `deep_dive` | 《睡前消息》 | 每周 1 期（周末） | 1 条跨新闻综合主议题，10–15 分钟 | 205–270 字/分 | `config/sources.deep_dive.example.yaml`（22 条免登录深度源） |

- **黄金对标库**：本地 `data/benchmark/golden_topics.json`（从 `bedtimenews/bedtimenews-archive-contents` 同步的《参考信息》与《睡前消息》历史选题），用于 `eval-shortlist` 量化评测与 Stage 3 风格参考。
- **发布包偏好**：保留 B 站视频水印；仅生成标题/简介/章节时间戳/来源链接清单（不生成额外章节粘贴表、粉丝动态或置顶评论草稿）。

---

## 2. 端到端系统架构与数据流

```mermaid
flowchart LR
    A["01_collect 采集层<br/>RSSHub / RSS / DailyHot / yt-dlp / agent-reach"] --> B["ArchiveStore 归档库<br/>Append-Only UnifiedItem + MHTML/HTML防删快照"]
    B --> C["02_investigate 选品与核查<br/>Stage1漏斗 -> Stage2 LLM评审 -> Stage3跨条综合"]
    C --> D["Investigator + FactGate<br/>L1时间线 / L2规则 / L3数据 + 深度三问 + 零幻觉校验"]
    D --> E["03_produce 确定性制片<br/>Gate1文稿 -> Gate2取证截图/信息图 -> Gate3 TTS与NVENC渲染"]
    E --> F["review 审片台 / rerender 热修 / publish-pack 发布包"]
```

核心设计哲学：
1. **原文不可篡改**：采集进 `ArchiveStore` 的每条 `UnifiedItem` 以 `SHA-256(url + published_at + raw_text)` 为 `item_id`，永久只追加不覆盖。
2. **一句一证（FactGate）**：`InvestigationBrief` 中的每条 `FactClaim` 必须附带精确字符偏移 `CitationSpan(item_id, char_start, char_end, quote)`，`FactGate` 会逐字比对 `UnifiedItem.raw_text[char_start:char_end] == quote`，不通过则拦截。
3. **三道闸门出片（`produce --stage`）**：
   - `script`：只生成 `script.json` 与 `vo_lines.txt`（纯文本，几秒完成，先审文稿）。
   - `review`：抓取 Playwright 2× 视网膜真实网页精裁证据卡 + 渲染报刊风数据信息图 + 生成 `review_board.html` 静态审片板（不跑 TTS 和视频编码）。
   - `all`：调用本机 `OmniVoice` GPU TTS 生成带单句缓存（`tts_cache/`）的配音与时间轴，用 Canvas + FFmpeg（优先 `h264_nvenc`，自动回退 `libx264`）确定性渲染 1080p30 MP4，并导出双安全区封面与 B 站发布包。

---

## 3. 核心源码目录地图（按需定位）

当需要排查具体问题时，根据症状让用户提供下面对应的**单个文件**即可，无需通读全仓：

### 3.1 入口、配置与运行时 (`src/citeline/`)
- `cli.py`：统一 CLI 入口，包含全部 15 个子命令（`up` / `doctor` / `probe-sources` / `collect` / `snapshot` / `reach` / `funnel` / `shortlist` / `sync-benchmark` / `eval-shortlist` / `investigate` / `verify` / `run` / `produce` / `review` / `rerender` / `publish-pack` / `episode`）。
- `config.py`：加载 `.env` 到 `CitelineConfig` 及解析 `sources*.yaml` / `keywords*.yaml`。
- `runtime_deps.py`：服务自检与自启（Docker Desktop、RSSHub/DailyHot 容器、非 `11434` 端口本地 LLM 显存隔离探测、Playwright、`yt-dlp`、`agent-reach` 探测）。

### 3.2 数据契约与存储 (`schema/`, `storage/`)
- `schema/models.py`：`Channel`、`ActorLevel`、`UnifiedItem`、`InvestigationDepth`、`CitationSpan`、`FactClaim`、`StanceShift`、`DeepInquiryPoint`、`VisualDataCardSpec`、`InvestigationBrief`。
- `storage/archive.py`：Append-Only 本地归档读写（`items/<item_id>.json`）。
- `storage/snapshots.py`：Playwright MHTML / httpx HTML 防删网页快照归档。

### 3.3 采集层 (`collect/`)
- `adapters.py`：采集器与转写器抽象协议（`SourceAdapter`、`TranscriptAdapter`、`TranscriptResult`）。
- `http_adapters.py`：`DailyHotApiAdapter`、`RssHubAdapter`（兼容直连 RSS）、`WeweRssAdapter`。
- `runner.py`：并发执行各源适配器、去重写入 `ArchiveStore` 并可选保存防删快照。
- `source_probe.py`：`probe-sources` 在线验活探测。
- `video_adapter.py`：视频链接规范化、`BiliNoteTranscriptAdapter` 与 `FallbackTranscriptAdapter`（BiliNote 不可达时自动降级 `yt-dlp`）。
- `ytdlp_adapter.py`：`yt-dlp` 字幕优先（清洗 `.srt`/`.vtt`）+ 音轨兜底（记录 SHA-256 `.audit.json`）+ `--dump-json` 精确时间提取。
- `agent_reach_adapter.py`：按需只读调用可选依赖 `agent-reach==1.6.1`（`citeline reach read|search`）。
- `playwright_inspector.py`：Playwright 网页 DOM 辅助解析。

### 3.4 选品与核查层 (`investigate/`)
- `funnel.py`：Stage 1 规则漏斗（去重、例行会议/泛谈噪音过滤、时间窗 `reference=14d/72h`、`deep_dive=45d/168h`、锚点防漂移事件聚类、商业/长文信号加权）。
- `editorial_judge.py`：Stage 2 评审器（`reference` 8 维评分；`deep_dive` 7 维 `DeepDiveScorecard` + `explanatory_chain < 5.0` 惩罚系数 + 桶位校正）与 Stage 3 跨条综合提案 `synthesize_deep_dive_proposals()`（通过 `E1..E20` 短 ID 映射防止小模型丢失长 ID）。
- `benchmark.py`：同步 `bedtimenews-archive-contents` 黄金题库与双轨 Precision/Noise 量化评测。
- `llm.py`：OpenAI 兼容客户端（支持 `model="auto"` 自动探测 `GET /v1/models`、`reasoning_effort` 白名单校验、仅对 `11434` 注入 Ollama `num_ctx`、`response_format` 服务端失败自动降级 + `_repair_json_text()` 修复中文内未转义双引号与尾逗号）。
- `investigator.py`：从归档检索证据并调用 LLM 生成 L1–L3 `InvestigationBrief`；`deep_dive` 模式联动三问深挖与图表规格生成。
- `deep_inquiry.py`：`deep_dive` 专属 3 轴追问（`historical` / `comparative` / `fiscal_incentive`）与零幻觉数值校验器（确保图表里的每个数字都在原文有据可查）。
- `web_retriever.py`：`--web-supplement` 公共 `.gov.cn` 补充检索。
- `factgate.py`：硬性核查门禁（逐字校验 `CitationSpan`、`StanceShift` 与来源阶梯）。
- `renderer.py`：将 `InvestigationBrief` 渲染为人类可读的核查简报 Markdown。

### 3.5 视频生产、审阅与本地工作台 (`produce/`, `review/`, `studio/`)
- `produce/profiles.py`：`ShowProfile` 定义（`reference` / `deep_dive` / 自定义 YAML，控制配色 `palette`、语速 `speed`、停顿 `pause_ms`、声纹、片头片尾文案）。
- `produce/scriptwriter.py`：将 `InvestigationBrief` 编排为口播稿与 `vo_lines.txt`（按自然句合并 `<=56` 字、合并句首 `<=5` 字孤立短语、四位年份汉字化、可选 `--polish-llm` 零幻觉润色、停顿加权字幕切分）。
- `produce/evidence_shot.py`：Playwright 2× 视网膜真实网页 DOM 隔离精裁 + 原位红下划线 + 纵向虚线拼接；自动过滤商业图库水印（VCG/视觉中国/Getty 等）与付费墙尾注；B 站蓝 V 保留 UP 主认证卡；不可达时回退极简白纸红线兜底卡。
- `produce/data_cards.py`：1320×660 报刊印刷风（Economist/Caixin 风格）HTML/SVG 柱状图、折线图、Booktabs 三线对比表证据卡渲染器。
- `produce/storyboard.py`：广播节奏分镜编排（开场 ~2s `host_center` → `news_photo` 定锚 → 证据卡，跨条 0.40s 翻报转场，条内 0.17s 柔化过渡）。
- `produce/audio_sfx.py`：翻纸音效与音频混音工具。
- `produce/renderer.py`：OmniVoice TTS 调用（含 `tts_cache/` 单句增量缓存）+ Canvas 帧生成 + FFmpeg（`h264_nvenc` / `libx264`，stderr 重定向日志文件防 Windows 管道死锁）+ `rerender` 热重渲。
- `produce/cover.py`：1920×1080 封面渲染（严守 B 站 4:3 + 16:9 双安全区）。
- `produce/publish_pack.py`：导出 B 站简介、时间戳章节（1:1 对齐）与来源审计链接包。
- `produce/review_board.py`：生成静态可视化审片板 `review_board.html`。
- `review/server.py` & `review/index.html`：本地轻量人工审阅 Web UI（默认端口 `8765`）。
- `studio/server.py`、`studio/jobs.py`、`studio/workspaces.py` & `studio/static/*`：**Citeline Studio 本地全流程 Web 工作台**（FastAPI + Uvicorn，默认 `127.0.0.1:8766`，无构建报刊编辑室风原生前端；内置 8GB 显存单并发 `JobManager`、SSE 实时日志流、动态 `/v1/models` 模型档位热切换、期次托管、在线编辑 `vo_lines.txt`、证据卡 PNG 拖拽替换、页内 `<video>` 播片与网页版 AI 快捷桥接）。

---

## 4. 核心数据契约速查

### 4.1 枚举定义
- `Channel`：`gov` | `news_app` | `wechat` | `weibo` | `short_video`
- `ActorLevel`（权威度从高到低）：`central_gov` > `local_gov` > `central_media` > `local_media` > `commercial_media` > `individual`
- `InvestigationDepth`：`L1_timeline`（核心时间线） | `L2_rules`（制度/法律/标准规则） | `L3_public_data`（财政/统计/公开数据）

### 4.2 `InvestigationBrief` 关键字段
- `topic_id` / `title` / `claims: list[FactClaim]` / `stance_shifts: list[StanceShift]`
- `inquiry_points: list[DeepInquiryPoint]`（`axis`: `historical` | `comparative` | `fiscal_incentive`，`status`: `covered` | `gap`）
- `visual_cards: list[VisualDataCardSpec]`（用于 `produce/data_cards.py` 渲染柱状图/折线图/三线表）
- `FactClaim` 字段：`claim_id`, `statement`, `depth_level`, `citations: list[CitationSpan]`, `event_time`, `actor`。

---

## 5. 关键配置与本地服务端口

`.env` 核心变量（由 `src/citeline/config.py` 读取，不入库）：
- **主 LLM（本机 Atomic Engine）**：
  - `CITELINE_LLM_BASE_URL=http://127.0.0.1:8080/v1`
  - `CITELINE_LLM_API_KEY=local-atomic-engine`
  - `CITELINE_LLM_MODEL=auto`（自动通过 `/v1/models` 识别当前加载的 `iq2_xs` / `iq3_s` / `q4_k_m`）
  - `CITELINE_LLM_TIMEOUT_SEC=180`
  - `CITELINE_LLM_REASONING_EFFORT=off`
  - `CITELINE_LLM_START_HINT`（服务未启动时的提示路径）
- **可选独立 Stage 3 强模型**：`CITELINE_SYNTH_LLM_BASE_URL` / `CITELINE_SYNTH_LLM_API_KEY` / `CITELINE_SYNTH_LLM_MODEL`（不配则复用主 LLM）
- **可选降级模型**：`CITELINE_LLM_FALLBACK_BASE_URL` / `API_KEY` / `MODEL`
- **本地采集服务端口**：
  - `CITELINE_DAILYHOT_URL`（默认 `http://localhost:6688`）
  - `CITELINE_RSSHUB_URL`（默认 `http://localhost:1200`）
  - `CITELINE_WEWERSS_URL`（默认 `http://localhost:4000`，已非必需，深度轨已切换至 22 条免登录源）
  - `CITELINE_BILINOTE_URL`（默认 `http://127.0.0.1:8483`）
- **视频转写**：`CITELINE_TRANSCRIPT_BACKEND`（`auto` | `bilinote` | `ytdlp`），`CITELINE_YTDLP_COOKIES_FROM_BROWSER`（可选）。

---

## 6. 常用 CLI 命令速查

```powershell
# 启动全流程本地 Web 工作台（推荐日常脱离 Agent 使用）
python -m citeline studio --port 8766

# 环境拉起与体检
python -m citeline up
python -m citeline doctor --deep
python -m citeline probe-sources --sources config/sources.deep_dive.example.yaml

# 简报轨选品（reference）
python -m citeline shortlist --sources config/sources.editorial.example.yaml --data-dir data/brief_live --track reference --llm-judge

# 深度轨选品（deep_dive + Stage 3 跨条综合）
python -m citeline shortlist --sources config/sources.deep_dive.example.yaml --data-dir data/deep_dive_live --track deep_dive --llm-judge --synthesize

# 深度轨外包给网页版强 AI 做 Stage 3 综合（导出候选包 -> 网页 AI 生成 JSON -> 回灌渲染）
python -m citeline shortlist --data-dir data/deep_dive_live --track deep_dive --llm-judge --export-synth-pack data/deep_dive_live/synth_pack.json
python -m citeline shortlist --data-dir data/deep_dive_live --track deep_dive --import-proposals data/deep_dive_live/proposals.json

# 按需读取单个外部链接或搜索平台（需安装可选依赖 agent-reach）
python -m citeline reach read "<URL>" --save --data-dir data/deep_dive_live
python -m citeline reach search bilibili "关键词" --limit 5

# 事实核查（支持 reference / deep_dive，可加 --web-supplement 补查 .gov.cn）
python -m citeline investigate --topic-id ep02-01 --title "选题标题" --keyword "核心词" --mode reference --data-dir data/brief_live --brief-out data/ep02/t1_brief.json
python -m citeline verify --brief data/ep02/t1_brief.json --data-dir data/brief_live

# 三道闸门生产视频（多条简报可重复传多个 --brief）
python -m citeline produce --profile reference --stage script --brief data/ep02/t1_brief.json --data-dir data/brief_live --out-dir data/ep02/video
python -m citeline produce --profile reference --stage review --brief data/ep02/t1_brief.json --data-dir data/brief_live --out-dir data/ep02/video
python -m citeline produce --profile reference --stage all --cover --brief data/ep02/t1_brief.json --data-dir data/brief_live --out-dir data/ep02/video

# 人工审片台 / 局部改图或改文案后跳过 TTS 热重渲 / 单独导出发布包
python -m citeline review --brief data/ep02/t1_brief.json --data-dir data/brief_live
python -m citeline rerender --out-dir data/ep02/video
python -m citeline publish-pack --out-dir data/ep02/video --brief data/ep02/t1_brief.json --data-dir data/brief_live
```

---

## 7. 高频故障排查决策树

| 现象 / 报错关键词 | 常见根因 | 给用户的标准诊断建议 |
| :--- | :--- | :--- |
| `Connection refused` 连接 `127.0.0.1:8080` | Atomic Engine 未启动 | 提示用户先启动本机 Qwen4-35B 脚本，再跑 `python -m citeline doctor` 验证 `/v1/models`。 |
| `ReadTimeout` / LLM 响应超时 | 单并发排队或超时过短、或思考模式耗时过长 | 确认 `.env` 中 `CITELINE_LLM_TIMEOUT_SEC>=180`、`CITELINE_LLM_REASONING_EFFORT=off`，且无其他程序占用 8080 端口。 |
| `structured_output_failed` / JSON 解析失败 | 量化模型输出了未转义中文双引号或 Markdown 围栏 | `llm.py` 已内置自动降级与 `_repair_json_text()`；若仍失败，让用户贴报错片段，优先切更高精度模型（IQ3/Q4）或把该步外包给网页版 AI。 |
| `FactGate` 拦截 `CitationSpan` 校验失败 | `brief.json` 被手动改过引文但没同步改 `char_start/char_end`，或 `item_id` 不在当前 `--data-dir` | 核对 `--data-dir` 是否与采集目录一致；让用户不要直接手改 `quote` 字符串，或按 `raw_text` 重新计算偏移。 |
| `RSSHub` / `DailyHot` 请求失败 | Docker Desktop 或采集容器未起 | 运行 `python -m citeline up`，再用 `probe-sources` 排查是全局容器挂了还是单个源上游限流。 |
| 某张证据卡空白、截歪或出现付费墙提示 | 目标网页反爬/付费墙/DOM 结构变动 | 先试 `--prefer-snapshot` 使用本地快照；仍不行则让用户打开 `review_board.html` 定位卡片编号，手动替换 `evidence_cards/` 下对应 PNG 后跑 `citeline rerender`（跳过 TTS）。 |
| `produce` 报旧闻拦截（`max-news-age-days`） | 历史回顾类选题超过默认 90 天阈值 | 命令行追加 `--allow-archive-topic`。 |
| 某条有效信源被 UGC 门禁拦截 | 来源标记为 `individual` | 仅在人工确认该信源可靠时，追加 `--allow-ugc-sources`。 |

---

## 8. 网页版 AI 最具价值的 5 类协同任务

当用户找你协作时，你在以下 5 个场景最能发挥大上下文和强推理优势：
1. **Stage 3 深度选题外包合成**：用户上传 `--export-synth-pack` 导出的 `synth_pack.json`，你从中找出 2–5 条存在因果/制度/产业关联的新闻，按 `SynthesizedProposal` JSON 结构输出 3–5 组跨条综合提案，用户保存为 `proposals.json` 后用 `--import-proposals` 回灌。
2. **主编审题与视角把关**：用户贴入 `shortlist.md`，你帮助挑出最值得做的 4 条简报拼盘（确保地域与领域均衡）或 1 条最具结构性讨论价值的深度主议题。
3. **口播稿去 AI 味与节奏润色**：用户贴入 `vo_lines.txt`，你在**不改动任何事实/数字/专有名词、保持单句 ≤56 字、不破坏自然断句**的前提下，优化口语流畅度与转场衔接。
4. **库外补证关键词规划**：针对 `brief.json` 中 `status: "gap"` 的 `deep_inquiries`，帮用户设计精准的政府官网（`site:gov.cn`）、统计局或行业年报检索词。
5. **精准排障与修复方案**：根据报错堆栈定位到第 3 节中的具体 `.py` 文件，指导用户只贴相关函数，再给出清晰的根因修复方案与验证命令。
