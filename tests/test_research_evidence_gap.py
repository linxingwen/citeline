from __future__ import annotations

import json
from pathlib import Path

from citeline.research import (
    audit_episode_evidence_gaps,
    check_evidence_gaps,
)
from citeline.research.evidence_gap import _cli as evidence_gap_cli
from citeline.research.toolbox import _cli as toolbox_cli


def _clean_brief() -> str:
    return """# 《引线观察》第 99 期调研底稿：测试议题

## 0. 6 维全栈情报完成度自检表
- `[x]` 1. 中国硬底账（L1） ｜ `[x]` 2. 全球学术/跨国对照（L2） ｜ `[x]` 3. 中文社科/纵轴（L2）
- `[x]` 4. 严肃媒体调查（L3） ｜ `[x]` 5. 线上活田野（L4） ｜ `[x]` 6. STORM 红蓝对抗 + Python 算账 + 口径边界

## 1. 核心硬事实与证据分级表

| 编号 | 核心事实 / 关键数据 | 证据层级 | 支撑环节 | 文章级直达 URL |
| :--- | :--- | :--- | :--- | :--- |
| F01 | 2025年全国国内消费税16,857亿元，比上年增长2% | L1 | 宏观盘子 | https://www.mof.gov.cn/zhengwuxinxi/caizhengxinwen/202601/t20260130_3983013.htm |
| F02 | 2025年全国汽车经销商中55.7%处于亏损状态 | L3 | 行业摩擦 | https://www.yicai.com/news/103100216.html |

### 统一分母算账表
| 指标 | 数值 | 分母口径与来源编号 | 推论桥 |
| :--- | :--- | :--- | :--- |
| 首批改革规模占全国消费税比重 | 7.1% | 分母为2025年全国消费税16,857亿元（F01/F03） | 体量有限 |

## 2. ACH 竞争性假设证伪矩阵
| 候选假设 | 核心主张 | 区分性硬事实 | 结论与篇幅权重 |
| :--- | :--- | :--- | :--- |
| H1 | 常规解释 | 已被证伪 | 出局（≤10%） |
| H2 | 结构主矛盾 | 2025年首批规模约1,200亿元，占全国消费税7.1% | 幸存主线（占规划篇幅60%–70%） |

## 6. 动笔前 10 条硬门禁自检
- `[ ]` 1. 主矛盾占 60%–70% ｜ `[ ]` 2. 核心论断 L1/L2 互证
"""


def _clean_facts() -> dict:
    return {
        "topic": "测试议题",
        "facts": [
            {
                "id": "F01",
                "source": "财政部《2025年财政收支情况》（2026-01-30）",
                "url": "https://www.mof.gov.cn/zhengwuxinxi/caizhengxinwen/202601/t20260130_3983013.htm",
                "exact_quotes": ["国内消费税16857亿元，比上年增长2%"],
                "numbers": ["2025", "16857", "2"],
            },
            {
                "id": "F02",
                "source": "第一财经援引中国汽车流通协会《2025年全国汽车经销商生存状况调查报告》",
                "url": "https://www.yicai.com/news/103100216.html",
                "exact_quotes": [],
                "numbers": ["2025", "55.7"],
            },
            {
                "id": "F03",
                "source": "华泰证券宏观研报（2026-12-15）",
                "url": "https://www.caixin.com/2026-12-15/102200001.html",
                "exact_quotes": [],
                "numbers": ["1200", "7.1"],
            },
        ],
    }


def test_all_pass_scenario():
    report = check_evidence_gaps(_clean_brief(), _clean_facts())
    assert report.passed is True
    assert report.fail_count == 0
    assert report.warn_count == 0
    assert report.six_dim_found is True
    assert all(d.checked and d.present for d in report.six_dim_status)
    assert report.checked_urls == 3
    assert report.checked_numbers >= 4
    assert report.gaps == []

    md = report.to_markdown()
    assert "# 证据缺口清单" in md
    assert "**PASS**" in md
    assert "6维自检: 6/6" in md
    assert md.count("（无缺口）") == 3


