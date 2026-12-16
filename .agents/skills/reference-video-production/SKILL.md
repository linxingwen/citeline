---
name: reference-video-production
description: >-
  Standard operating procedure for producing Reference-Info (参考信息) style
  fact-checked videos in Citeline (02_investigate brief -> dual-track vo_lines.txt
  -> OmniVoice GPU TTS -> Playwright msedge live evidence screenshots -> deterministic
  1080p30 Canvas render). Use whenever generating, auditing, or debugging Citeline videos.
---

# 参考信息风格视频制作 SOP

## 0. 文风与结构参考基准（避免单一模板过拟合）
- 核心文稿存档仓库（**优先直读**）：`bedtimenews/bedtimenews-archive-contents`（《睡前消息》《参考信息》《每日新闻》原始 Markdown，按 `zh/reference/.../*.md` 直读全文）
- 在线阅读站：`https://archive.bedtime.news/`（Wiki.js 前端 SPA；若浏览器白屏或加载慢，直接改查上方 GitHub Markdown 仓库）
- 播客站点仓库：`bedtimenews/podcasts`
- 第三方镜像/抓取仓库：`mdark-org/btnews`、`AlkeySheng/Beforegoingtobednews`
- **参考使用场景**：`funnel`/`shortlist` 选题权重（民生契约+地方治理+官方通报）、`scriptwriter` 客观中立口径与多条新闻自然过渡节奏。
- **《参考信息》150 期选品 + 100 期正文基准与 5–7 条容量**：
  - 一键刷新基准：`python -m citeline sync-benchmark --show reference --reference-episodes 150`（落盘至 `data/benchmark/reference_golden_topics.json`，正文统计落盘至 `data/benchmark/reference_corpus_profile.json`）；
  - 《引线简报》（`reference`）单期固定 **5–7 条（默认 6 条）**跨题材拼盘，涵盖 `社会切面 / 民生政策 / 宏观产业 / 国际与跨国科技 / 制度张力 / 司法问责 / 公共安全`，`shortlist --track reference` 自动注入黄金样例、按可深挖纵深潜力加权，并在最终排序中将主题相关条目相邻排布以支持软串联。
- **Stage 3 跨条深度选题终审 3 层冗余链（防止单一模型失效）**：
  1. **Tier 1（Agent 首选，零额外 API 费）**：运行 `citeline shortlist --track deep_dive --export-synth-pack data/deep_dive_live/synth_pack.json`，将候选包 + `data/benchmark/golden_topics.json`（60 期《睡前消息》）交由 `subq-savant-1.4` MCP 跨条合成 3 个可证伪深度提案，再用 `--import-proposals` 回填渲染；若 `subq` 限流或不可用，通过 `list_opencode_free_models` 自动切换其他可用长上下文免费模型。
  2. **Tier 2（CLI 独立强模型）**：在 `.env` 配置 `CITELINE_SYNTH_LLM_BASE_URL / API_KEY / MODEL` 后，`citeline shortlist --track deep_dive --synthesize` 自动调用独立强模型并内置回退主模型。
  3. **Tier 3（本地离线保底）**：所有外部端点不可用时，自动降级为本机 OpenAI 兼容本地引擎（如 Atomic Engine `Qwen4-35B-A3B` / Ollama）短编号 `E1..E20` 跨条合成，单并发串行执行、超时 ≥180s、严禁与其他本地引擎抢占显存。

