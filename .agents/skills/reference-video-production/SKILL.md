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

## 2. 口播稿（`vo_lines.txt`）自检清单
生成 `vo_lines.txt` 后，**必须通读全文**并核对以下五项后再调用 TTS：
- [ ] 开篇有《参考信息》式导语（`欢迎收看本期参考核验...`）与时间线核对预告。
- [ ] 全文严格按 `event_time` 升序推进，无同一事实重复播报。
- [ ] 无词中/数字中截断（如“调/查”“7/9.59”），无“的”字后单独停顿。
- [ ] 配音合并、字幕拆分：`vo_lines.txt` 已按完整自然句合并（`merge_sentences=True`），四位年份已转为汉字读法（`2025年` → `二零二五年`）。
- [ ] 若包含 `L3` 财政/公共投入章节，结尾已收束回核心争议矛盾，无悬空结束。

## 3. 执行合成命令
```powershell
python -m citeline produce `
  --brief data/<topic>/brief.json `
  --data-dir data/<topic> `
  --out-dir data/<topic>/video `
  --out-mp4 data/<topic>/video/<topic>.mp4 `
  --tts-python "<path_to_omnivoice_python>" `
  --tts-script "<path_to_omnivoice_tts.py>" `
  --voice male_young_low `
  --fps 30
```

## 4. 视觉与成片核验
1. **检查 `evidence_cards/`**：抽检新闻正文（确认完整 `quote` 黄色高亮、无数字截断）与 B 站视频页（确认显示视频画面、标题与 UP 主账号信息，无登录/静音遮罩）。
2. **检查 `previews/` 三帧截图**：
   - 左侧证据卡无重叠/遮挡的悬浮 `信源` 标签。
   - 右侧仅保留暖色光晕与圆形徽章，无工程字段卡片。
   - 底部章节宽度与顶部橙色进度条 1:1 对齐。
3. **核验成片流信息**：
   ```powershell
   ffprobe -v error -show_entries format=duration,size -show_entries stream=codec_type,codec_name,width,height,r_frame_rate -of json data/<topic>/video/<topic>.mp4
   ```
   确认输出为 `1920x1080`、`30/1` fps、`h264` + `aac` 且时长与 `timeline.json` 一致。
