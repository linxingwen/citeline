"""Regression tests for final polish standards: Bilibili 4:3 cover, Playwright route guard, narrow except, and brief duration hint."""

from __future__ import annotations

import ast
import inspect
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from citeline.commentary import evidence as commentary_evidence
from citeline.commentary import publish_pack
from citeline.ops.bilibili import bilibili_publish_video
from citeline.produce import evidence_shot
from citeline.produce.profiles import ShowProfile
from citeline.produce.script_eval import evaluate_episode_script
from citeline.produce.scriptwriter import ChapterSpec, ScriptLine, VideoScript
from citeline.schema.models import CitationSpan, FactClaim, InvestigationBrief, InvestigationDepth


def _make_fake_media(tmp_path: Path) -> tuple[Path, Path, Path]:
    mp4 = tmp_path / "ep.mp4"
    mp4.write_bytes(b"\x00" * 20_000)
    cov16 = tmp_path / "cover_16x9.png"
    cov16.write_bytes(b"\x89PNG" + b"\x00" * 2_000)
    cov43 = tmp_path / "cover_4x3.png"
    cov43.write_bytes(b"\x89PNG" + b"\x00" * 2_000)
    return mp4, cov16, cov43


# 1. Bilibili optional cover_4x3_path


def test_bilibili_publish_dry_run_cover_4x3_compat_and_warning(tmp_path: Path) -> None:
    mp4, cov16, cov43 = _make_fake_media(tmp_path)

    res_default = bilibili_publish_video(
        episode_id="polish_ep1",
        video_path=mp4,
        cover_path=cov16,
        title="测试标题：默认不传 4:3 封面",
        dry_run=True,
        data_dir=tmp_path,
    )
    assert res_default["ok"] is True
    assert res_default["cover_4x3_path"] is None

    res_with_4x3 = bilibili_publish_video(
        episode_id="polish_ep2",
        video_path=mp4,
        cover_path=cov16,
        cover_4x3_path=cov43,
        title="测试标题：传入有效 4:3 封面",
        dry_run=True,
        data_dir=tmp_path,
    )
    assert res_with_4x3["ok"] is True
    assert res_with_4x3["cover_4x3_path"] == str(cov43)
    assert not any("4:3 封面文件不存在" in w for w in res_with_4x3["warnings"])

    missing_4x3 = tmp_path / "missing_4x3.png"
    res_missing = bilibili_publish_video(
        episode_id="polish_ep3",
        video_path=mp4,
        cover_path=cov16,
        cover_4x3_path=missing_4x3,
        title="测试标题：缺失 4:3 封面回落",
        dry_run=True,
        data_dir=tmp_path,
    )
    assert res_missing["ok"] is True
    assert any("4:3 封面文件不存在" in w for w in res_missing["warnings"])


def _build_mock_bilibili_page(*, has_4x3_entry: bool) -> tuple[MagicMock, list[str]]:
    uploaded_files: list[str] = []

    class _FakeLocator:
        def __init__(self, selector: str) -> None:
            self.selector = selector

        @property
        def first(self) -> "_FakeLocator":
            return self

        @property
        def last(self) -> "_FakeLocator":
            return self

        def count(self) -> int:
            if "4\\s*[:：]\\s*3" in self.selector:
                return 1 if has_4x3_entry else 0
            return 1

        def is_visible(self, timeout: int | None = None) -> bool:  # noqa: ARG002
            if "4\\s*[:：]\\s*3" in self.selector:
                return has_4x3_entry
            return True

        def click(self, **kwargs) -> None:  # noqa: ARG002
            return None

        def scroll_into_view_if_needed(self) -> None:
            return None

        def fill(self, value: str) -> None:  # noqa: ARG002
            return None

        def press(self, key: str) -> None:  # noqa: ARG002
            return None

        def inner_text(self) -> str:
            return "上传完成 100%"

        def set_input_files(self, path: str) -> None:
            uploaded_files.append(path)

    page = MagicMock()
    page.locator.side_effect = lambda sel: _FakeLocator(sel)
    page.evaluate.return_value = {"data": {"arc_audits": []}}
    return page, uploaded_files


