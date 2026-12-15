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
2. 确认本地 OmniVoice 引擎可用（通过 `CITELINE_TTS_PYTHON` / `CITELINE_TTS_SCRIPT` 或 `--tts-python` / `--tts-script` 指定，默认使用已锁定的 `.pt` 声纹如 `female_news_low`，禁止整期直接用 `--instruct` 逐句抽卡，按新闻播报 260–290 字/分钟标准默认 `speed=0.84`、`pause_ms=260`）。
3. 确认本机 Microsoft Edge 可由 Playwright `channel="msedge"` 正常启动。

## 2. 推荐生产路径（方向 B：Agent 总编导一键接手标准流程，极省 Token）

当用户在新对话中说「开始制作新一期《引线简报》」或给出选好的期次目录 / `brief.json` 列表时，**优先走方向 B**（主 Agent 担任总编导 + Citeline 负责确定性取证、TTS、Whisper 对齐与 NVENC 渲染），无需额外上下文即可一次成片：

### Step 1：确认环境与输入素材（极简上下文）
- **Python 解释器**：优先使用项目隔离虚拟环境 `.venv/Scripts/python.exe`（已预装 `faster-whisper`、`pyJianYingDraft` 与核心依赖；严禁向全局 Anaconda `base` 安装包）。
- **读取选题与简报**：
  - 若尚未选品：先执行 `python -m citeline shortlist --sources config/sources.editorial.example.yaml --data-dir data/brief_live --track reference --llm-judge`，精选 **5–7 条**跨题材新闻并跑 `investigate`。
  - 若已有 `data/studio_episodes/<ep>/briefs/t*_brief.json`：直接读取各 `brief.json` 的核验 `claims` 与 `raw_text`（**严格闭卷**，严禁自行联网编造库外事实；发现同一简报混入 2 条无关独立新闻时，自动拆分为独立章节）。

### Step 2：总编导直出结构化分镜（零事后猜词误差）
由主 Agent 一次性统筹全片，直接生成结构化 `VideoScript` + `vo_lines.txt`：
1. **单条单章与完整短标**：严格 **1 条新闻 = 1 个底部章节**；每章手写完整语义短标（`5–7` 个汉字，如 `跨省医保结算`、`CAR-T进医保`、`四川民生预算`），严禁正则截断或残留 `【独家】` 方括号。
2. **克制标红与声画严格一致**：
   - 每条新闻仅挑 **2–3 处**最具数字/结论反差的原文金句做 `highlight_quote`（必须**逐字拷贝自 `raw_text`**），切为红下划线证据卡；
   - 其余过渡/背景/归因句统一绑定无红线洁净原文卡（`clean_{item_id[:10]}`）或实景照（`news_photo`），严禁出现「画面划红线 A、口播讲 B」。
3. **整句视觉原子性（0 半句切卡）**：每个完整自然句（`tts_group`）锁定单一画面，所有切镜 100% 落在句号停顿处；每张卡片驻留 ≥ 4.5 秒，全片平均镜头时长（ASL）控制在 7–11 秒。
4. **三段式纵深、原话直引与去 AI 评价腔（对标 100 期《参考信息》正文基准）**：
   - 每条打破 250 字短平快均等模板，按素材丰度展开为 **450–720 字**（素材偏简则 260–480 字不注水）的**三段式纵深**：① 领域锚点/相邻条软串联 + 核心事实与关键数字 → ② 制度规则/历史同类“合订本”对照/权威媒体评论或微观算账（纯事实并置白描） → ③ 1–2 处原话直引（中文双引号）与冷峻事实收尾（不留悬空、不上价值）。
   - **去 AI 评价腔红线**：严禁使用`颇具讽刺意味的是`、`讽刺的是`、`堪称魔幻`、`值得深思`、`令人深思`、`不难看出`、`总而言之`、`综上所述`、`不可否认`、`……的边界正进一步收紧`；全片严控`值得注意的是`出现频次（≤1 次）。
   - 四位年份转汉字（`2026年` → `二零二六年`），量词后紧接数字补逗号（`362只，7日`），英文缩写按播报习惯确认读音。

### Step 3：确定性取证、TTS、Faster-Whisper 精对齐与 NVENC 渲染
调用 Citeline 确定性引擎完成以下 4 步（CLI `produce` 已自动串联）：
1. **Playwright 2× 真实网页 DOM 隔离精裁**：`capture_episode_evidence_cards()` 自动生成红线卡、无红线 `clean_*` 卡与去商用水印实景照（自动抑制内嵌乱版图表/图注噪点）。
2. **OmniVoice GPU 增量配音**：`synthesize_voiceover()` 锁定 `.pt` 声纹（默认 `female_news_low`，`speed=0.84`、`pause_ms=260`），`tts_cache/` 单句级缓存。
3. **Faster-Whisper 毫秒级字幕精对齐**：`manifest, stats = align_manifest_subtitles_with_whisper()`（必须显式解包元组）基于真实 WAV 词级时间戳重写组内分句切点，并默认施加 **`lead_sec=0.12`** 广电字幕提前量（消除逗号/数字处滞后），未安装 `faster-whisper` 时自动优雅回退字重比例切分。
4. **1080p30 NVENC 渲染 + 封面 + B 站发布包**：`mix_broadcast_sfx()` + `render_video()` 输出成片、`cover_*.png` 与 1:1 时间戳 `bilibili_description.txt`。

