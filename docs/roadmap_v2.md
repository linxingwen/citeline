# Citeline 迭代路线图与待办总清单（v2）

> **基线快照**：`HEAD = 3d9569e`（`main` 分支）｜**更新日期**：2026-12-31  
> **文档定位**：按最新优先级重排后的未来迭代清单。与 [ARCHITECTURE_ROADMAP.md](ARCHITECTURE_ROADMAP.md) 及各节目宪法（[yinxian_brief_charter.md](yinxian_brief_charter.md)、[yinxian_guancha_charter.md](yinxian_guancha_charter.md)）互补，仅保留当前确认待演进的事项。

---

## 零、核心原则与优先级定义

- **小步推进、痛点驱动**：每次仅从当前最影响观感/听感或稳定性的 1–2 项切入，独立分支开发并补齐回归单测。
- **双模式隔离**：日常出片阶段保持引擎冻结（临时问题记入 `data/bugs_todo.md`）；代码改造统一在维护窗口收敛。
- **优先级定义**：
  - `P1`：直接影响真实听感、成片质量或近期发片闭环，优先排期。
  - `P2`：显著提升视听表现力、工程可维护性或数据复盘效率，按阶段推进。
  - `P3`：长期性低紧迫度债务清理，按需启用。

---

## 一、维度一：听觉质感与声音叙事层次（最高优先级，最先迭代）

> 目标：在“正文严格零 BGM + EBU R128 广电响度 + 断拍/劈词自愈”底座上，打通双产品线句尾防截断自愈，并进一步打磨呼吸感、微音效与长片耐听度。

| 编号 | 建议项 | 优先级 | 触发条件 | 涉及真实模块路径 | 验收标准 |
| :--- | :--- | :---: | :--- | :--- | :--- |
| `D1-01` | ~~**`detect_tail_cutoff` 热尾检测与断崖自愈下沉共享层**~~（**已完成 `ffc8921`**；统一覆盖《引线简报》与《引线观察》） | P1 | 已完工 | `src/citeline/shared/audio_utils.py`、`src/citeline/produce/audio_audit.py`、`src/citeline/commentary/audio.py` | 已将 `detect_tail_cutoff` 与 `normalize_active_rms_for_tail_check` 下沉共享层并在 `audio_audit.py` 重导出；《引线观察》已接入 2 次重试自愈与 `tail_cutoff_retry_count`/`tail_cutoff_flagged_count` 记录 |
| `D1-02` | ~~**微 SFX 密度、音量曲线与音色按真片人耳反馈细调**~~（**已完成 `ffc8921`**；最小间隔冷却 + 分类型 dB 偏移钳制） | P1 | 已完工 | `src/citeline/commentary/audio.py`、`src/citeline/produce/audio_sfx.py`、`profiles/` | 已支持 `min_spacing_sec` 防扎堆冷却（`chapter_thump` 独立间隔豁免）与分类型 dB 偏移/增益，严格钳制在 `-24.0 ~ -20.0 dB` 且正文零 BGM；后续按真片人耳反馈继续微调参数即可 |
| `D1-03` | ~~**20 分钟长片段落级停顿与语速呼吸曲线**~~（**已 Pivot 并完工**：放弃 `atempo` 变语速曲线，改为**多级停顿层次 + `-64 dBFS` 连续底噪 + 微 SFX 人声频段保护 + LRA 口径统一**） | P1 | 已完工 | `src/citeline/shared/audio_utils.py`、`src/citeline/commentary/audio.py`、`src/citeline/produce/audio_sfx.py`、`src/citeline/audio/qwen3_tts_cli.py` | ① 《引线观察》补齐章节停顿 `0.95s` 与逻辑重拍 `0.60s`；② 两条管线句间铺 `-64 dBFS` 连续低通 room tone；③ 简报 SFX 校准至 `-21 dBFS`，`page_turn`/`highlight` 在 `1.5–3.5 kHz` 陷波 `-4.5 dB`；④ 统一 LRA 目标与软告警 |

---

## 二、维度二：视频表现手法与视听语言跃升

> 目标：在守住 [commentary_visual_direction.md](commentary_visual_direction.md) 与 [commentary_motion_spec.md](commentary_motion_spec.md) “图形即证据、克制无弹跳”的前提下，按真实选题逐步扩充叙事兵器库。

