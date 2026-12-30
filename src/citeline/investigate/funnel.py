"""Topic selection funnel: zero-cost prefilter, cross-channel resonance, and scoring."""

from __future__ import annotations

from bisect import bisect_left, insort
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import hashlib
import re
from typing import Any, Iterable, Literal, Optional, Protocol

from citeline.schema.models import ActorLevel, Channel, UnifiedItem


DEFAULT_NOISE_KEYWORDS = ("抽奖转发", "明星八卦", "粉丝控评", "带货秒杀")
DEFAULT_PRIORITY_KEYWORDS = ("公告", "通报", "引才", "违约", "抽检", "预决算", "条例", "国标", "问政")


@dataclass(frozen=True)
class ResonanceCluster:
    """Group of items pointing to the same topic across channels/actor levels."""

    keyword: str
    items: list[UnifiedItem]
    distinct_channels: set[Channel]
    distinct_actor_levels: set[ActorLevel]
    resonance_score: float


class TopicScorer(Protocol):
    """Pluggable scorer interface (can be backed by rules or an LLM adapter)."""

    def score(self, cluster: ResonanceCluster) -> float: ...


def prefilter_items(
    items: Iterable[UnifiedItem],
    *,
    min_length: int = 30,
    noise_keywords: tuple[str, ...] = DEFAULT_NOISE_KEYWORDS,
) -> list[UnifiedItem]:
    """Zero-cost rule filter dropping short, empty, or obvious noise items."""
    kept: list[UnifiedItem] = []
    for item in items:
        text = item.raw_text.strip()
        if len(text) < min_length:
            continue
        if any(noise in text for noise in noise_keywords):
            continue
        kept.append(item)
    return kept


def detect_resonance(
    items: list[UnifiedItem],
    *,
    keywords: tuple[str, ...] = DEFAULT_PRIORITY_KEYWORDS,
    window_hours: int = 72,
) -> list[ResonanceCluster]:
    """Detect cross-channel and cross-actor-level resonance within a time window."""
    clusters: list[ResonanceCluster] = []
    window = timedelta(hours=window_hours)

    for kw in keywords:
        matched = [item for item in items if kw in item.raw_text]
        if not matched:
            continue
        matched.sort(key=lambda x: x.published_at)
        # Anchor window on the latest matched item so stale archives do not displace breaking news
        latest_time = matched[-1].published_at
        in_window = [item for item in matched if (latest_time - item.published_at) <= window]
        channels = {item.channel for item in in_window}
        levels = {item.actor_level for item in in_window}
        # Reward cross-channel + cross-level convergence even when off hot-search lists
        score = len(channels) * 2.0 + len(levels) * 1.5 + min(len(in_window), 10) * 0.2
        clusters.append(
            ResonanceCluster(
                keyword=kw,
                items=in_window,
                distinct_channels=channels,
                distinct_actor_levels=levels,
                resonance_score=round(score, 2),
            )
        )

    clusters.sort(key=lambda c: c.resonance_score, reverse=True)
    return clusters


_DOMESTIC_PRIMARY_DOMAINS = (
    "gov.cn",
    "news.cn",
    "xinhuanet.com",
    "people.com.cn",
    "cctv.com",
    "thepaper.cn",
    "caixin.com",
    "chinanews.com.cn",
)


class RuleBasedTopicScorer:
    """Deterministic fallback scorer prioritizing livelihood, governance, and domestic primary sources."""

    def score(self, cluster: ResonanceCluster) -> float:
        bonus = 0.0
        if Channel.GOV in cluster.distinct_channels:
            bonus += 2.0
        if ActorLevel.CENTRAL_GOV in cluster.distinct_actor_levels or ActorLevel.LOCAL_GOV in cluster.distinct_actor_levels:
            bonus += 1.5
        if any(any(dom in (it.url or "").lower() for dom in _DOMESTIC_PRIMARY_DOMAINS) for it in cluster.items):
            bonus += 1.0
        return round(cluster.resonance_score + bonus, 2)


