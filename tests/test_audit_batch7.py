"""优化第七批（Should 15/16/17）：重定向白名单、B 站 Cookie 不持久明文、rel_path 约束。"""
from __future__ import annotations

import threading
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest


def test_cover_redirect_rechecks_host_whitelist(monkeypatch):
    from dslb.core import metadata_scraper as ms

    hits: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            hits.append(self.path)
            self.send_response(302)
            self.send_header("Location", "http://disallowed.invalid/evil.jpg")
            self.end_headers()

        def log_message(self, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setattr(ms, "COVER_ALLOWED_HOST_SUFFIXES", ("127.0.0.1",))
        svc = object.__new__(ms.MetadataScrapeService)
        svc.adapters = {}
        svc._cover_memory = {}
        svc.timeout = 2.0
        url = f"http://127.0.0.1:{server.server_address[1]}/cover.jpg"
        with pytest.raises(ms.MetadataScrapeError):
            svc.fetch_cover_bytes(url)
        assert hits == ["/cover.jpg"]  # 重定向目标没有被请求
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)


def test_music_cover_url_guard_blocks_local_and_private_hosts():
    from dslb.core import music_download as md

    assert md._is_public_cover_url("https://example.com/cover.jpg")
    for bad in (
        "http://127.0.0.1/cover.jpg",
        "http://localhost/cover.jpg",
        "http://10.0.0.1/cover.jpg",
        "http://[::1]/cover.jpg",
        "file:///etc/passwd",
    ):
        assert not md._is_public_cover_url(bad), bad
    handler = md._PublicCoverRedirectHandler()
    with pytest.raises(urllib.error.HTTPError):
        handler.redirect_request(None, None, 302, "Found", None, "http://127.0.0.1/internal")


def test_vault_path_rejects_escape_for_assets_and_organize(tmp_path, vault):
    from dslb.core.organize import LibraryManager
    from dslb.core.shell import asset_path, vault_path

    root = tmp_path / "vault"
    inner = root / "library" / "a.txt"
    inner.parent.mkdir(parents=True, exist_ok=True)
    inner.write_text("ok", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("secret", encoding="utf-8")
    assert vault_path(root, "library/a.txt") == inner.resolve()
    for bad in ("../outside.txt", "library/../../outside.txt", "/etc/passwd", "C:/Windows/win.ini"):
        with pytest.raises(ValueError):
            vault_path(root, bad)
    with pytest.raises(ValueError):
        asset_path(root, {"rel_path": "../outside.txt"})
    manager = LibraryManager(vault.catalog, vault.root)
    with pytest.raises(ValueError):
        manager._rel_to_path("../outside.txt")


def test_bilibili_dpapi_cookies_are_materialized_ephemerally(tmp_path):
    from dslb_downloader.core.bilibili_auth import dump_cookies_for_store
    from dslb_downloader.core.credentials import CredentialStore
    from dslb_downloader.core.paths import AppPaths
    from dslb_downloader.ui.runtime import Runtime

    home = tmp_path / "dl"
    paths = AppPaths.from_home(home)
    paths.ensure()
    cookies = [
        {"name": "SESSDATA", "value": "secret-v1", "domain": ".bilibili.com",
         "path": "/", "secure": False, "expires": 0},
    ]
    CredentialStore(paths.secrets_path).set("bilibili_cookies", dump_cookies_for_store(cookies))
    runtime = Runtime(paths=paths, start_timer=False)
    try:
        cookie_file = Path(runtime._bilibili_backend().cookies_file)
        assert cookie_file.is_file()
        assert cookie_file.parent.name.startswith("dslb_bili_cookie_")
        assert not (home / "cookies" / "bilibili.net.web.cookies.txt").exists()
        assert not runtime.db.get_setting("bilibili_cookies_file")
        assert runtime.has_bilibili_cookies() is True
        assert "secret-v1" in cookie_file.read_text(encoding="utf-8")
        runtime.shutdown()
        assert not cookie_file.exists()
    finally:
        runtime.shutdown()
