"""0.62.0：下载区独立搜索返回按钮、热播流自动刷新、设置资源与账号统一统计管理。"""
from __future__ import annotations

import sqlite3
import time

import pytest
from PySide6.QtWidgets import QLabel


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


def test_topbar_has_separate_search_button_and_tabs_keep_state(qapp, tmp_path):
    page, runtime, home = _make_module(qapp, tmp_path)
    try:
        assert page.search_button.toolTip() == "搜索"
        assert page.mode_button.toolTip() == "下载任务"
        for btn in (
            page.search_button, page.mode_button, page.netdisk_button, page.resources_button, page.bilibili_button
        ):
            assert btn.width() == 38 and btn.height() == 38 and not btn.icon().isNull()
        assert str(page.search_button.property("active")).lower() == "true"
        assert page.resource_sites_page._show_accounts is False
        assert page.bilibili_page is not None

        page.mode_button.click()
        qapp.processEvents()
        assert page._mode == "queue" and page.mode_button.property("mode") == "queue"
        assert not bool(page.search_button.property("active"))
        # 下载任务按钮不再兼作返回搜索
        page.mode_button.click()
        qapp.processEvents()
        assert page._mode == "queue"
        page.search_button.click()
        qapp.processEvents()
        assert page._mode == "search" and page.search_edit.isVisible()
        assert str(page.search_button.property("active")).lower() == "true"

        # 子页图标再次点击保持当前页，统一由搜索按钮返回
        page.bilibili_button.click()
        qapp.processEvents()
        assert page._mode == "subpage" and page._subpage_key == "bilibili"
        page.bilibili_button.click()
        qapp.processEvents()
        assert page._mode == "subpage" and page._subpage_key == "bilibili"
        page.search_button.click()
        qapp.processEvents()
        assert page._mode == "search"
    finally:
        _cleanup(page, qapp)


def test_trending_feed_auto_refreshes_when_entering_search(qapp, tmp_path, monkeypatch):
    page, runtime, home = _make_module(qapp, tmp_path)
    try:
        calls: list[bool] = []
        monkeypatch.setattr(page, "_maybe_refresh_feed", lambda: calls.append(True))
        page._feed_ready = True
        page._feed_days_list = []
        page._feed_error = ""
        page._feed_last_attempt = 0.0
        page.set_mode("queue")
        qapp.processEvents()
        page.search_button.click()
        qapp.processEvents()
        assert calls == [True]

        # 60 秒冷却内不重复发起
        calls.clear()
        page._feed_last_attempt = time.time()
        page.set_mode("queue")
        qapp.processEvents()
        page.search_button.click()
        qapp.processEvents()
        assert calls == []

        # 缓存新鲜且有数据时不刷新
        calls.clear()
        page._feed_last_attempt = 0.0
        page._feed_error = ""
        page._feed_days_list = [{"weekday": 1, "items": [{"title": "测试"}]}]
        page._feed_cache_ts = time.time()
        page.set_mode("queue")
        qapp.processEvents()
        page.search_button.click()
        qapp.processEvents()
        assert calls == []

        # 上次失败后再次进入（过冷却）会自动重试，无需手动点重新加载
        calls.clear()
        page._feed_days_list = []
        page._feed_error = "boom"
        page._feed_last_attempt = 0.0
        page.set_mode("queue")
        qapp.processEvents()
        page.search_button.click()
        qapp.processEvents()
        assert calls == [True]

        # 打开软件时的检查：未加载/失败/过期才请求，同样受 60 秒冷却约束
        calls.clear()
        page._feed_days_list = []
        page._feed_error = "boom"
        page._feed_last_attempt = 0.0
        page.check_feed_on_startup()
        qapp.processEvents()
        assert calls == [True]
        calls.clear()
        page._feed_last_attempt = time.time()
        page.check_feed_on_startup()
        qapp.processEvents()
        assert calls == []
        calls.clear()
        page._feed_error = "boom"
        page._feed_last_attempt = time.time() - 61
        page.check_feed_on_startup()
        qapp.processEvents()
        assert calls == [True]
    finally:
        _cleanup(page, qapp)


