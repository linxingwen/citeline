"""Episode workspace management and extensible track specifications for Citeline Studio."""

from __future__ import annotations

import json
import re
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from citeline.schema.models import InvestigationBrief

_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9_-]{1,47}$")
_SAFE_FILENAME_RE = re.compile(r"^[a-zA-Z0-9._-]{1,120}$")


TRACK_SPECS: dict[str, dict[str, Any]] = {
    "reference": {
        "id": "reference",
        "label": "《引线简报》",
        "tagline": "4 条跨领域新闻拼盘 · 5–7 分钟 · 客观快节奏",
        "maturity": "verified",
        "default_sources": "config/sources.editorial.example.yaml",
        "default_data_dir": "data/brief_live",
        "default_profile": "reference",
        "default_topic_count": 4,
        "supports_synthesize": False,
        "supports_deep_inquiry": False,
        "supports_data_cards": False,
        "recommended_model_hint": "选品/核查推荐 IQ3_S（均衡主力）或 IQ2_XS（极速）",
    },
    "deep_dive": {
        "id": "deep_dive",
        "label": "《引线深度》",
        "tagline": "1 条跨新闻深度主议题 · 10–15 分钟 · 三问深挖 + 报刊图卡",
        "maturity": "extensible",
        "default_sources": "config/sources.deep_dive.example.yaml",
        "default_data_dir": "data/deep_dive_live",
        "default_profile": "deep_dive",
        "default_topic_count": 1,
        "supports_synthesize": True,
        "supports_deep_inquiry": True,
        "supports_data_cards": True,
        "recommended_model_hint": "选品初评用 IQ2_XS/IQ3_S，Stage 3 跨条综合与深度核查推荐 Q4_K_M",
    },
}


def ensure_safe_subpath(root: Path, rel: str) -> Path:
    """Resolve `rel` under `root` and reject path traversal attempts."""
    root_resolved = root.resolve()
    target = (root_resolved / rel).resolve()
    try:
        target.relative_to(root_resolved)
    except ValueError as exc:
        raise ValueError(f"Unsafe path outside workspace root: {rel!r}") from exc
    return target


def validate_episode_id(episode_id: str) -> str:
    clean = (episode_id or "").strip()
    if not _SAFE_ID_RE.match(clean):
        raise ValueError("期次 ID 仅支持 2-48 位字母、数字、下划线或短横线，且以字母或数字开头")
    return clean


def validate_filename(filename: str) -> str:
    clean = (filename or "").strip()
    if not _SAFE_FILENAME_RE.match(clean) or "/" in clean or "\\" in clean or ".." in clean:
        raise ValueError(f"非法文件名：{filename!r}")
    return clean


def _strip_md(text: str) -> str:
    s = re.sub(r"\*\*(.*?)\*\*", r"\1", text or "")
    s = re.sub(r"`([^`]*)`", r"\1", s)
    return s.strip()


