"""Offline unit tests for the 100-point Broadcast Script Quality Evaluator."""

from __future__ import annotations

from datetime import datetime

from citeline.produce.script_eval import (
    DimensionScore,
    ScriptEvalReport,
    TopicEvalSummary,
    evaluate_episode_script,
    format_eval_markdown,
)
from citeline.produce.scriptwriter import ChapterSpec, ScriptLine, VideoScript
from citeline.schema.models import CitationSpan, FactClaim, InvestigationBrief, InvestigationDepth


def _make_claim(
    claim_id: str,
    statement: str,
    *,
    depth: InvestigationDepth = InvestigationDepth.L1_TIMELINE,
    event_time: datetime | None = None,
    actor: str = "官方发布",
) -> FactClaim:
    return FactClaim(
        claim_id=claim_id,
        statement=statement,
        depth_level=depth,
        citations=[CitationSpan(item_id="0123456789abcdef0123456789abcdef", char_start=0, char_end=len(statement), quote=statement)],
        event_time=event_time,
        actor=actor,
    )


def _make_line(
    line_id: int,
    chapter_id: str,
    display_text: str,
    *,
    spoken_text: str | None = None,
    claim_id: str | None = None,
    shot_type: str = "editorial_clipping",
    event_time: str | None = None,
) -> ScriptLine:
    spk = spoken_text
    if spk is None:
        spk = (
            display_text.replace("2026年", "二零二六年")
            .replace("0.6%", "百分之0.6")
            .replace("5.3%", "百分之5.3")
            .replace("23.6%", "百分之23.6")
            .replace("5.7%", "百分之5.7")
            .replace("0.3%", "百分之0.3")
            .replace("0.7%", "百分之0.7")
        )
    return ScriptLine(
        line_id=line_id,
        chapter_id=chapter_id,
        claim_id=claim_id,
        display_text=display_text,
        spoken_text=spk,
        shot_type=shot_type,  # type: ignore[arg-type]
        event_time=event_time,
    )


def _dim(report: ScriptEvalReport, key: str) -> DimensionScore:
    for d in report.dimensions:
        if d.key == key:
            return d
    raise AssertionError(f"Dimension {key!r} not found")


def _sample_briefs() -> list[InvestigationBrief]:
    brief_cpi = InvestigationBrief(
        topic_id="t01_cpi",
        title="2026年11月CPI同比上涨0.6%",
        claims=[
            _make_claim(
                "C1",
                "国家统计局数据显示，2026年11月全国居民消费价格同比上涨0.6%，城市上涨0.7%、农村上涨0.6%。",
                depth=InvestigationDepth.L1_TIMELINE,
                event_time=datetime(2026, 11, 30),
                actor="国家统计局",
            ),
            _make_claim(
                "C2",
                "2026年11月鲜菜价格同比下降23.6%，影响CPI下降约0.47个百分点。",
                depth=InvestigationDepth.L3_PUBLIC_DATA,
                event_time=datetime(2026, 11, 30),
                actor="国家统计局",
            ),
            _make_claim(
                "C3",
                "2026年11月全国PPI同比上涨5.3%，环比由上月上涨0.7%转为下降0.3%，总体看消费端价格运行温和。",
                depth=InvestigationDepth.L3_PUBLIC_DATA,
                event_time=datetime(2026, 11, 30),
                actor="国家统计局",
            ),
            _make_claim(
                "C4",
                "10月份全国工业生产者出厂价格同比上涨5.7%，涨幅比上月扩大0.7个百分点。",
                depth=InvestigationDepth.L3_PUBLIC_DATA,
                event_time=datetime(2026, 10, 31),
                actor="国家统计局",
            ),
            _make_claim(
                "C5",
                "国家统计局城市司负责人对2026年11月份CPI和PPI数据进行解读。",
                depth=InvestigationDepth.L1_TIMELINE,
                event_time=datetime(2026, 12, 9),
                actor="国家统计局",
            ),
        ],
    )
    brief_med = InvestigationBrief(
        topic_id="t02_med",
        title="2026年前11个月医保基金预付927亿元",
        claims=[
            _make_claim(
                "M1",
                "2026年1至11月，全国339个统筹地区医保部门累计向定点医药机构预付医保基金927亿元。",
                depth=InvestigationDepth.L3_PUBLIC_DATA,
                event_time=datetime(2026, 11, 30),
                actor="国家医保局",
            ),
            _make_claim(
                "M2",
                "医保基金预付制度建立以来，累计向各定点医药机构预付近2000亿元，有效缓解医院垫资压力。",
                depth=InvestigationDepth.L3_PUBLIC_DATA,
                event_time=datetime(2026, 11, 30),
                actor="国家医保局",
            ),
            _make_claim(
                "M3",
                "医保基金预付制度支持医院更灵活地调配资金，确保患者得到及时有效的治疗，对其良性运营予以保障。",
                depth=InvestigationDepth.L1_TIMELINE,
                actor="国家医保局",
            ),
        ],
    )
    return [brief_cpi, brief_med]


