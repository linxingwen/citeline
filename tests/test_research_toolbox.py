from pathlib import Path

from citeline.research.toolbox import build_research_query_matrix, render_broadcast_chart


def test_build_research_query_matrix_covers_all_five_tracks():
    matrix = build_research_query_matrix("中小学食堂外包", keywords=["校园餐", "招标"])
    assert matrix["topic"] == "中小学食堂外包"
    tracks = matrix["tracks"]
    assert set(tracks.keys()) == {
        "track1_official_policy_and_budget",
        "track2_chinese_social_science_and_fieldwork",
        "track3_global_academic_and_benchmarks",
        "track4_serious_journalism_and_field_voices",
        "track5_devils_advocate_and_red_team",
    }
    assert any("ccgp.gov.cn" in q for q in tracks["track1_official_policy_and_budget"]["queries"])
    assert any("ncpssd.cn" in q for q in tracks["track2_chinese_social_science_and_fieldwork"]["queries"])
    assert any("caixin.com" in q for q in tracks["track4_serious_journalism_and_field_voices"]["queries"])


def test_render_broadcast_chart_writes_png(tmp_path: Path):
    spec = {
        "title": "测试图表：主要经济体教育财政支出占比",
        "subtitle": "政府教育支出占 GDP 比重（%）",
        "source": "World Bank Open API (SE.XPD.TOTL.GD.ZS)",
        "chart_type": "bar",
        "x": ["中国", "日本", "美国"],
        "series": [{"name": "占比(%)", "values": [3.90, 3.34, 5.42]}],
        "ylabel": "% of GDP",
        "theme": "light",
    }
    out_file = tmp_path / "edu_chart.png"
    rendered = render_broadcast_chart(spec, out_file)
    assert rendered == out_file
    assert out_file.exists()
    assert out_file.stat().st_size > 10_000
