from citeline.research.fact_gate import run_fact_gate


def _sample_facts():
    return {
        "topic": "测试选题",
        "facts": [
            {
                "id": "F1",
                "source": "教育部令第49号",
                "url": "https://www.moe.gov.cn/example",
                "exact_quotes": ["辱骂或者以歧视性、侮辱性的言行侵犯学生人格尊严", "其他侵害学生权利的"],
                "numbers": ["49", "2025", "25.39", "70.86", "35.8"],
            }
        ],
        "allowed_spoken_numbers": ["15", "20"],
        "rhetorical_quotes": ["先盛一份、不够再添的规矩"],
        "assertions": [
            {"expr": "round(25.39 / 70.86 * 100, 1) == 35.8", "desc": "自给率计算"},
        ],
    }


def test_fact_gate_passes_clean_script():
    script = (
        "大维：2025年财政收入25.39亿元，支出70.86亿元，自给率35.8%。\n"
        "小夏：教育部49号令禁止“辱骂或者以歧视性、侮辱性的言行侵犯学生人格尊严”。\n"
    )
    rep = run_fact_gate(script, _sample_facts())
    assert rep.passed is True
    assert rep.checked_quotes == 1
    assert rep.checked_numbers >= 4
    assert rep.checked_assertions == 1


def test_fact_gate_catches_altered_direct_quote():
    script = "小夏：法条原文写着“辱骂或者以歧视性、侮辱性的言行侵犯学生人格尊严的行为”。"
    rep = run_fact_gate(script, _sample_facts())
    assert rep.passed is False
    assert any(i.category == "QUOTE" and i.severity == "FAIL" for i in rep.issues)


def test_fact_gate_catches_unverified_number():
    script = "大维：2025年财政收入99.99亿元。"
    rep = run_fact_gate(script, _sample_facts())
    assert rep.passed is False
    assert any(i.category == "NUMBER" and "99.99亿元" in i.message for i in rep.issues)


def test_fact_gate_catches_arithmetic_mismatch():
    facts = _sample_facts()
    facts["assertions"].append({"expr": "round(151.29 - 113.8, 2) == 36.0", "desc": "错误减法"})
    rep = run_fact_gate("大维：测试。", facts)
    assert rep.passed is False
    assert any(i.category == "ARITHMETIC" and i.severity == "FAIL" for i in rep.issues)


def test_fact_gate_catches_extended_units_homepage_redirect_and_ai_cliche():
    facts = _sample_facts()
    # Unregistered '倍' / '名' / '美元' must now be caught
    rep_num = run_fact_gate("大维：涉案88名被告人，费用暴涨3.2倍达到25美元。", facts)
    assert rep_num.passed is False
    msgs = " ".join(i.message for i in rep_num.issues)
    assert "88名" in msgs and "3.2倍" in msgs and "25美元" in msgs

    # Bare domain homepage URL must FAIL
    facts_home = _sample_facts()
    facts_home["facts"][0]["url"] = "https://www.moe.gov.cn/"
    rep_home = run_fact_gate("大维：测试。", facts_home)
    assert rep_home.passed is False
    assert any(i.category == "URL" and i.severity == "FAIL" for i in rep_home.issues)

    # Unresolved grounding redirect URL must FAIL
    facts_redir = _sample_facts()
    facts_redir["facts"][0]["url"] = "https://vertexaisearch.cloud.google.com/grounding-api-redirect/AUZIYQ_DEMO"
    rep_redir = run_fact_gate("大维：测试。", facts_redir)
    assert rep_redir.passed is False
    assert any(i.category == "URL" and i.severity == "FAIL" for i in rep_redir.issues)

    # AI cliché emits STYLE WARN without breaking factual PASS
    rep_style = run_fact_gate("大维：归根结底，这是底层逻辑和制度错位导致的。", _sample_facts())
    assert rep_style.passed is True
    assert any(i.category == "STYLE" and i.severity == "WARN" for i in rep_style.issues)

    # Weight group sum != 100% must FAIL (catches e.g. 75 + 12.5 + 17.5 = 105%)
    facts_wg = _sample_facts()
    facts_wg["weight_groups"] = [{"desc": "错误权重拼接", "values": [75, 12.5, 17.5]}]
    rep_wg = run_fact_gate("大维：测试。", facts_wg)
    assert rep_wg.passed is False
    assert any(i.category == "ARITHMETIC" and "105" in i.message for i in rep_wg.issues)

    # Secondary aggregator URL emits WARN
    facts_agg = _sample_facts()
    facts_agg["facts"][0]["url"] = "https://m.sohu.com/a/123456_789"
    rep_agg = run_fact_gate("大维：测试。", facts_agg)
    assert rep_agg.passed is True
    assert any(i.category == "URL" and i.severity == "WARN" for i in rep_agg.issues)


def test_fact_gate_full_script_density_style_warns_are_non_blocking():
    facts = _sample_facts()
    # Long script (>= 1,500 chars) with heavy written attribution cues and dense statistical numbers
    filler_line = "大维：财政部公告写明了执行规则，地方在推进时需要核对每一笔账目和对应台账。\n"
    heavy_line = "大维：根据报告指出，数据显示当年收入25.39亿元，支出70.86亿元，自给率35.8%。\n"
    dense_script = (heavy_line * 12) + (filler_line * 35)
    rep = run_fact_gate(dense_script, facts)
    assert rep.passed is True
    style_msgs = [i.message for i in rep.issues if i.category == "STYLE" and i.severity == "WARN"]
    assert any("书面引证词" in m for m in style_msgs)
    assert any("全篇口播统计数字密度" in m for m in style_msgs)

    # Clean long script below both density thresholds triggers neither density warning
    clean_script = (filler_line * 45) + "大维：2025年财政收入25.39亿元，支出70.86亿元。\n"
    rep_clean = run_fact_gate(clean_script, facts)
    assert rep_clean.passed is True
    clean_msgs = [i.message for i in rep_clean.issues if i.category == "STYLE" and i.severity == "WARN"]
    assert not any("书面引证词" in m for m in clean_msgs)
    assert not any("全篇口播统计数字密度" in m for m in clean_msgs)