def test_good_broadcast_script_scores_high() -> None:
    briefs = _sample_briefs()
    script = VideoScript(
        topic_id="ep_good",
        title="物价与医保双简报",
        chapters=[
            ChapterSpec(chapter_id="ep_t1", label="一·11月物价", title=briefs[0].title),
            ChapterSpec(chapter_id="ep_t2", label="二·医保预付", title=briefs[1].title),
        ],
        lines=[
            _make_line(0, "ep_t1", "欢迎收看本期参考简报", shot_type="host_center"),
            _make_line(1, "ep_t1", "先看物价最新数据，11月CPI同比上涨0.6%", shot_type="news_photo"),
            _make_line(2, "ep_t1", "国家统计局公布，2026年11月全国居民消费价格同比上涨0.6%", claim_id="C1", event_time="2026-11-30"),
            _make_line(3, "ep_t1", "其中城市上涨0.7%、农村上涨0.6%", claim_id="C1", event_time="2026-11-30"),
            _make_line(4, "ep_t1", "分类别看，11月鲜菜价格同比下降23.6%", claim_id="C2", event_time="2026-11-30"),
            _make_line(5, "ep_t1", "单这一项就拉低CPI约0.47个百分点", claim_id="C2", event_time="2026-11-30"),
            _make_line(6, "ep_t1", "同期全国PPI同比上涨5.3%，环比由涨转降0.3%", claim_id="C3", event_time="2026-11-30"),
            _make_line(7, "ep_t1", "总体来看消费端价格运行依然温和", claim_id="C3", event_time="2026-11-30"),
            _make_line(8, "ep_t2", "再看民生医疗领域，医保预付规模创出新高", shot_type="news_photo"),
            _make_line(9, "ep_t2", "2026年1至11月，全国339个统筹地区预付医保基金927亿元", claim_id="M1", event_time="2026-11-30"),
            _make_line(10, "ep_t2", "自医保基金预付制度建立以来，累计预付已近2000亿元", claim_id="M2", event_time="2026-11-30"),
            _make_line(11, "ep_t2", "官方表示，这笔周转金能直接缓解医院垫资压力", claim_id="M2", event_time="2026-11-30"),
            _make_line(12, "ep_t2", "好的，本期简报就是这些，下期再见", shot_type="host_center"),
        ],
    )

    report = evaluate_episode_script(script, briefs)
    assert isinstance(report, ScriptEvalReport)
    assert len(report.dimensions) == 6
    assert sum(d.max_score for d in report.dimensions) == 100.0
    assert report.total_score >= 85.0
    assert report.grade in ("S", "A")
    assert len(report.topics) == 2
    assert all(isinstance(t, TopicEvalSummary) and t.score >= 85.0 for t in report.topics)

    md = format_eval_markdown(report)
    assert "文稿专业评分" in md
    assert "hook_transition" in md


