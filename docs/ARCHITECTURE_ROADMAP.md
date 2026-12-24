# Citeline 4 阶段架构演进路线图

> **基线快照**：`main @ 244178e`（`src/citeline/` 共 75 个 `.py` 文件、35,961 行；全量离线回归 `279 passed`）。  
> **演进状态**：**4 阶段架构演进全部完成**（收官于 `main @ 0178b38`，全量离线回归 `280 passed`，`src/citeline/` 净瘦身至 35,737 行）。

## 进度总览

- [x] **Phase 1（`maint/p1-asr-audit-cleanup`）**：音频 ASR 落盘闭环 + 废弃依赖清理（已合入 `main @ db217fc`，原提交 `629e5a7`）
- [x] **Phase 2（`maint/p2-shared-utils`）**：双节目无状态公共工具抽取至 `src/citeline/shared/`（已合入 `main @ fa80f9d`，原提交 `6393b1e`）
- [x] **Phase 3（`maint/p3-modularize-cli-tts`）**：拆分 `cli.py` 与 TTS 模块 + 固化 `studio/` 选品契约（已合入 `main @ 411dd01`，原提交 `7a4facc` / `e0a84f8` / `4ba58b4`）
- [x] **Phase 4（`maint/p4-retire-legacy`）**：分三笔原子提交下线 `continuity.py`、冻结的 `live_web` 分支与 `investigate/llm.py`（已合入 `main @ 0178b38`，原提交 `e9bd3a1` / `8c3c4ed` / `4c8c2df`）

---

## 通用门禁与工程红线（每阶段强制适用）

1. **独立维护分支**：严格基于最新 `main` 切出对应 `maint/p*` 分支，禁止直接在 `main` 做代码重构。
2. **只读样本零触碰**：严禁修改、覆盖或写入只读验效样本与基线成片：
   - `data/studio_episodes/yinxian7/`
   - `data/studio_episodes/yinxian8/`
   - `data/commentary/ep01_consumption_tax/`
   - `data/commentary/harbin_sick_pig/`
3. **全量测试零放宽**：每阶段必须补齐离线回归单测，执行 `.venv\Scripts\python.exe -m pytest -q` 全量通过；**严禁为过测删除或放宽既有断言与门禁**。
4. **零 TODO 验收单**：合并前必须运行 `citeline handoff audit --base main --head HEAD --out <path>` 生成全部节段填实、零 `TODO` 的 `04_code_audit.md`，待技术监理终审放行后再以 `--no-ff` 合入 `main`。
5. **开源卫生**：`data/`、`profiles/`、`local_archive/`、`.env`、`.venv/` 严禁提交入库。

---

## 分阶段演进计划

### Phase 1（`maint/p1-asr-audit-cleanup`）：音频 ASR 落盘闭环 + 废弃依赖清理
- **目标**：打通听觉自动质检闭环（把人工全片盲听压缩为抽听标红句），并清理过时包配置与废弃 LLM 依赖。
- **交付项**：
  1. 补齐 `src/citeline/produce/scriptwriter.py` 拼音 ASR 对账结果落盘写入 `audio_audit.json`，与 `src/citeline/produce/handoff.py` 已有前向兼容字段对接，实现 `02_video_review.md` B 栏高危读音自动上表；
  2. 清理 `pyproject.toml` 中过时的 `citeline.review` 与 `openai` 声明；
  3. 核查 `src/citeline/investigate/llm.py` 全仓活跃引用与单测依赖，确认无活跃引用后下线（若存在活跃/测试强依赖则列出精确清单由监理拍板）。
- **本阶段红线**：**不拆大文件、不放宽既有断言**。

### Phase 2（`maint/p2-shared-utils`）：双节目无状态公共工具抽取
- **目标**：消除《引线简报》与《引线观察》在无状态基础工具上的平行重复维护。
- **交付项**：仅抽取无状态公共工具至 `src/citeline/shared/`：
  1. `publish_ready.md` 7 区块渲染器与标签/信源清洗；
  2. `handoff` 文本 Diff 与模板渲染引擎；
  3. 多音词典加载与 EBU R128 双遍响度参数拼装。
- **本阶段红线**：**严禁合并 `produce/renderer.py`、`commentary/renderer.py` 与双线 `cover.py`**（保持两档节目视觉与排版独立演进）。

### Phase 3（`maint/p3-modularize-cli-tts`）：`cli.py` 与 TTS 模块化 + `studio/` 契约固化
- **目标**：拆解核心巨石文件，降低单文件改动爆炸半径，打通网页选品到对话写稿的标准契约。
- **交付项**：
  1. 将 `src/citeline/cli.py` 按子命令拆分为 `src/citeline/cli/` 子包；
  2. 从 `src/citeline/produce/scriptwriter.py` 剥离独立 TTS 合成与缓存模块（原路径保留 re-export 兼容既有单测）；
  3. 为 `src/citeline/studio/` 固化轻量选品导出 JSON 契约（按需拆分前端模板）。
- **本阶段红线**：**所有 `citeline` CLI 命令与现有单测 100% 兼容**。

### Phase 4（`maint/p4-retire-legacy`，已完成）：历史兼容壳与废弃分支退场
- **目标**：彻底清偿历史技术债，削减约 1,900 行陈旧/废弃代码（含 `src/citeline/investigate/llm.py` 剩余 7 处调用方及测试迁走退场）。
- **交付项（已按原子提交合入 `main`）**：
  1. **Commit 1**：将 `src/citeline/investigate/continuity.py` 全部调用方迁移至 `src/citeline/memory/` 并下线 `continuity.py`（同步按监理批复将 `investigate/llm.py` 剩余 7 处调用方及单测一并迁走退场）；
  2. **Commit 2**：审计并移除 `src/citeline/produce/evidence_shot.py` 内已废弃的 `live_web` 分支及对应废弃单测（现已移除）。
- **本阶段红线**：两笔原子提交各自独立通过全量 `pytest -q`，不得混包。
