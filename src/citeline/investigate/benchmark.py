"""Golden topic benchmark sync (from bedtimenews-archive-contents) and quantitative shortlist evaluator."""

from __future__ import annotations

import json
import math
import os
import re
import statistics
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal, Optional

import httpx
import yaml
from pydantic import BaseModel, Field

from citeline.schema.models import ActorLevel, Channel, UnifiedItem

_REPO = "bedtimenews/bedtimenews-archive-contents"
_RANGE_DIR_RE = re.compile(r"^(\d+)-(\d+)$")
_EP_FILE_RE = re.compile(r"^(\d+)\.md$")
_FRONTMATTER_RE = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.DOTALL)

DEFAULT_REFERENCE_BENCHMARK_PATH = Path("data/benchmark/reference_golden_topics.json")

REFERENCE_BUCKETS: tuple[str, ...] = (
    "国际与跨国科技",
    "民生政策",
    "制度张力",
    "司法问责",
    "社会切面",
    "宏观产业",
    "公共安全",
)
NOISE_BUCKET = "例行通稿/噪音"

_NUMERIC_SIGNAL_RE = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:%|％|亿|万|千|百|元|美元|欧元|日元|人|名|例|起|件|家|所|座|条|项|次|岁|年|个月|月|天|日|小时|分钟|秒|米|千米|公里|吨|公斤|斤|倍|成|折|分|级|亩|套|辆|台|个|户|枚|艘|架|名))"
    r"|(?:千亿|百亿|十亿|数亿|上亿|千万|百万|十万|数万|上万|数千|数百|近百|零元|一块钱|一元|两元|半责|一半)"
)
_CONTRAST_SIGNAL_RE = re.compile(
    r"(?:但|却|然而|反而|反差|仅|只有|不到|不足|高达|低于|低至|骤降|骤增|暴跌|暴涨|激增|锐减|"
    r"取消|暂停|停业|关停|撤销|撤回|叫停|否决|拒绝|拒聘|拒赔|拒退|质疑|争议|回应|称|否认|"
    r"通报|调查|立案|起诉|判决|判赔|判处|罚款|处罚|问责|约谈|整改|最严|首次|突破|差距|承担|待解)"
)
_ROUTINE_FLUFF_RE = re.compile(
    r"(?:举办.{0,16}(?:研讨会|座谈会|培训班|宣讲会|论坛|年会)|"
    r"(?:主持)?召开.{0,14}(?:学习|传达|部署|动员|视频|座谈|推进|专题)会|"
    r"开展.{0,10}(?:交流发言|学习贯彻|主题党日|慰问活动)|"
    r"调研考察|抽奖转发|明星八卦|粉丝控评|带货秒杀)"
)

