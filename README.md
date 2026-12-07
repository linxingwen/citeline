<div align="center">

# Citeline

**Cite（引文溯源） + Timeline（时间线）**  
面向时事简报与周末深度专题的开源**证据优先（Evidence-First）**信息采集、事实核查与视频生产流水线

[![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](https://www.python.org/)
[![Tests](https://img.shields.io/badge/Tests-84%20Passed-2ea44f?style=flat-square)](tests/)
[![Dual Track](https://img.shields.io/badge/Show%20Tracks-reference%20%7C%20deep__dive-c8102e?style=flat-square)](#双栏目分轨架构)
[![FactGate](https://img.shields.io/badge/FactGate-Verbatim%20Grounded-1f2937?style=flat-square)](#核心工程护栏)

</div>

---

**Citeline** 致力于把「每一句话都有一手出处、每一个数字都可回溯核验」做成可复现的代码门禁：
- **双栏目分轨**：同一套代码底座，同时驱动快节奏多条简报（`reference`，对标《参考信息》）与 10–15 分钟结构化周末深度专题（`deep_dive`，对标《睡前消息》）。
- **逐字溯源硬门禁（FactGate）**：每条事实声明必须精确绑定本地存档 `item_id` 与原文切片 `raw_text[char_start:char_end] == quote`，未通过校验直接拦截。
- **数字零捏造 + 防删稿留档**：图表卡入图数值强制校验出自核验引文；支持 `.mhtml`/`.html` 网页快照与 `yt-dlp` 字幕/音轨 SHA-256 防删留档。
- **隐私与数据严格隔离**：`data/`、`profiles/`、`.env` 全部默认 `.gitignore`，不内置任何账号凭证、Cookie 或反爬破解逻辑。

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
    C1["2x 真网页 DOM 隔离精裁<br/>原位红下划线 + 纵向拼接"]
    C2["报刊级信息图数据卡<br/>柱状/折线/Booktabs 三线表"]
    C3["OmniVoice 增量 TTS<br/>+ NVENC 1080p30 + 4:3/16:9 封面"]
  end

  subgraph S4["04_publish 发布包"]
    D1["1:1 章节时间戳简介<br/>+ 逐条信源审计表"]
  end

  S1 --> S2 --> G --> S3 --> S4
```

---

## 视觉输出样例（报刊级信息图证据卡）

在事实经过段默认展示 **Playwright 2× 视网膜真实网页 DOM 隔离精裁 + 原位红下划线**；在多组宏观数据、跨年趋势或跨区域方案对照段，自动切换为《经济学人》/ 财新风格的印刷级 1320×660 信息图卡片（零 AI SaaS 模板感，右下角统一标注 `信源：机构 · 日期`）：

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
| **定位与节奏** | 周更 2–3 期，4 条跨题材拼盘 / 期，5–7 分钟，240–300 字/分 | 周末 1 期，1 个主议题深挖，10–15 分钟，205–270 字/分 |
| **默认信源模板** | [sources.editorial.example.yaml](config/sources.editorial.example.yaml)（全国均衡 6 层级） | [sources.deep_dive.example.yaml](config/sources.deep_dive.example.yaml)（22 条免登录高稳定源：统计局、财新、南周、联合早报、日经、FT、经济学人、Rest of World、Carbon Brief 等） |
| **聚类与新鲜度窗** | 72 小时聚类 / 14 天时间窗 | 168 小时聚类 / 45 天长周期时间窗 + 深度长文加权 |
| **编辑评分量表** | **8 维快讯量表**（民生影响、制度张力、量化反常、问责、结构信号、宏观产业、事实增量、可核查度） | **7 维深度量表**（因果解释链、跨时空坐标、论点可争议性、结构长期影响、数据延展度、制度摩擦、可核查底线） |
| **Stage 3 提案与深挖** | 自动去重生成 4 条跨题材拼盘 | **Stage 3 跨条合成提案**（3 层强模型冗余） + **历史 / 跨国 / 财政利益链三问自动补采** |
| **视觉主题** | `reference_paper`（米白报刊网格 + 翻报转场音效 + 底部章节条） | `deep_dive_night`（深炭黑报刊底 + 数据图表 / 三线表证据卡） |

---

## 核心工程护栏

1. **逐字溯源门禁（`FactGate`）**：所有 `FactClaim` 必须通过本地存档精确字符切片核验与权威度加权；多引文声明按子句重合度动态绑定最贴合证据。
2. **图表零捏造数字护栏**：`extract_visual_data_cards()` 校验每个入图数值真实存在于绑定声明的引文或陈述中，自动剔除任何 LLM 编造数值。
3. **防删稿双轨留档**：网页端自动存档 `.mhtml`/`.html` 快照（支持离线回退裁图）；视频端接入可插拔 `yt-dlp` 后端（字幕优先跳过视频下载，无字幕自动拉取音轨并记录 **SHA-256** 审计文件，并在 `BiliNote` 离线时自动降级）。
4. **洁净取证与版权熔断**：自动过滤 logo/二维码/商业图库（`视觉中国`/`VCG`/`Getty` 等）；网页 DOM 隔离隐藏广告、侧栏与付费墙尾注。
5. **一键运维自愈**：`citeline up` 自动探测并拉起本机 Docker Desktop、采集容器与 Ollama；`citeline doctor --deep` 一键体检服务、LLM、Playwright、FFmpeg/NVENC 与 `yt-dlp`。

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

# 双轨选品：简报 4 条拼盘 / 深度 Stage 3 跨条提案
python -m citeline shortlist --sources config/sources.editorial.example.yaml --data-dir data/brief_live --track reference --llm-judge
python -m citeline shortlist --sources config/sources.deep_dive.example.yaml --data-dir data/deep_dive_live --track deep_dive --llm-judge --synthesize

# 同步黄金对标库并运行双轨量化评测
python -m citeline sync-benchmark --ref-count 40 --main-count 60
python -m citeline eval-shortlist --benchmark data/benchmark/golden_topics.json --data-dir data/deep_dive_live --track both --llm-judge

# 事实核查（reference 基础 L1-L3 / deep_dive 三问深挖 + 图表规格）
python -m citeline investigate --topic-id demo-01 --title "示例选题" --mode deep_dive --data-dir data/deep_dive_live --brief-out data/demo/brief.json

# 三道闸门生产视频（script 文稿 -> review 静态审片板 -> all 全量渲染 + 封面 + 发布包）
python -m citeline produce --profile deep_dive --stage review --brief data/demo/brief.json --data-dir data/deep_dive_live --out-dir data/demo/video
python -m citeline produce --profile deep_dive --stage all --brief data/demo/brief.json --data-dir data/deep_dive_live --out-dir data/demo/video --cover

# 修改单张证据卡后跳过 TTS 热重渲
python -m citeline rerender --out-dir data/demo/video
```

更多日常操作、环境配置与人工审阅规范请参阅 [docs/USAGE.md](docs/USAGE.md) 与 [AGENTS.md](AGENTS.md)。

---

## 目录结构概览

```text
citeline/
├── config/                    # 全国均衡简报源、22条免登录深度源、关键词池模板
├── docs/                      # 使用指南、设计文档与 README 展示样例图
├── src/citeline/
│   ├── collect/               # RSSHub / RSS / DailyHot / WeWeRSS / BiliNote / yt-dlp 与源验活
│   ├── investigate/           # 双轨选品漏斗、8维/7维/Stage3评分器、黄金基准、三问深挖与 FactGate
│   ├── produce/               # ShowProfile、口播脚本、2x网页精裁、报刊信息图卡、Canvas/NVENC渲染、封面与发布包
│   ├── review/                # 轻量人工审阅 Web UI
│   ├── storage/               # Append-Only 归档与防删 MHTML/HTML 快照存储
│   ├── runtime_deps.py        # Docker Desktop / 采集容器 / Ollama 自动拉起与 yt-dlp 探测
│   └── cli.py                 # 统一 CLI 入口
└── tests/                     # 84 项全离线单元测试
```

---

## 合规与免责声明

1. 本项目仅用于**公开信息整理、学术研究与技术学习**。
2. 采集模块仅提供通用接口与示例配置，使用者须自行遵守目标网站的 `robots.txt` 及相关法律法规。
3. 本项目**不内置任何付费墙绕过、验证码破解或反爬对抗逻辑**。
4. 仓库默认严格屏蔽 `profiles/`、`data/`、`.env`、`*.cookie` 等本地路径，请勿将任何个人凭证或私域数据提交至版本库。
