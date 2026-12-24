---
name: reference-video-production
description: >-
  Standard operating procedure for producing Reference-Info (参考信息) style
  fact-checked videos in Citeline (shortlist -> script.json SSOT -> review_pack
  approval gate -> OmniVoice GPU TTS -> editorial_html cards -> deterministic
  1080p30 Canvas render). Use whenever generating, auditing, or debugging
  《引线简报》 videos.
---

# 《引线简报》制作 SOP（方向 B + 方案 A 标准）

> **核心定位**：当前对话主模型担任总编导（闭卷选品、通读一手原文、撰写 `script.json`），Citeline 负责确定性采集、质检、离线报刊卡、`data_cards.py` 图表、OmniVoice GPU 配音、强制对齐与 NVENC 渲染。
> **体量基准（紧凑快讯）**：单期 **5–6 条**（最多 7 条）、单条 **220–450 字**（与 `profiles/yinxian_brief.yaml` 及 `script_eval.py` 对齐）、总长 **5–7 分钟**；极简报幕开/闭场、正文纯干声无 BGM、静态右侧看板娘。
> **写稿最高优先级**：`自然口播人话 > 信息密度 > 形式字数`——严禁为凑字数注水，也严禁为压字数砍主谓宾或造电报词。
> **脚本格式样板**：直接参照 [docs/script_example.json](file:///c:/Users/jinx/Desktop/proj/citeline/docs/script_example.json)（≤40 行最小合法契约，无需通读往期整份脚本）。

---

## Step 1：采集、选品与闭卷核验（零外部云端 LLM）

1. **免 LLM 采集与选品**（使用 `.venv/Scripts/python.exe`）：
   ```powershell
   .venv\Scripts\python.exe -m citeline shortlist `
     --sources config/sources.editorial.example.yaml `
     --data-dir data/brief_live --track reference
   ```
   - 从活跃免登录源（以 `config/sources.editorial.example.yaml` 启用项为 SSOT，不写死条数）中精选 **5–6 条**跨题材新闻（覆盖民生政策、宏观产业、公司财报、司法问责、公共安全、国际与跨国科技），主题相关条目相邻排布便于短句软串联。
   - **选品停顿门禁**：`shortlist` 完成后默认立即停顿，交由制片人（对话或本地 Studio 选品台）拍板当期选题后再进入补抓与写稿（除非用户已明确指定全部选题）。
   - 对归档 `raw_text` 不足 150 字的免费权威网页补抓正文入库，主模型通读一手全文并落盘 `data/studio_episodes/<ep>/briefs/t*_brief.json`；**严格闭卷**，严禁编造库外事实。
2. **时效与 B 站跨境合规红线**：
   - **72 小时时效红线**：核心事件发生超过 `72` 小时的旧闻，仅在当日有新披露/通报/判决/回访时可选入，且**口播前两句必须交代当日触发点**。
   - **跨境信源双轨制**：允许用 `BBC中文`、`NYT中文`、`Bloomberg` 等核验事实，但**严禁 `restricted_visual_sources`**（`BBC中文`/`NYT中文`/`纽约时报`/`VOA`/`美国之音`/`自由亚洲`）露出在 B 站画面或角标中，跨境议题须优先绑定国内权威转引源。
   - **频道连续性与防冷饭闭环（`channel_memory.db` 单一真相源）**：
     - `citeline shortlist` 自动查询 `data/memory/channel_memory.db`（跨《引线简报》与《引线观察》），按三态标出 `NEW` / `FOLLOWUP_CANDIDATE`（`[续集候选]`，附 1 行往期关联）/ `DUPLICATE_SUSPECT`（降权折叠至文末，不删除）；
     - 凡命中高危冷饭或续集的条目，须在 `brief` 中显式填写 `continuity_status`（`followup` / `distinct_same_entity`）、`continuity_ref` 与实质增量 `delta_fact`，由 `script_eval.py` 确定性门禁把关并同步渲染进 `01_script_review.md`。
     - 仅在确有前后进展对照价值时用 ≤10 字轻描淡写带过，跨期导流统一放 B 站简介底部。

---

## Step 2：SSOT 写稿（`script.json`）、分镜与人工审稿硬闸门

### 1. 叙事与「参考信息四件套」写作标准
- **极简首尾 + 去播音腔**：开场仅 1 句 `"欢迎收看本期引线简报。"`（`host_center`），结尾仅 1 句 `"好的，本期引线简报就是这些，我们下期再见。"`；**严禁过渡水句**（`先来看`/`再看`/`最后来看`/`产经市场关注`/`宏观面来看`/`引发热议`/`备受关注`/`最新进展`）。相邻条目有关联时用 **5–15 字自然短句**软串联，无关联时直接抛硬数字冷切。
- **单条 220–450 字多源拼图**：遵循 `自然口播人话 > 信息密度 > 形式字数`，每条优先聚合 **2–3 个不同归档信源**，落实四件套：
  1. **硬事实与关键条款**：直奔核心数字、生效时间点与关键约束；
  2. **高比例原话直引（≥70% 章节）**：引用一线从业者、当事人、专家或权威评论原话立意；
  3. **纵向/横向正反对照**：补历史时间线、同行案例或冷热温差，严禁单边报喜通稿；
  4. **微观切口 + 克制收尾**：用具体算账/口径拆解落地，结尾 1 句冷静点出制度边界或后续观察锚点。
- **去 AI 评价腔红线**：严禁使用 `颇具讽刺意味的是`、`讽刺的是`、`堪称魔幻`、`值得深思`、`令人深思`、`不难看出`、`总而言之`、`综上所述`、`不可否认`、`……的边界正进一步收紧`；全片 `值得注意的是` ≤1 次；官方定性前禁用隐含主观故意的动词。
- **自然口播红线**：严禁为迎合单行字数限制而强行砍掉主谓宾/介词、或生造非通用缩略词（如“基层风腐”“公共高空”“核查注销”）；单句塞不下必须拆成两句自然短口播，彻底杜绝电报体。

### 2. 结构化分镜与静态数据图卡
- **1 条新闻 = 1 个完整短标章节**：手写**自然完整、符合正常中文阅读习惯的 5–8 字短语**，剥离 `【独家】` 等方括号前缀，严禁过度压缩成电报体或生硬简写（避免“令退”“续征”“新通报”这类不自然缩略）。
- **开场实景图选源规范**：绑定 `news_photo` 时，**必须选用归档正文 ≥300 字、配图规范的同题主报道源**，严禁绑定几十宇标题的短讯聚合条目（`script_eval.py` 自动告警拦截）；商业图库（`视觉中国`/`VCG`/`Getty` 等）自动熔断降级。
- **克制标红 + 首卡/续卡透明浮卡**：每条仅挑 **2–3 处**逐字拷贝自 `raw_text` 的 `highlight_quote` 做 `editorial_clipping` 红下划线卡，其余用 `context_clean`；同章节同文章首张文字卡带完整报头，后续续卡自动输出透明底 RGBA 浮卡；严禁把官方通报挂在评论稿标题下，口播点名媒体与绑定信源须 100% 一致。
- **启用 `data_cards.py` 静态图卡**：全期为数字最密集的 **1–2 条**新闻在 `brief.visual_cards` 构造 `VisualDataCardSpec`（`bar_chart` / `line_chart` / `comparison_table`）并绑定 `visual_card_id`。
  - **`series` 唯一合法扁平格式**（严禁嵌套 `{"name":..., "labels":[...], "values":[...]}`，否则将被 `validate_visual_card_spec()` 与 `visual_audit` 硬拦截）：
    ```json
    [{"label": "2026年9月", "value": 123.4, "unit": "亿元", "style": "muted"}, {"label": "2026年11月", "value": 234.5, "unit": "亿元", "style": "highlight"}]
    ```
- **整句原子性与自然断句**：同一 `tts_group` 锁定单一画面；严禁中置句号（`。`）、顿号（`、`）行尾劈行、闭合标点（`》”’）】」』`）前切分；每卡驻留 ≥4.5s。
- **TTS 口语正则与多音字台账**：`_normalize_spoken_text` 自动加载 `config/tts_pronunciation.yaml` 并转换 3–8 位整数/小数/百分比/四位年份；日常出片发现新多音字或生僻读音时仅在本期 `spoken_text` 绕过并记入 `data/bugs_todo.md`，期后统一维护词典。

### 3. 生成 `review_pack.md` 并暂停于审稿闸门
```powershell
.venv\Scripts\python.exe -m citeline produce `
  --profile profiles/yinxian_brief.yaml --stage script --reuse-script `
  --brief data/studio_episodes/<ep>/briefs/t1_brief.json ... `
  --data-dir data/brief_live --out-dir data/studio_episodes/<ep>/video `
  --episode-title "引线简报 YYYY年MM月DD日"
```
- `script.json` 为唯一真相源（仅显式 `--import-vo` 才允许由 `vo_lines.txt` 反向同步）；
- `review_pack.md` 顶部自动汇总：`strict_editorial_eval` 得分、阻断项、合规告警、`news_photo` 选源告警与**高危读音抽听清单**（全量分章告警，不再硬截断前 5 条）；
- 同阶段自动在 `data/studio_episodes/<ep>/handoff/` 生成 `01_script_review.md`（引导头 `≤600` 字符、轮次 diff、`decisions.md` 已锁定项、`---` 下方「## 往期关联纸条」）并初始化 `decisions.md`（已存在不覆盖）；模板统一位于 `config/handoff_templates/`。
- **严禁未经用户明确放行启动配音或渲染**。

---

## Step 3：音频预检（`--stage audio`）→ 全量渲染（`--stage all`）

1. **审批放行 + 音频预检**：
   - 加 `--approve-script --stage audio --reuse-script` 写入 SHA-256 绑定 `approval.json` 并增量合成 `vo.wav`（锁定 `.pt` 声纹 `female_news_low`，`speed=0.86`、`pause_ms=200`，`[2.1, 8.5]` 字/秒异常自动重试，`tts_cache/` 单句缓存）。
   - **音频高危读音交接**：默认不批量用 `read_file` 读取整段 `vo.wav`；将高危读音清单对应的 `tts_cache/` 切片路径连同网页端审听提示词交给用户复核（若仅 1–2 个极短单句切片且用户明确要求本地抽听，再定向 `read_file`）。
2. **确定性出图、强制对齐与 NVENC 渲染**：
   - 运行 `--stage all --reuse-script --skip-tts --cover --approve-script`：
     - 离线 `editorial_html` 报刊引擎（消费侧繁转简、段落 IDF 锚定、透明浮卡、公告 `contain` 防裁字）；
     - `align_manifest_subtitles(..., backend="auto")`（`Qwen3-ForcedAligner` 优先 + `Faster-Whisper` 兜底，显式解包 `(manifest, stats)`，`lead_sec=0.12`）；
     - `mix_broadcast_sfx(..., enable_loudnorm=True, target_lufs=-16.0)` + `h264_nvenc`（回退 `libx264`）输出 1080p30 成片、4:3+16:9 双安全区封面与 B 站发布包；
     - 局部改卡热重渲可用 `.venv\Scripts\python.exe -m citeline rerender --out-dir <video_dir>`。

---

## Step 4：防呆门禁 + 网页端多模态审片交接（交付前必过）

1. **渲染后置视觉防呆门禁（第一硬门槛）**：先核查 `manifest.json["visual_audit"]`，确认 `passed == true`（`cross_chapter_violations`、`stuck_card_warnings`、`dirty_text_warnings`、`overflow_warnings`、`missing_highlight_warnings`、`orphan_line_warnings`、`empty_card_warnings` 全部为空），**严禁仅凭多模态肉眼扫片放行**。
2. **指标核验与成片交接单**：
   - `wpm_audit.within_target == true`（目标 `240–300` 字/分）；
   - 核对 `manifest.json["loudness_audit"]`（EBU R128 整合响度约 `-16.0 LUFS`、真峰值 `≤ -1.0 dBFS`）；
   - 交付回复中必须原样贴出 `visual_audit`、`wpm_audit`、`loudness_audit`，附上自动生成的 `handoff/02_video_review.md`（B 栏已汇入 `audio_audit.json` 与高危读音秒点），并**验收且直接贴出 `publish_pack/publish_ready.md` 核心可复制发布块（备选标题/分区/标签/简介/置顶评论/动态）**；封版后按需补充 `handoff/03_engine_retro.md`（已存在不覆盖）。
3. **网页端多模态审片交接**：默认不用 `read_file` 直读 `.mp4` 成片；明确告知用户待上传的 `.mp4` 路径，并附上一份可直接复制的网页端审片提示词（覆盖：精确时间戳 `MM:SS`、音画同步、红线与口播 1:1 对位、透明浮卡网格透出、底部章节对齐、右上角避水印、错音/多音字/卡顿与修改优先级），方便回传结果直接定位修复。静态封面 PNG 可直接用 `read_file` 核验双安全区无裁切。

---

## Step 5：可选精修导出与 B 站直连投稿

- **剪映 7 轨解耦草稿**（仅需人工精修时）：
  ```powershell
  .venv\Scripts\python.exe -m citeline export-jianying --out-dir data/studio_episodes/<ep>/video --draft-name citeline_<ep>
  ```
- **B 站一键发布包与双阶段记忆入库闭环**：`produce` 自动产出 `publish_pack/publish_ready.md`（7 区块一键复制发布包）；B 站直连走 `citeline ops check` / `login` / `publish` / `analytics`（单进程去代理直连；遵守 `PublishGuard` 防重发锁与真实 `bvid` 核验）。
  - 阶段一（成片预入库）：`produce` 生成 `02_video_review.md` 时自动将本期按单条新闻粒度预入库 `channel_memory.db`（`bvid` 先留空），次日 `shortlist` 立即生效防重；
  - 阶段二（发片补录 BV）：拿到 B 站真实 BV 号后执行 `.venv\Scripts\python.exe -m citeline memory set-bvid --show jianbao --episode-num <N> --bvid <BV...>` 一次批量补录全期条目，并用 `citeline memory stats` 确认零缺失 BV 号期次。
- **参考文稿基准库**：`bedtimenews/bedtimenews-archive-contents`（一键刷新：`python -m citeline sync-benchmark --show reference --reference-episodes 150`）。