def test_flawed_baseline_script_scores_below_65() -> None:
    briefs = _sample_briefs()
    script = VideoScript(
        topic_id="ep_flawed",
        title="反面基线示例",
        chapters=[
            ChapterSpec(chapter_id="ep_t1", label="一·CPI", title=briefs[0].title),
            ChapterSpec(chapter_id="ep_t2", label="二·医保", title=briefs[1].title),
        ],
        lines=[
            _make_line(0, "ep_t1", "欢迎收看本期简报", shot_type="host_center"),
            _make_line(1, "ep_t1", "再来看下一条消息", shot_type="news_photo"),
            _make_line(2, "ep_t1", "财经早报｜精准解读物价走势 2026年11月全国居民消费价格最新统计数据正式对外发布", shot_type="news_photo"),
            _make_line(3, "ep_t1", "国家统计局城市司负责人对2026年11月份CPI和PPI数据进行解读", claim_id="C5", spoken_text="国家统计局城市司负责人对2026年11月份CPI和PPI数据进行解读"),
            _make_line(4, "ep_t1", "从公开数据来看", claim_id="C4"),
            _make_line(5, "ep_t1", "10月份全国工业生产者出厂价格同比上涨5.7%", claim_id="C4", spoken_text="10月份全国工业生产者出厂价格同比上涨5.7%", event_time="2026-10-31"),
            _make_line(6, "ep_t1", "10月份工业生产者出厂价格同比上涨9.9%令人震惊", claim_id="C4", spoken_text="10月份工业生产者出厂价格同比上涨9.9%令人震惊", event_time="2026-10-31"),
            _make_line(7, "ep_t2", "再来看下一条消息", shot_type="news_photo"),
            _make_line(8, "ep_t2", "医保基金预付制度支持医院更灵活地调配资金", claim_id="M3"),
            _make_line(9, "ep_t2", "确保患者得到及时有效的治疗，对其良性运营予以保障", claim_id="M3"),
            _make_line(10, "ep_t2", "从公开数据来看", claim_id="M1"),
            _make_line(11, "ep_t2", "有关负责人表示", claim_id="M1"),
            _make_line(12, "ep_t2", "全国339个统筹地区医保部门预付医保基金", claim_id="M1"),
            _make_line(13, "ep_t2", "好的，本期简报就是这些", shot_type="host_center"),
        ],
    )

    report = evaluate_episode_script(script, briefs)
    assert report.total_score < 65.0
    assert report.grade in ("C", "D")
    assert _dim(report, "hook_transition").score < 14.0
    assert _dim(report, "salience_contrast").score < 14.0
    assert _dim(report, "narrative_structure").score <= 13.0
    assert _dim(report, "temporal_coherence").score <= 8.0
    assert _dim(report, "broadcast_factuality").score <= 10.5
    assert len(report.top_issues) > 0


def test_dimension_hook_transition_flags_boilerplate_prefix_and_long_lead() -> None:
    b1 = InvestigationBrief(
        topic_id="t1",
        title="能源早报｜风电装机突破5亿千瓦",
        claims=[_make_claim("C1", "全国风电装机规模突破5亿千瓦，发电量同比增长12%。")],
    )
    b2 = InvestigationBrief(
        topic_id="t2",
        title="精准施策稳就业 各地出台高校毕业生补贴",
        claims=[_make_claim("C1", "多地宣布向高校毕业生发放最高3000元求职补贴。")],
    )
    script = VideoScript(
        topic_id="ep_hook",
        title="测试导语",
        chapters=[
            ChapterSpec(chapter_id="ep_t1", label="一·风电", title=b1.title),
            ChapterSpec(chapter_id="ep_t2", label="二·就业", title=b2.title),
        ],
        lines=[
            _make_line(0, "ep_t1", "再来看下一条消息", shot_type="news_photo"),
            _make_line(1, "ep_t1", "能源早报｜这是一条超过三十个字非常冗长而且带有媒体栏目头的开场导语测试句", shot_type="news_photo"),
            _make_line(2, "ep_t1", "全国风电装机规模突破5亿千瓦，发电量同比增长12%", claim_id="C1"),
            _make_line(3, "ep_t2", "再来看下一条消息", shot_type="news_photo"),
            _make_line(4, "ep_t2", "精准施策稳就业 各地出台高校毕业生补贴", shot_type="news_photo"),
            _make_line(5, "ep_t2", "多地宣布向高校毕业生发放最高3000元求职补贴", claim_id="C1"),
        ],
    )
    rep = evaluate_episode_script(script, [b1, b2])
    d = _dim(rep, "hook_transition")
    assert d.score <= 13.0
    joined = "\n".join(d.issues)
    assert "套话转场" in joined
    assert "媒体栏目头" in joined
    assert "双栏空格" in joined
    assert "过长" in joined