### Step 4：原生直读成片自审闭环（95% 日常期次直接定稿）
- **必须直接调用 `read_file` 原生多模态读取最终 `.mp4`**，逐段核查：语速（`240–300` 字/分）、字幕与口播逐字对齐、红线卡与口播 1:1 匹配、底部章节高亮与换章时机、跨条翻报转场音效。
- 发现任何文案/红线/字幕问题时，直接改分镜并增量重跑（`tts_cache/` + 证据卡缓存复用，几十秒内出新版），**无需经过外部剪辑软件中转**。

### Step 5：可选人工精修逃生舱（剪映 7 轨解耦草稿）
仅当用户想手动拖拉卡片、加花字或微调个别字幕时，执行一键导出（或在 Studio 第 4 步点击「导出剪映多轨草稿」）：
```powershell
.venv\Scripts\python.exe -m citeline export-jianying `
  --out-dir data/studio_episodes/<ep>/video `
  --draft-name citeline_<ep>
```
导出 7 条完全独立轨道（背景纸面 / 独立新闻证据卡+转场 / 主持人头像 / 底部章节栏 / 原生可编辑单行字幕 / 口播人声 / 独立广播音效），打开剪映专业版首页即可直接看到。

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
- **微调提速**：修改 `vo_lines.txt` 中某 1 句后重跑，`tts_cache/` 仅增量合成修改句（~2 秒）并毫秒级拼接 `vo.wav`；渲染器仅截唯一静态底图并直喂 `h264_nvenc`（3 分钟 1080p30 热跑约 40–50 秒）。
- **热重渲注意**：若仅重截了 `evidence_cards/*.png` 并复用旧 `manifest.json` 渲染，必须同步刷新 `manifest["images"]` 中的 base64 图像缓存，否则渲染器仍会输出旧图。

## 3. 成片与指标核验
1. **检查 CLI 输出的 `wpm_audit`**：确认 `within_target == true`（`reference` 目标区间 `240–300` 字/分，`deep_dive` 目标区间 `205–270` 字/分）。
2. **原生直读成片审片（严禁仅看抽帧或用 `ffmpeg` 切片代看）**：
   - **直接调用 `read_file` 原生读取生成的成片 `.mp4`**，同步核验音画同步、配音语速、2s 开/闭场 `host_center` 居中镜、3–5s 非商业图库 `news_photo` 实景照、2× 真实网页隔离精裁/纵向拼接卡、跨条 0.40s 翻报转场音效与条内 0.17s 柔化过渡。
   - 同步核验封面 PNG：B 站 **4:3 + 16:9 双安全区**（居中 `x=240..1680`）内主/副标题与贴纸不被裁切、无 `【独` 等残缺方括号短标、无单字孤行换行。
   - 核验 UI 洁净度与对位：无杂乱顶栏、无广告/侧栏/半截文字/付费墙尾注，全卡右下角清晰标注 `信源`，**每句口播数字与红下划线 1:1 精准对位**、无量词+数字吞字误读，右侧保留 `ShowProfile.palette` 定制光晕/圆徽章与悬浮栏目名，底部 **5–7 格自适应字号章节栏**与进度条 1:1 对齐。
3. **核验成片流信息**：
   ```powershell
   ffprobe -v error -show_entries format=duration,size -show_entries stream=codec_type,codec_name,width,height,r_frame_rate -of json data/<topic>/video/<topic>.mp4
   ```
   确认输出为 `1920x1080`、`30/1` fps、`h264` + `aac` 且时长与 `timeline.json` 一致。

## 4. 双节目形态视觉与叙事速查对照（直读原片基准）

| 维度 | `reference`（快讯读报，如《参考信息》） | `deep_dive`（深度评述，如《睡前消息》） |
| :--- | :--- | :--- |
| **开场/结构** | ~2s `host_center` 居中镜开/闭场，第 2 句即切 `news_photo`（3–5s），多条新闻按事实顺叙 + 跨条 0.40s 翻报转场音效 | 片头后 30s 客观事实定锚抛核心问题 → 明确核心论点 → 历史纵深与量化证据层层展开 |
| **底图与构图** | 纸感网格 + 35%+ 呼吸留白，配色由 `ShowProfile.palette` 动态驱动，左侧 `1320×660` 卡片 + 右侧圆形主播徽章 | 深蓝星空底图，放弃右侧大人物框，居中最大化图表/地图/对比表格可读面积，右下角极简角标 |
| **卡片节奏** | 4–8s 高频轮换：非商业图库现场照（`news_photo`）/ 2× 真实网页 DOM 隔离精裁与纵向拼接卡（全卡右下角标 `信源`）/ B 站留 UP 主头像洁净截图 | 空间地图、多届趋势柱状图、量化对照表、历史事件对照为主 |
| **底部导航** | 底部深色章节栏（当前章深红/酒红高亮），与进度条 1:1 对齐 | 单一深度议题不设底部章节栏，底部仅留居中白字黑描边字幕 |