_SHORTLIST_NOISE_RE = re.compile(
    r"(抽奖转发|明星八卦|粉丝控评|带货秒杀|恋情曝光|官宣分手|皮肤返场|抽卡概率|剧透预警|综艺首播|粉丝应援)"
)
_ROUTINE_MEETING_RE = re.compile(
    r"(举办.{0,16}(?:研讨会|座谈会|培训班|宣讲会|论坛|年会)|"
    r"(?:主持)?召开.{0,14}(?:学习|传达|部署|动员|视频|座谈|推进|专题)会|"
    r"(?:工作会议|联席会议|全体会议)(?:在.{1,4})?(?:召开|举行)|"
    r"党组(?:召开|学习|传达|部署)|(?:学习贯彻|传达学习).{0,22}精神|"
    r"(?:战略经济|宏观经济政策)对话(?:成功)?(?:召开|举行)|"
    r"开展.{0,10}调研考察|会见.{0,12}(?:一行|代表团)|出席.{0,12}(?:开幕式|闭幕式|峰会|论坛)|"
    r"致贺信|致慰问信|表彰大会|"
    r"开展.{0,16}(?:逆回购|正回购)操作|人民币(?:对美元)?汇率中间价报|"
    r"国内成品油价格不作调整|成品油调价搁浅)"
)
_CEREMONY_MEMORIAL_RE = re.compile(
    r"(?:国家公祭日|公祭日|公祭|悼念|死难者|烈士纪念|纪念活动|缅怀|哀悼|祭奠)"
)
_SUBSTANTIVE_POLICY_RE = re.compile(
    r"(印发|施行|出台|修订|处罚|通报|调查组|典型案例|标准|补贴|增长\d|下降\d|遇难|事故|挂牌督办|并购|收购|采样|降息|降准|LPR|下调利率|上调利率)"
)
_PUBLIC_INTEREST_RE = re.compile(
    r"(通报|典型案例|条例|国标|新规|监管|调查组|事故|遇难|判决|裁定|预算|决算|补贴|医保|社保|养老|教育|高校|招生|物业|拆迁|违约|抽检|食品安全|芯片|并购|关税|利率|央行|最高法|最高检)"
)
_DEEP_DIVE_SIGNAL_RE = re.compile(
    r"(财政|地方债|税收|转移支付|预算|决算|人口|老龄化|出生率|延退|延迟退休|医保|社保|养老|警力|校园安全|"
    r"产业链|供应链|产能|基建|铁路|隧道|电网|能源|核电|光伏|芯片|半导体|航天|气候|降水|粮食|"
    r"白皮书|统计公报|研报|研究报告|年报|裁判文书|工业利润|外资|关税|跨国|海外|越南|日本|韩国|美国|欧洲|新加坡|对比|十年|并购)"
)
_REF_QUANT_SIGNAL_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:%|％|亿元|万元|元|美元|万人|人|名|例|起|倍|个百分点|天|小时|秒|米|公里|吨|套|家|条|项)|"
    r"第[一二三四五六七八九十百\d]+条)"
)
_REF_MULTIPARTY_SIGNAL_RE = re.compile(
    r"(?:回应|答复|通报称|法院认为|判决|裁定|调查组|监管部门|原告|被告|记者核实|公开数据显示|对比|反差|同比|环比)"
)
# Multi-story roundup/digest articles that stuff several unrelated briefs into one post and distort scoring
_ROUNDUP_DIGEST_RE = re.compile(
    r"(?:^(?:地方新闻精选|每日新闻精选|一周新闻精选|国内新闻精选|国际新闻精选|要闻回顾|每日要闻|今日要闻|早报精选|晚报精选)$|"
    r"^(?:商业头条|能源早报|界面晚报|界面早报|直通部委|财经早报|财经晚报|早间新闻|晚间新闻|新闻早班车|新闻晚班车|每日财讯|每日简讯)(?:No\.\d+|\s*[|｜]|$))"
)
# Concrete institutional friction, grassroots absurdity, judicial accountability & livelihood pain points
_CONCRETE_FRICTION_RE = re.compile(
    r"(?:拖欠|延误|停暖|停水|停电|摆拍|冒领|泄题|撞题|重考|违纪|被罚|判赔|索赔|清空|逃跑|遇难|"
    r"挂牌督办|立案调查|整改|缩水|亏损|倒闭|关停|质疑|曝光|投诉|维权|违约|驳回|撤销|退费|"
    r"乱收费|造假|虚假宣传|有偿参观|禁售|配额|不满|争议|收储|强拆|欠薪|退税|加班)"
)
_CLEAN_TOKEN_RE = re.compile(r"[^\u4e00-\u9fffA-Za-z0-9]+")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_COLUMN_PREFIX_RE = re.compile(
    r"^(?:【[^】]{1,12}】|\[[^\]]{1,12}\]|[\u4e00-\u9fffA-Za-z0-9]{2,10}[|｜]\s*)+"
)
_HIGH_RISK_OFFICIAL_ROLE_RE = re.compile(
    r"(?:原副部长|原党组成员|原副省长|原省长|原省委书记|原市委书记|原副书记|原副主席|原副市长|原市长|原厅长|原副厅长|原局长|原副局长|原主任|原副主任|原主席|原董事长|原行长|原总经理|中管干部|副部级|正部级)"
)
_HIGH_RISK_OFFICIAL_ACT_RE = re.compile(
    r"(?:受贿|被提起公诉|被公诉|开除党籍|开除公职|双开|落马|被查|审查调查|贪污|违纪违法|职务犯罪|判处死刑|死缓|无期徒刑)"
)
_FOREIGN_LEADER_TITLE_RE = re.compile(
    r"(?:特朗普|拜登|普京|泽连斯基|内塔尼亚胡|马克龙|莫迪|石破茂|高市早苗|岸田文雄|金正恩)"
)


def detect_platform_compliance_warnings(title: str, body: str = "") -> list[str]:
    """Generic Bilibili personal-account compliance advisories (no case hardcoding)."""
    warnings: list[str] = []
    combined = f"{title or ''}\n{(body or '')[:500]}"
    if _HIGH_RISK_OFFICIAL_ROLE_RE.search(combined) and _HIGH_RISK_OFFICIAL_ACT_RE.search(combined):
        warnings.append("B站高危 · 涉落马官员实名（个人号慎选）")
    if _FOREIGN_LEADER_TITLE_RE.search(title or ""):
        warnings.append("合规提示 · 标题与底栏建议改用机构/国家名")
    return warnings


def _clean_headline_text(raw: str) -> str:
    txt = _HTML_TAG_RE.sub("", raw or "").strip()
    txt = re.sub(r"\s+", " ", txt)
    # Strip trailing wire-service body after "|", unless left side is a short column name (e.g. "商业头条No.155 | ...")
    if " | " in txt:
        head, tail = txt.split(" | ", 1)
        head, tail = head.strip(), tail.strip()
        if re.search(r"(?:早报|晚报|头条|No\.\d+|精选|直通|大局观|深度|观察|快评)$", head, re.IGNORECASE) and len(tail) >= 6:
            txt = tail
        elif len(head) >= 6:
            txt = head
    elif "|" in txt and txt.find("|") >= 8 and len(txt) > 36:
        head = txt.split("|", 1)[0].strip()
        if len(head) >= 6:
            txt = head
    return txt


def _headline_for_item(item: UnifiedItem) -> str:
    if item.title and item.title.strip():
        return _clean_headline_text(item.title)
    first = _clean_headline_text((item.raw_text or "").splitlines()[0])
    for sep in ("。", "！", "？", "；"):
        pos = first.find(sep)
        if 6 <= pos <= 42:
            return first[:pos]
    return first[:42]


