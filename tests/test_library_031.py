"""0.31.0「好整理」：标签浏览器、未打标签、三态批量编辑、占位/手动封面、拖放、回收站。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from PIL import Image

from dslb.config import AppConfig
from dslb.core.catalog import UNSET
from dslb.core.organize import LibraryManager
from dslb.core.thumbnails import ThumbnailService
from dslb.core.tag_presets import apply_batch_tags


def _mk(c, root, title: str, kind: str = "photo", *, tags=None, creator="测试作者", desc="原始简介",
        file_name: str = "main.png", content: bytes = b"not-a-real-image") -> str:
    iid = c.create_item(
        kind, title, creator=creator, description=desc, tags=list(tags or [])
    )
    rel = f"library/{kind}/{iid}/{file_name}"
    path = Path(root) / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    akind = "audio" if Path(file_name).suffix.lower() in (".wav", ".mp3", ".flac", ".ogg") else "image"
    c.add_asset(
        iid, kind=akind, rel_path=rel, original_name=file_name,
        format=Path(file_name).suffix.lstrip(".").lower() or "bin",
        size=len(content), sha256=hashlib.sha256(f"{iid}:{file_name}:{title}".encode()).hexdigest(),
    )
    return iid


def _png(path: Path, size=(120, 160), color=(18, 64, 120)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path)
    return path


# ------------------------------------------------------------------ data layer
def test_untagged_filter_composes_with_kind_and_search(vault):
    c = vault.catalog
    a = _mk(c, vault.root, "旅行图", "photo", tags=["旅行"])
    b = _mk(c, vault.root, "无签图", "photo", file_name="b.png")
    d = _mk(c, vault.root, "无签书", "book", file_name="book.txt")
    assert {r["id"] for r in c.list_items(untagged=True)} == {b, d}
    assert c.count_items(untagged=True) == 2
    assert {r["id"] for r in c.list_items(kind="photo", untagged=True)} == {b}
    assert c.count_items(kind="photo", untagged=True) == 1
    assert [r["id"] for r in c.list_items(query="无签", untagged=True)] == [b] or {r["id"] for r in c.list_items(query="无签", untagged=True)} == {b, d}
    assert c.list_items(query="无签书", untagged=True)[0]["id"] == d
    # 通用（非 untagged）列表不受影响
    assert {r["id"] for r in c.list_items()} == {a, b, d}
    assert c.count_items() == 3


def test_batch_update_items_preserves_individual_tags_and_validates(vault):
    c = vault.catalog
    i1 = _mk(c, vault.root, "一", tags=["旅行", "夜景"], file_name="1.png", creator="甲", desc="简介一")
    i2 = _mk(c, vault.root, "二", tags=["城市"], file_name="2.png", creator="乙", desc="简介二")
    i3 = _mk(c, vault.root, "三", file_name="3.png", creator="丙", desc="简介三")
    with c.conn:
        c.conn.execute("UPDATE items SET favorite = 1, rating = 4 WHERE id = ?", (i1,))
        c.conn.execute("UPDATE items SET favorite = 0, rating = NULL WHERE id = ?", (i2,))
    old_ts = c.get_item(i1)["updated_at"]
    out = c.batch_update_items(
        [i1, i2, i2, i3, "missing"],
        add_tags=["收藏", "新标签"], remove_tags=["夜景", "城市"],
        favorite=True, rating=3,
    )
    assert out["updated"] == 3
    assert set(out["tag_changed"]) == {i1, i2, i3}
    assert set(out["favorite_changed"]) == {i2, i3}
    assert set(out["rating_changed"]) == {i1, i2, i3}
    assert set(c.get_item_tags(i1)) == {"旅行", "收藏", "新标签"}
    assert set(c.get_item_tags(i2)) == {"收藏", "新标签"}
    assert set(c.get_item_tags(i3)) == {"收藏", "新标签"}
    assert c.get_item(i1)["favorite"] == 1 and c.get_item(i1)["rating"] == 3.0
    assert c.get_item(i2)["favorite"] == 1 and c.get_item(i2)["rating"] == 3.0
    assert c.get_item(i1)["title"] == "一" and c.get_item(i1)["creator"] == "甲"
    assert c.get_item(i1)["description"] == "简介一" and c.get_item(i2)["description"] == "简介二"
    assert c.get_item(i1)["updated_at"] >= old_ts
    # 新标签可用 FTS 搜索，且第二次相同操作没有实际变化
    assert i1 in {r["id"] for r in c.list_items(query="新标签")}
    before = c.get_item(i2)["updated_at"]
    out2 = c.batch_update_items([i1, i2, i3], add_tags=["收藏"], remove_tags=["夜景"], favorite=True, rating=3)
    assert out2["updated"] == 0 and c.get_item(i2)["updated_at"] == before
    # 清除评分
    cleared = c.batch_update_items([i1], rating=None)
    assert cleared["rating_changed"] == [i1] and c.get_item(i1)["rating"] is None
    # 仅收藏不写 updated_at（沿用 0.27/0.30 收藏语义）
    i4 = _mk(c, vault.root, "四", file_name="4.png")
    ts4 = c.get_item(i4)["updated_at"]
    out3 = c.batch_update_items([i4], favorite=True)
    assert out3["updated"] == 1 and c.get_item(i4)["updated_at"] == ts4 and c.get_item(i4)["favorite"] == 1
    for bad in (-0.1, 5.1, "x", True):
        with pytest.raises(ValueError):
            c.batch_update_items([i4], rating=bad)
    # 直接函数语义（保留顺序，添加去重，移除只剔除已存在）
    assert apply_batch_tags(["A", "b"], ["B", "C"], ["a", "x"]) == ["b", "C"]


# ------------------------------------------------------------------- organize
def test_manager_batch_edit_tags_category_and_preflight_errors(vault, tmp_path):
    c = vault.catalog
    root = vault.root
    mgr = LibraryManager(c, root)
    p1 = _mk(c, root, "照片甲", "photo", tags=["旧", "保留"], file_name="one.png", creator="甲")
    p2 = _mk(c, root, "照片乙", "photo", tags=["保留"], file_name="two.png", creator="乙")
    p3 = _mk(c, root, "书丙", "book", tags=["读"], file_name="three.txt", creator="丙")
    # 目标分类目录冲突：该条不能动，其余继续成功
    conflict = _mk(c, root, "冲突照片", "photo", tags=["旧"], file_name="conflict.png")
    (root / "library" / "book" / conflict).mkdir(parents=True)
    res = mgr.batch_edit(
        [p1, p2, p3, conflict, "missing"],
        add_tags=["批", "批"], remove_tags=["旧"],
        category="book", favorite=True, rating=5,
    )
    assert set(res["updated_ids"]) == {p1, p2, p3}
    assert res["moved"] == 2 and conflict not in res["updated_ids"] and "missing" in res["errors"]
    assert "目标分类目录已存在" in res["errors"][conflict]
    for iid in (p1, p2):
        item = c.get_item(iid)
        assert item["kind"] == "book" and item["favorite"] == 1 and item["rating"] == 5.0
        asset = c.list_assets(iid)[0]
        assert asset["rel_path"].startswith(f"library/book/{iid}/")
        assert (root / asset["rel_path"]).exists()
        assert not (root / "library" / "photo" / iid / Path(asset["rel_path"]).name).exists()
        assert item["title"].startswith("照片") and item["creator"] in ("甲", "乙")
    assert set(c.get_item_tags(p1)) == {"保留", "批"} and set(c.get_item_tags(p2)) == {"保留", "批"}
    assert set(c.get_item_tags(p3)) == {"读", "批"} and c.get_item_tags(conflict) == ["旧"]
    assert c.get_item(conflict)["kind"] == "photo" and c.get_item(conflict)["favorite"] == 0
    assert (root / "library" / "photo" / conflict / "conflict.png").exists()
    # 非法参数在任何移动前拒绝
    bad_rating = _mk(c, root, "评分非法", "photo", file_name="bad.png")
    with pytest.raises(ValueError):
        mgr.batch_edit([bad_rating], category="book", rating=9)
    assert c.get_item(bad_rating)["kind"] == "photo"
    assert (root / "library" / "photo" / bad_rating / "bad.png").exists()
    with pytest.raises(ValueError):
        mgr.batch_edit([bad_rating], category="nope")
    # 仅加标签/清除评分，不改分类
    res2 = mgr.batch_edit([bad_rating], add_tags=["单"], remove_tags=["不存在"], rating=2)
    assert res2["updated"] == 1 and c.get_item_tags(bad_rating) == ["单"]
    assert c.get_item(bad_rating)["kind"] == "photo" and c.get_item(bad_rating)["rating"] == 2.0


# ------------------------------------------------------------------- thumbnails
def test_placeholder_manual_cover_and_restore_auto(vault, tmp_path):
    c = vault.catalog
    root = vault.root
    mgr = LibraryManager(c, root)
    thumbs = ThumbnailService(c, root)
    iid = _mk(c, root, "第一首练习曲", "music", creator="鲸鱼", file_name="track.wav", content=b"not-audio")
    rel = thumbs.ensure_thumbnail(iid)
    assert rel == f".vault/thumbs/{iid}.jpg" and (root / rel).exists()
    assert c.get_item(iid)["cover_rel"] == rel
    with Image.open(root / rel) as im:
        assert im.size == (480, 360) and im.format == "JPEG"
    old_bytes = (root / rel).read_bytes()
    # 自动占位随标题/作者变化重建
    updated = mgr.update_item(iid, title="完全不同长度的新歌名字测试占位", kind="music", creator="新作者", description="", tags=["音乐"])
    assert updated["cover_rel"] is None and not (root / rel).exists()
    new_rel = thumbs.ensure_thumbnail(iid)
    assert new_rel == rel and (root / rel).read_bytes() != old_bytes
    # 手动封面：复制到 .vault/covers，优先于抽取/占位
    cover_src = _png(tmp_path / "manual.png", size=(100, 150), color=(180, 30, 90))
    manual_rel = thumbs.set_manual_cover(iid, cover_src)
    assert manual_rel == f".vault/covers/{iid}.png" and (root / manual_rel).exists()
    assert c.get_item(iid)["cover_rel"] is None and not (root / rel).exists()
    assert thumbs.is_manual_cover(iid) and thumbs.manual_cover_rel(iid) == manual_rel
    mrel = thumbs.ensure_thumbnail(iid)
    assert mrel == rel and (root / rel).exists()
    with Image.open(root / rel) as im:
        assert im.size == (100, 150)
        px = im.convert("RGB").getpixel((50, 80))
        assert px[0] > 120 and px[2] > 50 and px[1] < 90
    # 标题变动不覆盖手动封面
    mgr.update_item(iid, title="手动封面后改名", kind="music", creator="另一作者", description="说明")
    assert c.get_item(iid)["cover_rel"] == rel and (root / rel).exists()
    assert thumbs.is_manual_cover(iid)
    # 恢复自动：清理手动副本与 meta，重新生成占位
    thumbs.restore_auto_cover(iid)
    assert not thumbs.is_manual_cover(iid) and not list((root / ".vault" / "covers").glob(f"{iid}.*"))
    meta = json.loads(c.get_item(iid)["meta_json"] or "{}")
    assert "cover_mode" not in meta and "cover_manual_rel" not in meta
    assert c.get_item(iid)["cover_rel"] is None and not (root / rel).exists()
    auto_rel = thumbs.ensure_thumbnail(iid)
    assert auto_rel == rel and (root / rel).exists()
    with Image.open(root / rel) as im:
        assert im.size == (480, 360)
    # 非法来源拒绝且不破坏已有封面
    bad = tmp_path / "not-image.txt"
    bad.write_text("nope", encoding="utf-8")
    with pytest.raises(ValueError):
        thumbs.set_manual_cover(iid, bad)
    assert not thumbs.is_manual_cover(iid)


# ----------------------------------------------------------------------- trash
def test_trash_delete_restore_roundtrip(vault, tmp_path):
    c = vault.catalog
    root = vault.root
    mgr = LibraryManager(c, root)
    source = tmp_path / "originals" / "keep.png"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"source-original")
    raw = _png(tmp_path / "seed.png", size=(64, 48))
    iid = _mk(c, root, "可恢复条目", "photo", tags=["旅行", "待整理"], creator="作者", desc="原始简介",
              file_name="pic.png", content=raw.read_bytes())
    aid = int(c.list_assets(iid)[0]["id"])
    c.save_progress(iid, aid, position=12.5, total=100, percent=12.5, finished=False)
    c.batch_update_items([iid], favorite=True, rating=4.5)
    item_dir = root / "library" / "photo" / iid
    original_bytes = (item_dir / "pic.png").read_bytes()
    out = mgr.delete_items([iid, "missing"])
    assert out["trashed"] == [iid] and out["deleted"] == [iid] and "missing" in out["errors"]
    assert c.get_item(iid) is None and not item_dir.exists()
    entries = mgr.list_trash()
    assert len(entries) == 1
    entry = entries[0]
    assert entry["item_id"] == iid and entry["title"] == "可恢复条目" and entry["kind"] == "photo"
    assert entry["asset_count"] == 1 and entry["size"] == len(original_bytes)
    snapshot_path = root / ".vault" / "trash" / entry["trash_id"] / "entry.json"
    snap = json.loads(snapshot_path.read_text(encoding="utf-8"))
    assert snap["bundle"]["progress"] and snap["bundle"]["assets"][0]["id"] == aid
    assert source.read_bytes() == b"source-original"  # 库外来源不参与
    restored = mgr.restore_trash(entry["trash_id"])
    assert restored == {"restored": iid, "kind": "photo"}
    item = c.get_item(iid)
    assert item["title"] == "可恢复条目" and item["creator"] == "作者" and item["description"] == "原始简介"
    assert item["favorite"] == 1 and item["rating"] == 4.5 and item["cover_rel"] is None
    assert set(c.get_item_tags(iid)) == {"旅行", "待整理"}
    prog = c.get_progress(iid)
    assert prog and prog["asset_id"] == aid and prog["position"] == 12.5 and prog["percent"] == 12.5
    assets = c.list_assets(iid)
    assert len(assets) == 1 and assets[0]["id"] == aid
    assert assets[0]["rel_path"] == f"library/photo/{iid}/pic.png"
    assert (root / assets[0]["rel_path"]).read_bytes() == original_bytes
    assert mgr.list_trash() == [] and not snapshot_path.parent.exists()
    # 恢复后的缩略图可重新生成
    thumbs = ThumbnailService(c, root)
    assert thumbs.ensure_thumbnail(iid) == f".vault/thumbs/{iid}.jpg"


def test_trash_empty_removes_manual_cover_and_all_payload(vault, tmp_path):
    c = vault.catalog
    root = vault.root
    mgr = LibraryManager(c, root)
    thumbs = ThumbnailService(c, root)
    i1 = _mk(c, root, "条目一", "music", file_name="one.wav")
    i2 = _mk(c, root, "条目二", "book", file_name="two.txt")
    cover_src = _png(tmp_path / "cover.png")
    thumbs.set_manual_cover(i1, cover_src)
    manual = root / ".vault" / "covers" / f"{i1}.png"
    assert manual.exists()
    out = mgr.delete_items([i1, i2])
    assert len(out["trashed"]) == 2 and len(mgr.list_trash()) == 2
    # 在回收站期间手动封面副本仍保留，便于恢复
    assert manual.exists()
    # 只恢复 i2 后清空回收站：i1（含手动封面）永久删除并清理封面副本
    entry_i2 = next(e for e in mgr.list_trash() if e["item_id"] == i2)
    mgr.restore_trash(entry_i2["trash_id"])
    assert c.get_item(i2) is not None and c.get_item(i1) is None
    count = mgr.empty_trash()
    assert count == 1 and mgr.list_trash() == []
    assert c.get_item(i1) is None
    assert not manual.exists()
    trash_root = root / ".vault" / "trash"
    assert not trash_root.exists() or list(trash_root.iterdir()) == []
    # i1 的绘制缓存已不存在，库内目录也不再存在
    assert not (root / "library" / "music" / i1).exists()
    assert not (root / ".vault" / "thumbs" / f"{i1}.jpg").exists()


# --------------------------------------------------------------------- GUI
@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _new_window(vault, *, auto=False):
    from dslb.ui.main_window import MainWindow

    w = MainWindow(
        vault,
        config=AppConfig(vault_root=str(vault.root), default_view="detail", auto_thumbnails=auto),
    )
    w.show()
    return w


def _close_window(w, qapp):
    w._quitting = True
    w.close()
    qapp.processEvents()


def test_filter_popup_untagged_manage_and_chips(qapp, vault, monkeypatch):
    """0.32.1：侧栏 TAGS 浏览器整块移除；未打标签与标签整理收进筛选浮层，chip 逻辑保留。"""
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from dslb.ui.sidebar import ROLE_EXPANDED
    import dslb.ui.main_window as mw_mod

    c = vault.catalog
    a = _mk(c, vault.root, "旅行照片", "photo", tags=["旅行", "风景"])
    b = _mk(c, vault.root, "夜读", "book", tags=["阅读"], file_name="book.txt")
    d = _mk(c, vault.root, "无签歌", "music", file_name="song.wav")
    e = _mk(c, vault.root, "无签图", "photo", file_name="plain.png")
    c.set_item_tags(e, ["未用标签"])
    c.set_item_tags(e, [])  # 留下一个 uses=0 的空标签，筛选浮层不列
    w = _new_window(vault)
    qapp.processEvents()
    try:
        # 侧栏不再有 TAGS 区块/独立标签浏览器；0.30.1 资源库默认收起保持
        assert not hasattr(w, "tag_browser") and not hasattr(w, "_update_tag_browser")
        assert not hasattr(w, "_on_tag_browser_filters_changed")
        assert w._archive_collapsed is True and w.sidebar.isRowHidden(1)
        assert w.sidebar.item(0).data(ROLE_EXPANDED) is False
        # 筛选浮层：标签仅在用、未打标签移到这里
        w.btn_filter.click()
        qapp.processEvents()
        popup = w._filter_popup
        assert popup is not None and popup.isVisible()
        assert set(popup._tag_checks) == {"旅行", "风景", "阅读"}
        assert "未用标签" not in popup._tag_checks
        assert popup.untagged_check.isVisible() and not popup.untagged_check.isChecked()
        assert popup.btn_manage.isVisible() and "整理" in popup.btn_manage.text()
        # 标签多选 AND
        popup._tag_checks["旅行"].click()
        qapp.processEvents()
        assert w._filter_tags == ["旅行"] and w._filter_untagged is False
        assert [w.model.row_at(r)["id"] for r in range(w.model.rowCount())] == [a]
        assert any("标签：旅行" in b.text() for b in w._filter_chips)
        assert w.btn_filter.text() == "" and "已启用 1 项" in w.btn_filter.toolTip()
        popup._tag_checks["阅读"].click()
        qapp.processEvents()
        assert w._filter_tags == ["旅行", "阅读"] and w.model.rowCount() == 0
        assert w.btn_filter.text() == "" and "已启用 2 项" in w.btn_filter.toolTip()
        popup._tag_checks["阅读"].click()
        qapp.processEvents()
        assert w._filter_tags == ["旅行"] and w.model.rowCount() == 1
        # 勾选未打标签：与标签互斥，清空标签条件，只留无标签条目
        popup.untagged_check.click()
        qapp.processEvents()
        assert w._filter_untagged is True and w._filter_tags == []
        assert {w.model.row_at(r)["id"] for r in range(w.model.rowCount())} == {d, e}
        assert not any(chk.isChecked() for chk in popup._tag_checks.values())
        assert any("未打标签" in b.text() for b in w._filter_chips)
        assert w.btn_filter.text() == "" and "已启用 1 项" in w.btn_filter.toolTip()
        # 未打标签时点标签：自动取消未打标签
        popup._tag_checks["阅读"].click()
        qapp.processEvents()
        assert w._filter_tags == ["阅读"] and w._filter_untagged is False
        assert not popup.untagged_check.isChecked()
        assert [w.model.row_at(r)["id"] for r in range(w.model.rowCount())] == [b]
        assert not any("未打标签" in b.text() for b in w._filter_chips)
        # 取消唯一标签回到全部，筛选条隐藏
        popup._tag_checks["阅读"].click()
        qapp.processEvents()
        assert w._filter_tags == [] and w._filter_untagged is False and w.model.rowCount() == 4
        assert w.btn_filter.text() == "" and w.btn_filter.property("active") is False and not w.filter_bar.isVisible()
        # 勾选未打标签后点 chips 行的「清空全部」真实按钮
        popup.untagged_check.click()
        qapp.processEvents()
        assert w._filter_untagged is True and w.filter_bar.isVisible()
        from PySide6.QtWidgets import QPushButton
        clear_btn = w.filter_bar.findChild(QPushButton, "filterClearBtn")
        assert clear_btn is not None
        QTest.mouseClick(clear_btn, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert not w._filter_untagged and not w._filter_tags and w.model.rowCount() == 4
        assert not popup.isVisible()
        # 标签整理入口：筛选浮层「标签整理…」关闭弹层并打开管理器
        opened = []

        class FakeManager:
            changed = type("S", (), {"connect": lambda self, fn: None})()

            def __init__(self, catalog, parent=None):
                opened.append(catalog)

            def exec(self):
                opened.append("exec")
                return 0

        monkeypatch.setattr(mw_mod, "TagManagerDialog", FakeManager)
        w.btn_filter.click()
        qapp.processEvents()
        popup = w._filter_popup
        popup.btn_manage.click()
        qapp.processEvents()
        assert len(opened) == 2 and opened[-1] == "exec"
        assert not popup.isVisible()
        # 资源库折叠仍独立可用（移除 TAGS 不影响）
        w._toggle_archive_group()
        qapp.processEvents()
        assert w._archive_collapsed is False and not w.sidebar.isRowHidden(1)
    finally:
        _close_window(w, qapp)


def test_batch_dialog_three_state_preview_and_apply_plan(qapp, vault):
    from dslb.ui.batch_edit_dialog import BatchEditDialog

    c = vault.catalog
    root = vault.root
    p1 = _mk(c, root, "照片一", "photo", tags=["旅行", "夜景"], creator="甲", desc="甲简介", file_name="p1.png")
    p2 = _mk(c, root, "照片二", "photo", tags=["旅行"], creator="乙", desc="乙简介", file_name="p2.png")
    p3 = _mk(c, root, "书三", "book", tags=["阅读"], creator="丙", desc="丙简介", file_name="p3.txt")
    c.batch_update_items([p1], favorite=True, rating=4)
    c.batch_update_items([p3], rating=3)
    cats = c.list_categories()
    dlg = BatchEditDialog(c, [p1, p2, p3], cats)
    dlg.show()
    qapp.processEvents()
    try:
        # 混合状态摘要
        assert "照片 2 项" in dlg.category_state.text() and "书籍 1 项" in dlg.category_state.text()
        assert "部分已收藏（1/3，混合）" in dlg.favorite_state.text()
        assert "★★★★" in dlg.rating_state.text() and "未评分 1" in dlg.rating_state.text()
        # 三态持有状态 + 默认不勾选移除、不修改时禁用应用
        assert dlg.remove_panel.presence("旅行") == "some"
        assert "部分 2/3" in dlg.remove_panel._state_labels["旅行".casefold()].text()
        assert dlg.remove_panel.presence("夜景") == "some"
        assert dlg.remove_panel.presence("不存在") == "none"
        assert all(not chk.isChecked() for chk in dlg.remove_panel.checks().values())
        assert "尚未选择任何修改" in dlg.preview_label.text()
        assert dlg.btn_apply.isEnabled() is False and dlg.affected_count() == 0
        dlg._on_apply()
        assert dlg.result() == 0  # 无变化不关闭/不接受
        # 勾选移除「旅行」：仅从已含标签的 p1/p2 移除，预览关联数正确
        dlg.remove_panel.checks()["旅行".casefold()].setChecked(True)
        qapp.processEvents()
        assert "移除标签：旅行" in dlg.preview_label.text()
        assert "移除 2 条关联" in dlg.preview_label.text()
        assert dlg.btn_apply.isEnabled() and dlg.affected_count() == 2
        dlg.remove_panel.checks()["旅行".casefold()].setChecked(False)
        # 添加标签：输入并点添加（真实控件路径）
        dlg.added_preview_edit.setText("收藏")
        dlg.add_tag_editor._commit_custom_edit()
        dlg.added_preview_edit.setText("新标签")
        dlg.add_tag_editor._commit_custom_edit()
        qapp.processEvents()
        assert dlg.add_tag_editor.tags() == ["收藏", "新标签"]
        assert "添加标签：收藏、新标签" in dlg.preview_label.text()
        # 设置分类/收藏/评分，预览精确统计
        dlg.category_combo.setCurrentIndex(dlg.category_combo.findData("book"))
        dlg.favorite_combo.setCurrentIndex(dlg.favorite_combo.findData(True))
        dlg.rating_combo.setCurrentIndex(dlg.rating_combo.findData(5.0))
        qapp.processEvents()
        text = dlg.preview_label.text()
        assert "将影响：3 / 3 项" in text
        assert "分类：全部改为「书籍」（移动 2 项）" in text
        assert "收藏：设为收藏（改变 2 项）" in text
        assert "评分：设为 ★★★★★（改变 3 项）" in text
        plan = dlg.values()
        assert plan["add_tags"] == ["收藏", "新标签"] and plan["remove_tags"] == []
        assert plan["category"] == "book" and plan["favorite"] is True and plan["rating"] == 5.0
        assert dlg.affected_count() == 3 and dlg.btn_apply.isEnabled()
        # 分类 + 标签 + 收藏 + 评分的同一个 plan 真正应用，且不覆盖单条差异
        res = LibraryManager(c, root).batch_edit([p1, p2, p3], **plan)
        assert res["updated"] == 3 and res["moved"] == 2 and not res["errors"]
        assert c.get_item(p1)["kind"] == "book" and c.get_item(p1)["creator"] == "甲"
        assert c.get_item(p1)["description"] == "甲简介" and c.get_item(p2)["description"] == "乙简介"
        assert c.get_item(p1)["favorite"] == 1 and c.get_item(p2)["favorite"] == 1
        assert all(c.get_item(i)["rating"] == 5.0 for i in (p1, p2, p3))
        assert set(c.get_item_tags(p1)) == {"旅行", "夜景", "收藏", "新标签"}
        assert set(c.get_item_tags(p2)) == {"旅行", "收藏", "新标签"}
        assert set(c.get_item_tags(p3)) == {"阅读", "收藏", "新标签"}
        # 清除评分选项
        dlg2 = BatchEditDialog(c, [p1, p2], cats)
        dlg2.rating_combo.setCurrentIndex(dlg2.rating_combo.findData("clear"))
        dlg2._update_preview()
        assert dlg2.values()["rating"] is None
        assert "清除评分（改变 2 项）" in dlg2.preview_label.text()
    finally:
        dlg.close()
        qapp.processEvents()


def test_window_batch_button_wiring_and_context_menus(qapp, vault, monkeypatch):
    from PySide6.QtWidgets import QDialog
    import dslb.ui.main_window as mw_mod
    from dslb.ui.icons import KindIconFactory

    c = vault.catalog
    p1 = _mk(c, vault.root, "批一", "photo", tags=["旅行", "保留"], creator="甲", desc="简介甲", file_name="a.png")
    p2 = _mk(c, vault.root, "批二", "photo", tags=["旅行"], creator="乙", desc="简介乙", file_name="b.png")
    p3 = _mk(c, vault.root, "批三", "photo", file_name="c.png")
    w = _new_window(vault)
    qapp.processEvents()
    captured = {}

    class FakeDialog:
        def __init__(self, catalog, ids, categories, parent=None):
            captured["ids"] = list(ids)

        def exec(self):
            return QDialog.DialogCode.Accepted

        def values(self):
            return {
                "add_tags": ["批量"], "remove_tags": ["旅行"], "category": "book",
                "favorite": True, "rating": 4,
            }

    monkeypatch.setattr(mw_mod, "BatchEditDialog", FakeDialog)
    try:
        assert hasattr(w, "act_batch") and "回收站" in w._rail_buttons
        assert not w.btn_batch_edit.isEnabled() and w.btn_batch_edit.isHidden()
        w._select_item_ids([p1])
        w._update_action_state()
        qapp.processEvents()
        assert w.btn_batch_edit.isHidden()  # 单条用编辑/整理，不显示批量
        w._select_item_ids([p1, p2])
        w._update_action_state()
        qapp.processEvents()
        assert not w.btn_batch_edit.isVisible() and w.btn_batch_edit.isEnabled()
        assert w.act_batch.isEnabled()
        # 模拟旧缩略图仍在内存缓存：改分类后 refresh 必须丢弃旧图标，等待后台重建
        w._icon_cache[p1] = (f".vault/thumbs/{p1}.jpg", KindIconFactory.icon("photo"))
        w._icon_cache[p2] = (f".vault/thumbs/{p2}.jpg", KindIconFactory.icon("photo"))
        menu_multi = w._build_item_context_menu([w.vault.catalog.get_item(p1), w.vault.catalog.get_item(p2)])
        multi_texts = [a.text() for a in menu_multi.actions() if not a.isSeparator()]
        assert "批量编辑（2）…" in multi_texts
        # 单条菜单有封面入口、无批量入口；恢复自动封面仅手动封面时可用
        menu_single = w._build_item_context_menu([w.vault.catalog.get_item(p1)])
        single_by_text = {a.text(): a for a in menu_single.actions() if not a.isSeparator()}
        assert "设置封面…" in single_by_text and "恢复自动封面" in single_by_text
        assert "恢复自动封面" in single_by_text and single_by_text["恢复自动封面"].isEnabled() is False
        assert "批量编辑（1）…" not in single_by_text
        # 多选状态执行批量编辑（假对话框返回 plan）
        w._batch_edit_selected()
        qapp.processEvents()
        assert set(captured["ids"]) == {p1, p2}
        assert set(c.get_item_tags(p1)) == {"保留", "批量"}
        assert c.get_item_tags(p2) == ["批量"]
        assert c.get_item_tags(p3) == []
        assert c.get_item(p1)["kind"] == "book" and c.get_item(p2)["kind"] == "book"
        assert p1 not in w._icon_cache and p2 not in w._icon_cache
        assert c.get_item(p1)["favorite"] == 1 and c.get_item(p2)["favorite"] == 1
        assert c.get_item(p1)["rating"] == 4.0 and c.get_item(p2)["rating"] == 4.0
        assert c.get_item(p1)["creator"] == "甲" and c.get_item(p2)["description"] == "简介乙"
        assert set(w._selected_item_ids()) == {p1, p2}
        assert not w.btn_selection.isVisible()
        assert "已选 2 项" in w.btn_selection.text()  # 仅内部状态，不显示在界面上
    finally:
        _close_window(w, qapp)


def test_window_manual_cover_actions_and_restore(qapp, vault, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFileDialog

    c = vault.catalog
    iid = _mk(c, vault.root, "封面测试", "music", file_name="track.wav")
    src = _png(tmp_path / "cover.png", size=(90, 120), color=(200, 40, 60))
    w = _new_window(vault)
    qapp.processEvents()
    try:
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: (str(src), "图片文件"))
        w._set_cover_for_item(iid)
        qapp.processEvents()
        assert w._thumbs.is_manual_cover(iid)
        manual = w.vault.root / ".vault" / "covers" / f"{iid}.png"
        assert manual.exists()
        menu = w._build_item_context_menu([c.get_item(iid)])
        by_text = {a.text(): a for a in menu.actions() if not a.isSeparator()}
        assert by_text["恢复自动封面"].isEnabled()
        w._restore_auto_cover_item(iid)
        qapp.processEvents()
        assert not w._thumbs.is_manual_cover(iid) and not manual.exists()
        assert c.get_item(iid)["cover_rel"] is None
        menu2 = w._build_item_context_menu([c.get_item(iid)])
        by_text2 = {a.text(): a for a in menu2.actions() if not a.isSeparator()}
        assert by_text2["恢复自动封面"].isEnabled() is False
        # 取消选择文件：不改动
        monkeypatch.setattr(QFileDialog, "getOpenFileName", lambda *a, **k: ("", ""))
        w._set_cover_for_item(iid)
        assert not w._thumbs.is_manual_cover(iid)
    finally:
        _close_window(w, qapp)


def test_drag_and_drop_local_files_only_and_busy(qapp, vault, tmp_path, monkeypatch):
    from PySide6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
    from PySide6.QtGui import QDragEnterEvent, QDropEvent

    f = tmp_path / "drop_file.png"
    f.write_bytes(b"x")
    folder = tmp_path / "drop_folder"
    folder.mkdir()
    w = _new_window(vault)
    qapp.processEvents()
    captured = []
    try:
        w._open_import_dialog = lambda paths: captured.extend(paths)
        assert w.acceptDrops() is True
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(f)), QUrl.fromLocalFile(str(folder)), QUrl("https://example.invalid/x")])
        assert w._dropped_local_paths(mime) == [f, folder]
        enter = QDragEnterEvent(
            QPoint(10, 10), Qt.DropAction.CopyAction, mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        )
        w.dragEnterEvent(enter)
        assert enter.isAccepted()
        drop = QDropEvent(
            QPointF(10, 10), Qt.DropAction.CopyAction, mime,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        )
        w.dropEvent(drop)
        assert drop.isAccepted() and captured == [f, folder]

        # 仅远程 URL 不接受
        remote = QMimeData()
        remote.setUrls([QUrl("https://example.invalid/only")])
        assert w._dropped_local_paths(remote) == []
        enter_remote = QDragEnterEvent(
            QPoint(10, 10), Qt.DropAction.CopyAction, remote,
            Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
        )
        w.dragEnterEvent(enter_remote)
        assert not enter_remote.isAccepted()

        # 导入进行中：拖入被忽略并提示，不打开新的扫描
        class BusyWorker:
            def isRunning(self):
                return True

        w._worker = BusyWorker()
        try:
            before = list(captured)
            drop_busy = QDropEvent(
                QPointF(10, 10), Qt.DropAction.CopyAction, mime,
                Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier,
            )
            w.dropEvent(drop_busy)
            assert captured == before
            assert "导入进行中" in w.statusBar().currentMessage()
        finally:
            w._worker = None
        # 非文件 MIME 不处理
        empty = QMimeData()
        empty.setText("hello")
        assert w._dropped_local_paths(empty) == []
    finally:
        _close_window(w, qapp)


def test_delete_selected_moves_to_trash_and_trash_dialog(qapp, vault, monkeypatch):
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QMessageBox
    from dslb.ui.trash_dialog import TrashDialog

    c = vault.catalog
    i1 = _mk(c, vault.root, "删一", "photo", tags=["旅行"], file_name="d1.png")
    i2 = _mk(c, vault.root, "删二", "book", tags=["阅读"], file_name="d2.txt")
    w = _new_window(vault)
    qapp.processEvents()
    questions = []
    try:
        w._select_item_ids([i1, i2])
        w._update_action_state()
        monkeypatch.setattr(
            QMessageBox, "question",
            lambda *a, **k: questions.append(a) or QMessageBox.StandardButton.Yes,
        )
        w._delete_selected()
        qapp.processEvents()
        assert c.get_item(i1) is None and c.get_item(i2) is None
        assert w.model.rowCount() == 0
        assert questions and "回收站" in str(questions[0])
        assert len(w._manager.list_trash()) == 2
        assert any("移入回收站" in w.statusBar().currentMessage() for _ in [0])
        # 左侧回收站入口真实点击可打开非阻塞路径（monkeypatch 对话框 exec 以避免模态阻塞）
        opened = []
        class FakeTrash:
            def __init__(self, manager, parent=None):
                opened.append(manager)
            changed = type("S", (), {"connect": lambda self, fn: None})()
            def exec(self):
                opened.append("exec")
                return 0
        import dslb.ui.main_window as mw_mod
        monkeypatch.setattr(mw_mod, "TrashDialog", FakeTrash)
        w._rail_buttons["回收站"].click()
        qapp.processEvents()
        assert len(opened) == 2 and opened[-1] == "exec"

        # 真实 TrashDialog UI：列出、选择恢复、清空
        w._quitting = True
        w.close()  # 先关闭主窗（本测试只验证管理器和回收站对话框）
        qapp.processEvents()
        dlg = TrashDialog(w._manager)
        dlg.show()
        qapp.processEvents()
        try:
            assert dlg.list.count() == 2 and not dlg.empty_label.isVisible()
            assert dlg.btn_restore.isEnabled() is False and dlg.btn_empty.isEnabled()
            changed_events = []
            dlg.changed.connect(lambda: changed_events.append(1))
            dlg.list.setCurrentRow(0)
            item = dlg.list.item(0)
            item.setSelected(True)
            tid = str(item.data(Qt.ItemDataRole.UserRole + 61))
            assert dlg.btn_restore.isEnabled()
            dlg._restore_selected()
            qapp.processEvents()
            assert len(changed_events) == 1 and dlg.list.count() == 1
            restored_ids = [i for i in (i1, i2) if c.get_item(i) is not None]
            assert len(restored_ids) == 1 and tid
            # 清空剩余条目
            monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
            dlg._empty_all()
            qapp.processEvents()
            assert dlg.list.count() == 0 and dlg.empty_label.isVisible()
            assert len(changed_events) == 2 and w._manager.list_trash() == []
            assert len([i for i in (i1, i2) if c.get_item(i) is not None]) == 1
        finally:
            dlg.close()
            qapp.processEvents()
    finally:
        if not w._quitting:
            _close_window(w, qapp)


def test_trash_restore_conflict_and_corrupt_entries(vault):
    c = vault.catalog
    root = vault.root
    mgr = LibraryManager(c, root)
    iid = _mk(c, root, "原始条目", "photo", tags=["原"], file_name="orig.png")
    out = mgr.delete_items([iid])
    tid = out["trashed"][0]
    # 回收站期间出现同名 id：拒绝恢复且不破坏当前条目/回收站条目
    c.create_item("photo", "新同名条目", item_id=iid)
    with pytest.raises(RuntimeError):
        mgr.restore_trash(tid)
    assert c.get_item(iid)["title"] == "新同名条目"
    assert len(mgr.list_trash()) == 1 and mgr.list_trash()[0]["trash_id"] == tid
    c.delete_item(iid)
    assert mgr.restore_trash(tid)["restored"] == iid
    assert c.get_item(iid)["title"] == "原始条目" and set(c.get_item_tags(iid)) == {"原"}
    with pytest.raises(ValueError):
        mgr.restore_trash("not-exists")
    # 损坏的回收站条目被列表忽略，不会让对话框崩溃
    bad_dir = root / ".vault" / "trash" / "broken-entry"
    bad_dir.mkdir(parents=True, exist_ok=True)
    (bad_dir / "entry.json").write_text("{broken", encoding="utf-8")
    assert mgr.list_trash() == []
    with pytest.raises(ValueError):
        mgr.restore_trash("broken-entry")


def test_batch_dialog_apply_accepts_and_tracks_each_control(qapp, vault):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QDialog
    from dslb.ui.batch_edit_dialog import BatchEditDialog

    c = vault.catalog
    i1 = _mk(c, vault.root, "甲", "photo", tags=["标签"], file_name="x1.png")
    i2 = _mk(c, vault.root, "乙", "photo", tags=["标签"], file_name="x2.png")
    c.batch_update_items([i1], rating=2)
    dlg = BatchEditDialog(c, [i1, i2], c.list_categories())
    dlg.show()
    qapp.processEvents()
    try:
        assert not dlg.btn_apply.isEnabled()
        chk = dlg.remove_panel.checks()["标签".casefold()]
        chk.click()
        qapp.processEvents()
        assert chk.isChecked() and dlg.btn_apply.isEnabled()
        assert dlg.affected_count() == 2
        chk.click()
        qapp.processEvents()
        assert not chk.isChecked() and not dlg.btn_apply.isEnabled()
        # 输入自定义标签 + 回车（走 TagEditorWidget 的真实输入路径）
        dlg.added_preview_edit.setText("自定义批标签")
        QTest.keyClick(dlg.added_preview_edit, Qt.Key.Key_Return)
        qapp.processEvents()
        assert dlg.add_tag_editor.tags() == ["自定义批标签"]
        assert "添加标签：自定义批标签" in dlg.preview_label.text()
        # 改评分但不改分类/收藏/移除标签
        dlg.rating_combo.setCurrentIndex(dlg.rating_combo.findData("clear"))
        dlg.category_combo.setCurrentIndex(dlg.category_combo.findData("book"))
        qapp.processEvents()
        assert dlg.affected_count() == 2
        assert "分类：全部改为「书籍」" in dlg.preview_label.text()
        assert "评分：清除评分（改变 1 项）" in dlg.preview_label.text()
        assert dlg.btn_apply.isEnabled()
        dlg.btn_apply.click()
        qapp.processEvents()
        assert dlg.result() == QDialog.DialogCode.Accepted
        plan = dlg.values()
        assert plan == {
            "add_tags": ["自定义批标签"], "remove_tags": [], "category": "book",
            "favorite": None, "rating": None,
        }
    finally:
        dlg.close()
        qapp.processEvents()
