"""自动匹配策略：首个匹配源立即采用/先显示候选，匹配所选显示加载状态。"""
from __future__ import annotations

import threading
import time

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _candidate(title: str, *, source: str = "bangumi", source_id: str = "1"):
    from dslb.core.metadata_scraper import ScrapeCandidate

    return ScrapeCandidate.from_dict({
        "source": source, "source_id": source_id, "subject_type": 2,
        "title": title, "name": title, "creator": "导演A",
        "description": "", "tags": [], "year": 2024,
        "cover_url": "", "source_url": "", "community_score": 0.0,
        "collection_total": 0,
    })


def _wait_idle(dialog, qapp, timeout: float = 5.0) -> None:
    deadline = time.time() + timeout
    while dialog._busy and time.time() < deadline:
        qapp.processEvents()
        from PySide6.QtTest import QTest

        QTest.qWait(10)
    qapp.processEvents()
    assert not dialog._busy, "后台匹配未在超时内结束"


def _make_dialog(qapp, vault, service, title="测试作品"):
    from dslb.ui.metadata_scrape_dialog import MetadataScrapeDialog

    iid = "match_progress_item"
    vault.catalog.create_item("anime", title, item_id=iid)
    dlg = MetadataScrapeDialog(vault.catalog, vault.root, item_ids=[iid], client=service)
    dlg.show()
    qapp.processEvents()
    dlg.item_list.selectAll()
    qapp.processEvents()
    return dlg, iid


class _MatchService:
    def __init__(self, first_title: str, second_title: str = "", *, block_second: bool = False):
        self.first_title = first_title
        self.second_title = second_title
        self.block_second = block_second
        self.calls: list[str] = []
        self.entered_second = threading.Event()
        self.release = threading.Event()

    def source_list(self):
        return [("bangumi", "Bangumi"), ("wikipedia", "维基百科")]

    def label_for(self, source: str) -> str:
        return dict(self.source_list()).get(source, source)

    def auto_sources(self, kind: str, family: str = "") -> tuple[str, ...]:
        return ("bangumi", "wikipedia")

    def search(self, source: str, keyword: str, *, kind: str = "", family: str = "", limit: int = 8):
        self.calls.append(source)
        if source == "bangumi":
            return [_candidate(self.first_title, source="bangumi", source_id="1")]
        self.entered_second.set()
        if self.block_second:
            self.release.wait(3.0)
        if not self.second_title:
            return []
        return [_candidate(self.second_title, source="wikipedia", source_id="2")]


def test_matched_first_source_stops_without_waiting_fallback(qapp, vault):
    from PySide6.QtTest import QTest

    service = _MatchService("测试作品", "测试作品", block_second=True)
    dlg, iid = _make_dialog(qapp, vault, service)
    try:
        dlg._start_match_selected()
        _wait_idle(dlg, qapp, timeout=2.0)
        assert service.calls == ["bangumi"]
        assert not service.entered_second.is_set()
        assert dlg._states[iid] == "matched"
        assert dlg.busy_spinner.is_running() is False
        assert "匹配所选" in dlg.btn_match.text()
    finally:
        service.release.set()
        dlg.close()
        qapp.processEvents()


def test_partial_candidate_shows_before_slow_fallback(qapp, vault):
    from PySide6.QtTest import QTest

    service = _MatchService("测试", "测试作品", block_second=True)
    dlg, iid = _make_dialog(qapp, vault, service)
    try:
        dlg._start_match_selected()
        assert service.entered_second.wait(2.0)
        deadline = time.time() + 2.0
        while time.time() < deadline and not dlg._candidates.get(iid):
            qapp.processEvents()
            QTest.qWait(10)
        assert dlg._busy is True
        assert dlg._candidates.get(iid), "首个来源返回后应先显示候选"
        assert dlg.candidate_list.count() >= 1
        assert dlg.busy_spinner.is_running() is True
        assert dlg.btn_match.text() == "匹配中…"
        assert "正在从" in dlg.status_label.text() or "候选" in dlg.status_label.text()

        service.release.set()
        _wait_idle(dlg, qapp)
        assert service.calls == ["bangumi", "wikipedia"]
        assert dlg._states[iid] == "matched"
        assert dlg._matches.get(iid) is not None
        assert dlg.busy_spinner.is_running() is False
        assert "匹配所选" in dlg.btn_match.text()
    finally:
        service.release.set()
        dlg.close()
        qapp.processEvents()