## 1. 前置检查
1. 确认目标 `brief.json` 已通过 `FactGate` 且 `evidence_gaps` 为空（或已明确补充说明）。
2. 确认本地 OmniVoice 引擎可用（通过 `CITELINE_TTS_PYTHON` / `CITELINE_TTS_SCRIPT` 或 `--tts-python` / `--tts-script` 指定，默认使用已锁定的 `.pt` 声纹如 `female_news_low`，禁止整期直接用 `--instruct` 逐句抽卡，方案 A 默认 `speed=0.86`、`pause_ms=200` 并控制实际语速在 `260–300` 字/分钟舒适区间；配音词典通过 `config/tts_pronunciation.yaml` 维护，混音默认开启 `-16.0 LUFS` EBU R128 响度标准化）。
3. 确认本机 Microsoft Edge 可由 Playwright `channel="msedge"` 正常启动（日常文字卡默认走离线 `editorial_html` 报刊剪报引擎，仅需为少数 `news_photo` 提取非商业图库实景图）。
4. **出片与改代码严格解耦**：日常执行「制作新一期《引线简报》」时，**严禁顺手修改 `src/citeline/` 引擎源码**；发现任何流水线缺陷或视觉/语音瑕疵，统一登记待办、单独开启工程迭代工单处理。

## 2. 推荐生产路径（方向 B：Agent 总编导一键接手标准流程，方案 A 标准）

当用户在新对话中说「开始制作新一期《引线简报》」或给出选好的期次目录 / `brief.json` 列表时，**优先走方向 B**（主 Agent 担任总编导 + Citeline 负责确定性取证、TTS、Whisper 对齐与 NVENC 渲染）。本期整体按 **方案 A（单期 `5–6` 条、单条 `320–480` 字、总长 `6–9` 分钟；极简开场、纯干声无 BGM、静态右侧看板娘、干脆收尾）** 执行：

### Step 1：确认环境与输入素材（零外部云端 LLM，全程由当前主模型完成）
- **严禁调用云端 DeepSeek API**：《引线简报》全流程（选品终审、一手原文阅读与事实核验、出稿、分镜）统一由**当前对话主模型**直接完成，不调 `citeline investigate` 的外部 DeepSeek API，也不依赖本地 8080 引擎。
- **Python 解释器**：优先使用项目隔离虚拟环境 `.venv/Scripts/python.exe`（已预装 `faster-whisper`、`pyJianYingDraft`、`zhconv` 与核心依赖；严禁向全局 Anaconda `base` 安装包）。
- **读取选题与一手全文（严格闭卷 + 时效/跨境双轨合规）**：
  - 若尚未选品：先执行免 LLM 规则采集 `python -m citeline shortlist --sources config/sources.editorial.example.yaml --data-dir data/brief_live --track reference --no-auto-start`，由主模型亲自精选 **5–6 条（最多 7 条）**跨题材新闻；对归档 `raw_text` 不足 150 字的免费权威网页直接补抓正文入库，随后由主模型直接通读一手全文并落盘 `t*_brief.json`（零外部 API 调用）。
  - **72 小时时效红线**：核心事件发生超过 `72` 小时的旧闻，仅在当日有新披露、官方通报、司法判决或深度回访时方可选入，且**口播前两句必须交代当日触发点**。
  - **跨境信源双轨制**：允许用 `BBC中文`、`NYT中文`、`Bloomberg` 等境外源交叉核验事实，但**B 站展示卡片必须优先绑定或补采国内权威转引源**，严禁 `restricted_visual_sources`（`BBC中文`/`NYT中文`/`纽约时报`/`VOA`/`美国之音`/`自由亚洲`）露出在 B 站画面或右下角信源标中。
  - 若已有 `data/studio_episodes/<ep>/briefs/t*_brief.json`：直接读取各 `brief.json` 与对应归档 `raw_text`（**严格闭卷**，严禁自行联网编造库外事实；发现同一简报混入 2 条无关独立新闻时，自动拆分为独立章节）。

