"""0.32.0：搜索 # 标签、单按钮视图切换、标签整理、导入集中打标签。"""
from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from dslb.config import AppConfig
from dslb.core.drafts import ItemDraft
from dslb.ui.import_tag_dialog import (
    ImportTagBatchDialog, apply_import_tag_plan,
)


def _mk(c, root, title: str, kind: str = "photo", *, tags=None, file_name=None, creator="作者"):
    iid = c.create_item(kind, title, creator=creator, tags=list(tags or []))
    name = file_name or ("main.txt" if kind in ("book", "docs", "novel") else "main.png")
    rel = f"library/{kind}/{iid}/{name}"
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    data = b"dummy-asset"
    p.write_bytes(data)
    c.add_asset(
        iid, kind="document" if name.endswith(".txt") else "image", rel_path=rel,
        original_name=name, format=name.rsplit(".", 1)[-1], size=len(data),
        sha256=hashlib.sha256(f"{iid}:{name}".encode()).hexdigest(),
    )
    return iid


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _new_window(vault, auto=False):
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


# ------------------------------------------------------------ tag management
def test_catalog_rename_merge_delete_and_cleanup_tags(vault):
    c = vault.catalog
    i1 = _mk(c, vault.root, "条目一", tags=["旧名", "保留"])
    i2 = _mk(c, vault.root, "条目二", tags=["旧名", "乙"])
    i3 = _mk(c, vault.root, "条目三", tags=["目标", "乙"])
    i4 = _mk(c, vault.root, "条目四", tags=["临时"])
    c.set_item_tags(i4, [])  # 留下一个 uses=0 的空标签
    assert {t["name"]: t["uses"] for t in c.all_tags()}["临时"] == 0
    # 重命名
    res = c.rename_tag("旧名", "新名")
    assert res == {"from": "旧名", "to": "新名", "affected": 2, "merged": False}
    assert set(c.get_item_tags(i1)) == {"新名", "保留"}
    assert set(c.get_item_tags(i2)) == {"新名", "乙"}
    assert "新名" in c.get_item(i1)["tags"] and "旧名" not in c.get_item(i1)["tags"]
    assert {r["id"] for r in c.list_items(query="新名")} == {i1, i2}
    assert "旧名" not in {t["name"] for t in c.all_tags()}
    # 合并已有标签（大小写不敏感）：旧名/新名 → 目标
    res2 = c.rename_tag("新名", "目标")
    assert res2["merged"] is True and res2["to"] == "目标" and res2["affected"] == 2
    assert set(c.get_item_tags(i1)) == {"目标", "保留"}
    assert set(c.get_item_tags(i2)) == {"目标", "乙"}
    assert set(c.get_item_tags(i3)) == {"目标", "乙"}
    assert "新名" not in {t["name"] for t in c.all_tags()}
    assert {r["id"] for r in c.list_items(query="目标")} == {i1, i2, i3}
    # 删除标签（从所有条目剥离）
    removed = c.delete_tag("保留")
    assert removed == 1 and set(c.get_item_tags(i1)) == {"目标"}
    assert "保留" not in c.get_item(i1)["tags"]
    assert {r["id"] for r in c.list_items(query="保留")} == set()
    assert "保留" not in {t["name"] for t in c.all_tags()}
    # 清理未使用
    assert "临时" in {t["name"] for t in c.all_tags()}
    assert c.remove_unused_tags() == 1
    assert "临时" not in {t["name"] for t in c.all_tags()}
    assert {t["name"] for t in c.all_tags()} == {"目标", "乙"}
    # 原条目其他字段不变
    assert c.get_item(i1)["title"] == "条目一" and c.get_item(i1)["creator"] == "作者"
    for bad in ("", "不存在的标签"):
        with pytest.raises(ValueError):
            c.rename_tag(bad, "x")
    with pytest.raises(ValueError):
        c.rename_tag("目标", "  ")
    with pytest.raises(ValueError):
        c.delete_tag("不存在")


