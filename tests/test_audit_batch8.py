"""优化第八批（Should 9/10）：下载入库原子性、删除/入库互斥、取消与退出异步化。"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _wait_until(qapp, condition, timeout: float = 8.0) -> bool:
    from PySide6.QtTest import QTest

    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        qapp.processEvents()
        QTest.qWait(20)
    return bool(condition())


def _make_completed_task(home: Path, files: dict[str, bytes]):
    from dslb_downloader.core.db import Database
    from dslb_downloader.core.models import TaskStatus

    db = Database(home / "downloader.db")
    task = db.create_task(
        source_url="https://example.invalid/multi",
        backend="native",
        title="多文件任务",
        media_type="novel",
        status=TaskStatus.QUEUED,
    )
    task = db.transition_task(task.id, TaskStatus.DOWNLOADING)
    task_dir = home / "staging" / task.id
    task_dir.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (task_dir / name).write_bytes(content)
    task = db.transition_task(
        task.id, TaskStatus.COMPLETED, staging_dir=str(task_dir), progress=1.0
    )
    return task.id, task_dir, db


def test_import_group_rolls_back_item_when_one_file_fails(vault, tmp_path, monkeypatch):
    from dslb.core.importer import ImportService

    a = tmp_path / "a.txt"
    b = tmp_path / "b.txt"
    a.write_text("first file", encoding="utf-8")
    b.write_text("second file", encoding="utf-8")
    original = ImportService._copy_file
    calls = {"n": 0}

    def flaky(self, src, rel_path, *, progress=None):
        calls["n"] += 1
        if calls["n"] == 2:
            raise OSError("模拟磁盘写入失败")
        return original(self, src, rel_path, progress=progress)

    monkeypatch.setattr(ImportService, "_copy_file", flaky)
    service = ImportService(vault.catalog, vault.root)
    report = service.import_files_grouped([a, b], kind="docs", title="整条导入")
    assert report.copied == []
    assert len(report.errors) >= 1
    assert vault.catalog.list_items() == []
    library_docs = vault.root / "library" / "docs"
    assert not library_docs.exists() or not any(library_docs.rglob("*.txt"))


def test_download_task_retry_after_partial_failure_stays_one_item(vault, tmp_path, monkeypatch):
    from dslb.core.downloader_embedded import import_task_to_library
    from dslb.core.importer import ImportService

    home = tmp_path / "dl-home"
    (home / "staging").mkdir(parents=True, exist_ok=True)
    task_id, task_dir, db = _make_completed_task(home, {"a.txt": b"aaa", "b.txt": b"bbb"})
    original = ImportService._copy_file
    state = {"calls": 0, "fail": True}

    def flaky(self, src, rel_path, *, progress=None):
        state["calls"] += 1
        if state["fail"] and state["calls"] == 2:
            raise OSError("模拟写入失败")
        return original(self, src, rel_path, progress=progress)

    monkeypatch.setattr(ImportService, "_copy_file", flaky)
    try:
        failed = import_task_to_library(
            home / "downloader.db", home / "staging", task_id,
            vault.db_path, vault.root, cleanup_staging=True,
        )
        assert failed["success"] is False
        assert vault.catalog.list_items() == []
        task = db.get_task(task_id)
        assert task.status == "import_ready" and task.handoff_state == "exported"
        assert task_dir.is_dir()

        state["fail"] = False
        retried = import_task_to_library(
            home / "downloader.db", home / "staging", task_id,
            vault.db_path, vault.root, cleanup_staging=True,
        )
        assert retried["success"] is True and retried["copied"] == 2, retried
        assert len(retried["new_item_ids"]) == 1
        items = vault.catalog.list_items()
        assert len(items) == 1
        assert len(vault.catalog.list_assets(items[0]["id"])) == 2
        task = db.get_task(task_id)
        assert task.status == "imported"
        assert task.meta.get("imported_new_item_ids") == retried["new_item_ids"]
    finally:
        db.close()


def test_delete_and_runtime_delete_blocked_while_import_worker_runs(
    qapp, vault, tmp_path, monkeypatch
):
    from dslb_downloader.core.paths import AppPaths
    from dslb_downloader.ui.runtime import Runtime
    from dslb.ui import downloader_module as dm
    from dslb.ui.downloader_module import DownloaderModule

    home = tmp_path / "dl"
    (home / "staging").mkdir(parents=True, exist_ok=True)
    task_id, task_dir, db = _make_completed_task(home, {"a.txt": b"payload"})
    runtime = Runtime(paths=AppPaths.from_home(home), start_timer=False)
    page = DownloaderModule(str(vault.db_path), vault.root, runtime=runtime, auto_import=False)
    real_import = dm.import_task_to_library
    started = threading.Event()
    release = threading.Event()

    def slow_import(*args, **kwargs):
        started.set()
        release.wait(5.0)
        return real_import(*args, **kwargs)

    monkeypatch.setattr(dm, "import_task_to_library", slow_import)
    page._start_import_worker([task_id])
    try:
        assert started.wait(3.0)
        with pytest.raises(RuntimeError):
            page._delete_task_apply(task_id, delete_staging=True, delete_library=True)
        with pytest.raises(RuntimeError):
            runtime.delete_task(task_id, delete_files=True)
        assert runtime.db.get_task(task_id) is not None
        assert task_dir.is_dir()

        release.set()
        assert _wait_until(
            qapp,
            lambda: page._worker is None and runtime.db.get_task(task_id).status == "imported",
            timeout=8.0,
        )
        assert len(vault.catalog.list_items()) == 1
    finally:
        release.set()
        worker = page._worker
        if worker is not None and worker.isRunning():
            worker.wait(5000)
        qapp.processEvents()
        page.shutdown()
        page.close()
        qapp.processEvents()
        runtime.shutdown()
        db.close()


def test_native_backend_remove_nonblocking_with_deferred_cleanup(tmp_path, monkeypatch):
    from dslb_downloader.adapters.backends import native as native_mod

    backend = native_mod.NativeDownloadBackend(download_dir=tmp_path / "dl")
    task_dir = backend.download_dir / "rid"
    task_dir.mkdir(parents=True)
    (task_dir / "partial.part").write_bytes(b"x")
    entered = threading.Event()
    release = threading.Event()

    def slow_http(remote_id, state):
        entered.set()
        release.wait(3.0)
        raise native_mod._CancelRequested()

    monkeypatch.setattr(backend, "_run_http_auto", slow_http)
    state = {
        "route": "auto", "url": "https://example.invalid/x", "task_dir": str(task_dir),
        "status": "queued", "cancel_event": threading.Event(), "pause_requested": False,
        "thread": None,
    }
    thread = threading.Thread(target=backend._run, args=("rid", state), daemon=True)
    state["thread"] = thread
    backend._tasks["rid"] = state
    thread.start()
    assert entered.wait(2.0)
    started = time.monotonic()
    deferred = backend.remove("rid", delete_files=True)
    elapsed = time.monotonic() - started
    assert elapsed < 0.5, elapsed
    assert deferred is True
    assert thread.is_alive()
    release.set()
    thread.join(2.0)
    assert not thread.is_alive()
    assert not task_dir.exists()


def test_native_backend_close_does_not_join_worker(tmp_path, monkeypatch):
    from dslb_downloader.adapters.backends import native as native_mod

    backend = native_mod.NativeDownloadBackend(download_dir=tmp_path / "dl")
    entered = threading.Event()
    release = threading.Event()

    def slow_http(remote_id, state):
        entered.set()
        release.wait(3.0)
        raise native_mod._CancelRequested()

    monkeypatch.setattr(backend, "_run_http_auto", slow_http)
    state = {
        "route": "auto", "url": "https://example.invalid/x",
        "task_dir": str(backend.download_dir / "rid2"), "status": "queued",
        "cancel_event": threading.Event(), "pause_requested": False, "thread": None,
    }
    thread = threading.Thread(target=backend._run, args=("rid2", state), daemon=True)
    state["thread"] = thread
    backend._tasks["rid2"] = state
    thread.start()
    assert entered.wait(2.0)
    started = time.monotonic()
    backend.close()
    elapsed = time.monotonic() - started
    assert elapsed < 0.5, elapsed
    assert thread.is_alive()
    release.set()
    thread.join(2.0)
    assert not thread.is_alive()


def test_bilibili_backend_remove_nonblocking(tmp_path, monkeypatch):
    from dslb_downloader.adapters.backends.bilibili import (
        BilibiliNativeBackend, _CancelRequested,
    )

    backend = BilibiliNativeBackend(download_dir=tmp_path / "bili", http=object())
    task_dir = backend.download_dir / "rid"
    task_dir.mkdir(parents=True)
    (task_dir / "partial.mp4").write_bytes(b"x")
    entered = threading.Event()
    release = threading.Event()

    def slow_extract(url):
        entered.set()
        release.wait(3.0)
        return {}

    monkeypatch.setattr(backend, "_extract", slow_extract)
    state = {
        "remote_id": "rid", "task_id": "rid", "task_dir": task_dir,
        "url": "https://www.bilibili.com/video/BV1xx411c7mD", "title": "t",
        "status": "queued", "message": "", "progress": 0.0, "speed_bps": 0,
        "downloaded_bytes": 0, "total_bytes": 0, "error": "", "save_path": "",
        "result": None, "audio_only": False, "max_height": 1080, "audio_quality": "",
        "cancel_event": threading.Event(), "pause_requested": False, "thread": None,
    }
    thread = threading.Thread(target=backend._run, args=("rid", state), daemon=True)
    state["thread"] = thread
    backend._tasks["rid"] = state
    thread.start()
    assert entered.wait(2.0)
    started = time.monotonic()
    deferred = backend.remove("rid", delete_files=True)
    elapsed = time.monotonic() - started
    assert elapsed < 0.5, elapsed
    assert deferred is True
    assert thread.is_alive()
    release.set()
    thread.join(2.0)
    assert not thread.is_alive()
    assert not task_dir.exists()


def test_online_music_worker_cancel_closes_response_quickly(tmp_path, monkeypatch):
    from dslb.ui import online_music_dock as omd

    class BlockingResponse:
        def __init__(self):
            self.closed = threading.Event()

        def close(self):
            self.closed.set()

    started = threading.Event()
    response = BlockingResponse()

    def fake_download_track(
        client, track, dest, *, progress=None, meta_out=None,
        cancel_event=None, on_response=None,
    ):
        if on_response is not None:
            on_response(response)
        started.set()
        if not response.closed.wait(1.5):
            raise RuntimeError("等待取消超时")
        raise RuntimeError("下载已取消")

    monkeypatch.setattr(omd, "download_track", fake_download_track)
    (tmp_path / ".vault").mkdir(parents=True, exist_ok=True)
    track = SimpleNamespace(id="1", title="t", artist="a", platform="netease")
    worker = omd.OnlineDownloadWorker(object(), [track], tmp_path)
    worker.start()
    try:
        assert started.wait(2.0)
        t0 = time.monotonic()
        worker.cancel()
        assert worker.wait(900), "取消后线程应在短时间内结束"
        assert time.monotonic() - t0 < 0.6
    finally:
        worker.cancel()
        worker.wait(2000)


def test_downloader_module_shutdown_does_not_wait_running_import_worker(
    qapp, vault, tmp_path
):
    from dslb_downloader.core.paths import AppPaths
    from dslb_downloader.ui.runtime import Runtime
    from dslb.ui.downloader_module import DownloaderModule

    runtime = Runtime(paths=AppPaths.from_home(tmp_path / "dl"), start_timer=False)
    page = DownloaderModule(str(vault.db_path), vault.root, runtime=runtime, auto_import=False)

    class FakeWorker:
        def __init__(self):
            self.waited = False

        def isRunning(self):
            return True

        def wait(self, *args, **kwargs):
            self.waited = True
            return True

    fake = FakeWorker()
    page._worker = fake
    try:
        page.shutdown()
        assert page._closing is True
        assert fake.waited is False
        assert page._worker is fake
        # 模拟线程结束并清空引用后，再次 shutdown 完成收尾，不触发等待。
        page._worker = None
        page.shutdown()
    finally:
        page._worker = None
        page.shutdown()
        page.close()
        qapp.processEvents()


def test_main_window_async_exit_waits_for_online_music_worker(
    qapp, vault, monkeypatch
):
    from PySide6.QtTest import QTest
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
    online = w.music_overlay.online_page
    state = {"busy": True, "cancelled": 0}
    monkeypatch.setattr(online, "download_busy", lambda: state["busy"])
    monkeypatch.setattr(
        online, "cancel_downloads",
        lambda: state.__setitem__("cancelled", state["cancelled"] + 1),
    )
    monkeypatch.setattr(online, "shutdown_downloads", lambda: None)
    finalized: list[bool] = []

    def fake_finalize():
        finalized.append(True)
        w._quitting = True
        w._exit_waiting = False

    monkeypatch.setattr(w, "_finalize_exit", fake_finalize)
    try:
        w._begin_exit()
        assert state["cancelled"] == 1
        assert w._exit_waiting is True
        assert finalized == []
        assert not w.isVisible()
        state["busy"] = False
        QTest.qWait(250)
        qapp.processEvents()
        assert finalized == [True]
        assert w._exit_waiting is False
    finally:
        state["busy"] = False
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_main_window_close_blocked_while_downloader_import_busy(
    qapp, vault, monkeypatch
):
    from PySide6.QtWidgets import QMessageBox

    from dslb.config import AppConfig
    from dslb.ui.main_window import MainWindow

    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))

    class BusyPage:
        def import_busy(self):
            return True

    w = MainWindow(
        vault,
        config=AppConfig(vault_root=str(vault.root), default_view="detail",
                         auto_thumbnails=False, close_to_tray=False),
    )
    w.show()
    qapp.processEvents()
    old_page = getattr(w, "_downloader_page", None)
    w._downloader_page = BusyPage()
    try:
        assert w.close() is False
        assert w._quitting is False
        w._quit_from_tray()
        assert w._quitting is False
    finally:
        w._downloader_page = old_page
        w._quitting = True
        w.close()
        qapp.processEvents()
