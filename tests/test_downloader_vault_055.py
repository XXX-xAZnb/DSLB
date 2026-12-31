"""0.55.0 下载订阅数据跟随资源库：<Vault>/.vault/downloader，设置并入主设置中心。"""
from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_app_paths_for_vault_puts_all_data_under_vault(tmp_path):
    from dslb_downloader.core.paths import AppPaths, vault_home

    vault_root = tmp_path / "MyVault"
    paths = AppPaths.for_vault(vault_root)
    expected = (vault_root / ".vault" / "downloader").resolve()
    assert vault_home(vault_root) == expected
    assert paths.home == expected
    for child in (
        paths.db_path,
        paths.staging_dir,
        paths.logs_dir,
        paths.handoff_outbox,
        paths.config_path,
        paths.secrets_path,
    ):
        assert expected in child.parents, child
    paths.ensure()
    assert paths.home.is_dir() and paths.staging_dir.is_dir()
    assert paths.logs_dir.is_dir() and paths.handoff_outbox.is_dir()


def test_migrate_legacy_home_moves_data_into_vault(tmp_path, monkeypatch):
    from dslb_downloader.core import paths as paths_mod

    legacy = tmp_path / "legacy-home"
    (legacy / "staging" / "job_1").mkdir(parents=True)
    (legacy / "logs").mkdir()
    (legacy / "handoff" / "outbox").mkdir(parents=True)
    (legacy / "resource_sites" / "site1").mkdir(parents=True)
    (legacy / "downloader.db").write_bytes(b"legacy-db")
    (legacy / "config.json").write_text("{}", encoding="utf-8")
    (legacy / "secrets.dpapi.json").write_text("{}", encoding="utf-8")
    (legacy / "staging" / "job_1" / "video.mkv").write_bytes(b"video")
    (legacy / "logs" / "app.log").write_text("log", encoding="utf-8")
    (legacy / "resource_sites" / "site1" / "Cookies").write_text("c", encoding="utf-8")
    monkeypatch.setattr(paths_mod, "_system_legacy_home", lambda: legacy)

    vault_root = tmp_path / "Vault"
    result = paths_mod.migrate_legacy_home(vault_root)
    assert result["migrated"] is True and result["legacy_removed"] is True
    target = paths_mod.vault_home(vault_root)
    assert (target / "downloader.db").read_bytes() == b"legacy-db"
    assert (target / "staging" / "job_1" / "video.mkv").read_bytes() == b"video"
    assert (target / "logs" / "app.log").exists()
    assert (target / "handoff" / "outbox").is_dir()
    assert (target / "resource_sites" / "site1" / "Cookies").exists()
    assert (target / "config.json").exists() and (target / "secrets.dpapi.json").exists()
    assert not legacy.exists()

    # 目标已有数据时不再迁移，也不覆盖
    legacy2 = tmp_path / "legacy-home-2"
    legacy2.mkdir()
    (legacy2 / "downloader.db").write_bytes(b"new")
    monkeypatch.setattr(paths_mod, "_system_legacy_home", lambda: legacy2)
    again = paths_mod.migrate_legacy_home(vault_root)
    assert again["migrated"] is False and again["reason"] == "target_not_empty"
    assert (target / "downloader.db").read_bytes() == b"legacy-db"
    assert (legacy2 / "downloader.db").exists()


def test_main_window_shares_vault_downloader_runtime_with_settings(qapp, vault, tmp_path, monkeypatch):
    from dslb.config import AppConfig
    from dslb.ui.main_window import MainWindow

    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    win = MainWindow(
        vault,
        config=AppConfig(vault_root=str(vault.root), auto_thumbnails=False, close_to_tray=False),
    )
    win.show()
    qapp.processEvents()
    try:
        # 设置中心：下载与订阅 / 资源与账号两页，共享库内 Runtime
        win._open_settings("downloader")
        qapp.processEvents()
        settings = win._settings_page
        assert settings is not None and settings.current_page_key() == "downloader"
        runtime = win._downloader_runtime
        assert runtime is not None
        expected_home = vault.root / ".vault" / "downloader"
        assert runtime.paths.home == expected_home
        assert settings._downloader_runtime is runtime
        dl_page = settings.downloader_settings_page
        assert dl_page is not None
        assert dl_page.path_labels["home"].text() == str(expected_home)
        assert dl_page.path_labels["db"].text() == str(expected_home / "downloader.db")
        assert dl_page.look_card.isHidden() and dl_page.about_card.isHidden()
        settings.set_page("resource_sites")
        qapp.processEvents()
        assert settings.current_page_key() == "resource_sites"
        assert settings.resource_sites_page is not None
        assert settings.resource_sites_page.runtime is runtime
        assert settings.resource_sites_page._show_accounts is True

        # 下载工作区复用同一 Runtime，且「…」菜单不再放下载设置/资源与账号
        win._rail_buttons["下载与订阅"].click()
        qapp.processEvents()
        page = win._downloader_page
        assert page is not None and page.runtime is runtime
        assert set(page.pages) == {"subscriptions", "downloads", "completed"}
        # 0.56：右上角三枚图标（下载任务/网盘/资源站），不再有「…」按钮；订阅/手动添加收进队列页
        assert page.more_button.isHidden()
        assert page.mode_button.isVisible() and page.netdisk_button.isVisible() and page.resources_button.isVisible()
        page.mode_button.click()
        qapp.processEvents()
        assert page.btn_new_subscription.isVisible() and page.btn_manual_download.isVisible()
        # 数据目录真实落在库内
        assert (expected_home / "downloader.db").exists()
        assert (expected_home / "staging").is_dir()
        assert (expected_home / "logs").is_dir()
        assert (expected_home / "handoff" / "outbox").is_dir()
    finally:
        win._quitting = True
        win.close()
        qapp.processEvents()