| 编号 | 建议项 | 优先级 | 触发条件 | 涉及真实模块路径 | 验收标准 |
| :--- | :--- | :---: | :--- | :--- | :--- |
| `D2-01` | **地理与空间地图叙事**（缩放、高亮、路线/流向动画） | P2 | 出现强区域差异、物流/产业链流向、跨省政策试点对比等深度选题 | `motion_studio/`、`src/citeline/commentary/cards.py`、`src/citeline/commentary/spec_builder.py`、`docs/commentary_motion_spec.md` | 新增可声明式配置的地图镜头契约（区域底图 + 高亮着色 + 路线绘制 + 词级时间戳触发）；底图来源合法无版权风险；右上角留白与 `≥ 7.0:1` 对比度通过 `visual_gate` |
| `D2-02` | **多原件同屏“焦点漫游”侦探墙**（2–3 份异构原件连线互证） | P2 | 涉及跨部委公文矛盾、财报 vs 媒体报道互证等需要“同屏对质”的段落 | `src/citeline/commentary/evidence.py`、`src/citeline/commentary/cards.py`、`motion_studio/` | 支持 2–3 份去噪原件同屏排布，按词级时间戳依次推近焦点原件、其余柔和压暗（`0.36–0.42`）并绘出细引线；单行正文在推近态仍满足手机端可读红线（视觉高度 ≥ `34px`） |
| `D2-03` | **动态数据演进**（时间轴跳变、动态柱图竞速、结构漏斗演进） | P2 | 遇到 ≥ 5 年长周期走势、排名易位或层级流失率拆解的强数据议题 | `motion_studio/`、`src/citeline/commentary/cards.py`、`src/citeline/produce/remotion_cards.py`、`src/citeline/produce/data_cards.py` | 补齐 1–2 个通用演进组件，遵循直接标注（零角落图例）、双重编码（色盲安全）与统一缓动 `cubic-bezier(0.22, 1, 0.36, 1)`；同骨架单期限用 1 次 |
| `D2-04` | **章节转场视觉钩子与无版权实景材质库规范** | P2 | 真片观感出现材质单一，或实景图每次临时找图耗时高 | `docs/commentary_visual_direction.md`、`src/citeline/commentary/cards.py`、`src/citeline/commentary/evidence.py` | 制定实景图来源白名单、授权登记字段与去水印核验清单；每期稳定引入 1–2 个主题相关无版权实景定格或地图锚点；章节转场钩子保持克制节奏 |

---

## 三、维度三：工程底座、运维与剪辑协作（长期性优化）

> 目标：在维护窗口按投资回报比持续清理工程债务、加固跨平台边界，提升长期渲染吞吐与稳定性。

| 编号 | 建议项 | 优先级 | 触发条件 | 涉及真实模块路径 | 验收标准 |
| :--- | :--- | :---: | :--- | :--- | :--- |
| `D3-01` | **`ep03`（《中小学双休与春秋假》）发片前补主题底图重出新版封面与 `publish_ready.md`** | P1 | `ep03` 正式排期发片前 | `data/studio_episodes/` 对应目录（本地产物，不入库）、`src/citeline/commentary/cover.py`、`src/citeline/commentary/publish_pack.py` | 补齐高对比主题底图（杜绝纯黑紫空框），重出 `16:9` 与 `4:3` 双安全区封面（4–8 字钩子、不复读标题）及洁净 7 区块 `publish_ready.md`；发片后及时补录 `bvid` 至 `channel_memory.db` |
| `D3-02` | **Ken Burns 缩放下沉至 OpenCV / `ffmpeg` 提升 `1080p60` 渲染吞吐** | P2 | `1080p60` 20–25 分钟真片渲染耗时成为明显瓶颈（如 > 25–30 分钟） | `src/citeline/commentary/renderer.py`、`src/citeline/produce/renderer.py`、`src/citeline/commentary/visual_gate.py` | 保持“高亮叠完后整体缩放、零像素漂移”与 `visual_gate` 通过前提下，实测渲染耗时显著下降且画质/帧率无退化 |
| `D3-03` | **少量 `@pytest.mark.slow` 真实 GPU/TTS/FFmpeg/Playwright 端到端冒烟测试** | P2 | 重大依赖/渲染管线/模型驱动变更前需要一键真机冒烟时 | `tests/`、`pyproject.toml` | 新增 2–4 个低耗时端到端冒烟用例（单句 TTS→ASR、单张离线 HTML 卡→PNG、短片 FFmpeg 合成），默认单测跳过，显式 `-m slow` 可在本机 `.venv` 一键跑通 |
| `D3-04` | ~~**Resolve Lua 桥接 Windows UTF-8 中文路径加固与多对话会话互斥锁**~~（**已完成 `0a742b7`**） | P2 | 已完工 | `src/citeline/ops/resolve_mcp.py`、`src/citeline/commentary/otio_bridge.py`、`src/citeline/commentary/fcpxml_bridge.py` | 已补齐 Lua 字符串/中文路径安全转义、OTIO/FCPXML `file://` URI 幂等百分号编码与原子会话互斥锁 `acquire_resolve_session_lock`（含超时与陈旧锁回收） |
| `D3-05` | ~~**统一 `handoff.py` 与 `memory/ingest.py` 视觉画像计数逻辑（单一真相源）**~~（**已完成 `7e21613`**） | P2 | 已完工 | `src/citeline/shared/visual_profile.py`、`src/citeline/commentary/handoff.py`、`src/citeline/memory/ingest.py` | 已抽取单一共享 helper 并统一 SVG/实景/动效计数口径，两处调用点完全一致且保留 `storyboard.json` 兜底 |
| `D3-06` | **全仓宽泛 `except Exception` 按高危模块分批收窄** | P3 | 集中维护窗口，或出现某模块异常被静默吞掉导致难定位时 | `src/citeline/`（优先高危链路：`produce/`、`commentary/`、`ops/`、`collect/`、`audio/`） | 按模块分批收窄为具体异常类型并补全结构化告警日志；禁止无声吞掉阻断性 I/O、校验或解析错误；每批均通过全量 `pytest -q` |
| `D3-07` | **`src/citeline/studio/` 去留决策与历史孤儿 `.pyc` 清理** | P3 | 明确后续是否保留本地 Web Studio UI；或升级 Python 环境前做仓库体检 | `src/citeline/studio/`、`src/citeline/cli/studio_cmd.py` | 输出明确去留结论（保留并补测试 vs 归档/移除以减维护面）；清理主工作区中无对应 `.py` 的本地孤儿 `.pyc` |
| `D3-08` | **`data/bugs_todo.md` 并发写入安全（或迁入本地 SQLite）** | P3 | 多会话/多智能体并行维护频繁出现账本写入覆盖或冲突时 | `src/citeline/memory/store.py`、`src/citeline/shared/`、`AGENTS.md` | 引入文件锁原子写或迁入本地 SQLite 账本（支持 CLI 导出可读 Markdown 视图），并发写入零丢行 |

