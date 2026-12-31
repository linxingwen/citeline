from __future__ import annotations

from citeline.produce.renderer import _plain_subtitle_len, _split_subtitle_text_safely
from citeline.produce.scriptwriter import _split_subtitle_clauses


def test_renderer_keeps_parenthetical_abbreviations_glued() -> None:
    # Exact yinxian13 sentence 1
    s_pce = "11月美国个人消费支出价格指数（PCE）同比升至3.8%"
    parts = _split_subtitle_text_safely(s_pce, max_plain_chars=24)
    assert parts == [
        "11月美国个人消费支出价格指数（PCE）",
        "同比升至3.8%",
    ]
    assert all(not p.startswith(("（", "(")) for p in parts)
    assert all(_plain_subtitle_len(p) <= 24 for p in parts)

    # ASCII parentheses (PMI)
    s_pmi = "国家统计局最新公布的制造业采购经理指数(PMI)环比回升0.6个百分点"
    parts_pmi = _split_subtitle_text_safely(s_pmi, max_plain_chars=24)
    assert len(parts_pmi) == 2
    assert all(not p.startswith(("（", "(")) for p in parts_pmi)
    assert "(PMI)" in parts_pmi[0]

    # Full-width （AI）
    s_ai = "多家头部芯片厂商的人工智能加速计算平台（AI）出货量同比增长显著"
    parts_ai = _split_subtitle_text_safely(s_ai, max_plain_chars=24)
    assert len(parts_ai) == 2
    assert all(not p.startswith(("（", "(")) for p in parts_ai)
    assert "（AI）" in parts_ai[0]


def test_renderer_avoids_orphan_head_and_tail_chunks() -> None:
    # Exact yinxian13 sentence 2: must not isolate "先进制程、" (4 chars)
    s_quote = "先进制程、底层装备和材料“将长时间持续紧张，我们一定要提高警惕”。"
    parts = _split_subtitle_text_safely(s_quote, max_plain_chars=24)
    assert parts == [
        "先进制程、底层装备和材料",
        "“将长时间持续紧张，我们一定要提高警惕”。",
    ]
    assert all(_plain_subtitle_len(p) >= 6 for p in parts)
    assert all(_plain_subtitle_len(p) <= 24 for p in parts)

    # Exact yinxian13 sentence 3: plain len is 24, stays intact at 24;
    # even with a tighter max_plain_chars=20 it must not leave "模型或内容。" (5 chars) dangling
    s_tail = "至少七家中国企业或平台已限制使用其软件、模型或内容。"
    assert _split_subtitle_text_safely(s_tail, max_plain_chars=24) == [s_tail]
    parts_tight = _split_subtitle_text_safely(s_tail, max_plain_chars=20)
    assert not any(_plain_subtitle_len(p) <= 5 for p in parts_tight)


def test_scriptwriter_split_subtitle_clauses_yinxian13() -> None:
    # Sentence 1: keeps （PCE） glued to preceding term and splits cleanly after ）
    s_pce = "11月美国个人消费支出价格指数（PCE）同比升至3.8%"
    c_pce = _split_subtitle_clauses(s_pce, max_chars=24)
    assert c_pce == [
        "11月美国个人消费支出价格指数（PCE）",
        "同比升至3.8%",
    ]
    assert all(not c.startswith(("（", "(")) for c in c_pce)

    # Sentence 2: no <=5 char orphan head/tail
    s_quote = "先进制程、底层装备和材料“将长时间持续紧张，我们一定要提高警惕”。"
    c_quote = _split_subtitle_clauses(s_quote, max_chars=24)
    assert all(len(c) >= 6 for c in c_quote)

    # Sentence 3: must not leave 5-char dangling tail "模型或内容"
    s_tail = "至少七家中国企业或平台已限制使用其软件、模型或内容。"
    c_tail = _split_subtitle_clauses(s_tail, max_chars=24)
    assert all(len(c) >= 6 for c in c_tail)
    assert not any(c == "模型或内容" for c in c_tail)

    # ASCII parentheses (PMI)
    s_pmi = "国家统计局最新公布的制造业采购经理指数(PMI)环比回升0.6个百分点"
    c_pmi = _split_subtitle_clauses(s_pmi, max_chars=24)
    assert len(c_pmi) == 2
    assert c_pmi[0].endswith("(PMI)")
    assert all(not c.startswith(("（", "(")) for c in c_pmi)
