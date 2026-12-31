"""SQLite 连接与迁移。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA_VERSION = 3

_MIGRATION_1 = """
CREATE TABLE items (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('anime','manga','novel','book','music','docs')),
    title       TEXT NOT NULL,
    sort_title  TEXT NOT NULL DEFAULT '',
    creator     TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    year        INTEGER,
    status      TEXT NOT NULL DEFAULT 'unknown',
    rating      REAL,
    tags        TEXT NOT NULL DEFAULT '',
    cover_rel   TEXT,
    meta_json   TEXT NOT NULL DEFAULT '{}',
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL
);
CREATE INDEX idx_items_kind ON items(kind);

CREATE TABLE assets (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id       TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    role          TEXT NOT NULL DEFAULT 'main',
    kind          TEXT NOT NULL,
    rel_path      TEXT NOT NULL UNIQUE,
    original_name TEXT NOT NULL,
    format        TEXT NOT NULL DEFAULT '',
    size          INTEGER NOT NULL,
    sha256        TEXT NOT NULL UNIQUE,
    mtime_ns      INTEGER,
    meta_json     TEXT NOT NULL DEFAULT '{}',
    created_at    INTEGER NOT NULL
);
CREATE INDEX idx_assets_item ON assets(item_id);

CREATE TABLE progress (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id    TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    asset_id   INTEGER REFERENCES assets(id) ON DELETE CASCADE,
    position   REAL NOT NULL DEFAULT 0,
    total      REAL,
    percent    REAL NOT NULL DEFAULT 0,
    finished   INTEGER NOT NULL DEFAULT 0,
    updated_at INTEGER NOT NULL
);
CREATE INDEX idx_progress_item ON progress(item_id);

CREATE TABLE annotations (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id      TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    asset_id     INTEGER REFERENCES assets(id) ON DELETE SET NULL,
    kind         TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at   INTEGER NOT NULL,
    updated_at   INTEGER NOT NULL
);
CREATE INDEX idx_annotations_item ON annotations(item_id);

CREATE TABLE sources (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    kind            TEXT NOT NULL,
    name            TEXT NOT NULL,
    url             TEXT NOT NULL DEFAULT '',
    rule_json       TEXT NOT NULL DEFAULT '{}',
    enabled         INTEGER NOT NULL DEFAULT 1,
    last_checked_at INTEGER,
    created_at      INTEGER NOT NULL
);

CREATE TABLE jobs (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'queued',
    priority    INTEGER NOT NULL DEFAULT 100,
    payload_json TEXT NOT NULL DEFAULT '{}',
    result_json TEXT,
    error       TEXT,
    attempts    INTEGER NOT NULL DEFAULT 0,
    progress    REAL NOT NULL DEFAULT 0,
    created_at  INTEGER NOT NULL,
    started_at  INTEGER,
    finished_at INTEGER
);
CREATE INDEX idx_jobs_status ON jobs(status, priority, id);

CREATE TABLE tags (
    id   INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE
);
CREATE TABLE item_tags (
    item_id TEXT NOT NULL REFERENCES items(id) ON DELETE CASCADE,
    tag_id  INTEGER NOT NULL REFERENCES tags(id) ON DELETE CASCADE,
    PRIMARY KEY (item_id, tag_id)
);