_BUCKET_KEYWORDS: dict[str, tuple[str, ...]] = {
    "公共安全": (
        "火灾", "爆炸", "坍塌", "地震", "遇难", "身亡", "事故", "伤亡", "救援", "逃生",
        "中毒", "溺水", "坠落", "车祸", "肇事", "险情", "台风", "洪涝", "泥石流", "消防",
        "应急", "撞", "失联", "塌方", "矿难",
    ),
    "司法问责": (
        "法院", "最高法", "最高检", "检察", "判例", "判决", "起诉", "公诉", "立案", "审理",
        "终审", "律师", "司法", "维权", "赔偿", "担责", "责任", "被查", "双开", "落马",
        "反腐", "贪污", "受贿", "违纪", "违法", "问责", "处分", "罚款", "处罚", "重罚",
        "约谈", "造假", "抄袭", "舞弊", "考纪", "侵权", "纠纷", "仲裁", "警方", "拘留",
        "刑拘", "批捕", "通报", "调查", "监管",
    ),
    "国际与跨国科技": (
        "美国", "白宫", "特朗普", "欧盟", "欧洲", "英国", "法国", "德国", "日本", "韩国",
        "印度", "俄罗斯", "乌克兰", "以色列", "中东", "越南", "新加坡", "东南亚", "非洲",
        "拉美", "联合国", "世贸", "美联储", "关税", "制裁", "出口管制", "跨国", "海外",
        "出海", "外资", "汇率", "半导体", "芯片", "光刻机", "大模型", "人工智能", "算力",
        "英伟达", "苹果", "特斯拉", "微软", "谷歌", "航天", "卫星", "探测器", "量子",
        "机器人", "自动驾驶", "AI", "WTO", "IMF",
    ),
    "宏观产业": (
        "GDP", "经济", "消费", "社零", "通胀", "CPI", "PPI", "PMI", "就业率", "失业率",
        "财政", "预算", "决算", "地方债", "税收", "央行", "利率", "降息", "降准", "股市",
        "A股", "并购", "IPO", "上市", "财报", "营收", "利润", "亏损", "破产", "裁员",
        "产能", "供应链", "产业链", "新能源", "光伏", "电动车", "汽车", "地产", "房价",
        "楼市", "房企", "银行", "金融", "保险", "能源", "电力", "核电", "高铁", "基建",
        "工业", "制造业", "出口", "进口", "外贸", "电商", "平台", "行业", "市场规模",
        "人类发展指数", "指数", "产业", "企业", "公司",
    ),
    "制度张力": (
        "规定", "条例", "办法", "细则", "标准", "门槛", "审批", "否决权", "一刀切", "形式主义",
        "基层", "考核", "指标", "编制", "公务员", "事业单位", "合同", "履约", "违约", "拒聘",
        "辞退", "加班", "工时", "劳动法", "物业", "业委会", "城管", "交警", "执法", "绿灯",
        "人行道", "收费", "涨价", "取消", "整改", "暂停", "叫停", "质疑", "回应", "规则",
        "制度", "审查", "备案", "资质", "准入", "限购", "限行", "续租", "街道办",
    ),
    "民生政策": (
        "医保", "医疗", "医院", "医生", "药品", "集采", "挂号", "养老", "养老金", "退休",
        "延退", "社保", "公积金", "教育", "学校", "中学", "小学", "高校", "大学", "高考",
        "中考", "招生", "生源", "学费", "生育", "托育", "婚育", "补贴", "津贴", "补助",
        "低保", "住房", "租房", "保障房", "交通", "地铁", "公交", "铁路", "高速", "机票",
        "水电", "燃气", "物价", "食品", "外卖", "快递", "消费者", "退费", "旅游", "景区",
        "假期", "调休", "五部门", "教育部", "卫健委", "人社部", "民政部", "住建部", "发改委",
        "国务院", "下基层",
    ),
    "社会切面": (
        "社区", "居民", "老人", "老龄化", "年轻人", "青年", "大学生", "毕业生", "小学生",
        "中学生", "家长", "儿童", "农村", "县城", "县域", "乡镇", "公益", "慈善", "志愿",
        "面馆", "商户", "小店", "摊贩", "短剧", "网红", "直播", "婚恋", "彩礼", "独居",
        "宠物", "流行", "热议", "现象", "群体", "代际", "职场", "打工人", "外卖员", "网约车",
        "快递员", "文化",
    ),
}

_AUTHORITATIVE_ACTOR_LEVELS = frozenset(
    {"central_gov", "local_gov", "central_media", "local_media"}
)
_AUTHORITATIVE_DOMAINS = (
    "gov.cn",
    "news.cn",
    "xinhuanet.com",
    "people.com.cn",
    "cctv.com",
    "thepaper.cn",
    "chinanews.com.cn",
    "gmw.cn",
    "cyol.com",
    "bjd.com.cn",
    "sznews.com",
    "ycwb.com",
)

# Fallback empirical profile calibrated from 50 synced Reference-Info episodes (#630-#683, n=299)
_DEFAULT_REFERENCE_TASTE_PROFILE: dict[str, Any] = {
    "bucket_shares": {
        "国际与跨国科技": 0.10,
        "民生政策": 0.22,
        "制度张力": 0.08,
        "司法问责": 0.08,
        "社会切面": 0.34,
        "宏观产业": 0.16,
        "公共安全": 0.02,
    },
    "numeric_signal_ratio": 0.30,
    "contrast_signal_ratio": 0.25,
}


class BenchmarkTopic(BaseModel):
    """One verified golden news topic extracted from Reference-Info or Bedtime News."""

    topic_key: str
    show_type: Literal["reference", "main"]
    episode_num: int
    episode_title: str
    date: str = ""
    summary: str


class BenchmarkDataset(BaseModel):
    """Cached local golden benchmark dataset."""

    synced_at: str
    repo: str = _REPO
    reference_episodes: int = 0
    main_episodes: int = 0
    topics: list[BenchmarkTopic] = Field(default_factory=list)


def parse_archive_frontmatter(
    md_text: str,
    *,
    show_type: Literal["reference", "main"],
    episode_num: int,
) -> list[BenchmarkTopic]:
    """Extract per-story golden topics from an archive Markdown file's YAML frontmatter."""
    m = _FRONTMATTER_RE.match(md_text or "")
    if not m:
        return []
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except Exception:
        return []
    if not isinstance(meta, dict):
        return []
    ep_title = str(meta.get("title") or "").strip()
    desc = str(meta.get("description") or "").strip()
    raw_date = meta.get("date") or meta.get("dateCreated") or ""
    date_str = str(raw_date)[:10] if raw_date else ""

    # Split description by Chinese sentence boundaries into distinct news stories
    segments: list[str] = []
    if desc:
        for seg in re.split(r"[。！？]\s*", desc):
            s = seg.strip()
            if len(s) >= 12:
                segments.append(s)
    if not segments and ep_title:
        # Fallback: split title after 】 by ；
        clean_t = re.sub(r"^【[^】]+】\s*", "", ep_title)
        for seg in re.split(r"[；;]\s*", clean_t):
            s = seg.strip()
            if len(s) >= 4:
                segments.append(s)

    out: list[BenchmarkTopic] = []
    for idx, seg in enumerate(segments, start=1):
        out.append(
            BenchmarkTopic(
                topic_key=f"{show_type}_{episode_num}_{idx}",
                show_type=show_type,
                episode_num=episode_num,
                episode_title=ep_title,
                date=date_str,
                summary=seg,
            )
        )
    return out


