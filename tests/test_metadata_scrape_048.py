"""0.48.0 元数据与封面刮削：Bangumi 客户端、匹配、非破坏写入与对话框。"""
from __future__ import annotations

import io
import json
import time
import urllib.error
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from dslb.config import AppConfig
from dslb.core.metadata_scraper import (
    AUTO_MATCH_MIN_SCORE,
    BangumiClient,
    MetadataScrapeService,
    MetadataScrapeError,
    NeteaseSourceAdapter,
    OpenLibrarySourceAdapter,
    QQMusicSourceAdapter,
    ScrapeCandidate,
    TVmazeSourceAdapter,
    WikipediaSourceAdapter,
    apply_manual_metadata,
    apply_scrape_candidate,
    auto_sources_for_category,
    choose_best_candidate,
    rank_candidates,
    score_candidate,
)
from dslb.core.organize import LibraryManager
from dslb.core.thumbnails import ThumbnailService


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _image_bytes(color=(30, 100, 210), size=(240, 320)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


class _FakeResponse:
    def __init__(self, payload=None, *, raw: bytes | None = None, headers: dict | None = None):
        self._raw = raw if raw is not None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.headers = headers or {"Content-Type": "application/json; charset=utf-8"}

    def read(self, n: int = -1):
        return self._raw if n is None or n < 0 else self._raw[:n]

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _raw_subject(**overrides):
    base = {
        "id": 400602,
        "type": 2,
        "name": "葬送のフリーレン",
        "name_cn": "葬送的芙莉莲",
        "summary": "<p>勇者之旅结束后的故事。<br>第二行</p>",
        "date": "2023-09-29",
        "platform": "TV",
        "images": {
            "large": "https://lain.bgm.tv/pic/cover/l/demo.jpg",
            "common": "https://lain.bgm.tv/pic/cover/c/demo.jpg",
        },
        "infobox": [
            {"key": "导演", "value": "斎藤圭一郎"},
            {"key": "动画制作", "value": "MADHOUSE"},
            {"key": "别名", "value": [{"v": "Frieren"}, {"v": "葬送的芙莉蓮"}]},
        ],
        "tags": [
            {"name": "奇幻", "count": 900}, {"name": "治愈", "count": 800},
            {"name": "公路片", "count": 700},
        ],
        "rating": {"score": 8.5, "rank": 43, "total": 1000},
        "collection": {"collect": 12345},
    }
    base.update(overrides)
    return base


def _candidate(title: str, source_id: str = "1", **overrides) -> ScrapeCandidate:
    data = dict(
        source="bangumi",
        source_id=source_id,
        subject_type=2,
        title=title,
        name=title,
        creator="导演A",
        description="候选简介",
        tags=["奇幻", "治愈"],
        year=2023,
        cover_url="https://lain.bgm.tv/pic/cover/l/demo.jpg",
        source_url=f"https://bgm.tv/subject/{source_id}",
        community_score=8.0,
        collection_total=100,
    )
    data.update(overrides)
    return ScrapeCandidate.from_dict(data)


class _FakeService:
    def __init__(self):
        self.search_calls: list[tuple[str, str, str]] = []
        self.cover_calls: list[str] = []
        self.fail_titles: set[str] = set()
        self.auto_map = {
            "anime": ("bangumi",), "manga": ("bangumi",),
            "music": ("netease", "qqmusic"),
        }

    def source_list(self):
        return [
            ("bangumi", "Bangumi"), ("netease", "网易云音乐"),
            ("qqmusic", "QQ音乐"), ("tvmaze", "TVmaze"),
            ("openlibrary", "Open Library"),
        ]

    def label_for(self, source: str) -> str:
        return dict(self.source_list()).get(source, source)

    def auto_sources(self, kind: str, family: str = "") -> tuple[str, ...]:
        return self.auto_map.get(kind, ())

    def search(self, source: str, keyword: str, *, kind: str = "", family: str = "", limit: int = 8):
        self.search_calls.append((source, keyword, kind))
        if keyword in self.fail_titles:
            raise MetadataScrapeError("模拟网络失败")
        return [_candidate(keyword, source_id=str(9000 + len(self.search_calls)), source=source)]

    def search_auto(self, keyword: str, *, kind: str = "", family: str = "", limit: int = 8, early_stop: bool = True):
        sources = self.auto_sources(kind, family)
        if not sources:
            return [], ["没有自动来源"], False
        cands = self.search(sources[0], keyword, kind=kind, family=family, limit=limit)
        return cands, [], True

    def fetch_cover_bytes(self, url: str, *, max_bytes: int = 0):
        self.cover_calls.append(url)
        return _image_bytes()


def _wait_idle(dialog, qapp, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while dialog._busy and time.time() < deadline:
        qapp.processEvents()
        QTest.qWait(10)
    qapp.processEvents()
    assert not dialog._busy, "后台刮削任务未在超时内完成"


def test_bangumi_search_request_parse_and_cover_fetch(monkeypatch):
    seen: list = []

    def fake_urlopen(req, timeout=None):
        seen.append(req)
        if str(req.full_url).startswith("https://api.bgm.tv"):
            return _FakeResponse({"total": 1, "limit": 3, "offset": 0, "data": [_raw_subject()]})
        if "not-image" in str(req.full_url):
            return _FakeResponse(raw=b"<html>not image</html>", headers={"Content-Type": "text/html"})
        return _FakeResponse(raw=_image_bytes(), headers={"Content-Type": "image/png"})

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    import dslb.core.metadata_scraper as ms_mod

    class _FakeCoverOpener:
        def open(self, req, timeout=None):
            return fake_urlopen(req, timeout=timeout)

    monkeypatch.setattr(ms_mod, "_validated_cover_opener", lambda allow: _FakeCoverOpener())
    client = BangumiClient(cache_path=None, min_interval=0, max_attempts=1)
    candidates = client.search("葬送的芙莉莲", (2,), limit=3)
    assert len(candidates) == 1
    cand = candidates[0]
    assert cand.source_id == "400602" and cand.title == "葬送的芙莉莲"
    assert cand.name == "葬送のフリーレン"
    assert cand.creator == "斎藤圭一郎"
    assert cand.description == "勇者之旅结束后的故事。\n第二行"
    assert cand.tags == ["奇幻", "治愈", "公路片"]
    assert cand.year == 2023 and cand.date == "2023-09-29" and cand.platform == "TV"
    assert cand.cover_url == "https://lain.bgm.tv/pic/cover/l/demo.jpg"
    assert cand.source_url == "https://bgm.tv/subject/400602"
    assert cand.community_score == 8.5 and cand.rank == 43 and cand.collection_total == 12345
    assert cand.aliases == ["Frieren", "葬送的芙莉蓮"]

    req = seen[0]
    assert req.get_method() == "POST"
    assert "limit=3" in req.full_url and req.full_url.endswith("/v0/search/subjects?limit=3&offset=0")
    headers = {k.lower(): v for k, v in req.header_items()}
    assert "DSLB/" in headers["user-agent"] and "DS'Local Base" in headers["user-agent"]
    body = json.loads(req.data.decode("utf-8"))
    assert body["keyword"] == "葬送的芙莉莲" and body["sort"] == "match"
    assert body["filter"]["type"] == [2] and body["filter"]["nsfw"] is False

    cover = client.fetch_cover_bytes("https://lain.bgm.tv/pic/cover/l/demo.jpg")
    assert cover[:8] == b"\x89PNG\r\n\x1a\n"
    with pytest.raises(MetadataScrapeError):
        client.fetch_cover_bytes("https://example.com/cover.jpg")
    with pytest.raises(MetadataScrapeError):
        client.fetch_cover_bytes("https://lain.bgm.tv/pic/cover/l/not-image.jpg")


def test_bangumi_cache_success_only_and_persists(tmp_path, monkeypatch):
    calls: list[str] = []
    scripted = [
        _FakeResponse({"total": 1, "data": [_raw_subject()]}),
        _FakeResponse({"total": 1, "data": [_raw_subject(id=2, name_cn="另一部")]}),
    ]

    def fake_urlopen(req, timeout=None):
        calls.append(req.full_url)
        if len(calls) == 2:
            raise urllib.error.URLError("offline")
        payload = scripted.pop(0)
        return payload

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    cache = tmp_path / "bangumi_search.json"
    client = BangumiClient(cache_path=cache, min_interval=0, max_attempts=1)
    first = client.search("葬送的芙莉莲", (2,), limit=3)
    second = client.search("葬送的芙莉莲", (2,), limit=3)
    assert len(first) == 1 and len(second) == 1 and len(calls) == 1
    saved = json.loads(cache.read_text(encoding="utf-8"))
    assert saved["version"] == 1 and len(saved["entries"]) == 1

    # 新实例从磁盘缓存命中，不再发请求
    again = BangumiClient(cache_path=cache, min_interval=0, max_attempts=1)
    assert len(again.search("葬送的芙莉莲", (2,), limit=3)) == 1
    assert len(calls) == 1

    # 失败不缓存：第一次失败，第二次重试成功；失败结果不写入磁盘
    before = cache.stat().st_mtime_ns
    with pytest.raises(MetadataScrapeError):
        again.search("会失败的查询", (2,), limit=3)
    cached_after_fail = json.loads(cache.read_text(encoding="utf-8"))
    assert len(cached_after_fail["entries"]) == 1
    assert again.search("会失败的查询", (2,), limit=3)
    assert len(calls) == 3
    assert cache.stat().st_mtime_ns >= before


def test_match_scoring_and_auto_threshold():
    exact = _candidate("葬送的芙莉莲")
    exact.name = "葬送のフリーレン"
    exact.aliases = ["Frieren"]
    assert score_candidate("葬送的芙莉莲", exact) == 1.0
    assert score_candidate("葬送のフリーレン", exact) == 1.0
    assert score_candidate("不相关标题", exact) < 0.5

    alias_exact = _candidate("Sousou no Frieren")
    alias_exact.aliases = ["葬送的芙莉莲"]
    alias_exact.name = "Sousou no Frieren"
    assert score_candidate("葬送的芙莉莲", alias_exact) == 1.0

    top, state = choose_best_candidate("葬送的芙莉莲", [exact, _candidate("其他作品", "2")])
    assert state == "matched" and top is not None and top.source_id == exact.source_id

    twin_a = _candidate("葬送的芙莉莲", "11")
    twin_b = _candidate("葬送的芙莉莲", "12", creator="导演B")
    top, state = choose_best_candidate("葬送的芙莉莲", [twin_a, twin_b])
    assert top is None and state == "review"
    duplicate = _candidate("葬送的芙莉莲", "13")
    top, state = choose_best_candidate("葬送的芙莉莲", [twin_a, duplicate])
    assert state == "matched" and top is not None and top.source_id == "11"
    top, state = choose_best_candidate("葬送的芙莉莲", [])
    assert top is None and state == "not_found"
    assert choose_best_candidate("不相关标题", [exact])[1] == "review"
    ranked = rank_candidates("葬送的芙莉莲", [_candidate("其他作品", "2"), exact])
    assert ranked[0].source_id == exact.source_id
    assert ranked[0].match_score >= AUTO_MATCH_MIN_SCORE


def test_apply_scrape_fills_empty_and_protects_manual_cover(vault, tmp_path):
    c = vault.catalog
    item_id = "meta_scrape_item_1"
    c.create_item(
        "anime", "本地标题", creator="", description="", tags=["本地标签"], item_id=item_id
    )
    thumbs = ThumbnailService(c, vault.root)
    manual_src = tmp_path / "manual.png"
    manual_src.write_bytes(_image_bytes((200, 30, 30)))
    thumbs.set_manual_cover(item_id, manual_src)
    assert thumbs.is_manual_cover(item_id)

    called: list[str] = []

    def should_not_fetch(url: str):
        called.append(url)
        return _image_bytes()

    cand = _candidate(
        "刮削标题", source_id="400602", creator="导演A", description="刮削简介",
        tags=["奇幻", "本地标签"], year=2024,
    )
    res = apply_scrape_candidate(
        c, thumbs, item_id, cand,
        cover_fetcher=should_not_fetch,
    )
    item = c.get_item(item_id)
    assert item["title"] == "本地标题"  # 已有标题默认保留
    assert item["creator"] == "导演A" and item["description"] == "刮削简介"
    assert item["year"] == 2024
    assert set(c.get_item_tags(item_id)) == {"本地标签", "奇幻"}
    assert res["fields"] == ["creator", "description", "year"]
    assert res["tags_added"] == ["奇幻"]
    assert res["cover_applied"] is False and "保留手动封面" in res["cover_error"]
    assert called == []
    assert thumbs.is_manual_cover(item_id)
    meta = json.loads(c.get_item(item_id)["meta_json"])
    assert meta["cover_mode"] == "manual" and meta.get("cover_manual_rel")
    rec = meta["metadata_scrape"]
    assert rec["source"] == "bangumi" and rec["source_id"] == "400602"
    assert rec["source_url"] == "https://bgm.tv/subject/400602"
    assert rec["cover_applied"] is False and "creator" in rec["fields"]


def test_apply_scrape_overwrite_cover_and_cover_error_is_nonblocking(vault):
    c = vault.catalog
    item_id = "meta_scrape_item_2"
    c.create_item("manga", "旧标题", creator="旧作者", description="旧简介", item_id=item_id)
    thumbs = ThumbnailService(c, vault.root)
    cand = _candidate("新标题", source_id="305429", subject_type=1, creator="新作者", description="新简介")

    def broken_fetch(url: str):
        raise MetadataScrapeError("封面源不可用")

    res = apply_scrape_candidate(
        c, thumbs, item_id, cand,
        overwrite_existing=True,
        overwrite_manual_cover=True,
        cover_fetcher=broken_fetch,
    )
    item = c.get_item(item_id)
    assert item["title"] == "新标题" and item["creator"] == "新作者" and item["description"] == "新简介"
    assert res["ok"] is True and res["cover_applied"] is False and "封面源不可用" in res["cover_error"]
    assert thumbs.has_explicit_cover(item_id) is False

    res2 = apply_scrape_candidate(
        c, thumbs, item_id, cand,
        overwrite_existing=True, overwrite_manual_cover=True,
        cover_fetcher=lambda url: _image_bytes((10, 200, 80)),
    )
    assert res2["cover_applied"] is True
    rel = thumbs.scraped_cover_rel(item_id)
    assert rel and (vault.root / rel).is_file()
    meta = json.loads(c.get_item(item_id)["meta_json"])
    assert meta["cover_mode"] == "scraped" and "cover_manual_rel" not in meta
    assert thumbs.is_manual_cover(item_id) is False
    assert thumbs.has_explicit_cover(item_id) is True
    thumb_rel = thumbs.ensure_thumbnail(item_id, force=True)
    assert thumb_rel and (vault.root / thumb_rel).is_file()


def test_scraped_cover_priority_restore_and_edit_retains_cover(vault):
    c = vault.catalog
    item_id = "meta_scrape_item_3"
    c.create_item("anime", "原标题", item_id=item_id)
    thumbs = ThumbnailService(c, vault.root)
    rel = thumbs.set_scraped_cover(
        item_id, _image_bytes((120, 80, 220)),
        source={"source": "bangumi", "source_id": "1", "url": "https://lain.bgm.tv/x.jpg"},
    )
    assert (vault.root / rel).is_file()
    meta = json.loads(c.get_item(item_id)["meta_json"])
    assert meta["cover_scraped_source"]["source_id"] == "1"
    assert thumbs.scraped_cover_rel(item_id) == rel and thumbs.has_explicit_cover(item_id)
    assert thumbs.ensure_thumbnail(item_id, force=True)

    mgr = LibraryManager(c, vault.root)
    mgr.update_item(
        item_id, title="改名后", kind="anime", creator="作者", description="简介",
        tags=["本地标签"],
    )
    meta2 = json.loads(c.get_item(item_id)["meta_json"])
    assert meta2.get("cover_mode") == "scraped" and meta2.get("cover_scraped_rel") == rel
    assert (vault.root / rel).is_file()

    thumbs.restore_auto_cover(item_id)
    meta3 = json.loads(c.get_item(item_id)["meta_json"])
    assert "cover_mode" not in meta3 and "cover_scraped_rel" not in meta3
    assert not any((vault.root / ".vault" / "covers").glob(f"{item_id}.*"))
    assert thumbs.has_explicit_cover(item_id) is False


def test_metadata_scrape_dialog_batch_match_apply_and_preview(qapp, vault):
    from dslb.ui.metadata_scrape_dialog import MetadataScrapeDialog

    c = vault.catalog
    iid1, iid2 = "scrape_dlg_1", "scrape_dlg_2"
    c.create_item("anime", "葬送的芙莉莲", creator="", description="", item_id=iid1)
    c.create_item("manga", "葬送的芙莉莲 漫画", creator="", description="", item_id=iid2)
    fake = _FakeService()
    dlg = MetadataScrapeDialog(c, vault.root, item_ids=[iid1, iid2], client=fake)
    dlg.show()
    qapp.processEvents()
    try:
        assert dlg.item_list.count() == 2
        assert dlg.query_edit.text() == "葬送的芙莉莲"
        dlg._select_all_items()
        qapp.processEvents()
        dlg.btn_match.click()
        _wait_idle(dlg, qapp)
        assert fake.search_calls == [
            ("bangumi", "葬送的芙莉莲", "anime"),
            ("bangumi", "葬送的芙莉莲 漫画", "manga"),
        ]
        assert dlg.source_combo.count() == 6
        assert dlg.source_combo.itemText(0) == "自动（按分类）"
        assert dlg._states[iid1] == "matched" and dlg._states[iid2] == "matched"
        assert dlg.candidate_list.count() == 1
        assert dlg.candidate_title.text() == "葬送的芙莉莲"
        assert "奇幻" in dlg.candidate_tags.text()
        assert "勇者" not in dlg.candidate_summary.toPlainText()  # fake 候选简介为“候选简介”
        assert "候选简介" in dlg.candidate_summary.toPlainText()
        assert "应用匹配项（2）" in dlg.btn_apply_matched.text()

        emitted: list[list[str]] = []
        dlg.changed.connect(lambda ids: emitted.append(list(ids)))
        dlg.btn_apply_matched.click()
        _wait_idle(dlg, qapp)
        assert dlg.changed_item_ids == sorted([iid1, iid2])
        assert emitted and emitted[-1] == sorted([iid1, iid2])
        for iid in (iid1, iid2):
            item = c.get_item(iid)
            assert item["title"] in ("葬送的芙莉莲", "葬送的芙莉莲 漫画")  # 默认不覆盖已有标题
            assert item["creator"] == "导演A" and item["description"] == "候选简介"
            assert item["year"] == 2023
            meta = json.loads(item["meta_json"])
            assert meta["cover_mode"] == "scraped"
            rec = meta["metadata_scrape"]
            assert rec["source"] == "bangumi" and rec["cover_applied"] is True
            assert dlg._states[iid] == "applied"
        assert fake.cover_calls
        # 关闭（非运行态）不阻塞
        dlg.close()
        qapp.processEvents()
    finally:
        if dlg.isVisible():
            dlg.close()
            qapp.processEvents()


def test_metadata_scrape_dialog_manual_search_and_ambiguous_review(qapp, vault):
    from dslb.ui.metadata_scrape_dialog import MetadataScrapeDialog

    c = vault.catalog
    iid = "scrape_dlg_review"
    c.create_item("anime", "人工确认测试", item_id=iid)

    class AmbiguousService:
        def __init__(self):
            self.calls = 0

        def source_list(self):
            return [("bangumi", "Bangumi")]

        def label_for(self, source):
            return "Bangumi"

        def auto_sources(self, kind, family=""):
            return ("bangumi",)

        def search(self, source, keyword, *, kind="", family="", limit=8):
            self.calls += 1
            return [_candidate("人工确认测试", "21"), _candidate("人工确认测试", "22")]

        def search_auto(self, keyword, *, kind="", family="", limit=8, early_stop=True):
            return self.search("bangumi", keyword, kind=kind, family=family, limit=limit), [], True

        def fetch_cover_bytes(self, url, *, max_bytes: int = 0):
            return _image_bytes()

    client = AmbiguousService()
    dlg = MetadataScrapeDialog(c, vault.root, item_ids=[iid], client=client)
    dlg.show()
    qapp.processEvents()
    try:
        dlg.query_edit.setText("人工确认测试")
        dlg.btn_search.click()
        _wait_idle(dlg, qapp)
        assert client.calls == 1 and dlg._states[iid] == "review"
        assert dlg.candidate_list.count() == 2
        assert dlg.candidate_list.currentRow() == -1  # 歧义候选不自动选中
        assert dlg.btn_apply_current.isEnabled() is True  # 预览仍显示第一候选，允许人工确认后应用
        dlg.candidate_list.setCurrentRow(1)
        qapp.processEvents()
        assert dlg._states[iid] == "matched"
        assert dlg._matches[iid].source_id == "22"
        assert dlg.btn_apply_matched.isEnabled()
        dlg.btn_close.click()
        qapp.processEvents()
    finally:
        if dlg.isVisible():
            dlg.close()
            qapp.processEvents()


def test_metadata_scrape_main_window_entry_menu_and_theme(qapp, vault, monkeypatch):
    from dslb.ui import main_window as mw_mod
    from dslb.ui.theme import build_qss

    qss_light = build_qss("light")
    qss_dark = build_qss("dark")
    for qss in (qss_light, qss_dark):
        assert "$" not in qss
        for selector in (
            "QDialog#metadataScrapeDialog", "QFrame#scrapePreviewCard",
            "QListWidget#scrapeItemList", "QListWidget#scrapeCandidateList",
            "QLabel#scrapeCover", "QLabel#candidateTitle", "QTextBrowser#scrapeSummary",
            "QProgressBar#scrapeProgress", "QLabel#scrapeBadge",
        ):
            assert selector in qss, selector

    c = vault.catalog
    iid = "scrape_mw_item"
    c.create_item("anime", "主窗口入口测试", item_id=iid)
    opened: list[dict] = []

    from PySide6.QtWidgets import QWidget

    class FakeDialog(QWidget):
        def __init__(self, catalog, vault_root, parent=None, *, item_ids=None, client=None, auto_match=False, focus_pending=False, embedded=False):
            super().__init__(parent)
            opened.append({"item_ids": item_ids, "root": Path(vault_root), "auto_match": auto_match, "focus_pending": focus_pending, "embedded": embedded})
            self.changed_item_ids = []

        def set_page(self, *_args, **_kwargs):
            return None

    monkeypatch.setattr(mw_mod, "MetadataScrapeDialog", FakeDialog)
    win = mw_mod.MainWindow(
        vault, config=AppConfig(vault_root=str(vault.root), auto_thumbnails=False)
    )
    win.show()
    qapp.processEvents()
    try:
        rail = win._rail_buttons.get("元数据与工具")
        assert rail is not None and "刮削" in rail.toolTip()
        win._select_item_ids([iid])
        qapp.processEvents()
        menu = win._build_item_context_menu(win._selected_rows())
        texts = [act.text() for act in menu.actions()]
        assert any("刮削元数据与封面" in text for text in texts)
        rail.click()
        qapp.processEvents()
        assert opened and opened[-1]["item_ids"] is None and opened[-1]["embedded"] is True
        assert opened[-1]["focus_pending"] is False
        assert win._current_workspace == "metadata"
        # 0.51：再次点轨道入口复用已打开的内嵌页面（不带入旧选择，也不新建窗口）
        rail.click()
        qapp.processEvents()
        assert len(opened) == 1 and opened[-1]["item_ids"] is None
        # 右键显式带入所选条目时重建页面
        win._open_metadata_scrape([iid])
        assert opened[-1]["item_ids"] == [iid] and opened[-1]["embedded"] is True
        assert opened[-1]["focus_pending"] is True
    finally:
        win._quitting = True
        win.close()
        qapp.processEvents()


def test_pending_list_excludes_scraped_and_unsupported_and_clears_after_apply(qapp, vault):
    from dslb.ui.metadata_scrape_dialog import MetadataScrapeDialog

    c = vault.catalog
    c.create_item("anime", "待刮削番剧", item_id="pend_anime")
    c.create_item("music", "待刮削音乐", item_id="pend_music")
    c.create_item("anime", "已刮削番剧", item_id="done_anime")
    c.set_item_meta_keys("done_anime", {"metadata_scrape": {"source": "bangumi", "source_id": "1"}})
    c.create_item("photo", "图片条目", item_id="skip_photo")
    c.create_item("home_video", "个人视频条目", item_id="skip_home")
    c.create_item("docs", "资料条目", item_id="skip_docs")

    # Catalog 过滤：scraped=False 排除已完成；scraped=True 仅已完成
    unscraped_ids = {row["id"] for row in c.list_items(limit=100, scraped=False)}
    scraped_ids = {row["id"] for row in c.list_items(limit=100, scraped=True)}
    assert {"pend_anime", "pend_music", "skip_photo", "skip_home", "skip_docs"} <= unscraped_ids
    assert "done_anime" not in unscraped_ids and scraped_ids == {"done_anime"}
    assert c.count_items(scraped=False) == len(unscraped_ids)

    fake = _FakeService()
    dlg = MetadataScrapeDialog(c, vault.root, client=fake)
    dlg.show()
    qapp.processEvents()
    try:
        assert dlg._pending_mode is True
        assert dlg.left_title_label.text() == "待刮削条目"
        assert set(dlg._item_by_id) == {"pend_anime", "pend_music"}
        assert all(iid not in dlg._item_by_id for iid in ("done_anime", "skip_photo", "skip_home", "skip_docs"))
        assert dlg.item_list.count() == 2

        dlg._select_all_items()
        qapp.processEvents()
        dlg.btn_match.click()
        _wait_idle(dlg, qapp)
        assert dlg._states["pend_anime"] == "matched" and dlg._states["pend_music"] == "matched"
        dlg.btn_apply_matched.click()
        _wait_idle(dlg, qapp)
        assert set(dlg.changed_item_ids) == {"pend_anime", "pend_music"}
        # 待刮削模式下应用完成即从列表移除
        assert dlg.item_list.count() == 0 and not dlg._item_by_id
        assert "已移出待刮削列表 2 项" in dlg.status_label.text()
        dlg.close()
        qapp.processEvents()
    finally:
        if dlg.isVisible():
            dlg.close()
            qapp.processEvents()

    # 模拟关闭后重新打开：已刮削的不再出现，也无需重新选中；全部完成时给出空态说明
    dlg2 = MetadataScrapeDialog(c, vault.root, client=_FakeService())
    dlg2.show()
    qapp.processEvents()
    try:
        assert dlg2._pending_mode is True and dlg2.item_list.count() == 0 and not dlg2._item_by_id
        assert "没有待刮削条目" in dlg2.status_label.text()
        assert "已刮削条目、照片、个人视频、资料已自动排除" in dlg2.status_label.text()
    finally:
        dlg2.close()
        qapp.processEvents()

    # 从主库右键显式选入时仍允许重新刮削已刮削/非默认列表条目
    dlg3 = MetadataScrapeDialog(c, vault.root, client=_FakeService(), item_ids=["done_anime", "skip_photo"])
    dlg3.show()
    qapp.processEvents()
    try:
        assert dlg3._pending_mode is False
        assert dlg3.left_title_label.text() == "已选条目"
        assert set(dlg3._item_by_id) == {"done_anime", "skip_photo"}
        assert dlg3.item_list.count() == 2
    finally:
        dlg3.close()
        qapp.processEvents()


def test_right_click_scrape_focuses_selected_in_all_pending_and_removes_after_apply(qapp, vault):
    from dslb.ui.metadata_scrape_dialog import MetadataScrapeDialog

    c = vault.catalog
    c.create_item("anime", "葬送的芙莉莲", item_id="rt_focus_a")
    c.create_item("anime", "葬送的芙莉莲 第二季", item_id="rt_focus_b")
    fake = _FakeService()
    # 右键入口：focus_pending=True，应列出全部未刮削条目，并只选中刚右键的那条
    dlg = MetadataScrapeDialog(
        c, vault.root, item_ids=["rt_focus_b"], client=fake, focus_pending=True
    )
    dlg.show()
    qapp.processEvents()
    try:
        assert dlg._pending_mode is True
        assert dlg.left_title_label.text() == "待刮削条目"
        assert set(dlg._item_by_id) == {"rt_focus_a", "rt_focus_b"}
        assert dlg.item_list.count() == 2
        assert dlg._current_item_id() == "rt_focus_b"
        selected = {
            dlg.item_list.item(i).data(Qt.ItemDataRole.UserRole)
            for i in range(dlg.item_list.count())
            if dlg.item_list.item(i).isSelected()
        }
        assert selected == {"rt_focus_b"}
        # 只刮削刚选的一条：应用后它从待刮削列表移除，其他未刮削条目仍在并可继续
        dlg.btn_match.click()
        _wait_idle(dlg, qapp)
        assert dlg._states["rt_focus_b"] == "matched" and dlg._states["rt_focus_a"] == "idle"
        dlg.btn_apply_matched.click()
        _wait_idle(dlg, qapp)
        assert dlg.changed_item_ids == ["rt_focus_b"]
        assert set(dlg._item_by_id) == {"rt_focus_a"}
        assert dlg.item_list.count() == 1
        assert dlg._current_item_id() == "rt_focus_a"
        assert "已移出待刮削列表 1 项" in dlg.status_label.text()
        assert "1/1 项" in dlg.item_count_label.text()
        dlg.close()
        qapp.processEvents()
    finally:
        if dlg.isVisible():
            dlg.close()
            qapp.processEvents()

    # 导入后自动匹配 / 直接显式指定仍保持「已选条目」模式，不影响既有批量流程与重刮
    dlg2 = MetadataScrapeDialog(c, vault.root, item_ids=["rt_focus_a"], client=_FakeService())
    dlg2.show()
    qapp.processEvents()
    try:
        assert dlg2._pending_mode is False
        assert dlg2.left_title_label.text() == "已选条目"
        assert set(dlg2._item_by_id) == {"rt_focus_a"}
        dlg2.close()
        qapp.processEvents()
    finally:
        if dlg2.isVisible():
            dlg2.close()
            qapp.processEvents()

    # 右键已刮削条目：仍显示全部未刮削条目，并把该已刮削条目附加进列表以便重刮
    c.create_item("anime", "已刮削重刮测试", item_id="rt_done")
    c.set_item_meta_keys("rt_done", {"metadata_scrape": {"source": "bangumi", "source_id": "9"}})
    dlg3 = MetadataScrapeDialog(
        c, vault.root, item_ids=["rt_done"], client=_FakeService(), focus_pending=True
    )
    dlg3.show()
    qapp.processEvents()
    try:
        assert dlg3._pending_mode is True
        assert set(dlg3._item_by_id) == {"rt_focus_a", "rt_done"}
        assert dlg3._current_item_id() == "rt_done"
        dlg3.close()
        qapp.processEvents()
    finally:
        if dlg3.isVisible():
            dlg3.close()
            qapp.processEvents()


def test_multi_source_mapping_and_beyond_mis_match_fixed():
    assert auto_sources_for_category("music") == ("netease", "qqmusic", "wikipedia")
    assert auto_sources_for_category("movie") == ("bangumi", "wikipedia")
    assert auto_sources_for_category("series") == ("bangumi", "tvmaze", "wikipedia")
    assert auto_sources_for_category("book") == ("bangumi", "openlibrary", "wikipedia")
    assert auto_sources_for_category("photo") == ()

    # Bangumi 的「Beyond」专辑不应再被自动配给「Beyond - 真的爱你」
    bad_album = _candidate("Beyond", "229178", source="bangumi", creator="", subject_type=3)
    good_song = _candidate("真的爱你", "346075", source="netease", creator="Beyond", subject_type=3)
    assert score_candidate("Beyond - 真的爱你", bad_album) < AUTO_MATCH_MIN_SCORE
    assert score_candidate("Beyond - 真的爱你", good_song) >= 0.95
    assert choose_best_candidate("Beyond - 真的爱你", [bad_album]) == (None, "review")
    best, state = choose_best_candidate("Beyond - 真的爱你", [bad_album, good_song])
    assert state == "matched" and best is not None and best.source_id == "346075"


def test_metadata_service_multi_source_order_cache_and_errors(tmp_path):
    class Adapter:
        def __init__(self, source, rows=None, fail=False):
            self.source = source
            self.rows = rows or []
            self.fail = fail
            self.calls = 0

        def search(self, keyword, *, kind="", family="", limit=8):
            self.calls += 1
            if self.fail:
                raise ValueError("模拟来源不可用")
            return [ScrapeCandidate.from_dict(dict(row)) for row in self.rows]

    netease_song = _candidate(
        "真的爱你", "346075", source="netease", creator="Beyond", subject_type=3
    ).to_dict()
    qq_song = _candidate(
        "真的爱你", "004Gyue", source="qqmusic", creator="BEYOND", subject_type=3
    ).to_dict()
    netease_adapter = Adapter("netease", [netease_song])
    qq_adapter = Adapter("qqmusic", [qq_song])
    service = MetadataScrapeService(
        adapters={"netease": netease_adapter, "qqmusic": qq_adapter},
        cache_path=tmp_path / "search_cache.json",
    )
    assert service.source_list() == [("netease", "网易云音乐"), ("qqmusic", "QQ音乐")]
    assert service.auto_sources("music") == ("netease", "qqmusic")
    cands, errors, any_ok = service.search_auto("Beyond - 真的爱你", kind="music")
    assert any_ok and errors == [] and len(cands) == 1 and cands[0].source == "netease"
    assert netease_adapter.calls == 1 and qq_adapter.calls == 0  # 高置信命中提前停止

    # 缓存命中：第二次相同查询不再访问来源
    again = service.search("netease", "Beyond - 真的爱你", kind="music")
    assert len(again) == 1 and netease_adapter.calls == 1

    # 第一个来源失败：记录错误并继续 QQ；本次失败不写缓存
    netease_adapter.fail = True
    cands2, errors2, ok2 = service.search_auto("真的爱你", kind="music")
    assert ok2 and cands2 and errors2 and "网易云音乐" in errors2[0]
    assert qq_adapter.calls == 1
    # 失败结果没有缓存：恢复后再次查询会真正重新访问来源
    netease_adapter.fail = False
    service.search("netease", "真的爱你", kind="music")
    assert netease_adapter.calls == 3
    saved = json.loads((tmp_path / "search_cache.json").read_text(encoding="utf-8"))
    assert saved["version"] == 1 and saved["entries"]


def test_multi_source_adapters_parse_track_tvmaze_openlibrary(monkeypatch):
    from dslb.core.metadata_scraper import _fetch_json_url

    class Track:
        def __init__(self, tid, title, artist, album, year, cover):
            self.id = tid
            self.title = title
            self.artist = artist
            self.album = album
            self.year = year
            self.cover_url = cover

    class FakeMusicClient:
        def __init__(self, track):
            self.track = track

        def search_songs(self, query, *, limit=30, offset=0):
            return [self.track], False

    ne = NeteaseSourceAdapter(FakeMusicClient(
        Track("346075", "真的爱你", "Beyond", "Beyond 25th Anniversary", "2008",
              "http://p1.music.126.net/demo.jpg")
    ))
    qq = QQMusicSourceAdapter(FakeMusicClient(
        Track("004Gyue33FERTT", "真的爱你", "BEYOND", "BEYOND IV", "1989",
              "https://y.gtimg.cn/music/photo_new/T002R500x500M000demo.jpg")
    ))
    nc = ne.search("Beyond - 真的爱你")[0]
    qc = qq.search("Beyond - 真的爱你")[0]
    assert nc.source == "netease" and nc.title == "真的爱你" and nc.creator == "Beyond"
    assert nc.year == 2008 and nc.cover_url.startswith("https://p1.music.126.net/")
    assert "Beyond 25th Anniversary" in nc.description
    assert nc.source_url == "https://music.163.com/#/song?id=346075"
    assert qc.source == "qqmusic" and qc.year == 1989
    assert qc.source_url == "https://y.qq.com/n/ryqq/songDetail/004Gyue33FERTT"

    def fake_fetch(url, *, timeout, label):
        if label == "TVmaze":
            return [{
                "show": {
                    "id": 123, "name": "Three-Body", "premiered": "2023-01-15",
                    "type": "Scripted", "language": "Chinese", "genres": ["Drama", "Science-Fiction"],
                    "rating": {"average": 8.1},
                    "image": {"original": "https://static.tvmaze.com/uploads/images/original_untouched/1.jpg"},
                    "summary": "<p>改编自小说的剧集。</p>",
                    "url": "https://www.tvmaze.com/shows/123/three-body",
                }
            }]
        return {
            "docs": [{
                "key": "/works/OL1W", "title": "三体", "author_name": ["刘慈欣"],
                "first_publish_year": 2008, "cover_i": 9157544,
                "subject": ["Science fiction", "Fiction"], "first_sentence": ["文化大革命如火如荼进行的同时。"],
                "ratings_average": 4.5,
            }]
        }

    monkeypatch.setattr("dslb.core.metadata_scraper._fetch_json_url", fake_fetch)
    tv = TVmazeSourceAdapter().search("three body")[0]
    assert tv.source == "tvmaze" and tv.title == "Three-Body" and tv.year == 2023
    assert tv.creator == "" and tv.description == "改编自小说的剧集。"
    assert tv.cover_url.startswith("https://static.tvmaze.com/") and tv.community_score == 8.1
    book = OpenLibrarySourceAdapter().search("三体")[0]
    assert book.source == "openlibrary" and book.title == "三体" and book.creator == "刘慈欣"
    assert book.year == 2008 and book.cover_url == "https://covers.openlibrary.org/b/id/9157544-L.jpg"
    assert book.source_url == "https://openlibrary.org/works/OL1W"
    assert "Science fiction" in book.tags


def test_wikipedia_adapter_search_wikidata_parse_and_enrichment_fallback(monkeypatch):
    def fake_fetch(url, *, timeout, label):
        if "zh.wikipedia.org" in url:
            return {
                "query": {"pages": [
                    {
                        "index": 2, "pageid": 2, "title": "三体 (消歧义)",
                        "extract": "三体可以指：", "fullurl": "https://zh.wikipedia.org/wiki/三体_(消歧义)",
                        "pageprops": {"disambiguation": ""},
                    },
                    {
                        "index": 1, "pageid": 1, "title": "流浪地球 (电影)",
                        "extract": "《流浪地球》是2019年上映的中国大陆科幻电影，由郭帆执导。",
                        "fullurl": "https://zh.wikipedia.org/wiki/流浪地球_(电影)",
                        "thumbnail": {"source": "https://upload.wikimedia.org/wikipedia/zh/a.jpg?utm_source=x"},
                        "pageprops": {"wikibase_item": "Q100"},
                    },
                ]}
            }
        if "www.wikidata.org" in url and "ids=Q100" in url:
            return {
                "entities": {"Q100": {"claims": {
                    "P57": [{"mainsnak": {"datavalue": {"value": {"id": "Q200"}}}}],
                    "P136": [{"mainsnak": {"datavalue": {"value": {"id": "Q300"}}}}],
                    "P577": [{"mainsnak": {"datavalue": {"value": {"time": "+2019-02-05T00:00:00Z"}}}}],
                }}}
            }
        if "www.wikidata.org" in url and "Q200" in url and "Q300" in url:
            return {"entities": {
                "Q200": {"labels": {"zh-cn": {"value": "郭帆"}}},
                "Q300": {"labels": {"zh-cn": {"value": "科幻电影"}}},
            }}
        raise AssertionError(f"unexpected URL: {url}")

    monkeypatch.setattr("dslb.core.metadata_scraper._fetch_json_url", fake_fetch)
    adapter = WikipediaSourceAdapter(min_interval=0)
    cands = adapter.search("流浪地球", kind="movie", limit=5)
    assert len(cands) == 1
    c = cands[0]
    assert c.source == "wikipedia" and c.source_id == "Q100"
    assert c.title == "流浪地球" and c.name == "流浪地球 (电影)"
    assert "流浪地球 (电影)" in c.aliases and "流浪地球" in c.aliases
    assert c.creator == "郭帆" and c.year == 2019 and c.tags == ["科幻电影"]
    assert c.cover_url == "https://upload.wikimedia.org/wikipedia/zh/a.jpg"
    assert c.source_url == "https://zh.wikipedia.org/wiki/流浪地球_(电影)"
    assert c.subject_type == 6 and c.description.startswith("《流浪地球》是2019年")

    # Wikidata 被限流/失败时仍返回维基百科正文与封面，并退化为从简介提取年份
    def fake_no_wikidata(url, *, timeout, label):
        if "zh.wikipedia.org" in url:
            return fake_fetch(url, timeout=timeout, label=label)
        raise MetadataScrapeError("Wikidata 返回 HTTP 429")

    monkeypatch.setattr("dslb.core.metadata_scraper._fetch_json_url", fake_no_wikidata)
    fb = adapter.search("流浪地球", kind="movie", limit=5)
    assert len(fb) == 1 and fb[0].title == "流浪地球" and fb[0].year == 2019
    assert fb[0].creator == "" and fb[0].cover_url.startswith("https://upload.wikimedia.org/")


def test_apply_manual_metadata_fields_tags_cover_and_clear(vault, tmp_path):
    c = vault.catalog
    iid = "manual_meta_item"
    c.create_item("book", "旧标题", creator="旧作者", description="旧简介", tags=["旧标签"], item_id=iid)
    thumbs = ThumbnailService(c, vault.root)
    cover = tmp_path / "manual_cover.png"
    cover.write_bytes(_image_bytes((20, 160, 90)))
    res = apply_manual_metadata(
        c, thumbs, iid, title="新标题", creator="新作者", description="新简介",
        year=2024, tags="标签A, 标签B，标签A", cover_path=cover,
    )
    assert res["ok"] and res["changed"] and set(res["fields"]) == {"title", "creator", "description", "year", "tags"}
    item = c.get_item(iid)
    assert item["title"] == "新标题" and item["year"] == 2024
    assert c.get_item_tags(iid) == ["标签A", "标签B"] or set(c.get_item_tags(iid)) == {"标签A", "标签B"}
    assert thumbs.is_manual_cover(iid) and thumbs.has_explicit_cover(iid)
    meta = json.loads(item["meta_json"])
    assert meta["metadata_scrape"]["source"] == "manual" and meta["metadata_scrape"]["cover_applied"] is True
    assert meta["cover_mode"] == "manual"
    res2 = apply_manual_metadata(
        c, thumbs, iid, title="新标题", creator="新作者", description="新简介",
        year=2024, tags=["标签B"], clear_cover=True,
    )
    assert res2["changed"] and res2["cover_applied"]
    assert thumbs.has_explicit_cover(iid) is False
    assert c.get_item_tags(iid) == ["标签B"]
    assert json.loads(c.get_item(iid)["meta_json"])["metadata_scrape"]["cover_action"] == "auto"


def test_metadata_scrape_dialog_manual_edit_flow(qapp, vault, tmp_path, monkeypatch):
    from dslb.ui.metadata_scrape_dialog import MetadataScrapeDialog
    from PySide6.QtWidgets import QFileDialog

    c = vault.catalog
    iid = "manual_dlg_item"
    c.create_item("book", "手动填写测试", creator="", description="", item_id=iid)
    cover = tmp_path / "dlg_cover.png"
    cover.write_bytes(_image_bytes((210, 120, 40)))
    monkeypatch.setattr(
        QFileDialog, "getOpenFileName",
        staticmethod(lambda *a, **k: (str(cover), "图片文件")),
    )
    fake = _FakeService()
    dlg = MetadataScrapeDialog(c, vault.root, item_ids=[iid], client=fake)
    dlg.show()
    qapp.processEvents()
    try:
        assert dlg.source_combo.count() >= 3
        dlg.btn_manual.click()
        qapp.processEvents()
        assert dlg.detail_stack.currentWidget() is dlg.manual_card
        assert dlg.btn_manual.text() == "返回候选"
        dlg.manual_title_edit.setText("手动新标题")
        dlg.manual_creator_edit.setText("手动作者")
        dlg.manual_year_spin.setValue(2022)
        dlg.manual_tags_edit.setText("手动标签, 第二标签")
        dlg.manual_desc_edit.setPlainText("手动简介")
        dlg.btn_manual_cover.click()
        qapp.processEvents()
        assert "将设为手动封面" in dlg.manual_cover_label.text()
        emitted: list[list[str]] = []
        dlg.changed.connect(lambda ids: emitted.append(list(ids)))
        dlg.btn_manual_save.click()
        qapp.processEvents()
        assert dlg.changed_item_ids == [iid]
        assert emitted and emitted[-1] == [iid]
        item = c.get_item(iid)
        assert item["title"] == "手动新标题" and item["creator"] == "手动作者"
        assert item["description"] == "手动简介" and item["year"] == 2022
        assert set(c.get_item_tags(iid)) == {"手动标签", "第二标签"}
        meta = json.loads(item["meta_json"])
        assert meta["metadata_scrape"]["source"] == "manual"
        assert meta["cover_mode"] == "manual"
        assert dlg._states[iid] == "applied"
        dlg.btn_manual.click()
        qapp.processEvents()
        assert dlg.detail_stack.currentWidget() is dlg.preview_card
    finally:
        dlg.close()
        qapp.processEvents()


def test_import_dialog_scrape_option_and_auto_match_dialog(qapp, vault, tmp_path):
    from dslb.core.drafts import ItemDraft
    from dslb.ui.import_dialog import ImportDialog
    from dslb.ui.metadata_scrape_dialog import MetadataScrapeDialog

    candidate = ItemDraft(
        title="测试导入", kind="anime", files=[(tmp_path / "x.mp4", "x.mp4")]
    )
    imp = ImportDialog(
        [candidate],
        [{"key": "anime", "label": "番剧", "family": "video"}],
        [],
    )
    imp.show()
    qapp.processEvents()
    try:
        assert imp.scrape_after_import() is False
        assert "导入后刮削" in imp.chk_scrape_after_import.text()
        imp.chk_scrape_after_import.setChecked(True)
        assert imp.scrape_after_import() is True
    finally:
        imp.close()
        qapp.processEvents()

    c = vault.catalog
    iid = "auto_match_item"
    c.create_item("anime", "自动匹配测试", creator="", description="", item_id=iid)
    fake = _FakeService()
    dlg = MetadataScrapeDialog(c, vault.root, item_ids=[iid], client=fake, auto_match=True)
    dlg.show()
    qapp.processEvents()
    deadline = time.time() + 3
    while not fake.search_calls and time.time() < deadline:
        qapp.processEvents()
        QTest.qWait(10)
    _wait_idle(dlg, qapp)
    try:
        assert fake.search_calls and fake.search_calls[0][0] == "bangumi"
        assert dlg._states[iid] in ("matched", "review")
        assert dlg._matches.get(iid) is not None
        assert dlg.item_list.count() == 1
    finally:
        dlg.close()
        qapp.processEvents()


def test_main_window_import_scrape_check_schedules_auto_match_opener(qapp, vault, monkeypatch):
    from dslb.ui import main_window as mw_mod
    from dslb.core.drafts import ItemDraft
    from PySide6.QtWidgets import QDialog

    c = vault.catalog
    iid = "import_scrape_item"
    c.create_item("anime", "导入后刮削测试", item_id=iid)
    opened: list[tuple] = []

    class FakeImportDialog:
        def __init__(self, candidates, categories, known_tags, parent=None):
            self._drafts = list(candidates)

        def exec(self):
            return int(QDialog.DialogCode.Accepted)

        def selected_drafts(self):
            return list(self._drafts)

        def scrape_after_import(self):
            return True

    candidate = ItemDraft(
        title="导入后刮削测试", kind="anime",
        files=[(vault.root / "library" / "anime" / iid / "x.mp4", "x.mp4")],
    )
    monkeypatch.setattr(mw_mod, "ImportDialog", FakeImportDialog)
    win = mw_mod.MainWindow(
        vault, config=AppConfig(vault_root=str(vault.root), auto_thumbnails=False)
    )
    win.show()
    qapp.processEvents()
    try:
        started: list[tuple] = []
        monkeypatch.setattr(
            win, "_start_import",
            lambda payload, label, *, scrape_after_import=False: started.append(
                (payload, label, scrape_after_import)
            ),
        )
        win._present_import_candidates([candidate], [])
        assert started and started[-1][2] is True
        win._import_scrape_after = True
        win._worker = None
        win._import_dialog = None
        monkeypatch.setattr(
            win, "_open_metadata_scrape",
            lambda item_ids=None, *, auto_match=False: opened.append((item_ids, auto_match)),
        )
        win._on_import_succeeded(
            1, {"item_ids": [iid], "copied": 1, "duplicates": 0, "errors": 0, "outcomes": []}
        )
        assert win._pending_import_scrape_ids == [iid]
        win._on_worker_finished()
        QTest.qWait(40)
        qapp.processEvents()
        assert opened == [([iid], True)]
        assert win._pending_import_scrape_ids == []
    finally:
        win._quitting = True
        win.close()
        qapp.processEvents()
