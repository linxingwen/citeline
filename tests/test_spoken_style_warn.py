from citeline.research.fact_gate import run_fact_gate


def _base_facts():
    return {
        "topic": "口播清晰度回归测试",
        "facts": [
            {
                "id": "F1",
                "source": "财政局2025年决算报告",
                "url": "https://www.mof.gov.cn/example/report-2025.html",
                "exact_quotes": [
                    "辱骂或者以歧视性、侮辱性的言行侵犯学生人格尊严并造成严重不良社会影响且拒不改正的",
                ],
                "numbers": [
                    "2025",
                    "3",
                    "1",
                    "49",
                    "120",
                    "18",
                    "85",
                    "4.2",
                    "35.8",
                    "25.39",
                    "70.86",
                ],
            }
        ],
        "assertions": [],
    }


def test_long_unpunctuated_clause_emits_style_warn_without_failing():
    script = (
        "**大维**：地方财政局在去年年底联合教育审计和纪检部门共同制定了一套针对农村中小学食堂采购流程的全新管理办法。\n"
    )
    rep = run_fact_gate(script, _base_facts())
    assert rep.passed is True
    assert any(
        i.category == "STYLE" and i.severity == "WARN" and "超长无停顿分句" in i.message
        for i in rep.issues
    )


def test_long_verbatim_quote_does_not_false_positive_clause_length():
    script = (
        "**小夏**：原文写着“辱骂或者以歧视性、侮辱性的言行侵犯学生人格尊严并造成严重不良社会影响且拒不改正的”。\n"
    )
    rep = run_fact_gate(script, _base_facts())
    assert rep.passed is True
    assert not any("超长无停顿分句" in i.message for i in rep.issues)


def test_spoken_parenthetical_aside_emits_style_warn_without_failing():
    script = (
        "**大维**：地方一般公共预算收入（其中税收收入占比连续三年下滑）已经很难覆盖刚性支出。\n"
    )
    rep = run_fact_gate(script, _base_facts())
    assert rep.passed is True
    assert any(
        i.category == "STYLE" and i.severity == "WARN" and "书面括号插话" in i.message
        for i in rep.issues
    )


def test_short_parenthetical_and_references_section_do_not_false_positive():
    script = (
        "**大维**：地方财政收入（不含基金）保持平稳。\n"
        "\n"
        "## 参考文献\n"
        "1. 财政局（2025年农村学校食堂专项资金决算公开说明）\n"
    )
    rep = run_fact_gate(script, _base_facts())
    assert rep.passed is True
    assert not any("书面括号插话" in i.message for i in rep.issues)


def test_dense_raw_numbers_in_single_sentence_emits_style_warn():
    script = (
        "**大维**：全县营收120亿元，利润18亿元，负债85亿元，现金流仅4.2亿元，自给率35.8%。\n"
    )
    rep = run_fact_gate(script, _base_facts())
    assert rep.passed is True
    assert any(
        i.category == "STYLE" and i.severity == "WARN" and "连续堆砌" in i.message
        for i in rep.issues
    )


def test_dates_and_legal_ordinals_do_not_trigger_dense_number_warn():
    script = (
        "**大维**：2025年3月1日，按照49号令核算，财政收入25.39亿元，支出70.86亿元，自给率35.8%。\n"
    )
    rep = run_fact_gate(script, _base_facts())
    assert rep.passed is True
    assert not any("连续堆砌" in i.message for i in rep.issues)