def test_calendar_cache_only_trusts_bangumi_source(tmp_path):
    import json

    from dslb_downloader.core.bangumi_calendar import load_calendar_cache, save_calendar_cache

    path = tmp_path / "bangumi_calendar.json"
    days = [{"weekday": 1, "items": [{"title": "Bangumi 番组", "cover_url": ""}]}]
    save_calendar_cache(path, days, 123.0)
    assert load_calendar_cache(path)[0] == days
    # 旧版/其他来源写出的无 source 缓存（即使结构相同）不加载，触发重新抓 Bangumi
    path.write_text(
        json.dumps({"fetched_at": time.time(), "days": days}, ensure_ascii=False), encoding="utf-8"
    )
    assert load_calendar_cache(path) == ([], 0.0)
    path.write_text(
        json.dumps({"source": "bilibili", "fetched_at": time.time(), "days": days}, ensure_ascii=False),
        encoding="utf-8",
    )
    assert load_calendar_cache(path) == ([], 0.0)


def test_resource_accounts_page_statistics_and_cookie_management(qapp, tmp_path, monkeypatch):
    from dslb_downloader.core.paths import AppPaths
    from dslb_downloader.ui.pages import resource_sites as rs_mod
    from dslb_downloader.ui.pages.resource_sites import ResourceSitesPage
    from dslb_downloader.ui.runtime import Runtime

    home = tmp_path / "dl"
    runtime = Runtime(paths=AppPaths.from_home(home), start_timer=False)
    try:
        site1 = runtime.save_resource_site("有登录的站", "https://example.com", "")
        site2 = runtime.save_resource_site("没登录的站", "https://example.org", "")
        prof = home / "resource_sites" / site1["id"] / "profile"
        prof.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(prof / "Cookies"))
        conn.execute("CREATE TABLE cookies (host_key TEXT, name TEXT)")
        conn.executemany(
            "INSERT INTO cookies VALUES (?,?)",
            [("example.com", "a"), ("example.com", "b"), ("example.com", "c")],
        )
        conn.commit()
        conn.close()
        assert runtime.resource_site_cookie_info(site1["id"])["count"] == 3
        assert runtime.resource_site_cookie_info(site2["id"])["count"] == 0

        cookie_file = home / "cookies" / "bilibili.net.web.cookies.txt"
        cookie_file.parent.mkdir(parents=True, exist_ok=True)
        cookie_file.write_text("# cookies\n", encoding="utf-8")
        runtime.db.set_setting("bilibili_cookies_file", str(cookie_file))
        state = {"bili": {"mid": 7, "uname": "测试用户"}, "quark": True, "baidu": False}
        monkeypatch.setattr(runtime, "bilibili_account", lambda: dict(state["bili"]) if state["bili"] else None)
        monkeypatch.setattr(
            runtime,
            "netdisk_account_status",
            lambda: {
                "quark": {"logged_in": bool(state["quark"])},
                "baidu": {"logged_in": bool(state["baidu"])},
            },
        )
        cleared: list[str] = []

        def fake_clear_netdisk(provider):
            cleared.append(provider)
            state[provider] = False

        logout_calls: list[bool] = []

        def fake_logout():
            logout_calls.append(True)
            state["bili"] = None
            cookie_file.unlink(missing_ok=True)

        monkeypatch.setattr(runtime, "clear_netdisk_cookie", fake_clear_netdisk)
        monkeypatch.setattr(runtime, "bilibili_logout", fake_logout)
        monkeypatch.setattr(rs_mod, "confirm_action", lambda *a, **k: True)

        page = ResourceSitesPage(runtime, embedded=True, show_accounts=True)
        page.resize(900, 600)
        page.show()
        qapp.processEvents()
        try:
            def visible_texts() -> list[str]:
                return [lbl.text() for lbl in page.findChildren(QLabel) if lbl.isVisible()]

            texts = visible_texts()
            assert "账号与 Cookie" in texts
            assert any(
                "资源站 2 个" in t and "已保存 Cookie 的站点 1 个" in t and "已登录账号 2 个" in t
                for t in texts
            )
            assert "已登录 · 测试用户" in texts
            assert "Cookie 已保存" in texts and "未保存 Cookie" in texts
            assert "Cookie 3 条" in texts and "无 Cookie" in texts

            page._clear_netdisk("quark")
            qapp.processEvents()
            assert cleared == ["quark"]
            texts = visible_texts()
            assert any("已登录账号 1 个" in t for t in texts)

            page._logout_bilibili()
            qapp.processEvents()
            assert logout_calls == [True]
            texts = visible_texts()
            assert "未登录" in texts and not any("已登录 · 测试用户" in t for t in texts)
            assert any("已登录账号 0 个" in t for t in texts)
        finally:
            page.close()
    finally:
        runtime.shutdown()


