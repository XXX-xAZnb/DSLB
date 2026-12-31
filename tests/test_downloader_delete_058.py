"""0.58.0：删除任务可选清理暂存文件 / 库中文件（库内条目移入回收站）。"""
from __future__ import annotations

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _make_module(qapp, tmp_path, vault):
    from dslb_downloader.core.paths import AppPaths
    from dslb_downloader.ui.runtime import Runtime
    from dslb.ui.downloader_module import DownloaderModule

    home = tmp_path / "dl"
    runtime = Runtime(paths=AppPaths.from_home(home), start_timer=False)
    page = DownloaderModule(str(vault.db_path), vault.root, runtime=runtime, auto_import=False)
    page.resize(1160, 760)
    page.show()
    qapp.processEvents()
    return page, runtime


def _cleanup(page, vault, qapp) -> None:
    page.shutdown()
    page.close()
    try:
        vault.close()
    except Exception:
        pass
    qapp.processEvents()


def _make_completed_task(runtime, title: str, content: bytes = b"video-bytes"):
    from dslb_downloader.core.models import TaskStatus

    db = runtime.db
    task = db.create_task(
        source_url=f"https://example.invalid/{title}.mp4",
        backend="native",
        title=title,
        media_type="anime",
        status=TaskStatus.QUEUED,
    )
    db.transition_task(task.id, TaskStatus.DOWNLOADING)
    task_dir = runtime.paths.staging_dir / task.id
    task_dir.mkdir(parents=True, exist_ok=True)
    (task_dir / "video.mp4").write_bytes(content)
    return db.transition_task(task.id, TaskStatus.COMPLETED, staging_dir=str(task_dir), progress=1.0), task_dir


def test_import_meta_and_delete_cleans_staging_and_library(qapp, tmp_path):
    from dslb.core.downloader_embedded import import_task_to_library
    from dslb.core.organize import LibraryManager
    from dslb.core.vault import Vault

    vault = Vault.open(tmp_path / "vault")
    page, runtime = _make_module(qapp, tmp_path, vault)
    try:
        task, task_dir = _make_completed_task(runtime, "待删除的番")
        result = import_task_to_library(
            runtime.paths.db_path, runtime.paths.staging_dir, task.id, vault.db_path, vault.root
        )
        assert result["success"] is True and result["new_item_ids"], result
        iid = result["new_item_ids"][0]

        imported = runtime.db.get_task(task.id)
        assert imported.meta["imported_item_ids"] == result["item_ids"]
        assert imported.meta["imported_new_item_ids"] == [iid]

        options = page._task_delete_options(imported)
        assert options["staging_available"] is True
        assert options["staging_size"] == len(b"video-bytes")
        assert options["library_available"] is True and options["library_ids"] == [iid]

        removed: list[list] = []
        page.library_items_removed.connect(lambda ids: removed.append(list(ids)))
        page._delete_task_apply(task.id, delete_staging=True, delete_library=True)
        qapp.processEvents()
        assert runtime.db.get_task(task.id) is None
        assert not task_dir.exists()
        assert vault.catalog.get_item(iid) is None
        assert removed == [[iid]]
        trash = LibraryManager(vault.catalog, vault.root).list_trash()
        assert any(str(t["item_id"]) == iid for t in trash)
    finally:
        _cleanup(page, vault, qapp)


def test_duplicate_import_item_is_not_owned_and_not_offered(qapp, tmp_path):
    from dslb.core.downloader_embedded import import_task_to_library
    from dslb.core.vault import Vault

    vault = Vault.open(tmp_path / "vault")
    page, runtime = _make_module(qapp, tmp_path, vault)
    try:
        first, _dir1 = _make_completed_task(runtime, "第一次入库")
        r1 = import_task_to_library(
            runtime.paths.db_path, runtime.paths.staging_dir, first.id, vault.db_path, vault.root
        )
        assert r1["success"] and r1["copied"] == 1
        iid = r1["new_item_ids"][0]

        second, _dir2 = _make_completed_task(runtime, "第二次同内容", content=b"video-bytes")
        r2 = import_task_to_library(
            runtime.paths.db_path, runtime.paths.staging_dir, second.id, vault.db_path, vault.root
        )
        assert r2["success"] and r2["copied"] == 0 and r2["duplicates"] == 1, r2
        duplicate_task = runtime.db.get_task(second.id)
        assert duplicate_task.meta["imported_item_ids"] == [iid]
        assert duplicate_task.meta["imported_new_item_ids"] == []

        options = page._task_delete_options(duplicate_task)
        assert options["library_available"] is False and options["library_ids"] == []
        # 即便调用方请求删除库中文件，也不能删掉先前任务的条目
        page._delete_task_apply(second.id, delete_staging=False, delete_library=True)
        qapp.processEvents()
        assert runtime.db.get_task(second.id) is None
        assert vault.catalog.get_item(iid) is not None
    finally:
        _cleanup(page, vault, qapp)


def test_legacy_handoff_message_only_marks_fully_new_items():
    from dslb.ui.downloader_module import _owned_imported_item_ids

    class _Task:
        meta: dict = {}
        handoff_message = ""

    task = _Task()
    task.handoff_message = (
        "已自动入库 DSLB：新增 2 个文件，重复 0 个；条目 ani_0123456789ab, nov_0123456789ac"
    )
    assert _owned_imported_item_ids(task) == ["ani_0123456789ab", "nov_0123456789ac"]

    task.handoff_message = "已自动入库 DSLB：新增 1 个文件，重复 1 个；条目 ani_0123456789ab"
    assert _owned_imported_item_ids(task) == []

    task.handoff_message = "DSLB 已存在：重复 1 个文件；条目 ani_0123456789ab"
    assert _owned_imported_item_ids(task) == []


def test_delete_dialog_defaults_and_interactive_flow(qapp, tmp_path, monkeypatch):
    from dslb.core.vault import Vault
    from dslb.ui import downloader_module as dl_mod
    from dslb.ui.delete_task_dialog import DeleteTaskDialog

    vault = Vault.open(tmp_path / "vault")
    page, runtime = _make_module(qapp, tmp_path, vault)
    try:
        task, task_dir = _make_completed_task(runtime, "只有暂存文件")
        seen: dict = {}

        class _FakeDialog:
            def __init__(self, title, **kwargs):
                seen["title"] = title
                seen.update(kwargs)

            def exec(self):
                return 1

            def selection(self):
                return (True, False)

        monkeypatch.setattr(dl_mod, "DeleteTaskDialog", _FakeDialog)
        page._delete_task_interactive(task.id)
        qapp.processEvents()
        assert seen["title"] == "只有暂存文件"
        assert seen["staging_available"] is True and seen["staging_size"] == len(b"video-bytes")
        assert seen["library_available"] is False
        assert runtime.db.get_task(task.id) is None and not task_dir.exists()

        dialog = DeleteTaskDialog(
            "示例任务",
            staging_available=True,
            staging_size=1024,
            library_available=False,
            library_count=0,
        )
        try:
            assert not dialog.staging_check.isHidden() and dialog.library_check.isHidden()
            assert dialog.selection() == (False, False)  # 默认只删除记录
            assert "1.0 KiB" in dialog.staging_check.text()
            dialog.staging_check.setChecked(True)
            assert dialog.selection() == (True, False)
        finally:
            dialog.close()
    finally:
        _cleanup(page, vault, qapp)