def test_dimension_temporal_coherence_allows_comparative_context_and_flags_stale() -> None:
    brief = InvestigationBrief(
        topic_id="t_time",
        title="2026年11月工业增加值增长5.4%",
        claims=[
            _make_claim("C1", "2026年11月全国工业增加值同比增长5.4%，比10月加快0.3个百分点。", event_time=datetime(2026, 11, 30)),
            _make_claim("C2", "10月份全国工业增加值同比增长5.1%。", event_time=datetime(2026, 10, 31)),
        ],
    )
    # Comparative reference inside current-period claim should pass with full score
    good_script = VideoScript(
        topic_id="s_good_time",
        title=brief.title,
        chapters=[ChapterSpec(chapter_id="ch1", label="一·工业", title=brief.title)],
        lines=[
            _make_line(0, "ch1", "11月工业增加值增长5.4%", shot_type="news_photo"),
            _make_line(1, "ch1", "2026年11月全国工业增加值同比增长5.4%，比10月加快0.3个百分点", claim_id="C1", event_time="2026-11-30"),
        ],
    )
    assert _dim(evaluate_episode_script(good_script, [brief]), "temporal_coherence").score == 10.0

    # Emitting 10月份 as standalone main content should be penalized
    stale_script = VideoScript(
        topic_id="s_stale_time",
        title=brief.title,
        chapters=[ChapterSpec(chapter_id="ch1", label="一·工业", title=brief.title)],
        lines=[
            _make_line(0, "ch1", "11月工业增加值增长5.4%", shot_type="news_photo"),
            _make_line(1, "ch1", "10月份全国工业增加值同比增长5.1%", claim_id="C2", event_time="2026-10-31"),
        ],
    )
    stale_dim = _dim(evaluate_episode_script(stale_script, [brief]), "temporal_coherence")
    assert stale_dim.score <= 6.0
    assert any("过时 10月" in iss for iss in stale_dim.issues)


def test_dimension_conciseness_and_broadcast_factuality_edge_cases() -> None:
    brief = InvestigationBrief(
        topic_id="t_dedup",
        title="某培训机构考前密卷被指与真题重合",
        claims=[
            _make_claim("C1", "多名考生发帖称，某机构考前发放的加密题库与本次电工类笔试真题高度重合。"),
            _make_claim("C2", "考生称该机构考前加密题库部分题干与本次电工类笔试真题完全一致。"),
            _make_claim("C3", "有关部门回应称已介入调查，旨在持续提升考试安全专业化水平并予以保障。"),
        ],
    )
    script = VideoScript(
        topic_id="s_dedup",
        title=brief.title,
        chapters=[ChapterSpec(chapter_id="ch1", label="一·考题", title=brief.title)],
        lines=[
            _make_line(0, "ch1", "多名考生发帖称", claim_id="C1"),
            _make_line(1, "ch1", "某机构考前发放的加密题库与本次电工类笔试真题高度重合", claim_id="C1"),
            _make_line(2, "ch1", "某机构考前发放的加密题库与本次电工类笔试真题完全一致", claim_id="C2"),
            _make_line(3, "ch1", "有关部门回应称", claim_id="C3"),
            _make_line(4, "ch1", "已介入调查，旨在提升专业化水平并予以保障", claim_id="C3"),
            _make_line(5, "ch1", "2026年涉案金额高达888万元", claim_id="C3", spoken_text="2026年涉案金额高达888万元"),
        ],
    )
    rep = evaluate_episode_script(script, [brief])
    d_conc = _dim(rep, "conciseness_dedup")
    d_fact = _dim(rep, "broadcast_factuality")
    assert d_conc.score < 12.0
    assert any("重复" in iss for iss in d_conc.issues)
    assert any("公文套话" in iss for iss in d_conc.issues)
    assert d_fact.score < 10.0
    assert any("悬空引语" in iss for iss in d_fact.issues)
    assert any("疑似未锚定数字" in iss for iss in d_fact.issues)
    assert any("spoken_text" in iss for iss in d_fact.issues)