def _detect_proxy() -> Optional[str]:
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "CITELINE_PROXY"):
        val = os.getenv(key, "").strip()
        if val:
            return val
    return None


def _list_latest_episode_paths(
    client: httpx.Client,
    show_dir: str,
    count: int,
) -> list[tuple[int, str]]:
    if count <= 0:
        return []
    r = client.get(f"https://api.github.com/repos/{_REPO}/contents/{show_dir}")
    r.raise_for_status()
    range_dirs: list[tuple[int, str]] = []
    for entry in r.json():
        if entry.get("type") != "dir":
            continue
        m = _RANGE_DIR_RE.match(entry.get("name", ""))
        if m:
            range_dirs.append((int(m.group(1)), entry["name"]))
    range_dirs.sort(key=lambda x: x[0], reverse=True)

    collected: list[tuple[int, str]] = []
    for _, dname in range_dirs:
        if len(collected) >= count:
            break
        r2 = client.get(f"https://api.github.com/repos/{_REPO}/contents/{show_dir}/{dname}")
        if r2.status_code != 200:
            continue
        ep_files: list[tuple[int, str]] = []
        for fentry in r2.json():
            fm = _EP_FILE_RE.match(fentry.get("name", ""))
            if fm:
                ep_files.append((int(fm.group(1)), f"{show_dir}/{dname}/{fentry['name']}"))
        ep_files.sort(key=lambda x: x[0], reverse=True)
        for ep_num, rel_path in ep_files:
            collected.append((ep_num, rel_path))
            if len(collected) >= count:
                break
    return collected


def sync_benchmark_topics(
    out_json: Path,
    *,
    reference_count: int = 40,
    main_count: int = 20,
    proxy: Optional[str] = None,
    timeout_s: float = 15.0,
) -> BenchmarkDataset:
    """Sync latest Reference-Info and Bedtime News golden topics from GitHub into local JSON."""
    eff_proxy = proxy or _detect_proxy()
    client_kwargs: dict[str, Any] = {"timeout": timeout_s, "follow_redirects": True}
    if eff_proxy:
        client_kwargs["proxy"] = eff_proxy

    topics: list[BenchmarkTopic] = []
    ref_eps = 0
    main_eps = 0

    with httpx.Client(**client_kwargs) as client:
        for show_type, show_dir, cnt in (
            ("reference", "reference", reference_count),
            ("main", "main", main_count),
        ):
            ep_list = _list_latest_episode_paths(client, show_dir, cnt)
            for ep_num, rel_path in ep_list:
                raw_url = f"https://raw.githubusercontent.com/{_REPO}/main/{rel_path}"
                resp = client.get(raw_url)
                if resp.status_code != 200:
                    continue
                parsed = parse_archive_frontmatter(
                    resp.text,
                    show_type=show_type,  # type: ignore[arg-type]
                    episode_num=ep_num,
                )
                if parsed:
                    topics.extend(parsed)
                    if show_type == "reference":
                        ref_eps += 1
                    else:
                        main_eps += 1

    dataset = BenchmarkDataset(
        synced_at=datetime.now(timezone.utc).isoformat(),
        reference_episodes=ref_eps,
        main_episodes=main_eps,
        topics=topics,
    )
    out_json.parent.mkdir(parents=True, exist_ok=True)
    out_json.write_text(dataset.model_dump_json(indent=2), encoding="utf-8")
    return dataset


def _benchmark_topic_to_item(topic: BenchmarkTopic, anchor_dt: datetime) -> UnifiedItem:
    return UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.LOCAL_MEDIA,
        source_name=f"Benchmark-{topic.show_type}",
        published_at=anchor_dt,
        collected_at=anchor_dt,
        url=f"https://benchmark.local/{topic.topic_key}",
        title=topic.summary[:40],
        raw_text=topic.summary,
    )


