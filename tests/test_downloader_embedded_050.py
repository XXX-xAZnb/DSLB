from __future__ import annotations

import time
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPushButton

from dslb.config import AppConfig
from dslb.core.catalog import Catalog
from dslb.core.downloader_embedded import (
    auto_importable_task_ids,
    import_task_to_library,
)
from dslb_downloader.core.db import Database
from dslb_downloader.core.models import TaskStatus
from dslb_downloader.core.paths import AppPaths
from dslb_downloader.ui.pages.completed import CompletedPage
from dslb_downloader.ui.runtime import Runtime


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance() or QApplication([])
    yield app


def _make_downloader_home(tmp_path: Path) -> Path:
    home = tmp_path / "dl-home"
    (home / "staging").mkdir(parents=True, exist_ok=True)
    return home


def _make_completed_task(
    home: Path,
    *,
    title: str = "内置下载测试书",
    content: bytes = b"embedded import text",
    filename: str = "sample.txt",
    media_type: str = "novel",
) -> tuple[str, Path, Database]:
    db = Database(home / "downloader.db")
    task = db.create_task(
        source_url=f"https://example.invalid/{filename}",
        backend="native",
        title=title,
        media_type=media_type,
        tags=["下载", "内置"],
        status=TaskStatus.QUEUED,
    )
    task = db.transition_task(task.id, TaskStatus.DOWNLOADING)
    task_dir = home / "staging" / task.id
    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / filename).write_bytes(content)
    task = db.transition_task(
        task.id,
        TaskStatus.COMPLETED,
        staging_dir=str(task_dir),
        progress=1.0,
    )
    return task.id, task_dir, db


