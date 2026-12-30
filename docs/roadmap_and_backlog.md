# Citeline 迭代路线图与待办总清单（Roadmap & Backlog）

> **基线快照**：`HEAD = 345fd14`（`main` 分支）｜**核查日期**：2026-12-30  
> **文档定位**：汇总当前生产级底座之外、**待真实发片数据或维护窗口触发**的未来开发与提升项。与 [ARCHITECTURE_ROADMAP.md](ARCHITECTURE_ROADMAP.md)（架构演进记录）及各节目宪法（[yinxian_brief_charter.md](yinxian_brief_charter.md)、[yinxian_guancha_charter.md](yinxian_guancha_charter.md)）互补，不重复已有已完工细则。

---

## 零、顶部原则（防过度设计）

- **已完工生产级底座（`9.3/10`，`HEAD = 345fd14`）**：
  - 双产品线闭环成型：《引线简报》（快讯、离线 `editorial_html` 证据卡、静态图卡、`audio_audit`、`visual_audit`）与《引线观察》（6 维调研、`fact_gate`、`visual_gate`、Remotion 动效、`cards_spec.yaml` + `visual_treatment`、`resolve_collaboration_spec`、Resolve FCPXML/OTIO 桥接）。
  - 声学与包装底座就绪：本地 `Qwen3-TTS-12Hz-1.7B-Base` + `Qwen3-ASR-0.6B`、硬断拍/句内劈词自愈重试、编辑部微 SFX（`-24 ~ -20 dB`）、EBU R128 双遍归一化、双安全区封面与 `publish_ready.md`。
  - 跨期记忆雏形上线：`src/citeline/memory/`（`store.py`、`ingest.py`、`recall.py`、`history.py`、`ledger.py`）与跨期视觉冷却提醒（`build_visual_cooling_advice`）。
  - 自动化测试基线：`tests/` 下共 **98** 个 `test_*.py` 测试文件。
- **核心原则——绝不无依据提前堆砌复杂自动化**：
  1. 本清单中全部条目均为**待真实发片数据或明确痛点触发**的未来演进项，默认**不主动开工**。
  2. 日常出片阶段遵循**引擎冻结纪律**：遇边界问题先记入 `data/bugs_todo.md`（本地运行态文件，不入库），留待集中维护窗口统一收敛。
  3. 每次仅从“真正暴露痛点”的 1–2 项切入，且必须先对照节目宪法的“防漂移 5 问”与对应自动审计门禁。
  4. **区分“节目心智锚点”与“偷懒式机械套娃”（向《睡前消息》《参考信息》靠拢）**：**品牌配色与演播室骨架、统一封面版式辨识度、核心分析范式与标志性追问（如“钱从哪来、成本谁扛、激励怎么锁死系统”）属于节目的核心心智锚点，应刻意保持稳定统一**——观众正是靠这些“可预期的重复”建立频道信任。未来所有防同质化优化，**只针对无脑复读 AI 口癖、照搬整期卡片模板或标题复读，绝不为了求变而破坏频道锚点**。
- **优先级定义**：
  - `P1`：直接影响真实观感、听感、出片稳定性或近期发片闭环，建议优先在暴露痛点后排期。
  - `P2`：显著提升差异化表达、数据飞轮效率或工程可维护性，待样本或维护窗口触发。
  - `P3`：前瞻性表现力增强或低紧迫度债务清理，按需启用。

---

## 一、维度一：跨期防同质化扩展（方案 C 延伸）

> 目标：在已有“跨期视觉冷却（`visual_treatment` + `build_visual_cooling_advice`）”基础上，向**文案口播、封面标题、信源配比、统一画像抽取**四层延伸，避免“换题不换味”的流水线感。