-- 全文索引：trigram 分词对中文/英文子串都可检索；<3 字的查询在 Catalog 里回退 LIKE。
CREATE VIRTUAL TABLE fts_items USING fts5(
    item_id UNINDEXED, title, creator, tags, description, tokenize='trigram'
);
"""

# v2：分类数据驱动（categories 表）+ items.kind 去掉 6 类 CHECK、外键指向 categories；
# 现有 6 类数据原样保留，新增电影/剧集/个人视频/照片。
_MIGRATION_2 = """
CREATE TABLE categories (
    key     TEXT PRIMARY KEY,
    label   TEXT NOT NULL,
    family  TEXT NOT NULL,
    sort    INTEGER NOT NULL DEFAULT 100,
    builtin INTEGER NOT NULL DEFAULT 1,
    enabled INTEGER NOT NULL DEFAULT 1
);
INSERT INTO categories(key, label, family, sort, builtin, enabled) VALUES
    ('anime',      '番剧',     'video',    10, 1, 1),
    ('movie',      '电影',     'video',    20, 1, 1),
    ('series',     '剧集',     'video',    30, 1, 1),
    ('home_video', '个人视频', 'video',    40, 1, 1),
    ('photo',      '照片',     'image',    50, 1, 1),
    ('manga',      '漫画',     'comic',    60, 1, 1),
    ('novel',      '小说',     'text',     70, 1, 1),
    ('book',       '书籍',     'ebook',    80, 1, 1),
    ('music',      '音乐',     'audio',    90, 1, 1),
    ('docs',       '资料',     'document', 100, 1, 1);

CREATE TABLE items_new (
    id          TEXT PRIMARY KEY,
    kind        TEXT NOT NULL REFERENCES categories(key),
    title       TEXT NOT NULL,
    sort_title  TEXT NOT NULL DEFAULT '',
    creator     TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    year        INTEGER,
    status      TEXT NOT NULL DEFAULT 'unknown',
    rating      REAL,
    tags        TEXT NOT NULL DEFAULT '',
    cover_rel   TEXT,
    meta_json   TEXT NOT NULL DEFAULT '{}',
    created_at  INTEGER NOT NULL,
    updated_at  INTEGER NOT NULL
);
INSERT INTO items_new(id, kind, title, sort_title, creator, description, year, status, rating,
                      tags, cover_rel, meta_json, created_at, updated_at)
SELECT id, kind, title, sort_title, creator, description, year, status, rating,
       tags, cover_rel, meta_json, created_at, updated_at FROM items;
DROP TABLE items;
ALTER TABLE items_new RENAME TO items;
CREATE INDEX idx_items_kind ON items(kind);
"""

# v3（0.30.0 主体库）：条目收藏 + 排序/筛选索引；FTS 文件名/路径内容由 Catalog 在升级时重建。
_MIGRATION_3 = """
ALTER TABLE items ADD COLUMN favorite INTEGER NOT NULL DEFAULT 0;
CREATE INDEX idx_items_created_at ON items(created_at);
CREATE INDEX idx_items_updated_at ON items(updated_at);
CREATE INDEX idx_items_favorite ON items(favorite);
CREATE INDEX idx_progress_item_recent ON progress(item_id, updated_at DESC, id DESC);
"""

MIGRATIONS: tuple[str, ...] = (_MIGRATION_1, _MIGRATION_2, _MIGRATION_3)


def connect(db_path: str | Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=30000")
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    version = int(conn.execute("PRAGMA user_version").fetchone()[0])
    if version > SCHEMA_VERSION:
        raise RuntimeError(f"catalog schema {version} 比程序支持的 {SCHEMA_VERSION} 新，拒绝打开")
    for idx in range(version, SCHEMA_VERSION):
        script = (
            "BEGIN IMMEDIATE;\n"
            + MIGRATIONS[idx]
            + f"\nPRAGMA user_version={idx + 1};\nCOMMIT;"
        )
        # 迁移期间临时关闭外键检查（重建 items 时有子表引用它）；提交前做 foreign_key_check。
        # PRAGMA foreign_keys 在事务内无效，必须在 BEGIN 之前切换。
        conn.execute("PRAGMA foreign_keys=OFF")
        try:
            conn.executescript(script)
            violations = conn.execute("PRAGMA foreign_key_check").fetchall()
            if violations:
                raise RuntimeError(f"迁移 v{idx + 1} 后外键校验失败: {[tuple(v) for v in violations[:5]]}")
        except Exception:
            try:
                conn.rollback()
            except sqlite3.Error:
                pass
            raise
        finally:
            conn.execute("PRAGMA foreign_keys=ON")
