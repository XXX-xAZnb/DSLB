"""0.59.0：下载队列右键菜单保持打开 + B 站选集/选项（清晰度/音质/仅音源）。"""
from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _make_module(qapp, tmp_path):
    from dslb_downloader.core.paths import AppPaths
    from dslb_downloader.ui.runtime import Runtime
    from dslb.ui.downloader_module import DownloaderModule

    home = tmp_path / "dl"
    runtime = Runtime(paths=AppPaths.from_home(home), start_timer=False)
    page = DownloaderModule(str(tmp_path / "vault.db"), tmp_path / "vault", runtime=runtime, auto_import=False)
    page.resize(1160, 760)
    page.show()
    qapp.processEvents()
    return page, runtime, home


def _cleanup(page, qapp) -> None:
    page.shutdown()
    page.close()
    qapp.processEvents()


def test_queue_context_menu_stays_open_while_background_refresh_happens(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFrame, QMenu

    from dslb_downloader.core.models import TaskStatus

    page, runtime, home = _make_module(qapp, tmp_path)
    try:
        for i in range(2):
            runtime.db.create_task(
                source_url=f"https://example.invalid/{i}.mp4",
                backend="native",
                title=f"任务{i}",
                status=TaskStatus.QUEUED,
            )
        page.set_mode("queue")
        qapp.processEvents()
        rows = [r for r in page.queue_list_widget.findChildren(QFrame, "dlRow") if r.isVisible()]
        assert len(rows) == 2

        seen: dict = {}

        def fake_exec_row_menu(menu, global_pos):
            seen["menu"] = menu
            seen["open_flag"] = page._context_menu_open
            before = len([r for r in page.queue_list_widget.findChildren(QFrame, "dlRow") if r.isVisible()])
            page._refresh_queue()  # 模拟后台任务状态变化触发队列刷新
            after = len([r for r in page.queue_list_widget.findChildren(QFrame, "dlRow") if r.isVisible()])
            seen["before"], seen["after"] = before, after

        monkeypatch.setattr(page, "_exec_row_context_menu", fake_exec_row_menu)
        rows[0].customContextMenuRequested.emit(QPoint(2, 2))
        qapp.processEvents()
        # 菜单归窗口所有，不随行重建被销毁；打开期间队列不重建
        assert isinstance(seen["menu"], QMenu)
        assert seen["menu"].parentWidget() is page.window() and seen["menu"].parentWidget() is not rows[0]
        assert seen["open_flag"] is True
        assert seen["before"] == 2 and seen["after"] == 2
        assert page._context_menu_open is False
        # 关闭后补一次刷新，行数据完整
        assert len([r for r in page.queue_list_widget.findChildren(QFrame, "dlRow") if r.isVisible()]) == 2
    finally:
        _cleanup(page, qapp)


def test_bilibili_ep_url_enrichment_uses_ep_id_and_lists_episodes(tmp_path, monkeypatch):
    from dslb_downloader.core.paths import AppPaths
    from dslb_downloader.ui import runtime as rt_mod
    from dslb_downloader.ui.pages.bilibili import bilibili_hit_from_url
    from dslb_downloader.ui.runtime import Runtime

    calls: dict = {}

    def fake_fetch(http, *, season_id="", ep_id=""):
        calls["season_id"], calls["ep_id"] = season_id, ep_id
        return {
            "season_id": 9,
            "title": "有声书",
            "episodes": [
                {"ep_id": "111", "title": "1", "long_title": "第一集", "duration": 60000},
                {"ep_id": "222", "title": "2", "long_title": "第二集", "duration": 60000},
            ],
        }

    monkeypatch.setattr(rt_mod, "fetch_pgc_season", fake_fetch)
    runtime = Runtime(paths=AppPaths.from_home(tmp_path / "dl"), start_timer=False)
    try:
        hit = bilibili_hit_from_url("https://www.bilibili.com/bangumi/play/ep111")
        result = runtime.enrich_search_hit(hit)
        assert calls == {"season_id": "", "ep_id": "111"}
        assert result["kind"] == "bilibili_bangumi" and len(result["episodes"]) == 2
        hit2 = bilibili_hit_from_url("https://www.bilibili.com/bangumi/play/ss9")
        runtime.enrich_search_hit(hit2)
        assert calls == {"season_id": "9", "ep_id": ""}
    finally:
        runtime.shutdown()


def test_module_forwards_bilibili_download_options(qapp, tmp_path, monkeypatch):
    from dslb_downloader.core.models import SearchHit
    from dslb.ui import downloader_module as dl_mod

    page, runtime, home = _make_module(qapp, tmp_path)
    captured: dict = {}

    def fake_run_async(fn, *, on_success=None, on_error=None, on_finished=None, args=(), kwargs=None):
        captured["fn"] = fn
        captured["args"] = args
        captured["kwargs"] = kwargs
        return None

    monkeypatch.setattr(dl_mod, "run_async", fake_run_async)
    try:
        hit = SearchHit(
            source="bilibili",
            kind="release",
            title="测试",
            url="https://www.bilibili.com/video/BV1xx411c7mD",
            extra={"provider": "bilibili", "bili_type": "video"},
        )
        page._start_search_download(
            {
                "hit": hit,
                "keyword": "测试",
                "episode_id": "2",
                "title_override": "第2集",
                "audio_only": True,
                "max_height": 720,
                "audio_quality": "132K",
            }
        )
        assert captured["fn"] == runtime.download_bilibili_hit
        assert captured["kwargs"] == {
            "episode_id": "2",
            "title_override": "第2集",
            "audio_only": True,
            "max_height": 720,
            "audio_quality": "132K",
        }
    finally:
        _cleanup(page, qapp)