def evaluate_shortlist_against_benchmark(
    dataset: BenchmarkDataset,
    negative_items: list[UnifiedItem],
    *,
    rank_fn: Callable[[list[UnifiedItem], int], list[Any]],
    show_filter: Literal["all", "reference", "main"] = "all",
    sample_positives: int = 12,
    sample_negatives: int = 12,
    top_k: int = 10,
) -> dict[str, Any]:
    """Mix golden benchmark positive topics with real negative/noise items and measure precision & noise leakage."""
    anchor_dt = datetime(2026, 12, 7, 8, 0, tzinfo=timezone.utc)
    if show_filter == "all":
        pool = list(dataset.topics)
    else:
        pool = [t for t in dataset.topics if t.show_type == show_filter]
    pos_topics = pool[:sample_positives]
    pos_items = [_benchmark_topic_to_item(t, anchor_dt) for t in pos_topics]
    pos_urls = {it.url for it in pos_items}

    # Normalize negative item timestamps near anchor_dt so freshness filter doesn't trivially drop them
    neg_items: list[UnifiedItem] = []
    for it in negative_items[:sample_negatives]:
        neg_items.append(
            UnifiedItem.create(
                channel=it.channel,
                actor_level=it.actor_level,
                source_name=it.source_name,
                published_at=anchor_dt,
                collected_at=anchor_dt,
                url=it.url,
                title=it.title,
                raw_text=it.raw_text,
            )
        )

    mixed = pos_items + neg_items
    ranked = rank_fn(mixed, top_k)

    hits = 0
    leaks = 0
    leaked_titles: list[str] = []
    hit_urls: set[str] = set()
    for cand in ranked[:top_k]:
        c_urls = {it.url for it in getattr(cand, "items", [])}
        if c_urls & pos_urls:
            hits += 1
            hit_urls.update(c_urls & pos_urls)
        else:
            leaks += 1
            leaked_titles.append(getattr(cand, "title", "")[:40])

    eval_k = max(1, min(top_k, len(ranked)))
    missed_pos = [t.summary[:40] for t, it in zip(pos_topics, pos_items) if it.url not in hit_urls][:6]
    return {
        "show_filter": show_filter,
        "positives_tested": len(pos_items),
        "negatives_tested": len(neg_items),
        "top_k": eval_k,
        "top_k_hits": hits,
        "top_k_precision": round(hits / eval_k, 3),
        "noise_leak_count": leaks,
        "noise_leak_rate": round(leaks / eval_k, 3),
        "leaked_negatives": leaked_titles,
        "missed_positives_sample": missed_pos,
    }


def sync_reference_benchmark_topics(
    out_json: Path = DEFAULT_REFERENCE_BENCHMARK_PATH,
    *,
    reference_count: int = 50,
    proxy: Optional[str] = None,
    timeout_s: float = 15.0,
) -> BenchmarkDataset:
    """Sync a dedicated Reference-Info (`show_type='reference'`) golden benchmark JSON."""
    return sync_benchmark_topics(
        out_json,
        reference_count=reference_count,
        main_count=0,
        proxy=proxy,
        timeout_s=timeout_s,
    )


def _has_numeric_signal(text: str) -> bool:
    return bool(_NUMERIC_SIGNAL_RE.search(text or ""))


def _has_contrast_signal(text: str) -> bool:
    return bool(_CONTRAST_SIGNAL_RE.search(text or ""))


def _is_routine_fluff_text(text: str) -> bool:
    return bool(_ROUTINE_FLUFF_RE.search(text or ""))


def _infer_reference_bucket(text: str) -> str:
    """Infer a Reference-Info topic bucket purely from generic domain signals."""
    s = (text or "").strip()
    if not s:
        return "社会切面"
    scores: dict[str, int] = {}
    for bucket, keywords in _BUCKET_KEYWORDS.items():
        hits = sum(1 for kw in keywords if kw in s)
        if hits > 0:
            scores[bucket] = hits
    if _is_routine_fluff_text(s) and sum(scores.values()) <= 1:
        return NOISE_BUCKET
    if not scores:
        return "社会切面"
    # Deterministic tie-break using REFERENCE_BUCKETS order
    best_bucket = max(
        REFERENCE_BUCKETS,
        key=lambda b: (scores.get(b, 0), -REFERENCE_BUCKETS.index(b)),
    )
    return best_bucket