### Step 2：单真相源（SSOT）写作、方案 A「四件套」与人工审稿硬闸门
1. **极简首尾 + 去播音腔软串联 + 纯干声无 BGM**：
   - 开场仅留 1 句简短报幕（`"欢迎收看本期引线简报。"`，居中 `host_center`），紧接直接进入第一条正文；结尾仅留干脆结语（`"好的，本期引线简报就是这些，我们下期再见。"`），不加“一键三连/评论区聊聊”等套话；正文全程纯干声无 BGM。
   - **严禁使用播音腔过渡水句**（如 `先来看…的最新调度`、`再看…引发热议`、`产经市场关注`、`宏观面来看`、`最后来看`、`备受关注`、`最新进展`）。
   - 相邻两条存在主题、地域或逻辑关联时，可用 **5–15 字极短自然句**顺滑衔接（如“小电驴新国标落地第二天，外卖新国标也来了”“结婚率要救，白酒也要救了”）；无关联时**直接抛具体数字或强反差硬事实冷切**。
2. **单条 `320–480` 字「参考信息四件套」写作骨架（多源拼图）**：
   - **多源拼图**：每条优先聚合 **2–3 个不同归档信源**（部委/公告原文 + 权威媒体调查/采访 + 利益相关方/专家表态），告别 180 字单源压缩通稿，单条控制在 **`320–480` 字**（`5–6` 条总长 `6–9` 分钟）。
   - **四件套密度要求**（对齐 `data/benchmark/reference_corpus_profile.json` 基准）：
     1. **硬事实与关键条款**：直奔核心数字、生效时间点与决定现实行为的关键约束（不漏掉国标生效日、可否随时赎回、投票票数等关键细节）；
     2. **高比例原话直引 & 借嘴立意**：全片力争 **≥70% 章节**包含至少 1 处精准直引原话（一线从业者、当事人、专家或权威评论的犀利原话），靠事实与原话立观点，严禁 AI 评价腔；
     3. **纵向/横向正反对照**：凡涉及宏观经济数据、企业动作、地方政策，必须补充历史时间线、同类案例对照，或一手材料中的另一面/冷热温差，严禁单边报喜通稿；
     4. **微观切口 + 克制收尾**：尽量用具体算账、口径拆解或个体体感落地抽象议题，结尾 1 句冷静点出制度边界、执行难点或后续观察锚点。
3. **结构化分镜与 `data_cards.py` 静态数据图卡**：
   - **单条单章与完整短标**：严格 **1 条新闻 = 1 个底部章节**；每章手写完整语义短标（`5–7` 个汉字），严禁正则截断或残留 `【独家】` 方括号。
   - **克制标红与首卡/续卡机制**：每条新闻仅挑 **2–3 处**逐字拷贝自 `raw_text` 的 `highlight_quote` 做红下划线证据卡，其余用 `context_clean`（或开场 `news_photo`）；同章节同信源首张文字卡保留完整报头，后续同源续卡自动切为透明底自适应浮卡（露出纸感网格）；**严禁把官方处置通报挂在媒体评论稿标题卡下**，口播点名某媒体时绑定信源须与该媒体一致。
   - **开场实景图选源规范**：为章节开场绑定 `news_photo` 时，优先选用正文充实、配图规范的同题主信源，避免绑定仅有几十字标题的短讯聚合条目。
   - **启用现成 `data_cards.py` 结构化图卡（不接 `motion_cards.py`）**：凡涉及宏观多项指标对照、企业募资/资金用途拆解、多地标准/排名对比的章节，编导须在 `brief.visual_cards` 中构造 1 张 `VisualDataCardSpec`（支持 `comparison_table` / `bar_chart` / `line_chart`），并在对应 `ScriptLine` 绑定 `visual_card_id`（单期推荐配置 **1–2 张**，打破纯文字审美疲劳）。
   - **整句视觉原子性与顿号禁劈行**：每个完整自然句（`tts_group`）锁定单一画面，严禁在顿号（`、`）后劈开并列短语或保留中置句号（`。`）；每张卡片驻留 ≥ 4.5 秒，全片 ASL 7–11 秒。