def test_missing_six_dimension_section():
    brief = """# 无自检表的底稿

2025年全国国内消费税16,857亿元，比上年增长2%[1]。
"""
    report = check_evidence_gaps(brief, _clean_facts())
    assert report.passed is False
    assert report.six_dim_found is False
    codes = {g.code for g in report.gaps}
    assert "SIX_DIM_SECTION_MISSING" in codes


def test_unchecked_and_missing_six_dimension_items_ignore_ten_item_gate():
    brief = """# 半完成自检底稿

## 0. 6 维全栈情报完成度自检表
- [x] 1. 中国硬底账 ｜ [ ] 2. 全球学术 ｜ [x] 3. 中文社科/纵轴
- [x] 4. 严肃媒体 ｜ [ ] 5. 线上活田野

## 6. 动笔前 10 条硬门禁自检
- [x] 1. 主矛盾占 60%–70% ｜ [x] 2. 核心论断 L1/L2 互证 ｜ [x] 5. 钢人反方在场 ｜ [x] 6. 有反事实/跨区对照
"""
    report = check_evidence_gaps(brief, _clean_facts())
    assert report.passed is False
    assert report.six_dim_found is True

    by_idx = {s.index: s for s in report.six_dim_status}
    assert by_idx[1].checked is True
    assert by_idx[2].present is True and by_idx[2].checked is False
    assert by_idx[5].present is True and by_idx[5].checked is False
    assert by_idx[6].present is False and by_idx[6].checked is False

    six_dim_gaps = [g for g in report.gaps if g.category == "SIX_DIM"]
    assert {g.code for g in six_dim_gaps} == {"SIX_DIM_UNCHECKED", "SIX_DIM_MISSING_ITEM"}
    assert len(six_dim_gaps) == 3


def test_url_gaps_homepage_redirect_section_invalid_missing_and_aggregator():
    brief = """# URL 缺口测试

- [x] 1. 中国硬底账 ｜ [x] 2. 全球学术 ｜ [x] 3. 中文社科/纵轴 ｜ [x] 4. 严肃媒体 ｜ [x] 5. 线上活田野 ｜ [x] 6. STORM 红蓝对抗 + Python 算账 + 口径边界

| 编号 | 核心事实 | 证据层级 | 文章级直达 URL |
| :--- | :--- | :--- | :--- |
| F01 | 测试条目 | L1 | <URL> |

补充参考：[首页链接](https://www.stats.gov.cn/index.html) 与 https://www.thepaper.cn/news/
"""
    facts = {
        "topic": "URL 测试",
        "facts": [
            {"id": "F01", "source": "财政部", "url": "", "numbers": []},
            {
                "id": "F02",
                "source": "临时跳转",
                "url": "https://vertexaisearch.cloud.google.com/grounding-api-redirect/abc123",
                "numbers": [],
            },
            {"id": "F03", "source": "官网首页", "url": "https://www.mof.gov.cn/", "numbers": []},
            {"id": "F04", "source": "坏格式", "url": "not-a-valid-url", "numbers": []},
            {"id": "F05", "source": "占位域名", "url": "https://example.com/news/2026/01", "numbers": []},
            {"id": "F06", "source": "搜狐转载", "url": "https://www.sohu.com/a/123456789_100001", "numbers": []},
        ],
    }
    report = check_evidence_gaps(brief, facts)
    assert report.passed is False

    url_gaps = [g for g in report.gaps if g.category == "URL"]
    codes = {g.code for g in url_gaps}
    assert {
        "URL_MISSING",
        "URL_REDIRECT",
        "URL_HOMEPAGE",
        "URL_SECTION_PAGE",
        "URL_INVALID",
        "URL_AGGREGATOR",
    }.issubset(codes)

    agg_gaps = [g for g in url_gaps if g.code == "URL_AGGREGATOR"]
    assert len(agg_gaps) == 1
    assert agg_gaps[0].severity == "WARN"


