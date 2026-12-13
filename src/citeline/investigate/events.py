"""Zhiwei-style multi-source event clustering, Channel x ActorLevel matrix, and conflict radar."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from citeline.schema.models import ActorLevel, Channel, UnifiedItem

GOVERNANCE_SIGNALS = (
    "引才",
    "编制",
    "聘用",
    "决算",
    "预算",
    "通报",
    "调查组",
    "条例",
    "处罚",
    "违约",
    "抽检",
    "问政",
    "赔偿",
    "公开",
    "补贴",
    "关税",
    "医保",
    "集采",
    "专项债",
    "以旧换新",
    "反垄断",
    "养老金",
    "公积金",
    "退市",
    "算力",
    "碳排放",
    "新能源",
    "化债",
    "征求意见",
)

_BOOK_TITLE_RE = re.compile(r"《([^》]{2,32})》")
_POLICY_CLAUSE_RE = re.compile(
    r"关于(?:印发|进一步|推动|促进|加强|规范|做好|开展|完善|深化|实施)?[《〈]?([\u4e00-\u9fa5A-Za-z0-9]{3,22})[》〉]?(?:的通知|的意见|的公告|的决定|的批复|若干措施|实施方案|工作方案|管理办法|实施细则|行动计划|指导意见)"
)
_POLICY_STRIP_PREFIX_RE = re.compile(r"^(?:20\d{2}年(?:度)?|全国|国家|关于|印发|推动|促进|加强|进一步|深入推进)")
_POLICY_STRIP_SUFFIX_RE = re.compile(r"(?:若干措施|实施方案|工作方案|管理办法|实施细则|行动计划|指导意见|暂行办法|试行|通知|意见|公告|办法|条例)$")
_GOV_ORG_RE = re.compile(
    r"(国家发改委|发改委|国家统计局|市场监管总局|金融监管总局|国家医保局|国家卫健委|最高人民法院|最高法|最高检|"
    r"中国人民银行|央行|美联储|证监会|工信部|商务部|住建部|网信办|公安部|民航局|中科院|国家电网|"
    r"[\u4e00-\u9fa5]{2,6}(?:自治县|县|市|区|省|教育局|财政局|人社局|市场监管局|公安局|国务院|教育部|司法部|人社部|财政部|应急管理部|残联|纪委|警方|法院|检察院))"
)
_GEO_ENTITY_RE = re.compile(
    r"(?:塞尔维亚|俄罗斯|乌克兰|美国|日本|韩国|英国|法国|德国|印度|伊朗|以色列|越南|新加坡|泰国|"
    r"澳大利亚|加拿大|巴西|墨西哥|欧盟|欧洲|中东|俄乌|香港|澳门|台湾|"
    r"北京|上海|天津|重庆|河北|山西|辽宁|吉林|黑龙江|江苏|浙江|安徽|福建|江西|山东|河南|湖北|湖南|广东|海南|四川|贵州|云南|陕西|甘肃|青海|内蒙古|广西|西藏|宁夏|新疆)"
)
_EVENT_ANCHOR_RE = re.compile(
    r"(?:军工厂|爆炸|火灾|地震|坠机|泄题|撞题|重考|停暖|延误供暖|欠薪|化债|加息|降息|关税|充电宝|"
    r"并购|退市|破产|强拆|假国企|伪造公章|捐器官|捐赠器官|有偿参观|禁售|配额|远程清空|两碗米饭|摆拍|冒领|收储|异地就医|抗癌药)"
)
_QUOTED_ENTITY_RE = re.compile(r"[“\"]([^”\"\n]{2,10})[”\"]")
_GENERIC_QUOTED_STOP = frozenset(
    {"高质量发展", "新质生产力", "重大违纪", "以旧换新", "新闻发言人", "有关部门", "工作人员", "一线", "最新"}
)
_ORG_ALIAS_MAP = {
    "国家发展和改革委员会": "国家发改委",
    "国家发展改革委": "国家发改委",
    "发改委": "国家发改委",
    "最高人民法院": "最高法",
    "中国人民银行": "央行",
}
_NOISE_TOKENS = frozenset(
    {"人民政府", "主管部门", "有关部门", "相关部门", "工作人员", "教育部", "自治区", "省市区"}
)
_BAD_PREFIX_RE = re.compile(r"^(?:一直|有关|相关|东西|南北|部分|其他|该|本|各)")


def _normalize_policy_phrase(raw: str) -> str:
    s = _POLICY_STRIP_PREFIX_RE.sub("", (raw or "").strip())
    s = _POLICY_STRIP_SUFFIX_RE.sub("", s).strip("《》〈〉「」“” \t")
    return s


def extract_event_tokens(item: UnifiedItem) -> set[str]:
    """Extract deterministic anchor tokens (location, book titles, policy cores, orgs, governance terms)."""
    tokens: set[str] = set()
    if item.location_hint:
        for part in item.location_hint.split("/"):
            p = part.strip()
            if len(p) >= 2:
                tokens.add(p)

    text = f"{item.title or ''}\n{item.raw_text[:600]}"
    for full_name, canonical in _ORG_ALIAS_MAP.items():
        if full_name in text:
            tokens.add(canonical)

    for title in _BOOK_TITLE_RE.findall(text):
        tokens.add(f"《{title}》")
        core = _normalize_policy_phrase(title)
        if 3 <= len(core) <= 14:
            tokens.add(core)

    for clause in _POLICY_CLAUSE_RE.findall(text):
        core = _normalize_policy_phrase(clause)
        if 3 <= len(core) <= 14:
            tokens.add(core)

    for org in _GOV_ORG_RE.findall(text):
        if org in _NOISE_TOKENS or _BAD_PREFIX_RE.match(org):
            continue
        tokens.add(_ORG_ALIAS_MAP.get(org, org))

    for kw in GOVERNANCE_SIGNALS:
        if kw in text:
            tokens.add(kw)

    return tokens


def extract_strong_entities(item: UnifiedItem) -> set[str]:
    """Extract high-specificity proper entities & event anchors (excluding generic boilerplate words)."""
    entities: set[str] = set()
    headline = (item.title or "").strip() or ((item.raw_text or "").splitlines()[0].strip() if item.raw_text else "")
    lead = f"{headline}\n{(item.raw_text or '')[:260]}"

    for full_name, canonical in _ORG_ALIAS_MAP.items():
        if full_name in lead:
            entities.add(canonical)

    for title in _BOOK_TITLE_RE.findall(lead):
        entities.add(f"《{title}》")
        core = _normalize_policy_phrase(title)
        if 3 <= len(core) <= 14:
            entities.add(core)

    for q in _QUOTED_ENTITY_RE.findall(headline):
        q_clean = q.strip()
        if len(q_clean) >= 2 and q_clean not in _GENERIC_QUOTED_STOP:
            entities.add(q_clean)

    for org in _GOV_ORG_RE.findall(lead):
        if org in _NOISE_TOKENS or _BAD_PREFIX_RE.match(org):
            continue
        entities.add(_ORG_ALIAS_MAP.get(org, org))

    for geo in _GEO_ENTITY_RE.findall(headline):
        entities.add(geo)

    for ev in _EVENT_ANCHOR_RE.findall(headline):
        entities.add(ev)

    return entities


@dataclass
class EventCluster:
    """An aggregated real-world event across channels and actor levels."""

    event_id: str
    title: str
    anchor_tokens: list[str]
    items: list[UnifiedItem]
    earliest_at: datetime
    latest_at: datetime
    matrix: dict[str, dict[str, int]]
    silence_gaps: list[str]
    conflict_score: float
    governance_score: float
    total_score: float


def build_propagation_matrix(items: list[UnifiedItem]) -> dict[str, dict[str, int]]:
    """Build a Channel x ActorLevel count matrix."""
    matrix: dict[str, dict[str, int]] = {
        ch.value: {lv.value: 0 for lv in ActorLevel}
        for ch in Channel
    }
    for item in items:
        matrix[item.channel.value][item.actor_level.value] += 1
    return matrix


_OFFICIAL_MENTION_RE = re.compile(r"(?:情况通报|联合调查组|官方回应|发布通报|政务公开)")


def detect_silence_gaps(items: list[UnifiedItem]) -> list[str]:
    """Identify cross-level voice asymmetries (e.g. grass-roots/media buzz vs official silence)."""
    levels = {it.actor_level for it in items}
    channels = {it.channel for it in items}
    gaps: list[str] = []

    has_public_buzz = bool(
        levels & {ActorLevel.INDIVIDUAL, ActorLevel.COMMERCIAL_MEDIA, ActorLevel.LOCAL_MEDIA}
    )
    has_official = bool(levels & {ActorLevel.LOCAL_GOV, ActorLevel.CENTRAL_GOV})
    mentions_official_notice = any(_OFFICIAL_MENTION_RE.search(it.raw_text[:2000]) for it in items)

    if has_public_buzz and not has_official:
        if mentions_official_notice:
            gaps.append("已有媒体转述官方通报，但尚未归档 .gov.cn 一手原文")
        else:
            gaps.append("民间/媒体发声但官方尚未公开回应（跨层级错位）")
    if has_official and not has_public_buzz:
        gaps.append("仅有官方/央媒通稿，缺少一线现场或当事方视角")
    if len(channels) == 1:
        gaps.append(f"目前仅单一渠道（{next(iter(channels)).value}）覆盖")
    return gaps


def _pick_cluster_title(tokens: set[str], items: list[UnifiedItem]) -> str:
    """Pick a clean human-readable title from the highest-authority item's lead line."""
    # Prefer central_gov / local_gov / central_media / local_media over individual blogs
    priority = {
        ActorLevel.CENTRAL_GOV: 5,
        ActorLevel.LOCAL_GOV: 4,
        ActorLevel.CENTRAL_MEDIA: 3,
        ActorLevel.LOCAL_MEDIA: 2,
        ActorLevel.COMMERCIAL_MEDIA: 1,
        ActorLevel.INDIVIDUAL: 0,
    }
    best_item = max(items, key=lambda it: (priority.get(it.actor_level, 0), -it.published_at.timestamp()))
    first_line = best_item.raw_text.splitlines()[0].strip()
    # Trim at first sentence punctuation if the lead line is a full paragraph
    for sep in ("。", "；", "！", "？"):
        if sep in first_line and first_line.index(sep) <= 32:
            first_line = first_line[: first_line.index(sep)]
            break
    headline = first_line[:28] + ("..." if len(first_line) > 28 else "")

    loc_prefix = ""
    for it in items:
        if it.location_hint:
            leaf = it.location_hint.split("/")[-1].strip()
            if leaf and leaf not in headline:
                loc_prefix = f"{leaf} · "
            break
    return f"{loc_prefix}{headline}" if headline else "未命名事件"