4. **SSOT 质检与人工审稿硬闸门（`strict_editorial_eval: true`）**：
   - 基于一手归档全文撰写完整连贯的中文口播稿并写入 `script.json`；执行 `citeline produce --stage script --reuse-script` 自动单向编译 `vo_lines.txt` 并运行 `script_eval.py` 输出带顶部自动质检摘要的 **`review_pack.md`**（开启严格编导标尺后，过渡水句、单条不足 320 字、单边报喜通稿、原话直引占比偏低、旧闻缺当日触发词与 `BBC中文` 等高敏展示源均会显式扣分与告警）。
   - **代码级硬审批 + 阻断门禁**：在用户明确确认“文稿通过 / 可以渲染”前，**严禁启动全片 TTS 配音或视频渲染**；用户放行后加 `--approve-script` 写入绑定当前文稿 SHA-256 的 `approval.json`；若存在 `blocking_issues`，程序将自动阻断 `--stage audio` / `--stage all`（测试可用 `--skip-approval-check`）。
   - **反向同步须显式声明**：默认禁止旧 `vo_lines.txt` 覆盖 `script.json`；仅当确实手工编辑了 `vo_lines.txt` 并显式传入 `--import-vo` 时才反向同步。
5. **去 AI 评价腔红线与口语防错**：
   - **去 AI 评价腔红线**：严禁使用`颇具讽刺意味的是`、`讽刺的是`、`堪称魔幻`、`值得深思`、`令人深思`、`不难看出`、`总而言之`、`综上所述`、`不可否认`、`……的边界正进一步收紧`；全片严控`值得注意的是`出现频次（≤1 次）。
   - **TTS 口语正则化与单句语速重试**：`_normalize_spoken_text` 自动加载 `config/tts_pronunciation.yaml`（如 `两重`、`调拨`、`胴体`、`倒损`），处理四位年份汉字化、3–8 位小数/整数量词及量词后数字停顿；`synthesize_voiceover` 对 `[2.1, 8.5]` 字/秒区间外的异常切片自动重试最多 2 次。
   - **多音字与生僻读音台账**：日常出片发现新的多音字或生僻读音时，先记录待办，期后统一维护 `config/tts_pronunciation.yaml`（出片期不直接改动词典或源码）。

### Step 3：音频预检闸门（`--stage audio`）→ 确定性出图、精对齐与 NVENC 渲染
1. **先过 `--stage audio` 音频预检（推荐，15 秒定位全部读音/断句问题）**：
   - 执行 `citeline produce --stage audio --reuse-script --approve-script ...` 仅合成 `vo.wav` 并输出 `wpm_audit`（不启 Playwright 与 FFmpeg 编码）；可用 `read_file` 先实听关键句，确认无多音字或气口误断后再进终版渲染。
2. **全量渲染（`--stage all`）**：
   - **离线报刊 HTML 引擎 + 续卡透明浮卡 + 公告防裁字**：`capture_episode_evidence_cards()` 默认使用 `editorial_html` 离线生成 2× 高清剪报卡（消费侧繁转简、段落 IDF 精准锚定 `context_clean`、同章同源续卡输出透明底 RGBA 浮卡、`news_photo` 文档公告类自动 `contain` 衬底防裁字、商业图库拦截）；全部卡片命中磁盘缓存且透明度状态一致时自动零启动 Edge。
   - **OmniVoice GPU 增量配音**：`synthesize_voiceover()` 锁定 `.pt` 声纹（默认 `female_news_low`，`speed=0.86`、`pause_ms=200`），`tts_cache/` 单句级缓存。
   - **中文精准强制对齐（`Qwen3-ForcedAligner` 优先 + `Faster-Whisper` 兜底）**：`manifest, stats = align_manifest_subtitles(..., backend="auto")`（必须显式解包元组），优先调用 `Qwen3-ForcedAligner-0.6B` 按 `tts_group` 切片对齐已知原文并清洗 `[t, t]` 零时长，未安装或失败时自动回退本地 `Faster-Whisper` → 字重比例切分，全程默认施加 **`lead_sec=0.12`** 广电字幕提前量。
   - **1080p30 NVENC 渲染 + EBU R128 响度标准化 + 封面 + B 站发布包**：`mix_broadcast_sfx(..., enable_loudnorm=True, target_lufs=-16.0)` + `render_video()` 输出成片（`data_cards.py` 静态图卡直出不走 `motion_cards.py`）、`cover_*.png` 与 1:1 时间戳 `bilibili_description.txt`。

