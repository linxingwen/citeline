# Citeline 脱离 Agent 独立出片与网页版 AI 协同实战手册

> **适用场景**：当 Antigravity 等本地 Agent 的额度/Token 不足时，你可以按照本手册，由 **「你（操作与判断） + Citeline Studio 网页工作台（或 CLI） + 网页版 AI（强推理参谋与排障）」** 三方配合，0 云端 Agent Token 独立完成一期视频的选题、核查、出片与发布。
>
> **最省心入口（推荐）**：直接运行 `python -m citeline studio`（或双击本机桌面快捷启动脚本），在浏览器打开 `http://127.0.0.1:8766` 即可在同一个网页内完成 95%+ 流程（含模型档位热切换、在线改稿、拖拽换证据卡、页内播片、一键复制 B 站简介与一键复制报错给网页 AI）。下文同时保留完整 CLI 命令作为底层参考。

---

## 一、3 分钟看懂整个项目是怎么转起来的

你可以把 Citeline 想象成一条 **4 站式新闻制片流水线**，你平时敲的命令只是在按按钮推动下一站：

1. **第 1 站：采集与归档（`01_collect`）**
   - 通过本地 Docker 里的 RSSHub / DailyHot 和直连 RSS，把全网新闻抓回来，原封不动存进 `data/<目录>/items/`，顺手存一份网页防删快照。
2. **第 2 站：选品与核查（`02_investigate`）**
   - **选品（`shortlist`）**：先用规则滤掉例行会议和灌水新闻，再调用你电脑本地的 **Qwen4-35B** 给每条新闻打分、排优先级，输出一份人类可直接阅读的 `shortlist.md`。
   - **核查（`investigate`）**：你敲定选题后，程序把相关原文喂给本地 **Qwen4-35B**，整理成带精确原文出处的 `brief.json`（包含 L1 时间线、L2 规则、L3 数据；深度模式还会自动追问历史/对比/利益机制并生成图表规格），最后经过 `FactGate` 逐字核验，防止模型瞎编。
3. **第 3 站：三道闸门出片（`03_produce`）**
   - **闸门 1（`--stage script`）**：只生成口播文稿 `vo_lines.txt`（几秒钟，方便你先看稿、改稿）。
   - **闸门 2（`--stage review`）**：自动用无头浏览器给真实新闻网页划线精裁截图，绘制报刊风数据图表，拼出一张 `review_board.html` 静态审片板（不配音、不渲染，方便你先查图）。
   - **闸门 3（`--stage all --cover`）**：调用本机 **OmniVoice GPU** 合成配音，用显卡（NVENC）渲染 1080p 视频，同时输出双安全区封面和 B 站简介/时间戳发布包。
4. **第 4 站：人工审片与热修（`review` / `rerender`）**
   - 发现哪张截图不好看，直接替换 `evidence_cards/` 里的对应图片，跑一条 `rerender`（跳过耗时的配音重算）就能快速重新压制 MP4。

**两种栏目怎么选**：
- **《引线简报》（`reference`）**：平时周更 2–3 期，4 条跨领域短新闻拼盘，5–7 分钟，快节奏客观播报。
- **《引线深度》（`deep_dive`）**：周末 1 期，1 个跨新闻综合主议题，10–15 分钟，带深度追问与数据图表。

---

## 二、开工前准备：双窗口协同布局

每次准备独立做一期视频前，按以下 3 步就位：

### 1. 打开你的「网页版 AI 副驾」
1. 打开你额度充足的网页版 AI（Gemini / ChatGPT / Claude / DeepSeek 均可），新建一个对话。
2. **把仓库里的 [docs/WEB_AI_CONTEXT.md](WEB_AI_CONTEXT.md) 直接上传（或全文复制）给它**，并附上这句开场白：
   > 请仔细阅读这份《Citeline 项目全景上下文与网页版 AI 协助手册》。接下来我将脱离本地 Agent，由我自己在本机 PowerShell 运行命令，你担任我的编辑顾问与技术排障助手。请严格遵守手册里的红线（零幻觉、尽量不改源码、只给最小化方案）。读完后回复“已就位”即可。

