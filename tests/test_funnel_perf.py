"""Performance and exact clustering-equivalence regression tests for funnel.py."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import time
from typing import Any

from citeline.investigate.events import extract_strong_entities
from citeline.investigate.funnel import (
    _ROUNDUP_DIGEST_RE,
    _SHORTLIST_NOISE_RE,
    _event_similarity_score,
    _headline_for_item,
    _normalize_for_lcs,
    _title_bigrams,
    build_event_shortlist,
)
from citeline.schema.models import ActorLevel, Channel, UnifiedItem


def _make_item(
    *,
    idx: int,
    title: str,
    raw_text: str,
    hours_offset: float,
    source_name: str = "澎湃新闻",
    channel: Channel = Channel.NEWS_APP,
    actor_level: ActorLevel = ActorLevel.LOCAL_MEDIA,
) -> UnifiedItem:
    base = datetime(2026, 11, 1, 8, 0, tzinfo=timezone.utc) + timedelta(hours=hours_offset)
    return UnifiedItem.create(
        channel=channel,
        actor_level=actor_level,
        source_name=source_name,
        published_at=base,
        collected_at=base,
        url=f"https://example.com/news/{idx}",
        title=title,
        raw_text=raw_text,
    )


def _bruteforce_cluster_item_ids(
    items: list[UnifiedItem],
    *,
    track: str,
    window_hours: int | None = None,
    max_age_days: int | None = None,
    title_jaccard: float = 0.28,
) -> list[list[str]]:
    """Reference O(N^2) Pass 1 + Pass 2 clustering matching pre-optimization semantics."""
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

    anchor_ts = max(it.published_at for it in cleaned)
    if eff_max_age_days > 0:
        cutoff = anchor_ts - timedelta(days=eff_max_age_days)
        cleaned = [it for it in cleaned if it.published_at >= cutoff]

    dedup_by_url: dict[str, UnifiedItem] = {}
    for it in cleaned:
        norm_url = (it.url or "").split("#", 1)[0].strip().rstrip("/").lower()
        key = norm_url or it.item_id
        prev = dedup_by_url.get(key)
        if prev is None or (len(it.raw_text or ""), it.published_at) > (len(prev.raw_text or ""), prev.published_at):
            dedup_by_url[key] = it
    ordered = sorted(dedup_by_url.values(), key=lambda x: x.published_at)

    window = timedelta(hours=eff_window_hours)
    eff_jaccard = max(title_jaccard, 0.34) if track == "deep_dive" else title_jaccard
    min_strong_ents = 3 if track == "deep_dive" else 2

    groups: list[list[Any]] = []
    for it in ordered:
        hl = _headline_for_item(it)
        bg = _title_bigrams(hl)
        ents = extract_strong_entities(it)
        best_idx = -1
        best_sim = 0.0
        for idx, (g_bg, g_ents, g_hl, g_items) in enumerate(groups):
            if abs(it.published_at - g_items[0].published_at) > window:
                continue
            rank_val = _event_similarity_score(
                bg,
                ents,
                hl,
                g_bg,
                g_ents,
                g_hl,
                eff_jaccard=eff_jaccard,
                min_strong_entities=min_strong_ents,
            )
            if rank_val > best_sim:
                best_sim = rank_val
                best_idx = idx
        if best_idx >= 0:
            groups[best_idx][1] |= ents
            groups[best_idx][3].append(it)
        else:
            groups.append([set(bg), set(ents), hl, [it]])

    merged_groups: list[list[Any]] = []
    for g in groups:
        g_bg, g_ents, g_hl, g_items = g
        g_ts = g_items[0].published_at
        target_idx = -1
        best_score = 0.0
        for m_idx, (m_bg, m_ents, m_hl, m_items) in enumerate(merged_groups):
            if abs(g_ts - m_items[0].published_at) > window:
                continue
            sc = _event_similarity_score(
                g_bg,
                g_ents,
                g_hl,
                m_bg,
                m_ents,
                m_hl,
                eff_jaccard=eff_jaccard,
                min_strong_entities=min_strong_ents,
            )
            if sc > best_score:
                best_score = sc
                target_idx = m_idx
        if target_idx >= 0:
            merged_groups[target_idx][0] |= g_bg
            merged_groups[target_idx][1] |= g_ents
            merged_groups[target_idx][3].extend(g_items)
        else:
            merged_groups.append([set(g_bg), set(g_ents), g_hl, list(g_items)])

    return [[it.item_id for it in g[3]] for g in merged_groups]


def _build_equivalence_corpus() -> list[UnifiedItem]:
    items: list[UnifiedItem] = []
    idx = 0

    # 1. Multi-source Jaccard + Overlap/LCS event within window
    event_specs = [
        (
            "福建沈海高速隧道车辆起火事故国务院安委会挂牌督办",
            "国务院安委会决定对福建沈海高速隧道车辆起火事故查处挂牌督办，要求彻查原因并公开通报。",
            240.0,
            "应急管理部",
            Channel.GOV,
            ActorLevel.CENTRAL_GOV,
        ),
        (
            "福建沈海高速隧道车辆起火事故致多人遇难，调查组已成立",
            "福建省政府成立联合调查组，对福建沈海高速隧道车辆起火事故开展全面调查。",
            243.0,
            "澎湃新闻",
            Channel.NEWS_APP,
            ActorLevel.LOCAL_MEDIA,
        ),
        (
            "沈海高速隧道起火调查进展：伤员救治与交通恢复情况",
            "福建沈海高速隧道车辆起火事故后续进展，涉事车辆核查正在进行。",
            250.0,
            "第一财经",
            Channel.NEWS_APP,
            ActorLevel.COMMERCIAL_MEDIA,
        ),
        # 2. Same event OUTSIDE 72h reference window (must stay separate in reference, merge in 168h deep_dive)
        (
            "福建沈海高速隧道车辆起火事故初步原因公布",
            "调查组通报福建沈海高速隧道车辆起火事故初步原因与责任认定。",
            330.0,
            "新华社",
            Channel.NEWS_APP,
            ActorLevel.CENTRAL_MEDIA,
        ),
        # 3. Pass 2 bridge merge via accumulated strong entities
        (
            "上海市场监管局通报充电宝抽检不合格名单",
            "上海市市场监管局公布《移动电源质量安全抽检规范》专项结果，涉事企业被责令整改。",
            260.0,
            "上海市场监管局",
            Channel.GOV,
            ActorLevel.LOCAL_GOV,
        ),
        (
            "充电宝抽检不合格企业回应：已下架问题批次并启动召回",
            "针对上海市场监管局公布的充电宝抽检结果，涉事厂商发布召回声明。",
            262.0,
            "界面新闻",
            Channel.NEWS_APP,
            ActorLevel.COMMERCIAL_MEDIA,
        ),
        (
            "《移动电源质量安全抽检规范》落地后上海多家商超下架问题批次",
            "记者走访上海多家商超发现，按照《移动电源质量安全抽检规范》要求，多款充电宝已撤柜。",
            265.0,
            "财新网",
            Channel.NEWS_APP,
            ActorLevel.COMMERCIAL_MEDIA,
        ),
        # 4. Two unrelated press releases sharing only one ministry name (must NOT merge)
        (
            "国家发改委印发冷链物流骨干基地建设规划",
            "国家发展和改革委员会发布最新冷链物流建设支持方案，明确财政补贴细则。",
            270.0,
            "国家发改委",
            Channel.GOV,
            ActorLevel.CENTRAL_GOV,
        ),
        (
            "国家发改委公布成品油价格调整机制修订说明",
            "国家发展和改革委员会就成品油定价机制与国际油价联动说明答记者问。",
            271.0,
            "国家发改委",
            Channel.GOV,
            ActorLevel.CENTRAL_GOV,
        ),
        # 5. Tie-breaking case: two earlier identical-similarity groups
        (
            "星辰科技发布季度财报营收同比下降18%",
            "星辰科技公布最新季度财务报告，营收下滑引发投资者广泛关注。",
            280.0,
            "证券时报",
            Channel.NEWS_APP,
            ActorLevel.COMMERCIAL_MEDIA,
        ),
        (
            "银河科技发布季度财报营收同比下降18%",
            "银河科技公布最新季度财务报告，营收下滑引发投资者广泛关注。",
            281.0,
            "证券时报",
            Channel.NEWS_APP,
            ActorLevel.COMMERCIAL_MEDIA,
        ),
        (
            "季度财报营收同比下降18%引发行业普遍担忧",
            "多家科技企业季度财报营收同比下降18%，分析师指出需求放缓。",
            282.0,
            "第一财经",
            Channel.NEWS_APP,
            ActorLevel.COMMERCIAL_MEDIA,
        ),
    ]
    for title, body, hrs, src, ch, lv in event_specs:
        idx += 1
        items.append(
            _make_item(
                idx=idx,
                title=title,
                raw_text=body,
                hours_offset=hrs,
                source_name=src,
                channel=ch,
                actor_level=lv,
            )
        )

    # 6. Background noise + diverse events across 20 days to exercise window expiration
    topics = [
        ("北京", "医保", "异地就医结算"),
        ("广东", "光伏", "产能过剩调整"),
        ("四川", "地震", "应急救援演练"),
        ("浙江", "芯片", "并购重组落地"),
        ("美国", "关税", "半导体出口限制"),
        ("日本", "央行", "利率决议公布"),
        ("江苏", "高校", "招生政策修订"),
        ("甘肃", "财政", "专项债发行统计"),
    ]
    for day in range(20):
        for t_i, (geo, kw, suffix) in enumerate(topics):
            idx += 1
            hrs = day * 24.0 + t_i * 1.5
            items.append(
                _make_item(
                    idx=idx,
                    title=f"{geo}第{day}批{kw}{suffix}最新通报",
                    raw_text=f"{geo}相关部门公布第{day}批{kw}{suffix}执行数据，涉及资金{10 + day}亿元，同比变化明显。",
                    hours_offset=hrs,
                    source_name=f"信源{t_i}",
                )
            )
    return items


def test_event_similarity_score_precomputed_lcs_equivalence() -> None:
    pairs = [
        (
            "福建沈海高速隧道车辆起火事故国务院安委会挂牌督办",
            {"福建", "火灾"},
            "福建沈海高速隧道车辆起火事故致多人遇难，调查组已成立",
            {"福建", "火灾"},
        ),
        (
            "国家发改委印发冷链物流骨干基地建设规划",
            {"国家发改委"},
            "国家发改委公布成品油价格调整机制修订说明",
            {"国家发改委"},
        ),
        (
            "上海《移动电源安全规范》专项抽检通报",
            {"上海", "《移动电源安全规范》", "充电宝"},
            "商超落实《移动电源安全规范》下架多款充电宝产品",
            {"上海", "《移动电源安全规范》", "充电宝"},
        ),
        (
            "完全无关的午饭讨论帖子",
            set(),
            "另一条毫无交集的天气预报快讯",
            set(),
        ),
    ]
    for hl1, ent1, hl2, ent2 in pairs:
        bg1, bg2 = _title_bigrams(hl1), _title_bigrams(hl2)
        s1, s2 = _normalize_for_lcs(hl1), _normalize_for_lcs(hl2)
        for eff_j, min_e in ((0.28, 2), (0.34, 3)):
            sc_plain = _event_similarity_score(
                bg1, ent1, hl1, bg2, ent2, hl2, eff_jaccard=eff_j, min_strong_entities=min_e
            )
            sc_pre = _event_similarity_score(
                bg1,
                ent1,
                hl1,
                bg2,
                ent2,
                hl2,
                eff_jaccard=eff_j,
                min_strong_entities=min_e,
                lcs_s1=s1,
                lcs_s2=s2,
            )
            assert sc_plain == sc_pre


def test_indexed_clustering_matches_bruteforce_exact_reference_and_deep_dive() -> None:
    corpus = _build_equivalence_corpus()
    for track in ("reference", "deep_dive"):
        expected_groups = _bruteforce_cluster_item_ids(corpus, track=track)
        cands = build_event_shortlist(corpus, track=track, top_k=10000)
        actual_groups = [[it.item_id for it in c.items] for c in cands]
        assert sorted(actual_groups) == sorted(expected_groups), f"Cluster mismatch on track={track}"


def test_indexed_clustering_degenerate_zero_jaccard_fallback() -> None:
    corpus = _build_equivalence_corpus()[:12]
    expected_groups = _bruteforce_cluster_item_ids(corpus, track="reference", title_jaccard=0.0)
    cands = build_event_shortlist(corpus, track="reference", title_jaccard=0.0, top_k=10000)
    actual_groups = [[it.item_id for it in c.items] for c in cands]
    assert sorted(actual_groups) == sorted(expected_groups)


def test_funnel_clustering_scales_to_large_archive_within_budget() -> None:
    """3,000 items over 45 days (deep_dive 168h window) must complete in well under 5 seconds."""
    items: list[UnifiedItem] = []
    geos = ("北京", "上海", "广东", "浙江", "江苏", "四川", "福建", "湖北", "美国", "日本", "欧盟", "韩国")
    sectors = ("财政预算", "芯片并购", "医保集采", "光伏产能", "铁路基建", "关税调整", "养老社保", "食品安全")
    verbs = ("通报", "回应", "发布", "调查", "整改", "披露", "起底", "核实")

    # 30 multi-source cluster seeds (3 items each = 90 items)
    idx = 0
    for c_i in range(30):
        geo = geos[c_i % len(geos)]
        sec = sectors[c_i % len(sectors)]
        hrs = (c_i % 40) * 24.0 + 2.0
        for m_i in range(3):
            idx += 1
            items.append(
                _make_item(
                    idx=idx,
                    title=f"2026年{geo}第{c_i}号{sec}专项调查组通报进展（报道{m_i}）",
                    raw_text=(
                        f"{geo}联合调查组通报第{c_i}号{sec}争议事件，涉及金额{120 + c_i}万元，"
                        f"记者核实发现此前第三方报告与调查结论存在明显反差，引发广泛质疑。"
                    )
                    * 3,
                    hours_offset=hrs + m_i * 4.0,
                    source_name=f"权威媒体{m_i}",
                    actor_level=ActorLevel.CENTRAL_GOV if m_i == 0 else ActorLevel.LOCAL_MEDIA,
                )
            )

    # 2,910 diverse singleton items across 45 days sharing occasional common bigrams ("中国", "2026", etc.)
    # while keeping distinct substantive phrases so they form ~2,900 separate clusters (stress-testing indexing).
    vocab_a = (
        "港口", "航运", "锂矿", "稀土", "电网", "核电", "水库", "桥梁", "地铁", "机场",
        "医院", "药企", "农田", "牧场", "渔业", "林区", "煤矿", "油田", "气田", "盐湖",
        "高校", "职教", "学区", "托育", "养老", "医保", "社保", "住房", "物业", "电梯",
        "外卖", "快递", "网约", "货运", "物流", "冷链", "商超", "集市", "文旅", "景区",
    )
    vocab_b = (
        "扩建", "改造", "招标", "验收", "检修", "调度", "扩容", "升级", "试点", "落地",
        "清退", "合并", "重组", "融资", "上市", "退市", "分红", "回购", "减持", "增资",
        "抽检", "复查", "约谈", "处罚", "听证", "复议", "裁决", "调解", "公示", "备案",
        "补贴", "减税", "退税", "贴息", "担保", "授信", "发债", "清欠", "审计", "巡察",
    )
    for s_i in range(2910):
        idx += 1
        geo = geos[s_i % len(geos)]
        va = vocab_a[s_i % len(vocab_a)]
        vb = vocab_b[(s_i // len(vocab_a)) % len(vocab_b)]
        vc = vocab_a[(s_i * 7 + 3) % len(vocab_a)]
        prefix = "中国2026年" if s_i % 4 == 0 else ""
        hrs = (s_i % 1080) * 1.0  # 45 days = 1080 hours
        items.append(
            _make_item(
                idx=idx,
                title=f"{prefix}{geo}{va}与{vc}联合{vb}项目进度编号{s_i:04d}披露",
                raw_text=f"{geo}{va}与{vc}推进{vb}工作，第{s_i:04d}号台账显示指标完成度{s_i % 97}%。",
                hours_offset=hrs,
                source_name=f"资讯源{s_i % 15}",
            )
        )

    assert len(items) == 3000
    t0 = time.perf_counter()
    cands = build_event_shortlist(items, track="deep_dive", top_k=8)
    elapsed = time.perf_counter() - t0

    assert len(cands) == 8
    assert cands[0].item_count >= 3
    assert elapsed < 5.0, f"deep_dive clustering on 3,000 items took {elapsed:.2f}s (budget: 5.0s)"
