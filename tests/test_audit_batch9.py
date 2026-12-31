"""优化第九批（Should 13/14/18/19）：EPUB 异常、在线解析异步、热路径查询、设置返回刷新。"""
from __future__ import annotations

import hashlib
import threading
import time
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _make_epub(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "META-INF/container.xml",
            '<container xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf"/></rootfiles></container>',
        )
        zf.writestr(
            "OEBPS/content.opf",
            '<package xmlns="http://www.idpf.org/2007/opf">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:title>锁定书</dc:title></metadata></package>',
        )


@pytest.mark.parametrize("exc_type", [RuntimeError, NotImplementedError])
def test_encrypted_epub_metadata_returns_empty_dict(tmp_path, monkeypatch, exc_type):
    from dslb.core import metadata as md

    path = tmp_path / "locked.epub"
    _make_epub(path)
    real_zip = md.zipfile.ZipFile

    class LockedZip:
        def __init__(self, file, *args, **kwargs):
            self._inner = real_zip(file, *args, **kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._inner.close()

        def namelist(self):
            return self._inner.namelist()

        def read(self, name, *args, **kwargs):
            if name == "META-INF/container.xml":
                raise exc_type("encrypted or unsupported compression")
            return self._inner.read(name, *args, **kwargs)

    monkeypatch.setattr(md.zipfile, "ZipFile", LockedZip)
    assert md.extract_epub_metadata(path) == {}


def test_encrypted_epub_does_not_abort_whole_import_batch(tmp_path, vault, monkeypatch):
    from dslb.core import metadata as md
    from dslb.core.importer import ImportService

    bad = tmp_path / "locked.epub"
    _make_epub(bad)
    good = tmp_path / "good.txt"
    good.write_text("可导入的文本", encoding="utf-8")
    real_zip = md.zipfile.ZipFile

    class LockedZip:
        def __init__(self, file, *args, **kwargs):
            self._inner = real_zip(file, *args, **kwargs)

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            self._inner.close()

        def namelist(self):
            return self._inner.namelist()

        def read(self, name, *args, **kwargs):
            if name == "META-INF/container.xml":
                raise RuntimeError("File is encrypted, password required")
            return self._inner.read(name, *args, **kwargs)

    monkeypatch.setattr(md.zipfile, "ZipFile", LockedZip)
    report = ImportService(vault.catalog, vault.root).import_paths([good, bad], kind="docs")
    assert len(report.copied) == 2
    assert len(vault.catalog.list_items(kind="docs")) == 2


class _MusicEngine:
    def __init__(self):
        self.loaded: list[str] = []
        self.paused = True
        self.eof = False
        self.pos = 0
        self.volume = 80.0
        self.muted = False

    def load(self, path, *, start_sec=0.0, autoplay=True):
        self.loaded.append(str(path))
        self.paused = not autoplay

    def play(self):
        self.paused = False

    def pause(self):
        self.paused = True

    def is_paused(self):
        return self.paused

    def eof_reached(self):
        return self.eof

    def position_ms(self):
        return self.pos

    def duration_ms(self):
        return 120000

    def seek_ms(self, ms):
        self.pos = int(ms)

    def set_volume(self, v):
        self.volume = float(v)

    def set_muted(self, m):
        self.muted = bool(m)

    def set_equalizer(self, gains):
        pass

    def terminate(self):
        pass


def _music_track(title: str, *, path: str = "", online_id: str | None = None):
    from dslb.ui.music_player_dialog import MusicTrack

    return MusicTrack(
        asset={"id": None, "item_id": "item", "title": title},
        path=Path(path) if path else Path(""), title=title, artist="歌手",
        album="专辑", track_no=None, disc_no=None, year="", duration_ms=120000,
        fmt="mp3", size=0, meta={},
        online=({"id": online_id, "platform": "netease"} if online_id else None),
    )


def _pump_until(qapp, condition, timeout: float = 3.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        qapp.processEvents()
        time.sleep(0.01)
    return bool(condition())


def test_online_resolution_nonblocking_and_success(qapp, vault):
    from dslb.core.player_prefs import PlayerPrefs
    from dslb.ui.music_dock import MusicPlaybackController

    engine = _MusicEngine()
    ctrl = MusicPlaybackController(
        vault.catalog, vault.root, prefs=PlayerPrefs(), engine_factory=lambda: engine
    )
    entered = threading.Event()
    release = threading.Event()
    worker_threads: list[str] = []

    def resolver(track):
        worker_threads.append(threading.current_thread().name)
        entered.set()
        release.wait(3.0)
        return "https://cdn.example/online.mp3"

    ctrl.set_online_resolver(resolver, background=True)
    track = _music_track("在线曲", online_id="201")
    try:
        started = time.monotonic()
        assert ctrl.load_queue([track], 0, autoplay=True) is True
        assert time.monotonic() - started < 0.3
        assert entered.wait(1.5)
        assert ctrl.is_resolving_online is True
        assert ctrl.tracks == [] and not engine.loaded
        qapp.processEvents()
        assert not engine.loaded

        release.set()
        assert _pump_until(
            qapp, lambda: not ctrl.is_resolving_online and bool(engine.loaded)
        )
        assert ctrl.current_track is track and ctrl.tracks == [track]
        assert track.stream_url == "https://cdn.example/online.mp3"
        assert engine.loaded[-1] == "https://cdn.example/online.mp3"
        assert worker_threads and worker_threads[0] != threading.current_thread().name
    finally:
        release.set()
        ctrl.shutdown()
        qapp.processEvents()


def test_online_resolution_failure_keeps_queue_async(qapp, vault):
    from dslb.core.player_prefs import PlayerPrefs
    from dslb.ui.music_dock import MusicPlaybackController

    engine = _MusicEngine()
    ctrl = MusicPlaybackController(
        vault.catalog, vault.root, prefs=PlayerPrefs(), engine_factory=lambda: engine
    )
    failed: list[tuple[str, str]] = []
    ctrl.online_play_failed.connect(lambda title, reason: failed.append((title, reason)))

    def resolver(track):
        if str((track.online or {}).get("id") or "") == "bad":
            raise RuntimeError("该歌曲无版权或需要 VIP")
        return "https://cdn.example/ok.mp3"

    ctrl.set_online_resolver(resolver, background=True)
    local = _music_track("当前本地歌")
    bad = _music_track("无版权歌", online_id="bad")
    try:
        assert ctrl.load_queue([local], 0, autoplay=True) is True
        assert ctrl.current_track is local and len(engine.loaded) == 1
        assert ctrl.load_queue([bad], 0, autoplay=True) is True
        assert _pump_until(qapp, lambda: bool(failed))
        assert not ctrl.is_resolving_online
        assert ctrl.current_track is local and ctrl.tracks == [local]
        assert len(engine.loaded) == 1
        assert failed[-1][0] == "无版权歌" and "无版权" in failed[-1][1]
    finally:
        ctrl.shutdown()
        qapp.processEvents()


def test_asset_media_summaries_filtered_by_requested_items(qapp, vault, monkeypatch):
    from dslb.config import AppConfig
    from dslb.ui.main_window import MainWindow

    for iid, kind, title in (("pho_a", "photo", "照片A"), ("mus_b", "music", "音乐B")):
        vault.catalog.create_item(kind, title, item_id=iid)
        vault.catalog.add_asset(
            iid, role="main", kind=("image" if kind == "photo" else "audio"),
            rel_path=f"library/{kind}/{iid}/demo.bin", original_name="demo.bin",
            format=("jpg" if kind == "photo" else "flac"), size=1,
            sha256=hashlib.sha256(iid.encode()).hexdigest(), meta={},
        )
    original = vault.catalog.asset_media_summaries
    calls: list = []

    def spy(*args, **kwargs):
        calls.append(args if args else kwargs)
        return original(*args, **kwargs)

    monkeypatch.setattr(vault.catalog, "asset_media_summaries", spy)
    all_summary = vault.catalog.asset_media_summaries([ "pho_a" ])
    assert set(all_summary) == {"pho_a"}
    calls.clear()
    w = MainWindow(
        vault,
        config=AppConfig(vault_root=str(vault.root), default_view="detail",
                         auto_thumbnails=False, close_to_tray=False),
    )
    w.show()
    qapp.processEvents()
    try:
        w.refresh()
        qapp.processEvents()
        assert calls, "refresh 应调用 asset_media_summaries"
        requested = calls[-1][0] if calls[-1] and isinstance(calls[-1][0], (list, tuple, set)) else None
        assert requested is not None and set(requested) == {"pho_a", "mus_b"}
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_auto_importable_task_ids_uses_status_filter():
    from dslb.core.downloader_embedded import auto_importable_task_ids

    class FakeDB:
        def __init__(self):
            self.calls = []

        def list_tasks(self, status=None, *, limit=500):
            self.calls.append((status, limit))
            return []

    db = FakeDB()
    assert auto_importable_task_ids(db) == []
    assert db.calls and db.calls[0][0] is not None
    statuses = set(db.calls[0][0])
    assert {"completed", "import_ready"} <= statuses
    assert db.calls[0][1] <= 1000


def test_settings_category_change_refreshes_library_on_return(qapp, vault, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from dslb.config import AppConfig
    from dslb.ui.main_window import MainWindow

    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    w = MainWindow(
        vault,
        config=AppConfig(vault_root=str(vault.root), default_view="detail",
                         auto_thumbnails=False, close_to_tray=False),
    )
    w.show()
    qapp.processEvents()
    try:
        w._open_settings("categories")
        qapp.processEvents()
        page = w._settings_page
        assert page is not None
        page.new_category_edit.setText("测试新分类")
        page._add_category()
        assert getattr(page, "library_changed", False) is True

        w._show_library_page()
        qapp.processEvents()
        labels = list(w._category_labels.values())
        assert "测试新分类" in labels, labels
        assert getattr(page, "library_changed", False) is False
        sidebar_texts = [w.sidebar.item(i).text() for i in range(w.sidebar.count())]
        assert any("测试新分类" in text for text in sidebar_texts)
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_settings_clear_thumbs_marks_library_dirty(qapp, vault, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from dslb.config import AppConfig
    from dslb.ui.main_window import MainWindow

    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    w = MainWindow(
        vault,
        config=AppConfig(vault_root=str(vault.root), default_view="detail",
                         auto_thumbnails=False, close_to_tray=False),
    )
    w.show()
    qapp.processEvents()
    try:
        w._open_settings("storage")
        qapp.processEvents()
        page = w._settings_page
        assert page is not None
        page.library_changed = False
        page._on_clear_thumbs()
        assert getattr(page, "library_changed", False) is True
        w._show_library_page()
        qapp.processEvents()
        assert getattr(page, "library_changed", False) is False
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()