### Step 4：原生直读成片自审闭环（95% 日常期次直接定稿）
- **渲染后置防呆门禁前置核查**：渲染完成后必须先核查 `manifest.json["visual_audit"]`，确认 `passed == true`（`cross_chapter_violations`、`stuck_card_warnings`、`dirty_text_warnings` 全部为空）才允许进入交付，不得仅凭多模态肉眼扫片放行。
- **必须直接调用 `read_file` 原生多模态读取最终 `.mp4`**，逐段核查：语速（`240–300` 字/分）、字幕与口播逐字对齐、红线卡与口播 1:1 匹配、底部章节高亮与换章时机、跨条翻报转场音效。
- 发现任何文案/红线/字幕问题时，直接改分镜并增量重跑（`tts_cache/` + 证据卡缓存复用，几十秒内出新版），**无需经过外部剪辑软件中转**。

### Step 5：可选人工精修逃生舱（剪映 7 轨解耦草稿）
仅当用户想手动拖拉卡片、加花字或微调个别字幕时，执行一键导出（或在 Studio 第 4 步点击「导出剪映多轨草稿」）：
```powershell
.venv\Scripts\python.exe -m citeline export-jianying `
  --out-dir data/studio_episodes/<ep>/video `
  --draft-name citeline_<ep>
```
导出 7 条完全独立轨道（背景纸面 / 独立新闻证据卡+转场+≥3s 缓慢推镜关键帧 / 主持人头像 / 底部章节栏 / 原生可编辑单行字幕 / 口播人声 / 独立广播音效），打开剪映专业版首页即可直接看到。

### Step 6：B 站直连投稿与后台数据回流（`citeline ops`）
1. **首次扫码 / 会话巡检**（单进程直连，不碰系统代理）：
   - `.venv\Scripts\python.exe -m citeline ops check --platform bilibili`（若返回 `auth_required`，运行 `ops login` 弹桌面 Edge 扫码保存至 `data/ops_state/bilibili_storage_state.json`）。
2. **防重发预检与直连投稿**：
   - 先过 `preflight_bilibili_publish`（≤80 字标题、≤2000 字简介、≤10 标签、高危落马官员拦截）与 `PublishGuard` 防重发锁。
   - **B 站 2026 投稿页实测 DOM 避坑**：封面按钮为 `+ 添加封面`（传图后依次点 `完成` → 弹窗 `16:9封面同步后预览` 点 `确认同步` → 若编辑框未关再点一次 `完成`）；必填项 `* 创作声明` 为 `<input placeholder>` 控件，须用 placeholder 定位并选择 `内容无需标注`；Playwright 严禁把 `text=` 混在 CSS 逗号选择器中。
3. **后台数据回流复盘**：
   - `.venv\Scripts\python.exe -m citeline ops analytics --platform bilibili` 无头拦截 `/x/web/archives` 真实播放/互动数据，增量落盘 90 天曲线至 `data/ops_state/analytics_history.json` 与 `daily_brief.md`。
4. **微信公号补充源注意**：原 `wewe-rss` 已归档停更，改用 `we-mp-rss`（`config.yaml` 切 `api` 模式，接入标准 RSS）时务必克制刷新频率，避免连续批量拉取触发微信公众平台频控。

---

## 2B. 全自动 CLI / Studio 三道闸门路径（批量备选）

### Gate 1：文稿与信源终审（`--stage script`，0 秒渲染成本）
```powershell
python -m citeline produce `
  --profile reference `
  --stage script `
  --brief data/<topic>/brief.json `
  --data-dir data/<topic> `
  --out-dir data/<topic>/video