def load_reference_golden_examples(
    path: Path = DEFAULT_REFERENCE_BENCHMARK_PATH,
    max_examples: int = 8,
) -> list[str]:
    """Load representative, bucket-diverse concise Reference-Info topic summaries.

    Returns ``[]`` gracefully if ``path`` does not exist or cannot be parsed.
    """
    if max_examples <= 0 or not path:
        return []
    p = Path(path)
    if not p.is_file():
        return []
    try:
        dataset = BenchmarkDataset.model_validate_json(p.read_text(encoding="utf-8"))
    except Exception:
        return []

    ref_topics = [
        t for t in dataset.topics
        if t.show_type == "reference" and (t.summary or "").strip()
    ]
    if not ref_topics:
        return []

    def _clean(s: str) -> str:
        return re.sub(r"\s+", " ", s).strip()[:140]

    scored: list[tuple[float, str, BenchmarkTopic]] = []
    for t in ref_topics:
        txt = _clean(t.summary)
        bucket = _infer_reference_bucket(txt)
        rep_score = 0.0
        if bucket != NOISE_BUCKET:
            rep_score += 1.0
        if _has_numeric_signal(txt):
            rep_score += 2.0
        if _has_contrast_signal(txt):
            rep_score += 1.5
        if 20 <= len(txt) <= 120:
            rep_score += 1.0
        scored.append((rep_score, bucket, t))

    scored.sort(key=lambda x: (x[0], x[2].episode_num), reverse=True)

    selected: list[str] = []
    seen_keys: set[str] = set()
    used_buckets: set[str] = set()
    used_episodes: set[int] = set()

    # Pass 1: one strong representative example per distinct non-noise bucket
    for _, bucket, t in scored:
        if len(selected) >= max_examples:
            break
        if bucket == NOISE_BUCKET or bucket in used_buckets:
            continue
        if t.episode_num in used_episodes and any(
            ep != t.episode_num for _, b2, t2 in scored if b2 == bucket for ep in (t2.episode_num,)
        ):
            continue
        selected.append(_clean(t.summary))
        seen_keys.add(t.topic_key)
        used_buckets.add(bucket)
        used_episodes.add(t.episode_num)

    # Pass 2: fill remaining slots preferring distinct episodes
    for _, bucket, t in scored:
        if len(selected) >= max_examples:
            break
        if t.topic_key in seen_keys or bucket == NOISE_BUCKET:
            continue
        if t.episode_num not in used_episodes:
            selected.append(_clean(t.summary))
            seen_keys.add(t.topic_key)
            used_episodes.add(t.episode_num)

    # Pass 3: final fill if episodes were scarce
    for _, _, t in scored:
        if len(selected) >= max_examples:
            break
        if t.topic_key not in seen_keys:
            selected.append(_clean(t.summary))
            seen_keys.add(t.topic_key)

    return selected


def analyze_reference_taste(dataset: BenchmarkDataset) -> dict[str, Any]:
    """Compute empirical selection-taste statistics over `show_type == 'reference'` topics."""
    ref_topics = [
        t for t in dataset.topics
        if t.show_type == "reference" and (t.summary or "").strip()
    ]
    if not ref_topics:
        return {
            "episodes_count": 0,
            "topics_count": 0,
            "episode_range": {"min": None, "max": None},
            "date_range": {"earliest": "", "latest": ""},
            "stories_per_episode": {
                "min": 0,
                "median": 0.0,
                "mean": 0.0,
                "max": 0,
                "histogram": {},
            },
            "bucket_counts": {b: 0 for b in REFERENCE_BUCKETS},
            "bucket_shares": {b: 0.0 for b in REFERENCE_BUCKETS},
            "numeric_signal_ratio": 0.0,
            "contrast_signal_ratio": 0.0,
            "numeric_or_contrast_ratio": 0.0,
            "avg_summary_length": 0.0,
            "median_summary_length": 0.0,
        }

    ep_groups: dict[int, list[BenchmarkTopic]] = {}
    for t in ref_topics:
        ep_groups.setdefault(t.episode_num, []).append(t)

    per_ep_counts = [len(v) for v in ep_groups.values()]
    hist: dict[str, int] = {}
    for cnt in sorted(per_ep_counts):
        hist[str(cnt)] = hist.get(str(cnt), 0) + 1

    bucket_counts: dict[str, int] = {b: 0 for b in REFERENCE_BUCKETS}
    noise_cnt = 0
    num_hits = 0
    con_hits = 0
    either_hits = 0
    lengths: list[int] = []

    for t in ref_topics:
        s = re.sub(r"\s+", " ", t.summary).strip()
        lengths.append(len(s))
        b = _infer_reference_bucket(s)
        if b in bucket_counts:
            bucket_counts[b] += 1
        else:
            noise_cnt += 1
        has_num = _has_numeric_signal(s)
        has_con = _has_contrast_signal(s)
        if has_num:
            num_hits += 1
        if has_con:
            con_hits += 1
        if has_num or has_con:
            either_hits += 1

    if noise_cnt > 0:
        bucket_counts[NOISE_BUCKET] = noise_cnt

    total = len(ref_topics)
    bucket_shares = {b: round(c / total, 4) for b, c in bucket_counts.items()}
    dates = sorted(d for d in (t.date for t in ref_topics) if d)
    ep_nums = sorted(ep_groups.keys())

    return {
        "episodes_count": len(ep_groups),
        "topics_count": total,
        "episode_range": {"min": ep_nums[0], "max": ep_nums[-1]},
        "date_range": {
            "earliest": dates[0] if dates else "",
            "latest": dates[-1] if dates else "",
        },
        "stories_per_episode": {
            "min": min(per_ep_counts),
            "median": float(statistics.median(per_ep_counts)),
            "mean": round(statistics.mean(per_ep_counts), 2),
            "max": max(per_ep_counts),
            "histogram": hist,
        },
        "bucket_counts": bucket_counts,
        "bucket_shares": bucket_shares,
        "numeric_signal_ratio": round(num_hits / total, 4),
        "contrast_signal_ratio": round(con_hits / total, 4),
        "numeric_or_contrast_ratio": round(either_hits / total, 4),
        "avg_summary_length": round(statistics.mean(lengths), 1),
        "median_summary_length": round(float(statistics.median(lengths)), 1),
    }


