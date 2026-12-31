---
name: citeline-engineering
description: >-
  Standard engineering SOP for modifying Citeline's Python media/AI pipeline
  (src/citeline/, config/, tests/, pyproject.toml). Use whenever entering Mode 2
  maintenance to fix bugs, execute work orders, upgrade audio/video/card
  rendering, add schema fields, or refactor engine modules.
---

# Citeline 引擎研发与改造 SOP（模式二专属）

> **定位**：约束 AIGC 音视频自动化管线（`Media Pipeline × AI Application Engineering`）的代码改造、架构演进与端到端验收纪律，与内容出片 Skill（`reference-video-production`、`commentary-deep-research`）对称闭环。
> **核心原则**：`提示词管判断与流程，测试与门禁管底线与拦截。`

## 1. 触发与适用范围
凡涉及 `src/citeline/`、`config/`、`tests/`、`pyproject.toml` 的 Bug 修复、工单开发、渲染/音频/质检升级或代码重构，**动手前必读本文件**，并在独立 Git 分支开发。

## 2. 六步标准改造流

### Step 1：先定边界与复现（Design & Repro First）
- **改前对齐**：先列清根因/目标、涉及文件与符号、影响面与验证方案。跨模块重构、变更公开数据契约或新增外部依赖时，必须先向用户确认再动代码。
- **范围收敛**：聚焦当前目标做最小完整改动；严禁顺手重构无关模块或批量重排未改动区域格式。
- **红 → 绿 → 重构**：修 Bug 先写可稳定复现的失败单测，再做根因修复，验证通过后清理冗余。
- **外部模型/库先查源码与官方实证**：涉及 `Qwen3-TTS`、`Qwen3-ASR`、`FFmpeg`、`Playwright` 等外部依赖故障时，先读官方文档、本地包源码与开源社区 Issue，算清底层机制（如 codec 帧率与上下文上限）再动手，严禁靠猜叠参数补丁。

### Step 2：数据契约向后兼容（Schema Compatibility）
- 修改 `script.json`、`manifest.json`、`brief.json`、配置 YAML 或 SQLite 表结构时，新增字段必须带默认值，确保历史归档、`docs/script_example.json` 及全部只读验效样本（`yinxian7/8/9`、`ep01_consumption_tax`、`harbin_sick_pig`）仍可正常解析与回放。
- 严禁修改 `ArchiveStore` 已有归档文件，严禁在维护任务中顺手改动 `profiles/` 真实节目配置。

### Step 3：严禁静默降级与假通过（Fail Loud, No Silent Hacks）
- **跨模块契约显式校验**：`script.lines` 与 `vo_lines` 组数映射、章节开场判定、媒体正文清洗、短卡停留吸并等契约出现长度不一致、字段缺失或低重合匹配时，必须显式报错或按唯一真相源（SSOT）显式归并，**严禁静默跳过核心逻辑或悄悄回退成空卡/错卡**。
- **禁止糊弄过测**：严禁通过放宽门禁阈值、删改既有断言、硬编码单期特例分支或 `except Exception: pass` 吞异常来换取绿灯。

### Step 4：音视频与离线推理红线（Media Pipeline Discipline）
- **离线可复现**：渲染、排版、质检保持本地离线运行，严禁偷偷引入外部网络或云端 LLM 依赖；**严禁在 `src/citeline/` 硬编码本机绝对路径**（如 `D:\ai_models\...`、`C:\Users\...`）。
- **子进程安全**：`ffmpeg` / `Playwright` / GPU 推理子进程必须显式处理超时、非零退出码、错误日志与临时文件清理；向 `ffmpeg` 喂帧严禁使用未排空的 `stderr=subprocess.PIPE`。
- **声画与环境基线**：守住 `1080p30` 分辨率/帧率基线、EBU R128 响度基线（`-16.0 LUFS`、`TP ≤ -1.0 dBFS`）以及 GPU 环境 `transformers==4.57.6` 锁定。
- **Qwen3-TTS 截尾根因与验证校准**：`Qwen3-TTS-12Hz-1.7B-Base` 在 ICL 模式下存在 `[ref_code + gen_code] ≈ 251` 帧（约 `20.08s`）总流上限，长参考音（`> 6.5s`）不得再追加尾部静音，优先启用 `x_vector_only_mode=True` 并同步纳入 `make_tts_cache_key`；且因 `Qwen3-ASR-0.6B`（LLM 脑补尾字）与 `detect_tail_cutoff`（漏过软 EOS 衰减）均存在假阴性，音频修补须结合原始帧长核算与短切片实听确认。

### Step 5：分级验收与真实主流程穿透（Layered & Physical Verification）
1. **逻辑改动**：新增回归单测 + 运行全量 `.venv\Scripts\python.exe -m pytest -q`（必须 `0 failed`）。
2. **改动必须穿透真实主流程**：修改 `evidence_shot.py` / `tts_pipeline.py` / `renderer.py` / `subtitle_align.py` / `produce_cmd.py` 后，**单卡假图预览和 Mock 单测一律不算验收通过**；必须在真实 `script.json` 上跑通主调用链，确认新分支真正被触发且生效。
3. **成片呈报前强制“物理验尸三件套”**（无论 `visual_audit` 是否全绿）：
   - **① 全章关键帧拼图**：`ffmpeg` 抽帧到 `scratch/` 后 `read_file` 亲眼核对（覆盖全部章节开场帧 + 全部静态图卡 + 抽检正文卡，确认零空壳时间戳卡、零裸域名报头、统一开场卡生效、零拍平纯数字表格墙）；
   - **② `script.json` vs `manifest.json` 逐行 Diff**：排查引擎擅自篡改 `shot_type`、跨 `evidence_item_id` 吸并或低重合图文错位；
   - **③ `timeline.json` 物理时间轴实测**：逐一打印全部章间停顿毫秒数，确认实测值 `≥ tts_chapter_pause_ms`，且画面切点不抢跑截断上一句尾音。
4. **审计盲区三件套齐修**：每当人工或抽帧抓出一条 `visual_audit` 漏放的真实废片，修复必须齐备：**修引擎根因 + 补 `visual_audit` 硬拦截规则 + 补防回归单测**。
5. **复渲保护已定稿资产**：为验收修复而复跑 `produce --stage all --reuse-script --skip-tts` 时，若该期已有自定义/已定稿封面，**必须去掉 `--cover`**（`produce_cmd.py` 只要收到 `--cover` 就会无条件覆写 `cover_<stem>.png` 与 `_4x3.png`）。

### Step 6：独立复核与交付留痕（Audit & Handoff）
- 全量 `pytest -q` 通过后，先由独立只读 **`code-reviewer`** 子智能体审阅 `git diff main`；高风险改动同步生成 `.venv\Scripts\python.exe -m citeline handoff audit --base main --head HEAD --out <path>`。
- 并行 `/swarm` 或子智能体只负责分片执行与交叉核查；合并结果与成片交付前，必须由主协调者亲自执行上述端到端物理验收并担责。
- 未经用户明确授权，严禁 `git push` 或提 PR。

## 3. 常用验证命令（Windows PowerShell 5.1）
```powershell
# 全量单测（含 tests/test_architecture_guards.py 架构守护）
.venv\Scripts\python.exe -m pytest -q

# 代码改造验收单
.venv\Scripts\python.exe -m citeline handoff audit --base main --head HEAD --out <path>

# 环境变量与 GPU 环境体检
.venv\Scripts\python.exe -m citeline doctor
```
