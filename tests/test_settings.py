import json
import sqlite3
from pathlib import Path

import pytest
from PIL import Image


def _png(path: Path, color=(40, 120, 200)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (200, 140), color).save(path)
    return path


def _import_photo(catalog, root, title="照片条目", tags=None):
    from dslb.core.drafts import ItemDraft
    from dslb.core.importer import ImportService

    # 每次使用独立颜色避免内容哈希重复
    color = (len(catalog.list_items()) * 17 + 5, 80, 160)
    p = _png(Path(root).parent / f"src_{color[0]}.png", color)
    draft = ItemDraft(title=title, kind="photo", tags=list(tags or []), files=[(p, p.name)])
    rep = ImportService(catalog, root).import_drafts([draft])
    assert not rep.errors
    return rep.item_ids[0]


# ------------------------------------------------------------------ 配置读写
def test_config_defaults_roundtrip_and_legacy(monkeypatch, tmp_path):
    from dslb.config import AppConfig, config_file, load_config, save_config

    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    cfg = load_config()
    assert cfg.default_view == "detail"
    assert cfg.show_sidebar is True
    assert cfg.close_to_tray is True
    assert cfg.auto_thumbnails is True

    wanted = AppConfig(
        vault_root=str(tmp_path / "vault"),
        default_view="icon",
        show_sidebar=False,
        close_to_tray=False,
        auto_thumbnails=False,
    )
    save_config(wanted)
    assert json.loads(config_file().read_text(encoding="utf-8"))["default_view"] == "icon"
    assert load_config() == wanted

    # 旧版配置只有 vault_root：新字段取默认
    config_file().write_text(json.dumps({"vault_root": "X:/old"}), encoding="utf-8")
    legacy = load_config()
    assert legacy.vault_root == "X:/old"
    assert legacy.default_view == "detail" and legacy.show_sidebar is True
    assert legacy.close_to_tray is True and legacy.auto_thumbnails is True

    # 非法值回退
    config_file().write_text(
        json.dumps(
            {
                "vault_root": "X:/bad",
                "default_view": "grid",
                "show_sidebar": "no",
                "close_to_tray": 0,
                "auto_thumbnails": [],
            }
        ),
        encoding="utf-8",
    )
    bad = load_config()
    assert bad.vault_root == "X:/bad" and bad.default_view == "detail"
    assert bad.show_sidebar is True and bad.close_to_tray is True and bad.auto_thumbnails is True

    # 损坏 JSON 不抛异常
    config_file().write_text("{bad json", encoding="utf-8")
    assert load_config() == AppConfig()


# ------------------------------------------------------------------- 维护功能
def test_backup_clear_cache_and_rebuild_index(vault, tmp_path):
    c = vault.catalog
    iid = _import_photo(c, vault.root, "维护照片", ["测试"])
    thumbs = ThumbnailService = __import__("dslb.core.thumbnails", fromlist=["ThumbnailService"]).ThumbnailService(c, vault.root)
    rel = thumbs.ensure_thumbnail(iid)
    assert rel and (vault.root / rel).exists()
    thumb_path = vault.root / rel

    # 在线备份可读、不覆盖旧备份
    b1 = vault.backup_catalog("manual")
    assert b1.exists() and b1.parent == vault.layout.backups_dir
    conn = sqlite3.connect(b1)
    try:
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
        assert conn.execute("SELECT title FROM items").fetchone()[0] == "维护照片"
    finally:
        conn.close()
    b2 = vault.backup_catalog("manual")
    assert b2 != b1 and b2.exists()

    # 清理缩略图缓存会删文件并重置 cover_rel，之后可重生成
    removed = thumbs.clear_cache()
    assert removed >= 1 and not thumb_path.exists()
    assert c.get_item(iid)["cover_rel"] is None
    assert thumbs.ensure_thumbnail(iid) == rel and thumb_path.exists()

    # 搜索索引损坏后可重建
    with c.conn:
        c.conn.execute("DELETE FROM fts_items")
    assert c.list_items(query="维护照片") == []
    count = c.rebuild_search_index()
    assert count == 1
    assert [r["id"] for r in c.list_items(query="维护照片")] == [iid]


