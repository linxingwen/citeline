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
- 核心文稿存档仓库：`bedtimenews/bedtimenews-archive-contents`（《睡前消息》《参考信息》《每日新闻》Markdown 文稿归档）
- 在线阅读站：`https://archive.bedtime.news/`
- 播客站点仓库：`bedtimenews/podcasts`
- 第三方镜像/抓取仓库：`mdark-org/btnews`、`AlkeySheng/Beforegoingtobednews`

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
- [ ] 新闻正文高亮完整无数字截断；B 站视频页已自动展开完整 `<h1>` 标题、隐藏右侧推荐栏，且无空白黄色高亮块。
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

## 3. 成片与指标核验
1. **检查 CLI 输出的 `wpm_audit`**：确认 `within_target == true`（`reference` 目标区间 `240–300` 字/分，`deep_dive` 目标区间 `205–270` 字/分）。
2. **检查 `previews/` 与封面 PNG**：
   - 封面主/副标题无单字孤行换行，右侧主播贴纸清晰。
   - 左侧证据卡无重叠悬浮 `信源` 标签，右侧仅保留暖色光晕与圆形主播徽章，底部章节宽度与顶部橙色进度条 1:1 对齐。
3. **核验成片流信息**：
   ```powershell
   ffprobe -v error -show_entries format=duration,size -show_entries stream=codec_type,codec_name,width,height,r_frame_rate -of json data/<topic>/video/<topic>.mp4
   ```
   确认输出为 `1920x1080`、`30/1` fps、`h264` + `aac` 且时长与 `timeline.json` 一致。
