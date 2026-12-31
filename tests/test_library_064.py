"""0.64.0：继续播放右键移除/标记已看完 + 左轨更多里的库导出/库转移。"""
from __future__ import annotations

import hashlib
import sqlite3
import time
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _add_item(vault, kind: str = "anime", title: str = "作品") -> str:
    c = vault.catalog
    item_id = c.create_item(kind, title)
    rel = f"library/{kind}/{item_id}/clip.mp4"
    path = vault.root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * 16)
    sha = hashlib.sha256(rel.encode("utf-8")).hexdigest()
    c.add_asset(
        item_id,
        kind="video",
        rel_path=rel,
        original_name="clip.mp4",
        format="mp4",
        size=16,
        sha256=sha,
    )
    return item_id


def _new_window(vault):
    from dslb.config import AppConfig
    from dslb.ui.main_window import MainWindow

    w = MainWindow(
        vault,
        config=AppConfig(
            vault_root=str(vault.root),
            default_view="detail",
            auto_thumbnails=False,
            close_to_tray=False,
        ),
    )
    w.show()
    return w


def test_catalog_clear_progress_and_mark_finished(vault):
    c = vault.catalog
    a = _add_item(vault, "anime", "A")
    b = _add_item(vault, "book", "B")
    c.save_progress(a, None, position=35, total=100, finished=False)
    c.save_progress(b, None, position=10, total=100, finished=False)

    assert a in {r["id"] for r in c.list_items(progress="in_progress", continue_only=True)}
    assert c.clear_progress(a) == 1
    assert c.get_progress(a) is None
    assert a not in {r["id"] for r in c.list_items(progress="in_progress", continue_only=True)}
    assert a in {r["id"] for r in c.list_items(progress="unstarted")}
    assert c.clear_progress(a) == 0

    c.mark_item_finished(b)
    prog = c.get_progress(b)
    assert prog is not None and int(prog["finished"]) == 1
    assert float(prog["percent"]) == pytest.approx(100.0)
    assert b not in {r["id"] for r in c.list_items(progress="in_progress", continue_only=True)}
    assert b in {r["id"] for r in c.list_items(progress="finished")}

    # 从未播放过的条目也能直接标记已看完（生成一条已完成进度）
    d = _add_item(vault, "anime", "D")
    c.mark_item_finished(d)
    assert d in {r["id"] for r in c.list_items(progress="finished")}