def test_single_topic_and_empty_briefs_graceful() -> None:
    brief = _sample_briefs()[0]
    script = VideoScript(
        topic_id="single_ep",
        title=brief.title,
        chapters=[
            ChapterSpec(chapter_id="ch_hire", label="事件起因", title="事件起因"),
            ChapterSpec(chapter_id="ch_l3", label="公开数据", title="公开数据"),
        ],
        lines=[
            _make_line(0, "ch_hire", "欢迎收看本期简报", shot_type="host_center"),
            _make_line(1, "ch_hire", "2026年11月全国居民消费价格同比上涨0.6%", claim_id="C1", event_time="2026-11-30"),
            _make_line(2, "ch_l3", "11月鲜菜价格同比下降23.6%，影响CPI下降约0.47个百分点", claim_id="C2", event_time="2026-11-30"),
            _make_line(3, "ch_l3", "总体来看全国PPI环比转为下降0.3%，消费端运行温和", claim_id="C3", event_time="2026-11-30"),
        ],
    )
    rep_single = evaluate_episode_script(script, [brief])
    assert len(rep_single.topics) == 1
    assert rep_single.total_score >= 80.0

    rep_empty = evaluate_episode_script(script, [])
    assert isinstance(rep_empty, ScriptEvalReport)
    assert 0.0 <= rep_empty.total_score <= 100.0


def test_ai_cliche_redline_and_long_depth_story_budget() -> None:
    q1 = "涉事企业单月猪胴体销量达426万公斤，折算约21万头生猪。"
    q2 = "按现行《生猪屠宰管理条例》，待宰静养不得少于12小时且实行一猪一标机制。"
    q3 = "当地媒体此前宣传云智眼平台已实现100%纳管，宣称“监管无盲区，值守不断档”。"
    brief = InvestigationBrief(
        topic_id="t_depth",
        title="某市生猪屠宰监管漏洞调查",
        depth_ammo_summary=["制度/法规条款", "历史/同类对照", "权威媒体评论切片"],
        claims=[
            FactClaim(
                claim_id="C1",
                statement=q1,
                depth_level=InvestigationDepth.L1_TIMELINE,
                evidence_role="core_fact",
                citations=[CitationSpan(item_id="0123456789abcdef0123456789abcdef", char_start=0, char_end=len(q1), quote=q1)],
            ),
            FactClaim(
                claim_id="C2",
                statement=q2,
                depth_level=InvestigationDepth.L2_RULES,
                evidence_role="rule_regulation",
                citations=[CitationSpan(item_id="0123456789abcdef0123456789abcdef", char_start=0, char_end=len(q2), quote=q2)],
            ),
            FactClaim(
                claim_id="C3",
                statement=q3,
                depth_level=InvestigationDepth.L1_TIMELINE,
                evidence_role="historical_parallel",
                citations=[CitationSpan(item_id="0123456789abcdef0123456789abcdef", char_start=0, char_end=len(q3), quote=q3)],
            ),
        ],
    )

    # 1. Script with AI cliches & hollow elevation must be heavily penalized
    bad_script = VideoScript(
        topic_id="ep_ai_cliche",
        title=brief.title,
        chapters=[ChapterSpec(chapter_id="ep_t1", label="一·屠宰监管", title=brief.title)],
        lines=[
            _make_line(0, "ep_t1", "下面这条新闻堪称魔幻，涉事企业单月销量达426万公斤", claim_id="C1"),
            _make_line(1, "ep_t1", "颇具讽刺意味的是，此前宣传平台已实现百分之百纳管", claim_id="C3"),
            _make_line(2, "ep_t1", "值得注意的是，食品安全的边界正进一步收紧，官方已介入调查", claim_id="C3"),
        ],
    )
    bad_rep = evaluate_episode_script(bad_script, [brief])
    assert bad_rep.ai_cliche_hits >= 3
    assert bad_rep.de_template_score <= 55.0
    assert any("AI 评价腔" in iss for iss in _dim(bad_rep, "conciseness_dedup").issues)
    assert any("空洞升华" in iss for iss in _dim(bad_rep, "narrative_structure").issues)

    # 2. Clean 500-char deep story with verbatim quote & depth ammo must NOT trigger >360 penalty
    clean_script = VideoScript(
        topic_id="ep_clean_deep",
        title=brief.title,
        chapters=[ChapterSpec(chapter_id="ep_t1", label="一·屠宰监管", title=brief.title)],
        lines=[
            _make_line(0, "ep_t1", "先看一起食品安全暗访调查，涉事企业单月猪胴体销量达426万公斤", claim_id="C1"),
            _make_line(1, "ep_t1", "按行业折算大约对应21万头生猪进入市场流转环节", claim_id="C1"),
            _make_line(2, "ep_t1", "按照现行生猪屠宰管理条例，入场生猪待宰静养不得少于12小时", claim_id="C2"),
            _make_line(3, "ep_t1", "同时日常检疫管理实行一猪一标机制，耳标不得在市场私下流通", claim_id="C2"),
            _make_line(4, "ep_t1", "当地媒体此前公开报道，云智眼平台已实现百分之百全量纳管", claim_id="C3"),
            _make_line(5, "ep_t1", "报道当时还总结了三句话：“监管无盲区，值守不断档”", claim_id="C3"),
            _make_line(6, "ep_t1", "对照此次暗访呈现的现场画面，目前联合调查组已查封现场并回应介入调查", claim_id="C3"),
        ],
    )
    clean_rep = evaluate_episode_script(clean_script, [brief])
    assert clean_rep.ai_cliche_hits == 0
    assert clean_rep.de_template_score == 100.0
    assert clean_rep.depth_ammo_coverage == 1.0
    assert clean_rep.direct_quote_ratio == 1.0
    assert clean_rep.total_score >= 90.0
    assert not any("偏长" in iss for iss in _dim(clean_rep, "conciseness_dedup").issues)