def _title_bigrams(text: str) -> set[str]:
    stripped = _COLUMN_PREFIX_RE.sub("", (text or "").strip())
    clean = _CLEAN_TOKEN_RE.sub("", stripped or (text or ""))
    if len(clean) < 2:
        return {clean} if clean else set()
    return {clean[i : i + 2] for i in range(len(clean) - 1)}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _overlap_coeff(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


_LCS_BOILERPLATE_RE = re.compile(
    r"(?:20\d{2}年|\d{1,2}月\d{1,2}日|记者|通报|发布|回应|最新|官方|关于|中国|我国|全国|独家|视频|现场|突发|快讯|"
    r"在北京召开|在京召开|在北京举行|在京举行|召开|举行|工作会议|联席会议|全体会议|会议|党组|学习贯彻|传达学习|精神|公祭|悼念|"
    r"国家发展和改革委员会|国家发展改革委|国家发改委|国家统计局|市场监管总局|工业和信息化部|商务部|财政部|教育部|人社部|住建部|国家卫健委|国家医保局|应急管理部|中国人民银行|最高人民法院|最高人民检察院)"
)


def _normalize_for_lcs(headline: str) -> str:
    """Precompute cleaned non-boilerplate headline prefix for LCS comparison."""
    return _CLEAN_TOKEN_RE.sub("", _LCS_BOILERPLATE_RE.sub("", _COLUMN_PREFIX_RE.sub("", headline or "")))[:64]


def _lcs_span_normalized(s1: str, s2: str) -> int:
    """Length of the longest contiguous substring shared by two pre-normalized headlines."""
    if len(s1) < 3 or len(s2) < 3:
        return 0
    # Dynamic programming over short headlines (<= 64 chars) is sub-millisecond
    prev = [0] * (len(s2) + 1)
    best = 0
    for c1 in s1:
        curr = [0] * (len(s2) + 1)
        for j, c2 in enumerate(s2, start=1):
            if c1 == c2:
                val = prev[j - 1] + 1
                curr[j] = val
                if val > best:
                    best = val
        prev = curr
    return best


def _longest_common_substantive_span(h1: str, h2: str) -> int:
    """Length of the longest contiguous non-boilerplate substring shared by two headlines."""
    return _lcs_span_normalized(_normalize_for_lcs(h1), _normalize_for_lcs(h2))


def _event_similarity_score(
    bg1: set[str],
    ent1: set[str],
    hl1: str,
    bg2: set[str],
    ent2: set[str],
    hl2: str,
    *,
    eff_jaccard: float,
    min_strong_entities: int = 2,
    lcs_s1: Optional[str] = None,
    lcs_s2: Optional[str] = None,
) -> float:
    """Return >0 similarity score if two items/clusters describe the same real-world event, else 0.0."""
    if bg1 and bg2:
        inter_bg = len(bg1 & bg2)
        if inter_bg:
            n1, n2 = len(bg1), len(bg2)
            sim = inter_bg / (n1 + n2 - inter_bg)
            ov = inter_bg / (n1 if n1 < n2 else n2)
        else:
            sim = 0.0
            ov = 0.0
    else:
        sim = 0.0
        ov = 0.0

    shared_ent = len(ent1 & ent2) if (ent1 and ent2) else 0

    # Fast reject before running LCS DP when no branch can possibly match
    if (
        sim < eff_jaccard
        and ov < 0.34
        and not (shared_ent >= 1 and ov >= 0.18)
        and shared_ent < min_strong_entities
    ):
        return 0.0

    s1 = _normalize_for_lcs(hl1) if lcs_s1 is None else lcs_s1
    s2 = _normalize_for_lcs(hl2) if lcs_s2 is None else lcs_s2
    lcs = _lcs_span_normalized(s1, s2)

    if sim >= eff_jaccard:
        return sim + shared_ent * 0.15 + lcs * 0.03
    if ov >= 0.34 and lcs >= 4:
        return ov + lcs * 0.04 + shared_ent * 0.15
    if shared_ent >= 1 and lcs >= 4 and ov >= 0.18:
        # Guard against merging two unrelated press releases that only share one ministry/agency name
        shared_ents = ent1 & ent2
        ent_bgs: set[str] = set()
        for e in shared_ents:
            ent_bgs |= _title_bigrams(e)
        extra_shared = len((bg1 & bg2) - ent_bgs)
        if shared_ent >= 2 or extra_shared >= 1:
            return 0.36 + ov + lcs * 0.03 + shared_ent * 0.12
    if shared_ent >= min_strong_entities and (ov >= 0.18 or lcs >= 3):
        return 0.35 + shared_ent * 0.18 + ov * 0.5
    return 0.0


def _index_add(index: dict[str, list[int]], tokens: Iterable[str], group_idx: int) -> None:
    """Insert group_idx into sorted posting lists for each token (no duplicates)."""
    for tok in tokens:
        posting = index.get(tok)
        if posting is None:
            index[tok] = [group_idx]
        elif not posting or group_idx > posting[-1]:
            posting.append(group_idx)
        else:
            insort(posting, group_idx)


def _collect_active_candidates(
    bg: set[str],
    ents: set[str],
    bg_index: dict[str, list[int]],
    ent_index: dict[str, list[int]],
    min_active_idx: int,
) -> set[int]:
    """Gather candidate group indices sharing at least one bigram or strong entity within the active window."""
    cands: set[int] = set()
    for tok in bg:
        posting = bg_index.get(tok)
        if posting:
            if posting[0] < min_active_idx:
                cut = bisect_left(posting, min_active_idx)
                if cut:
                    del posting[:cut]
            if posting:
                cands.update(posting)
    for tok in ents:
        posting = ent_index.get(tok)
        if posting:
            if posting[0] < min_active_idx:
                cut = bisect_left(posting, min_active_idx)
                if cut:
                    del posting[:cut]
            if posting:
                cands.update(posting)
    return cands


@dataclass
class ShortlistCandidate:
    """Ranked event-level candidate topic produced by the upgraded shortlist funnel."""

    event_id: str
    title: str
    score: float
    recommended_format: Literal["reference", "deep_dive"]
    item_count: int
    distinct_sources: list[str]
    distinct_channels: list[str]
    distinct_actor_levels: list[str]
    has_free_authoritative: bool
    silence_gaps: list[str] = field(default_factory=list)
    sample_links: list[dict[str, str]] = field(default_factory=list)
    items: list[UnifiedItem] = field(default_factory=list)
    editorial_score: Optional[float] = None
    dimension_scores: dict[str, float] = field(default_factory=dict)
    topic_bucket: str = ""
    editor_note: str = ""
    track: Literal["reference", "deep_dive"] = "reference"
    editor_angle: str = ""
    search_keyword: str = ""
    compliance_warnings: list[str] = field(default_factory=list)
    history_match: Optional[dict[str, Any]] = None
    continuity_status: Literal["NEW", "FOLLOWUP_CANDIDATE", "DUPLICATE_SUSPECT"] = "NEW"
    continuity_match: Optional[dict[str, Any]] = None

    def to_summary_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "event_id": self.event_id,
            "title": self.title,
            "score": self.score,
            "track": self.track,
            "recommended_format": self.recommended_format,
            "item_count": self.item_count,
            "distinct_sources": self.distinct_sources,
            "distinct_channels": self.distinct_channels,
            "distinct_actor_levels": self.distinct_actor_levels,
            "has_free_authoritative": self.has_free_authoritative,
            "silence_gaps": self.silence_gaps,
            "sample_links": self.sample_links,
            "continuity_status": self.continuity_status,
        }
        if self.compliance_warnings:
            out["compliance_warnings"] = self.compliance_warnings
        if self.history_match:
            out["history_match"] = self.history_match
        if self.continuity_match:
            out["continuity_match"] = self.continuity_match
        if self.editorial_score is not None:
            out["editorial_score"] = self.editorial_score
        if self.topic_bucket:
            out["topic_bucket"] = self.topic_bucket
        if self.editor_note:
            out["editor_note"] = self.editor_note
        if self.editor_angle:
            out["editor_angle"] = self.editor_angle
        if self.search_keyword:
            out["search_keyword"] = self.search_keyword
        if self.dimension_scores:
            out["dimension_scores"] = self.dimension_scores
        return out


