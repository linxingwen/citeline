"""Unit tests for Architect Work Order #02."""

from __future__ import annotations

import io
import json
import sys
import wave
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image

from citeline.produce.audio_sfx import measure_wav_loudness, mix_broadcast_sfx
from citeline.produce.evidence_shot import (
    _extract_lead_photo_url_script,
    build_clean_card_html,
    capture_evidence_cards,
    make_clean_card_key,
    make_photo_asset_key,
    match_best_clean_paragraph,
)
from citeline.produce.profiles import ShowProfile, load_show_profile
from citeline.produce.renderer import build_render_manifest
from citeline.produce.script_eval import evaluate_episode_script, format_eval_markdown
from citeline.produce.scriptwriter import (
    ChapterSpec,
    ScriptLine,
    VideoScript,
    _normalize_spoken_text,
    synthesize_voiceover,
    write_review_pack,
    write_vo_lines,
)
from citeline.schema.models import (
    ActorLevel,
    Channel,
    CitationSpan,
    FactClaim,
    InvestigationBrief,
    InvestigationDepth,
    UnifiedItem,
)
from citeline.storage.archive import ArchiveStore


def test_opener_forced_lead_and_idf_paragraph_matching(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path / "archive")
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    raw_text = (
        "近日，民航局发布旅客携带充电宝乘机规定征求意见稿，引发旅客对新国标的广泛讨论。\n"
        "为加强源头治理，工信部于2026年3月31日正式发布移动电源新国标，将于2027年4月1日起实施，市场监管总局已将新国标纳入CCC认证依据并换版实施规则。\n"
        "针对2027年x月x日起境内购买充电宝均须符合新国标的规定，航科院危险品中心实验室主任杨强回应称，征求意见稿中的施行日期尚未最终确定。\n"
        "民航现阶段执行政策不变，在正式规定生效前，只要充电宝符合现行3C标准，目前乘坐境内航班仍可正常随身携带。\n"
        "此前市场监管总局抽查149批次充电宝产品，65批次不合格。"
    )
    item = UnifiedItem(
        item_id="powerbank_idf_0123456789",
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.LOCAL_MEDIA,
        source_name="界面新闻",
        url="https://www.jiemian.com/article/demo.html",
        published_at=now,
        collected_at=now,
        title="充电宝乘机新规征求意见，旧的还能上飞机吗",
        raw_text=raw_text,
    )
    store.save(item)

    # IDF should match the expert response paragraph instead of the shared-keyword MIIT background paragraph
    matched = match_best_clean_paragraph(
        item,
        "专家回应称2027年施行日期尚未最终确定，正式规定生效前符合现行3C标准仍可正常携带。",
    )
    assert matched is not None
    assert "施行日期尚未最终确定" in matched
    assert "工信部于2026年3月31日" not in matched

    q_lead = "引发旅客对新国标的广泛讨论"
    brief = InvestigationBrief(
        topic_id="t_pb",
        title="充电宝乘机新规",
        claims=[
            FactClaim(
                claim_id="c1",
                statement="新规引发讨论。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[
                    CitationSpan(
                        item_id=item.item_id,
                        quote=q_lead,
                        char_start=raw_text.index(q_lead),
                        char_end=raw_text.index(q_lead) + len(q_lead),
                    )
                ],
            )
        ],
    )
    script = VideoScript(
        topic_id="ep_pb",
        title="测试IDF",
        chapters=[ChapterSpec(chapter_id="t_pb", label="充电宝新规", title="充电宝新规")],
        lines=[
            ScriptLine(
                line_id=0,
                chapter_id="t_pb",
                claim_id=None,  # Chapter opener (would fall back to lead context_clean if no photo)
                display_text="再看充电宝乘机新规的最新征求意见。",
                spoken_text="再看充电宝乘机新规的最新征求意见。",
                evidence_item_id=item.item_id,
                shot_type="news_photo",
                tts_group=0,
            ),
            ScriptLine(
                line_id=1,
                chapter_id="t_pb",
                claim_id="c1",
                display_text="专家回应称2027年施行日期尚未最终确定，",
                spoken_text="专家回应称二零二七年施行日期尚未最终确定，",
                evidence_item_id=item.item_id,
                shot_type="context_clean",
                tts_group=1,
            ),
            ScriptLine(
                line_id=2,
                chapter_id="t_pb",
                claim_id="c1",
                display_text="正式规定生效前符合现行3C标准仍可正常携带。",
                spoken_text="正式规定生效前符合现行三C标准仍可正常携带。",
                evidence_item_id=item.item_id,
                shot_type="context_clean",
                tts_group=1,
            ),
        ],
    )
    assets = capture_evidence_cards(
        brief,
        store,
        tmp_path / "cards",
        use_playwright=False,
        script=script,
        card_render_mode="editorial_html",
        fetch_news_photos=False,
    )
    timeline = {
        "duration": 10.0,
        "sentences": [
            {"i": 0, "a": 0.0, "b": 4.8, "text": "再看充电宝乘机新规的最新征求意见。"},
            {"i": 1, "a": 4.8, "b": 10.0, "text": "专家回应称2027年施行日期尚未最终确定，正式规定生效前符合现行3C标准仍可正常携带。"},
        ],
    }
    manifest = build_render_manifest(script, timeline, assets, embed_base64=False)
    # Opener line (missing news_photo) MUST land on the lead card clean_<id10>, never mid-article spoiler
    assert manifest["sentences"][0]["asset_key"] == make_clean_card_key(item.item_id)
    assert manifest["sentences"][0]["shot_type"] == "context_clean"
    # Body context_clean line MUST anchor to the expert response paragraph
    body_ak = manifest["sentences"][1]["asset_key"]
    assert body_ak != make_clean_card_key(item.item_id)
    assert "施行日期尚未最终确定" in assets[body_ak].quote


