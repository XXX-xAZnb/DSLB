"""优化第六批（Should 8/11/12）：移动互传临时清理与资源/解压大小上限。"""
from __future__ import annotations

import gzip
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import namedtuple
from types import SimpleNamespace

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _post(url: str, data: bytes) -> int:
    req = urllib.request.Request(url, data=data, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def test_mobile_import_temp_cleaned_on_cancel_and_no_candidates(qapp, vault, monkeypatch):
    from PySide6.QtWidgets import QDialog, QMessageBox

    from dslb.config import AppConfig
    from dslb.ui import main_window as mw_mod
    from dslb.ui.main_window import MainWindow

    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    monkeypatch.setattr(QMessageBox, "warning", staticmethod(lambda *a, **k: None))
    w = MainWindow(
        vault,
        config=AppConfig(vault_root=str(vault.root), default_view="detail",
                         auto_thumbnails=False, close_to_tray=False),
    )
    w.show()
    qapp.processEvents()
    try:
        d1 = vault.root / ".vault" / "tmp" / "mobile-1"
        d1.mkdir(parents=True, exist_ok=True)
        (d1 / "doc.txt").write_text("x", encoding="utf-8")
        w._mobile_import_dirs = {d1}
        w._present_import_candidates([], [])
        assert not d1.exists() and not w._mobile_import_dirs

        class FakeImportDialog:
            def __init__(self, *args, **kwargs):
                pass

            def exec(self):
                return QDialog.DialogCode.Rejected

        monkeypatch.setattr(mw_mod, "ImportDialog", FakeImportDialog)
        d2 = vault.root / ".vault" / "tmp" / "mobile-2"
        d2.mkdir(parents=True, exist_ok=True)
        (d2 / "doc.txt").write_text("y", encoding="utf-8")
        w._mobile_import_dirs = {d2}
        w._present_import_candidates([object()], [])
        assert not d2.exists() and not w._mobile_import_dirs
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_device_transfer_session_limits_and_vault_temp_dir(qapp, tmp_path, monkeypatch):
    from dslb.core import device_transfer as dt
    from dslb.ui.device_transfer_dialog import DeviceTransferDialog

    parent = tmp_path / "vaulttmp"
    session = dt.TransferSession(
        "import", host="127.0.0.1", upload_parent=parent,
        max_total_bytes=10, disk_margin_bytes=0,
    )
    url = session.start()
    try:
        assert _post(url + "upload?name=a.txt", b"123456") == 200
        assert _post(url + "upload?name=b.txt", b"abcdef") == 413
    finally:
        session.stop()
    assert (session.upload_dir / "a.txt").is_file()
    assert not (session.upload_dir / "b.txt").exists()
    session.cleanup_upload_dir()
    assert not session.upload_dir.exists()

    Usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(dt.shutil, "disk_usage", lambda path: Usage(1000, 900, 100))
    session2 = dt.TransferSession(
        "import", host="127.0.0.1", upload_parent=parent,
        max_total_bytes=10_000, disk_margin_bytes=200,
    )
    url2 = session2.start()
    try:
        assert _post(url2 + "upload?name=c.txt", b"x") == 507
    finally:
        session2.stop()
        session2.cleanup_upload_dir()

    # 对话框传入 vault_root 时，临时目录落在 Vault 的 .vault/tmp 下；关闭即清理
    vault_root = tmp_path / "vault-root"
    dlg = DeviceTransferDialog(mode="import", host="127.0.0.1", vault_root=vault_root)
    updir = dlg._session.upload_dir
    try:
        assert updir.parent.resolve() == (vault_root / ".vault" / "tmp").resolve()
    finally:
        dlg.reject()
        qapp.processEvents()
    assert not updir.exists()


def test_decompress_limits_for_qrc_and_http():
    from dslb.core.qrc import _zlib_decompress_limited
    from dslb_downloader.core.http import HttpError, _decompress_limited

    assert _zlib_decompress_limited(zlib.compress(b"hello"), 100) == b"hello"
    with pytest.raises(ValueError):
        _zlib_decompress_limited(zlib.compress(b"x" * 5000), 100)

    assert _decompress_limited(gzip.compress(b"x" * 50), "gzip", 1000) == b"x" * 50
    with pytest.raises(HttpError):
        _decompress_limited(gzip.compress(b"x" * 5000), "gzip", 100)
    assert _decompress_limited(zlib.compress(b"y" * 50), "deflate", 1000) == b"y" * 50


def test_native_capped_response_and_audio_download_cap(tmp_path, monkeypatch):
    from dslb.core import music_download as md
    from dslb_downloader.adapters.backends import native

    class FakeResp:
        def __init__(self, chunks, length=None):
            self._chunks = list(chunks) + [b""]
            self.headers = {"Content-Length": str(length)} if length is not None else {}

        def iter_content(self, chunk_size=65536):
            return iter(self._chunks)

        def read(self, n=65536):
            return self._chunks.pop(0)

    assert native._read_capped_response(FakeResp([b"abc", b"def"]), 10) == b"abcdef"
    with pytest.raises(RuntimeError):
        native._read_capped_response(FakeResp([b"abcdef"], length=100), 10)
    with pytest.raises(RuntimeError):
        native._read_capped_response(FakeResp([b"123456", b"abcdef"]), 10)

    class AudioResp:
        headers = {"Content-Type": "audio/mpeg"}

        def __init__(self):
            self._chunks = [b"a" * 64, b"a" * 64, b""]

        def read(self, n):
            return self._chunks.pop(0)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    class FakeOpener:
        def __call__(self, req, timeout=30.0):
            return AudioResp()

    monkeypatch.setattr(md, "MAX_AUDIO_DOWNLOAD_BYTES", 100)
    monkeypatch.setattr(md, "audio_looks_valid", lambda b: True)
    monkeypatch.setattr(md, "audio_is_parseable", lambda p: True)
    stream = SimpleNamespace(url="http://example.invalid/x.mp3", fmt="mp3", size=0)
    track = SimpleNamespace(artist="a", title="t")
    dest = tmp_path / "music"
    with pytest.raises(md.DownloadError):
        md.download_stream_to_file(stream, track, dest, opener=FakeOpener())
    assert not list(dest.glob("*.part"))