| 编号 | 建议项 | 优先级 | 触发条件 | 涉及真实模块路径 | 验收标准 |
| :--- | :--- | :---: | :--- | :--- | :--- |
| `D1-01` | **文案与口播 AI 口癖冷却**（**保留标志性分析追问锚点**，如“钱从哪来 / 成本谁扛”；仅冷却无脑重复的过渡垫话与固定开场白） | P2 | 连续 2–3 期成片人工审稿体感出现明显 AI 垫话或“口头禅复读” | `src/citeline/memory/ingest.py`、`src/citeline/memory/recall.py`、`src/citeline/commentary/script_eval.py`、`docs/commentary_spoken_guide.md` | 入库时抽取前 2 轮开场句式与高频过渡垫话写入 `channel_memory.db`；`render_callback_brief` 输出近 3 期口癖冷却表；严禁把核心政治经济学/财政分析追问当作“重复”误报 |
| `D1-02` | **标题句式与封面主视觉轮换**（**保持频道统一封面版式锚点**，对齐《睡前消息》/《参考信息》高辨识度；仅换主视觉题材与标题句式，防连发“为什么……反而……”） | P1 | 发片 ≥ 3 期后，B 站首页并排展示出现明显“标题句式雷同”或 CTR 走平 | `src/citeline/memory/ingest.py`、`src/citeline/memory/recall.py`、`src/citeline/commentary/cover.py`、`src/citeline/produce/cover.py`、`src/citeline/commentary/publish_pack.py`、`docs/commentary_packaging_guide.md` | 保留统一哑光编辑框与品牌排版签名；仅对标题句式模板（疑问/反差/算账/直陈）建立轮换提醒，连续 2 期同句式触发 `publish_pack` 软提醒 |
| `D1-03` | **《引线简报》信源与板块配比冷却**（防连期偏重宏观通稿或单一信源） | P2 | 复盘近 5 期《引线简报》出现单一通讯社占比过高或民生/微观算账板块缺席 | `src/citeline/memory/ingest.py`（`ingest_brief_episode`）、`src/citeline/memory/recall.py`、`src/citeline/produce/script_eval.py`、`docs/yinxian_brief_charter.md` | `ingest_brief_episode` 统计各信源层级占比与板块分布；选品 `shortlist` 阶段自动提示连续偏科告警（如近 3 期纯单边通稿均值 > 2 条或单一主源占比过高） |
| `D1-04` | **统一 `handoff.py` 兜底画像与 `extract_visual_profile` 计数逻辑 + 编排层自动解包** | P2 | 下一次修改 `cards_spec.yaml` 字段或跨期视觉审计出现计数口径不一致时 | `src/citeline/commentary/handoff.py`（`_build_visual_profile_from_cards_spec`）、`src/citeline/memory/ingest.py`（`extract_visual_profile`）、`src/citeline/cli/commentary_cmd.py`、`src/citeline/cli/memory_cmd.py` | 抽取单一共享 helper 供 `handoff.py` 与 `ingest.py` 共同调用，消除双份字段/计数逻辑漂移；编排层在入库/交接环节自动解包并补全单测覆盖口径一致性 |

**关键设计要点**：
- 跨期冷却以**软提醒（`callback_brief.md` + 审稿告警）**为主，严禁把文案写成规避规则的机械绕口令。
- `D1-04` 是后续所有“跨期记忆维度扩展”的地基：先统一画像抽取单一真相源（SSOT），再叠加句式/封面/信源统计。

---

## 二、维度二：视频表现手法与视听语言跃升

> 目标：在守住 [commentary_visual_direction.md](commentary_visual_direction.md) 与 [commentary_motion_spec.md](commentary_motion_spec.md) “图形即证据、克制无弹跳”宪法的前提下，按选题实战逐步扩充叙事兵器库。

| 编号 | 建议项 | 优先级 | 触发条件 | 涉及真实模块路径 | 验收标准 |
| :--- | :--- | :---: | :--- | :--- | :--- |
| `D2-01` | **地理与空间地图叙事**（Johnny Harris 范式：缩放、高亮、路线/流向动画） | P2 | 出现强区域差异、物流/产业链流向、跨省政策试点对比等深度选题 | `motion_studio/`、`src/citeline/commentary/cards.py`、`src/citeline/commentary/spec_builder.py`、`docs/commentary_motion_spec.md` | 新增可声明式配置的地图镜头契约（区域底图 + 高亮着色 + 路线绘制 + 词级时间戳触发）；底图来源合法无版权风险；右上角留白与 `≥ 7.0:1` 对比度通过 `visual_gate` |
| `D2-02` | **多原件同屏“焦点漫游”侦探墙**（2–3 份异构原件连线互证） | P2 | 涉及跨部委公文矛盾、财报 vs 媒体报道互证等需要“同屏对质”的段落 | `src/citeline/commentary/evidence.py`、`src/citeline/commentary/cards.py`、`motion_studio/` | 支持 2–3 份去噪原件同屏排布，按词级时间戳依次推近焦点原件、其余柔和压暗（`0.36–0.42`）并绘出细引线；单行正文在推近态仍满足手机端可读红线（视觉高度 ≥ `34px`） |
| `D2-03` | **动态数据演进**（时间轴跳变、动态柱图竞速、结构漏斗演进） | P2 | 遇到 ≥ 5 年长周期走势、排名易位或层级流失率拆解的强数据议题 | `motion_studio/`、`src/citeline/commentary/cards.py`、`src/citeline/produce/remotion_cards.py`、`src/citeline/produce/data_cards.py` | 补齐 1–2 个通用演进组件，遵循直接标注（零角落图例）、双重编码（色盲安全）与统一缓动 `cubic-bezier(0.22, 1, 0.36, 1)`；同骨架单期限用 1 次 |
| `D2-04` | **虚拟双人头像 2–3 帧自然眨眼 / 轻口型**（在脉冲环 + 微呼吸 + `0.72` 景深基础上按需演进） | P3 | 观众反馈静态头像“略僵”且不损害 1080p60 渲染吞吐时 | `src/citeline/commentary/renderer.py`、`src/citeline/produce/renderer.py`、`profiles/`（本地资产，不入库） | 仅做克制 2–3 帧自然眨眼或轻口型开合（零夸张弹跳/零霓虹光晕）；保留 4× 超采样抗锯齿圆环与音频驱动状态切换；渲染耗时增量可控（≤ 10%） |
| `D2-05` | **章节转场视觉钩子与无版权实景材质库规范** | P2 | 首期真片观感出现“暗底网格 + 白纸 + 色块”材质单一，或实景图每次临时找图耗时高 | `docs/commentary_visual_direction.md`、`src/citeline/commentary/cards.py`、`src/citeline/commentary/evidence.py` | 制定实景图来源白名单、授权登记字段与去水印核验清单；每期稳定引入 1–2 个主题相关无版权实景定格或地图锚点；章节转场钩子控制在克制节奏内，避免拖慢前 30 秒进入速度 |