def _wait_until(qapp, condition, timeout: float = 8.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if condition():
            return True
        qapp.processEvents()
        QTest.qWait(20)
    return bool(condition())


def test_embedded_import_copies_marks_imported_and_keeps_staging(tmp_path, vault):
    home = _make_downloader_home(tmp_path)
    task_id, task_dir, db = _make_completed_task(home)
    try:
        print("auto candidates", auto_importable_task_ids(db))
        assert auto_importable_task_ids(db) == [task_id]
        result = import_task_to_library(
            home / "downloader.db",
            home / "staging",
            task_id,
            vault.db_path,
            vault.root,
        )
        assert result["success"] is True and result["copied"] == 1, result
        assert len(result["new_item_ids"]) == 1
        task = db.get_task(task_id)
        assert task is not None
        assert task.status == TaskStatus.IMPORTED
        assert task.handoff_state == "imported"
        assert "已自动入库 DSLB" in task.handoff_message
        assert auto_importable_task_ids(db) == []

        items = vault.catalog.list_items()
        assert len(items) == 1
        assert items[0]["title"] == "内置下载测试书" and items[0]["kind"] == "novel"
        assets = vault.catalog.list_assets(items[0]["id"])
        assert len(assets) == 1
        assert (vault.root / assets[0]["rel_path"]).read_bytes() == b"embedded import text"
        # 原件/暂存不移动、不删除；不再写 handoff outbox。
        assert (task_dir / "sample.txt").is_file()
        assert not (home / "handoff" / "outbox").exists()

        # 同一任务再次入库：已 imported，幂等且不新建条目。
        again = import_task_to_library(
            home / "downloader.db",
            home / "staging",
            task_id,
            vault.db_path,
            vault.root,
        )
        assert again["success"] is True
        assert len(vault.catalog.list_items()) == 1
    finally:
        db.close()


def test_embedded_import_duplicate_from_second_task_is_success(tmp_path, vault):
    home = _make_downloader_home(tmp_path)
    task1, _dir1, db = _make_completed_task(home, title="第一份")
    try:
        r1 = import_task_to_library(
            home / "downloader.db", home / "staging", task1, vault.db_path, vault.root
        )
        assert r1["success"] and r1["copied"] == 1
        # 同内容第二任务（同 staging 内容不同任务目录）：ImportService 返回 duplicate，仍成功。
        task2 = db.create_task(
            source_url="https://example.invalid/copy.txt",
            backend="native",
            title="重复内容",
            media_type="novel",
            status=TaskStatus.QUEUED,
        )
        task2 = db.transition_task(task2.id, TaskStatus.DOWNLOADING)
        dir2 = home / "staging" / task2.id
        dir2.mkdir(parents=True, exist_ok=True)
        (dir2 / "copy.txt").write_bytes(b"embedded import text")
        task2 = db.transition_task(
            task2.id, TaskStatus.COMPLETED, staging_dir=str(dir2), progress=1.0
        )
        r2 = import_task_to_library(
            home / "downloader.db", home / "staging", task2.id, vault.db_path, vault.root
        )
        assert r2["success"] is True, r2
        assert r2["copied"] == 0 and r2["duplicates"] == 1
        assert r2["item_ids"] == r1["item_ids"]
        assert r2["new_item_ids"] == []
        finished = db.get_task(task2.id)
        assert finished.status == TaskStatus.IMPORTED and finished.handoff_state == "imported"
        assert len(vault.catalog.list_items()) == 1
    finally:
        db.close()


def test_embedded_import_failure_marks_retryable_and_retry_succeeds(tmp_path, vault):
    home = _make_downloader_home(tmp_path)
    task_id, task_dir, db = _make_completed_task(home, title="失败后重试")
    try:
        moved = task_dir.with_name(task_dir.name + "-moved")
        task_dir.rename(moved)
        failed = import_task_to_library(
            home / "downloader.db", home / "staging", task_id, vault.db_path, vault.root,
            cleanup_staging=True,
        )
        assert failed["success"] is False
        assert "入库失败" in failed["message"]
        task = db.get_task(task_id)
        assert task.status == TaskStatus.IMPORT_READY
        assert task.handoff_state == "exported"
        assert "入库失败" in task.handoff_message
        # 失败任务不再被自动重复尝试，等待用户点「重试入库」。
        assert auto_importable_task_ids(db) == []
        assert vault.catalog.list_items() == []
        assert moved.is_dir()  # 入库失败时暂存保留，供重试

        moved.rename(task_dir)
        retried = import_task_to_library(
            home / "downloader.db", home / "staging", task_id, vault.db_path, vault.root,
            cleanup_staging=True,
        )
        assert retried["success"] is True and retried["copied"] == 1, retried
        task = db.get_task(task_id)
        assert task.status == TaskStatus.IMPORTED and task.handoff_state == "imported"
        assert len(vault.catalog.list_items()) == 1
        assert not task_dir.exists()  # 入库成功后自动清理暂存
        assets = vault.catalog.list_assets(vault.catalog.list_items()[0]["id"])
        assert (vault.root / assets[0]["rel_path"]).read_bytes() == b"embedded import text"
    finally:
        db.close()


def test_embedded_module_auto_imports_completed_task(
    tmp_path, vault, qapp, monkeypatch
):
    from dslb.ui.downloader_module import DownloaderModule

    home = _make_downloader_home(tmp_path)
    monkeypatch.setenv("DSLB_DOWNLOADER_HOME", str(home))
    task_id, task_dir, db = _make_completed_task(home, title="模块自动入库")
    runtime = Runtime(paths=AppPaths.from_home(home), start_timer=False)
    module = DownloaderModule(str(vault.db_path), vault.root, runtime=runtime)
    imported: list[list[str]] = []
    module.items_imported.connect(lambda ids: imported.append(list(ids)))
    module.show()
    qapp.processEvents()
    try:
        ok = _wait_until(
            qapp,
            lambda: (
                vault.catalog.count_items() >= 1
                and db.get_task(task_id).status == "imported"
                and bool(imported)
                and module._worker is None
            ),
            timeout=8.0,
        )
        assert ok, (module._mode, module._page_key, db.get_task(task_id))
        assert len(vault.catalog.list_items()) == 1
        assert imported and len(imported[0]) == 1
        assert not task_dir.exists()  # 模块自动入库成功后自动清理暂存
        assert module.pages["completed"] is not None
    finally:
        module.shutdown()
        module.close()
        qapp.processEvents()
        db.close()


def test_embedded_module_theme_does_not_override_dslb_app_qss(
    tmp_path, vault, qapp, monkeypatch
):
    from dslb.ui.downloader_module import DownloaderModule
    from dslb.ui.theme import apply_theme

    home = _make_downloader_home(tmp_path)
    monkeypatch.setenv("DSLB_DOWNLOADER_HOME", str(home))
    apply_theme(qapp, "dark")
    before = qapp.styleSheet()
    runtime = Runtime(paths=AppPaths.from_home(home), start_timer=False)
    module = DownloaderModule(
        str(vault.db_path), vault.root, runtime=runtime, auto_import=False, theme="dark"
    )
    module.show()
    qapp.processEvents()
    try:
        assert qapp.styleSheet() == before  # 不覆盖 DSLB 全局 QSS
        assert module.objectName() == "AppRoot"
        assert module.styleSheet() and module.styleSheet() != before
        assert "Sidebar" in module.styleSheet()
        # 0.51：内嵌模块主题跟随 DSLB，不再受 Downloader 自己的 runtime.theme 影响
        assert module._theme_mode == "dark"
        runtime.save_theme("light")
        qapp.processEvents()
        assert qapp.styleSheet() == before
        assert module._theme_mode == "dark"
        module.set_app_theme("light")
        qapp.processEvents()
        assert module._theme_mode == "light"
        assert qapp.styleSheet() == before
    finally:
        module.shutdown()
        module.close()
        qapp.processEvents()


def test_main_window_switches_to_embedded_downloader_and_back(
    tmp_path, vault, qapp, monkeypatch
):
    from dslb.ui import main_window as mw

    home = _make_downloader_home(tmp_path)
    monkeypatch.setenv("DSLB_DOWNLOADER_HOME", str(home))
    cfg = AppConfig(vault_root=str(vault.root), auto_thumbnails=False, close_to_tray=False)
    win = mw.MainWindow(vault, config=cfg)
    win.show()
    qapp.processEvents()
    try:
        win._rail_buttons["下载与订阅"].click()
        qapp.processEvents()
        page = win._downloader_page
        assert page is not None and win._downloader_visible
        assert page.isVisible() and not win._command_bar.isVisible() and not win.body.isVisible()
        assert set(page.pages) == {"subscriptions", "downloads", "completed"}
        # 0.55：内嵌下载订阅数据目录跟随资源库，不再使用 LOCALAPPDATA / DSLB_DOWNLOADER_HOME
        assert page.runtime.paths.home == vault.root / ".vault" / "downloader"
        assert page.runtime.paths.db_path == page.runtime.paths.home / "downloader.db"
        # 点回本地资源库分类 → 回到库页面
        win.sidebar.setCurrentRow(1)
        qapp.processEvents()
        assert not win._downloader_visible
        assert not page.isVisible() and win.body.isVisible() and win._command_bar.isVisible()
    finally:
        win._quitting = True
        win.close()
        qapp.processEvents()


def test_completed_page_emits_import_request_not_handoff_export(
    tmp_path, qapp, monkeypatch
):
    home = _make_downloader_home(tmp_path)
    monkeypatch.setenv("DSLB_DOWNLOADER_HOME", str(home))
    task_id, _task_dir, db = _make_completed_task(home, title="重试入库按钮")
    runtime = Runtime(paths=AppPaths.from_home(home), start_timer=False)
    page = CompletedPage(runtime)
    page.show()
    qapp.processEvents()
    requested: list[str] = []
    page.import_requested.connect(requested.append)
    try:
        buttons = page.findChildren(QPushButton)
        texts = [b.text() for b in buttons]
        assert "导出交接" not in texts and "重新导出" not in texts
        assert any(t in ("立即入库", "重试入库") for t in texts), texts
        button = next(b for b in buttons if b.text() == "立即入库")
        button.click()
        qapp.processEvents()
        assert requested == [task_id]
    finally:
        page.close()
        qapp.processEvents()
        runtime.shutdown()
        db.close()
