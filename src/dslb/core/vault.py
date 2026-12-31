"""Vault：库布局、初始化与门面。"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from .catalog import Catalog
from .kinds import KIND_ORDER

VAULT_VERSION = 1


@dataclass(frozen=True)
class VaultLayout:
    root: Path

    @classmethod
    def for_root(cls, root: str | Path) -> "VaultLayout":
        return cls(root=Path(root).expanduser().resolve())

    @property
    def meta_dir(self) -> Path:
        return self.root / ".vault"

    @property
    def marker_path(self) -> Path:
        return self.meta_dir / "vault.json"

    @property
    def db_path(self) -> Path:
        return self.meta_dir / "catalog.db"

    @property
    def covers_dir(self) -> Path:
        return self.meta_dir / "covers"

    @property
    def thumbs_dir(self) -> Path:
        return self.meta_dir / "thumbs"

    @property
    def extracted_dir(self) -> Path:
        return self.meta_dir / "extracted"

    @property
    def backups_dir(self) -> Path:
        return self.meta_dir / "backups"

    @property
    def tmp_dir(self) -> Path:
        return self.meta_dir / "tmp"

    @property
    def library_dir(self) -> Path:
        return self.root / "library"

    @property
    def staging_dir(self) -> Path:
        return self.root / "staging"

    @property
    def downloads_dir(self) -> Path:
        return self.staging_dir / "downloads"

    def kind_dir(self, kind: str) -> Path:
        return self.library_dir / kind

    def ensure(self) -> None:
        for d in (
            self.root,
            self.meta_dir,
            self.covers_dir,
            self.thumbs_dir,
            self.extracted_dir,
            self.backups_dir,
            self.tmp_dir,
            self.library_dir,
            self.staging_dir,
            self.downloads_dir,
        ):
            d.mkdir(parents=True, exist_ok=True)
        for kind in KIND_ORDER:
            self.kind_dir(kind).mkdir(parents=True, exist_ok=True)


class Vault:
    """打开/初始化一个库；持有主线程的 Catalog 连接。"""

    def __init__(self, layout: VaultLayout, catalog: Catalog):
        self.layout = layout
        self.catalog = catalog

    @classmethod
    def open(cls, root: str | Path) -> "Vault":
        layout = VaultLayout.for_root(root)
        layout.ensure()
        if not layout.marker_path.exists():
            marker = {
                "app": "DSLB",
                "vault_version": VAULT_VERSION,
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
            layout.marker_path.write_text(
                json.dumps(marker, ensure_ascii=False, indent=2), encoding="utf-8"
            )
        return cls(layout, Catalog(layout.db_path))

    @property
    def root(self) -> Path:
        return self.layout.root

    @property
    def db_path(self) -> Path:
        return self.layout.db_path

    def close(self) -> None:
        self.catalog.close()

    def backup_catalog(self, label: str = "manual") -> Path:
        """用 SQLite 在线备份 API 把目录数据库备份到 .vault/backups/catalog-<label>-时间.db。"""
        backups = self.layout.backups_dir
        backups.mkdir(parents=True, exist_ok=True)
        safe = "".join(ch for ch in str(label or "manual") if ch.isalnum() or ch in "-_") or "manual"
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = backups / f"catalog-{safe}-{stamp}.db"
        n = 2
        while dest.exists():
            dest = backups / f"catalog-{safe}-{stamp}-{n}.db"
            n += 1
        target = sqlite3.connect(str(dest))
        try:
            self.catalog.conn.backup(target)
        finally:
            target.close()
        return dest
