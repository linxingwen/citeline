# Citeline 日常使用手册与人工审核守则

> **⚠️ 历史文档提醒（已由新版宪法与 SOP 替代）**：本文保留早期 `0.1.0` / Ollama 说明供参考，当前生产流程与环境配置请以 `docs/yinxian_brief_charter.md`、`AGENTS.md` 及 `.agents/skills/reference-video-production/SKILL.md` 为准。

> 适用版本：`citeline 0.1.0`（覆盖 `01_collect` 采集 ──▶ `02_investigate` 深度核查 ──▶ `citeline review` 15 分钟人工审核台）

---

## 一、 每日开机启动清单（30 秒就绪）

### 1. 启动本地支撑服务（按需开启）
- **本地大模型（Ollama）**：确保后台已运行 `ollama serve`（默认监听 `127.0.0.1:11434`，推荐模型 `qwen2.5:7b`）。
- **采集容器（可选，若需热榜 / 公众号 / 政务长尾）**：打开 Docker Desktop 后在项目根目录执行：
  ```powershell
  docker compose -f docker-compose.example.yml up -d
  ```
- **短视频转写（可选，若需抖音/B站逐字稿）**：启动本地 `BiliNote` 后端（默认监听 `127.0.0.1:8483`）。

### 2. 一键环境自检
```powershell
python -m citeline doctor
```
确认 `env_file_exists: true`、`llm_configured: true`，以及你需要用到的本地服务显示 `reachable: true`。

---

## 二、 日常两步走工作流（推荐）

### 第一步：一键采集 + 漏斗选品 + 自动生成待审简报
```powershell
# 完整日常跑批（采集 -> 共振选品 Top 2 -> 自动 L1-L3 调查并过 FactGate）
python -m citeline run --sources config/sources.multi.local.yaml --top-k 2 --web-supplement
```
- **若只基于已有 `./data/` 存档重新跑选品与调查**（不重新抓取）：
  ```powershell
  python -m citeline run --top-k 2 --web-supplement
  ```
- 生成的待审简报默认保存在 `./data/briefs/topic-01.brief.json`、`topic-02.brief.json` 及对应 `.review.md`。

### 第二步：打开 15 分钟人工审核台
```powershell
# 自动扫描 ./data/briefs/ 下全部待审简报并打开浏览器
python -m citeline review
```
- 如需单独审阅某一份特定简报（例如紫云县专题）：
  ```powershell
  python -m citeline review --data-dir data/ziyun_live --brief data/ziyun_live/brief.json
  ```

---

## 三、 针对单一专题的精准调查命令

当你手动往某个独立目录（如 `data/my_case`）放入几篇定向网页/文稿，只想针对特定关键词做深度核查时：

```powershell
python -m citeline investigate `
  --data-dir data/my_case `
  --topic-id my-case-2026 `
  --title "某某事件事实核查" `
  --keyword "核心关键词" `
  --max-items 5 `
  --web-supplement `
  --brief-out data/my_case/brief.json `
  --markdown-out data/my_case/review.md
```

---

## 四、 15 分钟人工审核铁律（绝对不能省的把关动作）

`FactGate` 只能保证**“每句话都能在原文里逐字找到出处”**，但以下 4 件事必须由人在审核台里亲自拍板：

1. **逐条点开对照右边黄标高亮（防断章取义）**
   - 点击左侧每一条陈述，看右侧高亮句的前后两段上下文，确认原文是不是在讲同一个前提、有没有“前文说如果、后文被当成既定事实”的误读。
2. **核查 `L1 / L2 / L3` 归类与口播文字**
   - 在左侧文本框直接把“法条味太重”或“分类偏了”的表述改顺畅；**系统会锁定原始引文下标不被篡改**，并在点击保存时重新跑一遍 `FactGate`。
3. **果断剔除水话、重复和存疑条目**
   - 取消勾选重复陈述、情绪化网帖或权重过低（`individual: 0.3`）却无官方佐证的单方说法。
4. **看一眼左下角“待补充核查缺口”**
   - 若提示缺少 `L2` 规则或 `L3` 公开数据，说明当前池子里还没有法规/预决算/监管通报原文；此时应先补充权威公开信源重跑，**不要强行出稿**。

确认无误后点击右上角 **「保存为 Approved」**，系统会输出最终定稿文件：
- `*.approved.json`（供后续阶段消费的锁定数据包）
- `*.approved.md`（最终定稿审阅文档）

---

## 五、 本地模型 vs 云端模型切换技巧

- **日常 80% 轻量核查（零费用）**：在 `.env` 中保持本地 Ollama `qwen2.5:7b`（`--max-items 3~5` 速度最稳）。
- **重点复杂大选题（需同时对比 10 篇以上超长文本 / 复杂政策推演）**：临时修改 `.env` 中的 `CITELINE_LLM_BASE_URL`、`CITELINE_LLM_API_KEY`、`CITELINE_LLM_MODEL` 为云端强模型即可无缝热切换，跑完再切回本地。

---

## 六、 开源仓库安全红线

- **个人配置与数据绝不入库**：`.env`、`data/`、`profiles/`、`*.cookie`、`config/*.local.yaml` 均已被 `.gitignore` 屏蔽。
- 分享或提交代码前，养成习惯跑一次 `git status` 和 `python -m pytest -q` 确认工作区干净、测试全绿。