### 2. 启动本机引擎与环境体检
1. **启动本地大模型**：双击你的 Atomic Engine 启动脚本（默认极速版，或更高精度的 IQ3/Q4 版），等待端口 `8080` 就绪。
   - 因为 `.env` 已配置 `CITELINE_LLM_MODEL=auto`，切换不同精度版本时**不需要改任何代码或配置**。
2. **打开项目终端**：在仓库根目录进入项目专属 Python 环境，依次运行：
   ```powershell
   # 1. 自动拉起 Docker Desktop 与 RSSHub / DailyHot 采集容器（不会启动 Ollama，保护 8GB 显存）
   python -m citeline up

   # 2. 确认所有绿灯（LLM 8080、Docker 容器、Playwright、FFmpeg）
   python -m citeline doctor
   ```

> **显存避坑提醒**：本机是 8GB 显存单并发，运行 `shortlist` 或 `investigate` 时，不要同时开两个终端并发调用 `8080` 端口，也不要手动启动 Ollama。

---

## 三、流程 A：《引线简报》（`reference`）独立出片 SOP

适合日常 4 条新闻拼盘（假设本期目录为 `data/ep02`）：

### Step 1：采集并生成候选选题单
```powershell
python -m citeline shortlist `
  --sources config/sources.editorial.example.yaml `
  --data-dir data/brief_live `
  --track reference `
  --llm-judge
```
执行完成后，打开 `data/brief_live/shortlist.md` 查看推荐结果。
- **不会选？** 直接把 `shortlist.md` 粘贴给网页版 AI（见第五节模板 A），让它帮你从地域平衡、重要性和公共讨论度挑出 4 条。

### Step 2：对选定的 4 条新闻分别生成事实核查简报
把下面命令中的 `--topic-id`、`--title`、`--keyword` 换成你选的 4 条新闻，依次执行 4 次（`t1` 到 `t4`）：
```powershell
python -m citeline investigate `
  --topic-id ep02-01 `
  --title "第1条新闻标题" `
  --keyword "核心检索词" `
  --mode reference `
  --data-dir data/brief_live `
  --brief-out data/ep02/t1_brief.json `
  --markdown-out data/ep02/t1_brief.md
```
> **小技巧**：如果某条新闻涉及政策或官方通报、但本地归档缺背景规则，可追加 `--web-supplement` 自动补查公开 `.gov.cn` 页面。

每条跑完后，快速扫一眼 `t1_brief.md`：
- 确认每条核心事实都有来源链接，没有明显事实偏差或错位引用。
- 也可以用本地审片台集中看：
  ```powershell
  python -m citeline review --briefs-dir data/ep02 --data-dir data/brief_live
  ```

### Step 3：三道闸门出片（先审稿 → 再审图 → 最后渲染）

**闸门 1：只出文稿（几秒钟）**
```powershell
python -m citeline produce `
  --profile reference `
  --stage script `
  --brief data/ep02/t1_brief.json `
  --brief data/ep02/t2_brief.json `
  --brief data/ep02/t3_brief.json `
  --brief data/ep02/t4_brief.json `
  --data-dir data/brief_live `
  --out-dir data/ep02/video
```
- 打开 `data/ep02/video/vo_lines.txt` 通读口播稿。
- 若觉得部分句子书面味重，可发给网页版 AI 润色（模板 C），手动改完保存。

**闸门 2：只抓证据卡并生成静态审片板（不耗 TTS/渲染时间）**
```powershell
python -m citeline produce `
  --profile reference `
  --stage review `
  --brief data/ep02/t1_brief.json `
  --brief data/ep02/t2_brief.json `
  --brief data/ep02/t3_brief.json `
  --brief data/ep02/t4_brief.json `
  --data-dir data/brief_live `
  --out-dir data/ep02/video
```
- 双击打开 `data/ep02/video/review_board.html`，逐张检查网页截图：
  - 有没有截歪、空白、付费墙弹窗、半截字或广告水印？
  - 如果仅个别卡片有问题，可手动截图覆盖 `data/ep02/video/evidence_cards/` 下对应的 PNG 文件，或加 `--prefer-snapshot` 改用本地防删快照重抓。

**闸门 3：全量配音 + 渲染成片 + 封面 + 发布包**
```powershell
python -m citeline produce `
  --profile reference `
  --stage all `
  --cover `
  --brief data/ep02/t1_brief.json `
  --brief data/ep02/t2_brief.json `
  --brief data/ep02/t3_brief.json `
  --brief data/ep02/t4_brief.json `
  --data-dir data/brief_live `
  --out-dir data/ep02/video
```