def test_editorial_html_news_photo_and_stock_guard(tmp_path: Path) -> None:
    store = ArchiveStore(tmp_path / "archive")
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)

    good_img = tmp_path / "scene.jpg"
    Image.new("RGB", (960, 540), (40, 110, 180)).save(good_img, format="JPEG")

    item_ok = UnifiedItem(
        item_id="ok_scene_item_0123456789",
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.CENTRAL_MEDIA,
        source_name="中新网",
        url="https://www.chinanews.com.cn/sh/2026/12-16/ok.shtml",
        published_at=now,
        collected_at=now,
        title="甘肃会宁紧急救援现场",
        raw_text="甘肃紧急医学救援队赶往会宁震区展开医疗救助。",
        media_refs=[str(good_img)],
    )
    item_stock = UnifiedItem(
        item_id="stock_bbc_item_012345678",
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.COMMERCIAL_MEDIA,
        source_name="BBC中文RSS",
        url="https://www.bbc.com/zhongwen/articles/demo",
        published_at=now,
        collected_at=now,
        title="欧洲辅助驾驶审批进展",
        raw_text="圖像來源，Getty Images\n欧盟各成员国政府批准辅助驾驶上路。",
        media_refs=[str(good_img)],
    )
    store.save(item_ok)
    store.save(item_stock)

    q1_photo = "甘肃紧急医学救援队赶往会宁震区"
    q2_photo = "欧盟各成员国政府批准辅助驾驶上路"
    brief = InvestigationBrief(
        topic_id="t_photo",
        title="实景图测试",
        claims=[
            FactClaim(
                claim_id="c1",
                statement="救援队赶往震区。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[
                    CitationSpan(
                        item_id=item_ok.item_id,
                        quote=q1_photo,
                        char_start=item_ok.raw_text.index(q1_photo),
                        char_end=item_ok.raw_text.index(q1_photo) + len(q1_photo),
                    )
                ],
            ),
            FactClaim(
                claim_id="c2",
                statement="欧盟批准辅助驾驶。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[
                    CitationSpan(
                        item_id=item_stock.item_id,
                        quote=q2_photo,
                        char_start=item_stock.raw_text.index(q2_photo),
                        char_end=item_stock.raw_text.index(q2_photo) + len(q2_photo),
                    )
                ],
            ),
        ],
    )
    script = VideoScript(
        topic_id="ep_photo",
        title="实景图与图库拦截",
        chapters=[ChapterSpec(chapter_id="t_photo", label="实景图测试", title="实景图测试")],
        lines=[
            ScriptLine(
                line_id=0,
                chapter_id="t_photo",
                claim_id=None,
                display_text="先看甘肃震区救援现场。",
                spoken_text="先看甘肃震区救援现场。",
                evidence_item_id=item_ok.item_id,
                shot_type="news_photo",
                tts_group=0,
            ),
            ScriptLine(
                line_id=1,
                chapter_id="t_photo",
                claim_id=None,
                display_text="再看欧洲辅助驾驶审批进展。",
                spoken_text="再看欧洲辅助驾驶审批进展。",
                evidence_item_id=item_stock.item_id,
                shot_type="news_photo",
                tts_group=1,
            ),
        ],
    )
    assets = capture_evidence_cards(
        brief,
        store,
        tmp_path / "cards",
        use_playwright=False,
        script=script,
        card_render_mode="editorial_html",
        fetch_news_photos=True,
    )
    ok_pkey = make_photo_asset_key(item_ok.item_id)
    stock_pkey = make_photo_asset_key(item_stock.item_id)
    assert ok_pkey in assets
    assert Path(assets[ok_pkey].image_path).is_file()
    assert stock_pkey not in assets  # Commercial stock blocked!

    timeline = {
        "duration": 10.0,
        "sentences": [
            {"i": 0, "a": 0.0, "b": 5.0, "text": "先看甘肃震区救援现场。"},
            {"i": 1, "a": 5.0, "b": 10.0, "text": "再看欧洲辅助驾驶审批进展。"},
        ],
    }
    manifest = build_render_manifest(script, timeline, assets, embed_base64=False)
    assert manifest["sentences"][0]["shot_type"] == "news_photo"
    assert manifest["sentences"][0]["asset_key"] == ok_pkey
    assert manifest["sentences"][1]["shot_type"] == "context_clean"
    assert manifest["sentences"][1]["asset_key"] == make_clean_card_key(item_stock.item_id)

    # Verify lead-photo JS selector does not use broken `${bodySel} img` concatenation and clean card strips simplified 图像来源
    js_sel = _extract_lead_photo_url_script()
    assert "${bodySel} img" not in js_sel
    assert "img.closest(bodySel)" in js_sel
    clean_html = build_clean_card_html(item_stock, normalize_to_simplified=True)
    assert "图像来源" not in clean_html
    assert "Getty Images" not in clean_html