def test_resource_accounts_music_platform_status_and_logout(qapp, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from dslb.core import music_providers as mp
    from dslb_downloader.core.paths import AppPaths
    from dslb_downloader.ui.pages import resource_sites as rs_mod
    from dslb_downloader.ui.pages.resource_sites import ResourceSitesPage
    from dslb_downloader.ui.runtime import Runtime

    state = {
        "netease": {"logged": True, "name": "云村用户"},
        "qqmusic": {"logged": False, "name": ""},
        "kugou": {"logged": True, "name": "酷狗用户"},
        "kuwo": {"logged": False, "name": ""},
    }
    logout_calls: list[str] = []

    class _FakeMusicClient:
        def __init__(self, platform):
            self.platform = platform

        def saved_account(self):
            item = state[self.platform]
            return SimpleNamespace(logged_in=item["logged"], nickname=item["name"], userid="1")

        def logout(self):
            logout_calls.append(self.platform)
            state[self.platform]["logged"] = False
            state[self.platform]["name"] = ""

    monkeypatch.setattr(mp, "make_music_client", lambda platform: _FakeMusicClient(platform))
    monkeypatch.setattr(rs_mod, "confirm_action", lambda *a, **k: True)
    runtime = Runtime(paths=AppPaths.from_home(tmp_path / "dl"), start_timer=False)
    try:
        page = ResourceSitesPage(runtime, embedded=True, show_accounts=True)
        page.resize(900, 700)
        page.show()
        qapp.processEvents()
        try:
            def visible_texts() -> list[str]:
                return [lbl.text() for lbl in page.findChildren(QLabel) if lbl.isVisible()]

            texts = visible_texts()
            assert "音乐平台" in texts
            assert "登录 Cookie 使用 Windows DPAPI 加密保存在本机" in texts
            assert "网易云音乐" in texts and "QQ音乐" in texts and "酷狗音乐" in texts and "酷我音乐" in texts
            assert "已登录 · 云村用户 · Cookie 已保存" in texts
            assert "已登录 · 酷狗用户 · Cookie 已保存" in texts
            assert sum(1 for t in texts if t.startswith("已登录 · ")) == 2
            assert any("已登录账号 2 个" in t for t in texts)

            page._logout_music("netease")
            qapp.processEvents()
            assert logout_calls == ["netease"]
            texts = visible_texts()
            assert "已登录 · 云村用户 · Cookie 已保存" not in texts
            assert any("已登录账号 1 个" in t for t in texts)
            # 网易云未登录时提供扫码与手动 Cookie 两个入口
            labels = [lbl.text() for lbl in page.findChildren(QLabel) if lbl.isVisible()]
            assert "网易云音乐" in labels
        finally:
            page.close()
    finally:
        runtime.shutdown()