def test_tag_manager_dialog_rename_merge_delete_cleanup(qapp, vault, monkeypatch):
    import dslb.ui.tag_manager_dialog as tm_mod
    from PySide6.QtWidgets import QMessageBox
    from dslb.ui.tag_manager_dialog import TagManagerDialog, TagNameDialog

    c = vault.catalog
    i1 = _mk(c, vault.root, "甲", tags=["旧标签"])
    i2 = _mk(c, vault.root, "乙", tags=["目标标签"])
    i3 = _mk(c, vault.root, "丙", tags=["临时"])
    c.set_item_tags(i3, [])
    dlg = TagManagerDialog(c)
    dlg.show()
    qapp.processEvents()
    try:
        assert dlg.tree.topLevelItemCount() == 3
        assert "共 3 个标签" in dlg.summary_label.text()
        assert "未使用 1 个" in dlg.summary_label.text()
        assert dlg.btn_cleanup.text() == "清理未使用 (1)"
        assert not dlg.btn_rename.isEnabled() and not dlg.btn_delete.isEnabled()
        dlg.search_edit.setText("旧")
        qapp.processEvents()
        rows = {dlg._rows_by_name[k]: k for k in dlg._rows_by_name}
        assert not dlg._rows_by_name["旧标签"].isHidden()
        assert dlg._rows_by_name["目标标签"].isHidden()
        dlg.search_edit.clear()
        assert dlg.select_tag("旧标签") and dlg.btn_rename.isEnabled()
        changed = []
        dlg.changed.connect(lambda: changed.append(1))

        class FakeNameDialog:
            def __init__(self, parent=None, **kwargs):
                self.kwargs = kwargs

            def exec(self):
                return TagNameDialog.DialogCode.Accepted

            def value(self):
                return "目标标签"

        monkeypatch.setattr(tm_mod, "TagNameDialog", FakeNameDialog)
        dlg._rename_selected()
        qapp.processEvents()
        assert changed and dlg.tree.topLevelItemCount() == 2
        assert "合并" in dlg.status_label.text() and "目标标签" in dlg.status_label.text()
        assert set(c.get_item_tags(i1)) == {"目标标签"} and set(c.get_item_tags(i2)) == {"目标标签"}
        assert "旧标签" not in {t["name"] for t in c.all_tags()}

        assert dlg.select_tag("目标标签")
        asked = []
        monkeypatch.setattr(
            QMessageBox, "question",
            lambda *a, **k: asked.append(a) or QMessageBox.StandardButton.Yes,
        )
        dlg._delete_selected()
        qapp.processEvents()
        assert len(changed) == 2 and asked and "目标标签" in str(asked[0])
        assert dlg.tree.topLevelItemCount() == 1
        assert c.get_item_tags(i1) == [] and c.get_item_tags(i2) == []
        assert "已删除标签" in dlg.status_label.text()
        # 只剩一个未使用标签，清理
        assert dlg.btn_cleanup.isEnabled()
        dlg._cleanup_unused()
        qapp.processEvents()
        assert len(changed) == 3 and dlg.tree.topLevelItemCount() == 0
        assert {t["name"] for t in c.all_tags()} == set()
        assert "清理" in dlg.status_label.text()
        # 轻量文本输入对话框行为
        nd = TagNameDialog(dlg, initial=" 原标签 ")
        assert nd.value() == "原标签"
        nd.name_edit.setText("   ")
        nd._on_ok()
        assert nd.result() == 0
        nd.name_edit.setText(" 新名 ")
        nd._on_ok()
        assert nd.result() == TagNameDialog.DialogCode.Accepted and nd.value() == "新名"
    finally:
        dlg.close()
        qapp.processEvents()


def test_filter_popup_manage_opens_manager(qapp, vault, monkeypatch):
    import dslb.ui.main_window as mw_mod

    _mk(vault.catalog, vault.root, "甲", tags=["旧"])
    w = _new_window(vault)
    qapp.processEvents()
    opened = []

    class FakeManager:
        changed = type("S", (), {"connect": lambda self, fn: None})()

        def __init__(self, catalog, parent=None):
            opened.append(catalog)

        def exec(self):
            opened.append("exec")
            return 0

    monkeypatch.setattr(mw_mod, "TagManagerDialog", FakeManager)
    try:
        w.btn_filter.click()
        qapp.processEvents()
        popup = w._filter_popup
        assert popup is not None and popup.isVisible() and popup.btn_manage.isVisible()
        popup.btn_manage.click()
        qapp.processEvents()
        assert len(opened) == 2 and opened[-1] == "exec"
        assert not popup.isVisible()
    finally:
        _close_window(w, qapp)