def test_external_pronunciation_dict_and_tts_cache_invalidation(tmp_path: Path) -> None:
    dict_path = tmp_path / "tts_pronunciation.yaml"
    dict_path.write_text(
        'replacements:\n  "两重": "两众"\n  "调拨": "掉拨"\n',
        encoding="utf-8",
    )
    assert "两众两新" in _normalize_spoken_text("优化实施“两重”“两新”政策", pronunciation_dict_path=dict_path)

    script = VideoScript(
        topic_id="ep_tts",
        title="词典缓存测试",
        chapters=[ChapterSpec(chapter_id="c1", label="一", title="一")],
        lines=[
            ScriptLine(
                line_id=0,
                chapter_id="c1",
                claim_id="c1",
                display_text="第一句保持不变。",
                spoken_text="第一句保持不变。",
                tts_group=0,
            ),
            ScriptLine(
                line_id=1,
                chapter_id="c1",
                claim_id="c2",
                display_text="我国正优化实施“两重”政策。",
                spoken_text="我国正优化实施两重政策。",
                tts_group=1,
            ),
        ],
    )
    prof = ShowProfile(pronunciation_dict_path=str(dict_path))
    vo_path = write_vo_lines(script, tmp_path / "vo_lines.txt", profile=prof)
    vo_txt = vo_path.read_text(encoding="utf-8")
    assert "|| 我国正优化实施两众政策。" in vo_txt

    mock_tts = tmp_path / "mock_tts.py"
    calls_log = tmp_path / "tts_calls.log"
    mock_tts.write_text(
        f"""import argparse, json, wave, numpy as np
from pathlib import Path
p = argparse.ArgumentParser()
p.add_argument("--text-file")
p.add_argument("--voice")
p.add_argument("--ref-text", default="")
p.add_argument("--temperature", type=float, default=0.45)
p.add_argument("--subtalker-temperature", type=float, default=0.40)
p.add_argument("--cache-root", default="")
p.add_argument("--speed", type=float)
p.add_argument("--pause-ms", type=int)
p.add_argument("--out")
p.add_argument("--timeline")
args = p.parse_args()
lines = [l.strip() for l in Path(args.text_file).read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
Path({repr(str(calls_log))}).open("a", encoding="utf-8").write(json.dumps(lines, ensure_ascii=False) + "\\n")
sr = 24000
dur_per = 1.5
pcm = (np.ones(int(sr * dur_per * len(lines)), dtype=np.int16) * 2000).tobytes()
with wave.open(args.out, "wb") as wf:
    wf.setnchannels(1); wf.setsampwidth(2); wf.setframerate(sr); wf.writeframes(pcm)
sents = [{{"i": i, "text": l.split("||")[0].strip(), "a": round(i*dur_per, 3), "b": round((i+1)*dur_per, 3)}} for i, l in enumerate(lines)]
Path(args.timeline).write_text(json.dumps({{"duration": len(lines)*dur_per, "sentences": sents}}, ensure_ascii=False), encoding="utf-8")
""",
        encoding="utf-8",
    )

    cache_dir = tmp_path / "tts_cache"
    synthesize_voiceover(
        vo_path,
        tmp_path / "vo.wav",
        tmp_path / "tl.json",
        tts_engine="qwen3_tts",
        tts_python=sys.executable,
        tts_script=str(mock_tts),
        voice="female_news_low",
        cache_dir=cache_dir,
        pronunciation_dict_path=dict_path,
    )
    assert len(list(cache_dir.glob("*.wav"))) == 2

    # Update pronunciation dictionary for ONLY "两重" -> "两仲", recompile vo_lines, and re-run synthesis
    dict_path.write_text(
        'replacements:\n  "两重": "两仲"\n  "调拨": "掉拨"\n',
        encoding="utf-8",
    )
    vo_path = write_vo_lines(script, tmp_path / "vo_lines.txt", profile=prof)
    synthesize_voiceover(
        vo_path,
        tmp_path / "vo.wav",
        tmp_path / "tl.json",
        tts_engine="qwen3_tts",
        tts_python=sys.executable,
        tts_script=str(mock_tts),
        voice="female_news_low",
        cache_dir=cache_dir,
        pronunciation_dict_path=dict_path,
    )
    # Only the 1 affected sentence should be synthesized on the second run; total cached files = 3
    assert len(list(cache_dir.glob("*.wav"))) == 3
    call_batches = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines()]
    assert len(call_batches) == 2
    assert len(call_batches[1]) == 1
    assert "两仲" in call_batches[1][0]

    # Also verify direct synthesize_voiceover dictionary application when vo_lines contains raw "两重"
    raw_vo = tmp_path / "vo_raw.txt"
    raw_vo.write_text("第一句保持不变。 || 第一句保持不变。\n我国正优化实施“两重”政策。 || 我国正优化实施两重政策。\n", encoding="utf-8")
    dict_path.write_text('replacements:\n  "两重": "两重三"\n', encoding="utf-8")
    synthesize_voiceover(
        raw_vo,
        tmp_path / "vo2.wav",
        tmp_path / "tl2.json",
        tts_engine="qwen3_tts",
        tts_python=sys.executable,
        tts_script=str(mock_tts),
        voice="female_news_low",
        cache_dir=cache_dir,
        pronunciation_dict_path=dict_path,
    )
    assert len(list(cache_dir.glob("*.wav"))) == 4
    call_batches2 = [json.loads(line) for line in calls_log.read_text(encoding="utf-8").splitlines()]
    assert len(call_batches2[2]) == 1
    assert "两重三" in call_batches2[2][0]


