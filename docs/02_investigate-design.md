# `02_investigate` 深度调查与硬校验设计文档

## 1. 设计目标

`02_investigate` 位于 `01_collect`（只增不改存档）与人工审阅节点之间，承担三项职责：
1. **选品漏斗**：从广度信源中筛选具备公共价值与事实核查空间的事件。
2. **L1–L3 深度控制**：避免“浅层搬运”，也避免越界进入非公开暗访（L5）。
3. **确定性硬校验（FactGate）**：代码级拦截任何无法逐字回溯到 `ArchiveStore` 原文的陈述。

---

## 2. 选品漏斗（`citeline.investigate.funnel`）

1. **零成本规则初筛（`prefilter_items`）**：过滤空文本、过短文本与预设娱乐/广告噪音词。
2. **跨平台/跨层级共振检测（`detect_resonance`）**：
   - 在固定时间窗口（默认 72 小时）内，统计同一关键词/事件在多少个不同 `Channel` 与不同 `ActorLevel` 中同时出现。
   - 即使事件未进入平台热搜榜，只要出现跨渠道（如地方问政 + 短视频现场 + 微信公众号）共振，共振分值即显著抬升。
3. **选题潜力打分（`TopicScorer`）**：
   - 默认提供零网络、可单测的 `RuleBasedTopicScorer`，向 `gov` 渠道与 `central_gov` / `local_gov` 层级倾斜。
   - 后续可接入 LLM Adapter，按“社会民生 / 公共治理 / 契约公平 / 消费防骗 / 事实辟谣”五类偏好重排。

---

## 3. L1–L3 调查深度标尺（以“紫云县部属师范生引才争议”为基准样本）

| 深度层级 | 核心内容 | 验证基准示例 |
|---|---|---|
| **L1 事实时间轴** | 事件六要素 + 立场/理由演变（“开头说西、后来变东”） | 2023 年招考公告承诺待遇 vs 后续执行口径变更时间节点 |
| **L2 显性规则对照** | 官方原始公告、国家法律法规、行业国标 | 《事业单位人事管理条例》、部属公费师范生履约管理规定 |
| **L3 公开结构数据** | 地方预决算报告、部门权责、企业工商/监管通报 | 地方财政自给率、教育专项预算公开增减变化 |

**停止条件**：满足“事实闭环 + 至少 1 个解释底层逻辑的一手公开数据或规则冲突 + 不猜主观动机”，即停止深挖，进入人工审阅。

---

## 4. 确定性硬校验门禁（`citeline.investigate.factgate`）

1. **逐字匹配铁律**：
   - 每条 `FactClaim` 必须携带至少 1 个 `CitationSpan(item_id, char_start, char_end, quote)`。
   - `FactGate.verify_citation` 直接从 `ArchiveStore` 加载 `UnifiedItem`，验证 `item.raw_text[char_start:char_end] == quote`。
   - 若 `item_id` 不存在、偏移越界或存在任意字符差异，立即判定失败并拦截。
2. **信源域名权威度加权（`score_source_authority`）**：
   - `.gov.cn` 域名权重 `1.0`；`central_gov` `0.95`；`local_gov` `0.90`；`central_media` `0.80`；`local_media` `0.70`；`commercial_media` `0.55`；`individual` `0.30`。
   - **硬规则**：`L2_rules` 与 `L3_public_data` 级别的陈述不可仅由 `individual`（权重 `< 0.50`）信源支撑，必须绑定官方或权威媒体原文。