def _extract_structured_fields(body: str) -> dict[str, Any]:
    """Extract clean structured metadata from a shortlist Markdown section."""
    fmt = ""
    if "deep_dive" in body or "深度专题" in body:
        fmt = "深度专题"
    elif "reference" in body or "简报快讯" in body:
        fmt = "简报快讯"

    status_m = re.search(r"\*\*信源状态\*\*[:：]\s*([^\n｜|]+)", body)
    bucket_m = re.search(r"\*\*题材桶\*\*[:：]\s*([^\n｜|]+)", body)
    sources_m = re.search(r"\*\*覆盖来源\*\*[:：]\s*([^\n]+)", body)
    angle_m = re.search(r"\*\*(?:建议切入论点|核心论点)\*\*[:：]\s*([^\n]+)", body)
    note_m = re.search(r"\*\*(?:总编点评|为什么值得深挖)\*\*[:：]\s*([^\n]+)", body)
    kw_m = re.search(r"\*\*检索关键词\*\*[:：]\s*([^\n]+)", body)
    comp_m = re.search(r"\*\*合规提示\*\*[:：]\s*([^\n]+)", body)
    gap_m = re.search(r"\*\*核查提示\*\*[:：]\s*([^\n]+)", body)

    sources: list[str] = []
    if sources_m:
        sources = [s.strip() for s in re.split(r"[,，、]", _strip_md(sources_m.group(1))) if s.strip()]

    links: list[dict[str, str]] = []
    seen_urls: set[str] = set()
    for lm in re.finditer(r"^\s*-\s*([^（(\n]+?)(?:[（(](\d{4}-\d{2}-\d{2})[）)])?[:：]\s*\[([^\]]+)\]\((https?://[^)]+)\)", body, re.MULTILINE):
        url = lm.group(4).strip()
        if url in seen_urls:
            continue
        seen_urls.add(url)
        links.append(
            {
                "source": lm.group(1).strip(),
                "date": (lm.group(2) or "").strip(),
                "title": lm.group(3).strip(),
                "url": url,
            }
        )
        if len(links) >= 3:
            break

    clean_summary = _strip_md(re.sub(r"^\s*-\s*", "", body, flags=re.MULTILINE))[:300]
    return {
        "format": fmt,
        "topic_bucket": _strip_md(bucket_m.group(1)) if bucket_m else "",
        "source_status": _strip_md(status_m.group(1)) if status_m else "",
        "sources": sources,
        "editor_angle": _strip_md(angle_m.group(1)) if angle_m else "",
        "editor_note": _strip_md(note_m.group(1)) if note_m else "",
        "search_keyword": _strip_md(kw_m.group(1)) if kw_m else "",
        "compliance_warning": _strip_md(comp_m.group(1)) if comp_m else "",
        "silence_gap": _strip_md(gap_m.group(1)) if gap_m else "",
        "links": links,
        "summary": clean_summary,
    }


def parse_shortlist_markdown(md_text: str) -> dict[str, Any]:
    """Parse shortlist.md / shortlist_deep_dive.md into selectable cards for the Studio UI."""
    proposals: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    if not md_text.strip():
        return {"proposals": proposals, "candidates": candidates}

    # Split sections by ## or ### headings
    heading_re = re.compile(r"^#{2,3}\s+(.+)$", re.MULTILINE)
    matches = list(heading_re.finditer(md_text))
    for i, m in enumerate(matches):
        heading = m.group(1).strip()
        start = m.end()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(md_text)
        body = md_text[start:end].strip()

        # Stage 3 deep-dive proposal: "## P1. Title" or "### P1. Title (综合分 9.2)"
        prop_m = re.match(r"^(P\d+)[\.、:\s]+(.+)$", heading)
        if prop_m:
            pid = prop_m.group(1)
            raw_title = prop_m.group(2).strip()
            score_m = (
                re.search(r"(?:综合评分|综合分|评分|总分|得分|score)[*`：:\s]*(\d+(?:\.\d+)?)", raw_title, re.IGNORECASE)
                or re.search(r"(\d+(?:\.\d+)?)\s*(?:/\s*10|分)", raw_title)
                or re.search(r"(?:综合评分|综合分|评分|总分|得分|score)[*`：:\s]*(\d+(?:\.\d+)?)", body, re.IGNORECASE)
            )
            title = re.sub(r"[（(][^（）()]*分[^（）()]*[）)]\s*$", "", raw_title).strip()
            fields = _extract_structured_fields(body)
            proposals.append(
                {
                    "id": pid,
                    "title": title,
                    "score": float(score_m.group(1)) if score_m else None,
                    "keyword": fields.get("search_keyword") or _guess_keyword(title),
                    **fields,
                }
            )
            continue

        # Standard candidate: "## 1. Title" or "### 1. Title"
        cand_m = re.match(r"^\[?(\d+)\]?[\.、:\s]+(.+)$", heading)
        if cand_m:
            cid = f"C{cand_m.group(1)}"
            raw_title = cand_m.group(2).strip()
            score_m = re.search(
                r"(?:综合评分|综合分|总分|评分|得分|score)[*`：:\s]*(\d+(?:\.\d+)?)",
                body,
                re.IGNORECASE,
            )
            url_m = re.search(r"https?://[^\s)\]>\"']+", body)
            title = re.sub(r"^\*\*|\*\*$", "", raw_title).strip()
            fields = _extract_structured_fields(body)
            candidates.append(
                {
                    "id": cid,
                    "title": title,
                    "score": float(score_m.group(1)) if score_m else None,
                    "url": url_m.group(0) if url_m else "",
                    "keyword": fields.get("search_keyword") or _guess_keyword(title),
                    **fields,
                }
            )

    return {"proposals": proposals, "candidates": candidates}