# ---------------------------------------------------------------- # tag search
def test_search_hash_popup_lists_all_filters_selects_and_preserves_text(qapp, vault):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    c = vault.catalog
    i1 = _mk(c, vault.root, "海边散步", tags=["旅行", "夏天"])
    i2 = _mk(c, vault.root, "山间清晨", tags=["旅行"])
    i3 = _mk(c, vault.root, "夜读笔记", "book", tags=["阅读"])
    i4 = _mk(c, vault.root, "无签歌", "music", tags=[])
    _mk(c, vault.root, "无签图", tags=[])
    # 留下一个未使用标签，验证 # 弹层列“所有已有标签”
    c.set_item_tags(i4, ["废弃标签"])
    c.set_item_tags(i4, [])
    w = _new_window(vault)
    qapp.processEvents()
    try:
        box = w.search_box
        box.setFocus()
        box.setText("#")
        box.setCursorPosition(1)
        qapp.processEvents()
        popup = w._tag_search_popup
        assert popup is not None and popup.isVisible()
        assert set(popup.matches()) == {"旅行", "夏天", "阅读", "废弃标签"}
        assert popup.tree.topLevelItemCount() == 4
        first = popup.tree.topLevelItem(0)
        assert "#  旅行" in first.text(0) and first.text(1) == "2"
        assert w.model.rowCount() == 5  # 活动 # 片段不当作普通搜索词
        # 输入收窄
        box.setText("#旅")
        box.setCursorPosition(2)
        qapp.processEvents()
        assert popup.matches() == ["旅行"]
        assert popup.tree.topLevelItemCount() == 1
        # Enter 选中 → 变筛选 chip，并清除搜索里的 # 片段
        QTest.keyClick(box, Qt.Key.Key_Return)
        qapp.processEvents()
        assert w._filter_tags == ["旅行"] and w._filter_untagged is False
        assert box.text() == "" and not popup.isVisible()
        assert {w.model.row_at(r)["id"] for r in range(w.model.rowCount())} == {i1, i2}
        assert any("标签：旅行" in b.text() for b in w._filter_chips)
        # 保留其它自由搜索词：夜读 #阅 → 选阅读后搜索文本仍为“夜读”，自由词 + 标签同时生效
        w._clear_all_filters()
        qapp.processEvents()
        box.setText("夜读 #阅")
        box.setCursorPosition(len(box.text()))
        qapp.processEvents()
        assert popup.isVisible() and popup.matches() == ["阅读"]
        QTest.keyClick(box, Qt.Key.Key_Return)
        qapp.processEvents()
        assert box.text() == "夜读" and w._search_free_text() == "夜读"
        assert w._filter_tags == ["阅读"]
        assert [w.model.row_at(r)["id"] for r in range(w.model.rowCount())] == [i3]
        # 已存在标签再选一次不重复；刷新后仍只有一个 chip
        box.setText("#阅读")
        box.setCursorPosition(len(box.text()))
        qapp.processEvents()
        QTest.keyClick(box, Qt.Key.Key_Return)
        qapp.processEvents()
        assert w._filter_tags == ["阅读"] and box.text() == ""
        assert sum("标签：阅读" in b.text() for b in w._filter_chips) == 1
    finally:
        _close_window(w, qapp)