def test_audio_loudnorm_target_lufs(tmp_path: Path) -> None:
    sr = 24000
    dur = 3.5
    t = np.arange(int(sr * dur), dtype=np.float32) / sr
    # Quiet speech-like multi-tone signal around -30 LUFS
    sig = 0.03 * np.sin(2.0 * np.pi * 220.0 * t) + 0.02 * np.sin(2.0 * np.pi * 440.0 * t)
    src_wav = tmp_path / "quiet.wav"
    with wave.open(str(src_wav), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes((sig * 32767.0).astype(np.int16).tobytes())

    before_metrics = measure_wav_loudness(src_wav)
    assert before_metrics is not None
    assert before_metrics["input_i"] < -24.0

    manifest = {"sentences": [{"i": 0, "chapter_id": "c1", "a": 0.0, "b": 3.5}]}
    out_norm = tmp_path / "norm.wav"
    mix_broadcast_sfx(
        src_wav,
        out_norm,
        manifest,
        enable_intro_chime=True,
        enable_page_turn=False,
        enable_loudnorm=True,
        target_lufs=-16.0,
    )
    after_metrics = measure_wav_loudness(out_norm)
    assert after_metrics is not None
    assert -17.5 <= after_metrics["input_i"] <= -14.5
    assert after_metrics["input_tp"] <= -1.0

    out_plain = tmp_path / "plain.wav"
    res_plain = mix_broadcast_sfx(
        src_wav,
        out_plain,
        manifest,
        enable_intro_chime=False,
        enable_page_turn=False,
        enable_loudnorm=False,
    )
    assert res_plain == src_wav


def test_restricted_visual_sources_compliance_alert(tmp_path: Path) -> None:
    prof = load_show_profile(Path("profiles/yinxian_brief.yaml"))
    assert "BBC中文" in prof.restricted_visual_sources

    store = ArchiveStore(tmp_path / "archive")
    now = datetime(2026, 12, 16, tzinfo=timezone.utc)
    bbc_item = UnifiedItem(
        item_id="bbc_comp_0123456789abc",
        channel=Channel.NEWS_APP,
        actor_level=ActorLevel.COMMERCIAL_MEDIA,
        source_name="BBC中文RSS",
        url="https://www.bbc.com/zhongwen/articles/comp",
        published_at=now,
        collected_at=now,
        title="特斯拉辅助驾驶欧洲获批",
        raw_text="欧盟批准特斯拉免握方向盘辅助驾驶系统在全境使用。",
    )
    store.save(bbc_item)
    q_comp = "欧盟批准特斯拉免握方向盘辅助驾驶系统在全境使用"
    brief = InvestigationBrief(
        topic_id="t_comp",
        title="特斯拉辅助驾驶欧洲获批",
        claims=[
            FactClaim(
                claim_id="c1",
                statement="欧盟批准特斯拉免握方向盘辅助驾驶系统。",
                depth_level=InvestigationDepth.L1_TIMELINE,
                citations=[
                    CitationSpan(
                        item_id=bbc_item.item_id,
                        quote=q_comp,
                        char_start=bbc_item.raw_text.index(q_comp),
                        char_end=bbc_item.raw_text.index(q_comp) + len(q_comp),
                    )
                ],
            )
        ],
    )
    script = VideoScript(
        topic_id="ep_comp",
        title="合规测试",
        chapters=[ChapterSpec(chapter_id="t_comp", label="欧洲智驾审批", title="特斯拉辅助驾驶欧洲获批")],
        lines=[
            ScriptLine(
                line_id=1,
                chapter_id="t_comp",
                claim_id=None,
                display_text="欢迎收看本期引线简报。",
                spoken_text="欢迎收看本期引线简报。",
                shot_type="host_center",
                source_name=None,
                tts_group=0,
            ),
            ScriptLine(
                line_id=2,
                chapter_id="t_comp",
                claim_id="c1",
                display_text="欧盟各成员国批准特斯拉辅助驾驶全境使用。",
                spoken_text="欧盟各成员国批准特斯拉辅助驾驶全境使用。",
                evidence_item_id=bbc_item.item_id,
                highlight_quote="欧盟批准特斯拉免握方向盘辅助驾驶系统在全境使用",
                shot_type="editorial_clipping",
                source_name="BBC中文",
                tts_group=1,
            ),
        ],
    )
    rep_plain = evaluate_episode_script(script, [brief], stores=[store])
    rep_restricted = evaluate_episode_script(script, [brief], stores=[store], profile=prof)

    assert len(rep_restricted.compliance_warnings) == 1
    warn = rep_restricted.compliance_warnings[0]
    assert "BBC中文" in warn
    assert "Line 2" in warn
    assert "替换为国内权威媒体转引源" in warn
    assert rep_restricted.total_score < rep_plain.total_score

    md_eval = format_eval_markdown(rep_restricted)
    assert "高优先级合规告警" in md_eval

    rp = write_review_pack(script, [(brief, store)], tmp_path / "review_pack.md", eval_report=rep_restricted)
    rp_text = rp.read_text(encoding="utf-8")
    assert "`[COMPLIANCE]`" in rp_text
    assert "BBC中文" in rp_text