_TITLE_PREFIX_NOISE_RE = re.compile(
    r"^(?:【[^】]{1,10}】\s*|\[[^\]]{1,10}\]\s*|"
    r"[\u4e00-\u9fa5A-Za-z0-9.]{2,14}(?:早报|晚报|快讯|午报|观察|电报|聚焦|头条|直通|精选|评|No\.\d+)\s*[｜|：:]\s*|"
    r"(?:国家统计局|国家发改委|国家医保局|国家能源局|中国政府网|新华社|人民网|最高法|最高检|国务院|外交部|商务部|工信部|财政部|央行|机构)\s*[：:]\s*|"
    r"(?:今年|去年|明年|本年)?(?:20\d{2}年)?(?:前?\d{1,2}(?:至|—|-|到)\d{1,2}月|前\d{1,2}个月|\d{1,2}月份?|前三季度|上半年|一季度|二季度|三季度|四季度))"
)
_KEYWORD_LEAD_NOISE_RE = re.compile(
    r"^(?:受贿数额特别巨大|公安机关成功摧毁|公安机关摧毁|公安机关|有关部门|相关负责人|最新消息|官方回应|紧急通报|重磅消息|"
    r"我国|全国|中国|多家媒体|三部门|多部门|两部门|一家专注|一家|一名|一位|一群|号称|自称|网传|据报|突发|刚刚|最新|关注|重磅)[，,、：:\s]*"
)
_BOOK_TITLE_RE = re.compile(r"《([^》]{2,16})》")
_KEYWORD_STOP_SEGS = {
    "号称", "自称", "网传", "回应", "通报", "曝光", "关注", "最新", "重磅", "突发", "刚刚",
    "数据", "显示", "机构", "部门", "报道", "消息", "独家", "深度", "商业头条", "地方新闻",
    "直通部委", "能源早报", "界面晚报", "财新早报",
}
_KEYWORD_TAIL_TRIM_RE = re.compile(
    r"(?:被指.*|被曝.*|被罚.*|被查.*|被公诉.*|被提起公诉.*|发布情况通报.*|发布.*|回应.*|同比.*|环比.*|首次突破.*|再度跌破.*|降至.*|达\d.*|超\d.*|近\d.*|破\d.*|增长\d.*|上涨\d.*|下降\d.*|下跌\d.*|亏损.*|致\d+死.*|引发.*|背后.*|迷局.*|漏洞.*|不止一处.*)$"
)
_MID_TIME_PREFIX_RE = re.compile(
    r"^(?:今年|去年|20\d{2}年)?(?:前?\d{1,2}(?:至|—|-|到)\d{1,2}月|前\d{1,2}个月|\d{1,2}月份?|全国|我国|中国|一家专注|一家|一|某)"
)