def test_continue_view_context_menu_remove_and_mark_finished(qapp, vault):
    c = vault.catalog
    a = _add_item(vault, "anime", "A")
    b = _add_item(vault, "anime", "B")
    c.save_progress(a, None, position=35, total=100, finished=False)
    c.save_progress(b, None, position=10, total=100, finished=False)
    w = _new_window(vault)
    qapp.processEvents()
    try:
        w.smart_sidebar.setCurrentRow(0)
        qapp.processEvents()
        assert w._smart_view == "continue"
        assert w.model.rowCount() == 2

        menu = w._build_item_context_menu([c.get_item(a)])
        texts = [act.text() for act in menu.actions() if not act.isSeparator()]
        assert "移除继续播放（清空播放进度）" in texts
        assert "标记已看完" in texts
        next(act for act in menu.actions() if act.text() == "标记已看完").trigger()
        qapp.processEvents()
        assert int(c.get_progress(a)["finished"]) == 1
        assert w.model.rowCount() == 1
        # 已看完条目不重复提供「标记已看完」
        finished_menu = w._build_item_context_menu([c.get_item(a)])
        mark = next(act for act in finished_menu.actions() if act.text() == "标记已看完")
        assert not mark.isEnabled()

        w._select_item_ids([b])
        qapp.processEvents()
        menu_b = w._build_item_context_menu(w._selected_rows())
        next(
            act for act in menu_b.actions() if act.text() == "移除继续播放（清空播放进度）"
        ).trigger()
        qapp.processEvents()
        assert c.get_progress(b) is None
        assert w.model.rowCount() == 0
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_rail_more_menu_has_library_export_and_transfer(qapp, vault):
    w = _new_window(vault)
    qapp.processEvents()
    try:
        calls: list[str] = []
        w._export_library = lambda: calls.append("export")
        w._transfer_library = lambda: calls.append("transfer")
        menu = w._build_rail_more_menu()
        texts = [act.text() for act in menu.actions()]
        assert texts == ["回收站", "库与备份", "库导出…", "库转移…", "帮助与关于"]
        next(act for act in menu.actions() if act.text() == "库导出…").trigger()
        next(act for act in menu.actions() if act.text() == "库转移…").trigger()
        assert calls == ["export", "transfer"]
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_library_operation_text_and_confirmation_cancel(qapp, vault, tmp_path, monkeypatch):
    from dslb.ui import main_window as mw

    export_title, export_text, export_info = mw.MainWindow._library_operation_text(
        "export", tmp_path / "export-target"
    )
    assert export_title == "库导出"
    assert "包含：" in export_info and "不包含：" in export_info
    assert "不会修改或删除当前库" in export_info
    transfer_title, _transfer_text, transfer_info = mw.MainWindow._library_operation_text(
        "transfer", tmp_path / "transfer-target"
    )
    assert transfer_title == "库转移"
    assert "重启后生效" in transfer_info and "不会自动删除" in transfer_info
    assert "下载任务/订阅数据库" in transfer_info

    w = _new_window(vault)
    qapp.processEvents()
    dest = tmp_path / "cancelled-target"
    dest.mkdir()
    started: list[tuple] = []
    try:
        monkeypatch.setattr(
            mw.QFileDialog,
            "getExistingDirectory",
            staticmethod(lambda *args, **kwargs: str(dest)),
        )
        monkeypatch.setattr(w, "_confirm_library_operation", lambda mode, target: False)
        monkeypatch.setattr(
            w, "_start_library_transfer", lambda mode, target: started.append((mode, str(target)))
        )
        w._export_library()
        w._transfer_library()
        assert started == []
        assert not (dest / ".vault").exists()
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_library_export_and_transfer_snapshot(tmp_path):
    from dslb.core.library_transfer import export_library, transfer_library, validate_target
    from dslb.core.vault import Vault

    src = Vault.open(tmp_path / "src-vault")
    try:
        item_id = _add_item(src, "anime", "快照作品")
        src.catalog.save_progress(item_id, None, position=40, total=100, finished=False)
        (src.root / ".vault" / "covers").mkdir(parents=True, exist_ok=True)
        (src.root / ".vault" / "covers" / "manual.jpg").write_bytes(b"cover")
        (src.root / ".vault" / "music_playlists.json").write_text("{}", encoding="utf-8")
        dl = src.root / ".vault" / "downloader"
        (dl / "cookies").mkdir(parents=True, exist_ok=True)
        (dl / "cookies" / "bilibili.cookies.txt").write_text("cookie", encoding="utf-8")
        (dl / "secrets.dpapi.json").write_text("{}", encoding="utf-8")
        (dl / "staging").mkdir(parents=True, exist_ok=True)
        (dl / "staging" / "temp.bin").write_bytes(b"temp")
        conn = sqlite3.connect(str(dl / "downloader.db"))
        conn.execute("CREATE TABLE t (v TEXT)")
        conn.execute("INSERT INTO t VALUES ('subscription')")
        conn.commit()
        conn.close()
        (src.root / "staging").mkdir(parents=True, exist_ok=True)
        (src.root / "staging" / "partial.bin").write_bytes(b"partial")

        # 目标校验
        non_empty = tmp_path / "non-empty"
        non_empty.mkdir()
        (non_empty / "x.txt").write_text("x", encoding="utf-8")
        with pytest.raises(ValueError):
            validate_target(src.root, non_empty)
        with pytest.raises(ValueError):
            validate_target(src.root, src.root)
        with pytest.raises(ValueError):
            validate_target(src.root, src.root / "inside")
        with pytest.raises(ValueError):
            validate_target(src.root, src.root.parent)

        events: list[dict] = []
        export_dir = tmp_path / "export"
        res = export_library(src.root, export_dir, progress=events.append)
        assert res["files"] >= 1 and res["bytes"] > 0
        assert events and events[-1]["percent"] == 100
        assert (export_dir / "library" / "anime" / item_id / "clip.mp4").is_file()
        assert (export_dir / ".vault" / "covers" / "manual.jpg").read_bytes() == b"cover"
        assert (export_dir / ".vault" / "music_playlists.json").is_file()
        assert (export_dir / ".vault" / "downloader").exists() is False
        assert (export_dir / "staging").exists() is False
        exported = Vault.open(export_dir)
        try:
            assert exported.catalog.get_item(item_id) is not None
            prog = exported.catalog.get_progress(item_id)
            assert prog is not None and float(prog["percent"]) == pytest.approx(40.0)
        finally:
            exported.close()

        transfer_dir = tmp_path / "transfer"
        res = transfer_library(src.root, transfer_dir)
        assert res["files"] >= 1
        assert (transfer_dir / "library" / "anime" / item_id / "clip.mp4").is_file()
        assert (transfer_dir / ".vault" / "downloader" / "downloader.db").is_file()
        assert (transfer_dir / ".vault" / "downloader" / "cookies" / "bilibili.cookies.txt").is_file()
        assert (transfer_dir / ".vault" / "downloader" / "secrets.dpapi.json").is_file()
        assert (transfer_dir / ".vault" / "downloader" / "staging" / "temp.bin").is_file()
        assert not (transfer_dir / "staging").exists()
        check = sqlite3.connect(str(transfer_dir / ".vault" / "downloader" / "downloader.db"))
        try:
            assert check.execute("SELECT v FROM t").fetchone()[0] == "subscription"
        finally:
            check.close()
        assert (export_dir / ".vault" / "catalog.db").stat().st_size > 0
    finally:
        src.close()