def test_cover_redirect_opener_is_reused():
    from dslb.core import metadata_scraper as ms

    ms._validated_cover_opener.cache_clear()
    try:
        first = ms._validated_cover_opener(ms._is_bangumi_cover_host)
        second = ms._validated_cover_opener(ms._is_bangumi_cover_host)
        assert first is second
        assert ms._validated_cover_opener.cache_info().hits >= 1
        configured = ms._validated_cover_opener(ms._is_configured_cover_host)
        assert configured is not first
    finally:
        ms._validated_cover_opener.cache_clear()


def test_busy_keeps_browsing_enabled_but_blocks_new_tasks(qapp, vault):
    service = _MatchService("测试作品")
    dlg, _iid = _make_dialog(qapp, vault, service)
    try:
        dlg._busy = True
        dlg._worker_kind = "match"
        dlg._refresh_action_state()
        assert dlg.item_filter_edit.isEnabled()
        assert dlg.item_list.isEnabled()
        assert dlg.candidate_list.isEnabled()
        assert dlg.query_edit.isEnabled()
        assert dlg.source_combo.isEnabled()
        assert dlg.btn_select_all.isEnabled()
        assert not dlg.btn_search.isEnabled()
        assert not dlg.btn_match.isEnabled()
        assert not dlg.btn_manual.isEnabled()
        assert not dlg.btn_apply_current.isEnabled()
        assert not dlg.btn_apply_matched.isEnabled()
        assert not dlg.manual_card.isEnabled()
        assert dlg.btn_match.text() == "匹配中…"

        for kind in ("search", "apply"):
            dlg._worker_kind = kind
            dlg._refresh_action_state()
            assert dlg.item_list.isEnabled()
            assert not dlg.candidate_list.isEnabled()

        dlg._busy = False
        dlg._worker_kind = ""
        dlg._refresh_action_state()
        assert dlg.candidate_list.isEnabled()
        assert dlg.btn_search.isEnabled()
        assert dlg.manual_card.isEnabled()
    finally:
        dlg.close()
        qapp.processEvents()


def test_user_pick_during_match_is_not_overwritten_by_partial(qapp, vault):
    service = _MatchService("测试作品")
    dlg, iid = _make_dialog(qapp, vault, service)
    try:
        first = _candidate("测试作品", source="bangumi", source_id="1")
        second = _candidate("测试作品", source="wikipedia", source_id="2")
        dlg._busy = True
        dlg._worker_kind = "match"
        dlg._candidates[iid] = [first, second]
        dlg._show_candidates_for(iid)
        dlg.candidate_list.setCurrentRow(1)
        qapp.processEvents()
        assert dlg._matches[iid].source_id == "2"
        assert dlg._states[iid] == "matched"

        dlg._apply_match_result(iid, {
            "state": "review",
            "error": "",
            "candidates": [first.to_dict(), second.to_dict()],
            "best": None,
        })
        assert dlg._matches[iid].source_id == "2"
        assert dlg._states[iid] == "matched"
    finally:
        dlg._busy = False
        dlg._user_picked.clear()
        dlg.close()
        qapp.processEvents()


def test_downloader_navigation_not_blocked_by_scrape_busy(qapp, vault, monkeypatch):
    from PySide6.QtWidgets import QMessageBox, QWidget

    from dslb.config import AppConfig
    from dslb.ui.main_window import MainWindow

    class _BusyPage(QWidget):
        def is_busy(self):
            return True

    w = MainWindow(
        vault,
        config=AppConfig(
            vault_root=str(vault.root),
            default_view="detail",
            auto_thumbnails=False,
            close_to_tray=False,
        ),
    )
    qapp.processEvents()
    messages: list = []
    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: messages.append(a)))
    downloader = QWidget(w._workspace_stack)
    w._workspace_stack.addWidget(downloader)
    w._downloader_page = downloader
    fake = _BusyPage(w._workspace_stack)
    w._workspace_stack.addWidget(fake)
    w._metadata_page = fake
    w._show_from_tray = lambda: None
    try:
        assert w._metadata_scrape_busy() is True
        w._open_downloader_module()
        assert not messages
        assert w._workspace_stack.currentWidget() is downloader
        assert w._current_workspace == "downloader"

        w._open_metadata_scrape()
        assert w._metadata_page is fake
        assert w._workspace_stack.currentWidget() is fake
        assert w._current_workspace == "metadata"
    finally:
        w._metadata_page = None
        w._downloader_page = None
        w._quitting = True
        w.close()
        qapp.processEvents()
