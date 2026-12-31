from pathlib import Path

import pytest
from PIL import Image

from dslb.core.drafts import ItemDraft
from dslb.core.importer import ImportService
from dslb.core.organize import LibraryManager
from dslb.core.thumbnails import ThumbnailService
from dslb.core.vault import Vault


def _png(path: Path, color=(40, 120, 200), size=(160, 120)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def _import(catalog, root, title, kind, files, tags=None):
    draft = ItemDraft(
        title=title,
        kind=kind,
        tags=list(tags or []),
        files=[(Path(f), Path(f).name) for f in files],
    )
    rep = ImportService(catalog, root).import_drafts([draft])
    assert not rep.errors, rep.errors
    assert len(rep.item_ids) == 1
    return rep.item_ids[0]


def test_merge_items_moves_files_unions_tags_and_cleans_sources(vault, tmp_path):
    c = vault.catalog
    src_a = _png(tmp_path / "src" / "a" / "same.png", (1, 2, 3))
    src_b = _png(tmp_path / "src" / "b" / "same.png", (4, 5, 6))
    src_c = _png(tmp_path / "src" / "c" / "c.png", (7, 8, 9))
    i1 = _import(c, vault.root, "作品一", "photo", [src_a], ["科幻", "旅行"])
    i2 = _import(c, vault.root, "作品二", "photo", [src_b], ["好看", "科幻"])
    i3 = _import(c, vault.root, "作品三", "photo", [src_c], ["旅行"])
    mgr = LibraryManager(c, vault.root)
    thumbs = ThumbnailService(c, vault.root)
    for iid in (i1, i2, i3):
        assert thumbs.ensure_thumbnail(iid) is not None
    orig_rels = {iid: c.list_assets(iid)[0]["rel_path"] for iid in (i1, i2, i3)}
    orig_dirs = {iid: vault.root / "library" / "photo" / iid for iid in (i1, i2, i3)}
    for d in orig_dirs.values():
        assert d.exists()

    host = mgr.merge_items([i1, i2, i3], "合并作品", "docs")
    assert host == i1
    item = c.get_item(i1)
    assert item["title"] == "合并作品" and item["kind"] == "docs"
    assert item["asset_count"] == 3
    assert c.get_item(i2) is None and c.get_item(i3) is None
    assert set(c.get_item_tags(i1)) == {"科幻", "旅行", "好看"}

    assets = c.list_assets(i1)
    assert len(assets) == 3
    rels = [a["rel_path"] for a in assets]
    assert all(r.startswith(f"library/docs/{i1}/") for r in rels)
    assert len(set(rels)) == 3
    names = sorted(Path(r).name for r in rels)
    assert names == ["c.png", "same (2).png", "same.png"]
    for r in rels:
        assert (vault.root / r).exists()
    # 源条目目录/缩略图清理，原来源文件仍在
    assert not orig_dirs[i1].exists() and not orig_dirs[i2].exists() and not orig_dirs[i3].exists()
    assert not (vault.root / ".vault" / "thumbs" / f"{i2}.jpg").exists()
    for src in (src_a, src_b, src_c):
        assert src.exists()
    # 搜索：新标题与新并集标签命中；被并条目旧标题不再命中
    assert [r["id"] for r in c.list_items(query="合并作品")] == [i1]
    assert [r["id"] for r in c.list_items(query="好看")] == [i1]
    assert c.list_items(query="作品二") == []

    # 守卫
    with pytest.raises(ValueError):
        mgr.merge_items([i1], "不够两条", "docs")
    with pytest.raises(ValueError):
        mgr.merge_items([i1, i1], "重复 id", "docs")
    with pytest.raises(ValueError):
        mgr.merge_items([i1, "missing"], "缺失", "docs")
    with pytest.raises(ValueError):
        mgr.merge_items([i1, i2], "坏分类", "nope")


def test_merge_items_rolls_back_files_on_db_failure(vault, tmp_path, monkeypatch):
    c = vault.catalog
    src_a = _png(tmp_path / "src" / "a.png", (10, 10, 10))
    src_b = _png(tmp_path / "src" / "b.png", (20, 20, 20))
    i1 = _import(c, vault.root, "甲", "photo", [src_a], ["一"])
    i2 = _import(c, vault.root, "乙", "photo", [src_b], ["二"])
    mgr = LibraryManager(c, vault.root)
    rel1 = c.list_assets(i1)[0]["rel_path"]
    rel2 = c.list_assets(i2)[0]["rel_path"]
    path1 = vault.root / rel1
    path2 = vault.root / rel2
    assert path1.exists() and path2.exists()

    def boom(*_args, **_kwargs):
        raise RuntimeError("模拟 DB 失败")

    monkeypatch.setattr(c, "merge_items_into", boom)
    with pytest.raises(RuntimeError):
        mgr.merge_items([i1, i2], "不应成功", "docs")

    # 文件/目录回滚，条目与路径原样
    assert path1.exists() and path2.exists()
    assert (vault.root / "library" / "photo" / i1).exists()
    assert not (vault.root / "library" / "docs" / i1).exists()
    assert c.get_item(i1)["title"] == "甲" and c.get_item(i1)["kind"] == "photo"
    assert c.get_item(i2) is not None and c.get_item(i2)["title"] == "乙"
    assert c.list_assets(i1)[0]["rel_path"] == rel1
    assert c.list_assets(i2)[0]["rel_path"] == rel2


def test_move_assets_to_other_item_and_merge_whole_item(vault, tmp_path):
    c = vault.catalog
    src_same = _png(tmp_path / "src" / "s" / "same.png", (1, 1, 1))
    src_extra = _png(tmp_path / "src" / "s" / "extra.png", (2, 2, 2))
    src_target = _png(tmp_path / "src" / "t" / "same.png", (3, 3, 3))
    src_id = _import(c, vault.root, "来源作品", "photo", [src_same, src_extra], ["来源", "共同"])
    tgt_id = _import(c, vault.root, "目标作品", "photo", [src_target], ["目标", "共同"])
    mgr = LibraryManager(c, vault.root)
    assets = c.list_assets(src_id)
    by_name = {a["original_name"]: a for a in assets}
    same_asset = by_name["same.png"]

    res = mgr.move_assets(src_id, [same_asset["id"]], tgt_id, merge_tags=True)
    assert res == {"moved": 1, "item_deleted": False, "remaining": 1, "target_id": tgt_id}
    assert len(c.list_assets(src_id)) == 1
    assert c.list_assets(src_id)[0]["original_name"] == "extra.png"
    tgt_assets = c.list_assets(tgt_id)
    assert len(tgt_assets) == 2
    tgt_names = sorted(Path(a["rel_path"]).name for a in tgt_assets)
    assert tgt_names == ["same (2).png", "same.png"]
    assert all(a["rel_path"].startswith(f"library/photo/{tgt_id}/") for a in tgt_assets)
    for a in tgt_assets:
        assert (vault.root / a["rel_path"]).exists()
    assert set(c.get_item_tags(tgt_id)) == {"目标", "共同", "来源"}
    assert set(c.get_item_tags(src_id)) == {"来源", "共同"}

    # 把剩余唯一文件也加入目标作品 → 来源条目自动删除
    last_asset = c.list_assets(src_id)[0]
    res2 = mgr.move_assets(src_id, [last_asset["id"]], tgt_id, merge_tags=True)
    assert res2["item_deleted"] is True and res2["remaining"] == 0
    assert c.get_item(src_id) is None
    assert not (vault.root / "library" / "photo" / src_id).exists()
    assert len(c.list_assets(tgt_id)) == 3
    assert set(c.get_item_tags(tgt_id)) == {"目标", "共同", "来源"}
    assert [r["id"] for r in c.list_items(query="来源")] == [tgt_id]
    assert c.list_items(query="来源作品") == []
    assert src_same.exists() and src_extra.exists() and src_target.exists()

    # 守卫
    with pytest.raises(ValueError):
        mgr.move_assets(tgt_id, [c.list_assets(tgt_id)[0]["id"]], tgt_id)
    with pytest.raises(ValueError):
        mgr.move_assets(tgt_id, [], tgt_id)
    with pytest.raises(ValueError):
        mgr.move_assets(tgt_id, [c.list_assets(tgt_id)[0]["id"]], "missing")


def test_move_assets_rolls_back_on_db_failure(vault, tmp_path, monkeypatch):
    c = vault.catalog
    s = _png(tmp_path / "src" / "s.png", (5, 5, 5))
    t = _png(tmp_path / "src" / "t.png", (6, 6, 6))
    sid = _import(c, vault.root, "S", "photo", [s])
    tid = _import(c, vault.root, "T", "photo", [t])
    mgr = LibraryManager(c, vault.root)
    a = c.list_assets(sid)[0]
    orig_path = vault.root / a["rel_path"]
    assert orig_path.exists()

    def boom(*_args, **_kwargs):
        raise RuntimeError("模拟转移失败")

    monkeypatch.setattr(c, "transfer_assets_to_item", boom)
    with pytest.raises(RuntimeError):
        mgr.move_assets(sid, [a["id"]], tid)
    assert orig_path.exists()
    assert c.get_item(sid) is not None and c.get_item(tid) is not None
    assert len(c.list_assets(sid)) == 1 and len(c.list_assets(tid)) == 1


# --------------------------------------------------------------------- GUI
@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_merge_dialogs(qapp, vault, tmp_path):
    from PySide6.QtWidgets import QDialog

    from dslb.ui.merge_dialog import MergeItemsDialog, MoveTargetDialog

    c = vault.catalog
    i1 = _import(c, vault.root, "条目一", "photo", [_png(tmp_path / "src" / "1.png", (1, 1, 1))])
    i2 = _import(c, vault.root, "条目二", "movie", [_png(tmp_path / "src" / "2.png", (2, 2, 2))])
    rows = c.list_items()
    cats = c.list_categories()
    dlg = MergeItemsDialog(rows, cats)
    assert dlg.title_edit.text() == rows[0]["title"]
    assert dlg.kind_combo.count() == 10
    assert dlg.list_widget.count() == len(rows)
    dlg.title_edit.setText("统一作品")
    dlg.kind_combo.setCurrentIndex(dlg.kind_combo.findData("docs"))
    assert dlg.values() == ("统一作品", "docs")
    dlg.title_edit.setText("   ")
    assert dlg.values()[0] == "未命名"
    dlg.close()

    others = [r for r in rows if r["id"] != i1]
    mv = MoveTargetDialog(others, cats, default_merge_tags=True)
    assert mv.list_widget.count() == len(others)
    assert mv.merge_tags() is True
    assert mv.selected_target_id() == ""
    assert not mv.btn_ok.isEnabled()
    mv.search_box.setText("条目二")
    qapp.processEvents()
    assert mv.list_widget.count() == 1
    mv.list_widget.setCurrentRow(0)
    qapp.processEvents()
    assert mv.selected_target_id() == i2
    assert mv.btn_ok.isEnabled()
    mv._on_accept()
    assert mv.result() == QDialog.DialogCode.Accepted
    mv.close()


def test_item_dialog_move_selected_to_other_item(qapp, vault, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog, QMessageBox

    from dslb.ui import item_dialog as item_dialog_mod
    from dslb.ui.item_dialog import ItemDialog

    c = vault.catalog
    s1 = _png(tmp_path / "src" / "s1.png", (11, 11, 11))
    s2 = _png(tmp_path / "src" / "s2.png", (12, 12, 12))
    t1 = _png(tmp_path / "src" / "t1.png", (13, 13, 13))
    sid = _import(c, vault.root, "来源作品", "photo", [s1, s2], ["来源标签"])
    tid = _import(c, vault.root, "目标作品", "photo", [t1], ["目标标签"])
    dlg = ItemDialog(c, vault.root, sid)
    assert dlg.btn_move.text() == "加入其他作品…"
    assert not dlg.btn_move.isEnabled()
    dlg.asset_list.clearSelection()
    dlg.asset_list.item(0).setSelected(True)
    qapp.processEvents()
    assert dlg.btn_move.isEnabled()

    class FakeMoveDialog:
        def __init__(self, *args, **kwargs):
            pass

        def exec(self):
            return QDialog.DialogCode.Accepted

        def selected_target_id(self):
            return tid

        def merge_tags(self):
            return True

    infos = []
    monkeypatch.setattr(item_dialog_mod, "MoveTargetDialog", FakeMoveDialog)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: infos.append(a))
    dlg._on_move_selected()
    assert len(c.list_assets(sid)) == 1 and len(c.list_assets(tid)) == 2
    assert set(c.get_item_tags(tid)) == {"目标标签", "来源标签"}
    assert dlg.asset_list.count() == 1
    assert infos and "目标作品" in str(infos[-1])
    dlg.close()


def test_main_window_merge_selected(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog

    from dslb.ui import main_window as mw_mod
    from dslb.ui.main_window import MainWindow

    v = Vault.open(tmp_path / "vault")
    try:
        c = v.catalog
        a = _png(tmp_path / "src" / "a.png", (21, 21, 21))
        b = _png(tmp_path / "src" / "b.png", (22, 22, 22))
        i1 = _import(c, v.root, "第一条", "photo", [a], ["甲"])
        i2 = _import(c, v.root, "第二条", "photo", [b], ["乙"])
        w = MainWindow(v)
        w.show()
        qapp.processEvents()
        w.table.selectAll()
        qapp.processEvents()
        assert len(w._selected_rows()) == 2
        assert w.btn_merge.isEnabled() and not w.btn_edit.isEnabled()

        class FakeMergeDialog:
            def __init__(self, rows, categories, parent=None):
                self.rows = rows

            def exec(self):
                return QDialog.DialogCode.Accepted

            def values(self):
                return ("窗口合并作品", "docs")

        monkeypatch.setattr(mw_mod, "MergeItemsDialog", FakeMergeDialog)
        w._merge_selected()
        qapp.processEvents()
        assert w.model.rowCount() == 1
        row = w.model.row_at(0)
        assert row["title"] == "窗口合并作品" and row["kind"] == "docs" and row["asset_count"] == 2
        alive = [x for x in (i1, i2) if c.get_item(x) is not None]
        assert len(alive) == 1
        assert set(c.get_item_tags(alive[0])) == {"甲", "乙"}
        assert not w.btn_merge.isEnabled()
        w._quitting = True
        w.close()
        qapp.processEvents()
    finally:
        v.close()