```
生成 `vo_lines.txt` 与 `script.json` 后，**必须通读全文**并核对：
- [ ] `script_eval.py` 100 分制专业评分达标（目标 ≥ 85/100），按 4 拍倒金字塔编排；节点延迟通报首句已交代披露日期与主体。
- [ ] 按 `ShowProfile`（`reference` / `deep_dive` / 自定义 YAML）生成了自然开场与结语，短标与标题已剥离 `【独家】` 等方括号前缀，无残缺截断。
- [ ] 客观中立用词：官方定性前无“引燃”等隐含主观故意的动词；无低可信个人 UGC 搬运号混入；往期回溯仅限真实后续进展且 ≤10 字轻描淡写。
- [ ] L3 当期时间锚点优先且无空壳解读句，无同一事实重复播报，无词中/数字中截断、无引语动词后落句号、无“的”字后停顿，句首短语（如“好的”“随后”）已向前合并。
- [ ] `vo_lines.txt` 已按完整自然句合并（`merge_sentences=True`），四位年份已转汉字读法（`2025年` → `二零二五年`），量词后紧接数字已补防吞字停顿（如 `362只，7日`）。
- [ ] 若包含 `L3` 财政/公共投入章节，结尾已收束回核心争议矛盾，无悬空结束。

### Gate 2：静态图文审片板预检（`--stage review --reuse-script`，~15 秒）
```powershell
python -m citeline produce `
  --profile reference `
  --stage review `
  --reuse-script `
  --brief data/<topic>/brief.json `
  --data-dir data/<topic> `
  --out-dir data/<topic>/video
```
- **零覆盖原则**：Gate 2 与 Gate 3 默认携带 `--reuse-script`，直接复用 `script.json` 并同步人工在 `vo_lines.txt` 中的手改文本，不重复调用 LLM。
- **Citeline Studio（`127.0.0.1:8766`）定位**：轻量遥控器与审片预览器（云端主力默认并发；反重力直跑产出的期次亦可在 Studio 直接查看 100 分制评分条、预览成片与一键复制 B 站简介）。
打开 `data/<topic>/video/review_board.html`，10 秒扫完所有句级图文绑定：
- [ ] 无 `LOW_CRED_UGC` 或严重 `LOW_OVERLAP` 图文错位。
- [ ] 真实网页 2× DOM 隔离精裁/纵向拼接卡无伪造媒体标、无半截截断文字、无 `相关报道` 侧栏与 `订阅后继续阅读` 付费墙尾注；B 站视频页已展开完整 `<h1>`、保留 UP 主头像认证卡、去掉顶栏与底部广告，无空白黄块。
- [ ] 所有证据卡右下角均已清晰标注 `信源：<媒体名> · <日期>`；实景照片无商业图库（`视觉中国`/`VCG`/`Getty` 等）水印或署名。
- [ ] 如需强制重抓已缓存网页，可加 `--force-recapture`。

### Gate 3：增量 TTS 缓存 + NVENC 高速渲染与封面（`--stage all`）
```powershell
python -m citeline produce `
  --profile reference `
  --stage all `
  --reuse-script `
  --brief data/<topic>/brief.json `
  --data-dir data/<topic> `
  --out-dir data/<topic>/video `
  --out-mp4 data/<topic>/video/<topic>.mp4 `
  --cover `
  --host-avatar "<path_to_host_sticker.png>" `
  --tts-python "<path_to_omnivoice_python>" `
  --tts-script "<path_to_omnivoice_tts.py>" `
  --voice female_news_low `
  --fps 30
```
- **微调提速**：修改 `vo_lines.txt` 中某 1 句后重跑，`tts_cache/` 仅增量合成修改句（~2 秒）并毫秒级拼接 `vo.wav`；渲染器仅截唯一静态底图并直喂 `h264_nvenc`（热跑约 40–50 秒）。
- **热重渲注意**：运行 `.venv\Scripts\python.exe -m citeline rerender --out-dir <video_dir>` 会自动同步刷新 `manifest["images"]` 与 `manifest["transparent_cards"]` 并重建合成视频。