### Step 4：成片抽查、热重渲与发布
1. 用本地播放器完整看一遍生成的 `.mp4`，重点核对：**开场节奏、人声语速与断句、字幕是否抢跑、证据卡是否清晰、翻报转场是否顺畅**。
2. 如果只改了某张证据卡 PNG（没改台词），**不要重跑 TTS**，直接热重渲（几十秒搞定）：
   ```powershell
   python -m citeline rerender --out-dir data/ep02/video
   ```
3. 如果改了台词但没改图，保留证据卡缓存，重跑 `produce --stage all` 即可（`tts_cache/` 会自动复用未改动句子的音频）。
4. 从 `data/ep02/video/` 取出 `.mp4`、封面 PNG 和 `publish_pack` 里的标题/简介/时间戳，登录 B 站手动投稿。

---

## 四、流程 B：《引线深度》（`deep_dive`）独立出片 SOP

深度栏目的核心区别在于 **「跨新闻综合定题」+「三问深挖」+「报刊风数据图表」**。这里可以最大化利用你的**网页版强 AI 额度**！

### Step 1：采集 22 条深度源并做 Stage 3 综合选题

**方式 1：直接用本机 Qwen4-35B 一气呵成**
```powershell
python -m citeline shortlist `
  --sources config/sources.deep_dive.example.yaml `
  --data-dir data/deep_dive_live `
  --track deep_dive `
  --llm-judge `
  --synthesize
```

**方式 2（强烈推荐）：借网页版强 AI 做「外包主编」**
当你想把深度选题质量拉到最高时，用项目内置的导出/回灌机制，让网页版顶级模型做 Stage 3 跨条综合：
```powershell
# 1. 本地筛选并导出精简候选包 synth_pack.json
python -m citeline shortlist `
  --sources config/sources.deep_dive.example.yaml `
  --data-dir data/deep_dive_live `
  --track deep_dive `
  --llm-judge `
  --export-synth-pack data/deep_dive_live/synth_pack.json
```
2. 把 `data/deep_dive_live/synth_pack.json` 上传给网页版 AI，让它按模板 A-2 输出跨条提案 JSON，保存为 `data/deep_dive_live/proposals.json`。
3. 回灌生成排版好的深度选题单：
```powershell
python -m citeline shortlist `
  --data-dir data/deep_dive_live `
  --track deep_dive `
  --import-proposals data/deep_dive_live/proposals.json
```

### Step 2：深度核查（三问深挖 + 图表规格）
```powershell
python -m citeline investigate `
  --topic-id deep-01 `
  --title "你选定的深度主议题标题" `
  --keyword "核心关键词" `
  --mode deep_dive `
  --web-supplement `
  --data-dir data/deep_dive_live `
  --brief-out data/deep01/brief.json `
  --markdown-out data/deep01/brief.md
