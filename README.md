<div align="center">

# Citeline

**Cite（引文溯源） + Timeline（时间线）**  
面向时事简报与周末深度专题的开源**证据优先（Evidence-First）**信息采集、事实核查与视频生产流水线

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Tests](https://img.shields.io/badge/Tests-720%2B%20Offline-2ea44f?style=flat-square)](tests/)
[![Architecture](https://img.shields.io/badge/v3.0-editorial__html%20%7C%20Qwen3--TTS%2FASR%20%7C%20API%20Ops-c8102e?style=flat-square)](#全链路流水线架构)
[![FactGate](https://img.shields.io/badge/FactGate%20%2B%20VisualGate-Grounded-1f2937?style=flat-square)](#核心工程护栏)

</div>

---

**Citeline（v3.0）** 致力于把「每一句话都有一手出处、每一个数字都可回溯核验」做成可复现的代码门禁：
- **双栏目分轨 + 长评演播室套件**：同一套代码底座，同时驱动快节奏多条简报（`reference` / 《引线简报》，5–7 条拼盘）与 12–18 分钟双人深度社论（`deep_dive` / `commentary` / 《引线观察》，沈清 × 小夏 85:15 单核主讲 + Focus Mode 原生 `1560×796` 零拉伸大图表）。
- **逐字溯源硬门禁（FactGate）**：每条事实声明必须精确绑定本地存档 `item_id` 与原文切片 `raw_text[char_start:char_end] == quote`，未通过校验直接拦截；同步支持同事件相关性隔离，防止无关独立新闻串进同一简报。
- **离线 `editorial_html` 证据卡 + 报刊级图卡**：彻底弃用不稳定易反爬的实时网页裁切，统一采用离线 `editorial_html` 报刊卡（高对比度原位红下划线 + 洁净原文卡）与印刷级 `1320×660` 柱状/折线/三线表图卡，配合 `.mhtml`/`.html` 防删快照留档。
- **全离线 GPU 语音闭环（`Qwen3-TTS/ASR`）**：通过独立 `CITELINE_GPU_PYTHON` 环境运行离线 Apache-2.0 `Qwen3-TTS-12Hz-1.7B-Base`（支持 `x_vector_only` 长句防截断模式、`top_p` 透传、声纹融合与参数级缓存隔离）、`Qwen3-ASR-0.6B` 逐句拼音审计与 `Qwen3-ForcedAligner-0.6B` 毫秒级字幕精对齐，配合 NVENC 1080p30 渲染与双遍 EBU R128（`-16 LUFS`）响度归一。
- **B 站直连运营闭环（`citeline ops`）**：绕过脆弱的网页封面裁剪弹窗，改为图床接口直传（`/x/vu/web/cover/up`）与提交请求体正则注入（`cover` / `cover43` / `ai_cover=0`），支持 `--mode draft` 实机草稿验收；同步接入创作中心 v2/v3 接口拉取账号总盘、近 30 天趋势、受众地域、留存曲线与官方诊断，自动产出每日运营简报（`daily_brief.md`）并回写 `bvid` 至记忆库。
- **跨期双时态记忆库（`ChannelMemoryStore`）**：统一收口至 `data/memory/channel_memory.db`，自动追踪历史选题三态分类（新事件 / `delta_fact` 增量进展 / 重复冷饭）、观点预测账本与 B 站单稿件数据复盘（含 CTR / 完播率 / 跳出率与同行基准）。
- **四层 AI Agent 工程治理**：由 `AGENTS.md`（全局路由）、`.agents/rules/`（路径条件硬不变量）、`.agents/skills/`（按需加载专业 SOP）与 `tests/test_architecture_guards.py`（静态守护测试）协同约束，兼顾闭卷编辑审校与安全可控的代码迭代。
- **隐私与数据严格隔离**：`data/`、`profiles/`、`.env`、`.venv/` 全部默认 `.gitignore`，源码零本地绝对路径，不内置任何账号凭证或反爬破解逻辑。

---

## 全链路流水线架构

```mermaid
flowchart LR
  subgraph S1["01_collect 采集与留档"]
    A1["22+ 免登录 RSS / RSSHub"]
    A2["yt-dlp 字幕/音轨 + SHA-256"]
    A3["MHTML / HTML 防删快照"]
  end

  subgraph S2["02_investigate 双轨选品与深挖"]
    B1["Stage 1/2/3 三阶段选题漏斗<br/>8维简报 / 7维深度 / 跨条提案"]
    B2["L1-L3 调查 + 深度三问补采<br/>历史 · 跨国 · 财政利益链"]
    B3["FactGate 逐字偏移硬校验<br/>+ 零捏造图表规格提取"]
  end

  G(("人工审阅闸门<br/>script / review"))

  subgraph S3["03_produce 渲染与封面"]
    C1["离线 editorial_html 报刊卡<br/>克制标红 + 洁净原文卡 + 整句原子切镜"]
    C2["报刊级信息图数据卡<br/>柱状/折线/Booktabs 三线表"]
    C3["Qwen3-TTS-1.7B + Qwen3-ASR/ForcedAligner<br/>+ NVENC 1080p30 + EBU R128 响度归一"]
  end

  subgraph S4["04_publish 发布包与记忆回流"]
    D1["7区块一键发布包 + 信源审计表<br/>+ ChannelMemoryStore / B站数据复盘"]
  end

  S1 --> S2 --> G --> S3 --> S4
```

---

## 视觉输出样例（报刊级信息图证据卡）

在事实经过段默认展示 **离线 `editorial_html` 报刊证据卡 + 原位红下划线**；在多组宏观数据、跨年趋势或跨区域方案对照段，自动切换为《经济学人》/ 财新风格的印刷级 1320×660 信息图卡片（零 AI SaaS 模板感，右下角统一标注 `信源：机构 · 日期`）：

<table>
  <tr>
    <td width="50%">
      <img src="docs/assets/card_bar_night.png" alt="Deep Dive 炭黑报刊柱状图" />
      <p align="center"><sub><code>deep_dive_night</code> 炭黑报刊柱状图（等宽数字 · 零基准线）</sub></p>
    </td>
    <td width="50%">
      <img src="docs/assets/card_table_night.png" alt="Deep Dive Booktabs 印刷三线对照表" />
      <p align="center"><sub><code>deep_dive_night</code> Booktabs 印刷三线对照表</sub></p>
    </td>
  </tr>
  <tr>
    <td colspan="2" align="center">
      <img src="docs/assets/card_bar_paper.png" alt="Reference 米白报刊纸柱状图" width="76%" />
      <p align="center"><sub><code>reference_paper</code> 米白印刷纸主题（<code>ShowProfile.palette</code> 动态驱动）</sub></p>
    </td>
  </tr>
</table>

---

## 双栏目分轨架构

| 维度 | `reference`（快讯简报轨） | `deep_dive`（周末深度轨） |
|---|---|---|
| **定位与节奏** | 周更 2–3 期，**5–7 条（默认 6 条）**跨题材拼盘 / 期，6–10 分钟，240–300 字/分 | 周末 1 期，1 个主议题深挖，10–15 分钟，205–270 字/分 |
| **默认信源模板** | [sources.editorial.example.yaml](config/sources.editorial.example.yaml)（全国均衡 6 层级 + 国际科技） | [sources.deep_dive.example.yaml](config/sources.deep_dive.example.yaml)（22 条免登录高稳定源：统计局、财新、南周、联合早报、日经、FT、经济学人、Rest of World、Carbon Brief 等） |
| **聚类与新鲜度窗** | 72 小时聚类 / 14 天时间窗 + 跨期双时态记忆（`ChannelMemoryStore`） | 168 小时聚类 / 45 天长周期时间窗 + 深度长文加权 |
| **编辑评分量表** | **8 维快讯量表** + 《参考信息》50 期黄金选品基准 | **7 维深度量表**（因果解释链、跨时空坐标、论点可争议性、结构长期影响、数据延展度、制度摩擦、可核查底线） |
| **Stage 3 提案与深挖** | 自动去重生成 5–7 条跨题材拼盘 + Studio 四目录选品台（备选/精选/候选/已播） | **Stage 3 跨条合成提案**（3 层强模型冗余） + **历史 / 跨国 / 财政利益链三问自动补采** |
| **视觉主题** | `reference_paper`（米白报刊网格 + 翻报转场音效 + 底部章节条） | `deep_dive_night`（深炭黑报刊底 + 数据图表 / 三线表证据卡） |

---

## 核心工程护栏

1. **逐字溯源门禁（`FactGate`）与同事件隔离**：所有 `FactClaim` 必须通过本地存档精确字符切片核验与权威度加权；召回关联报道时校验标题核心实体重合度，防止无关独立新闻串进同一简报。
2. **克制标红与整句视觉原子性**：每条新闻精选 2–3 处核心数据/结论句做原位红下划线卡，其余过渡与背景句自动回退无红线洁净原文卡（`clean_*`）或实景照；同一完整自然句（`tts_group`）锁定单一画面，消除半句闪切与声画错位。
3. **Qwen3-ForcedAligner 毫秒级精对齐 + 严格单行广电字幕**：渲染前基于 `Qwen3-ForcedAligner-0.6B`（支持 Faster-Whisper 回退）自动校准字级时间戳、检测句内不当断拍，并施加 `120ms` 提前量；《引线简报》与《引线观察》统一采用严格单行自适应缩放字幕、原子实体防断词与 `< 0.18s` 微间隙防闪烁桥接。
4. **双门禁零捏造（`fact_gate` + `visual_gate`）**：`fact_gate.py` 强制校验文章级直达 URL、数据口径与算术一致性（配合 `url_resolver.py` 批量还原搜索跳转链接）；`visual_gate.py` 强制校验画面裁切、屏占比与 WCAG 对比度（≥ 7.0:1）；自动过滤商业图库、侧栏与付费墙尾注。
5. **防删稿双轨留档与一键运维自愈**：支持 `.mhtml`/`.html` 网页快照与 `yt-dlp` 字幕/音轨 SHA-256 留档；`citeline up` 与 `citeline doctor --deep` 一键拉起并体检全链路依赖。

---

## 快速开始

```powershell
# 1. 在项目专属虚拟环境中安装依赖（请勿污染全局 base 环境）
pip install -e ".[dev]"

# 2. 复制环境变量模板并按需配置本地 Ollama / 独立强模型 / TTS 路径
cp .env.example .env

# 3. 运行全量离线单元测试（纯 Mock，无需网络与 LLM Key）
python -m pytest -q

# 4. 一键拉起本地采集容器（Docker Desktop + RSSHub/DailyHot）与 Ollama
python -m citeline up

# 5. 全链路环境体检
python -m citeline doctor --deep
```

### 常用命令行工作流

```powershell
# 信源在线验活
python -m citeline probe-sources --sources config/sources.deep_dive.example.yaml

# 双轨选品：简报 5–7 条拼盘 / 深度 Stage 3 跨条提案
python -m citeline shortlist --sources config/sources.editorial.example.yaml --data-dir data/brief_live --track reference --llm-judge
python -m citeline shortlist --sources config/sources.deep_dive.example.yaml --data-dir data/deep_dive_live --track deep_dive --llm-judge --synthesize

# 启动 Citeline Studio 本地 Web 工作台（选品四目录 / 单条重核与库外补证 / 审稿审图 / 出片）
python -m citeline studio --port 8766

# 同步黄金对标库并运行双轨量化评测
python -m citeline sync-benchmark --show reference --reference-episodes 50
python -m citeline eval-shortlist --benchmark data/benchmark/golden_topics.json --data-dir data/deep_dive_live --track both --llm-judge

# 事实核查（reference 基础 L1-L3 / deep_dive 三问深挖 + 图表规格）
python -m citeline investigate --topic-id demo-01 --title "示例选题" --mode deep_dive --data-dir data/deep_dive_live --brief-out data/demo/brief.json

# 四道闸门生产视频（script 文稿 -> review 静态审片板 -> audio 音频预检 -> all 全量渲染 + 对齐 + 封面 + 发布包）
python -m citeline produce --profile reference --stage review --reuse-script --brief data/demo/brief.json --data-dir data/brief_live --out-dir data/demo/video
python -m citeline produce --profile reference --stage all --reuse-script --brief data/demo/brief.json --data-dir data/brief_live --out-dir data/demo/video --cover

# 修改单张证据卡后跳过 TTS 热重渲
python -m citeline rerender --out-dir data/demo/video

# 频道双时态记忆库与 B 站数据复盘（含总盘、30天趋势、留存曲线与官方诊断）
python -m citeline memory stats
python -m citeline ops analytics --platform bilibili
python -m citeline ops analytics --bvid <BV号>
python -m citeline ops publish --out-dir data/demo/video --episode-id demo --title "示例标题" --category 资讯 --tags "引线简报" --mode draft

# 长评社论套件（《引线观察》：URL 溯源还原 / 双人配音与响度归一化 / 单行字幕修复 / 视觉门禁 / 双安全区封面 / Focus Mode 渲染）
python -m citeline commentary resolve-urls --input data/commentary/demo/verified_facts.json --out data/commentary/demo/verified_facts.json
python -m citeline commentary audio --script data/commentary/demo/script_final.md --out-dir data/commentary/demo/audio
python -m citeline commentary fix-subtitles --manifest data/commentary/demo/audio/vo_manifest.json --out data/commentary/demo/audio/vo_manifest_v3.json
python -m citeline commentary visual-gate --cards-dir data/commentary/demo/cards --charts-dir data/commentary/demo/charts
python -m citeline commentary cover --export-banana-prompt --topic "示例选题" --visual-metaphor "对应新闻场景空镜"
python -m citeline commentary cover --headline "主标题八字内" --sub-headline "副标题补充冲突" --bg-image data/commentary/demo/bg.png --out data/commentary/demo/cover_16x9.png
python -m citeline commentary render --episode-dir data/commentary/demo --out data/commentary/demo/out.mp4
```

更多日常操作、环境配置与人工审阅规范请参阅 [docs/USAGE.md](docs/USAGE.md) 与 [AGENTS.md](AGENTS.md)。

---

## 目录结构概览

```text
citeline/
├── .agents/                   # 路径条件规则（rules/）与按需加载 SOP（skills/：简报/观察/研发/B站运营）
├── config/                    # 全国均衡简报源、22条免登录深度源、关键词池模板
├── docs/                      # 使用指南、设计文档与 README 展示样例图
├── src/citeline/
│   ├── audio/                 # 统一语音后端调度（Qwen3-TTS-1.7B-Base / Qwen3-ASR-0.6B / ForcedAligner-0.6B）
│   ├── cli/                   # 模块化 CLI 子命令（collect / produce / commentary / memory / ops / studio）
│   ├── collect/               # RSSHub / RSS / DailyHot / WeWeRSS / BiliNote / yt-dlp 与源验活
│   ├── commentary/            # 长评社论套件（双人配音响度归一、严格单行字幕、visual_gate、双安全区封面、Focus Mode 渲染）
│   ├── investigate/           # 双轨选品漏斗、8维/7维评分器、黄金基准、三问深挖与 FactGate
│   ├── memory/                # ChannelMemoryStore 双时态跨期记忆、预测账本与 B 站数据复盘
│   ├── ops/                   # B 站创作者中心直连运维（API 双封面直传、v2/v3 留存与官方诊断、幂等防重发）
│   ├── produce/               # ShowProfile、口播脚本、离线 editorial_html 证据卡、报刊信息图卡、字幕精对齐、NVENC 渲染、封面与发布包
│   ├── research/              # 全栈实证工具箱、fact_gate 确定性硬锁与 url_resolver 重定向直达还原
│   ├── studio/                # Citeline Studio 本地 Web 工作台（选品、补证、文稿评测、热重渲）
│   ├── storage/               # Append-Only 归档与防删 MHTML/HTML 快照存储
│   └── runtime_deps.py        # Docker Desktop / 采集容器 / Ollama 自动拉起与 yt-dlp 探测
└── tests/                     # 720+ 项全离线单元测试（含架构守护测试）
```

---

## 合规与免责声明

1. 本项目仅用于**公开信息整理、学术研究与技术学习**。
2. 采集模块仅提供通用接口与示例配置，使用者须自行遵守目标网站的 `robots.txt` 及相关法律法规。
3. 本项目**不内置任何付费墙绕过、验证码破解或反爬对抗逻辑**。
4. 仓库默认严格屏蔽 `profiles/`、`data/`、`.env`、`*.cookie` 等本地路径，请勿将任何个人凭证或私域数据提交至版本库。
