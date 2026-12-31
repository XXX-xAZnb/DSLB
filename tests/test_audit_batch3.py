"""优化第三批（Must 3）：库导出/转移快照一致性与转移成功后旧库停用。"""
from __future__ import annotations

import hashlib

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _add_item(vault, title: str = "作品", kind: str = "docs"):
    catalog = vault.catalog
    item_id = catalog.create_item(kind, title)
    rel = f"library/{kind}/{item_id}/clip.txt"
    path = vault.root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"content-{title}", encoding="utf-8")
    catalog.add_asset(
        item_id, kind="text", rel_path=rel, original_name="clip.txt", format="txt",
        size=path.stat().st_size, sha256=hashlib.sha256(rel.encode("utf-8")).hexdigest(),
    )
    return item_id


def test_export_snapshot_takes_db_first_and_skips_later_files(tmp_path, monkeypatch):
    from dslb.core import library_transfer as lt
    from dslb.core.vault import Vault

    src = Vault.open(tmp_path / "src")
    created: list[str] = []
    try:
        old_id = _add_item(src, "快照前")
        real_backup = lt._backup_sqlite

        def backup_and_import(db_src, db_dst):
            real_backup(db_src, db_dst)
            if db_dst.name == "catalog.db" and not created:
                # 模拟数据库快照刚完成时，后台下载器把新条目自动入库到旧库
                new_id = _add_item(src, "快照后新入库")
                created.append(new_id)

        monkeypatch.setattr(lt, "_backup_sqlite", backup_and_import)
        dest = tmp_path / "export"
        result = lt.export_library(src.root, dest)
        assert created and result["files"] >= 1
        exported = Vault.open(dest)
        try:
            assert exported.catalog.get_item(old_id) is not None
            assert exported.catalog.get_item(created[0]) is None  # 快照里没有的条目不应出现
            for item in exported.catalog.list_items(limit=1000):
                assets = exported.catalog.list_assets(item["id"])
                assert assets
                for asset in assets:
                    assert (dest / asset["rel_path"]).is_file()
        finally:
            exported.close()
    finally:
        src.close()


def test_ensure_idle_blocks_when_frozen_scraping_or_auto_import_busy(qapp, vault, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from dslb.config import AppConfig
    from dslb.ui import main_window as mw_mod

    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))

    class FakePage:
        def __init__(self):
            self.busy = False
            self.paused_calls = []

        def is_busy(self):
            return self.busy

        def import_busy(self):
            return self.busy

        def pause_auto_import(self):
            self.paused_calls.append("pause")

        def resume_auto_import(self):
            self.paused_calls.append("resume")

    class FakeRuntime:
        def __init__(self):
            self.paused_calls = []

        def pause_background(self):
            self.paused_calls.append("pause")

        def resume_background(self):
            self.paused_calls.append("resume")

        def active_download_count(self):
            return 0

    w = mw_mod.MainWindow(
        vault,
        config=AppConfig(vault_root=str(vault.root), default_view="detail",
                         auto_thumbnails=False, close_to_tray=False),
    )
    w.show()
    qapp.processEvents()
    try:
        w._library_frozen = True
        assert w._ensure_idle() is False
        w._library_frozen = False

        meta = FakePage()
        meta.busy = True
        w._metadata_page = meta
        assert w._ensure_idle() is False
        w._metadata_page = None

        dl = FakePage()
        dl.busy = True
        old_page = getattr(w, "_downloader_page", None)
        w._downloader_page = dl
        assert w._ensure_idle() is False
        w._downloader_page = old_page

        # 冻结时同时停掉下载器自动入库和后台计时器，恢复时再打开
        w._downloader_page = dl
        old_runtime = getattr(w, "_downloader_runtime", None)
        rt = FakeRuntime()
        w._downloader_runtime = rt
        w._set_library_background_paused(True)
        assert dl.paused_calls == ["pause"] and rt.paused_calls == ["pause"]
        w._set_library_background_paused(False)
        assert dl.paused_calls == ["pause", "resume"] and rt.paused_calls == ["pause", "resume"]
        w._downloader_page = old_page
        w._downloader_runtime = old_runtime
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_transfer_success_marks_restart_and_schedules_quit(qapp, vault, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from dslb.config import AppConfig
    from dslb.ui import main_window as mw_mod

    monkeypatch.setattr(QMessageBox, "information", staticmethod(lambda *a, **k: None))
    w = mw_mod.MainWindow(
        vault,
        config=AppConfig(vault_root=str(vault.root), default_view="detail",
                         auto_thumbnails=False, close_to_tray=False),
    )
    w.show()
    qapp.processEvents()
    try:
        dest = tmp_path / "new-vault"
        w._persist_config = True
        quits: list[bool] = []
        w._quit_after_library_transfer = lambda: quits.append(True)
        w._library_frozen = True
        w._on_library_transfer_succeeded(
            "transfer", {"dest": str(dest), "files": 1, "bytes": 10}
        )
        assert w._transfer_restart_pending is True
        assert w.config.vault_root == str(dest)
        w._on_library_transfer_finished()
        qapp.processEvents()
        assert quits == [True]
        assert w._transfer_restart_pending is False
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()