@pytest.mark.parametrize("cover43_api_ok", [True, False])
def test_bilibili_publish_cover_4x3_modal_branch_and_fallback(tmp_path: Path, cover43_api_ok: bool) -> None:
    """Verify API cover upload replaces DOM cropper modal, injects `cover`/`cover43`, and falls back gracefully on 4:3 error."""
    import json as _json

    mp4, cov16, cov43 = _make_fake_media(tmp_path)
    state_dir = tmp_path / "ops"
    state_dir.mkdir(parents=True, exist_ok=True)
    (state_dir / "bilibili_storage_state.json").write_text("{}", encoding="utf-8")

    fake_page, _ = _build_mock_bilibili_page(has_4x3_entry=cover43_api_ok)
    registered_routes: dict[str, object] = {}
    fake_page.route.side_effect = lambda pattern, handler: registered_routes.__setitem__(pattern, handler)

    post_call_idx = {"n": 0}
    continued_payloads: list[str] = []

    def _fake_post(url: str, **kwargs):  # noqa: ARG001
        idx = post_call_idx["n"]
        post_call_idx["n"] += 1
        if idx == 0:
            return MagicMock(ok=True, status=200, json=lambda: {"code": 0, "data": {"url": "//i0.hdslb.com/cov16.png"}})
        if cover43_api_ok:
            return MagicMock(ok=True, status=200, json=lambda: {"code": 0, "data": {"url": "//i0.hdslb.com/cov43.png"}})
        return MagicMock(ok=True, status=200, json=lambda: {"code": -400, "message": "4:3 rejected"})

    fake_context = MagicMock()
    fake_context.new_page.return_value = fake_page
    fake_context.cookies.return_value = [{"name": "bili_jct", "value": "csrf_tok"}]
    fake_context.request.post.side_effect = _fake_post
    fake_browser = MagicMock()
    fake_browser.new_context.return_value = fake_context
    fake_pw = MagicMock()
    fake_pw.chromium.launch.return_value = fake_browser
    fake_cm = MagicMock()
    fake_cm.__enter__.return_value = fake_pw
    fake_cm.__exit__.return_value = False

    def _fake_click(**kwargs) -> None:  # noqa: ARG001
        handler = next(
            (h for pat, h in registered_routes.items() if hasattr(pat, "search") and pat.search("/x/vupre/web/draft/add")),
            None,
        )
        if callable(handler):
            fake_route = MagicMock()
            fake_route.request.url = "https://member.bilibili.com/x/vupre/web/draft/add"
            fake_route.request.method = "POST"
            fake_route.request.post_data = _json.dumps({"title": "测试", "cover": "", "cover43": "", "ai_cover": 1})
            fake_route.continue_.side_effect = lambda **kw: continued_payloads.append(kw.get("post_data", ""))
            handler(fake_route)

    orig_locator = fake_page.locator.side_effect

    def _patched_locator(sel: str):
        loc = orig_locator(sel)
        if "submit-draft" in sel:
            loc.click = _fake_click
        return loc

    fake_page.locator.side_effect = _patched_locator

    with (
        patch("citeline.ops.bilibili.bilibili_check_session", return_value={"ok": True, "uname": "tester"}),
        patch("playwright.sync_api.sync_playwright", return_value=fake_cm),
    ):
        res = bilibili_publish_video(
            episode_id=f"polish_modal_{int(cover43_api_ok)}",
            video_path=mp4,
            cover_path=cov16,
            cover_4x3_path=cov43,
            title="测试标题：接口直传封面与提交注入",
            mode="draft",
            data_dir=tmp_path,
        )

    assert res["ok"] is True
    assert res["cover_uploaded"] is True
    assert res["cover_url"] == "https://i0.hdslb.com/cov16.png"
    assert res["cover_injected"] is True
    assert len(continued_payloads) == 1
    injected = _json.loads(continued_payloads[0])
    assert injected["cover"] == "https://i0.hdslb.com/cov16.png"
    assert injected["ai_cover"] == 0
    if cover43_api_ok:
        assert res["cover_4x3_uploaded"] is True
        assert res["cover_4x3_url"] == "https://i0.hdslb.com/cov43.png"
        assert res["cover_4x3_injected"] is True
        assert injected["cover43"] == "https://i0.hdslb.com/cov43.png"
        assert res["cover_4x3_warning"] == ""
    else:
        assert res["cover_4x3_uploaded"] is False
        assert res["cover_4x3_injected"] is False
        assert not injected.get("cover43")
        assert "4:3" in res["cover_4x3_warning"]


# 2. Playwright route guard for commentary/evidence.py and produce/evidence_shot.py


