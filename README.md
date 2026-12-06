# Citeline

> **Cite（引线/引文） + Timeline（时间线）** —— 自动化信息采集、深度事实核查与逐字溯源的开源工作流。

Citeline 致力于构建一套**“每句话有所依据”**的互联网记忆合订本生产工具：
- **只做基于事实的客观描述**：记录完整演变过程与原始凭证，不站队、不输出情绪、不编造未核实信息。
- **逐字溯源硬约束**：每条输出陈述必须绑定本地存档 `item_id` 与原文精确片段（`raw_text[char_start:char_end] == quote`），校验失败由代码门禁直接拦截。
- **配置与数据隔离**：所有账号凭证、Cookie、本地抓取档案与个人订阅源均通过 `.gitignore` 严格隔离，开箱支持替换自己的信源与模型接口。

---

## 整体流水线架构

```text
[01_collect 收集存档] ──▶ [02_investigate 深度调查与硬校验] ──▶ (⏸️ 人工审阅) ──▶ [03_produce 视频生成] ──▶ [04_archive 地图档案]
```

当前仓库已贯通 **`01_collect` → `02_investigate` → `review` → `03_produce`** 全链路：

1. **`01_collect`（信息获取层）**
   - 全局二维坐标系：
     - 横轴 `channel`：`gov` | `news_app` | `wechat` | `weibo` | `short_video`
     - 纵轴 `actor_level`：`central_gov` | `local_gov` | `central_media` | `local_media` | `commercial_media` | `individual`
   - 分层采集适配器接口：热榜基线（DailyHotApi）、微信公众号（wewe-rss）、公开政务与长尾（RSSHub）、私域定向巡检（Playwright）、短视频逐字稿转写（BiliNote / ASR Adapter）。
   - 单源容错隔离：单个信源 502 或超时只记录告警，不阻塞其余渠道入库。
   - 统一落盘结构 `UnifiedItem`，采用只增不改（Append-Only）存储策略防删档。

2. **`02_investigate`（深度调查与硬校验层）**
   - **选品漏斗**：零成本规则初筛 ──▶ 跨平台/跨层级共振检测 ──▶ 选题潜力评分接口。
   - **L1–L3 深度标尺**：L1 事实时间轴（自动去重与升序整理） ──▶ L2 显性规则对照 ──▶ L3 公开结构数据关联（不猜主观动机，不碰非公开信息）。
   - **确定性硬校验门禁（FactGate）**：代码级校验每条输出陈述与本地存档原文的逐字匹配及信源域名权威度权重。

3. **`03_produce`（多栏目可扩展视频合成层）**
   - **可扩展 `ShowProfile` 体裁模板**：内置 `reference`（类《参考信息》多条轻重串联，260–290 字/分）与 `deep_dive`（类《睡前消息》单题深度拆解，含 `core_question` 设问与 `stance_shifts` 立场漂移，220–260 字/分），并支持自定义 YAML 扩展新栏目。
   - **口播稿、零幻觉润色与语速质检**：按时间线生成双轨合并长句 `vo_lines.txt`（支持 `--polish-llm` 口语化润色 + 零幻觉校验 + 自动 WPM 语速审计）。
   - **真实网页与视频页实况截图**：Playwright（`msedge`）自动定位高亮完整 `quote`（含 B 站视频与 UP 主主页，自动清理登录/静音浮层）。
   - **确定性 1080p30 合成与自动封面**：暖米色网格底纹 + 静止证据卡 + 1:1 对齐章节进度条 + 可选 `--host-avatar` 徽章与 `--cover` 自动生成 16:9 封面。

---

## 快速开始（开发与测试）

```bash
# 1. 安装开发依赖（含 Playwright 浏览器内核需系统已装 Edge 或执行 playwright install）
pip install -e ".[dev]"

# 2. 复制示例配置并按需填写本地 LLM / TTS 环境变量
cp .env.example .env

# 3. 运行全量单元测试（纯 Mock，无需网络与 LLM Key）
pytest

# 4. 可选：一键启动本地采集服务（DailyHotApi / RSSHub / wewe-rss）
docker compose -f docker-compose.example.yml up -d

# 5. 自检 .env、LLM 配置与本地服务连通性
citeline doctor
```

### 常用命令行工作流

```bash
# 采集与选题漏斗
citeline collect --sources config/sources.example.yaml --data-dir data/my_topic
citeline funnel --data-dir data/my_topic

# 事实调查与人工审核台
citeline investigate --topic-id demo-01 --title "示例选题" --data-dir data/my_topic --brief-out data/my_topic/brief.json
citeline review --data-dir data/my_topic --brief data/my_topic/brief.json --port 8765

# 单题深度拆解（类《睡前消息》） / 多选题轻重串联 + 自动封面（类《参考信息》）
citeline produce --profile deep_dive --brief data/my_topic/brief.json --data-dir data/my_topic --cover
citeline produce --profile reference --brief data/topic_a/brief.json --brief-data-dir data/topic_a --brief data/topic_b/brief.json --brief-data-dir data/topic_b --out-dir data/episode_01 --cover --host-avatar path/to/avatar.png
```

详细日常操作与人工审核规范请参阅 [docs/USAGE.md](docs/USAGE.md)。

---

## 合规与免责声明

1. 本项目仅用于**公开信息整理、学术研究与技术学习**。
2. 采集模块仅提供通用接口与示例配置，使用者须自行遵守目标网站的 `robots.txt` 及相关法律法规。
3. 本项目**不内置任何付费墙绕过、验证码破解或反爬对抗逻辑**。
4. 仓库默认严格屏蔽 `profiles/`、`data/`、`.env`、`*.cookie` 等本地路径，请勿将任何个人凭证或私域数据提交至版本库。
