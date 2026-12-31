"""0.57.0 下载订阅交互修复：圆底图标、独立网盘/资源站页面、订阅向导、右键菜单替代 ⋯。"""
from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _make_module(qapp, tmp_path):
    from dslb_downloader.core.paths import AppPaths
    from dslb_downloader.ui.runtime import Runtime
    from dslb.ui.downloader_module import DownloaderModule

    home = tmp_path / "dl"
    runtime = Runtime(paths=AppPaths.from_home(home), start_timer=False)
    page = DownloaderModule(str(tmp_path / "vault.db"), tmp_path / "vault", runtime=runtime, auto_import=False)
    page.resize(1160, 760)
    page.show()
    qapp.processEvents()
    return page, runtime, home


def test_top_icon_buttons_round_backgrounds(qapp, tmp_path):
    page, runtime, home = _make_module(qapp, tmp_path)
    try:
        page.set_mode("queue")
        qapp.processEvents()
        img = page.grab().toImage()
        for btn in (
            page.search_button, page.mode_button, page.netdisk_button, page.resources_button, page.bilibili_button
        ):
            # 顶栏高度在各状态下一致，三枚按钮必须始终是 38×38 正圆
            assert btn.width() == 38 and btn.height() == 38, (btn.objectName(), btn.size())
            pos = btn.mapTo(page, QPoint(0, 0))
            corner = img.pixelColor(pos.x(), pos.y())
            mid_top = img.pixelColor(pos.x() + 19, pos.y() + 3)
            # 圆底：四角不应与中部背景同色（透明/页面底色 vs 按钮底色）
            assert corner != mid_top, (btn.objectName(), corner.getRgb(), mid_top.getRgb())
    finally:
        page.shutdown()
        page.close()
        qapp.processEvents()


def test_subscription_button_opens_wizard_without_checked_bool(qapp, tmp_path, monkeypatch):
    from dslb.ui import downloader_module as dl_mod

    page, runtime, home = _make_module(qapp, tmp_path)
    seen: dict = {}

    class FakeWizard:
        def __init__(self, runtime_, parent=None, *, subscription=None, prefill=None):
            seen["runtime"] = runtime_
            seen["subscription"] = subscription
            self.saved_subscription = None

        def exec(self):
            seen["exec"] = True
            return 0

    monkeypatch.setattr(dl_mod, "SubscriptionWizard", FakeWizard)
    try:
        page.set_mode("queue")
        qapp.processEvents()
        QTest.mouseClick(page.btn_new_subscription, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert seen.get("exec") is True
        assert seen.get("runtime") is runtime
        # 旧 bug：clicked(bool) 把 False 当 subscription 传入，导致向导初始化异常/闪退
        assert seen.get("subscription") is None
    finally:
        page.shutdown()
        page.close()
        qapp.processEvents()


def test_queue_rows_have_right_click_actions_and_no_more_button(qapp, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QFrame, QLabel, QPushButton

    from dslb_downloader.core.models import TaskStatus

    page, runtime, home = _make_module(qapp, tmp_path)
    try:
        db = runtime.db
        completed = db.create_task(
            source_url="https://example.invalid/a.mp4", backend="native", title="刚完成的番",
            media_type="anime", status=TaskStatus.COMPLETED,
        )
        imported = db.create_task(
            source_url="https://example.invalid/b.mp4", backend="native", title="已入库的番",
            media_type="anime", status=TaskStatus.IMPORTED,
        )
        queued = db.create_task(
            source_url="https://example.invalid/c.mp4", backend="native", title="排队中的番",
            media_type="anime", status=TaskStatus.QUEUED,
        )
        db.add_subscription(
            name="右键测试订阅", media_type="anime", source_type="mikan",
            source_url="https://mikanani.me/RSS/Bangumi?bangumiId=1", enabled=True,
        )
        page.set_mode("queue")
        qapp.processEvents()
        assert not page.queue_list_widget.findChildren(QPushButton, "dlRowMore")

        rows = page.queue_list_widget.findChildren(QFrame, "dlRow")
        captured: dict[object, list[tuple[str, object]]] = {}
        monkeypatch.setattr(
            page, "_show_row_context_menu",
            lambda row, pos, actions: captured.__setitem__(row, list(actions)),
        )

        def row_for(title: str):
            for row in rows:
                if any(lbl.text() == title for lbl in row.findChildren(QLabel)):
                    return row
            raise AssertionError(f"row not found: {title}")

        for title in ("刚完成的番", "已入库的番", "排队中的番", "右键测试订阅"):
            row = row_for(title)
            assert row.contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu
            row.customContextMenuRequested.emit(QPoint(2, 2))
        completed_calls = [t for t, _ in captured[row_for("刚完成的番")]]
        imported_calls = [t for t, _ in captured[row_for("已入库的番")]]
        queued_calls = [t for t, _ in captured[row_for("排队中的番")]]
        sub_calls = [t for t, _ in captured[row_for("右键测试订阅")]]
        assert "入库" in completed_calls and "删除记录…" in completed_calls
        assert "删除记录…" in imported_calls
        assert {"开始", "取消任务", "删除记录…"} <= set(queued_calls)
        assert {"检查", "编辑", "停用", "删除"} <= set(sub_calls)

        # 右键删除已完成任务：弹出选项对话框（默认仅删记录）后记录被删除
        from dslb.ui import downloader_module as dl_mod

        dialog_kwargs: dict = {}

        class _FakeDeleteDialog:
            def __init__(self, title, **kwargs):
                dialog_kwargs.update(kwargs)
                self.title = title

            def exec(self):
                return 1

            def selection(self):
                return (False, False)

        monkeypatch.setattr(dl_mod, "DeleteTaskDialog", _FakeDeleteDialog)
        delete_cb = dict(captured[row_for("刚完成的番")])["删除记录…"]
        delete_cb()
        qapp.processEvents()
        assert dialog_kwargs.get("staging_available") is False
        assert dialog_kwargs.get("library_available") is False
        assert db.get_task(completed.id) is None
        assert db.get_task(imported.id) is not None and db.get_task(queued.id) is not None
    finally:
        page.shutdown()
        page.close()
        qapp.processEvents()


def test_netdisk_page_is_embedded_and_emits_resolved_payloads(qapp, tmp_path, monkeypatch):
    page, runtime, home = _make_module(qapp, tmp_path)
    try:
        page._open_netdisk_page()
        qapp.processEvents()
        assert page._mode == "subpage" and page.stack.currentWidget() is page.netdisk_page
        assert page.netdisk_page._embedded is True
        assert not page.netdisk_page.isModal()
        emitted: list[list] = []
        page.netdisk_page.resolved.connect(lambda items: emitted.append(items))
        page.netdisk_page._on_resolved([
            {"provider": "quark", "fid": "1", "title": "网盘文件", "path": "/a", "size": 12, "url": "https://example.invalid/dl"}
        ])
        qapp.processEvents()
        assert len(emitted) == 1 and emitted[0][0]["title"] == "网盘文件"
        notice_text = page.netdisk_page.notice.label.text()
        assert "下载队列" in notice_text or "添加" in notice_text
        starts: list[list] = []
        page.pages["downloads"].start_netdisk_payloads = lambda items: starts.append(list(items))
        page._on_netdisk_payloads(emitted[0])
        assert starts and starts[0][0]["url"] == "https://example.invalid/dl"
    finally:
        page.shutdown()
        page.close()
        qapp.processEvents()
