"""0.51.0 交互定稿 A：窄左轨、内嵌工作区、下载区搜索⇄队列一键切换、右下角 Toast。"""
from __future__ import annotations

import time
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _make_window(tmp_path: Path, vault, monkeypatch):
    from dslb.config import AppConfig
    from dslb.ui import main_window as mw

    home = tmp_path / "dl-home"
    (home / "staging").mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("DSLB_DOWNLOADER_HOME", str(home))
    cfg = AppConfig(
        vault_root=str(vault.root),
        show_sidebar=True,
        auto_thumbnails=False,
        close_to_tray=False,
    )
    win = mw.MainWindow(vault, config=cfg)
    win.show()
    return win, home


def _wait(qapp, cond, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if cond():
            return True
        qapp.processEvents()
        time.sleep(0.02)
    return bool(cond())


def test_narrow_rail_collapse_and_workspace_switching(tmp_path, vault, qapp, monkeypatch):
    from dslb.ui.downloader_module import DownloaderModule
    from dslb.ui.metadata_scrape_dialog import MetadataScrapeDialog
    from dslb.ui.settings_dialog import SettingsDialog

    win, home = _make_window(tmp_path, vault, monkeypatch)
    qapp.processEvents()
    try:
        assert win.sidebar_panel.isVisible()
        assert win.sidebar_panel.width() == 176
        assert win._rail_is_expanded() is True
        for key in ("下载与订阅", "元数据与工具", "设置中心", "库与备份", "回收站", "帮助与关于"):
            assert key in win._rail_buttons
        # 低频入口藏进「更多」，不占左轨
        assert win._rail_buttons["回收站"].isHidden()
        assert win._rail_buttons["库与备份"].isHidden()

        # 0.51.1：取消左轨缩小功能，左轨固定 176px；收起按钮隐藏，旧入口/旧配置也不会缩小
        assert win.btn_rail_toggle.isHidden()
        assert not win._sidebar_action.isEnabled() and win._sidebar_action.isChecked()
        win._sidebar_action.trigger()
        qapp.processEvents()
        assert win.sidebar_panel.width() == 176 and win._rail_is_expanded() is True
        win.config.show_sidebar = False
        win._set_rail_expanded(False, persist=False)
        qapp.processEvents()
        assert win.btn_rail_toggle.isHidden()
        assert win.sidebar_panel.isVisible() and win.sidebar_panel.width() == 176
        assert win._rail_is_expanded() is True and win.config.show_sidebar is True

        # 点左轨「下载与订阅」→ 主窗口内容区切到下载工作区，无内层侧栏/品牌头
        win._rail_buttons["下载与订阅"].click()
        qapp.processEvents()
        page = win._downloader_page
        assert isinstance(page, DownloaderModule)
        assert win._current_workspace == "downloader" and win._downloader_visible is True
        assert win._workspace_stack.currentWidget() is page
        assert not hasattr(page, "nav_buttons")
        assert page.findChild(type(page), "Sidebar") is None
        assert page.search_edit.isVisible() and page.mode_button.isVisible() and page.search_button.isVisible()
        assert page.queue_title.isHidden() and page.category_bar.isVisible()
        assert win._rail_buttons["下载与订阅"].isChecked()
        assert not win.body.isVisible() and not win._command_bar.isVisible()

        # 独立导航：下载任务按钮只进队列，搜索按钮单独返回搜索
        page.search_edit.setText("葬送的芙莉莲")
        page.mode_button.click()
        qapp.processEvents()
        assert page._mode == "queue"
        assert not page.search_edit.isVisible() and page.queue_title.isVisible()
        assert page.mode_button.property("mode") == "queue"
        assert win._downloader_visible is True
        page.mode_button.click()
        qapp.processEvents()
        assert page._mode == "queue"
        page.search_button.click()
        qapp.processEvents()
        assert page._mode == "search" and page.search_edit.isVisible()
        assert page.search_edit.text() == "葬送的芙莉莲"
        assert page.mode_button.property("mode") == "search"
        assert str(page.search_button.property("active")).lower() == "true"
        assert win._rail_buttons["下载与订阅"].isChecked()

        # 元数据 / 设置都在内容区，不是独立窗口
        win._rail_buttons["元数据与工具"].click()
        qapp.processEvents()
        meta = win._metadata_page
        assert isinstance(meta, MetadataScrapeDialog)
        assert win._current_workspace == "metadata"
        assert win._workspace_stack.currentWidget() is meta
        assert not meta.isWindow() and meta.btn_close.isHidden()
        assert win._rail_buttons["元数据与工具"].isChecked()
        win._rail_buttons["设置中心"].click()
        qapp.processEvents()
        settings = win._settings_page
        assert isinstance(settings, SettingsDialog)
        assert win._current_workspace == "settings"
        assert win._workspace_stack.currentWidget() is settings
        assert not settings.isWindow()
        # 内嵌设置：无保存/取消双按钮，单值项即时保存
        assert settings.btn_save is None and settings.btn_cancel is None
        idx = settings.theme_combo.findData("dark")
        settings.theme_combo.setCurrentIndex(idx)
        qapp.processEvents()
        assert win.config.theme == "dark"
        assert qapp.property("dslb_theme") == "dark"
        # 回资料库：恢复左轨高亮清除与内容区
        win.sidebar.setCurrentRow(0)
        qapp.processEvents()
        assert win._current_workspace == "library"
        assert win._workspace_stack.currentWidget() is win._library_page
        assert win._command_bar.isVisible() and win.body.isVisible()
        assert not win._rail_buttons["设置中心"].isChecked()
    finally:
        win._quitting = True
        win.close()
        qapp.processEvents()


def test_downloader_search_queue_content_and_single_toast(tmp_path, vault, qapp, monkeypatch):
    win, home = _make_window(tmp_path, vault, monkeypatch)
    qapp.processEvents()
    try:
        win._rail_buttons["下载与订阅"].click()
        qapp.processEvents()
        page = win._downloader_page
        page.mode_button.click()
        qapp.processEvents()
        # 队列态是同页极简列表：空态只显示一句提示，不再嵌入旧三张大卡片页
        assert page.queue_view.isVisible()
        assert page.queue_list_widget.isVisible()
        assert not hasattr(page, "downloads_content")
        from PySide6.QtWidgets import QLabel
        assert any(lbl.text() == "还没有任务或订阅" for lbl in page.queue_list_widget.findChildren(QLabel))
        # 有任务时使用极简行：标题 + 状态 + 一个上下文动作（开始）+ ⋯
        from dslb_downloader.core.models import TaskStatus
        from PySide6.QtWidgets import QPushButton
        page.runtime.db.create_task(
            source_url="https://example.invalid/queue.mkv",
            backend="native",
            title="队列极简行",
            media_type="anime",
            tags=[],
            status=TaskStatus.QUEUED,
        )
        page._refresh_queue()
        qapp.processEvents()
        texts = [lbl.text() for lbl in page.queue_list_widget.findChildren(QLabel)]
        assert "下载" in texts and "队列极简行" in texts
        actions = [b for b in page.queue_list_widget.findChildren(QPushButton) if b.objectName() == "dlRowAction"]
        assert [b.text() for b in actions] == ["开始"]
        # 0.57：行尾 ⋯ 移除，次要动作全部走右键菜单
        assert not any(b.objectName() == "dlRowMore" for b in page.queue_list_widget.findChildren(QPushButton))
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QFrame

        row = page.queue_list_widget.findChild(QFrame, "dlRow")
        assert row is not None and row.contextMenuPolicy() == Qt.ContextMenuPolicy.CustomContextMenu
        # 不再保留 Downloader 自己的页面导航按钮
        assert not hasattr(page, "nav_group")

        # 右下角 Toast：位置靠右下，小宽度；自动滑走
        win._show_toast("已加入下载队列", duration=80)
        qapp.processEvents()
        toast = getattr(win, "_toast", None)
        assert toast is not None and toast.isVisible()
        assert toast.label.text() == "已加入下载队列"
        assert toast.width() <= 340
        assert toast.x() > win.width() * 0.55
        assert toast.y() > win.height() * 0.5
        assert _wait(qapp, lambda: getattr(win, "_toast", None) is None, timeout=2.5)
    finally:
        win._quitting = True
        win.close()
        qapp.processEvents()


def test_download_search_runs_once_and_category_change_auto_researches(tmp_path, vault, qapp, monkeypatch):
    win, home = _make_window(tmp_path, vault, monkeypatch)
    qapp.processEvents()
    try:
        win._rail_buttons["下载与订阅"].click()
        qapp.processEvents()
        page = win._downloader_page
        calls: list[str] = []
        monkeypatch.setattr(page.search_dialog, "_start_search", lambda: calls.append(page.search_dialog.keyword_edit.text()))
        assert page.search_dialog.isHidden() and not page.search_hint.isVisible()
        page.search_edit.setText("三体")
        page.search_edit.returnPressed.emit()
        qapp.processEvents()
        assert calls == ["三体"]
        assert not page.search_hint.isVisible() and page.search_dialog.isVisible()
        assert not page.search_dialog.deck.isHidden()
        # 切换分类且已有词：自动用同词重搜一次，不重复触发
        page.category_buttons["books"].click()
        qapp.processEvents()
        assert page.search_dialog.category == "books"
        assert calls == ["三体", "三体"]
        # 切到队列态再回来：搜索词、模式、图标保持
        page.mode_button.click()
        qapp.processEvents()
        assert page.more_button.isHidden()
        assert page.netdisk_button.isVisible() and page.resources_button.isVisible()
        assert page.btn_new_subscription.isVisible() and page.btn_manual_download.isVisible()
        page.search_button.click()
        qapp.processEvents()
        assert page.mode_button.property("mode") == "search"
        assert page.search_edit.text() == "三体" and page.search_dialog.isVisible()
        assert page.more_button.isHidden()
    finally:
        win._quitting = True
        win.close()
        qapp.processEvents()
