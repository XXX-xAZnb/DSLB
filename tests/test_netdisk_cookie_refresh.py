"""0.69.16：夸克接口轮换 __puus 后必须写回，原生下载请求头才能拿到新 Cookie。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _runtime(tmp_path):
    from dslb_downloader.core.paths import AppPaths
    from dslb_downloader.ui.runtime import Runtime

    return Runtime(paths=AppPaths.from_home(tmp_path / "dl"), start_timer=False)


class _FakeQuarkProvider:
    def __init__(self):
        self.cookie = "__puus=old; __pus=x"

    def open_share(self, url, passcode=""):
        from dslb_downloader.core.netdisk import NetdiskFile, NetdiskShare

        self.cookie = "__puus=fresh-1; __pus=x"
        return NetdiskShare(
            provider="quark",
            url=str(url),
            title="演示分享",
            files=[NetdiskFile(fid="f1", name="a.flac", size=10, path="a.flac", token="tok")],
            state={"pwd_id": "pwd", "stoken": "stoken"},
        )

    def resolve_downloads(self, share, fids):
        self.cookie = "__puus=fresh-2; __pus=x"
        return [
            {
                "provider": "quark",
                "fid": "f1",
                "title": "a.flac",
                "path": "a.flac",
                "size": 10,
                "url": "https://example.invalid/dl",
            }
        ]


def test_quark_rotated_cookie_is_persisted_after_open_and_resolve(qapp, tmp_path, monkeypatch):
    rt = _runtime(tmp_path)
    try:
        rt.save_netdisk_cookie("quark", "__puus=old; __pus=x")
        fake = _FakeQuarkProvider()
        monkeypatch.setattr(rt, "_netdisk_provider", lambda provider, session=None: fake)

        opened = rt.netdisk_open_share("quark", "https://pan.quark.cn/s/abc")
        key = rt._netdisk_key("quark")
        assert rt._netdisk_store().get(key) == "__puus=fresh-1; __pus=x"

        rt.netdisk_resolve_downloads("quark", opened["share_id"], ["f1"])
        assert rt._netdisk_store().get(key) == "__puus=fresh-2; __pus=x"
    finally:
        rt.shutdown()


def test_download_headers_use_latest_saved_quark_cookie(qapp, tmp_path, monkeypatch):
    import dslb_downloader.ui.runtime as runtime_mod

    rt = _runtime(tmp_path)
    try:
        rt.save_netdisk_cookie("quark", "__puus=old; __pus=x")
        key = rt._netdisk_key("quark")
        store = rt._netdisk_store()
        store.set(key, "__puus=fresh-2; __pus=x")

        seen: list[tuple[str, str]] = []

        class _HeaderProvider:
            def __init__(self, cookie):
                self.cookie = cookie

            def download_headers(self):
                return {"Cookie": self.cookie, "User-Agent": "UA"}

        def fake_make(provider, cookie, **kwargs):
            seen.append((provider, cookie))
            return _HeaderProvider(cookie)

        monkeypatch.setattr(runtime_mod, "make_netdisk_provider", fake_make)
        task = SimpleNamespace(meta={"netdisk_provider": "quark"})
        headers = rt._netdisk_download_headers(task)
        assert seen == [("quark", "__puus=fresh-2; __pus=x")]
        assert headers["Cookie"] == "__puus=fresh-2; __pus=x"
    finally:
        rt.shutdown()