def test_search_hash_popup_keyboard_cursor_escape_empty_and_no_tags(qapp, vault):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    c = vault.catalog
    _mk(c, vault.root, "甲", tags=["旅行", "阅读"])
    _mk(c, vault.root, "乙", tags=["旅行"])
    w = _new_window(vault)
    qapp.processEvents()
    try:
        box = w.search_box
        # ASCII 字母数字后的 # 不触发（C# / abc#），中文后允许（照片#旅）
        box.setText("C#")
        box.setCursorPosition(2)
        qapp.processEvents()
        assert hasattr(w, "_tag_search_popup")
        assert w._tag_search_popup is None or not w._tag_search_popup.isVisible()
        box.setText("照片#旅")
        box.setCursorPosition(len(box.text()))
        qapp.processEvents()
        popup = w._tag_search_popup
        assert popup is not None and popup.isVisible() and popup.matches() == ["旅行"]
        # ↓ 切到下一项 / ↑ 切回；Esc 关闭弹层保留文本
        box.setText("#")
        box.setCursorPosition(1)
        qapp.processEvents()
        assert popup.matches() and popup.current_tag() == popup.matches()[0]
        QTest.keyClick(box, Qt.Key.Key_Down)
        assert popup.current_tag() == popup.matches()[1]
        QTest.keyClick(box, Qt.Key.Key_Up)
        assert popup.current_tag() == popup.matches()[0]
        QTest.keyClick(box, Qt.Key.Key_Escape)
        qapp.processEvents()
        assert not popup.isVisible()
        # 光标离开 token（#旅行 后面有空格的文字）→ 弹层关闭
        box.setText("#旅 后面")
        box.setCursorPosition(len(box.text()))
        qapp.processEvents()
        assert not popup.isVisible()
        box.setCursorPosition(2)
        qapp.processEvents()
        assert popup.isVisible() and popup.matches() == ["旅行"]
        # 没有匹配项时提示，不应用
        box.setText("#不存在")
        box.setCursorPosition(len(box.text()))
        qapp.processEvents()
        assert popup.matches() == [] and popup.empty.isVisible()
        assert "没有匹配" in popup.empty.text()
        QTest.keyClick(box, Qt.Key.Key_Return)
        assert w._filter_tags == []
        # 清空搜索关闭弹层
        box.setText("")
        qapp.processEvents()
        assert not popup.isVisible()
    finally:
        _close_window(w, qapp)

    # 空库（无任何标签）输入 # 的提示
    from dslb.core.vault import Vault

    # 复用同一 vault fixture 已含有标签，这里另建空临时库
    import tempfile, shutil
    tmp = Path(tempfile.mkdtemp(prefix="dslb_empty_tags_"))
    v2 = Vault.open(tmp / "vault")
    w2 = _new_window(v2)
    qapp.processEvents()
    try:
        w2.search_box.setText("#")
        w2.search_box.setCursorPosition(1)
        qapp.processEvents()
        p2 = w2._tag_search_popup
        assert p2 is not None and p2.isVisible()
        assert p2.matches() == [] and "还没有标签" in p2.empty.text()
        assert p2.tree.isHidden()
    finally:
        _close_window(w2, qapp)
        v2.close()
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------- view toggle
def test_view_single_toggle_button_cycles_and_shortcuts(qapp, vault):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QPushButton
    from dslb.config import VIEW_MODES

    _mk(vault.catalog, vault.root, "视图测试")
    w = _new_window(vault)
    qapp.processEvents()
    try:
        btn = w.btn_view_mode
        assert btn.objectName() == "viewModeButton"
        assert not hasattr(w, "_view_buttons") and not hasattr(w, "_segmented_control")
        assert not w.findChildren(QPushButton, "viewSwitch")
        assert w._view_mode == "detail" and btn.text() == ""
        assert "当前：详细视图" in btn.toolTip()
        assert not btn.icon().isNull()
        assert "点击切换到：图标" in btn.toolTip()
        # 0.32.1 起主库仅详细/图标两态：detail → icon → detail → icon
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert w._view_mode == "icon" and btn.text() == ""
        assert "当前：图标视图" in btn.toolTip()
        assert w.list_view.isVisible() and not w.table.isVisible()
        assert "点击切换到：详细" in btn.toolTip() and "Ctrl+2" not in btn.toolTip()
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert w._view_mode == "detail" and btn.text() == ""
        assert w.table.isVisible() and not w.list_view.isVisible()
        QTest.mouseClick(btn, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert w._view_mode == "icon" and btn.text() == ""
        # 主库不再有列表视图/模型富文本；快捷键动作仅图标/详细，按钮文案同步
        assert set(w._view_actions) == {"icon", "detail"}
        assert not any(a.text() == "列表视图" for a in w._view_actions.values())
        assert "list" not in VIEW_MODES
        assert not hasattr(w.list_model, "set_rich")
        assert w._view_actions["icon"].shortcut().toString() == "Ctrl+1"
        assert w._view_actions["detail"].shortcut().toString() == "Ctrl+3"
        w._view_actions["detail"].trigger()
        qapp.processEvents()
        assert w._view_mode == "detail" and btn.text() == ""
    finally:
        _close_window(w, qapp)


# -------------------------------------------------------------- import tags
def _make_drafts(tmp_path: Path, n: int = 12) -> list[ItemDraft]:
    drafts = []
    for i in range(n):
        p = tmp_path / f"src_{i:02d}.jpg"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"img")
        tags = ["旧"] if i % 2 == 0 else ["保留"]
        drafts.append(ItemDraft(title=f"待导入 {i:02d}", kind="photo", tags=list(tags), files=[(p, p.name)]))
    return drafts


