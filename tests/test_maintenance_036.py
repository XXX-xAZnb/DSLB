"""0.36.0：大库维护、自定义分类、导入多选批量分类/标签、图标尺寸。"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QColor, QImage

from dslb.config import AppConfig, clamp_icon_size, load_config, save_config
from dslb.core.drafts import ItemDraft
from dslb.core.kinds import kind_accepts
from dslb.core.library_health import (
    quarantine_orphan_files, repair_bad_covers, scan_library_health,
)
from dslb.ui.import_tag_dialog import ImportTagBatchDialog, apply_import_tag_plan


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _write_image(path: Path, color: str = "red") -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    image = QImage(24, 18, QImage.Format.Format_RGB32)
    image.fill(QColor(color))
    assert image.save(str(path), "JPG")
    return path.read_bytes()


def _add_asset(catalog, item_id: str, rel: str, root: Path, data: bytes, *, kind="image", name=None):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return catalog.add_asset(
        item_id, kind=kind, rel_path=rel, original_name=name or path.name,
        format=path.suffix.lstrip("."), size=len(data),
        sha256=hashlib.sha256(data).hexdigest(),
    )


def _make_drafts(tmp_path: Path, n: int = 3) -> list[ItemDraft]:
    out = []
    for i in range(n):
        p = tmp_path / f"src_{i:02d}.jpg"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"img")
        out.append(ItemDraft(title=f"待导入 {i:02d}", kind="photo", tags=["旧"] if i % 2 == 0 else [], files=[(p, p.name)]))
    return out


def test_catalog_custom_categories_crud_order_and_counts(vault):
    c = vault.catalog
    assert len(c.list_categories()) == 10
    cat = c.create_category("画集", "image")
    key = cat["key"]
    assert key.startswith("custom_") and int(cat["builtin"]) == 0 and cat["label"] == "画集"
    with pytest.raises(ValueError, match="已存在"):
        c.create_category("画集", "image")
    with pytest.raises(ValueError, match="媒体形态"):
        c.create_category("坏分类", "not-a-family")
    iid = c.create_item(key, "自定义画集条目", item_id="cus_036_test")
    assert c.get_item(iid)["kind"] == key
    assert c.counts_by_kind()[key] == 1
    renamed = c.rename_category(key, "插画集")
    assert renamed["label"] == "插画集" and renamed["key"] == key
    with pytest.raises(ValueError, match="还有 1 个条目"):
        c.delete_category(key)
    with pytest.raises(ValueError, match="内置分类不能删除"):
        c.delete_category("anime")
    # 内置可改名但 key 不变
    builtin = c.rename_category("manga", "漫画·绘本")
    assert builtin["key"] == "manga" and builtin["label"] == "漫画·绘本"
    c.rename_category("manga", "漫画")
    c.delete_item(iid)
    c.delete_category(key)
    assert c.get_category(key) is None
    # 顺序重写
    keys = [x["key"] for x in c.list_categories()]
    keys[0], keys[-1] = keys[-1], keys[0]
    reordered = c.reorder_categories(keys)
    assert [x["key"] for x in reordered] == keys
    # 自定义分类按 family 判定媒体形态
    assert kind_accepts("custom_visual", "image", category_family="comic")
    assert not kind_accepts("custom_visual", "video", category_family="comic")
    assert kind_accepts("docs", "other")


def test_import_batch_category_and_tags_plan(tmp_path):
    drafts = _make_drafts(tmp_path, 3)
    # 只改分类、不加标签
    changed = apply_import_tag_plan(drafts, {"indices": [0, 1], "mode": "add", "tags": [], "category": "manga"})
    assert changed == 2
    assert drafts[0].kind == drafts[1].kind == "manga" and drafts[2].kind == "photo"
    assert drafts[0].tags == ["旧"]
    # 分类 + 添加标签
    changed = apply_import_tag_plan(
        drafts, {"indices": [0, 1], "mode": "add", "tags": ["同步", "漫画"], "category": "custom_abc"}
    )
    assert changed == 2
    assert all(d.kind == "custom_abc" and "同步" in d.tags for d in drafts[:2])
    # 无变化不计
    assert apply_import_tag_plan(
        drafts, {"indices": [0], "mode": "add", "tags": ["同步"], "category": "custom_abc"}
    ) == 0
    # 非法/空计划不崩溃
    assert apply_import_tag_plan(drafts, {"indices": [0], "mode": "weird", "tags": []}) == 0


def test_import_batch_dialog_category_preview_and_preselection(qapp, tmp_path, monkeypatch):
    import dslb.ui.import_dialog as imp_mod
    from PySide6.QtWidgets import QDialog
    from dslb.ui.import_dialog import ImportDialog

    drafts = _make_drafts(tmp_path, 3)
    dlg = ImportTagBatchDialog(drafts, ["旧", "同步"])
    dlg.show()
    qapp.processEvents()
    try:
        dlg.set_categories([
            {"key": "photo", "label": "照片"}, {"key": "manga", "label": "漫画"},
            {"key": "custom_abc", "label": "画集"},
        ])
        dlg.set_checked_indices([0, 1])
        assert dlg.scope_label.text() == "已选 2 / 3 项"
        idx = dlg.category_combo.findData("custom_abc")
        assert idx >= 0
        dlg.category_combo.setCurrentIndex(idx)
        qapp.processEvents()
        text = dlg.preview_label.text()
        assert "将 2/2 项的分类设为：画集" in text
        # 仅分类也可应用
        assert dlg.btn_apply.isEnabled()
        plan = dlg.values()
        assert plan["indices"] == [0, 1] and plan["category"] == "custom_abc"
        assert apply_import_tag_plan(drafts, plan) == 2
        # 只加标签、不改分类时保持旧计划结构
        dlg.category_combo.setCurrentIndex(0)
        dlg.set_checked_indices(list(range(3)))
        dlg.tag_input.setText("同步")
        from PySide6.QtTest import QTest

        QTest.keyClick(dlg.tag_input, Qt.Key.Key_Return)
        qapp.processEvents()
        assert dlg.values() == {"indices": [0, 1, 2], "mode": "add", "tags": ["同步"]}
    finally:
        dlg.close()
        qapp.processEvents()

    # ImportDialog 多选两个文件 -> 批量窗口只预选这两个，并把自定义分类传进去
    imp_drafts = _make_drafts(tmp_path / "imp_drafts", 3)
    imp = ImportDialog(imp_drafts, [{"key": "photo", "label": "照片"}, {"key": "custom_abc", "label": "画集"}], ["同步"], None)
    imp.show()
    qapp.processEvents()
    captured = {}

    class FakeBulk:
        def __init__(self, ds, known, parent=None):
            captured["count"] = len(ds)

        def set_categories(self, cats):
            captured["cats"] = [c["key"] for c in cats]

        def set_checked_indices(self, indices):
            captured["checked"] = list(indices)

        def exec(self):
            return QDialog.DialogCode.Accepted

        def values(self):
            return {"indices": list(captured.get("checked") or []), "mode": "add", "tags": [], "category": "custom_abc"}

    monkeypatch.setattr(imp_mod, "ImportTagBatchDialog", FakeBulk)
    try:
        imp.list_widget.clearSelection()
        imp.list_widget.item(0).setSelected(True)
        imp.list_widget.item(2).setSelected(True)
        imp._open_bulk_tags_dialog()
        qapp.processEvents()
        assert captured["checked"] == [0, 2]
        assert "custom_abc" in captured["cats"]
        assert imp._drafts[0].kind == imp._drafts[2].kind == "custom_abc"
        assert imp._drafts[1].kind == "photo"
        assert "分类为「画集」" in imp.bulk_feedback.text()
    finally:
        imp.close()
        qapp.processEvents()


def _populate_health_fixture(catalog, root: Path):
    good_a = b"good-image-a"
    good_b = b"good-image-b"
    # A: 正常源文件 + 坏封面（文件存在但不是图片）
    catalog.create_item("photo", "重复条目", item_id="pho_health_a", creator="测试作者")
    _add_asset(catalog, "pho_health_a", "library/photo/pho_health_a/a.jpg", root, good_a, name="a.jpg")
    bad_thumb = root / ".vault" / "thumbs" / "pho_health_a.jpg"
    bad_thumb.parent.mkdir(parents=True, exist_ok=True)
    bad_thumb.write_bytes(b"not-an-image")
    catalog.set_cover_rel("pho_health_a", ".vault/thumbs/pho_health_a.jpg")
    # B: 同名同作者条目（重复项报告；assets.sha256 唯一，不能用同哈希插入）
    catalog.create_item("photo", "重复条目", item_id="pho_health_b", creator="测试作者")
    _add_asset(catalog, "pho_health_b", "library/photo/pho_health_b/b.jpg", root, good_b, name="b.jpg")
    # C: 文件缺失
    catalog.create_item("photo", "照片 C", item_id="pho_health_c", creator="测试作者")
    catalog.add_asset(
        "pho_health_c", kind="image", rel_path="library/photo/pho_health_c/missing.jpg",
        original_name="missing.jpg", format="jpg", size=123, sha256="f" * 64,
    )
    # 孤儿文件
    orphan = root / "library" / "photo" / "pho_orphan" / "orphan.bin"
    orphan.parent.mkdir(parents=True, exist_ok=True)
    orphan.write_bytes(b"orphan")
    return good_a, orphan


def test_library_health_scan_and_safe_cleanup(qapp, vault):
    c = vault.catalog
    good, orphan = _populate_health_fixture(c, vault.root)
    report = scan_library_health(c, vault.root)
    assert report.scanned_items == 3 and report.scanned_assets == 3
    assert len(report.missing_assets) == 1
    assert report.missing_assets[0]["item_id"] == "pho_health_c"
    assert len(report.orphan_files) == 1 and report.orphan_files[0]["rel_path"].endswith("orphan.bin")
    assert len(report.missing_covers) == 1 and report.missing_covers[0]["item_id"] == "pho_health_a"
    assert len(report.duplicate_groups) == 1 and report.duplicate_groups[0]["count"] == 2
    assert {x["id"] for x in report.duplicate_groups[0]["items"]} == {"pho_health_a", "pho_health_b"}
    # 不带报告调用也安全
    result = quarantine_orphan_files(c, vault.root, report)
    assert len(result["moved"]) == 1 and not orphan.exists()
    qdir = Path(result["quarantine_dir"])
    assert qdir.is_dir() and qdir.is_relative_to(vault.root / ".vault" / "quarantine" / "orphans")
    manifest = json.loads((qdir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["files"][0]["rel_path"].endswith("orphan.bin")
    assert (qdir / manifest["files"][0]["rel_path"]).read_bytes() == b"orphan"
    # 再扫：孤儿消失，其他问题仍在；数据库和源文件未被意外删除
    after = scan_library_health(c, vault.root)
    assert after.orphan_files == []
    assert len(after.missing_assets) == 1 and len(after.missing_covers) == 1
    assert (vault.root / "library/photo/pho_health_a/a.jpg").exists()
    assert (vault.root / "library/photo/pho_health_b/b.jpg").exists()
    # 坏封面只重置状态，不改原文件
    fixed = repair_bad_covers(c, vault.root, after)
    assert fixed == 1 and c.get_item("pho_health_a")["cover_rel"] is None
    assert (vault.root / "library/photo/pho_health_a/a.jpg").exists()


def test_library_health_dialog_buttons(qapp, vault, monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    from dslb.ui.library_health_dialog import LibraryHealthDialog

    c = vault.catalog
    _good, orphan = _populate_health_fixture(c, vault.root)
    dlg = LibraryHealthDialog(c, vault.root)
    dlg.show()
    qapp.processEvents()
    events: list[str] = []
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: events.append(str(a[2])))
    dlg.changed.connect(lambda: events.append("changed"))
    try:
        assert dlg.btn_quarantine.isEnabled() and dlg.btn_repair.isEnabled()
        assert "缺失资产 1" in dlg.summary_label.text()
        dlg._quarantine_orphans()
        qapp.processEvents()
        assert not orphan.exists()
        assert dlg.report.orphan_files == []
        assert not dlg.btn_quarantine.isEnabled()
        dlg._repair_covers()
        qapp.processEvents()
        assert dlg.report.missing_covers == []
        assert c.get_item("pho_health_a")["cover_rel"] is None
        assert any("隔离完成" in e or "已隔离" in e for e in events)
        assert "changed" in events
    finally:
        dlg.close()
        qapp.processEvents()


def test_thumbnail_size_config_slider_and_main_window(qapp, vault, monkeypatch, tmp_path):
    from PySide6.QtWidgets import QDialog
    from dslb.ui.main_window import MainWindow
    from dslb.ui.settings_dialog import SettingsDialog

    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    assert clamp_icon_size("bad") == 176 and clamp_icon_size(10) == 120 and clamp_icon_size(999) == 320
    save_config(AppConfig(icon_size=400, library_sort="title", library_sort_desc=False))
    loaded = load_config()
    assert loaded.icon_size == 320 and loaded.library_sort == "title" and loaded.library_sort_desc is False
    dlg = SettingsDialog(
        vault, AppConfig(vault_root=str(vault.root), default_view="detail", auto_thumbnails=False,
                         library_sort="title", library_sort_desc=False),
        initial_page="general",
    )
    dlg.show()
    qapp.processEvents()
    try:
        dlg.icon_size_slider.setValue(240)
        assert dlg.icon_size_label.text() == "240 px"
        dlg._on_save()
        assert dlg.result() == QDialog.DialogCode.Accepted
        saved = load_config()
        assert saved.icon_size == 240 and saved.library_sort == "title" and saved.library_sort_desc is False
    finally:
        dlg.close()
        qapp.processEvents()
    w = MainWindow(
        vault, config=AppConfig(vault_root=str(vault.root), default_view="icon",
                                auto_thumbnails=False, icon_size=208),
    )
    w.show()
    qapp.processEvents()
    try:
        assert w.list_view.iconSize() == QSize(208, 156)
        assert w.list_view.gridSize() == QSize(248, 236)
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_main_window_large_library_pagination_and_selection(qapp, vault, monkeypatch):
    from dslb.ui import main_window as mw_mod

    monkeypatch.setattr(mw_mod, "LIST_PAGE_SIZE", 3)
    c = vault.catalog
    for i in range(7):
        c.create_item("docs", f"分页条目 {i}", item_id=f"doc_page_{i:02d}")
    w = mw_mod.MainWindow(
        vault, config=AppConfig(vault_root=str(vault.root), default_view="detail", auto_thumbnails=False)
    )
    w.show()
    qapp.processEvents()
    try:
        assert w.model.rowCount() == 3 and len(w._loaded_items) == 3 and w._view_total == 7
        assert "已加载 03 / 共 07 条" in w.list_summary.text()
        w.table.selectRow(0)
        first_selected = w._selected_item_ids()
        first_three = [r["id"] for r in w._loaded_items]
        assert w._load_more_items() == 3
        assert w.model.rowCount() == 6 and len(w._loaded_items) == 6
        assert [w.model.row_at(i)["id"] for i in range(3)] == first_three
        assert w._selected_item_ids() == first_selected
        assert w._load_more_items() == 1
        assert w.model.rowCount() == 7 and len(w._loaded_items) == 7
        assert "当前 07 / 库内 07 条" in w.list_summary.text()
        assert w._load_more_items() == 0
        # 搜索/刷新重新从第一页开始，且总数与列表一致
        w._filter_tags = []
        w.search_box.setText("分页条目 6")
        w._search_timer.stop()
        w.refresh()
        assert w.model.rowCount() == 1 and w._view_total == 1 and len(w._loaded_items) == 1
        assert "当前 01 / 库内 07 条" in w.list_summary.text()
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()


def test_main_window_custom_category_sidebar_and_import_dialog(qapp, vault, monkeypatch):
    from PySide6.QtWidgets import QDialog
    from dslb.ui import main_window as mw_mod
    from dslb.ui.builtin import builtin_mode_for_item
    from dslb.ui.import_dialog import ImportDialog
    from dslb.ui.settings_dialog import SettingsDialog

    c = vault.catalog
    cat = c.create_category("画集", "comic")
    key = cat["key"]
    c.create_item(key, "画集条目", item_id="cus_036_pic")
    for i in range(2):
        p = vault.root / "library" / key / "cus_036_pic" / f"{i}.jpg"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"image")
        c.add_asset("cus_036_pic", kind="image", rel_path=f"library/{key}/cus_036_pic/{i}.jpg",
                    original_name=p.name, format="jpg", size=5, sha256=str(i) * 64)
    w = mw_mod.MainWindow(
        vault, config=AppConfig(vault_root=str(vault.root), default_view="detail", auto_thumbnails=False)
    )
    w.show()
    qapp.processEvents()
    try:
        texts = [w.sidebar.item(r).text() for r in range(w.sidebar.count())]
        assert any("画集" in t for t in texts)
        # 展开资源库并选中自定义分类
        w._toggle_archive_group()
        qapp.processEvents()
        for r in range(1, w.sidebar.count()):
            if w.sidebar.item(r).data(Qt.ItemDataRole.UserRole) == key:
                w.sidebar.setCurrentRow(r)
                break
        qapp.processEvents()
        assert w.model.rowCount() == 1 and w._current_kind() == key
        assert builtin_mode_for_item(c, "cus_036_pic") == "manga"
        # 设置页新增分类后，主窗口重载类别并保留自定义分类
        dlg = SettingsDialog(vault, AppConfig(vault_root=str(vault.root)), initial_page="categories")
        dlg.show()
        qapp.processEvents()
        dlg.new_category_edit.setText("有声书")
        dlg.new_category_family.setCurrentIndex(dlg.new_category_family.findData("audio"))
        dlg._add_category()
        assert dlg.category_list.count() == 12
        new_key = dlg._selected_category_key()
        assert dlg.library_changed
        # 重命名与内置删除保护
        from PySide6.QtWidgets import QInputDialog

        monkeypatch.setattr(QInputDialog, "getText", lambda *a, **k: ("有声读物", True))
        dlg._rename_category()
        assert c.get_category(new_key)["label"] == "有声读物"
        dlg.category_list.setCurrentRow(0)
        dlg._delete_category()
        assert "内置分类不能删除" in dlg.category_feedback.text()
        dlg._on_save()
        dlg.close()
        w._reload_categories()
        w.refresh()
        qapp.processEvents()
        texts2 = [w.sidebar.item(r).text() for r in range(w.sidebar.count())]
        assert any("有声读物" in t for t in texts2)
        # ImportDialog 使用数据库分类（含自定义）
        drafts = _make_drafts(Path(vault.root.parent), 2)
        imp = ImportDialog(drafts, c.list_categories(), [], None)
        try:
            labels = [imp.kind_combo.itemText(i) for i in range(imp.kind_combo.count())]
            assert "画集" in labels and "有声读物" in labels
        finally:
            imp.close()
            qapp.processEvents()
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()
        # 清理临时自定义分类/条目避免影响其它测试不清；vault 为用例独立临时库