def test_eval_all_issues_and_review_pack_never_truncate_later_chapters(tmp_path) -> None:
    from citeline.produce.scriptwriter import write_review_pack
    from citeline.storage.archive import ArchiveStore

    long_a = "第一章节这是一段刻意写得非常非常长且明显超过三十六个汉字用来触发节奏告警的长句子内容"
    long_b = "第二章节同样刻意写得非常非常长且明显超过三十六个汉字用来确认不会被首章饿死丢弃内容"
    b1 = InvestigationBrief(topic_id="t1", title="第一章主题甲", claims=[_make_claim("C1", "第一章核心事实。")])
    b2 = InvestigationBrief(topic_id="t2", title="第二章主题乙", claims=[_make_claim("C2", "第二章核心事实。")])
    lines = []
    for i in range(6):
        ln = _make_line(i, "ep_t1", f"第{i}句{long_a}。", claim_id="C1")
        ln.tts_group = i
        lines.append(ln)
    for j in range(3):
        ln = _make_line(6 + j, "ep_t2", f"第{j}句{long_b}CCC。", claim_id="C2")
        ln.tts_group = 6 + j
        lines.append(ln)
    script = VideoScript(
        topic_id="ep_no_trunc",
        title="全章告警不截断测试",
        chapters=[
            ChapterSpec(chapter_id="ep_t1", label="第一章", title=b1.title),
            ChapterSpec(chapter_id="ep_t2", label="第二章", title=b2.title),
        ],
        lines=lines,
    )
    rep = evaluate_episode_script(script, [b1, b2])
    rhythm_all = [x for x in rep.all_issues if "分句节奏异常" in x]
    assert len(rhythm_all) >= 9
    assert any("第一章主题甲" in x for x in rep.top_issues)
    assert any("第二章主题乙" in x for x in rep.top_issues)
    assert any("CCC" in p for p in rep.high_risk_pronunciations)

    rp = write_review_pack(
        script,
        [(b1, ArchiveStore(tmp_path / "s1")), (b2, ArchiveStore(tmp_path / "s2"))],
        tmp_path / "review_pack.md",
        eval_report=rep,
    )
    txt = rp.read_text(encoding="utf-8")
    assert "分层全量列出" in txt
    assert "<details>" in txt
    assert txt.count("第二章主题乙") >= 3
    assert "CCC" in txt


