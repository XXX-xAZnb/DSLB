"""0.60.0：B 站 Cookie 旧路径自愈 + 右键菜单动作延后执行（删除弹窗不再闪现消失）。"""
from __future__ import annotations

from pathlib import Path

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


def test_runtime_repairs_stale_bilibili_cookie_path(tmp_path):
    from dslb_downloader.core.db import Database
    from dslb_downloader.core.paths import AppPaths
    from dslb_downloader.ui.runtime import Runtime

    home = tmp_path / "dl"
    paths = AppPaths.from_home(home)
    paths.ensure()
    cookie_file = home / "cookies" / "bilibili.net.web.cookies.txt"
    cookie_file.parent.mkdir(parents=True, exist_ok=True)
    cookie_file.write_text(
        "# Netscape HTTP Cookie File\n"
        ".bilibili.com\tTRUE\t/\tFALSE\t0\tSESSDATA\tsecret-value\n",
        encoding="utf-8",
    )
    db = Database(paths.db_path)
    old = r"C:\Users\tester\AppData\Local\DSLB-Downloader\cookies\bilibili.net.web.cookies.txt"
    db.set_setting("bilibili_cookies_file", old)
    db.set_setting("bilibili_qr_cookie_file", old)
    db.close()

    runtime = Runtime(paths=paths, start_timer=False)
    try:
        # 旧明文 Cookie 已迁入 DPAPI 并删除库内文件；不再把明文路径写回设置
        assert not runtime.db.get_setting("bilibili_cookies_file")
        assert not runtime.db.get_setting("bilibili_qr_cookie_file")
        assert not cookie_file.exists()
        from dslb_downloader.core.credentials import CredentialStore

        stored = CredentialStore(paths.secrets_path).get("bilibili_cookies")
        assert "SESSDATA" in stored and "secret-value" in stored
        backend_path = Path(runtime._bilibili_backend().cookies_file)
        assert backend_path.is_file()
        assert backend_path.parent.name.startswith("dslb_bili_cookie_")
        assert "secret-value" in backend_path.read_text(encoding="utf-8")
        runtime.shutdown()
        assert not backend_path.exists()
    finally:
        runtime.shutdown()


def test_runtime_clears_missing_bilibili_cookie_path(tmp_path):
    from dslb_downloader.core.db import Database
    from dslb_downloader.core.paths import AppPaths
    from dslb_downloader.ui.runtime import Runtime

    home = tmp_path / "dl"
    paths = AppPaths.from_home(home)
    paths.ensure()
    db = Database(paths.db_path)
    db.set_setting("bilibili_cookies_file", r"C:\missing\DSLB-Downloader\cookies\bilibili.net.web.cookies.txt")
    db.set_setting("bilibili_qr_cookie_file", r"C:\missing\DSLB-Downloader\cookies\bilibili.net.web.cookies.txt")
    db.close()

    runtime = Runtime(paths=paths, start_timer=False)
    try:
        # 找不到 Cookie 文件时清掉失效路径，匿名下载不再因旧路径硬失败
        assert runtime.db.get_setting("bilibili_cookies_file") == ""
        assert runtime.db.get_setting("bilibili_qr_cookie_file") == ""
        assert runtime._bilibili_backend().cookies_file == ""
    finally:
        runtime.shutdown()


def test_context_menu_action_runs_only_after_menu_exec_returns(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFrame

    page, runtime, home = _make_module(qapp, tmp_path)
    try:
        runtime.db.create_task(
            source_url="https://example.invalid/a.mp4",
            backend="native",
            title="失败任务",
            status="failed",
        )
        page.set_mode("queue")
        qapp.processEvents()
        row = page.queue_list_widget.findChild(QFrame, "dlRow")
        assert row is not None
        ran: list[str] = []
        actions = [("删除记录…", lambda: ran.append("delete")), ("取消", lambda: ran.append("cancel"))]
        seen: dict = {}
        original_build = page._build_row_context_menu

        def fake_build(acts, on_trigger):
            menu = original_build(acts, on_trigger)
            seen["menu"] = menu
            return menu

        def fake_exec(menu, global_pos):
            menu.actions()[0].trigger()  # 模拟菜单仍在 exec 期间用户点击动作
            seen["ran_during_menu"] = list(ran)
            seen["flag_during_menu"] = page._context_menu_open

        monkeypatch.setattr(page, "_build_row_context_menu", fake_build)
        monkeypatch.setattr(page, "_exec_row_context_menu", fake_exec)
        page._show_row_context_menu(row, QPoint(2, 2), actions)
        # 菜单事件里只记录动作，不执行；等 menu.exec 返回后才执行（模态对话框不再被菜单带走）
        assert seen["ran_during_menu"] == []
        assert seen["flag_during_menu"] is True
        assert ran == ["delete"]
        assert page._context_menu_open is False
    finally:
        page.shutdown()
        page.close()
        qapp.processEvents()