---

## 四、维度四：自我迭代数据飞轮（后续阶段，待 5–10 期真实发片后启动）

> 目标：在累积足够真实 B 站反馈样本前**暂缓启动**；样本到位后，把表现数据与审片问题闭环回流至选品、包装、词典与回归测试。

| 编号 | 建议项 | 优先级 | 触发条件 | 涉及真实模块路径 | 验收标准 |
| :--- | :--- | :---: | :--- | :--- | :--- |
| `D4-01` | **`episode_performance`（CTR / 留存 / 互动）反哺 `shortlist` 选品、标题与封面权重** | P2 | 真实发片 ≥ 5–10 期且 `citeline ops analytics` 稳定入库后 | `src/citeline/memory/store.py`、`src/citeline/memory/recall.py`、`src/citeline/ops/bilibili.py`、`src/citeline/commentary/retro.py` | 建立/完善结构化表现记录；输出可解释的轻量权重汇总（按题材、标题句式、封面构图分层对比 CTR 与完播），严禁样本不足时过拟合自动改写决策 |
| `D4-02` | **外部多模态审片与人耳抽听结果结构化入单** | P2 | 连续 ≥ 3 期出现同类多音字漏改、审片记录散落聊天历史无法回溯时 | `src/citeline/cli/commentary_cmd.py`、`src/citeline/cli/produce_cmd.py`、`src/citeline/shared/handoff_utils.py`、`config/tts_pronunciation.yaml`、`tests/` | 支持将标准审片 JSON/表格导入 `handoff/` 与问题账本；误读项可一键生成 `tts_pronunciation.yaml` 候选补丁 diff 与对应回归单测草稿（人工确认后合入） |
| `D4-03` | **跨版本实片 A/B 效果归因复盘** | P2 | 新旧版本各累积至少 3 期可比发片样本后 | `src/citeline/commentary/retro.py`、`src/citeline/memory/recall.py`、`docs/yinxian_guancha_charter.md`、`docs/yinxian_brief_charter.md` | 生成结构化版本对照复盘报告（显式注明样本量、选题热度混淆变量与置信局限），用于校准宪法中的阶段性健康标尺 |

---

## 五、执行优先级排期表

| 阶段 | 聚焦维度 | 优先项 | 说明 |
| :--- | :--- | :--- | :--- |
| **已完成** | 维度一：听觉质感与声音叙事层次 | `D1-01`、`D1-02`、`D1-03`（Pivot） | 维度一已全部收口并经真实 DSP 指标核验 |
| **按需穿插** | 维度三：工程底座与运维 | `D3-01`、`D3-02`、`D3-03`、`D3-04`、`D3-05`（待确认） | 发片前清 `ep03` 封面；维护窗口按需推进性能、冒烟与桥接加固 |
| **选题驱动** | 维度二：视频表现手法跃升 | `D2-01`–`D2-04` | 有强地理/多原件/长周期数据选题时绑定实战开发 |
| **样本到位后** | 维度四：自我迭代数据飞轮 | `D4-01`–`D4-03` | 累积 5–10 期真实 B 站发片数据后启动 |
