"""0.71.1：安装器选择的主库位置与关于页署名。"""
from __future__ import annotations

import sys
import os
import time

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _fake_installed(tmp_path, monkeypatch):
    exe = tmp_path / "apps" / "DSLB.exe"
    exe.parent.mkdir(parents=True, exist_ok=True)
    chosen = tmp_path / "MyMediaLibrary"
    (exe.parent / "vault_location.txt").write_text(str(chosen) + "\n", encoding="utf-8")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    monkeypatch.delenv("DSLB_VAULT", raising=False)
    return chosen


def test_installed_vault_marker_used_and_persisted(tmp_path, monkeypatch):
    from dslb import config as cfg

    chosen = _fake_installed(tmp_path, monkeypatch)
    assert cfg.default_vault_root() == chosen
    config = cfg.AppConfig()
    assert cfg.resolve_vault_root(config) == chosen
    assert config.vault_root == str(chosen)
    assert cfg.load_config().vault_root == str(chosen)


def test_env_vault_overrides_installed_choice(tmp_path, monkeypatch):
    from dslb import config as cfg

    _fake_installed(tmp_path, monkeypatch)
    env_root = tmp_path / "EnvLibrary"
    monkeypatch.setenv("DSLB_VAULT", str(env_root))
    assert cfg.default_vault_root() == env_root


def test_installed_marker_ignored_when_not_frozen(tmp_path, monkeypatch):
    from dslb import config as cfg

    chosen = _fake_installed(tmp_path, monkeypatch)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    assert cfg.default_vault_root() != chosen


def test_installed_marker_gbk_chinese_path(tmp_path, monkeypatch):
    from dslb import config as cfg

    _fake_installed(tmp_path, monkeypatch)
    exe_dir = tmp_path / "apps"
    chosen = tmp_path / "资料库" / "DSLB-Vault"
    (exe_dir / "vault_location.txt").write_bytes(str(chosen).encode("gb18030"))
    assert cfg.default_vault_root() == chosen


def test_newer_installer_marker_overrides_stale_config(tmp_path, monkeypatch):
    from dslb import config as cfg

    chosen = _fake_installed(tmp_path, monkeypatch)
    old_root = tmp_path / "OldLibrary"
    cfg.save_config(cfg.AppConfig(vault_root=str(old_root)))
    marker = tmp_path / "apps" / "vault_location.txt"
    now = time.time()
    os.utime(cfg.config_file(), (now - 10, now - 10))
    os.utime(marker, (now + 10, now + 10))
    assert cfg.resolve_vault_root(cfg.load_config()) == chosen
    assert cfg.load_config().vault_root == str(chosen)


def test_newer_config_overrides_old_installer_marker(tmp_path, monkeypatch):
    from dslb import config as cfg

    _fake_installed(tmp_path, monkeypatch)
    new_root = tmp_path / "NewLibrary"
    cfg.save_config(cfg.AppConfig(vault_root=str(new_root)))
    marker = tmp_path / "apps" / "vault_location.txt"
    now = time.time()
    os.utime(marker, (now - 10, now - 10))
    os.utime(cfg.config_file(), (now + 10, now + 10))
    assert cfg.resolve_vault_root(cfg.load_config()) == new_root


def test_about_dialog_contains_credit_and_local_first_copy(qapp):
    from PySide6.QtWidgets import QLabel

    from dslb.ui.about_dialog import AboutDialog

    dlg = AboutDialog()
    try:
        texts = [label.text() for label in dlg.findChildren(QLabel)]
        joined = "\n".join(texts)
        assert "HATAYA-Xiao" in joined
        assert "予诺-Fathom" in joined
        assert "本地优先" in joined
        assert "开源组件" in joined
        assert "https://github.com/YunuoFathom" in joined
        assert "https://github.com/XXX-xAZnb" in joined
    finally:
        dlg.close()