def test_import_bulk_tag_dialog_12_drafts_add_and_selection(qapp, tmp_path):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QComboBox

    drafts = _make_drafts(tmp_path, 12)
    dlg = ImportTagBatchDialog(drafts, ["旧", "保留", "批量", "甲", "乙"])
    dlg.show()
    qapp.processEvents()
    try:
        assert dlg.objectName() == "importTagBatchDialog"
        assert dlg.list_widget.count() == 12
        checks = [dlg.list_widget.item(i).checkState() for i in range(12)]
        assert all(c == Qt.CheckState.Checked for c in checks)
        assert dlg.scope_label.text() == "已选 12 / 12 项"
        assert "请添加标签" in dlg.preview_label.text() and not dlg.btn_apply.isEnabled()
        # 通过输入框添加两个标签（真实回车提交路径）
        dlg.tag_input.setText("批量,甲")
        QTest.keyClick(dlg.tag_input, Qt.Key.Key_Return)
        qapp.processEvents()
        assert dlg.tag_editor.tags() == ["批量", "甲"]
        assert dlg.affected_count() == 12 and dlg.btn_apply.isEnabled()
        text = dlg.preview_label.text()
        assert "向 12/12 项添加：批量、甲" in text
        assert "新增 24 条关联" in text
        plan = dlg.values()
        assert plan == {"indices": list(range(12)), "mode": "add", "tags": ["批量", "甲"]}
        assert dlg.btn_apply.text() == "应用标签到 12 项"
        # 取消第 0 项：选择计数、关联数、values 同步
        dlg.list_widget.item(0).setCheckState(Qt.CheckState.Unchecked)
        qapp.processEvents()
        assert dlg.scope_label.text() == "已选 11 / 12 项"
        assert dlg.affected_count() == 11
        assert dlg.values()["indices"] == list(range(1, 12))
        # 全选 / 全不选（按钮路径）
        dlg.btn_uncheck_all.click()
        qapp.processEvents()
        assert dlg.scope_label.text() == "已选 0 / 12 项" and not dlg.btn_apply.isEnabled()
        assert "请选择条目" in dlg.preview_label.text()
        dlg.btn_check_all.click()
        qapp.processEvents()
        assert dlg.scope_label.text() == "已选 12 / 12 项"
        # 列表内筛选条目不改变勾选集合
        dlg.filter_edit.setText("待导入 03")
        qapp.processEvents()
        visible = [i for i in range(12) if not dlg.list_widget.item(i).isHidden()]
        assert visible == [3]
        dlg.filter_edit.clear()
        assert all(not dlg.list_widget.item(i).isHidden() for i in range(12))
        # 替换模式预览（选择要替换成的新标签）
        dlg.mode_combo.setCurrentIndex(dlg.mode_combo.findData("replace"))
        qapp.processEvents()
        assert "替换 12/12 项的标签" in dlg.preview_label.text()
        # 移除模式
        dlg.mode_combo.setCurrentIndex(dlg.mode_combo.findData("remove"))
        dlg.tag_input.setText("旧")
        QTest.keyClick(dlg.tag_input, Qt.Key.Key_Return)
        qapp.processEvents()
        plan = dlg.values()
        assert plan["mode"] == "remove" and plan["tags"] == ["批量", "甲", "旧"]
        # 移除预览只计含这些标签的条目（含“旧”的 6 项；批量/甲 尚未出现）
        assert dlg.affected_count() == 6
        # 应用到草稿
        dlg.mode_combo.setCurrentIndex(dlg.mode_combo.findData("add"))
        dlg.tag_editor.set_tags(["批量"])
        dlg._update_preview()
        plan_add = dlg.values()
        changed = apply_import_tag_plan(drafts, plan_add)
        assert changed == 12
        assert all("批量" in d.tags for d in drafts)
        assert all(("旧" in d.tags) == (i % 2 == 0) for i, d in enumerate(drafts))
        assert all("保留" in d.tags for i, d in enumerate(drafts) if i % 2 == 1)
    finally:
        dlg.close()
        qapp.processEvents()


