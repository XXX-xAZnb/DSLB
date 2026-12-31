import json
import sqlite3

import pytest

from dslb.config import (
    AppConfig,
    config_file,
    default_vault_root,
    load_config,
    resolve_vault_root,
    save_config,
)
from dslb.core.kinds import KIND_ORDER, guess_kind_for_name, guess_kind_for_paths
from dslb.core.vault import Vault


def test_vault_layout_created(tmp_path):
    v = Vault.open(tmp_path / "myvault")
    try:
        root = v.root
        for rel in (".vault", ".vault/covers", ".vault/thumbs", ".vault/extracted", ".vault/backups", ".vault/tmp", "staging/downloads"):
            assert (root / rel).is_dir(), rel
        for kind in KIND_ORDER:
            assert (root / "library" / kind).is_dir()
        marker = json.loads((root / ".vault" / "vault.json").read_text(encoding="utf-8"))
        assert marker["app"] == "DSLB"
        assert v.db_path.exists()
        expected = {kind: 0 for kind in KIND_ORDER}
        expected["all"] = 0
        assert v.catalog.counts_by_kind() == expected
        cats = v.catalog.list_categories()
        assert [c["key"] for c in cats] == list(KIND_ORDER)
        assert len(cats) == 10
    finally:
        v.close()


def test_schema_tables_and_user_version(tmp_path):
    v = Vault.open(tmp_path / "v")
    try:
        names = {r[0] for r in v.catalog.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {"items", "assets", "progress", "annotations", "sources", "jobs", "tags", "item_tags"} <= names
        assert any(n.startswith("fts_items") for n in names)
        assert v.catalog.conn.execute("PRAGMA user_version").fetchone()[0] == 3
        cols = {r[1] for r in v.catalog.conn.execute("PRAGMA table_info(items)")}
        assert "favorite" in cols
        # FTS 虚表可用
        v.catalog.create_item("book", "测试书名", creator="作者")
        assert v.catalog.list_items(query="测试书名")[0]["title"] == "测试书名"
    finally:
        v.close()


def test_reopen_existing_vault(tmp_path):
    root = tmp_path / "v"
    v1 = Vault.open(root)
    v1.catalog.create_item("novel", "长夜余火")
    v1.close()
    v2 = Vault.open(root)
    try:
        assert v2.catalog.counts_by_kind()["novel"] == 1
    finally:
        v2.close()


def test_kind_guessing():
    assert guess_kind_for_name("01.mkv") == "movie"
    assert guess_kind_for_name("S01E02.mkv") == "series"
    assert guess_kind_for_name("VID_20260101.mp4") == "home_video"
    assert guess_kind_for_name("track.flac") == "music"
    assert guess_kind_for_name("a.cbz") == "manga"
    assert guess_kind_for_name("book.epub") == "book"
    assert guess_kind_for_name("readme.txt") == "novel"
    assert guess_kind_for_name("notes.md") == "docs"
    assert guess_kind_for_name("manual.pdf") == "docs"
    assert guess_kind_for_name("photo.jpg") == "photo"
    assert guess_kind_for_name("weird.xyz") is None
    assert guess_kind_for_paths(["01.mkv", "02.mkv", "01.ass", "cover.jpg"]) == "movie"
    assert guess_kind_for_paths(["a.jpg", "b.png"]) == "photo"


def test_config_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("DSLB_VAULT", raising=False)
    cfg = load_config()
    assert cfg.vault_root == ""
    cfg.vault_root = str(tmp_path / "vault")
    save_config(cfg)
    assert config_file().exists()
    assert load_config().vault_root == str(tmp_path / "vault")


def test_resolve_vault_root_uses_env_and_persists(tmp_path, monkeypatch):
    monkeypatch.setenv("DSLB_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("DSLB_VAULT", str(tmp_path / "env-vault"))
    cfg = AppConfig()
    root = resolve_vault_root(cfg)
    assert root == tmp_path / "env-vault"
    assert cfg.vault_root == str(tmp_path / "env-vault")
    assert load_config().vault_root == str(tmp_path / "env-vault")
    # 已有配置优先于环境变量
    assert resolve_vault_root(load_config()) == tmp_path / "env-vault"
