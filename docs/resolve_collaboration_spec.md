# 《引线观察》DaVinci Resolve 18.6 文件协作与人机热更新规范（SSOT）

> **定位（SSOT）**：本规范为《引线观察》在 **DaVinci Resolve 18.6（Free / Studio）** 下的磁盘目录、Media Pool 组织、FCPXML 1.9 轨道契约、引擎安全区与人机协同热更新的**唯一工程宪法**。
> **关联文档**：视觉与色彩宪法见 [commentary_visual_direction.md](file:///c:/Users/jinx/Desktop/proj/citeline/docs/commentary_visual_direction.md)；Remotion 与动效分工见 [commentary_motion_spec.md](file:///c:/Users/jinx/Desktop/proj/citeline/docs/commentary_motion_spec.md)；可扩展动效预设注册表见 [resolve_motion_presets.yaml](file:///c:/Users/jinx/Desktop/proj/citeline/config/resolve_motion_presets.yaml)。

---

## 一、OS 磁盘单一事实源（Source vs. Derived 物理隔离）

Resolve 通过绝对路径引用外部媒体，**磁盘目录即唯一事实源**。单期目录 `data/studio_episodes/<ep>/`（或 `data/commentary/<ep>/` 归档目录）严格划分为**源资产层**与**Resolve 派生层**：

| 层级 | 目录 | 职责与内容 | 读写约束 |
| :--- | :--- | :--- | :--- |
| **源资产层（Source）** | `audio/`、`cards/`、`charts/`、`html_cards/`、`motion/`、`visuals/` | 口播原始音频、原件实拍 PNG + `.hl.json`、数据图表、HTML 信息图、Remotion 渲染 MP4、视觉工坊草稿与成品 | 仅新增不可变版本文件；工程打开期间严禁原地删除、移动或重命名 |
| **Resolve 派生层（Derived）** | `otio/`、`otio/otio_assets/`、`otio/otio_assets/subs/` | 导出的 `.fcpxml` / `.otio` / `.srt`、午夜靛紫底图、圆角阴影派生图 `{clip_name}_studio.png`、扫光 `.mov`、头像/底栏 PNG、30fps 进度条 `.mov`、广播字幕 PNG、48kHz Stereo WAV | 由 `fcpxml_bridge.py` / `otio_bridge.py` 确定性生成，严禁手工混放原始工程素材 |

### 三条磁盘红线
1. **活跃工程禁动原文件**：Resolve 打开活跃工程期间，严禁在 OS 层面原地删除、移动或重命名任何已被 Media Pool 引用的媒体文件（会导致瞬间 Media Offline）。
2. **禁入网盘实时同步目录**：严禁将媒体目录或 Resolve 项目库置于 OneDrive / Dropbox / 百度网盘 / iCloud 等实时双向同步目录内，防止同步锁与文件句柄冲突损坏工程或缓存。
3. **热更新必须不可变命名（Immutable Versioning）**：修改已有画面、派生图或字幕时，**必须产出带新版本号或内容短哈希的新文件名**（如 `card_03_v2.png`、`shot_05_studio_v2.png`、`sub_0042_<sha1_10>.png`），**严禁直接覆盖被 Windows 进程句柄锁定的旧文件**（既防 `PermissionError`，也防 Resolve 缓存命中旧帧）。

---

## 二、Media Pool 标准 6-Bin 隔离结构

导入或整理 Resolve 工程时，Media Pool 根目录统一采用以下 6 个标准 Bin，确保人工精修与 AI 资产互不污染：

| Bin 名称 | 存放内容 | 归属 |
| :--- | :--- | :--- |
| `01_TIMELINES` | 全部版本化时间线（`<ep>_<deliverable>_<aspect>_v<NN>`） | 人机共用（受阶段闸门约束） |
| `02_SHOTS` | 主镜头素材（`V2`：全屏原件图卡、`*_studio.png` 派生图、Remotion MP4） | AI 生成 / 人工只读引用 |
| `03_AUDIO` | 48kHz Stereo PCM16 配音 WAV（`A1`）及人工补充 BGM / SFX（`A2`/`A3`） | `A1` AI 托管 / `A2-A3` 人工 |
| `04_OVERLAYS_VFX` | 底图（`V1`）、扫光微片段 `.mov` 与 hold PNG（`V3`）、双头像（`V4`）、章节底栏（`V5`）、平滑进度条 `.mov`（`V6`） | AI 托管 |
| `05_SUBTITLES` | 像素级广播字幕 PNG（`V7`，媒体池名 `sub_XXXX_<sha1>.png`）及备查 `.srt` | AI 托管 |
| `06_IMPORTS_ARCHIVE` | 已淘汰的旧版时间线、旧版 FCPXML 导入副本与被替换的旧资产（只归档不误删） | 归档隔离区 |

---

## 三、版本化命名、`.drp` 里程碑快照与 `Project.db` 禁令

1. **时间线命名规范**：`<ep>_<deliverable>_<aspect>_v<NN>`
   - 示例：`ep03_main_16x9_v01`、`ep03_main_16x9_v02`、`ep03_teaser_9x16_v01`。
   - 严禁覆盖同名时间线；每次结构性重导必须递增版本号 `v<NN>`，旧时间线移入 `06_IMPORTS_ARCHIVE`。
2. **FCPXML 导出命名规范**：`<ep>_v<NN>.fcpxml`（例如 `ep03_v01.fcpxml`；当前 `export_commentary_fcpxml` 默认文件名为 `<ep>.fcpxml`，Python API 可通过 `fcpxml_name` 参数指定版本号，CLI `citeline commentary export-fcpxml` 目前尚未暴露 `--fcpxml-name`，迭代多版本时应通过 `--out-dir` 分目录导出或导出后显式重命名归档）。
3. **`Project.db` 绝对禁令**：**严禁任何脚本、工具或人工直接读写 Resolve 本地 SQLite 数据库 `Project.db`**。所有工程操作仅允许通过两条官方安全通道：
   - 离线交换文件：FCPXML 1.9（`citeline commentary export-fcpxml`）或 OTIO（`citeline commentary export-otio`）；
   - 运行时内部桥接：`citeline.ops.resolve_mcp` + Resolve 内置 Lua 脚本 `citeline_resolve_bridge.lua`（`Workspace -> Scripts -> Utility -> citeline_resolve_bridge`）。
4. **自动备份与 `.drp` 里程碑快照**：
   - 在 Resolve `Preferences -> User -> Project Save and Load` 中强制开启 **`Project Backups`**；
   - 在以下 **3 个里程碑节点** 必须手动导出 `.drp`（`File -> Export Project...`）存入单期 `handoff/` 或备份目录：
     1. **初导验收后**（`v01` 确认音画轨道完整、零脱机）；
     2. **人工精修前**（进入 `LOCKED` 状态前留底）；
     3. **终审交付前**（最终渲染出片前锁定可回溯快照）。

---

## 四、7+1 固定轨道契约与人机物理隔离

由 `src/citeline/commentary/fcpxml_bridge.py` 导出的 FCPXML 1.9 严格锁定 **7 条视频轨 + 1 条音频轨** 为 AI 托管区，上方视频轨与下方音频轨为人工预留区，物理隔离互不踩踏：

| 轨道 | FCPXML Lane | 轨道名称 | 承载内容与命名契约 | 托管归属 |
| :--- | :--- | :--- | :--- | :--- |
| **`V1`** | Spine | `V1_BG` | 午夜靛紫网格底图 `otio_assets/bg_midnight_indigo.png`（全片时长 Spine 锚点） | **AI 托管** |
| **`V2`** | `lane="1"` | `V2_SHOTS` | 主镜头：`studio` 模式派生圆角阴影图 `otio_assets/{clip_name}_studio.png`、`fullbleed` 全屏图卡/原件、Remotion MP4 | **AI 托管** |
| **`V3`** | `lane="2"` | `V3_HIGHLIGHTS` | 轻量透明 `qtrle` 扫光微片段 `{clip_name}_sweep.mov`（约 15 帧、~180KB 级）+ 静帧驻留 hold PNG `{clip_name}_hl.png` | **AI 托管** |
| **`V4`** | `lane="3"` | `V4_AVATARS` | 双人圆框头像层 `avatars_{spk}_{std\|foc}.png`（仅 `studio` 模式出现，`fullbleed` 自动隐去） | **AI 托管** |
| **`V5`** | `lane="4"` | `V5_CHROME` | 底部章节底栏 `chrome_ch{NN}.png`（如 6 章底栏，按章节时段无缝拼接） | **AI 托管** |
| **`V6`** | `lane="5"` | `V6_PROGRESS` | 30fps 平滑进度条透明 `.mov`（`progress_bar_smooth.mov`，智能缓存） | **AI 托管** |
| **`V7`** | `lane="6"` | `V7_SUBTITLES` | 像素级广播字幕 PNG（与 `renderer.py::_draw_sub` 像素一致；磁盘/媒体池文件名 `otio_assets/subs/sub_XXXX_<sha1>.png`，时间线片段名 `sub_XXXX`） | **AI 托管** |
| **`A1`** | `lane="-1"` | `A1_VO` | 广播级 `48kHz Stereo PCM16 WAV`（`{stem}_48k_stereo.wav`，智能缓存） | **AI 托管** |
| **`V8+`** | — | 人工画面轨 | 人工 B-roll、补充贴片、遮罩、局部字幕修补 | **人工预留（AI 禁写）** |
| **`A2 / A3`** | — | 人工音频轨 | 人工 BGM、转场/强调 SFX | **人工预留（AI 禁写）** |

---

## 五、DaVinci Resolve 18.6.6 引擎安全区红线（实机已验证）

以下红线均经 DaVinci Resolve 18.6.6 实机排坑验证并固化于 `fcpxml_bridge.py`：

1. **序列与色彩基准**：固定 `1920×1080`、`30fps`（`FFVideoFormat1080p30`，`frameDuration="1/30s"`）、`1-1-1 (Rec. 709)`、`tcFormat="NDF"`（Non-Drop Frame）。
2. **音频基准**：强制转码为 `48kHz`、`Stereo`（`audioChannels="2"`、`audioRate="48000"`）、PCM16 WAV，规避单声道/非 48kHz 采样率导入偏移。
3. **静帧 `<asset>` 强制 `duration="0s"`**：FCPXML 1.9 中所有静态图片资源（`.png` / `.jpg` / `.jpeg` / `.webp` / `.bmp`）的 `<asset>` **必须声明 `duration="0s"`**，并使用 `file://localhost/...` 路径 URI，否则 Resolve 18.6.6 会出现静帧无法铺满片段时长或导入报空的问题。
4. **静帧关键帧致命陷阱（严禁触发）**：
   - 在 Resolve 18.6.6 中，对 `duration="0s"` 的静帧 PNG 挂载 `time="0s"` 的 `<adjust-transform>` 或 `<adjust-blend>` 关键帧时，Resolve 会把 `time="0s"` 误解析为未初始化帧号 **`682563307`**，导致 `<adjust-blend>` 透明度永久卡死在 **`0%`**（整段画面透明消失）。
   - **安全解法**：静帧片段严禁输出 `<adjust-transform>` / `<adjust-blend>` 关键帧；动效关键帧仅允许用于视频片段（`<asset-clip>`，如 Remotion MP4），静帧上的局部高亮扫光统一通过 `V3` 的透明 `qtrle` `.mov` 微片段承载。

---

## 六、热更新 vs 全量重导决策矩阵（现状 vs 目标态）

> **诚实口径声明**：必须严格区分**当前代码仓库现状（`feat/resolve-fcpxml-presets @ 075f2f6`）**与**后续补齐 `replace_clip` 后的目标态**，严禁把未实现能力当作现成功能使用。

### 6.1 当前代码现状（As-Is，已落地 `replace_clip` + 6-Bin + FCPXML 一键导入）
- **原地写入与热更新指令均已就绪**：`citeline_resolve_bridge.lua` 与 `resolve_mcp.py` 现已内置 `add_markers`（审片打标）与 `replace_clip`（调用 `TimelineItem:GetMediaPoolItem():ReplaceClip(newAbsPath)`），`import_otio` 导入前默认自动建立并切换至 `01_TIMELINES` 6-Bin 结构。
- **一键导入已切换 FCPXML 1.9 默认通道**：`resolve_import_citeline_episode` 默认导出并导入 7+1 轨 FCPXML 1.9（`<ep>_main_16x9_v01`），仅在显式传 `format="otio"` 时走旧版 OTIO + SRT；同时修复了此前 `resolve_mcp.py` 调用 `export_commentary_otio` / `import_otio_overrides` 的位置参数 `TypeError`。
- **`fcpxml_bridge.py` 已接入 `overrides.json` 与 `--fcpxml-name`**：结构迭代期运行 `citeline commentary export-fcpxml --episode-dir <dir> --overrides <ov> --fcpxml-name <ep>_v02.fcpxml` 可直接消费补丁层（镜头启停/起止/模式/预设、高亮偏移/启停、字幕 `display`）。
- **实机复核提醒**：`ReplaceClip` 在 Windows Resolve 18.6.6 下对透明 `qtrle` `.mov` 及渲染缓存的刷新表现，首次实机调用时需按第 7.2 节确认无旧缓存残留。

### 6.2 补齐 `replace_clip` 后的目标态（To-Be）
在 `citeline_resolve_bridge.lua` 与 `resolve_mcp.py` 补齐基于 Resolve API **`TimelineItem:GetMediaPoolItem():ReplaceClip(newAbsPath)`** 的热更新命令后，人机协作按是否改变时间结构分为两类：

> **共享 `MediaPoolItem` 联动风险红线**：`ReplaceClip(newAbsPath)` 修改的是底层 `MediaPoolItem` 而非单个时间线片段。对于每镜独立命名的资产（如 `sub_XXXX_<sha1>.png`、`{clip_name}_studio.png`、`{clip_name}_sweep.mov`）可安全原地替换；但对于 `fcpxml_bridge.py` 在 `asset_map` 中去重复用的共享资产（如 `V4` 头像、`V5` 章节底栏、或多镜头复用的同一张 `V2` 图卡），调用 `ReplaceClip` 会**联动更新所有引用该 `MediaPoolItem` 的时间线片段**——若仅需修改其中一处，必须先导出独立新文件并单独替换该镜头，严禁误改共享 `MediaPoolItem`。

| 修改场景 | 是否改变时长/结构 | 当前现状（As-Is） | 目标态（补齐 `replace_clip` 后） | 关键前提与说明 |
| :--- | :---: | :--- | :--- | :--- |
| **添加审片/修改意见标记** | 否 | **原地热更新**（`resolve_add_markers`） | **原地热更新**（`resolve_add_markers`） | 零破坏，两阶段均可用 |
| **修改 `fullbleed` 图卡/原件内容**（同分辨率、同展示时长） | 否 | 导出新版 FCPXML，新建时间线重导 | **原地热更新**（生成新版本号 PNG → `ReplaceClip`） | 完整保留人工转场、调色与 `V8`/`A2-A3` |
| **修改 `studio` 图卡内容**（同展示时长） | 否 | 重新生成派生图 + 新建时间线重导 | **原地热更新**（先重生成带圆角阴影的新版 `otio_assets/{clip_name}_studio_vN.png` → `ReplaceClip`） | **不可直接拿裸图替换 `_studio.png`**，必须先走派生圆角阴影合成 |
| **修正单句字幕错别字**（不改停顿与句长） | 否 | 重导 FCPXML + 新建时间线 | **原地热更新**（生成 `sub_XXXX_<new_sha1>.png` → 按 `V7` 片段名 `sub_XXXX` 定位并 `ReplaceClip`） | 利用时间线片段名 `sub_XXXX` 与内容哈希文件名的解耦设计 |
| **替换同帧数扫光 `.mov` / 头像 PNG / 章节底栏 PNG** | 否 | 重导 FCPXML + 新建时间线 | **原地热更新**（新版本号文件 → `ReplaceClip`） | 扫光 `.mov` 帧数必须与原片段严格一致 |
| **修改单句配音且音频变长/变短** | **是** | **必须新建 `v<NN+1>` 时间线全量重导** | **必须新建 `v<NN+1>` 时间线全量重导** | 音频变长会导致后续全部句子、字幕、高亮时间戳整体漂移，严禁原地硬塞 |
| **增删镜头、调换镜头顺序、调整镜头时长** | **是** | **必须新建 `v<NN+1>` 时间线全量重导** | **必须新建 `v<NN+1>` 时间线全量重导** | 改变 Spine / Lane 拓扑结构，必须走版本化新时间线 |
| **增减章节或修改工程帧率（30fps ↔ 60fps）** | **是** | **必须新建 `v<NN+1>` 时间线全量重导** | **必须新建 `v<NN+1>` 时间线全量重导** | 涉及 `V5` 底栏重算与 `V6` 进度条重渲染 |

---

## 七、两阶段人机协作闸门与 Render Cache 排障

### 7.1 两阶段锁定闸门
- **阶段 A：结构迭代期（`v01 ~ v0N`）**
  - 适用时机：文稿微调、单句重配、镜头增删与节奏试错期。
  - 协作规则：AI 每次改动递增版本号导出 `<ep>_v<NN>.fcpxml` 并新建 `<ep>_main_16x9_v<NN>` 时间线，旧时间线移入 `06_IMPORTS_ARCHIVE`。人工此阶段仅审片、打标（`add_markers`），**暂不做重度调色、转场与 BGM 铺轨**。
- **阶段 B：精修锁定（`LOCKED`）**
  - 触发条件：制片人确认结构定稿，导出 **“人工精修前 `.drp`”**，开始在 Resolve 中执行调色、转场、`V8` B-roll 叠加或 `A2/A3` 混音。
  - 锁定红线：**进入 `LOCKED` 后，严禁覆盖或重建已锁定时间线**。
  - 允许操作：① AI 通过 `add_markers` 写入审片/校对标记；② 目标态 `replace_clip` 就绪后，仅允许以**不可变新文件名**原地热更新等时长单资产；若遇 P0 级事实/配音硬伤必须改时长，须先经制片人批准，导出新版时间线并人工迁移 `V8`/`A2-A3` 轨道。

### 7.2 Render Cache (`CacheClip`) 清理排障规范
当通过新文件热更新图卡、字幕或透明扫光 `.mov` 后，若 Resolve 播放监视器仍出现旧图残影、错字未刷新或透明通道异常，按以下顺序排查：
1. **核验不可变文件名**：确认新资产确实使用了新版本号/新短哈希路径（而非原地覆写旧路径），并在 Media Pool 中右键片段 → `Clip Attributes` / `File Path` 确认已指向新路径。
2. **清理 Render Cache**：在 Resolve 顶部菜单执行 **`Playback -> Delete Render Cache -> All`**（或仅对异常片段右键清除其缓存），强制废弃 `CacheClip` 目录中的旧渲染帧。
3. **验证与重启**：清空缓存后拖动播放头重绘当前帧；若 Windows 文件句柄仍残留旧缓冲，执行 `File -> Save Project` 后重启 Resolve 复核。

---

## 八、常用入口命令速查

```powershell
# 1. 导出 FCPXML 1.9 + UTF-8 SRT（默认写入 <episode-dir>/otio/，可选 --overrides 与 --fcpxml-name）
.venv\Scripts\python.exe -m citeline commentary export-fcpxml --episode-dir <dir> --overrides <dir>\overrides.json --fcpxml-name <ep>_v02.fcpxml

# 2. 安装 / 检查 Resolve 18.6 内置 Lua 桥接状态
.venv\Scripts\python.exe -m citeline.ops.resolve_mcp --install-bridge
.venv\Scripts\python.exe -m citeline.ops.resolve_mcp --bridge-status
```
