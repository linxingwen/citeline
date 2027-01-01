---
name: bilibili-ops
description: >-
  Standard operating procedure for Citeline's Bilibili Creator Center operations
  (citeline ops): direct-connect analytics pull, v2/v3 retention & diagnosis APIs,
  API-based dual-cover draft/publish upload, and bvid memory sync. Use whenever
  pulling Bilibili metrics, debugging upload/cover issues, or preparing a draft/publish.
---

# B 站创作中心运营与投稿 SOP（`citeline ops`）

## 1. 范围与硬边界
- **只做**：创作中心数据拉取与诊断、高赞评论只读抓取、`16:9 / 4:3` 双封面受控投稿（优先 `--mode draft` 验收）、真实 `bvid` 回写 `channel_memory.db`。
- **不做**：自动发置顶评论、自动发 B 站动态（仅在 `publish_ready.md` 生成草稿供人工复制）。
- **代理隔离**：全部直连 `member.bilibili.com` 均走单进程 `DIRECT_BROWSER_ARGS` / `clean_direct_env`，严禁修改系统代理或 Clash 规则。

## 2. 已实测可用的创作中心接口清单（2027-01 核验）
- `GET /x/web/index/stat`：账号总盘与当日增量（注意字段混用 `incr_click`/`inc_like`）
- `GET /x/web/data/pandect?type=1`：近 30 天播放趋势
- `GET /x/web/data/base`：受众地域 `viewer_area`
- `GET /x/web/data/archive_diagnose/compare?size=30`：CTR、完播率、跳出率及同行基准（尊重 `not_ready_field`）
- `GET /x/web/data/v3/archive/view?bvid=<BV>`：`cid` 与 `limit_state` 限流状态
- `GET /x/web/data/v2/archive/analyze/graph?cid=<cid>`：留存曲线与同行对比（`viewer_quit` / `peer_viewer_quit`）
- `GET /x/web/data/archive_diagnose/play_analyze?bvid=<BV>`：非粉/粉丝播放占比与官方 `arc_audience.tip`
- `POST /x/vu/web/cover/up?t=<ms>`：直传封面图床（Form: `cover=data:image/...;base64,...`, `csrf=<bili_jct>`）
- 投稿/草稿提交：`POST /x/vupre/web/draft/add`（草稿）、`POST /x/vu/web/add/v3`（正式投稿）；均原生含 `cover`、`cover43`、`ai_cover`

## 3. 双封面自动投稿不变量
1. **放弃 DOM 裁剪弹窗**：统一走 `/x/vu/web/cover/up` 直传拿到 `archive.biliimg.com` URL。
2. **正则拦截提交体**：`page.route(re.compile(r"/x/(?:vu|vupre)/web/"), ...)` 注入 `cover` / `cover43`，并仅在存在 `ai_cover` 字段时置 `0`。
3. **防遮挡点击与 Fail Loud**：提交按钮先 `scroll_into_view_if_needed()` 再 `click(force=True)`；`16:9` 封面上传失败直接中止，`mode="publish"` 未拦截到封面注入则返回 `ok=False, status="cover_not_injected"` 且不写已发布锁。
4. **严格区分双比例封面**：`16:9` 发现逻辑必须排除 `*_4x3.png`；显式传 `--cover` 时不得静默拾取无关旧 `4:3` 文件。

## 4. 常用命令与验收顺序
```powershell
# 登录态体检
.venv\Scripts\python.exe -m citeline ops check

# 全账号数据 + 近期 Top3 深度留存曲线与官方诊断
.venv\Scripts\python.exe -m citeline ops analytics

# 单稿件按需深挖
.venv\Scripts\python.exe -m citeline ops analytics --bvid <BV...>

# 实机存草稿验收（核对 cover_injected=true、cover_4x3_injected=true 及 audit_screenshot）
.venv\Scripts\python.exe -m citeline ops publish --out-dir data\studio_episodes\<ep>\video --episode-id <ep>_draft_verify --title "【草稿测试请删除】..." --category 资讯 --tags "引线简报" --mode draft --force
```
- **验收原则**：改动投稿链路后，Mock 单测不算完成，必须跑通一次真实 `--mode draft` 并目视检查 `audit_screenshot` 草稿卡片出现自定义封面。