def _strip_keyword_segment(seg: str) -> str:
    cur = seg.strip()
    for _ in range(3):
        nxt = _MID_TIME_PREFIX_RE.sub("", cur).strip()
        nxt = _KEYWORD_LEAD_NOISE_RE.sub("", nxt).strip()
        if nxt == cur:
            break
        cur = nxt
    trimmed = _KEYWORD_TAIL_TRIM_RE.sub("", cur).strip()
    if len(trimmed) >= 3:
        cur = trimmed
    # Avoid cutting mid-number or ending on "的/与/和/及/在/向/为/将/对"
    cur = re.sub(r"[的与和及在向为将对被把从由至到]+$", "", cur).strip()
    return cur


def _guess_keyword(title: str) -> str:
    s = (title or "").strip()
    if not s:
        return ""
    # 1. Book/policy titles like 《售电公司管理办法》 are the highest-precision archive query keys
    bm = _BOOK_TITLE_RE.search(s)
    if bm:
        inner = re.sub(r"[（(][^）)]*[）)]", "", bm.group(1)).strip()
        inner = re.sub(r"^(?:中国|国家|全国)", "", inner).strip() or inner
        if 2 <= len(inner) <= 10:
            return inner[:8]

    for _ in range(5):
        nxt = _TITLE_PREFIX_NOISE_RE.sub("", s).strip()
        nxt = _KEYWORD_LEAD_NOISE_RE.sub("", nxt).strip()
        if nxt == s:
            break
        s = nxt

    cleaned = re.sub(r"[【】\[\]《》「」“”\"'：:，,。！？!?｜|\s]+", " ", s).strip()
    raw_parts = [p for p in cleaned.split(" ") if len(p) >= 2]

    scored: list[tuple[float, str]] = []
    for idx, raw_p in enumerate(raw_parts):
        if raw_p in _KEYWORD_STOP_SEGS:
            continue
        if re.fullmatch(r"[A-Za-z]*No\.\d+|\d+(?:\.\d+)?%?", raw_p, re.IGNORECASE):
            continue
        cand = _strip_keyword_segment(raw_p)
        if not cand or len(cand) < 2 or cand in _KEYWORD_STOP_SEGS:
            continue
        # Remove embedded date ranges like "汽车1至11月出口" -> prefer clean phrase before or after digits
        if re.search(r"\d+(?:至|—|-|到)\d+月", cand):
            sub_chunks = [c for c in re.split(r"\d+(?:至|—|-|到)\d+月", cand) if len(c) >= 2]
            if sub_chunks:
                cand = max(sub_chunks, key=len)
        if len(cand) > 7:
            # Prefer a 4-6 char clean prefix not ending in digits or particle
            cut = cand[:6]
            cut = re.sub(r"[\d.的与和及在向为将对一]+$", "", cut).strip()
            if len(cut) >= 3:
                cand = cut
        # Score: prefer 3-6 char pure-entity segments without digits, currency amounts, or quote-slang
        score = 5.0
        if 3 <= len(cand) <= 6:
            score += 2.5
        elif len(cand) == 2:
            score -= 0.8
        if re.search(r"\d", cand):
            score -= 2.2
        if re.fullmatch(r"(?:百万元|千万元|亿元|万元|多万元|余万元|数亿元|几十万|上百万)", cand):
            score -= 4.0
        if idx == 0:
            score += 0.6
        scored.append((score, cand))

    if scored:
        scored.sort(key=lambda x: x[0], reverse=True)
        return scored[0][1]
    fallback = re.sub(r"[\d.的与和及]+$", "", cleaned.replace(" ", "")[:6]).strip()
    return fallback or s[:6]


