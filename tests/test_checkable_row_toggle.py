"""0.69.14：可勾选列表支持双击整行切换勾选（网盘分享 / 批量标签）。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from PySide6.QtCore import Qt


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


class _FakeRuntime:
    def netdisk_account_status(self):
        return {
            "quark": {"label": "夸克网盘", "logged_in": True},
            "baidu": {"label": "百度网盘", "logged_in": False},
        }


def test_netdisk_share_row_double_click_toggles_selection(qapp):
    from dslb_downloader.ui.dialogs.netdisk_dialog import NetdiskDialog

    dlg = NetdiskDialog(_FakeRuntime(), embedded=True)
    try:
        dlg._on_share_opened({
            "share_id": "share-1",
            "title": "演示分享",
            "files": [
                {"name": "a.mkv", "size": 100, "path": "/a.mkv", "fid": "f1"},
                {"name": "b.txt", "size": 2, "path": "/b.txt", "fid": "f2"},
            ],
        })
        tree = dlg.file_tree
        item = tree.topLevelItem(0)
        assert item.checkState(0) == Qt.CheckState.Unchecked
        assert not dlg.download_button.isEnabled()

        tree.itemDoubleClicked.emit(item, 0)
        assert item.checkState(0) == Qt.CheckState.Checked
        assert dlg._selected_fids() == ["f1"]
        assert dlg.selection_label.text() == "已选 1 项"
        assert dlg.download_button.isEnabled()

        tree.itemDoubleClicked.emit(item, 2)  # 双击大小/位置列同样切换
        assert item.checkState(0) == Qt.CheckState.Unchecked
        assert dlg._selected_fids() == []
        assert dlg.selection_label.text() == "已选 0 项"
        assert not dlg.download_button.isEnabled()
    finally:
        dlg.close()


def test_import_tag_dialog_row_double_click_toggles_scope(qapp):
    from dslb.ui.import_tag_dialog import ImportTagBatchDialog

    drafts = [
        SimpleNamespace(kind="anime", title="作品A", tags=[], files=[]),
        SimpleNamespace(kind="movie", title="作品B", tags=[], files=[]),
    ]
    dlg = ImportTagBatchDialog(drafts, known_tags=[])
    try:
        lst = dlg.list_widget
        item = lst.item(0)
        assert item.checkState() == Qt.CheckState.Checked
        assert dlg._selected_indexes() == [0, 1]

        lst.itemDoubleClicked.emit(item)
        assert item.checkState() == Qt.CheckState.Unchecked
        assert dlg._selected_indexes() == [1]
        assert "已选 1 / 2" in dlg.scope_label.text()

        lst.itemDoubleClicked.emit(item)
        assert item.checkState() == Qt.CheckState.Checked
        assert dlg._selected_indexes() == [0, 1]
        assert "已选 2 / 2" in dlg.scope_label.text()
    finally:
        dlg.close()