# ---------------------------------------------------------------- 设置弹窗
@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_settings_dialog_functional_and_planned_pages(qapp, vault, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from dslb.config import AppConfig, load_config
    from dslb.ui.settings_dialog import PAGES, SettingsDialog

    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    # 0.32.1：旧配置 default_view="list" 不再有效，自动回退详细视图
    legacy_cfg = tmp_path / "home" / "config.json"
    legacy_cfg.parent.mkdir(parents=True, exist_ok=True)
    legacy_cfg.write_text(json.dumps({"default_view": "list", "vault_root": str(vault.root)}), encoding="utf-8")
    assert load_config().default_view == "detail"
    c = vault.catalog
    iid = _import_photo(c, vault.root, "设置测试照片", ["标签"])
    cfg = AppConfig(vault_root=str(vault.root), default_view="detail")
    dlg = SettingsDialog(vault, cfg, initial_page="storage")
    try:
        assert dlg.objectName() == "settingsDialog"
        assert dlg.nav.count() == len(PAGES) == 8
        assert ("downloader", "下载与订阅") in PAGES
        assert ("resource_sites", "资源与账号") in PAGES
        assert dlg.current_page_key() == "storage"
        assert dlg.vault_path_label.text() == str(vault.root)
        assert "1 个条目" in dlg.stats_label.text()
        assert dlg.default_view_combo.currentData() == "detail"
        assert dlg.auto_thumbnails_check.isChecked()

        dlg.set_page("categories")
        assert dlg.category_list.count() == 10
        dlg.set_page("playback")
        assert dlg.current_page_key() == "playback"
        assert not dlg.playback_video_combo.isEnabled()
        assert not dlg.playback_audio_combo.isEnabled()
        assert dlg.manga_mode_combo.count() == 4 and not dlg.manga_mode_combo.isEnabled()
        assert not dlg.pdf_engine_combo.isEnabled() and not dlg.epub_engine_combo.isEnabled()
        assert dlg.resume_check.isChecked() and not dlg.resume_check.isEnabled()
        dlg.set_page("downloader")
        assert dlg.current_page_key() == "downloader"
        assert hasattr(dlg, "downloader_settings_page")
        dlg.set_page("resource_sites")
        assert dlg.current_page_key() == "resource_sites"
        assert hasattr(dlg, "resource_sites_page")
        dlg.set_page("about")
        dlg.set_page("unknown-key")
        assert dlg.current_page_key() == "general"

        # 修改并保存
        dlg.default_view_combo.setCurrentIndex(dlg.default_view_combo.findData("icon"))
        dlg.show_sidebar_check.setChecked(False)
        assert dlg.show_sidebar_check.isHidden()  # 0.51.1：左轨缩小功能取消
        dlg.close_to_tray_check.setChecked(False)
        dlg.auto_thumbnails_check.setChecked(False)
        dlg._on_save()
        assert dlg.result() == dlg.DialogCode.Accepted
        saved = load_config()
        assert saved.vault_root == str(vault.root)
        assert saved.default_view == "icon" and saved.show_sidebar is True
        assert saved.close_to_tray is False and saved.auto_thumbnails is False
        assert dlg.config() == saved

        # 维护按钮（实际执行）
        msgs = []
        monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: msgs.append(a))
        before = set(vault.layout.backups_dir.glob("catalog-*.db"))
        dlg._on_backup()
        after = set(vault.layout.backups_dir.glob("catalog-*.db"))
        assert len(after) == len(before) + 1
        dlg._on_clear_thumbs()
        dlg._on_rebuild_index()
        assert len(msgs) == 3
    finally:
        dlg.close()


def test_settings_dialog_storage_actions_and_about(qapp, vault, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QMessageBox

    from dslb.config import AppConfig
    from dslb.ui.settings_dialog import SettingsDialog

    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    _import_photo(vault.catalog, vault.root)
    dlg = SettingsDialog(vault, AppConfig(vault_root=str(vault.root)), initial_page="storage")
    msgs = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: msgs.append(a))
    try:
        dlg._on_backup()
        assert msgs and "备份完成" in str(msgs[-1])
        dlg._on_clear_thumbs()
        assert "缓存已清理" in str(msgs[-1])
        dlg._on_rebuild_index()
        assert "索引已重建" in str(msgs[-1])
        # 取消不写配置
        dlg.close()
    finally:
        dlg.close()