def cluster_events(
    items: list[UnifiedItem],
    *,
    window_days: int = 30,
    min_shared_tokens: int = 2,
) -> list[EventCluster]:
    """Cluster archived items into independent events ranked by conflict & governance value."""
    if not items:
        return []

    ordered = sorted(items, key=lambda x: x.published_at)
    groups: list[tuple[set[str], list[UnifiedItem]]] = []
    window = timedelta(days=window_days)

    for item in ordered:
        tokens = extract_event_tokens(item)
        best_idx = -1
        best_overlap = 0

        for idx, (grp_tokens, grp_items) in enumerate(groups):
            if abs(item.published_at - grp_items[-1].published_at) > window:
                continue
            overlap_tokens = tokens & grp_tokens
            # Specific entity overlap counts stronger than generic governance signals
            specific_overlap = [t for t in overlap_tokens if t not in GOVERNANCE_SIGNALS]
            score = len(overlap_tokens) + len(specific_overlap)
            if len(overlap_tokens) >= min_shared_tokens and score > best_overlap:
                best_overlap = score
                best_idx = idx

        if best_idx >= 0:
            groups[best_idx][0].update(tokens)
            groups[best_idx][1].append(item)
        else:
            groups.append((set(tokens), [item]))

    clusters: list[EventCluster] = []
    for grp_tokens, grp_items in groups:
        channels = {it.channel for it in grp_items}
        levels = {it.actor_level for it in grp_items}
        gov_hits = sum(1 for kw in GOVERNANCE_SIGNALS if kw in grp_tokens)
        silence_gaps = detect_silence_gaps(grp_items)

        # Reward cross-level asymmetry (official silence during media buzz) and multi-day evolution
        span_hours = (grp_items[-1].published_at - grp_items[0].published_at).total_seconds() / 3600.0
        has_mismatch = any("跨层级错位" in g for g in silence_gaps)
        conflict_score = round(
            len(channels) * 1.8
            + len(levels) * 1.5
            + (2.5 if has_mismatch else 0.0)
            + (1.5 if span_hours >= 24 else 0.0),
            2,
        )
        governance_score = round(min(gov_hits, 6) * 1.2 + min(len(grp_items), 8) * 0.3, 2)
        total_score = round(conflict_score + governance_score, 2)

        title = _pick_cluster_title(grp_tokens, grp_items)
        event_id = "evt_" + hashlib.sha256(
            f"{title}|{grp_items[0].item_id}".encode("utf-8")
        ).hexdigest()[:10]

        clusters.append(
            EventCluster(
                event_id=event_id,
                title=title,
                anchor_tokens=sorted(grp_tokens)[:8],
                items=grp_items,
                earliest_at=grp_items[0].published_at,
                latest_at=grp_items[-1].published_at,
                matrix=build_propagation_matrix(grp_items),
                silence_gaps=silence_gaps,
                conflict_score=conflict_score,
                governance_score=governance_score,
                total_score=total_score,
            )
        )

    clusters.sort(key=lambda c: c.total_score, reverse=True)
    return clusters