**关键设计要点**：
- 严禁提前为没有对应选题的动效组件写“空壳模板”；每新增一个组件，必须绑定至少 1 期真实选题验收。
- 地图与实景图一律执行版权/去水印登记与 `visual_gate` 右上角留白校验。

---

## 三、维度三：听觉质感与声音叙事层次

> 目标：在“正文严格零 BGM + EBU R128 广电响度 + 断拍/劈词自愈”底座上，进一步提升 18–25 分钟纯干声听播的呼吸感与耐听度。

| 编号 | 建议项 | 优先级 | 触发条件 | 涉及真实模块路径 | 验收标准 |
| :--- | :--- | :---: | :--- | :--- | :--- |
| `D3-01` | **20 分钟长片段落级停顿 / 语速呼吸曲线**（抛钩子、拆账本、钢人反驳、收尾差异化节奏） | P2 | 首期 18–25 分钟真片人耳听播反馈“后半程平淡/催眠/信息过密” | `src/citeline/commentary/audio.py`（`split_prosodic_chunks`、合成参数调度）、`src/citeline/commentary/spec_builder.py`、`docs/commentary_spoken_guide.md` | 基于段落角色声明差异化停顿与微调语速系数（整片仍落在目标 WPM 区间，禁戏剧化夸张）；生成可审计的段落级节奏日志并经 `audio_audit` 确认无异常断拍 |
| `D3-02` | **微 SFX 密度与音色按首期真片人耳反馈细调** | P1 | 首期真片 30 秒/全片人耳试听后，明确指出翻页/划线/弹出/低频转场“偏吵/偏密/偏薄” | `src/citeline/commentary/audio.py`（`MICRO_SFX_*` 常量与事件映射）、`src/citeline/produce/audio_sfx.py`、`profiles/`（本地参数） | 将触发频率上限（防连续密集弹出）、各类型独立 dB 偏移与音色衰减曲线按人耳反馈收敛；严格维持 `-24 ~ -20 dB` 区间且正文零 BGM |
| `D3-03` | **`detect_tail_cutoff` 热尾检测在观察线与简报线的统一自愈** | P1 | 任意一期 `pronunciation_review_reel.wav` 或成片出现尾音被截断，或集中维护窗口整理音频公共层 | `src/citeline/produce/audio_audit.py`（现位于第 186 行 `detect_tail_cutoff`）、`src/citeline/shared/audio_utils.py`、`src/citeline/commentary/audio.py`、`src/citeline/produce/tts_pipeline.py` | 将 `detect_tail_cutoff` 下沉至 `src/citeline/shared/audio_utils.py`（或统一公共审计模块）；观察线与简报线均接入热尾检出 → 自动换 seed/微调句尾标点重试自愈（上限 2 次，择优保留），并补充单测 |

**关键设计要点**：
- `D3-03` 是当前代码核查中明确的**单侧能力未共享点**：`detect_tail_cutoff` 目前仅在 `src/citeline/produce/audio_audit.py:186` 实现并在 `:278` 调用，尚未复用到 `src/citeline/commentary/audio.py`。

