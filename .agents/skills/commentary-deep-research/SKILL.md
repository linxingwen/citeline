---
name: commentary-deep-research
description: >
  Standard operating procedure for Citeline's dual-host commentary show (沈清 × 小夏, all-female duo modeled on 睡前消息).
  Orchestrates 6-layer full-stack intelligence gathering (Chinese official budgets/procurement/regulations,
  Chinese social-science fieldwork via NSSD, global academic literature via Scientific Literature plugin,
  serious non-fiction media whitelist, live online fieldwork via agent-reach, and Python quantitative
  verification + STORM-style red-team critique) before drafting dual-host scripts.
  Use whenever researching, fact-checking, or drafting a 《沈清 × 小夏》 commentary episode.
---

# 《引线观察》（沈清 × 小夏）全栈调研与双人社论 SOP

> **上位宪法（SSOT）**：节目定位、时长口径与四维质量底线见 [docs/yinxian_guancha_charter.md](../../../docs/yinxian_guancha_charter.md)。
> **选品准则（SSOT）**：动笔选品与双题并置前，先按 [docs/editorial_selection_principles.md](file:///c:/Users/jinx/Desktop/proj/citeline/docs/editorial_selection_principles.md) 执行一票否决与 7 条硬尺子评估（7–21 天发酵窗口，不追 24 小时快讯）。

## 1. 核心分析范式（4 把刀）
不预设教条、不靠煽情换认同，把公共事件还原为可拆解、可验算的社会系统问题：
1. **政治经济学**：看清生产力阶段与成本/收益分配格局——成本被谁转嫁给了谁？
2. **公共财政与激励**：顺着预算、事权财权与考核指标追问——为什么正常人在这个岗位上会稳定产出反常识结果？
3. **系统工程与容错设计**：凡是依赖“所有人都自觉善良”才不出错的规则，就是不合格的工程设计。
4. **实证数据与纵横对照**：用一手数据、历次法条修订与跨省/跨国对照说话，拒绝拍脑袋。

> **底线与建设性**：普通人的基本尊严与合法权益是不可突破的安全系数；指出结构性问题后，必须提出 1–2 条可讨论的现实改良思路。

---

## 2. 6 维全栈情报金字塔（强制三角互证）

核心论断须至少有 **2 层异构信源** 互证。启动前先运行检索矩阵：
```powershell
.venv\Scripts\python.exe -m citeline.research.toolbox queries "<选题标题>"
```
1. **中国硬底账**：`site:gov.cn` / `mof.gov.cn` / `ccgp.gov.cn` / `stats.gov.cn`（法规修订、财政预决算、招采中标、行政处罚），配合 `toolbox macro`（`akshare`）与 `worldbank`。
2. **全球严肃学术**：调用 Scientific Literature 插件（OpenAlex / PubMed / Europe PMC / arXiv / ClinicalTrials）；优先高被引系统综述与顶刊研究，绝不孤证引用低引水文。
3. **中文社科与田野**：`site:ncpssd.cn`（免费全文）、社科网、北大/清华/武大公开田野研究；若有 PDF 用 `paper-processing` 提取。
4. **严肃媒体白名单**：`caixin.com`、`thepaper.cn`、`jiemian.com`、`lifeweek.com.cn`、`infzm.com`、`eeo.com.cn`、`yicai.com`、`bjnews.com.cn`。
5. **线上活田野**：用 `agent-reach` 只读采集一线从业者与当事人真实复盘，再与官文/账本对账。
6. **STORM 红蓝对抗 + Python 算账 + 边界披露**：并行 4–5 个 `research` 子智能体（含魔鬼代言人找最强反方与落地难点）；凡涉及缺口、成本、补贴效率必须跑 Python 脚本验算；未公开或付费墙数据严禁编造，文末明示口径边界；**严禁将 `wikipedia.org` 作为最终 L1/L2 引用源**（海外对照须回溯至官方统计机构、OECD 或学术原件）。

**6 维调研完成度硬自检表（`research_brief.md` 顶部必填，缺项须显式汇报制片人）**：
- `[ ]` 1. 中国硬底账 ｜ `[ ]` 2. 全球学术 ｜ `[ ]` 3. 中文社科/纵轴 ｜ `[ ]` 4. 严肃媒体 ｜ `[ ]` 5. 线上活田野 ｜ `[ ]` 6. STORM 红蓝对抗 + Python 算账 + 公开边界

---

## 2.5 动笔前思考协议（仅限内部底稿，严禁照搬进口播）
> **论证与叙事结构（SSOT）**：完整方法（问题树/MECE、证据层级、过程追踪、钢人反驳、四幕反论文弧线、10 条动笔前门禁与升级版 `research_brief.md` 模板）见 [docs/commentary_argument_guide.md](file:///c:/Users/jinx/Desktop/proj/citeline/docs/commentary_argument_guide.md)。
1. **ACH 竞争性假设证伪**：列 4–5 个对立假设，用一手硬事实做证伪淘汰，仅锁定幸存的 1–2 个主矛盾占全篇 60%–70% 篇幅。
2. **因果链与辩证推进**：顺着主矛盾拆解上游考核/利益如何锁死系统，寻找低成本高杠杆干预点，不做和稀泥式“各打五十大板”。
3. **事前验尸（Pre-Mortem）**：每条改良建议先假设“一年后彻底失败最可能死在哪”，提前堵死合规、反向作弊与地方财力死穴；无真实抽样时禁用“网上呼声最高”等伪量化词。

---

## 3. 《引线观察》双人单核文稿规范（L3–L4 对标《睡前消息》）

> **口播写稿与听觉清晰度（SSOT）**：单主干右分支、数字尺度翻译、90 秒注意力重置与 `fact_gate` 口播 `STYLE WARN` 细则见 [docs/commentary_spoken_guide.md](file:///c:/Users/jinx/Desktop/proj/citeline/docs/commentary_spoken_guide.md)。

- **节目名称与体量**：**《引线观察》**（开场“各位观众好，欢迎收看《引线观察》”，结尾“本期《引线观察》就到这里，我们下期见”）；单期 **7,500–10,500 字（18–25 分钟，深度大题可延展至 25–30 分钟）**，全期 **16–24 轮**，支持 **“1 主深题 + 1 关联副题/往期回旋镖”**，按题材自然组织结构，**每期至少落 1 个具象家庭/机构微观账单锚点贯穿首尾**。
- **85:15 单核主讲结构**（声纹、参考音频与头像唯一真相源见 `profiles/yinxian_guancha.yaml`）：
  - **沈清（右主讲，~85%）**：`qwen3_tts`（`W4`：70% `shenqing_serena_ref.wav` + 30% `xiaoxia_p1_ref.wav` 声纹融合，`temperature=0.45 / subtalker_temperature=0.40`），`profiles/avatars/shenqing_v2.png`（严肃 Q 版圆框头像）。唯一主讲，单块 400–900 字；接话首句 6–15 字直给回答（禁“先说结论/拆成三笔账”垫话），段尾讲完事实就戛然而止，留气口给小夏，不强行升华总结。
  - **小夏（左副播，~15%，出场 8–12 次）**：`qwen3_tts`（`P1`：`xiaoxia_p1_ref.wav`），`profiles/avatars/xiaoxia_v2.png`。首轮交代新闻事实与时间锚点；中段以 15–60 字短打直插痛点或反常识质疑（全期喊 1–2 次“沈清”即可，禁机械交棒与一惊一乍捧哏）。
- **配音与播报基线**：纯中文口语正则化（禁中阿混排）；**正文严格零 BGM**，默认启用克制的编辑部微 SFX（`-24 ~ -20 dB` 级翻页/划线/数据弹出/章节低频转场）；`max_tts_chunk_len=72`；句内 `110ms` / 句尾 `280ms` / 换段 `360ms` / 换人 `420ms`；宽松呼吸切边（`-50 dB` / 句前 `70ms` / 句尾 `110ms` / 淡入淡出 `22ms`）、比例式 `max_new_tokens` 防卡死与演播室 EQ/`-16 LUFS`；`2.1–8.5 字/秒` 异常自动重试，**单句/单块 TTS 检出硬断拍（`≥ 0.55s`）或明显句内劈词（`≥ 0.20s`）时自动换 seed 重配自愈（上限 2 次，择优保留并记录）**；本地 `Qwen3-ASR-0.6B` 逐句审计，**`audio_audit.json` 中自愈后仍超标的 `max_dead_air ≥ 0.55s` 硬断拍与明显 `prosody_splits` 句内劈词强制重配/人工复核清零**。拆掉双破折号长嵌套句，标明具体年月锚点，避免易粘连顿号简称与生硬多音词。
- **3 条通用文风红线**：
  1. **禁 AI 咨询/辩论套话与抽象空壳词**：不用“底层逻辑”“制度错位”“安全冗余”“正方/反方”“撕掉滤镜”“从来不是……而是……”等套话，改用具体的人、钱、动作和后果直说。
  2. **禁内部方法论黑话直进口播**：`ACH`、`事前验尸`、`系统动力学`、`防作弊补丁`、`工程防呆` 等仅限 `research_brief.md` 内部推演，绝不照搬进台词。
  3. **禁端水正能量抒情与红头文件腔**：不替任何一方抒情辩护或强行升华，事实、账目与制度摩擦直接摆上桌面；去 AI 味时严禁把严谨法条与财务口径降级为口水话。

---

## 4. 两道门五步防错流程

> **最高红线**：① **事实错误 = 0，逻辑错误 = 0**；② **未经用户明确授权严禁启动配音或渲染**（获批后运行 `citeline commentary approve --episode-dir <dir> --approval-stage script` 写入 SHA-256 审批锁）。

0. **步骤零（高信号待选池 + 跨期记忆召回）**：
   - 若尚未确定选题，先跑确定性粗筛导出 40 条待选池：` .venv\Scripts\python.exe -m citeline shortlist --sources config/sources.editorial.example.yaml --data-dir data/brief_live --track deep_dive --export-editor-pool data/brief_live/editor_pool.md`（若当日已采集可去掉 `--sources` 并加 `--no-auto-start`）；主模型按 `docs/editorial_selection_principles.md` 的 7 条硬尺子给出 2–3 组单题或双题并置提案供拍板。
   - 定题后先跑 `citeline memory recall --query "<选题>" --out <dir>/callback_brief.md`；确有前后对照价值时口播克制带过 1 句，往期 BV 挂入简介底部。
1. **步骤一（6 维采集与算账）**：完成情报采集 + Python 验算与图表，暂不动笔。
2. **步骤二（底稿预审 + 制片人定调停顿门）**：完成 `research_brief.md` 后先跑 `.venv\Scripts\python.exe -m citeline.research.toolbox evidence-gap --episode-dir <dir>` 输出《证据缺口清单》补齐 6 维/直达 URL/口径缺口，再派 1 个只读 `research` 子智能体核查分母口径与逻辑漏洞；通过后**显式停顿**，汇报核心事实与矛盾点，由制片人拍板结构与取舍再动笔。
2.5 **步骤 2.5（视觉规划与资产工坊 · 接入 `research-visuals`）**：在写稿与分镜前完成视觉路由，所有草稿（`.html` / `.svg` / `_draft` / `_comp` / `_cutout`）与成品 PNG 统一收敛至 `data/studio_episodes/<ep>/visuals/`，同时供给视频与公众号长文：
   - **一手原件**（公文/法规/论文/财报）→ `editorial_html` / Remotion `DocScrollHighlight`；
   - **精确数据/账本/时间轴/流向** → HTML/SVG 2x 减法图卡 + Remotion 积木（`ProgressiveLedger` / `TimelineProgression` / `FlowDiagram`）；
   - **硬件/工程剖面、医疗/生物结构、地图、概念隐喻** → 调用 `.agents/skills/research-visuals/SKILL.md`（优先使用无字 RGBA 透明底 `cutout` 接入 `CutoutAnnotated`，或多层 SVG 接入 `LayeredSvgScene`）；
   - **Citeline 专属覆盖规则**：画布统一适配午夜靛紫 `#16182C` + `48px` `#1E213B` 网格暗底（不再套官方默认白底）；AI 示意类资产强制无文字纯图形、标注 **「示意图」** / **「分层示意图」**，绝不冒充实景证据，所有数字与中文标注统一由 HTML/Remotion 外围细引线叠加。
   - **5 行《本期视觉导演单（Visual Treatment）》前置规范**：在分镜前对照 `callback_brief.md` 冷却提醒填写 5 行导演单并写入 `cards_spec.yaml` 顶层 `visual_treatment:` 字段——① 开场前 30s 破题形态（`opening_style`）；② 本期独有 `Hero Visual Motif`（`hero_motif`）；③ 本期 1–2 张专属自由 `html_svg`（`0` 张会被 `audit_visual_variety` 硬阻断 `no_custom_svg`）；④ 拟用动态积木与上期冷却对照；⑤ 材质锚点（地图或无版权实景定格）。详见 `docs/commentary_visual_direction.md`。
3. **步骤三（单核起草 + 文章级直达 URL）**：起草 `script_final.md`，关键数字与法条带连续角标（`[1]`、`[2]`…），`verified_facts.json` 与文末参考文献必须提供文章级直达 URL（严禁域名首页）。
4. **步骤四（`fact_gate` + 非破坏性去 AI 味 + 人工润色门）**：
   - 运行 `.venv\Scripts\python.exe -m citeline.research.fact_gate --script <script_final.md> --facts <verified_facts.json>`，要求 `fail_count == 0`；
   - 派 1 个只读新闻主编子智能体审校；保留 `script_final.md` 不覆盖，在副本 `script_final_deai.md` 局部去 AI 味并附《原句 → 病灶 → 改写》表；
   - 复跑 `fact_gate.py`（`fail_count == 0`）并导出 `handoff/01_script_review.md`（含高危读音与跨期套语 Top 10），预留制片人人工润色节点后再签锁。
5. **步骤五（一键发布包 + 记忆库沉淀）**：
   - 渲染完成后自动生成 `publish_pack/publish_ready.md`（7 区块一键复制发布包：3 个备选标题/分区/标签/简介/置顶评论/动态/交付资产与补录命令；标题、封面、简介与置顶评论准则见 [docs/commentary_packaging_guide.md](file:///c:/Users/jinx/Desktop/proj/citeline/docs/commentary_packaging_guide.md)），**结案回复中必须直接展示核心可复制文案**；
   - 拿到真实 BV 号后执行 `citeline memory ingest --episode-dir <dir> --show guancha --episode-num <N> --bvid <BV...>`（或按 `memory stats` 提示的 `set-bvid` 命令补录）；若本期追踪并结案了往期未结 `claim`，同步执行 `citeline memory resolve` 核销旧案；后续运行 `citeline ops analytics` 自动将真实播放、互动与 CTR/完播率等归因摘要写入 `channel_memory.db` 并供 `commentary retro` 复盘调用。

---

## 5. 视觉分镜、真图版权红绿灯与量化门禁

### 5.1 演播室基线与声明式图卡
- **视觉宪法（SSOT）**：全部分镜规划、原件实拍、信息图设计、声画同步与反模板疲劳细则唯一收口至 [docs/commentary_visual_direction.md](file:///c:/Users/jinx/Desktop/proj/citeline/docs/commentary_visual_direction.md)——先定内容类型（公文法条 / 新闻实拍 / Big Number / 结构拆解 / 因果机制 / 历史演进），再选呈现手法；**严禁让写死模板绑架表达**。
- **双人头像与全屏原则**：沈清 × 小夏圆框头像仅在开场破题、双人交锋、小夏反问与结语收束等对话短镜保留；公文、新闻原件、数据图表与机制图默认 **`stage_mode: fullbleed` 全屏隐去头像**（底部预留 `168px` 给字幕与章节进度条）。
- **锚点驱动分镜**：定稿中用独占行注释 `<!-- CHAPTER: ... -->` 与 `<!-- CARD: card_id [focus=true|false] -->` 标切点（须在 `commentary approve` 签锁前写入）；在 `cards_spec.yaml` 定义图卡后跑 `citeline commentary build-assets --episode-dir <dir>`。
- **词级动态划线、默认微运镜与跨期防同质化**：原件实拍输出无高亮干净底图 PNG + `.hl.json`（`schema_version: 2`）坐标，`renderer.py` 按 `vo_manifest.json` 词级时间戳实时扫出荧光黄+朱红下划线（严禁提前 > 1.5s 静态剧透）；全屏静态原件/图卡默认启用克制缓推微运镜（Ken Burns，高亮叠完后整体缩放，确保高亮框与正文像素零漂移）；**分镜前须对照上一期主动轮换开场破题形态与核心动态积木序列**，同集内任意固定 Remotion 骨架（如 `ProgressiveLedger`、`MicroBillLedger`、`FlowDiagram`）限用 1 次，且每期至少保留 **1–2 处为当期核心矛盾量身定制的自由 `html_svg` 或专属视觉隐喻**；默认配色统一为**午夜靛紫 `#16182C` + `48px` `#1E213B` 网格 + 冷白原件 `#F6F7F9`**（零顶部杂色横条、零光斑光晕、零圆角 SaaS 卡片/胶囊进度条/`01-03` 装饰序号），严格遵守四段垂直安全区（来源小字 `y=858px`）。
- **双层舞台与 Remotion 动效规范（SSOT）**：全屏动效片段统一遵循 [docs/commentary_motion_spec.md](file:///c:/Users/jinx/Desktop/proj/citeline/docs/commentary_motion_spec.md) 与 [docs/commentary_visual_direction.md](file:///c:/Users/jinx/Desktop/proj/citeline/docs/commentary_visual_direction.md)——执行 **「预演 `1080p30` → 终版 `1080p60`」**、去冗余原则（画面不是字幕）、纯干声友好；`DocScrollHighlight`、`ProgressiveLedger`、`FlowDiagram`（可选备选）均须严格受词级时间戳驱动且无残文、无悬空箭头。

### 5.2 去播客化节奏与真图索引红绿灯
- **去播客化节奏加密**：控制在 **20–30 秒/卡**（20 分钟约 40–60 卡）；**开场前 30 秒内必须完成首次视觉推进**；严控 **`>45s` 纯静帧**（严格区分静态图 vs 动态 MP4），将 `rhythm_audit` 压回 **`low`**；Remotion 动态镜头占比向 **`30%–40%`** 演进；单期克制引入 **1–2 个地图或无版权实景定格锚点**。**彻底弃用 `two_col_contrast`（`VS` 模板卡）作为常规卡**——凡口播引用公文、统计公报、新闻报道或民间原话，**必须直接展示保留真实网页报头/版式上下文的原件截图（`webpage_evidence`）**，通过压暗周边 + 红框/荧光高亮锁定当前句；只有“截图说不清”的机制/走势/结构才按内容现场设计 **单期自由 `html_svg` 信息图**、精确数据柱图或 Remotion 动态组件。
- **声画严密咬合**：数据图与动效**严禁挂在副播 2–6 秒过渡问句上**，必须绑定到主讲实际报出对应数据/机制的段落；优先采用**音频先行**流程（先跑 `vo_manifest.json` 拿到真实镜头时长，再按真实时长生成 Remotion `durationInFrames`），杜绝演到一半硬切或超长定格。
- **真图版权红绿灯**：
  - 🟢 **绿灯（优先）**：政府公文/处罚书/招采原件截图；新闻标题+关键段落/表格截图（标出处）；官方发布会定格图（标出处）；Unsplash / Pexels / Wikimedia 无版权实景底图 + 自绘图表。
  - 🟡 **黄灯（少量）**：无商业图库署名的独家现场图，仅在评述该事件时展示 10–20 秒并标来源，**禁用于封面**。
  - 🔴 **红灯（严避）**：`视觉中国 / VCG / 东方IC / IC photo / Getty / 全景 / 图虫` 图片、新闻通用情绪配图、第三方水印信息图（改为取数重绘）。

### 5.3 量化体检与交付验收
- **门禁 3（`visual_gate.py`，0 FAIL）**：边缘 0 裁切、密集图有效占比 `≥75%`、WCAG 对比度 `≥7.0:1`、有效字高 `≥30–36px`。
- **音频与交付交接单**：默认加载 `config/tts_pronunciation.yaml`，输出 `audio_audit.json`（确认 `max_dead_air ≥ 0.55s` 硬断拍与明显 `prosody_splits` 句内劈词清零）、`loudness_audit`（`-16.0 LUFS`）、`render_audit.json`（确认 `rhythm_audit` 压回 `low`）、`handoff/02_video_review.md` 与 `publish_pack/publish_ready.md`（同步核验 `16:9` 与 `4:3` 双安全区封面、兼容 `cover_4x3.png`、高对比主视觉与 4–8 字短钩子）。
- **门禁 4（视觉原件核验 + 网页端切片验货）**：遵循 **「一手证据流与按需自由展现原则」**（对标《睡前消息》文献流与 Vox/Johnny Harris 原件聚焦手法，**已废除“静音关声看懂 70%”的旧规则**——口播讲逻辑，画面只放当前提到的真实原件或必要信息图，严禁为无声可读把口播改写成 bullet PPT）。默认不用 `read_file` 直读 `.mp4`；先裁 1–2 段核心切片，提示用户上传至网页端多模态模型并附上审片提示词（覆盖：精确时间戳 `MM:SS`、真实原件高亮是否清晰、排版/溢出/裁切、右上角水印留白、动效连续性与声画对位、疑似错音/多音字，以及修改优先级），回传结果确认无瑕后再全量 `h264_nvenc` 渲染。
- **DaVinci Resolve 18.6 精修协作入口（SSOT）**：如需进入达芬奇人工精修或人机协同审改，统一遵循 [docs/resolve_collaboration_spec.md](file:///c:/Users/jinx/Desktop/proj/citeline/docs/resolve_collaboration_spec.md) 与 [config/resolve_motion_presets.yaml](file:///c:/Users/jinx/Desktop/proj/citeline/config/resolve_motion_presets.yaml)——通过 `citeline commentary export-fcpxml --episode-dir <dir>` 导出 7+1 轨 FCPXML 1.9，并通过内置 Lua Bridge（`python -m citeline.ops.resolve_mcp --bridge-status`）对接 Resolve；严格执行**两阶段锁定红线**（阶段 A 结构迭代期可递增 `v01~v0N` 重导新时间线；阶段 B 进入 `LOCKED` 人工精修并导出 `.drp` 后**严禁覆盖或重建已锁定时间线**），且**严禁直接读写 `Project.db`**。