# ---------------------------------------------------------------- 主窗口与菜单
def test_main_window_menu_settings_and_config_effects(qapp, vault, tmp_path, monkeypatch):
    from PySide6.QtWidgets import QDialog, QMessageBox

    from dslb.config import AppConfig, load_config
    from dslb.ui import main_window as mw_mod
    from dslb.ui.main_window import MainWindow

    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    c = vault.catalog
    iid = _import_photo(c, vault.root, "菜单测试照片", ["测试"])
    cfg = AppConfig(
        vault_root=str(vault.root),
        default_view="icon",
        show_sidebar=True,
        close_to_tray=True,
        auto_thumbnails=False,
    )
    w = MainWindow(vault, config=cfg)
    w.show()
    qapp.processEvents()
    try:
        # 顶部不再有可见菜单栏；命令收进左侧轨道与窗口级快捷键
        assert not w.menuBar().isVisible()
        for key in ("下载与订阅", "元数据与工具", "设置中心", "库与备份", "帮助与关于"):
            assert key in w._rail_buttons
        # 0.32.4：无实际操作的「M1 播放与阅读」入口移除；其余模块与系统入口保留
        assert "播放与阅读" not in w._rail_buttons
        assert not any("M1" in b.text() for b in w._rail_buttons.values())
        assert w._rail_buttons["设置中心"].text() == "设置"
        for act in (w.act_edit, w.act_merge, w.act_delete, w.act_settings):
            assert act is not None
        # 启动默认视图 icon + 自动缩略图关闭（不生成缩略图）；主库不再有列表模式
        assert w._view_mode == "icon" and w.list_view.isVisible() and not w.table.isVisible()
        assert set(w._view_actions) == {"icon", "detail"} and w._view_actions["icon"].isChecked()
        assert w.list_view.viewMode() == w.list_view.ViewMode.IconMode
        assert not (vault.root / ".vault" / "thumbs" / f"{iid}.jpg").exists()
        # 图标视图有兜底图标
        from PySide6.QtCore import Qt

        icon = w.list_model.data(w.list_model.index(0, 0), Qt.ItemDataRole.DecorationRole)
        assert icon is not None and not icon.isNull()

        # 视图菜单动作切换
        w._view_actions["detail"].trigger()
        qapp.processEvents()
        assert w._view_mode == "detail" and w.table.isVisible() and not w.list_view.isVisible()
        assert w._view_actions["detail"].isChecked() and not w._view_actions["icon"].isChecked()

        # 选中变化联动菜单动作启用
        w.table.selectRow(0)
        qapp.processEvents()
        assert w.act_edit.isEnabled() and w.act_delete.isEnabled() and not w.act_merge.isEnabled()
        assert w.btn_edit.isEnabled()

        # 0.51.1：左轨固定展开，取消缩小功能
        assert w.sidebar_panel.isVisible() and w.sidebar_panel.width() == 176
        assert w.btn_rail_toggle.isHidden()
        assert not w._sidebar_action.isEnabled() and w._sidebar_action.isChecked()
        w._sidebar_action.trigger()
        qapp.processEvents()
        assert w.sidebar_panel.isVisible() and w.sidebar_panel.width() == 176
        assert w.config.show_sidebar is True

        # 「下载与订阅」轨道入口已接入内置 Downloader 页面
        opened_downloader = []
        monkeypatch.setattr(w, "_open_downloader_module", lambda: opened_downloader.append(True))
        w._rail_buttons["下载与订阅"].click()
        qapp.processEvents()
        assert opened_downloader == [True]

        # 设置弹窗集成：新配置立即生效（默认视图→icon、显示侧栏→否、自动缩略图→开）
        opened = []

        from PySide6.QtCore import Signal
        from PySide6.QtWidgets import QWidget

        class FakeSettingsDialog(QWidget):
            config_changed = Signal(object)

            def __init__(self, vault_, config_, thumbs_, **kwargs):
                super().__init__(kwargs.get("parent"))
                self._cfg = AppConfig(
                    vault_root=str(vault_.root),
                    default_view="icon",
                    show_sidebar=False,
                    close_to_tray=False,
                    auto_thumbnails=True,
                )
                self.library_changed = False
                opened.append(kwargs.get("embedded"))

            def sync_config(self, _cfg):
                return None

            def set_page(self, key):
                self.page_key = key

            def config(self):
                return self._cfg

        monkeypatch.setattr(mw_mod, "SettingsDialog", FakeSettingsDialog)
        w._open_settings("storage")
        qapp.processEvents()
        assert opened == [True]
        assert w._settings_page.page_key == "storage"
        w.config.default_view = "detail"  # 模拟当前配置的默认视图，确保本次设置变更会应用 icon
        w._settings_page.config_changed.emit(w._settings_page.config())
        qapp.processEvents()
        assert w.config.default_view == "icon" and w.config.show_sidebar is True
        assert w.config.auto_thumbnails is True and w.config.close_to_tray is False
        # 0.66：设置变更不再把工作区切回资料库，视图模式只更新为 icon
        assert w._current_workspace == "settings" and w._view_mode == "icon"
        w._show_workspace("library")
        qapp.processEvents()
        assert w.list_view.isVisible() and not w.table.isVisible()
        assert w.sidebar_panel.isVisible() and w.sidebar_panel.width() == 176
        # 缩略图改为后台补齐：等后台线程结束再断言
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
        assert (vault.root / ".vault" / "thumbs" / f"{iid}.jpg").exists()
        assert w._sidebar_action.isChecked() is True and not w._sidebar_action.isEnabled()
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()