## 3. 成片与指标核验
1. **核查视觉防呆门禁输出**：渲染完成后必须先核查 `manifest.json["visual_audit"]`，确认 `passed == true`（`cross_chapter_violations`、`stuck_card_warnings`、`dirty_text_warnings` 全部为空）才允许进入交付，不得仅凭多模态肉眼扫片放行。
2. **检查 CLI 输出的 `wpm_audit`**：确认 `within_target == true`（`reference` 目标区间 `240–300` 字/分，`deep_dive` 目标区间 `205–270` 字/分）。
3. **原生直读成片审片（严禁仅看抽帧或用 `ffmpeg` 切片代看）**：
   - **直接调用 `read_file` 原生读取生成的成片 `.mp4`**，同步核验音画同步、配音语速、2s 开/闭场 `host_center` 居中镜、非商业图库 `news_photo` 实景照（公告文档不裁字）、首卡带题+同源续卡透明底自适应浮卡（紫纸网格透出无白框遮挡）、`data_cards.py` 数据图卡、跨条 0.40s 翻报转场音效与条内 0.17s 柔化过渡。
   - 同步核验封面 PNG：B 站 **4:3 + 16:9 双安全区**（居中 `x=240..1680`）内主/副标题与贴纸不被裁切、无 `【独` 等残缺方括号短标、无单字孤行换行。
   - 核验 UI 洁净度与对位：无杂乱顶栏、无广告/侧栏/半截文字/付费墙尾注，全卡右下角清晰标注 `信源`（不含 `BBC中文` 等高敏展示源），**每句口播数字与红下划线 1:1 精准对位**、无量词+数字吞字误读，右侧保留 `ShowProfile.palette` 定制光晕/圆徽章与悬浮栏目名，底部 **5–6 格自适应字号章节栏**与进度条 1:1 对齐。
4. **核验成片流信息**：
   ```powershell
   ffprobe -v error -show_entries format=duration,size -show_entries stream=codec_type,codec_name,width,height,r_frame_rate -of json data/<topic>/video/<topic>.mp4
   ```
   确认输出为 `1920x1080`、`30/1` fps、`h264` + `aac` 且时长与 `timeline.json` 一致。

## 4. 双节目形态视觉与叙事速查对照（直读原片基准）

| 维度 | `reference`（快讯读报，如《引线简报》方案 A） | `deep_dive`（深度评述，如《引线观察》） |
| :--- | :--- | :--- |
| **体量与开场** | 5–6 条/期、单条 320–480 字（6–9 分钟），~2s `host_center` 极简报幕开/闭场 + 零水句冷切/短句软串联 + 跨条 0.40s 翻报转场音效（全程纯干声无 BGM） | 片头后 30s 客观事实定锚抛核心问题 → 明确核心论点 → 历史纵深与量化证据层层展开 |
| **底图与构图** | 纸感网格 + 35%+ 呼吸留白，配色由 `ShowProfile.palette` 动态驱动，左侧 `1320×660` 卡片 + 右侧静态圆形主播徽章 | 深蓝星空底图，放弃右侧大人物框，居中最大化图表/地图/对比表格可读面积，右下角极简角标 |
| **卡片节奏** | 高频轮换：非商业图库实景照/防裁字公告图（`news_photo`）/ 离线报刊剪报首卡（`editorial_clipping`/`context_clean`）/ 透明底自适应续卡 / 1–2 张 `data_cards.py` 图卡（全卡右下角标 `信源`） | 空间地图、多届趋势柱状图、量化对照表、历史事件对照为主 |
| **底部导航** | 底部深色章节栏（当前章深红/紫蓝高亮），与进度条 1:1 对齐 | 单一深度议题不设底部章节栏，底部仅留居中白字黑描边字幕 |
