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
- **Stage 3 跨条深度选题终审 3 层冗余链（防止单一模型失效）**：
  1. **Tier 1（Agent 首选，零额外 API 费）**：运行 `citeline shortlist --track deep_dive --export-synth-pack data/deep_dive_live/synth_pack.json`，将候选包 + `data/benchmark/golden_topics.json`（60 期《睡前消息》）交由 `subq-savant-1.4` MCP 跨条合成 3 个可证伪深度提案，再用 `--import-proposals` 回填渲染；若 `subq` 限流或不可用，通过 `list_opencode_free_models` 自动切换其他可用长上下文免费模型。
  2. **Tier 2（CLI 独立强模型）**：在 `.env` 配置 `CITELINE_SYNTH_LLM_BASE_URL / API_KEY / MODEL` 后，`citeline shortlist --track deep_dive --synthesize` 自动调用独立强模型并内置回退主模型。
  3. **Tier 3（本地离线保底）**：所有外部端点不可用时，自动降级为本机 OpenAI 兼容本地引擎（如 Atomic Engine `Qwen4-35B-A3B` / Ollama）短编号 `E1..E20` 跨条合成，单并发串行执行、超时 ≥180s、严禁与其他本地引擎抢占显存。

## 1. 前置检查
1. 确认目标 `brief.json` 已通过 `FactGate` 且 `evidence_gaps` 为空（或已明确补充说明）。
2. 确认本地 OmniVoice 引擎可用（通过 `CITELINE_TTS_PYTHON` / `CITELINE_TTS_SCRIPT` 或 `--tts-python` / `--tts-script` 指定，默认使用已锁定的 `.pt` 声纹如 `female_news_low`，禁止整期直接用 `--instruct` 逐句抽卡，按新闻播报 260–290 字/分钟标准默认 `speed=0.84`、`pause_ms=260`）。
3. 确认本机 Microsoft Edge 可由 Playwright `channel="msedge"` 正常启动。

## 2. 三道轻量闸门生产流程（严禁“先出成片再返工”）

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
- [ ] 按 `ShowProfile`（`reference` / `deep_dive` / 自定义 YAML）生成了自然开场与结语。
- [ ] 客观中立用词：官方定性前无“引燃”等隐含主观故意的动词；无低可信个人 UGC 搬运号混入。
- [ ] 全文严格按 `event_time` 升序推进，无同一事实重复播报，无词中/数字中截断，无“的”字后停顿，句首短语（如“好的”“随后”）已向前合并。
- [ ] `vo_lines.txt` 已按完整自然句合并（`merge_sentences=True`），四位年份已转汉字读法（`2025年` → `二零二五年`）。
- [ ] 若包含 `L3` 财政/公共投入章节，结尾已收束回核心争议矛盾，无悬空结束。

### Gate 2：静态图文审片板预检（`--stage review`，~15 秒）
```powershell
python -m citeline produce `
  --profile reference `
  --stage review `
  --brief data/<topic>/brief.json `
  --data-dir data/<topic> `
  --out-dir data/<topic>/video
```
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
   - 同步核验封面 PNG：B 站 **4:3 + 16:9 双安全区**（居中 `x=240..1680`）内主/副标题与贴纸不被裁切、无单字孤行换行。
   - 核验 UI 洁净度：无杂乱顶栏、无广告/侧栏/半截文字/付费墙尾注，全卡右下角清晰标注 `信源`，右侧保留 `ShowProfile.palette` 定制光晕/圆徽章与悬浮栏目名，底部章节与进度条 1:1 对齐。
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