def _extract_pack_item(obj: Any) -> dict[str, Any]:
    """Normalize a ShortlistCandidate, UnifiedItem, BenchmarkTopic, or dict for evaluation."""
    if isinstance(obj, dict):
        get = obj.get
    else:
        get = lambda k, default=None: getattr(obj, k, default)

    title = str(get("title") or get("headline") or "").strip()
    summary = str(get("summary") or "").strip()
    snippet = str(get("snippet") or get("raw_text") or "").strip()
    editor_note = str(get("editor_note") or "").strip()
    items = get("items") or []

    item_texts: list[str] = []
    item_sources: set[str] = set()
    item_levels: set[str] = set()
    item_urls: list[str] = []
    if isinstance(items, list):
        for it in items:
            if isinstance(it, dict):
                rt = str(it.get("raw_text") or "").strip()
                sn = str(it.get("source_name") or "").strip()
                al = str(it.get("actor_level") or "").strip()
                ur = str(it.get("url") or "").strip()
            else:
                rt = str(getattr(it, "raw_text", "") or "").strip()
                sn = str(getattr(it, "source_name", "") or "").strip()
                al_raw = getattr(it, "actor_level", "")
                al = str(getattr(al_raw, "value", al_raw) or "").strip()
                ur = str(getattr(it, "url", "") or "").strip()
            if rt:
                item_texts.append(rt)
            if sn:
                item_sources.add(sn)
            if al:
                item_levels.add(al)
            if ur:
                item_urls.append(ur)

    longest_body = max([snippet, summary, *item_texts], key=len, default="")
    combined = " ".join(p for p in (title, editor_note, longest_body) if p).strip()
    snippet_len = max(len(longest_body), len(title))

    raw_sources = get("distinct_sources") or get("sources") or []
    sources_set = {str(s).strip() for s in raw_sources if str(s).strip()} | item_sources
    single_src = str(get("source_name") or "").strip()
    if single_src:
        sources_set.add(single_src)

    raw_levels = get("distinct_actor_levels") or []
    levels_set = {str(getattr(lv, "value", lv)).strip().lower() for lv in raw_levels if lv} | {
        lv.lower() for lv in item_levels
    }
    single_lv = get("actor_level")
    if single_lv:
        levels_set.add(str(getattr(single_lv, "value", single_lv)).strip().lower())

    urls: list[str] = list(item_urls)
    single_url = str(get("url") or "").strip()
    if single_url:
        urls.append(single_url)
    for lk in get("sample_links") or []:
        if isinstance(lk, dict) and lk.get("url"):
            urls.append(str(lk["url"]))

    raw_auth = get("has_free_authoritative")
    if raw_auth is None:
        has_free_auth = bool(levels_set & _AUTHORITATIVE_ACTOR_LEVELS) or any(
            any(dom in u.lower() for dom in _AUTHORITATIVE_DOMAINS) for u in urls
        )
    else:
        has_free_auth = bool(raw_auth)

    item_count_raw = get("item_count")
    try:
        item_count = int(item_count_raw) if item_count_raw is not None else max(len(items), len(sources_set), 1)
    except (TypeError, ValueError):
        item_count = max(len(items), len(sources_set), 1)

    explicit_bucket = str(get("topic_bucket") or "").strip()
    if explicit_bucket in REFERENCE_BUCKETS or explicit_bucket == NOISE_BUCKET:
        bucket = explicit_bucket
    else:
        bucket = _infer_reference_bucket(combined)

    is_fluff = bool(get("is_routine_fluff", False)) or bucket == NOISE_BUCKET or (
        _is_routine_fluff_text(combined) and not _has_numeric_signal(combined)
    )

    return {
        "title": title or summary[:40],
        "combined": combined,
        "snippet_len": snippet_len,
        "topic_bucket": bucket,
        "distinct_sources": sorted(sources_set),
        "item_count": item_count,
        "has_free_authoritative": has_free_auth,
        "is_routine_fluff": is_fluff,
    }