---

## 四、维度四：自我迭代数据飞轮（5–10 期真实发片后启动）

> 目标：在累积足够真实 B 站反馈样本前**绝不空转搭建复杂 BI**；样本到位后，把表现数据与审片问题闭环回流至选品、包装、词典与回归测试。

| 编号 | 建议项 | 优先级 | 触发条件 | 涉及真实模块路径 | 验收标准 |
| :--- | :--- | :---: | :--- | :--- | :--- |
| `D4-01` | **`episode_performance`（CTR / 留存 / 互动）自动反哺 `shortlist` 选品、标题与封面策略权重** | P2 | 真实发片 ≥ 5–10 期且 `citeline ops analytics` 稳定入库后 | `src/citeline/memory/store.py`、`src/citeline/memory/recall.py`、`src/citeline/ops/bilibili.py`、`src/citeline/commentary/retro.py` | 在 `channel_memory.db` 建立/完善结构化表现记录；输出可解释的轻量权重汇总（按题材、标题句式、封面构图分层对比 CTR 与完播），严禁样本不足时过拟合自动改写决策 |
| `D4-02` | **外部多模态审片与人耳抽听结果结构化入单**（如 `review ingest` 联动 `tts_pronunciation.yaml` 与回归用例） | P2 | 连续 ≥ 3 期出现同类多音字漏改、审片记录散落聊天历史无法回溯时 | `src/citeline/cli/commentary_cmd.py`、`src/citeline/cli/produce_cmd.py`、`src/citeline/shared/handoff_utils.py`、`config/tts_pronunciation.yaml`、`tests/` | 支持将标准审片 JSON/表格（`MM:SS`、卡片/句 ID、类别、原状、严重度、建议）导入 `handoff/` 与问题账本；误读项可一键生成 `tts_pronunciation.yaml` 候选补丁 diff 与对应回归单测草稿（**人工确认后合入**） |
| `D4-03` | **跨版本实片 A/B 效果归因复盘**（主视觉封面 vs 空框、Ken Burns 前后留存、18–25 分钟完播曲线） | P2 | 新旧版本各累积至少 3 期可比发片样本后 | `src/citeline/commentary/retro.py`、`src/citeline/memory/recall.py`、`docs/yinxian_guancha_charter.md`、`docs/yinxian_brief_charter.md` | 生成结构化版本对照复盘报告（显式注明样本量、选题热度混淆变量与置信局限），用于校准宪法中的阶段性健康标尺（如 CTR、留存与互动锚点） |

**关键设计要点**：
- 所有“数据反哺”默认输出**供制片人拍板的参考权重与 diff 建议**，严禁绕过人工审批自动改词典或自动发片。

---

## 五、维度五：工程、运维与剪辑协作长尾

> 目标：在维护窗口按投资回报比清理真实工程债务、加固跨平台边界，并完成已知单期发片尾项。