@pytest.mark.parametrize(
    "installer",
    [
        commentary_evidence._install_public_route_guard,
        evidence_shot._install_public_route_guard,
    ],
)
def test_playwright_route_guard_filters_unsafe_urls_and_allows_data_about(installer) -> None:
    captured: list = []
    fake_page = MagicMock()
    fake_page.route.side_effect = lambda pattern, handler: captured.append((pattern, handler))

    installer(fake_page)
    assert len(captured) == 1
    assert captured[0][0] == "**/*"
    handler = captured[0][1]

    def _invoke(url: str) -> tuple[bool, bool]:
        route = MagicMock()
        route.request = SimpleNamespace(url=url)
        handler(route)
        return route.continue_.called, route.abort.called

    # Allowed: data:, about:blank, and public http(s)
    assert _invoke("data:text/html,<h1>ok</h1>") == (True, False)
    assert _invoke("about:blank") == (True, False)
    with patch("citeline.shared.url_safety.socket.getaddrinfo", return_value=[]):
        assert _invoke("https://example.com/news") == (True, False)

    # Blocked: non-http(s) and private/loopback
    for bad in (
        "file:///etc/passwd",
        "ftp://example.com/a",
        "http://127.0.0.1:8080/internal",
        "http://169.254.169.254/latest/meta-data/",
        "http://localhost/admin",
    ):
        assert _invoke(bad) == (False, True), f"expected abort for {bad}"


def test_commentary_capture_registers_route_guard_for_external_url_only(tmp_path: Path) -> None:
    for target_url, expect_route in [
        ("https://example.com/article", True),
        (f"file://{(tmp_path / 'local.html').as_posix()}", False),
    ]:
        mock_page = MagicMock()
        mock_page.goto.side_effect = RuntimeError("stop after goto")
        mock_ctx = MagicMock()
        mock_ctx.new_page.return_value = mock_page
        mock_browser = MagicMock()
        mock_browser.new_context.return_value = mock_ctx
        mock_pw = MagicMock()
        mock_pw.chromium.launch.return_value = mock_browser
        mock_cm = MagicMock()
        mock_cm.__enter__.return_value = mock_pw
        mock_cm.__exit__.return_value = False

        with patch("playwright.sync_api.sync_playwright", return_value=mock_cm):
            commentary_evidence.capture_official_redline_card(
                target_url,
                ["quote"],
                "src",
                tmp_path / "out.png",
            )
        if expect_route:
            mock_page.route.assert_called_once()
            assert mock_page.route.call_args.args[0] == "**/*"
        else:
            mock_page.route.assert_not_called()


# 3. publish_pack.py narrows jieba.posseg except to ImportError


def test_publish_pack_narrows_jieba_except_to_import_error() -> None:
    src = inspect.getsource(publish_pack._build_commentary_tags)
    tree = ast.parse(src)
    handlers = [
        node for node in ast.walk(tree) if isinstance(node, ast.ExceptHandler)
    ]
    assert handlers, "expected try/except around jieba.posseg"
    for h in handlers:
        assert isinstance(h.type, ast.Name) and h.type.id == "ImportError", (
            f"expected ImportError handler, got {ast.dump(h.type) if h.type else None}"
        )


# 4. script_eval.py strict_editorial >=7 topics & below 8-min lower bound non-blocking hint


def _make_brief_script(topic_count: int, chars_per_topic: int) -> tuple[VideoScript, list[InvestigationBrief]]:
    fill = "甲乙丙丁戊己庚辛壬癸子丑寅卯辰巳午未申酉戌亥"
    chapters = [
        ChapterSpec(chapter_id=f"ep_t{i}", label=f"第{i}条", title=f"第{i}条新闻")
        for i in range(1, topic_count + 1)
    ]
    briefs = []
    lines = []
    for i in range(1, topic_count + 1):
        txt = (fill * (chars_per_topic // len(fill) + 2))[:chars_per_topic]
        stmt = f"第{i}条新闻核心事实。"
        briefs.append(
            InvestigationBrief(
                topic_id=f"t{i}",
                title=f"第{i}条新闻",
                claims=[
                    FactClaim(
                        claim_id=f"C{i}",
                        statement=stmt,
                        depth_level=InvestigationDepth.L1_TIMELINE,
                        citations=[
                            CitationSpan(
                                item_id="0123456789abcdef0123456789abcdef",
                                char_start=0,
                                char_end=len(stmt),
                                quote=stmt,
                            )
                        ],
                    )
                ],
            )
        )
        lines.append(
            ScriptLine(
                line_id=i,
                chapter_id=f"ep_t{i}",
                claim_id=f"C{i}",
                tts_group=i,
                shot_type="context_clean",
                display_text=txt,
                spoken_text=txt,
            )
        )
    return VideoScript(topic_id="polish_dur", title="体量测试", chapters=chapters, lines=lines), briefs


def test_script_eval_emits_non_blocking_hint_for_7_plus_short_topics() -> None:
    profile = ShowProfile(strict_editorial_eval=True, story_target_chars_min=120)
    sc, briefs = _make_brief_script(7, 270)  # total 1890 < 2040, avg 270 < 280
    rep = evaluate_episode_script(sc, briefs, profile=profile)
    assert any("280" in n and "下沿" in n for n in rep.duration_notices)
    assert not any("280" in b for b in rep.blocking_issues)