def discover_local_profiles(profiles_dir: Path) -> dict[str, Any]:
    """Scan local profiles/ directory for custom ShowProfile YAML files and host avatar PNG."""
    profiles: list[dict[str, str]] = [
        {"id": "reference", "label": "内置默认 · 参考信息（reference）", "path": "reference", "track": "reference"},
        {"id": "deep_dive", "label": "内置默认 · 深度读报（deep_dive）", "path": "deep_dive", "track": "deep_dive"},
    ]
    host_avatar = ""
    if profiles_dir.is_dir():
        for yp in sorted(profiles_dir.glob("*.y*ml")):
            try:
                raw = yaml.safe_load(yp.read_text(encoding="utf-8")) or {}
                if not isinstance(raw, dict):
                    continue
                pid = str(raw.get("profile_id") or yp.stem)
                sname = str(raw.get("show_name") or pid)
                vtheme = str(raw.get("visual_theme") or "reference_paper")
                track = "deep_dive" if vtheme == "deep_dive_night" else "reference"
                profiles.insert(
                    0,
                    {
                        "id": pid,
                        "label": f"本机定制 · 《{sname}》（{yp.name}）",
                        "path": str(yp.resolve()),
                        "track": track,
                    },
                )
            except Exception:
                continue
        for cand in ("host_avatar.png", "avatar.png", "host.png"):
            p = profiles_dir / cand
            if p.is_file():
                host_avatar = str(p.resolve())
                break
    return {"profiles": profiles, "host_avatar": host_avatar}


def audit_episode_quality(detail: dict[str, Any], *, has_host_avatar: bool = False) -> list[dict[str, str]]:
    """Run automated pre-render editorial & visual quality checks for Studio red/yellow lights."""
    warnings: list[dict[str, str]] = []
    briefs = detail.get("briefs") or []
    vo = detail.get("vo") or {}

    # 1. Cross-topic duplicate statement / unrelated regulation pollution check
    if len(briefs) >= 2:
        stmt_topics: dict[str, set[str]] = {}
        for b in briefs:
            fname = b.get("filename", "")
            for c in b.get("claims") or []:
                key = re.sub(r"\s+", "", str(c.get("statement") or ""))[:24]
                if len(key) >= 10:
                    stmt_topics.setdefault(key, set()).add(fname)
        leaked = [k for k, fset in stmt_topics.items() if len(fset) >= 2]
        if leaked:
            warnings.append(
                {
                    "level": "error",
                    "code": "CROSS_TOPIC_POLLUTION",
                    "message": f"检测到 {len(leaked)} 条跨选题重复事实（如「{leaked[0]}…」），疑似串题或无关条例污染，建议重新核查。",
                }
            )

    # 2. Mid-word punctuation glitch or overly long TTS lines
    if vo.get("exists"):
        if int(vo.get("long_line_count") or 0) > 0:
            warnings.append(
                {
                    "level": "warn",
                    "code": "LONG_VO_LINES",
                    "message": f"口播稿有 {vo['long_line_count']} 行超过 56 字，建议适当拆分以保证配音气口自然。",
                }
            )
        vo_text = str(vo.get("text") or "")
        if re.search(r"(?:中，级|中，国|人，民|法，院)", vo_text):
            warnings.append(
                {
                    "level": "error",
                    "code": "MID_WORD_SPLIT",
                    "message": "口播稿检测到词中异常逗号断句（如「中，级」「中，国」），请重新生成口播稿或手动修正。",
                }
            )

    # 3. Branding completeness
    meta = detail.get("meta") or {}
    if meta.get("profile") in ("reference", "deep_dive"):
        warnings.append(
            {
                "level": "info",
                "code": "DEFAULT_PROFILE",
                "message": "当前使用内置通用模板；如已配置本机定制模板（如 yinxian_brief.yaml），建议在下方切换。",
            }
        )
    if not has_host_avatar:
        warnings.append(
            {
                "level": "info",
                "code": "NO_HOST_AVATAR",
                "message": "未检测到本机主持人头像（profiles/host_avatar.png），片头与封面将使用默认图标。",
            }
        )
    return warnings