| 编号 | 建议项 | 优先级 | 触发条件 | 涉及真实模块路径 | 验收标准 |
| :--- | :--- | :---: | :--- | :--- | :--- |
| `D5-01` | **Ken Burns 缩放下沉至 OpenCV / `ffmpeg` 提升 `1080p60` 长片渲染吞吐** | P2 | 首期 `1080p60` 20–25 分钟真片渲染耗时成为明显瓶颈（如 > 25–30 分钟） | `src/citeline/commentary/renderer.py`、`src/citeline/produce/renderer.py`、`src/citeline/commentary/visual_gate.py` | 保持“高亮叠完后整体缩放、零像素漂移”与 `visual_gate` 通过前提下，实测渲染耗时显著下降且画质/帧率无退化（抽帧像素/锐度对照） |
| `D5-02` | **全仓宽泛 `except Exception` 按高危模块分批收窄**（当前 `HEAD 345fd14` 实测共 **256 处**） | P3 | 集中维护窗口，或出现某模块异常被静默吞掉导致难定位时 | `src/citeline/`（优先高危链路：`produce/`、`commentary/`、`ops/`、`collect/`、`audio/`） | 按模块分批收窄为具体异常类型并补全结构化告警日志；禁止无声吞掉阻断性 I/O、校验或解析错误；每批均通过全量 `pytest -q` |
| `D5-03` | **少量 `@pytest.mark.slow` 真实 GPU/TTS/FFmpeg/Playwright 端到端冒烟测试**（当前 `tests/` 中为 **0 处**） | P2 | 重大依赖/渲染管线/模型驱动变更前需要一键真机冒烟时 | `tests/`、`pyproject.toml` | 新增 2–4 个低耗时端到端冒烟用例（如单句 TTS→ASR、单张离线 HTML 卡→PNG、短片 FFmpeg 合成），默认单测跳过，显式 `-m slow` 可在本机 `.venv` 一键跑通 |
| `D5-04` | **`src/citeline/studio/` 去留决策与历史孤儿 `.pyc` 清理**（注：干净 worktree 实测 `.pyc` 为 `0`，需在主工作区本地目录核查） | P3 | 明确后续是否保留本地 Web Studio UI；或升级 Python 环境前做仓库体检 | `src/citeline/studio/`（`jobs.py`、`selection_contract.py`、`server.py`、`workspaces.py`）、`src/citeline/cli/studio_cmd.py` | 输出明确去留结论（保留并补测试 vs 归档/移除以减维护面）；清理主工作区中无对应 `.py` 的本地孤儿 `.pyc` |
| `D5-05` | **`data/bugs_todo.md` 并发写入安全（或迁入本地 SQLite）** | P3 | 多会话/多智能体并行维护频繁出现账本写入覆盖或冲突时 | `src/citeline/memory/store.py`（参考 SQLite 模式）、`src/citeline/shared/`、`AGENTS.md` | 引入文件锁原子写或迁入本地 SQLite 账本（支持 CLI 导出可读 Markdown 视图），并发写入零丢行 |
| `D5-06` | **Resolve Lua 桥接 Windows UTF-8 中文路径加固与多对话会话互斥锁** | P2 | 在 Windows 下使用含中文路径的工程或并发调用 Resolve MCP 时出现乱码/抢焦点 | `src/citeline/ops/resolve_mcp.py`、`src/citeline/commentary/fcpxml_bridge.py`、`src/citeline/commentary/otio_bridge.py`、`docs/resolve_collaboration_spec.md` | 校验中文路径经 UTF-8 编码传入 Lua/FCPXML 无乱码、无找不到文件错误；新增轻量会话级互斥锁防并发写同一 Resolve 时间线并补单测 |
| `D5-07` | **`ep03`（《中小学双休与春秋假》）发片前补主题底图重出新版封面与 `publish_ready.md`** | P1 | `ep03` 正式排期发片前 | `data/studio_episodes/` 对应目录（本地产物，严禁入库）、`src/citeline/commentary/cover.py`、`src/citeline/commentary/publish_pack.py` | 补齐高对比主题底图（杜绝纯黑紫空框），重出 `16:9` 与 `4:3` 双安全区封面（4–8 字钩子、不复读标题）及洁净 7 区块 `publish_ready.md`；发片后及时补录 `bvid` 至 `channel_memory.db` |

---

## 六、分阶段执行建议（什么时候做什么）

| 阶段 | 时间窗口 | 核心目标 | 建议动作 | 纪律约束 |
| :--- | :--- | :--- | :--- | :--- |
| **阶段 0** | **明天（首期实战）** | 首期真片从头到尾实战验收 | 完整跑通选品 → 审稿 → 配音 → 渲染 → 封面/发布包 → 真片人耳/视觉验收；重点记录体感痛点、渲染耗时、SFX 舒适度与封面/标题表现 | **不改代码，只记体感与数据**（异常仅记入 `data/bugs_todo.md`） |
| **阶段 1** | **第 2–4 期后** | 修真痛点，小步提质感 | 按真实反馈优先选做维度一/二/三中真正暴露痛点的 **1–2 项**（典型候选：`D5-07` 发片前收口、`D3-02` 微 SFX 细调、`D3-03` 热尾检测统一、`D1-02` 封面标题轮换） | 每项独立分支 + 回归单测 + 独立只读复核 |
| **阶段 2** | **第 5–10 期后** | 启用数据飞轮 | 累积足够真实 `episode_performance` 样本后，依次启动 `D4-01`（权重反哺）、`D4-02`（审片结构化入单）与 `D4-03`（跨版本 A/B 复盘），同步完善 `D1-01`/`D1-03`/`D1-04` | 严禁样本不足时过拟合自动改规则 |
| **阶段 3** | **按需维护窗口** | 工程长尾与性能扩容 | 按需执行维度五长尾（`D5-01` OpenCV/`ffmpeg` 缩放、`D5-02` 收窄 `except Exception`、`D5-03` `@pytest.mark.slow` 冒烟、`D5-04` `studio/` 去留、`D5-05` 并发写入、`D5-06` Resolve UTF-8 与互斥锁）与维度二高阶组件（`D2-01`–`D2-04`） | 先跑通 `pytest -q` 与 `handoff audit` |
