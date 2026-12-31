import io
import json
import zipfile
from pathlib import Path

import pytest
from PIL import Image

from dslb.core.drafts import ItemDraft
from dslb.core.importer import ImportService
from dslb.core.organize import LibraryManager
from dslb.core.thumbnails import ThumbnailService
from dslb.core.vault import Vault


def _png(path: Path, size=(320, 200), color=(40, 120, 200)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


def _video(path: Path, w: int = 96, h: int = 54, seconds: float = 1.0, fps: int = 25) -> Path:
    import av

    path.parent.mkdir(parents=True, exist_ok=True)
    c = av.open(str(path), mode="w")
    s = c.add_stream("mpeg4", rate=fps)
    s.cctx.width = w
    s.cctx.height = h
    s.cctx.pix_fmt = "yuv420p"
    for i in range(max(1, int(seconds * fps))):
        f = av.VideoFrame(w, h, "yuv420p")
        f.pts = i
        for pk in s.encode(f):
            c.mux(pk)
    for pk in s.encode():
        c.mux(pk)
    c.close()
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


# ------------------------------------------------------------------ 入库后整理
def test_update_item_title_tags_and_kind_moves_files(vault, tmp_path):
    src = _png(tmp_path / "src" / "a.png")
    iid = _import(vault.catalog, vault.root, "旧标题", "photo", [src], ["科幻", "好看"])
    c = vault.catalog
    old_rel = c.list_assets(iid)[0]["rel_path"]
    assert old_rel.startswith(f"library/photo/{iid}/")
    old_file = vault.root / old_rel
    assert old_file.exists()

    mgr = LibraryManager(c, vault.root)
    updated = mgr.update_item(
        iid, title="新标题", kind="docs", creator="摄影师", description="整理后的简介", tags=["资料", "科幻"]
    )
    assert updated["kind"] == "docs" and updated["title"] == "新标题"
    assert updated["creator"] == "摄影师" and updated["description"] == "整理后的简介"
    assert set(c.get_item_tags(iid)) == {"资料", "科幻"}
    asset = c.list_assets(iid)[0]
    assert asset["rel_path"].startswith(f"library/docs/{iid}/")
    assert (vault.root / asset["rel_path"]).exists()
    assert not old_file.exists()
    assert not (vault.root / "library" / "photo" / iid).exists()
    assert [r["id"] for r in c.list_items(query="新标题")] == [iid]
    assert [r["id"] for r in c.list_items(query="资料")] == [iid]
    assert src.exists()

    # 同分类只改字段，不搬目录
    before = c.list_assets(iid)[0]["rel_path"]
    mgr.update_item(iid, title="再改标题", kind="docs", creator="", description="", tags=["资料"])
    assert c.get_item(iid)["title"] == "再改标题"
    assert c.list_assets(iid)[0]["rel_path"] == before
    assert c.get_item_tags(iid) == ["资料"]


def test_split_assets_success_and_guards(vault, tmp_path):
    a, b, cc = (_png(tmp_path / "src" / n, color=i) for i, n in enumerate(["a.png", "b.png", "c.png"]))
    iid = _import(vault.catalog, vault.root, "合并作品", "photo", [a, b, cc], ["合集", "旅行"])
    c = vault.catalog
    mgr = LibraryManager(c, vault.root)
    assets = c.list_assets(iid)
    assert len(assets) == 3
    first = assets[0]
    first_path = vault.root / first["rel_path"]
    assert first_path.exists()

    with pytest.raises(ValueError):
        mgr.split_assets(iid, [], "空")
    with pytest.raises(ValueError):
        mgr.split_assets(iid, [x["id"] for x in assets], "全部拆走")
    before_items = len(c.list_items())
    with pytest.raises(ValueError):
        mgr.split_assets(iid, [first["id"]], "")
    with pytest.raises(ValueError):
        mgr.split_assets(iid, [first["id"]], "新", new_kind="nope")
    assert len(c.list_items()) == before_items

    new_id = mgr.split_assets(iid, [first["id"]], "拆出的作品")
    new_item = c.get_item(new_id)
    assert new_item["title"] == "拆出的作品" and new_item["kind"] == "photo"
    assert set(c.get_item_tags(new_id)) == {"合集", "旅行"}
    new_assets = c.list_assets(new_id)
    assert len(new_assets) == 1
    assert new_assets[0]["id"] == first["id"]
    assert new_assets[0]["rel_path"].startswith(f"library/photo/{new_id}/")
    assert (vault.root / new_assets[0]["rel_path"]).exists()
    assert not first_path.exists()
    assert len(c.list_assets(iid)) == 2
    # 原始来源文件不动
    assert a.exists() and b.exists() and cc.exists()
    # 另一组：拆出的文件可改到别的分类（新分类会搬文件）
    d = _png(tmp_path / "src" / "d.png", color=4)
    e = _png(tmp_path / "src" / "e.png", color=5)
    photo2 = _import(c, vault.root, "两张图", "photo", [d, e], ["风景"])
    p2_assets = c.list_assets(photo2)
    nid2 = mgr.split_assets(photo2, [p2_assets[0]["id"]], "单张", new_kind="docs")
    assert c.get_item(nid2)["kind"] == "docs"
    assert c.list_assets(nid2)[0]["rel_path"].startswith(f"library/docs/{nid2}/")


def test_remove_assets_and_delete_items(vault, tmp_path):
    a, b = _png(tmp_path / "src" / "a.png", color=1), _png(tmp_path / "src" / "b.png", color=2)
    iid = _import(vault.catalog, vault.root, "待整理", "photo", [a, b], ["测试"])
    c = vault.catalog
    mgr = LibraryManager(c, vault.root)
    assets = c.list_assets(iid)
    rel0 = vault.root / assets[0]["rel_path"]
    rel1 = vault.root / assets[1]["rel_path"]
    assert rel0.exists() and rel1.exists()

    res = mgr.remove_assets(iid, [assets[0]["id"]])
    assert res == {"item_deleted": False, "removed": 1, "remaining": 1}
    assert not rel0.exists() and rel1.exists()
    assert c.get_item(iid) is not None and len(c.list_assets(iid)) == 1

    res = mgr.remove_assets(iid, [assets[1]["id"]])
    assert res["item_deleted"] is True
    assert c.get_item(iid) is None
    assert not rel1.exists()
    assert not (vault.root / "library" / "photo" / iid).exists()
    assert [r["id"] for r in c.list_items(query="待整理")] == []
    assert a.exists() and b.exists()  # 原件不动

    # 删除多个条目
    x, y = _png(tmp_path / "src" / "x.png", color=30), _png(tmp_path / "src" / "y.png", color=31)
    i1 = _import(c, vault.root, "条目甲", "photo", [x])
    i2 = _import(c, vault.root, "条目乙", "photo", [y])
    d1 = vault.root / "library" / "photo" / i1
    d2 = vault.root / "library" / "photo" / i2
    assert d1.exists() and d2.exists()
    out = mgr.delete_items([i1, i2, "missing-id"])
    assert sorted(out["deleted"]) == sorted([i1, i2])
    assert set(out["errors"]) == {"missing-id"}
    assert c.get_item(i1) is None and c.get_item(i2) is None
    assert not d1.exists() and not d2.exists()
    assert x.exists() and y.exists()
    assert c.list_items(query="条目甲") == []


# --------------------------------------------------------------------- 缩略图
def test_thumbnail_service_photo_video_text_and_cbz(vault, tmp_path):
    c = vault.catalog
    mgr = LibraryManager(c, vault.root)
    thumbs = ThumbnailService(c, vault.root)

    photo = _png(tmp_path / "src" / "photo.png", (320, 200))
    pid = _import(c, vault.root, "照片", "photo", [photo])
    rel = thumbs.ensure_thumbnail(pid)
    assert rel == f".vault/thumbs/{pid}.jpg"
    full = vault.root / rel
    assert full.exists()
    with Image.open(full) as im:
        assert im.format == "JPEG" and im.size == (320, 200)
    assert c.get_item(pid)["cover_rel"] == rel
    assert thumbs.ensure_thumbnail(pid) == rel
    mgr.invalidate_thumbnail(pid)
    assert c.get_item(pid)["cover_rel"] is None and not full.exists()
    assert thumbs.ensure_thumbnail(pid) == rel and full.exists()

    vid = _video(tmp_path / "src" / "movie.mp4", 96, 54)
    vid_id = _import(c, vault.root, "视频", "movie", [vid])
    vrel = thumbs.ensure_thumbnail(vid_id)
    assert vrel == f".vault/thumbs/{vid_id}.jpg"
    with Image.open(vault.root / vrel) as im:
        assert im.format == "JPEG" and im.size[0] <= 480 and im.size == (96, 54)

    txt = tmp_path / "src" / "note.txt"
    txt.write_text("只有文字，没有封面", encoding="utf-8")
    tid = _import(c, vault.root, "文本", "novel", [txt])
    # 0.31：无内嵌封面/抽帧失败时生成占位封面（不再停在失败标记 '-' 的分类图标）
    trel = thumbs.ensure_thumbnail(tid)
    assert trel == f".vault/thumbs/{tid}.jpg" and (vault.root / trel).exists()
    assert c.get_item(tid)["cover_rel"] == trel
    with Image.open(vault.root / trel) as im:
        assert im.size == (480, 360)
    assert thumbs.ensure_thumbnail(tid) == trel
    # 旧版遗留的 cover_rel='-' 也会在下次生成时升级为占位封面
    c.set_cover_rel(tid, "-")
    (vault.root / trel).unlink()
    assert thumbs.ensure_thumbnail(tid) == trel and (vault.root / trel).exists()

    # CBZ 漫画：取 zip 内第一张图片做封面
    cbz = tmp_path / "src" / "comic.cbz"
    buf = io.BytesIO()
    Image.new("RGB", (180, 260), (200, 80, 60)).save(buf, format="JPEG")
    with zipfile.ZipFile(cbz, "w") as zf:
        zf.writestr("001.jpg", buf.getvalue())
    cid = _import(c, vault.root, "漫画", "manga", [cbz])
    crel = thumbs.ensure_thumbnail(cid)
    assert crel is not None
    with Image.open(vault.root / crel) as im:
        assert im.size == (180, 260)


# --------------------------------------------------------------------- GUI
@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_main_window_view_modes_selection_and_icons(qapp, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QListView

    from dslb.ui.icons import KindIconFactory, icon_from_file
    from dslb.ui.main_window import MainWindow

    v = Vault.open(tmp_path / "vault")
    try:
        photo = _png(tmp_path / "src" / "photo.png")
        vid = _video(tmp_path / "src" / "movie.mp4")
        txt = tmp_path / "src" / "note.txt"
        txt.write_text("文本", encoding="utf-8")
        _import(v.catalog, v.root, "照片作品", "photo", [photo], ["旅行"])
        _import(v.catalog, v.root, "视频作品", "movie", [vid])
        _import(v.catalog, v.root, "文本作品", "novel", [txt])

        w = MainWindow(v)
        w.show()
        qapp.processEvents()
        assert w.model.rowCount() == 3 and w.list_model.rowCount() == 3
        assert w._view_mode == "detail"
        assert w.table.isVisible() and not w.list_view.isVisible()
        # 每个条目都有装饰图标（缩略图或分类兜底图标）
        for r in range(3):
            icon = w.model.data(w.model.index(r, 0), Qt.ItemDataRole.DecorationRole)
            assert icon is not None and not icon.isNull()
            licon = w.list_model.data(w.list_model.index(r, 0), Qt.ItemDataRole.DecorationRole)
            assert licon is not None and not licon.isNull()
        photo_row = next(r for r in range(3) if w.model.row_at(r)["title"] == "照片作品")
        # 缩略图改为后台补齐（不再卡 UI）：等待后台线程结束后再断言缓存
        from PySide6.QtTest import QTest
        for _ in range(300):
            qapp.processEvents()
            if (
                w._thumb_worker is None
                and not w._icon_schedule_timer.isActive()
                and not w._icon_flush_timer.isActive()
            ):
                break
            QTest.qWait(10)
        assert w._thumb_worker is None
        assert icon_from_file(v.root / f".vault/thumbs/{w.model.row_at(photo_row)['id']}.jpg") is not None
        assert not KindIconFactory.icon("anime").isNull()

        w.table.selectRow(photo_row)
        qapp.processEvents()
        assert w.btn_edit.isEnabled() and w.btn_delete.isEnabled()
        chosen = w._selected_item_ids()
        assert chosen

        w._set_view_mode("icon")
        qapp.processEvents()
        assert w._view_mode == "icon" and w.list_view.isVisible() and not w.table.isVisible()
        assert w.list_view.viewMode() == QListView.ViewMode.IconMode
        assert w._selected_item_ids() == chosen  # 切换视图保留选中

        w._set_view_mode("detail")
        qapp.processEvents()
        assert w.table.isVisible() and not w.list_view.isVisible()
        assert w._selected_item_ids() == chosen

        # 多选：编辑禁用、删除可用
        w.table.selectAll()
        qapp.processEvents()
        assert not w.btn_edit.isEnabled() and w.btn_delete.isEnabled()
        assert len(w._selected_item_ids()) == 3

        w._quitting = True
        w.close()
        qapp.processEvents()
    finally:
        v.close()


def test_item_dialog_edit_split_remove(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QInputDialog, QMessageBox

    from dslb.ui.item_dialog import ItemDialog

    v = Vault.open(tmp_path / "vault")
    try:
        a, b = _png(tmp_path / "src" / "a.png", color=11), _png(tmp_path / "src" / "b.png", color=22)
        iid = _import(v.catalog, v.root, "原始作品", "photo", [a, b], ["旅行", "科幻"])
        dlg = ItemDialog(v.catalog, v.root, iid)
        assert dlg.kind_combo.count() == 10
        assert dlg.asset_list.count() == 2
        assert dlg.title_edit.text() == "原始作品"
        assert set(dlg.tag_editor.tags()) == {"旅行", "科幻"}
        assert not dlg.btn_split.isEnabled()

        # 编辑标题/分类/自定义标签
        dlg.title_edit.setText("整理后的作品")
        idx = dlg.kind_combo.findData("docs")
        dlg.kind_combo.setCurrentIndex(idx)
        qapp.processEvents()
        dlg.tag_editor.custom_edit.setText("资料集")
        dlg.tag_editor._commit_custom_edit()
        assert "资料集" in dlg.tag_editor.tags()
        assert dlg._apply_edits()
        item = v.catalog.get_item(iid)
        assert item["title"] == "整理后的作品" and item["kind"] == "docs"
        assert set(v.catalog.get_item_tags(iid)) == {"旅行", "科幻", "资料集"}
        assert v.catalog.list_assets(iid)[0]["rel_path"].startswith(f"library/docs/{iid}/")

        # 选 1 个文件拆分
        dlg.asset_list.clearSelection()
        dlg.asset_list.item(0).setSelected(True)
        qapp.processEvents()
        assert dlg.btn_split.isEnabled() and dlg.btn_remove_files.isEnabled()
        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("拆出的作品", True))
        infos = []
        monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: infos.append(a))
        dlg._on_split()
        assert dlg.asset_list.count() == 1
        items = v.catalog.list_items()
        assert len(items) == 2
        new_row = next(r for r in items if r["title"] == "拆出的作品")
        assert new_row["kind"] == "docs" and v.catalog.get_item_tags(new_row["id"]) == v.catalog.get_item_tags(iid)
        assert len(v.catalog.list_assets(iid)) == 1

        # 移除最后一个文件 → 整个条目删除
        dlg.asset_list.clearSelection()
        dlg.asset_list.item(0).setSelected(True)
        qapp.processEvents()
        monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
        dlg._on_remove_files()
        assert v.catalog.get_item(iid) is None
        assert dlg.result() == dlg.DialogCode.Accepted
        assert dlg.isVisible() is False
        assert a.exists() and b.exists()
    finally:
        v.close()