def _cosine_similarity(vec_a: list[float], vec_b: list[float]) -> float:
    dot = sum(a * b for a, b in zip(vec_a, vec_b))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a <= 0.0 or norm_b <= 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def evaluate_reference_shortlist(
    pack: list[Any],
    *,
    golden_topics: Optional[list[BenchmarkTopic]] = None,
    min_count: int = 5,
    max_count: int = 7,
) -> dict[str, Any]:
    """Deterministic 100-point rubric evaluating a Reference-Info shortlist pack across 5 dimensions."""
    items = [_extract_pack_item(obj) for obj in (pack or [])]
    n = len(items)

    # 1. Capacity (20 pts)
    if n == 0:
        cap_score = 0.0
    elif min_count <= n <= max_count:
        cap_score = 20.0
    elif n < min_count:
        cap_score = max(0.0, round(20.0 - (min_count - n) * 6.0, 2))
    else:
        cap_score = max(0.0, round(20.0 - (n - max_count) * 4.0, 2))

    # 2. Bucket diversity (25 pts)
    bucket_counts: dict[str, int] = {}
    noise_count = 0
    for it in items:
        b = it["topic_bucket"]
        if b == NOISE_BUCKET or it["is_routine_fluff"]:
            noise_count += 1
            bucket_counts[NOISE_BUCKET] = bucket_counts.get(NOISE_BUCKET, 0) + 1
        else:
            bucket_counts[b] = bucket_counts.get(b, 0) + 1

    non_noise_counts = {b: c for b, c in bucket_counts.items() if b != NOISE_BUCKET}
    distinct_non_noise = len(non_noise_counts)
    over_concentrated = {b: c for b, c in non_noise_counts.items() if c > 2}

    div_base = {0: 0.0, 1: 6.0, 2: 13.0, 3: 19.0, 4: 23.0}.get(distinct_non_noise, 25.0)
    over_penalty = sum((c - 2) * 4.0 for c in over_concentrated.values())
    noise_penalty = noise_count * 5.0
    div_score = round(max(0.0, min(25.0, div_base - over_penalty - noise_penalty)), 2)

    # 3. Detail density (25 pts)
    density_vals: list[float] = []
    num_hits = 0
    con_hits = 0
    substantive_hits = 0
    thin_fluff_count = 0
    for it in items:
        comb = it["combined"]
        slen = it["snippet_len"]
        has_num = _has_numeric_signal(comb)
        has_con = _has_contrast_signal(comb)
        if has_num:
            num_hits += 1
        if has_con:
            con_hits += 1
        if slen >= 120:
            substantive_hits += 1

        len_pts = 0.40 if slen >= 120 else (0.20 if slen >= 60 else 0.0)
        num_pts = 0.35 if has_num else 0.0
        con_pts = 0.25 if has_con else 0.0
        is_thin_fluff = it["is_routine_fluff"] or (slen < 60 and not has_num and not has_con)
        if is_thin_fluff:
            thin_fluff_count += 1
        fluff_pen = 0.25 if is_thin_fluff else 0.0
        density_vals.append(max(0.0, min(1.0, len_pts + num_pts + con_pts - fluff_pen)))

    detail_score = round((statistics.mean(density_vals) * 25.0) if density_vals else 0.0, 2)

    # 4. Source authority (15 pts)
    auth_vals: list[float] = []
    auth_hits = 0
    multi_src_hits = 0
    for it in items:
        has_auth = it["has_free_authoritative"]
        src_n = len(it["distinct_sources"])
        if has_auth:
            auth_hits += 1
        if src_n >= 2 or it["item_count"] >= 2:
            multi_src_hits += 1
        auth_pts = 0.60 if has_auth else 0.15
        corrob_pts = (
            0.40 if src_n >= 2 else (0.25 if it["item_count"] >= 2 else (0.15 if src_n == 1 else 0.0))
        )
        auth_vals.append(min(1.0, auth_pts + corrob_pts))

    authority_score = round((statistics.mean(auth_vals) * 15.0) if auth_vals else 0.0, 2)

    # 5. Reference alignment (15 pts)
    if golden_topics:
        ref_golden = [t for t in golden_topics if t.show_type == "reference"] or list(golden_topics)
        taste = analyze_reference_taste(
            BenchmarkDataset(
                synced_at="eval",
                reference_episodes=len({t.episode_num for t in ref_golden}),
                topics=ref_golden,
            )
        )
        target_shares = taste["bucket_shares"]
        target_num_ratio = max(0.25, float(taste["numeric_signal_ratio"]))
        target_con_ratio = max(0.35, float(taste["contrast_signal_ratio"]))
    else:
        target_shares = _DEFAULT_REFERENCE_TASTE_PROFILE["bucket_shares"]
        target_num_ratio = _DEFAULT_REFERENCE_TASTE_PROFILE["numeric_signal_ratio"]
        target_con_ratio = _DEFAULT_REFERENCE_TASTE_PROFILE["contrast_signal_ratio"]

    non_noise_total = sum(non_noise_counts.values())
    if non_noise_total > 0:
        pack_vec = [non_noise_counts.get(b, 0) / non_noise_total for b in REFERENCE_BUCKETS]
        target_vec = [float(target_shares.get(b, 0.0)) for b in REFERENCE_BUCKETS]
        bucket_sim = _cosine_similarity(pack_vec, target_vec)
    else:
        bucket_sim = 0.0

    pack_num_ratio = (num_hits / n) if n > 0 else 0.0
    pack_con_ratio = (con_hits / n) if n > 0 else 0.0
    num_align = min(1.0, pack_num_ratio / target_num_ratio) if n > 0 else 0.0
    con_align = min(1.0, pack_con_ratio / target_con_ratio) if n > 0 else 0.0

    align_raw = bucket_sim * 9.0 + num_align * 3.5 + con_align * 2.5 - noise_count * 1.5
    align_score = round(max(0.0, min(15.0, align_raw)), 2)

    total_score = round(cap_score + div_score + detail_score + authority_score + align_score, 1)
    if total_score >= 85.0:
        grade = "A"
    elif total_score >= 75.0:
        grade = "B"
    elif total_score >= 65.0:
        grade = "C"
    else:
        grade = "D"

    recommendations: list[str] = []
    if n < min_count:
        recommendations.append(f"当前仅 {n} 条，建议补充至 {min_count}-{max_count} 条跨题材拼盘。")
    elif n > max_count:
        recommendations.append(f"当前 {n} 条偏多，建议精简至 {min_count}-{max_count} 条。")
    if distinct_non_noise < 4:
        recommendations.append(f"仅覆盖 {distinct_non_noise} 个非噪音题材桶，建议至少覆盖 4 个不同题材桶。")
    if over_concentrated:
        ov_str = "、".join(f"{b}({c}条)" for b, c in over_concentrated.items())
        recommendations.append(f"单桶过于集中：{ov_str}，建议单桶不超过 2 条。")
    if noise_count > 0:
        recommendations.append(f"检测到 {noise_count} 条例行通稿/噪音，应剔除。")
    if n > 0 and thin_fluff_count > 0:
        recommendations.append(f"有 {thin_fluff_count} 条偏薄（缺数字/反差或正文不足），建议替换为高信息密度选题。")
    if n > 0 and (auth_hits / n) < 0.5:
        recommendations.append("权威免费一手信源占比偏低，建议补强部委/央媒/地方党报来源。")

    return {
        "total_score": total_score,
        "max_score": 100,
        "grade": grade,
        "passed": total_score >= 75.0 and (min_count <= n <= max_count),
        "pack_size": n,
        "dimension_scores": {
            "capacity": cap_score,
            "bucket_diversity": div_score,
            "detail_density": detail_score,
            "source_authority": authority_score,
            "reference_alignment": align_score,
        },
        "dimensions": {
            "capacity": {"score": cap_score, "max_score": 20, "pack_size": n, "target_range": [min_count, max_count]},
            "bucket_diversity": {
                "score": div_score,
                "max_score": 25,
                "distinct_non_noise_buckets": distinct_non_noise,
                "over_concentrated_buckets": over_concentrated,
                "noise_count": noise_count,
            },
            "detail_density": {
                "score": detail_score,
                "max_score": 25,
                "numeric_ratio": round(pack_num_ratio, 4),
                "contrast_ratio": round(pack_con_ratio, 4),
                "substantive_snippet_ratio": round(substantive_hits / n, 4) if n > 0 else 0.0,
                "thin_fluff_count": thin_fluff_count,
            },
            "source_authority": {
                "score": authority_score,
                "max_score": 15,
                "authoritative_ratio": round(auth_hits / n, 4) if n > 0 else 0.0,
                "multi_source_ratio": round(multi_src_hits / n, 4) if n > 0 else 0.0,
            },
            "reference_alignment": {
                "score": align_score,
                "max_score": 15,
                "bucket_cosine_similarity": round(bucket_sim, 4),
                "used_golden_topics": bool(golden_topics),
            },
        },
        "diagnostics": {
            "bucket_counts": bucket_counts,
            "avg_snippet_length": round(statistics.mean(it["snippet_len"] for it in items), 1) if items else 0.0,
            "recommendations": recommendations,
        },
    }