def test_apply_import_tag_plan_modes_subset_and_invalid(tmp_path):
    drafts = _make_drafts(tmp_path, 12)
    # replace 只改勾选的两项
    changed = apply_import_tag_plan(drafts, {"indices": [0, 1], "mode": "replace", "tags": ["统一", "甲"]})
    assert changed == 2
    assert drafts[0].tags == ["统一", "甲"] and drafts[1].tags == ["统一", "甲"]
    assert drafts[2].tags == ["旧"] and drafts[3].tags == ["保留"]
    # remove 只剔除含有该标签的已选条目，保留其它标签
    changed = apply_import_tag_plan(drafts, {"indices": [0, 2, 4, 11], "mode": "remove", "tags": ["统一", "旧"]})
    assert changed == 3  # 0 含统一、2/4 含旧；11 不含
    assert drafts[0].tags == ["甲"] and drafts[2].tags == [] and drafts[4].tags == []
    assert drafts[1].tags == ["统一", "甲"] and drafts[3].tags == ["保留"]
    # add 保留各自原有标签并去重大小写
    changed = apply_import_tag_plan(drafts, {"indices": [2, 3, 11], "mode": "add", "tags": ["甲", "批量", "批量"]})
    assert changed == 3
    assert drafts[2].tags == ["甲", "批量"] and drafts[3].tags == ["保留", "甲", "批量"]
    assert drafts[11].tags == ["保留", "甲", "批量"]
    # 无变化/非法输入不崩溃且不计数
    assert apply_import_tag_plan(drafts, {"indices": [11], "mode": "add", "tags": ["甲"]}) == 0
    assert apply_import_tag_plan(drafts, {"indices": [0], "mode": "replace", "tags": []}) == 0
    assert apply_import_tag_plan(drafts, {"indices": [999, -1, "x"], "mode": "add", "tags": ["甲"]}) == 0
    assert apply_import_tag_plan(drafts, {"indices": [11], "mode": "weird", "tags": ["甲"]}) == 0
    assert apply_import_tag_plan(drafts, {"indices": [11], "mode": "add", "tags": []}) == 0


def test_import_dialog_bulk_button_wires_and_refreshes_current_draft(qapp, vault, tmp_path, monkeypatch):
    import dslb.ui.import_dialog as imp_mod
    from PySide6.QtWidgets import QDialog
    from dslb.ui.import_dialog import ImportDialog

    drafts = _make_drafts(tmp_path, 12)
    imp = ImportDialog(drafts, vault.catalog.list_categories(), ["旧", "保留", "批量"], None)
    imp.show()
    qapp.processEvents()
    captured = {}

    class FakeBulk:
        def __init__(self, ds, known, parent=None):
            captured["count"] = len(ds)
            captured["known"] = list(known)

        def exec(self):
            return QDialog.DialogCode.Accepted

        def values(self):
            return {"indices": list(range(12)), "mode": "add", "tags": ["批量", "批二"]}

    monkeypatch.setattr(imp_mod, "ImportTagBatchDialog", FakeBulk)
    try:
        assert imp.btn_bulk_tags.isVisible() and imp.btn_bulk_tags.isEnabled()
        assert ">10" not in imp.btn_bulk_tags.text()
        imp._open_bulk_tags_dialog()
        qapp.processEvents()
        assert captured["count"] == 12
        out = imp.selected_drafts()
        assert len(out) == 12
        assert all({"批量", "批二"}.issubset(set(d.tags)) for d in out)
        assert all(("旧" in d.tags) == (i % 2 == 0) for i, d in enumerate(out))
        assert imp.bulk_feedback.isVisible() and "12 个草稿" in imp.bulk_feedback.text()
        assert "标签：旧、批量、批二" in imp.list_widget.item(0).toolTip() or "标签：批量、批二、旧" in imp.list_widget.item(0).toolTip()
        # 当前右栏标签编辑器同步（批量/批二作为额外 chip 可见）
        assert imp._extra_wrap.isVisible()
        assert imp._item_tooltip(imp._drafts[0]).find("批量") >= 0
        # 第二次：移除模式只改子集
        class FakeRemove(FakeBulk):
            def values(self):
                return {"indices": [0, 1], "mode": "remove", "tags": ["批量"]}

        monkeypatch.setattr(imp_mod, "ImportTagBatchDialog", FakeRemove)
        imp._open_bulk_tags_dialog()
        qapp.processEvents()
        out2 = imp.selected_drafts()
        assert "批量" not in out2[0].tags and "批量" not in out2[1].tags
        assert "批量" in out2[2].tags and "批量" in out2[11].tags
        assert "批二" in out2[0].tags
    finally:
        imp.close()
        qapp.processEvents()
