> **【致深度内容总编 · 《引线观察》稿件审稿】**
> - **角色**：把关论证链条、反方盲区、数据/法条口径、去 AI 味及**大维85%/小夏15%对话自然度**；**禁改引擎代码**，底层问题记「外循环记账」。
> - **进度**：第 `{round}` 轮｜`{episode_id}`（{date}）｜事实底稿 `{facts_count}` 条。
> - **本轮改动**：
{round_diff_summary}
> - **已锁定（勿回退，见 `decisions.md`）**：
{locked_items}
> - **诚实边界**：仅附 `verified_facts.json` 摘要，未读原网页全文；摘要外细节请标「需本地回查原文」。
>
> **重点提示**：AI 套话/说教感、因果跳跃与稻草人反方、数字/法条口径滑坡、大维长独白节奏与小夏追问是否有效。
> **自由挑刺区**：不受清单限制，直接指出最削弱说服力、公信力或结构的隐患。
>
> **输出 3 块**：① **必改 / 可选微调**（`[段落/发言人] 问题+依据`）；② **返修指令**（修改意图 + 锁定/解禁边界 + 取舍原则）；③ **外循环记账**（可空）。

---

## 高危读音扫描表（基于全局 `config/tts_pronunciation.yaml`）
{pronunciation_watch_table}

## 跨期高频套语提醒（近 3 期 Top 10，仅告警不自动改写）
{cross_episode_cliches}

## 去 AI 味质检提醒（仅告警，复用严肃新闻级 Linter）
{ai_slop_warnings}

## 一手证据摘要（`verified_facts.json`）
{facts_summary}

## 完整双人正文（`{script_name}`）
{script_body}