def test_export_and_transfer_cleanup_on_failure(tmp_path, monkeypatch):
    from dslb.core import library_transfer as lt
    from dslb.core.vault import Vault

    src = Vault.open(tmp_path / "src")
    try:
        _add_item(src, "anime", "A")
        dest = tmp_path / "dest"
        calls = {"n": 0}
        real_copy = lt._copy_file

        def failing_copy(*args, **kwargs):
            calls["n"] += 1
            raise OSError("disk full")

        monkeypatch.setattr(lt, "_copy_file", failing_copy)
        with pytest.raises(OSError):
            lt.export_library(src.root, dest)
        assert not dest.exists()  # 新建的目标目录失败后清理
        monkeypatch.setattr(lt, "_copy_file", real_copy)
    finally:
        src.close()


def test_main_window_transfer_worker_updates_config(qapp, vault, tmp_path, monkeypatch):
    from dslb.config import load_config
    from dslb.ui import main_window as mw

    _add_item(vault, "anime", "转移测试")
    w = _new_window(vault)
    qapp.processEvents()
    dest = tmp_path / "new-vault"
    dest.mkdir()
    infos: list[tuple] = []
    monkeypatch.setattr(
        mw.QMessageBox,
        "information",
        staticmethod(
            lambda *args, **kwargs: infos.append(args) or mw.QMessageBox.StandardButton.Ok
        ),
    )
    monkeypatch.setattr(w, "_confirm_library_operation", lambda mode, target: True)
    monkeypatch.setattr(
        mw.QFileDialog,
        "getExistingDirectory",
        staticmethod(lambda *args, **kwargs: str(dest)),
    )
    try:
        w._transfer_library()
        deadline = time.time() + 15
        while time.time() < deadline and (
            w._library_transfer_worker is not None
            or not (dest / ".vault" / "catalog.db").exists()
        ):
            qapp.processEvents()
            time.sleep(0.02)
        for _ in range(5):
            qapp.processEvents()
            time.sleep(0.02)
        assert (dest / ".vault" / "catalog.db").is_file()
        assert w.config.vault_root == str(dest)
        assert load_config().vault_root == str(dest)
        assert any("库转移完成" in str(args) for args in infos)
    finally:
        worker = w._library_transfer_worker
        if worker is not None and worker.isRunning():
            worker.wait(5000)
        w._quitting = True
        w.close()
        qapp.processEvents()
