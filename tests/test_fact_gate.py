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