def build_event_shortlist(
    items: Iterable[UnifiedItem],
    *,
    store: Optional[Any] = None,
    track: Literal["reference", "deep_dive"] = "reference",
    window_hours: Optional[int] = None,
    max_age_days: Optional[int] = None,
    title_jaccard: float = 0.28,
    top_k: Optional[int] = None,
    history_index: Optional[Any] = None,
    memory_store: Optional[Any] = None,
    ref_date: Optional[Any] = None,
) -> list[ShortlistCandidate]:
    """Cluster recent items into real-world events (without fixed keyword blind spots) and rank by editorial value."""
    from citeline.investigate.events import detect_silence_gaps, extract_strong_entities
    from citeline.storage.snapshots import SnapshotStore, detect_paywall_text

    eff_top_k = top_k if top_k is not None else (18 if track == "reference" else 8)
    eff_window_hours = window_hours if window_hours is not None else (168 if track == "deep_dive" else 72)
    eff_max_age_days = max_age_days if max_age_days is not None else (45 if track == "deep_dive" else 3)

    cleaned: list[UnifiedItem] = []
    for it in items:
        txt = (it.raw_text or "").strip()
        if len(txt) < 16:
            continue
        if _SHORTLIST_NOISE_RE.search(txt[:300]):
            continue
        raw_hl = (it.title or "").strip() or (txt.splitlines()[0].strip() if txt else "")
        hl = _headline_for_item(it)
        if _ROUNDUP_DIGEST_RE.search(raw_hl) or _ROUNDUP_DIGEST_RE.search(hl):
            continue
        cleaned.append(it)

    if not cleaned:
        return []

    if ref_date is not None:
        anchor_ts = ref_date
    else:
        max_allowed = datetime.now(timezone.utc) + timedelta(days=1)
        valid_dates = [it.published_at for it in cleaned if it.published_at <= max_allowed]
        anchor_ts = max(valid_dates) if valid_dates else max(it.published_at for it in cleaned)
        cleaned = [it for it in cleaned if it.published_at <= max_allowed] or cleaned
    if eff_max_age_days > 0:
        cutoff = anchor_ts - timedelta(days=eff_max_age_days)
        cleaned = [it for it in cleaned if it.published_at >= cutoff]
        if not cleaned:
            return []

    # Deduplicate same-URL articles collected across multiple runs (keep longest raw_text / newest)
    dedup_by_url: dict[str, UnifiedItem] = {}
    for it in cleaned:
        norm_url = (it.url or "").split("#", 1)[0].strip().rstrip("/").lower()
        key = norm_url or it.item_id
        prev = dedup_by_url.get(key)
        if prev is None or (len(it.raw_text or ""), it.published_at) > (len(prev.raw_text or ""), prev.published_at):
            dedup_by_url[key] = it
    cleaned = list(dedup_by_url.values())

    snap_store = SnapshotStore(store.root_dir) if store is not None else None
    ordered = sorted(cleaned, key=lambda x: x.published_at)
    window = timedelta(hours=eff_window_hours)

    # Pass 1: Item-to-cluster assignment using Jaccard + Overlap/LCS + strong proper-entity convergence
    # with inverted-index candidate pruning on title bigrams and strong entities.
    eff_jaccard = max(title_jaccard, 0.34) if track == "deep_dive" else title_jaccard
    min_strong_ents = 3 if track == "deep_dive" else 2
    use_index = eff_jaccard > 0.0 and min_strong_ents >= 1
    # Each group: [anchor_bg, strong_entities_union, anchor_headline, items_list, anchor_lcs_str, anchor_ts]
    groups: list[list[Any]] = []
    p1_bg_index: dict[str, list[int]] = {}
    p1_ent_index: dict[str, list[int]] = {}
    p1_min_active = 0
    for it in ordered:
        hl = _headline_for_item(it)
        bg = _title_bigrams(hl)
        ents = extract_strong_entities(it)
        lcs_s = _normalize_for_lcs(hl)
        it_ts = it.published_at
        while p1_min_active < len(groups) and (it_ts - groups[p1_min_active][5]) > window:
            p1_min_active += 1
        cand_indices: Iterable[int] = (
            _collect_active_candidates(bg, ents, p1_bg_index, p1_ent_index, p1_min_active)
            if use_index
            else range(p1_min_active, len(groups))
        )
        best_idx = -1
        best_sim = 0.0
        for idx in cand_indices:
            g = groups[idx]
            rank_val = _event_similarity_score(
                bg, ents, hl, g[0], g[1], g[2],
                eff_jaccard=eff_jaccard,
                min_strong_entities=min_strong_ents,
                lcs_s1=lcs_s,
                lcs_s2=g[4],
            )
            if rank_val > best_sim or (rank_val > 0.0 and rank_val == best_sim and idx < best_idx):
                best_sim = rank_val
                best_idx = idx
        if best_idx >= 0:
            new_ents = ents - groups[best_idx][1]
            if new_ents:
                groups[best_idx][1] |= new_ents
                if use_index:
                    _index_add(p1_ent_index, new_ents, best_idx)
            groups[best_idx][3].append(it)
        else:
            new_idx = len(groups)
            bg_copy = set(bg)
            ents_copy = set(ents)
            groups.append([bg_copy, ents_copy, hl, [it], lcs_s, it_ts])
            if use_index:
                _index_add(p1_bg_index, bg_copy, new_idx)
                _index_add(p1_ent_index, ents_copy, new_idx)

    # Pass 2: Cluster-level agglomerative merge to eliminate order-dependent splits of multi-angle coverage
    merged_groups: list[list[Any]] = []
    p2_bg_index: dict[str, list[int]] = {}
    p2_ent_index: dict[str, list[int]] = {}
    p2_min_active = 0
    for g in groups:
        g_bg, g_ents, g_hl, g_items, g_lcs, g_ts = g
        while p2_min_active < len(merged_groups) and (g_ts - merged_groups[p2_min_active][5]) > window:
            p2_min_active += 1
        cand_indices = (
            _collect_active_candidates(g_bg, g_ents, p2_bg_index, p2_ent_index, p2_min_active)
            if use_index
            else range(p2_min_active, len(merged_groups))
        )
        target_idx = -1
        best_score = 0.0
        for m_idx in cand_indices:
            m = merged_groups[m_idx]
            sc = _event_similarity_score(
                g_bg, g_ents, g_hl, m[0], m[1], m[2],
                eff_jaccard=eff_jaccard,
                min_strong_entities=min_strong_ents,
                lcs_s1=g_lcs,
                lcs_s2=m[4],
            )
            if sc > best_score or (sc > 0.0 and sc == best_score and m_idx < target_idx):
                best_score = sc
                target_idx = m_idx
        if target_idx >= 0:
            new_bgs = g_bg - merged_groups[target_idx][0]
            if new_bgs:
                merged_groups[target_idx][0] |= new_bgs
                if use_index:
                    _index_add(p2_bg_index, new_bgs, target_idx)
            new_ents = g_ents - merged_groups[target_idx][1]
            if new_ents:
                merged_groups[target_idx][1] |= new_ents
                if use_index:
                    _index_add(p2_ent_index, new_ents, target_idx)
            merged_groups[target_idx][3].extend(g_items)
        else:
            new_idx = len(merged_groups)
            bg_copy = set(g_bg)
            ents_copy = set(g_ents)
            merged_groups.append([bg_copy, ents_copy, g_hl, list(g_items), g_lcs, g_ts])
            if use_index:
                _index_add(p2_bg_index, bg_copy, new_idx)
                _index_add(p2_ent_index, ents_copy, new_idx)
    groups_final = [g[3] for g in merged_groups]

    if track == "deep_dive":
        # Give professional investigative, financial, international, and science media a level starting line
        tier_weight = {
            ActorLevel.CENTRAL_GOV: 2.6,
            ActorLevel.LOCAL_GOV: 2.4,
            ActorLevel.CENTRAL_MEDIA: 2.4,
            ActorLevel.LOCAL_MEDIA: 2.5,
            ActorLevel.COMMERCIAL_MEDIA: 2.5,
            ActorLevel.INDIVIDUAL: 0.3,
        }
    else:
        tier_weight = {
            ActorLevel.CENTRAL_GOV: 3.1,
            ActorLevel.LOCAL_GOV: 2.8,
            ActorLevel.CENTRAL_MEDIA: 2.4,
            ActorLevel.LOCAL_MEDIA: 2.3,
            ActorLevel.COMMERCIAL_MEDIA: 2.1,
            ActorLevel.INDIVIDUAL: 0.6,
        }
    tier_priority = {
        ActorLevel.CENTRAL_GOV: 5,
        ActorLevel.LOCAL_GOV: 4,
        ActorLevel.CENTRAL_MEDIA: 3,
        ActorLevel.LOCAL_MEDIA: 2,
        ActorLevel.COMMERCIAL_MEDIA: 1,
        ActorLevel.INDIVIDUAL: 0,
    }

    candidates: list[ShortlistCandidate] = []
    for g_items in groups_final:
        sources = list(dict.fromkeys(re.sub(r"^(RSSHub-|DailyHot-)", "", it.source_name).strip() for it in g_items))
        channels = sorted({it.channel.value for it in g_items})
        levels = sorted({it.actor_level.value for it in g_items})
        level_enums = {it.actor_level for it in g_items}

        # Pick best headline from highest-authority item
        lead = max(g_items, key=lambda x: (tier_priority.get(x.actor_level, 0), x.published_at.timestamp()))
        title = _headline_for_item(lead)

        # Check whether cluster has at least one free authoritative/institutional source
        auth_levels = (
            ActorLevel.CENTRAL_GOV,
            ActorLevel.LOCAL_GOV,
            ActorLevel.CENTRAL_MEDIA,
            ActorLevel.LOCAL_MEDIA,
            ActorLevel.COMMERCIAL_MEDIA,
        )
        has_free_auth = False
        for it in g_items:
            if it.actor_level in auth_levels:
                snap = snap_store.get_snapshot(it.item_id) if snap_store else None
                is_pw = (snap.paywalled if snap else False) or detect_paywall_text(it.raw_text)
                if not is_pw:
                    has_free_auth = True
                    break

        best_tier = max(tier_weight.get(lv, 0.5) for lv in level_enums)
        convergence = min(len(sources) - 1, 4) * 1.4 + min(len(channels) - 1, 3) * 1.5
        pub_bonus = 1.5 if any(_PUBLIC_INTEREST_RE.search(it.raw_text[:400]) for it in g_items) else 0.0
        deep_bonus = 0.0
        ref_detail_bonus = 0.0
        has_quant = any(
            _REF_QUANT_SIGNAL_RE.search(f"{it.title or ''} {(it.raw_text or '')[:800]}")
            for it in g_items
        )
        has_multiparty = any(
            _REF_MULTIPARTY_SIGNAL_RE.search((it.raw_text or "")[:800])
            for it in g_items
        )
        has_friction = any(
            _CONCRETE_FRICTION_RE.search(f"{_headline_for_item(it)} {(it.raw_text or '')[:700]}")
            for it in g_items
        )
        has_depth_ammo = any(
            re.search(
                r"(?:《[^》]{2,20}(?:法|条例|规定|办法|标准|意见)》|国标|此前|去年|两年前|评论|刊文|专栏|受访|每斤|每天|每月|单月|工资|收入)",
                (it.raw_text or "")[:1000],
            )
            for it in g_items
        )
        max_body_len = max(len((it.raw_text or "").strip()) for it in g_items)
        if track == "deep_dive":
            if any(_DEEP_DIVE_SIGNAL_RE.search(it.raw_text[:600]) for it in g_items):
                deep_bonus += 2.0
            # Reward long-form investigative/analytical reporting over one-line wire flashes
            if any(len(it.raw_text or "") >= 550 for it in g_items):
                deep_bonus += 1.0
            span_hours = (max(it.published_at for it in g_items) - min(it.published_at for it in g_items)).total_seconds() / 3600.0
            if span_hours >= 24.0 or len(sources) >= 2:
                deep_bonus += 0.8
            # Reuse editorial writability signals proven in 《引线简报》 so hollow wire flashes don't outrank real conflicts
            if has_friction:
                deep_bonus += 1.8
            if has_quant:
                deep_bonus += 0.9
            if has_multiparty:
                deep_bonus += 0.8
            if has_depth_ammo:
                deep_bonus += 0.7
            if max_body_len < 160 and not has_quant and not has_multiparty and not has_friction:
                deep_bonus -= 2.5
        else:
            if has_quant:
                ref_detail_bonus += 0.6
            if has_multiparty:
                ref_detail_bonus += 0.4
            if has_friction:
                ref_detail_bonus += 1.2
            if has_depth_ammo:
                ref_detail_bonus += 0.55
            if max_body_len >= 450 and len(sources) >= 2:
                ref_detail_bonus += 0.35
            if max_body_len < 120 and not has_quant and not has_multiparty and not has_friction:
                ref_detail_bonus -= 0.8
        free_bonus = 1.5 if has_free_auth else 0.0
        # Hot-List Fuse: let high-friction grassroots/public-interest hot-list leads surface for corroboration
        is_hotlist_fuse = (
            level_enums == {ActorLevel.INDIVIDUAL}
            and any(_CONCRETE_FRICTION_RE.search(f"{_headline_for_item(it)} {(it.raw_text or '')[:500]}") for it in g_items)
            and (pub_bonus > 0 or any(_REF_QUANT_SIGNAL_RE.search((it.raw_text or "")[:500]) for it in g_items))
        )
        pure_individual_penalty = -1.2 if is_hotlist_fuse else (-4.0 if level_enums == {ActorLevel.INDIVIDUAL} else 0.0)
        # Penalize routine ceremony/seminar/diplomatic-dialogue press releases lacking concrete policy/data deltas
        is_routine = any(
            _ROUTINE_MEETING_RE.search(f"{_headline_for_item(it)} {it.raw_text[:280]}")
            for it in g_items
        ) and not any(
            _SUBSTANTIVE_POLICY_RE.search(it.raw_text[:320]) for it in g_items
        )
        is_memorial = bool(_CEREMONY_MEMORIAL_RE.search(title)) or (
            any(_CEREMONY_MEMORIAL_RE.search(_headline_for_item(it)) for it in g_items[:3])
            and not has_friction
        )
        routine_penalty = 0.0
        if is_routine:
            routine_penalty = -6.5 if track == "deep_dive" else -3.8
        if is_memorial and track == "deep_dive":
            routine_penalty -= 6.5
        recency_adj = 0.0
        if track == "reference":
            latest_ts = max(it.published_at for it in g_items)
            age_hours = max(0.0, (anchor_ts - latest_ts).total_seconds() / 3600.0)
            if age_hours <= 24.0:
                recency_adj = 0.7
            elif age_hours <= 48.0:
                recency_adj = 0.3
            elif age_hours <= 72.0:
                recency_adj = 0.0
            else:
                recency_adj = -1.0

        comp_warnings = detect_platform_compliance_warnings(
            title,
            " ".join((it.raw_text or "")[:300] for it in g_items[:2]),
        )
        hist_match_dict: Optional[dict[str, Any]] = None
        dup_penalty = 0.0
        if history_index is not None:
            try:
                hm = history_index.match_topic(title)
                if hm is not None:
                    hist_match_dict = hm.to_dict()
                    if hm.relation == "duplicate_recent":
                        dup_penalty = -3.8
            except Exception:
                pass

        score = round(
            max(
                0.0,
                best_tier
                + convergence
                + pub_bonus
                + deep_bonus
                + ref_detail_bonus
                + free_bonus
                + pure_individual_penalty
                + routine_penalty
                + recency_adj
                + dup_penalty,
            ),
            2,
        )

        rec_fmt: Literal["reference", "deep_dive"] = (
            "deep_dive"
            if (track == "deep_dive" or (len(g_items) >= 4 and len(level_enums) >= 2 and pub_bonus > 0))
            else "reference"
        )
        eid = hashlib.sha1(f"{title}::{g_items[0].item_id}".encode("utf-8")).hexdigest()[:10]
        sample_links = [
            {
                "source_name": re.sub(r"^(RSSHub-|DailyHot-)", "", it.source_name).strip(),
                "title": _headline_for_item(it),
                "url": it.url,
                "published_at": it.published_at.strftime("%Y-%m-%d"),
            }
            for it in sorted(
                g_items,
                key=lambda x: (tier_priority.get(x.actor_level, 0), x.published_at.timestamp()),
                reverse=True,
            )[:4]
        ]
        gaps = detect_silence_gaps(g_items)
        if is_hotlist_fuse:
            gaps = ["热榜引信：需补采权威一手报道核实", *gaps]
        cont_status: Literal["NEW", "FOLLOWUP_CANDIDATE", "DUPLICATE_SUSPECT"] = "NEW"
        cont_match: Optional[dict[str, Any]] = None
        if memory_store is not None:
            from citeline.memory.recall import classify_continuity

            summary_probe = " ".join(
                str(getattr(it, "summary", "") or getattr(it, "title", "") or "")[:120]
                for it in g_items[:2]
            )
            eff_ref = ref_date or max((it.published_at for it in g_items), default=datetime.now(timezone.utc))
            c_status, c_match = classify_continuity(
                title,
                summary_probe,
                memory_store,
                ref_date=eff_ref,
            )
            cont_status = c_status  # type: ignore[assignment]
            cont_match = c_match

        candidates.append(
            ShortlistCandidate(
                event_id=eid,
                title=title,
                score=score,
                recommended_format=rec_fmt,
                item_count=len(g_items),
                distinct_sources=sources,
                distinct_channels=channels,
                distinct_actor_levels=levels,
                has_free_authoritative=has_free_auth,
                silence_gaps=gaps,
                sample_links=sample_links,
                items=g_items,
                track=track,
                compliance_warnings=comp_warnings,
                history_match=hist_match_dict,
                continuity_status=cont_status,
                continuity_match=cont_match,
            )
        )

    candidates.sort(
        key=lambda c: (
            0
            if (
                c.continuity_status == "DUPLICATE_SUSPECT"
                or (c.history_match and c.history_match.get("relation") == "duplicate_recent")
            )
            else 1,
            c.score,
            c.item_count,
        ),
        reverse=True,
    )
    return candidates[: max(1, eff_top_k)]