```
- 打开 `data/deep01/brief.md`，重点看两部分：
  1. **三问深挖（历史 / 对比 / 利益与财政机制）**：哪些标记为 `covered`，哪些还是 `gap`？如果有关键 `gap`，把问题发给网页版 AI 设计搜索词，你查到权威来源后可用 `citeline reach read "<URL>" --save --data-dir data/deep_dive_live`（或手动入库）补齐再重跑一次。
  2. **数据图表规格（`data_cards`）**：确认每个数字都准确且有对比价值。

### Step 3：三道闸门出片
与简报轨完全一致，只需把 `--profile` 改为 `deep_dive`：
```powershell
python -m citeline produce --profile deep_dive --stage script --brief data/deep01/brief.json --data-dir data/deep_dive_live --out-dir data/deep01/video
python -m citeline produce --profile deep_dive --stage review --brief data/deep01/brief.json --data-dir data/deep_dive_live --out-dir data/deep01/video
python -m citeline produce --profile deep_dive --stage all --cover --brief data/deep01/brief.json --data-dir data/deep_dive_live --out-dir data/deep01/video
```
在 `review_board.html` 中重点核验**报刊风柱状图/折线图/三线表**是否存在文字截断或单位错漏。

---

## 五、人 + 网页版 AI 协同提问模板（直接复制）

### 模板 A-1：简报选品参谋（粘贴 `shortlist.md`）
> 这是本期 `reference` 轨生成的 `shortlist.md`。请参照《参考信息》的选题标准，帮我挑出 **4 条** 最值得做的拼盘组合：
> 1. 优先保留有明确规则变化、财政/产业影响或公共讨论价值的新闻，剔除例行会议与情绪八卦；
> 2. 4 条之间尽量覆盖不同领域或地域；
> 3. 告诉我每条入选理由、建议标题，以及每条在 `investigate` 时建议使用的 `--keyword`。

### 模板 A-2：深度 Stage 3 外包主编（上传 `synth_pack.json`）
> 这是 Citeline 导出的 `synth_pack.json`。请你作为《睡前消息》风格的深度主编，把其中存在内在因果、制度矛盾或产业关联的 2–5 条新闻串联起来，提出 **3 组**跨新闻深度议题。
> 请严格输出 JSON 数组，每项包含 `title`、`thesis`、`event_refs`（仅使用包内 `E1..E20` 编号）、`score`（0–10）、`why_deep`、`inquiry_angles`（3 个追问方向），严禁编造包外事件。

### 模板 B：库外补证关键词规划（粘贴 `brief.md` 的 `gap` 部分）
> 我在跑深度核查时，下面这几个追问轴目前显示为 `gap`（缺少一手依据）：
> 【粘贴 gap 问题】
> 请帮我设计 3–5 组精准的公开搜索词（优先 `site:gov.cn`、国家统计局、行业年报或权威财媒），方便我手动查到一手原文链接。

### 模板 C：口播稿去 AI 味（粘贴 `vo_lines.txt`）
> 这是本期自动生成的 `vo_lines.txt`，请帮我做口语化润色，让它听起来像专业新闻播报，去掉生硬的书面连接词。
> **硬约束**：
> 1. 严禁增删任何事实、数字、年份、人名或机构名；
> 2. 保持原有行结构和时间戳/归属逻辑，不要把长句合并超过 56 字；
> 3. 保留客观中立语气，不要加入主观煽情词。

### 模板 D：遇到报错时如何高效求助（不要只截半行错）
> 我在执行以下命令时报错了：
> - 命令：`【贴完整命令】`
> - 报错输出：`【贴最后 30 行完整 Traceback】`
> - 当前环境：已运行 `citeline doctor`（结果附后/正常）。
> 请先按 `WEB_AI_CONTEXT.md` 的排查树判断是不是配置、服务或数据问题；如果需要看源码，告诉我具体要看哪个文件的哪一段，先不要盲改代码。

---

## 六、无 Token 期的「低改动守则」与恢复 Agent 后的交接

为了保证你**在没有 Agent 时不把代码改乱，等恢复 Token 后又能无缝交接给 Antigravity 继续迭代**，请记住这 4 条习惯：

1. **尽量不改源码，优先改数据与配置**：90% 的日常出片问题都能通过换模型精度（IQ2/IQ3/Q4）、调 CLI 参数、手修 `vo_lines.txt` 或替换单张证据卡 PNG 解决。
2. **极少数必须改代码时，先保底再试错**：
   - 修改前先确认工作区干净：`git status`
   - 改完后立刻跑离线测试：`python -m pytest -q`
   - 如果改坏了，随时一键恢复单个文件：`git checkout -- src/citeline/某文件.py`
3. **顺手记一条「待办小纸条」**：独立出片期间遇到的任何小痛点（例如“某个新媒体源的网页截图总是带侧边栏”“某个命令参数太长想做成快捷方式”），不要在无 Token 时硬改大模块，随手记下来即可。
4. **恢复 Antigravity Token 后**：把小纸条发给我，并跑一次 `git status` / `git diff` 让我看一眼你期间是否动过代码，我们就能零冲突直接进入下一轮迭代。