def test_number_source_and_denominator_scope_gaps():
    brief = """# 数字来源与口径缺口测试

- [x] 1. 中国硬底账 ｜ [x] 2. 全球学术 ｜ [x] 3. 中文社科/纵轴 ｜ [x] 4. 严肃媒体 ｜ [x] 5. 线上活田野 ｜ [x] 6. STORM 红蓝对抗 + Python 算账 + 口径边界

### 统一分母算账表
| 指标 | 数值 | 分母口径与来源编号 | 推论桥 |
| :--- | :--- | :--- | :--- |
| 某补贴缺口 | 8.5亿元 | 待补 | 说明缺口 |

正文分析：违规率高达42.5%。补贴总额达到8.5亿元。另有未登记数据99.9亿元未标范围。
"""
    facts = {
        "topic": "数字测试",
        "facts": [
            {
                "id": "F01",
                "source": "",
                "url": "https://www.mof.gov.cn/zhengwuxinxi/202601/t20260130_1.htm",
                "numbers": ["42.5", "8.5"],
            }
        ],
    }
    report = check_evidence_gaps(brief, facts)
    assert report.passed is False

    codes = {g.code for g in report.gaps}
    assert "FACT_MISSING_SOURCE" in codes
    assert "TABLE_MISSING_SCOPE" in codes
    assert "NUMBER_UNREGISTERED" in codes
    assert "NUMBER_MISSING_SCOPE" in codes

    unreg = [g for g in report.gaps if g.code == "NUMBER_UNREGISTERED"]
    assert any("99.9亿元" in g.message for g in unreg)
    scope_warns = [g for g in report.gaps if g.code == "NUMBER_MISSING_SCOPE"]
    assert any("42.5%" in g.message for g in scope_warns)
    assert any("8.5亿元" in g.message for g in scope_warns)


def test_brief_only_mode_warns_unattributed_numbers():
    brief = """# 仅底稿模式

- [x] 1. 中国硬底账 ｜ [x] 2. 全球学术 ｜ [x] 3. 中文社科/纵轴 ｜ [x] 4. 严肃媒体 ｜ [x] 5. 线上活田野 ｜ [x] 6. STORM 红蓝对抗 + Python 算账 + 口径边界

某项支出高达 36.8 亿元。
"""
    report = check_evidence_gaps(brief, None)
    assert report.passed is True  # brief-only number source/scope gaps are WARN
    codes = {g.code for g in report.gaps}
    assert "NUMBER_MISSING_SOURCE" in codes
    assert "NUMBER_MISSING_SCOPE" in codes


def test_audit_episode_and_cli_integration(tmp_path: Path, capsys):
    ep_dir = tmp_path / "ep_test"
    ep_dir.mkdir()
    (ep_dir / "research_brief.md").write_text(_clean_brief(), encoding="utf-8")
    (ep_dir / "verified_facts.json").write_text(
        json.dumps(_clean_facts(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    report = audit_episode_evidence_gaps(episode_dir=ep_dir)
    assert report.passed is True

    # Toolbox CLI JSON output + --out + --strict
    out_json = tmp_path / "gap_report.json"
    rc = toolbox_cli(
        ["evidence-gap", "--episode-dir", str(ep_dir), "--format", "json", "--out", str(out_json), "--strict"]
    )
    assert rc == 0
    captured = capsys.readouterr()
    payload = json.loads(captured.out)
    assert payload["passed"] is True
    assert payload["fail_count"] == 0
    assert out_json.exists()

    # Introduce a FAIL gap and verify --strict exits with 2 via standalone CLI
    bad_facts = _clean_facts()
    bad_facts["facts"][0]["url"] = "https://www.mof.gov.cn/"
    (ep_dir / "verified_facts.json").write_text(
        json.dumps(bad_facts, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    out_md = tmp_path / "gap_report.md"
    rc_fail = evidence_gap_cli(
        ["--episode-dir", str(ep_dir), "--format", "markdown", "--out", str(out_md), "--strict"]
    )
    assert rc_fail == 2
    assert out_md.exists()
    md_text = out_md.read_text(encoding="utf-8")
    assert "**FAIL**" in md_text
    assert "仅填写了域名首页" in md_text