def render_shortlist_markdown(
    candidates: list[ShortlistCandidate],
    *,
    generated_at: Optional[datetime] = None,
    recommended_pack: Optional[list[ShortlistCandidate]] = None,
    track: Literal["reference", "deep_dive"] = "reference",
    synthesized_proposals: Optional[list[Any]] = None,
) -> str:
    """Render a concise editorial shortlist Markdown sheet for rapid human topic selection."""
    ts = (generated_at or datetime.now(timezone.utc)).strftime("%Y-%m-%d %H:%M UTC")
    if track == "deep_dive":
        header = f"# Citeline《引线深度》周末专题备选单（{ts}）"
        subtitle = f"共筛出 **{len(candidates)}** 个深度候选议题（按 7 维深度编辑部量表与长周期结构信号排序）："
        pack_title = "## 本期主推与备选周末专题（Top 2）"
    else:
        header = f"# Citeline 备选选题推荐单（引线简报 · {ts}）"
        subtitle = f"共筛出 **{len(candidates)}** 个候选事件（按 8 维编辑部量表与权威印证排序）："
        pack_title = "## 本期推荐跨题材拼盘（默认 6 条 · 5–7 条跨题材拼盘）"

    lines = [
        header,
        "",
        subtitle,
        "",
    ]
    if synthesized_proposals:
        cand_by_id = {c.event_id: c for c in candidates}
        lines.append("## Stage 3 跨条深度提案（可证伪论点 · 对标《睡前消息》）")
        lines.append("")
        for p in synthesized_proposals:
            lines.append(f"### {p.proposal_id}. [{p.topic_bucket}] {p.title}（提案分 `{p.score}`）")
            lines.append(f"- **可证伪核心论点**：{p.thesis}")
            if p.why_deep_dive:
                lines.append(f"- **深度价值**：{p.why_deep_dive}")
            if p.three_angles:
                lines.append(f"- **建议三问切入**：{' ｜ '.join(p.three_angles)}")
            if p.source_event_ids:
                joined = "；".join(
                    f"`{eid}` {cand_by_id[eid].title}" if eid in cand_by_id else f"`{eid}`"
                    for eid in p.source_event_ids
                )
                lines.append(f"- **拼合来源事件**：{joined}")
            lines.append("")
        lines.append("---")
        lines.append("")
    if recommended_pack:
        lines.append(pack_title)
        lines.append("")
        for idx, p in enumerate(recommended_pack, start=1):
            bkt = f"[{p.topic_bucket}] " if p.topic_bucket else ""
            note = f" — {p.editor_note}" if p.editor_note else ""
            role = "（主推）" if (track == "deep_dive" and idx == 1) else ("（备选）" if track == "deep_dive" else "")
            lines.append(f"{idx}. **{bkt}{p.title}**{role}（综合分 `{p.score}`）{note}")
            if p.editor_angle:
                lines.append(f"   - 建议切入论点：{p.editor_angle}")
        lines.append("")
        lines.append("---")
        lines.append("")

    active_cands = [c for c in candidates if c.continuity_status != "DUPLICATE_SUSPECT"]
    dup_cands = [c for c in candidates if c.continuity_status == "DUPLICATE_SUSPECT"]

    if track == "reference" and active_cands:
        _primary_markers = (
            "gov.cn", "sec.gov", "worldbank.org", "imf.org", "oecd.org", "news.ycombinator.com",
            "v2ex.com", "证监会", "财政部", "发改委", "央行", "人民银行", "统计局", "应急管理部",
            "最高法", "最高检", "医保局", "市场监管", "Hacker News", "V2EX", "SEC", "IMF", "World Bank",
        )
        seat_main: list[Any] = []
        seat_pv: list[Any] = []
        for c in active_cands:
            hay = " ".join(c.distinct_sources) + " " + " ".join(lk.get("url", "") for lk in c.sample_links)
            if any(m in hay for m in _primary_markers):
                seat_pv.append(c)
            else:
                seat_main.append(c)
        lines.append("## 双席位速览（主流公共/政经硬新闻 vs 一手公开记录/垂类实务线索）")
        lines.append("")
        lines.append(f"- **主流公共/政经硬新闻席位**（{len(seat_main)} 条）：" + (
            "；".join(f"`{c.title[:18]}`({c.score})" for c in seat_main[:8]) if seat_main else "暂无"
        ))
        lines.append(f"- **一手公开记录/垂类实务席位**（{len(seat_pv)} 条）：" + (
            "；".join(f"`{c.title[:18]}`({c.score})" for c in seat_pv[:8]) if seat_pv else "暂无"
        ))
        lines.append("")
        lines.append("---")
        lines.append("")

    for idx, c in enumerate(active_cands, start=1):
        auth_tag = "含免费权威源" if c.has_free_authoritative else "需补一手免费源"
        fmt_tag = "深度专题 (`deep_dive`)" if c.recommended_format == "deep_dive" else "简报快讯 (`reference`)"
        bkt_tag = f" ｜ **题材桶**：`{c.topic_bucket}`" if c.topic_bucket else ""
        followup_badge = "[续集候选] " if c.continuity_status == "FOLLOWUP_CANDIDATE" else ""
        lines.append(f"## {idx}. {followup_badge}{c.title}")
        if c.continuity_status == "FOLLOWUP_CANDIDATE" and c.continuity_match:
            cm = c.continuity_match
            lines.append(
                f"↳ 往期关联：{cm.get('source_badge', '')}《{cm.get('item_title', '')}》({cm.get('published_at', '')})"
                f"｜上次基线/未决悬念：{cm.get('baseline_or_claim', '')}"
            )
        lines.append(
            f"- **综合评分**：`{c.score}`{bkt_tag} ｜ **建议形态**：{fmt_tag} ｜ **信源状态**：{auth_tag}（{c.item_count} 条 / {len(c.distinct_sources)} 源）"
        )
        if c.editor_angle:
            lines.append(f"- **建议切入论点**：{c.editor_angle}")
        if c.editor_note:
            lines.append(f"- **总编点评**：{c.editor_note}")
        if c.search_keyword:
            lines.append(f"- **检索关键词**：`{c.search_keyword}`")
        if c.dimension_scores:
            top_dims = sorted(c.dimension_scores.items(), key=lambda kv: kv[1], reverse=True)[:3]
            dim_str = " / ".join(f"{k}:{v:g}" for k, v in top_dims)
            lines.append(f"- **核心长板维**：{dim_str}")
        lines.append(f"- **覆盖来源**：{', '.join(c.distinct_sources[:6])}")
        if c.compliance_warnings:
            lines.append(f"- **合规提示**：{'；'.join(c.compliance_warnings)}")
        if c.silence_gaps:
            lines.append(f"- **核查提示**：{'；'.join(c.silence_gaps)}")
        lines.append("- **代表性原文**：")
        for lk in c.sample_links:
            lines.append(f"  - {lk['source_name']}（{lk['published_at']}）：[{lk['title']}]({lk['url']})")
        lines.append("")

    if dup_cands:
        lines.extend(
            [
                "---",
                "",
                "## ⚠️ 疑似冷饭 / 近期已报（默认降权，确有新进展请在 Brief 补 delta_fact 放行）",
                "",
            ]
        )
        for idx, c in enumerate(dup_cands, start=1):
            cm = c.continuity_match or {}
            lines.append(f"{idx}. **{c.title}**（原评分 `{c.score}`）")
            lines.append(
                f"   ↳ 往期关联：{cm.get('source_badge', '')}《{cm.get('item_title', '')}》({cm.get('published_at', '')})"
                f"｜召回分 `{float(cm.get('score') or 0.0):.2f}`｜原因：{cm.get('reason', '近期已报')}"
            )
        lines.append("")

    return "\n".join(lines).strip() + "\n"