def inspect_vo_lines(vo_path: Path) -> dict[str, Any]:
    """Read vo_lines.txt and flag lines exceeding the 56-char TTS natural-sentence guardrail."""
    if not vo_path.is_file():
        return {"exists": False, "path": str(vo_path), "text": "", "lines": [], "long_line_count": 0}
    text = vo_path.read_text(encoding="utf-8", errors="replace")
    rows: list[dict[str, Any]] = []
    long_count = 0
    for idx, line in enumerate(text.splitlines(), start=1):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        # Support "display || spoken" or "id|spoken" or plain line
        spoken = stripped.split("||", 1)[0].strip() if "||" in stripped else (
            stripped.split("|", 1)[1].strip() if "|" in stripped else stripped
        )
        char_len = len(re.sub(r"\s+", "", spoken))
        is_long = char_len > 56
        if is_long:
            long_count += 1
        rows.append({"line_no": idx, "text": line, "char_len": char_len, "too_long": is_long})
    return {
        "exists": True,
        "path": str(vo_path),
        "text": text,
        "lines": rows,
        "long_line_count": long_count,
    }


class EpisodeWorkspaceManager:
    """Manages Studio episodes under data/studio_episodes/ and legacy data/<ep>/ folders."""

    def __init__(self, repo_root: Path, data_root: Path | None = None) -> None:
        self.repo_root = Path(repo_root).resolve()
        self.data_root = (Path(data_root) if data_root else self.repo_root / "data").resolve()
        self.studio_root = self.data_root / "studio_episodes"
        self.studio_root.mkdir(parents=True, exist_ok=True)

    def _resolve_episode_dir(self, episode_id: str) -> tuple[Path, bool]:
        """Return (episode_dir, is_managed). Checks studio_episodes/ first, then legacy data/<id>."""
        clean = validate_episode_id(episode_id)
        managed = self.studio_root / clean
        if managed.is_dir():
            return managed, True
        legacy = self.data_root / clean
        if legacy.is_dir() and self._looks_like_legacy_episode(legacy):
            return legacy, False
        raise FileNotFoundError(f"Episode not found: {clean}")

    @staticmethod
    def _looks_like_legacy_episode(d: Path) -> bool:
        markers = ("manifest.json", "script.json", "vo_lines.txt", "review_board.html", "publish_pack")
        return any((d / m).exists() for m in markers)

    def list_episodes(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        seen: set[str] = set()

        if self.studio_root.is_dir():
            for d in sorted(self.studio_root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
                if not d.is_dir():
                    continue
                meta = self._load_meta(d, managed=True)
                results.append(self._summarize(d, meta, managed=True))
                seen.add(d.name)

        if self.data_root.is_dir():
            for d in sorted(self.data_root.iterdir(), key=lambda p: p.stat().st_mtime, reverse=True):
                if not d.is_dir() or d.name in seen or d.name.startswith("_") or d.name == "studio_episodes":
                    continue
                if self._looks_like_legacy_episode(d):
                    meta = self._load_meta(d, managed=False)
                    results.append(self._summarize(d, meta, managed=False))
        return results

    def create_episode(
        self,
        *,
        episode_id: str,
        title: str,
        track: str = "reference",
        sources_yaml: str | None = None,
        data_dir: str | None = None,
    ) -> dict[str, Any]:
        clean = validate_episode_id(episode_id)
        if track not in TRACK_SPECS:
            raise ValueError(f"Unsupported track: {track}")
        ep_dir = self.studio_root / clean
        if ep_dir.exists():
            raise FileExistsError(f"期次已存在：{clean}")

        spec = TRACK_SPECS[track]
        (ep_dir / "briefs").mkdir(parents=True, exist_ok=True)
        (ep_dir / "video").mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        meta: dict[str, Any] = {
            "episode_id": clean,
            "title": (title or clean).strip(),
            "track": track,
            "profile": spec["default_profile"],
            "sources_yaml": sources_yaml or spec["default_sources"],
            "data_dir": data_dir or spec["default_data_dir"],
            "created_at": now,
            "updated_at": now,
            "selected_topics": [],
            "extensions": {},
        }
        (ep_dir / "episode.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return self.get_episode_detail(clean)

    def update_meta(self, episode_id: str, patch: dict[str, Any]) -> dict[str, Any]:
        ep_dir, managed = self._resolve_episode_dir(episode_id)
        meta = self._load_meta(ep_dir, managed=managed)
        for key in ("title", "track", "profile", "sources_yaml", "data_dir", "selected_topics", "extensions"):
            if key in patch and patch[key] is not None:
                meta[key] = patch[key]
        meta["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        (ep_dir / "episode.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        return self.get_episode_detail(episode_id)

    def _load_meta(self, ep_dir: Path, *, managed: bool) -> dict[str, Any]:
        meta_file = ep_dir / "episode.json"
        if meta_file.is_file():
            try:
                data = json.loads(meta_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("episode_id", ep_dir.name)
                    data.setdefault("track", "reference")
                    spec = TRACK_SPECS.get(data["track"], TRACK_SPECS["reference"])
                    data.setdefault("profile", spec["default_profile"])
                    data.setdefault("sources_yaml", spec["default_sources"])
                    data.setdefault("data_dir", spec["default_data_dir"])
                    data.setdefault("selected_topics", [])
                    data.setdefault("extensions", {})
                    return data
            except json.JSONDecodeError:
                pass
        spec = TRACK_SPECS["reference"]
        return {
            "episode_id": ep_dir.name,
            "title": ep_dir.name,
            "track": "reference",
            "profile": spec["default_profile"],
            "sources_yaml": spec["default_sources"],
            "data_dir": spec["default_data_dir"],
            "created_at": "",
            "updated_at": "",
            "selected_topics": [],
            "extensions": {},
            "legacy": not managed,
        }

    def get_paths(self, episode_id: str) -> dict[str, Path]:
        ep_dir, managed = self._resolve_episode_dir(episode_id)
        meta = self._load_meta(ep_dir, managed=managed)
        briefs_dir = ep_dir / "briefs" if (ep_dir / "briefs").is_dir() else ep_dir
        video_dir = ep_dir / "video" if (ep_dir / "video").is_dir() else ep_dir
        raw_data_dir = Path(str(meta.get("data_dir") or "data/brief_live"))
        archive_dir = raw_data_dir if raw_data_dir.is_absolute() else (self.repo_root / raw_data_dir)
        return {
            "ep_dir": ep_dir,
            "briefs_dir": briefs_dir,
            "video_dir": video_dir,
            "archive_dir": archive_dir,
        }

    def _summarize(self, ep_dir: Path, meta: dict[str, Any], *, managed: bool) -> dict[str, Any]:
        video_dir = ep_dir / "video" if (ep_dir / "video").is_dir() else ep_dir
        mp4s = sorted(video_dir.glob("*.mp4"))
        covers = sorted(video_dir.glob("cover*.png"))
        return {
            "episode_id": ep_dir.name,
            "title": meta.get("title") or ep_dir.name,
            "track": meta.get("track") or "reference",
            "managed": managed,
            "has_vo": (video_dir / "vo_lines.txt").is_file(),
            "has_review_board": (video_dir / "review_board.html").is_file(),
            "has_mp4": bool(mp4s),
            "has_cover": bool(covers),
            "updated_at": meta.get("updated_at") or "",
        }

    def get_episode_detail(self, episode_id: str) -> dict[str, Any]:
        ep_dir, managed = self._resolve_episode_dir(episode_id)
        meta = self._load_meta(ep_dir, managed=managed)
        paths = self.get_paths(episode_id)
        briefs_dir = paths["briefs_dir"]
        video_dir = paths["video_dir"]
        archive_dir = paths["archive_dir"]

        brief_files = sorted(
            p
            for p in briefs_dir.glob("*.json")
            if p.name != "episode.json"
            and p.name != "manifest.json"
            and p.name != "script.json"
            and p.name != "timeline.json"
            and not p.name.endswith(".approved.json")
        )
        briefs_summary: list[dict[str, Any]] = []
        for bf in brief_files:
            try:
                b = InvestigationBrief.model_validate_json(bf.read_text(encoding="utf-8"))
                briefs_summary.append(
                    {
                        "filename": bf.name,
                        "path": str(bf),
                        "topic_id": b.topic_id,
                        "title": b.title,
                        "claim_count": len(b.claims),
                        "shift_count": len(b.stance_shifts),
                        "inquiry_count": len(b.inquiry_points),
                        "inquiry_gaps": sum(1 for q in b.inquiry_points if q.status == "gap"),
                        "data_card_count": len(b.visual_cards),
                        "claims": [
                            {
                                "claim_id": c.claim_id,
                                "depth_level": c.depth_level.value,
                                "statement": c.statement,
                                "event_time": c.event_time.isoformat() if c.event_time else "",
                                "actor": c.actor or "",
                                "citation_count": len(c.citations),
                            }
                            for c in b.claims
                        ],
                        "deep_inquiries": [q.model_dump() for q in b.inquiry_points],
                        "data_cards": [dc.model_dump() for dc in b.visual_cards],
                    }
                )
            except Exception:
                continue

        cards_dir = video_dir / "evidence_cards"
        cards: list[dict[str, Any]] = []
        if cards_dir.is_dir():
            for png in sorted(cards_dir.glob("*.png")):
                rel = png.relative_to(ep_dir).as_posix()
                cards.append(
                    {
                        "filename": png.name,
                        "relpath": rel,
                        "size_kb": round(png.stat().st_size / 1024, 1),
                        "mtime": int(png.stat().st_mtime),
                    }
                )

        mp4s = [p.relative_to(ep_dir).as_posix() for p in sorted(video_dir.glob("*.mp4"))]
        covers = [p.relative_to(ep_dir).as_posix() for p in sorted(video_dir.glob("cover*.png"))]
        review_board_rel = (
            (video_dir / "review_board.html").relative_to(ep_dir).as_posix()
            if (video_dir / "review_board.html").is_file()
            else ""
        )

        track = meta.get("track") or "reference"
        shortlist_name = "shortlist_deep_dive.md" if track == "deep_dive" else "shortlist.md"
        shortlist_path = archive_dir / shortlist_name
        if not shortlist_path.is_file():
            # Fallback to the other name or latest shortlist*.md
            alt = sorted(archive_dir.glob("shortlist*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
            shortlist_path = alt[0] if alt else shortlist_path

        vo_info = inspect_vo_lines(video_dir / "vo_lines.txt")
        pub_dir = video_dir / "publish_pack"
        publish_pack = {
            "exists": pub_dir.is_dir(),
            "description": (
                (pub_dir / "bilibili_description.txt").read_text(encoding="utf-8", errors="replace")
                if (pub_dir / "bilibili_description.txt").is_file()
                else ""
            ),
            "sources_audit": (
                (pub_dir / "sources_audit.md").read_text(encoding="utf-8", errors="replace")
                if (pub_dir / "sources_audit.md").is_file()
                else ""
            ),
            "meta": (
                json.loads((pub_dir / "publish_meta.json").read_text(encoding="utf-8"))
                if (pub_dir / "publish_meta.json").is_file()
                else {}
            ),
        }

        return {
            "meta": meta,
            "track_spec": TRACK_SPECS.get(track, TRACK_SPECS["reference"]),
            "managed": managed,
            "ep_dir": str(ep_dir),
            "video_dir": str(video_dir),
            "archive_dir": str(archive_dir),
            "shortlist_path": str(shortlist_path) if shortlist_path.is_file() else "",
            "briefs": briefs_summary,
            "vo": vo_info,
            "cards": cards,
            "mp4s": mp4s,
            "covers": covers,
            "has_manifest": (video_dir / "manifest.json").is_file(),
            "review_board_rel": review_board_rel,
            "publish_pack": publish_pack,
        }