def test_eval_blocking_gates_and_non_blocking_review_warnings(tmp_path) -> None:
    from datetime import timezone
    from citeline.schema.models import ActorLevel, Channel, UnifiedItem
    from citeline.storage.archive import ArchiveStore

    store = ArchiveStore(tmp_path / "p02_arch")
    it1 = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.LOCAL_MEDIA,
        source_name="新京报",
        published_at=datetime(2026, 12, 19, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 19, tzinfo=timezone.utc),
        url="https://example.com/a",
        title="报道A",
        raw_text="据新京报报道，这个案件应该是全国首例涉及地方政府管理基金的案件。",
    )
    it2 = UnifiedItem.create(
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.LOCAL_MEDIA,
        source_name="RSSHub-界面新闻中国",
        published_at=datetime(2026, 12, 19, tzinfo=timezone.utc),
        collected_at=datetime(2026, 12, 19, tzinfo=timezone.utc),
        url="https://example.com/b",
        title="报道B",
        raw_text="界面新闻报道，相关数据正在核查中。",
    )
    store.save(it1)
    store.save(it2)
    brief = InvestigationBrief(topic_id="t1", title="门禁分级测试", claims=[_make_claim("C1", "案件详情。")])

    lines = [
        ScriptLine(
            line_id=0, chapter_id="ep_t1", claim_id="C1", tts_group=0, shot_type="editorial_clipping",
            evidence_item_id=it1.item_id, source_name="新京报",
            highlight_quote="这个案件应该是全国首例涉及地方政府管理基金的案件。",
            display_text="界面新闻报道，这是全国首例地方政府管理基金的案件。",
            spoken_text="界面新闻报道，这是全国首例地方政府管理基金的案件。",
        ),
        ScriptLine(
            line_id=1, chapter_id="ep_t1", claim_id="C1", tts_group=0, shot_type="editorial_clipping",
            evidence_item_id=it2.item_id, source_name="知乎热榜",
            display_text="知乎网友称“这段话压根不存在于绑定信源的原始文本当中”。",
            spoken_text="知乎网友称这段话压根不存在于绑定信源的原始文本当中。",
        ),
        ScriptLine(
            line_id=2, chapter_id="ep_t1", claim_id="C1", tts_group=1, shot_type="news_photo",
            evidence_item_id="dead0000000000000000000000000000", source_name="新京报",
            display_text="澎湃新闻报道，该配图绑定了一个根本不存在的归档编号。",
            spoken_text="澎湃新闻报道，该配图绑定了一个根本不存在的归档编号。",
        ),
        ScriptLine(
            line_id=3, chapter_id="ep_t1", claim_id="C1", tts_group=2, shot_type="editorial_clipping",
            evidence_item_id=it1.item_id, source_name="新京报",
            highlight_quote="河南鹤壁这个案件应该是全国首例涉及地方政府管理产业投资基金的案件。",
            display_text="河南鹤壁规定获投企业迁出须承担违约责任。",
            spoken_text="河南鹤壁规定获投企业迁出须承担违约责任。",
        ),
        ScriptLine(
            line_id=4, chapter_id="ep_t1", claim_id="C1", tts_group=2, shot_type="editorial_clipping",
            evidence_item_id=it1.item_id, source_name="新京报",
            highlight_quote="河南鹤壁这个案件应该是全国首例涉及地方政府管理产业投资基金的案件。",
            display_text="清华研究员刘旭认为，这应该是全国首例涉及地方政府管理产业投资基金的案件。",
            spoken_text="清华研究员刘旭认为，这应该是全国首例涉及地方政府管理产业投资基金的案件。",
        ),
    ]
    script = VideoScript(
        topic_id="ep_p02",
        title="门禁测试",
        chapters=[ChapterSpec(chapter_id="ep_t1", label="门禁测试", title=brief.title)],
        lines=lines,
    )
    rep = evaluate_episode_script(script, [brief], stores=[store])
    # 1. Dead code fixed: both 界面新闻 and 澎湃新闻 vs 新京报 mismatch must be caught
    assert any("口播提界面新闻" in iss for iss in rep.all_issues)
    assert any("口播提澎湃新闻" in iss for iss in rep.all_issues)
    # 2. Hard blocking gates
    assert any("同组混绑多信源" in iss for iss in rep.blocking_issues)
    assert any("直接引语未在对应原文命中" in iss for iss in rep.blocking_issues)
    assert any("news_photo绑定信源失联" in iss for iss in rep.blocking_issues)
    # 3. Non-blocking review hints (UGC + sentence-level qualifier hardening; cross-sentence Henan Hebi must NOT false-trigger)
    assert any("弱信源复核提示" in iss for iss in rep.all_issues)
    assert not any("弱信源复核提示" in iss for iss in rep.blocking_issues)
    qual_hits = [iss for iss in rep.all_issues if "口径复核提示" in iss]
    assert len(qual_hits) == 1 and "全国首例" in qual_hits[0]
    assert not any("河南鹤壁" in iss for iss in qual_hits)
    assert not any("口径复核提示" in iss for iss in rep.blocking_issues)


def test_review_pack_excerpt_dedup_quote_boundary_and_multisource(tmp_path) -> None:
    from datetime import timezone
    from citeline.produce.scriptwriter import _locate_source_excerpt, write_review_pack
    from citeline.schema.models import ActorLevel, Channel, UnifiedItem
    from citeline.storage.archive import ArchiveStore

    # 1. Closing quote must never be stranded at the start of the next excerpt
    raw_quote = "前一句结束于此。“买车的时候是鸿蒙智行，出了问题就是江淮汽车。”他写道：下一句解释权责。"
    ex_q = _locate_source_excerpt(raw_quote, "下一句解释权责", highlight_quote=None)
    assert not ex_q.startswith("”"), f"orphan closing quote: {ex_q}"

    # 2. Highlight branch must choose nearest period over distant newline (no header drag-in)
    raw_hl = "大标题一行\n导语内容说明。这是需要高亮的核心句。后文还有其他内容。"
    ex_hl = _locate_source_excerpt(raw_hl, "core", highlight_quote="这是需要高亮的核心句。")
    assert "大标题一行" not in ex_hl
    assert "\n" not in ex_hl
    assert "**这是需要高亮的核心句。**" in ex_hl

    # 3. Same-article non-highlight groups must deduplicate rather than repeating the lead verbatim
    raw_dup = (
        "2020年12月18日，商务部发布公告，对美韩欧征收反倾销税5年，美国214.9%—222.0%，韩国12.5%—24.5%，欧盟14.7%—31.7%。\n"
        "2025年12月19日发起期终复审，2026年12月20日起继续征收5年。"
    )
    used: set[str] = set()
    e1 = _locate_source_excerpt(raw_dup, "2020年实施反倾销税，美国公司214.9%至222.0%，韩国12.5%至24.5%", used_chunks=used)
    e2 = _locate_source_excerpt(raw_dup, "2025年12月发起期终复审，2026年12月继续征收5年", used_chunks=used)
    assert e1 != e2

    # 4. Multi-source tts_group must preserve BOTH citations instead of grp[0]-only drop
    store = ArchiveStore(tmp_path / "p03_arch")
    it1 = UnifiedItem.create(
        channel=Channel.NEWS_APP, actor_level=ActorLevel.LOCAL_MEDIA, source_name="新京报",
        published_at=datetime(2026, 12, 19, tzinfo=timezone.utc), collected_at=datetime(2026, 12, 19, tzinfo=timezone.utc),
        url="https://example.com/1", title="甲", raw_text="新京报消息，甲事件发生于12月19日，涉及金额100万元。",
    )
    it2 = UnifiedItem.create(
        channel=Channel.NEWS_APP, actor_level=ActorLevel.LOCAL_MEDIA, source_name="界面新闻",
        published_at=datetime(2026, 12, 19, tzinfo=timezone.utc), collected_at=datetime(2026, 12, 19, tzinfo=timezone.utc),
        url="https://example.com/2", title="乙", raw_text="界面新闻补充，乙方面回应称正在核查处理中。",
    )
    store.save(it1)
    store.save(it2)
    brief = InvestigationBrief(topic_id="t1", title="多源归因测试", claims=[_make_claim("C1", "测试。")])
    script = VideoScript(
        topic_id="ep_p03",
        title="溯源测试",
        chapters=[ChapterSpec(chapter_id="ep_t1", label="溯源测试", title=brief.title)],
        lines=[
            ScriptLine(
                line_id=0, chapter_id="ep_t1", claim_id="C1", tts_group=0,
                evidence_item_id=it1.item_id, source_name="新京报",
                display_text="甲事件涉及金额100万元。", spoken_text="甲事件涉及金额一百万元。",
            ),
            ScriptLine(
                line_id=1, chapter_id="ep_t1", claim_id="C1", tts_group=0,
                evidence_item_id=it2.item_id, source_name="界面新闻",
                highlight_quote="乙方面回应称正在核查处理中。",
                display_text="乙方面回应称正在核查处理中。", spoken_text="乙方面回应称正在核查处理中。",
            ),
        ],
    )
    rp = write_review_pack(script, [(brief, store)], tmp_path / "review_pack.md")
    txt = rp.read_text(encoding="utf-8")
    assert "[1]" in txt and "[2]" in txt
    assert "新京报" in txt and "界面新闻" in txt
    assert "**乙方面回应称正在核查处理中。**" in txt
