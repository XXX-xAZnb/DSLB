"""catalog.db 的数据访问层：分类、条目、资产、标签、搜索、统计、任务队列。"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any, Iterable

from . import db as dbmod
from .kinds import FAMILY_LABELS, KIND_PREFIX, KINDS
from .tag_presets import (
    AUDIO_CONTINUE_TAGS, apply_batch_tags, normalize_tag, normalize_tag_list,
)


def now_ms() -> int:
    return int(time.time() * 1000)


UNSET = object()  # 批量编辑哨兵：不修改评分/字段


def _escape_like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def generate_item_id(kind: str) -> str:
    prefix = KIND_PREFIX.get(kind) or (kind[:3] if kind else "itm")
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


_ITEM_FIELDS = """
i.*, COALESCE(st.asset_count, 0) AS asset_count,
       COALESCE(st.total_size, 0) AS total_size,
       lp.asset_id AS progress_asset_id,
       lp.position AS progress_position,
       lp.total AS progress_total,
       COALESCE(lp.percent, 0) AS progress_percent,
       COALESCE(lp.finished, 0) AS progress_finished,
       lp.updated_at AS last_played_at
"""
_ITEM_FROM = """
FROM items i
LEFT JOIN (
    SELECT item_id, COUNT(*) AS asset_count, COALESCE(SUM(size), 0) AS total_size
    FROM assets GROUP BY item_id
) st ON st.item_id = i.id
LEFT JOIN progress lp ON lp.id = (
    SELECT p.id FROM progress p WHERE p.item_id = i.id
    ORDER BY p.updated_at DESC, p.id DESC LIMIT 1
)
"""
_ITEM_SELECT = "SELECT " + _ITEM_FIELDS + _ITEM_FROM

# 排序白名单：列名不直接来自外部输入，避免 SQL 注入。
ITEM_SORT_EXPRESSIONS: dict[str, str] = {
    "created_at": "i.created_at",
    "updated_at": "i.updated_at",
    "title": "i.sort_title COLLATE NOCASE",
    "creator": "i.creator COLLATE NOCASE",
    "size": "COALESCE(st.total_size, 0)",
    "last_played": "COALESCE(lp.updated_at, 0)",
}
ITEM_PROGRESS_FILTERS = ("in_progress", "finished", "unstarted")
_PROGRESS_DONE_SQL = "(lp.id IS NOT NULL AND (COALESCE(lp.finished, 0) = 1 OR COALESCE(lp.percent, 0) >= 99.0))"
_PROGRESS_STARTED_SQL = (
    "(lp.id IS NOT NULL AND COALESCE(lp.finished, 0) = 0 AND COALESCE(lp.percent, 0) < 99.0 "
    "AND (COALESCE(lp.position, 0) > 0 OR COALESCE(lp.percent, 0) > 0))"
)
# 0.30.1 继续视图音频收紧：非音乐分类照旧；音乐分类只有打上明确的有声书/播客类标签才进入。
_CONTINUE_AUDIO_TAG_KEYS = tuple(name.casefold() for name in AUDIO_CONTINUE_TAGS)
_CONTINUE_AUDIO_ELIGIBLE_SQL = (
    "(i.kind != 'music' OR EXISTS (SELECT 1 FROM item_tags cit JOIN tags ctg ON ctg.id = cit.tag_id "
    "WHERE cit.item_id = i.id AND LOWER(ctg.name) IN ("
    + ",".join("?" for _ in _CONTINUE_AUDIO_TAG_KEYS)
    + ")))"
)


class Catalog:
    """每个线程/进程各自打开一个 Catalog（SQLite WAL 支持并发）。"""

    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self.conn = dbmod.connect(self.db_path)
        old_version = int(self.conn.execute("PRAGMA user_version").fetchone()[0])
        dbmod.migrate(self.conn)
        if 0 < old_version < 3:
            # v3 之前 FTS 未包含资产原始文件名/路径；升级时原地重建一次（新库为空无需处理）。
            self.rebuild_search_index()

    def close(self) -> None:
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    def __enter__(self) -> "Catalog":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    # ------------------------------------------------------------ categories
    def list_categories(self, *, enabled_only: bool = True) -> list[dict]:
        sql = "SELECT key, label, family, sort, builtin, enabled FROM categories"
        if enabled_only:
            sql += " WHERE enabled = 1"
        sql += " ORDER BY sort, key"
        return [dict(r) for r in self.conn.execute(sql).fetchall()]

    def get_category(self, key: str) -> dict | None:
        row = self.conn.execute(
            "SELECT key, label, family, sort, builtin, enabled FROM categories WHERE key = ?",
            (key,),
        ).fetchone()
        return dict(row) if row else None

    def _validate_category_label(self, label: str, *, exclude_key: str | None = None) -> str:
        text = " ".join(str(label or "").split())
        if not text:
            raise ValueError("分类名称不能为空")
        if len(text) > 24:
            raise ValueError("分类名称最长 24 个字")
        row = self.conn.execute(
            "SELECT key FROM categories WHERE label = ? COLLATE NOCASE", (text,)
        ).fetchone()
        if row is not None and str(row["key"]) != str(exclude_key or ""):
            raise ValueError(f"分类名称已存在：{text}")
        return text

    def create_category(self, label: str, family: str = "other") -> dict:
        """新增自定义内容分类；内置列由迁移种子写入，这里只创建 builtin=0 的分类。"""
        text = self._validate_category_label(label)
        fam = str(family or "other")
        if fam not in FAMILY_LABELS:
            raise ValueError(f"未知媒体形态：{fam!r}")
        key = ""
        for _ in range(20):
            candidate = f"custom_{uuid.uuid4().hex[:6]}"
            if self.get_category(candidate) is None:
                key = candidate
                break
        if not key:
            raise RuntimeError("无法生成唯一分类 key")
        row = self.conn.execute("SELECT COALESCE(MAX(sort), 0) FROM categories").fetchone()
        sort = int(row[0] or 0) + 10
        with self.conn:
            self.conn.execute(
                "INSERT INTO categories(key, label, family, sort, builtin, enabled) VALUES (?, ?, ?, ?, 0, 1)",
                (key, text, fam, sort),
            )
        return self.get_category(key) or {"key": key, "label": text, "family": fam, "sort": sort, "builtin": 0, "enabled": 1}

    def rename_category(self, key: str, label: str) -> dict:
        """重命名分类（内置与自定义都可改显示名，key 保持不变）。"""
        current = self.get_category(key)
        if current is None:
            raise ValueError(f"未知内容分类: {key!r}")
        text = self._validate_category_label(label, exclude_key=key)
        with self.conn:
            self.conn.execute("UPDATE categories SET label = ? WHERE key = ?", (text, key))
        return self.get_category(key) or {**current, "label": text}

    def delete_category(self, key: str) -> None:
        """删除自定义且未被任何条目使用的分类；内置分类不可删除。"""
        current = self.get_category(key)
        if current is None:
            raise ValueError(f"未知内容分类: {key!r}")
        if int(current.get("builtin") or 0):
            raise ValueError("内置分类不能删除，可以重命名")
        count = int(self.conn.execute("SELECT COUNT(*) FROM items WHERE kind = ?", (key,)).fetchone()[0])
        if count > 0:
            raise ValueError(f"分类「{current['label']}」下还有 {count} 个条目，请先移走或删除条目")
        # 回收站条目不在 items 表里，但快照的 items.kind 仍引用这个分类；
        # 分类删掉后恢复会触发外键失败并让条目永久卡在回收站，所以这类分类同样禁止删除。
        trash_root = self.db_path.parent / "trash"
        trashed = 0
        if trash_root.is_dir():
            for entry in trash_root.iterdir():
                try:
                    data = json.loads((entry / "entry.json").read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(data, dict):
                    continue
                bundle = data.get("bundle") if isinstance(data.get("bundle"), dict) else {}
                item = bundle.get("item") if isinstance(bundle.get("item"), dict) else {}
                trash_kind = str(item.get("kind") or data.get("kind") or "")
                if trash_kind == key:
                    trashed += 1
        if trashed:
            raise ValueError(
                f"分类「{current['label']}」在回收站中还有 {trashed} 个条目，请先恢复或清空回收站"
            )
        with self.conn:
            self.conn.execute("DELETE FROM categories WHERE key = ?", (key,))

    def reorder_categories(self, keys: list[str]) -> list[dict]:
        """按传入 key 顺序重写 sort（未列出的分类按原顺序追加）；返回新列表。"""
        current = self.list_categories(enabled_only=False)
        known = {c["key"] for c in current}
        ordered = [str(k) for k in keys if str(k) in known]
        ordered += [c["key"] for c in current if c["key"] not in set(ordered)]
        with self.conn:
            for idx, key in enumerate(ordered, start=1):
                self.conn.execute("UPDATE categories SET sort = ? WHERE key = ?", (idx * 10, key))
        return self.list_categories(enabled_only=False)

    # ------------------------------------------------------------------ items
    def create_item(
        self,
        kind: str,
        title: str,
        *,
        creator: str = "",
        description: str = "",
        year: int | None = None,
        status: str = "unknown",
        rating: float | None = None,
        tags: str | list[str] | None = "",
        cover_rel: str | None = None,
        meta: dict[str, Any] | None = None,
        item_id: str | None = None,
        favorite: bool = False,
    ) -> str:
        if self.get_category(kind) is None:
            raise ValueError(f"未知内容分类: {kind!r}")
        title = (title or "").strip() or "未命名"
        ts = now_ms()
        if item_id is None:
            item_id = generate_item_id(kind)
            while self._item_exists(item_id):
                item_id = generate_item_id(kind)
        with self.conn:
            self.conn.execute(
                """INSERT INTO items(id, kind, title, sort_title, creator, description,
                                      year, status, rating, tags, cover_rel, meta_json,
                                      created_at, updated_at, favorite)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    item_id,
                    kind,
                    title,
                    title.casefold(),
                    creator,
                    description,
                    year,
                    status,
                    rating,
                    "",
                    cover_rel,
                    json.dumps(meta or {}, ensure_ascii=False),
                    ts,
                    ts,
                    1 if favorite else 0,
                ),
            )
            self._reindex_item(item_id)
        names = normalize_tag_list(tags or [])
        if names:
            self.set_item_tags(item_id, names)
        return item_id

    def _item_exists(self, item_id: str) -> bool:
        row = self.conn.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone()
        return row is not None

    def _reindex_item(self, item_id: str) -> None:
        row = self.conn.execute(
            "SELECT title, creator, description FROM items WHERE id = ?", (item_id,)
        ).fetchone()
        if row is None:
            return
        tag_names = [
            r["name"]
            for r in self.conn.execute(
                """SELECT t.name FROM tags t JOIN item_tags it ON it.tag_id = t.id
                   WHERE it.item_id = ? ORDER BY t.name COLLATE NOCASE""",
                (item_id,),
            ).fetchall()
        ]
        asset_rows = self.conn.execute(
            "SELECT original_name, rel_path FROM assets WHERE item_id = ? ORDER BY id", (item_id,)
        ).fetchall()
        asset_terms: list[str] = []
        for a in asset_rows:
            for value in (str(a["original_name"] or ""), str(a["rel_path"] or "")):
                if value and value not in asset_terms:
                    asset_terms.append(value)
        search_blob = str(row["description"] or "")
        if asset_terms:
            search_blob = (search_blob + "\n" if search_blob else "") + "\n".join(asset_terms)
        self.conn.execute("DELETE FROM fts_items WHERE item_id = ?", (item_id,))
        self.conn.execute(
            "INSERT INTO fts_items(item_id, title, creator, tags, description) VALUES (?, ?, ?, ?, ?)",
            (item_id, row["title"], row["creator"], ", ".join(tag_names), search_blob),
        )

    def delete_item(self, item_id: str) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM fts_items WHERE item_id = ?", (item_id,))
            self.conn.execute("DELETE FROM items WHERE id = ?", (item_id,))

    # -------------------------------------------------------- trash snapshots
    def export_item_bundle(self, item_id: str) -> dict | None:
        """导出单条目的完整数据库快照（回收站用）：条目/资产/进度/批注/标签。"""
        item = self.conn.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()
        if item is None:
            return None
        bundle: dict[str, Any] = {"version": 1, "item": dict(item), "tags": self.get_item_tags(item_id)}
        for table in ("assets", "progress", "annotations"):
            rows = self.conn.execute(
                f"SELECT * FROM {table} WHERE item_id = ? ORDER BY rowid", (item_id,)
            ).fetchall()
            bundle[table] = [dict(r) for r in rows]
        return bundle

    def delete_item_records(self, item_id: str) -> None:
        """删除条目及其从属记录（不触碰封面源/原始素材；回收站清空/永久删除用）。"""
        with self.conn:
            self.conn.execute("DELETE FROM fts_items WHERE item_id = ?", (item_id,))
            for table in ("annotations", "progress", "assets", "item_tags"):
                self.conn.execute(f"DELETE FROM {table} WHERE item_id = ?", (item_id,))
            self.conn.execute("DELETE FROM items WHERE id = ?", (item_id,))

    def restore_item_bundle(self, bundle: dict) -> bool:
        """从回收站快照恢复条目；已存在同名 id 返回 False。cover_rel 置 NULL 让缩略图重建。"""
        item = dict(bundle.get("item") or {})
        item_id = str(item.get("id") or "")
        if not item_id:
            raise ValueError("回收站快照缺少条目 id")
        if self.conn.execute("SELECT 1 FROM items WHERE id = ?", (item_id,)).fetchone() is not None:
            return False
        item["cover_rel"] = None
        with self.conn:
            def insert_row(table: str, row: dict) -> None:
                cols = [str(r[1]) for r in self.conn.execute(f"PRAGMA table_info({table})")]
                data = {k: v for k, v in row.items() if k in cols}
                if not data:
                    return
                marks = ",".join("?" for _ in data)
                names = ",".join(data)
                self.conn.execute(
                    f"INSERT INTO {table} ({names}) VALUES ({marks})", list(data.values())
                )

            insert_row("items", item)
            for table in ("assets", "progress", "annotations"):
                for row in bundle.get(table) or []:
                    insert_row(table, dict(row))
            for name in normalize_tag_list(bundle.get("tags") or []):
                trow = self.conn.execute(
                    "SELECT id FROM tags WHERE name = ? COLLATE NOCASE", (name,)
                ).fetchone()
                if trow is not None:
                    tid = int(trow["id"])
                else:
                    cur = self.conn.execute("INSERT INTO tags(name) VALUES (?)", (name,))
                    tid = int(cur.lastrowid)
                self.conn.execute(
                    "INSERT OR IGNORE INTO item_tags(item_id, tag_id) VALUES (?, ?)",
                    (item_id, tid),
                )
            self._reindex_item(item_id)
        return True

    def rebuild_search_index(self) -> int:
        """按当前条目/标签重建 FTS 索引（维护用）；返回重建条目数。"""
        ids = [str(r["id"]) for r in self.conn.execute("SELECT id FROM items").fetchall()]
        with self.conn:
            self.conn.execute("DELETE FROM fts_items")
            for item_id in ids:
                self._reindex_item(item_id)
        return len(ids)

    def reset_cover_rels(self) -> int:
        """清空缩略图状态（含失败标记 '-'），让条目下次刷新时重新生成封面。"""
        rows = self.conn.execute(
            "SELECT COUNT(*) FROM items WHERE cover_rel IS NOT NULL"
        ).fetchone()
        with self.conn:
            self.conn.execute("UPDATE items SET cover_rel = NULL")
        return int(rows[0]) if rows else 0

    def update_item(
        self,
        item_id: str,
        *,
        title: str | None = None,
        kind: str | None = None,
        creator: str | None = None,
        description: str | None = None,
    ) -> None:
        """修改条目字段（分类是否变化由调用方决定是否需要搬文件；kind 只写库）。"""
        row = self.conn.execute(
            "SELECT title, kind, creator, description FROM items WHERE id = ?", (item_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"条目不存在: {item_id}")
        new_kind = kind if kind is not None else row["kind"]
        if self.get_category(new_kind) is None:
            raise ValueError(f"未知内容分类: {new_kind!r}")
        new_title = ((title if title is not None else row["title"]) or "").strip() or "未命名"
        new_creator = row["creator"] if creator is None else creator
        new_desc = row["description"] if description is None else description
        ts = now_ms()
        with self.conn:
            self.conn.execute(
                "UPDATE items SET title = ?, sort_title = ?, kind = ?, creator = ?, description = ?, updated_at = ? WHERE id = ?",
                (new_title, new_title.casefold(), new_kind, new_creator, new_desc, ts, item_id),
            )
            self._reindex_item(item_id)

    def move_item_kind(
        self,
        item_id: str,
        old_kind: str,
        new_kind: str,
        *,
        title: str,
        creator: str,
        description: str,
    ) -> None:
        """分类变更时在同一事务里改 items.kind 与所有 assets.rel_path 前缀。"""
        old_prefix = f"library/{old_kind}/{item_id}/"
        new_prefix = f"library/{new_kind}/{item_id}/"
        rows = self.conn.execute(
            "SELECT id, rel_path FROM assets WHERE item_id = ?", (item_id,)
        ).fetchall()
        ts = now_ms()
        with self.conn:
            for r in rows:
                rel = str(r["rel_path"])
                if rel.startswith(old_prefix):
                    new_rel = new_prefix + rel[len(old_prefix):]
                else:
                    new_rel = new_prefix + rel.rsplit("/", 1)[-1]
                self.conn.execute(
                    "UPDATE assets SET rel_path = ? WHERE id = ?", (new_rel, int(r["id"]))
                )
            self.conn.execute(
                "UPDATE items SET kind = ?, title = ?, sort_title = ?, creator = ?, description = ?, updated_at = ? WHERE id = ?",
                (new_kind, title, title.casefold(), creator, description, ts, item_id),
            )
            self._reindex_item(item_id)

    def set_cover_rel(self, item_id: str, cover_rel: str | None) -> None:
        with self.conn:
            self.conn.execute("UPDATE items SET cover_rel = ? WHERE id = ?", (cover_rel, item_id))

    def set_item_year(self, item_id: str, year: int | None) -> None:
        """更新条目的年份（刮削补全用）；year=None 清除，其余限制在 1000–9999。"""
        value: int | None
        if year is None:
            value = None
        else:
            try:
                value = int(year)
            except (TypeError, ValueError) as exc:
                raise ValueError("年份必须是 1000–9999 的整数或 None") from exc
            if not (1000 <= value <= 9999):
                raise ValueError("年份必须是 1000–9999 的整数或 None")
        with self.conn:
            self.conn.execute(
                "UPDATE items SET year = ?, updated_at = ? WHERE id = ?",
                (value, now_ms(), item_id),
            )

    def touch_item(self, item_id: str) -> None:
        """只更新条目的 updated_at（标签/封面/元数据等增量变化后刷新最近更新顺序）。"""
        with self.conn:
            self.conn.execute(
                "UPDATE items SET updated_at = ? WHERE id = ?", (now_ms(), item_id)
            )

    # --------------------------------------------------------- asset movement
    def update_assets_owner(
        self,
        asset_ids: list[int],
        new_item_id: str,
        rel_paths: dict[int, str],
        *,
        old_item_id: str | None = None,
    ) -> None:
        """拆分：把若干资产改挂到新条目并更新 rel_path（事务内）。"""
        ts = now_ms()
        with self.conn:
            for aid in asset_ids:
                self.conn.execute(
                    "UPDATE assets SET item_id = ?, rel_path = ? WHERE id = ?",
                    (new_item_id, rel_paths[int(aid)], int(aid)),
                )
            if old_item_id and asset_ids:
                # 拆分后新条目要能读到被拆资产的进度/批注，旧条目不再保留无主记录。
                marks = ",".join("?" for _ in asset_ids)
                for table in ("progress", "annotations"):
                    self.conn.execute(
                        f"UPDATE {table} SET item_id = ? WHERE item_id = ? AND asset_id IN ({marks})",
                        [new_item_id, old_item_id, *asset_ids],
                    )
            self.conn.execute("UPDATE items SET updated_at = ? WHERE id = ?", (ts, new_item_id))
            if old_item_id:
                self.conn.execute("UPDATE items SET updated_at = ? WHERE id = ?", (ts, old_item_id))
            self._reindex_item(new_item_id)
            if old_item_id:
                self._reindex_item(old_item_id)

    def remove_assets(self, asset_ids: list[int]) -> list[str]:
        """删除资产行（物理文件由 LibraryManager 先处理）；返回受影响的 item_id。"""
        ids = [int(x) for x in asset_ids]
        if not ids:
            return []
        marks = ",".join("?" for _ in ids)
        rows = self.conn.execute(
            f"SELECT DISTINCT item_id FROM assets WHERE id IN ({marks})", ids
        ).fetchall()
        item_ids = [str(r[0]) for r in rows]
        ts = now_ms()
        with self.conn:
            self.conn.execute(f"DELETE FROM assets WHERE id IN ({marks})", ids)
            for iid in item_ids:
                self.conn.execute("UPDATE items SET updated_at = ? WHERE id = ?", (ts, iid))
                self._reindex_item(iid)
        return item_ids

    def merge_items_into(
        self,
        host_id: str,
        source_ids: list[str],
        asset_updates: dict[int, tuple[str, str]],
        *,
        title: str,
        kind: str,
        creator: str,
        description: str,
        tags: list[str],
    ) -> None:
        """合并条目：资产改挂/改路径、删除被并条目、更新主条目字段与标签/FTS（单事务）。"""
        normalized = normalize_tag_list(tags)
        ts = now_ms()
        with self.conn:
            all_ids = [host_id] + [str(s) for s in source_ids]
            marks = ",".join("?" for _ in all_ids)
            fav_row = self.conn.execute(
                f"SELECT COALESCE(MAX(favorite), 0) FROM items WHERE id IN ({marks})", all_ids
            ).fetchone()
            keep_favorite = int(fav_row[0]) if fav_row else 0
            for aid, (owner_id, rel_path) in asset_updates.items():
                self.conn.execute(
                    "UPDATE assets SET item_id = ?, rel_path = ? WHERE id = ?",
                    (owner_id, rel_path, int(aid)),
                )
            # 源条目马上要被删除：先把进度/批注改挂到宿主，否则外键 ON DELETE CASCADE
            # 会把源条目的阅读进度、书签、批注一起删掉（没有唯一约束，多行由最新一条生效）。
            for sid in source_ids:
                self.conn.execute("UPDATE progress SET item_id = ? WHERE item_id = ?", (host_id, sid))
                self.conn.execute("UPDATE annotations SET item_id = ? WHERE item_id = ?", (host_id, sid))
            for sid in source_ids:
                self.conn.execute("DELETE FROM fts_items WHERE item_id = ?", (sid,))
                self.conn.execute("DELETE FROM items WHERE id = ?", (sid,))
            self.conn.execute(
                "UPDATE items SET title = ?, sort_title = ?, kind = ?, creator = ?, description = ?, updated_at = ?, favorite = ? WHERE id = ?",
                (title, title.casefold(), kind, creator, description, ts, keep_favorite, host_id),
            )
            self.conn.execute("DELETE FROM item_tags WHERE item_id = ?", (host_id,))
            for name in normalized:
                row = self.conn.execute(
                    "SELECT id FROM tags WHERE name = ? COLLATE NOCASE", (name,)
                ).fetchone()
                if row is not None:
                    tag_id = int(row["id"])
                else:
                    cur = self.conn.execute("INSERT INTO tags(name) VALUES (?)", (name,))
                    tag_id = int(cur.lastrowid)
                self.conn.execute(
                    "INSERT OR IGNORE INTO item_tags(item_id, tag_id) VALUES (?, ?)",
                    (host_id, tag_id),
                )
            self.conn.execute(
                "UPDATE items SET tags = ? WHERE id = ?", (", ".join(normalized), host_id)
            )
            self._reindex_item(host_id)

    def transfer_assets_to_item(
        self,
        source_id: str,
        target_id: str,
        asset_ids: list[int],
        rel_paths: dict[int, str],
        *,
        delete_source: bool,
        tags: list[str] | None = None,
    ) -> None:
        """把若干资产迁入已有目标条目；可选合并标签；源条目清空时可一并删除。"""
        ts = now_ms()
        normalized = normalize_tag_list(tags) if tags is not None else None
        with self.conn:
            for aid in asset_ids:
                self.conn.execute(
                    "UPDATE assets SET item_id = ?, rel_path = ? WHERE id = ?",
                    (target_id, rel_paths[int(aid)], int(aid)),
                )
            if delete_source:
                # 整条移走时源条目会被删除，条目级批注和全部进度都要跟着资产走。
                self.conn.execute("UPDATE progress SET item_id = ? WHERE item_id = ?", (target_id, source_id))
                self.conn.execute("UPDATE annotations SET item_id = ? WHERE item_id = ?", (target_id, source_id))
            elif asset_ids:
                # 部分移走只迁被搬资产的进度/批注；asset_id 为空的条目级批注留在源条目。
                marks = ",".join("?" for _ in asset_ids)
                for table in ("progress", "annotations"):
                    self.conn.execute(
                        f"UPDATE {table} SET item_id = ? WHERE item_id = ? AND asset_id IN ({marks})",
                        [target_id, source_id, *asset_ids],
                    )
            if delete_source:
                self.conn.execute("DELETE FROM fts_items WHERE item_id = ?", (source_id,))
                self.conn.execute("DELETE FROM items WHERE id = ?", (source_id,))
            else:
                self.conn.execute("UPDATE items SET updated_at = ? WHERE id = ?", (ts, source_id))
            self.conn.execute("UPDATE items SET updated_at = ? WHERE id = ?", (ts, target_id))
            if normalized is not None:
                self.conn.execute("DELETE FROM item_tags WHERE item_id = ?", (target_id,))
                for name in normalized:
                    row = self.conn.execute(
                        "SELECT id FROM tags WHERE name = ? COLLATE NOCASE", (name,)
                    ).fetchone()
                    if row is not None:
                        tag_id = int(row["id"])
                    else:
                        cur = self.conn.execute("INSERT INTO tags(name) VALUES (?)", (name,))
                        tag_id = int(cur.lastrowid)
                    self.conn.execute(
                        "INSERT OR IGNORE INTO item_tags(item_id, tag_id) VALUES (?, ?)",
                        (target_id, tag_id),
                    )
                self.conn.execute(
                    "UPDATE items SET tags = ? WHERE id = ?", (", ".join(normalized), target_id)
                )
            self._reindex_item(target_id)
            if not delete_source:
                self._reindex_item(source_id)

    def get_item(self, item_id: str) -> dict | None:
        row = self.conn.execute(_ITEM_SELECT + " WHERE i.id = ?", (item_id,)).fetchone()
        return dict(row) if row else None

    def list_audio_item_ids(self) -> list[str]:
        """所有拥有音频资产（assets.kind='audio'）的条目 id，供嵌入式音乐库扫描。"""
        rows = self.conn.execute(
            "SELECT DISTINCT item_id FROM assets WHERE kind = 'audio' ORDER BY item_id"
        ).fetchall()
        return [str(r[0]) for r in rows]

    def list_assets(self, item_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM assets WHERE item_id = ? ORDER BY id", (item_id,)
        ).fetchall()
        return [dict(r) for r in rows]

    def get_progress(self, item_id: str, asset_id: int | None = None) -> dict | None:
        """取最近一次阅读/播放进度（进度表 progress：position/total/percent/finished）。"""
        if asset_id is not None:
            row = self.conn.execute(
                "SELECT * FROM progress WHERE item_id = ? AND asset_id = ? ORDER BY updated_at DESC, id DESC LIMIT 1",
                (item_id, int(asset_id)),
            ).fetchone()
        else:
            row = self.conn.execute(
                "SELECT * FROM progress WHERE item_id = ? ORDER BY updated_at DESC, id DESC LIMIT 1",
                (item_id,),
            ).fetchone()
        return dict(row) if row is not None else None

    def save_progress(
        self,
        item_id: str,
        asset_id: int | None,
        *,
        position: float,
        total: float | None = None,
        percent: float | None = None,
        finished: bool = False,
    ) -> dict:
        """写入/更新当前资产的进度行（同一 item+asset 仅保留一行）。"""
        pos = max(0.0, float(position or 0.0))
        tot = float(total) if total is not None and float(total) > 0 else None
        pct = float(percent) if percent is not None else (pos / tot * 100.0 if tot else 0.0)
        pct = max(0.0, min(100.0, pct))
        ts = now_ms()
        row = self.conn.execute(
            "SELECT id FROM progress WHERE item_id = ? AND asset_id IS ? ORDER BY id LIMIT 1",
            (item_id, int(asset_id) if asset_id is not None else None),
        ).fetchone()
        with self.conn:
            if row is None:
                cur = self.conn.execute(
                    "INSERT INTO progress (item_id, asset_id, position, total, percent, finished, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (item_id, asset_id, pos, tot, pct, 1 if finished else 0, ts),
                )
                pid = cur.lastrowid
            else:
                pid = row["id"]
                self.conn.execute(
                    "UPDATE progress SET position = ?, total = ?, percent = ?, finished = ?, updated_at = ? WHERE id = ?",
                    (pos, tot, pct, 1 if finished else 0, ts, pid),
                )
        return {
            "id": int(pid), "item_id": item_id, "asset_id": asset_id, "position": pos,
            "total": tot, "percent": pct, "finished": 1 if finished else 0, "updated_at": ts,
        }

    def clear_progress(self, item_id: str) -> int:
        """清空该条目的全部播放/阅读进度（继续视图据此移除条目）。"""
        with self.conn:
            cur = self.conn.execute("DELETE FROM progress WHERE item_id = ?", (item_id,))
        return int(cur.rowcount or 0)

    def mark_item_finished(self, item_id: str) -> None:
        """标记已看完：已有进度行全部 finished=1、percent=100；没有进度时为第一个资产生成已完成行。"""
        ts = now_ms()
        rows = self.conn.execute(
            "SELECT id FROM progress WHERE item_id = ?", (item_id,)
        ).fetchall()
        with self.conn:
            if rows:
                for row in rows:
                    self.conn.execute(
                        "UPDATE progress SET position = COALESCE(total, position), percent = 100.0, "
                        "finished = 1, updated_at = ? WHERE id = ?",
                        (ts, int(row["id"])),
                    )
                return
            first = self.conn.execute(
                "SELECT id FROM assets WHERE item_id = ? ORDER BY id LIMIT 1", (item_id,)
            ).fetchone()
            self.conn.execute(
                "INSERT INTO progress (item_id, asset_id, position, total, percent, finished, updated_at) "
                "VALUES (?, ?, 0, NULL, 100.0, 1, ?)",
                (item_id, int(first["id"]) if first is not None else None, ts),
            )

    # ---------------------------------------------------------- reader marks
    def list_annotations(
        self, item_id: str, asset_id: int | None = None, *, kind: str | None = None
    ) -> list[dict]:
        """列出一个条目的书签/高亮/批注；指定 asset_id 时只取该文件。"""
        sql = "SELECT * FROM annotations WHERE item_id = ?"
        params: list = [item_id]
        if asset_id is not None:
            sql += " AND asset_id = ?"
            params.append(int(asset_id))
        if kind:
            sql += " AND kind = ?"
            params.append(str(kind))
        sql += " ORDER BY created_at, id"
        rows = self.conn.execute(sql, tuple(params)).fetchall()
        out: list[dict] = []
        for row in rows:
            item = dict(row)
            try:
                payload = json.loads(item.pop("payload_json", "{}") or "{}")
            except (TypeError, ValueError):
                payload = {}
            item["payload"] = payload if isinstance(payload, dict) else {}
            out.append(item)
        return out

    def add_annotation(self, item_id: str, asset_id: int | None, kind: str, payload: dict) -> dict:
        ts = now_ms()
        blob = json.dumps(payload or {}, ensure_ascii=False)
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO annotations (item_id, asset_id, kind, payload_json, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (item_id, int(asset_id) if asset_id is not None else None, str(kind), blob, ts, ts),
            )
        return {
            "id": int(cur.lastrowid), "item_id": item_id,
            "asset_id": int(asset_id) if asset_id is not None else None,
            "kind": str(kind), "payload": dict(payload or {}),
            "created_at": ts, "updated_at": ts,
        }

    def update_annotation(self, annotation_id: int, payload: dict) -> dict | None:
        ts = now_ms()
        blob = json.dumps(payload or {}, ensure_ascii=False)
        with self.conn:
            self.conn.execute(
                "UPDATE annotations SET payload_json = ?, updated_at = ? WHERE id = ?",
                (blob, ts, int(annotation_id)),
            )
        row = self.conn.execute("SELECT * FROM annotations WHERE id = ?", (int(annotation_id),)).fetchone()
        if row is None:
            return None
        item = dict(row)
        try:
            parsed = json.loads(item.pop("payload_json", "{}") or "{}")
        except (TypeError, ValueError):
            parsed = {}
        item["payload"] = parsed if isinstance(parsed, dict) else {}
        return item

    def delete_annotation(self, annotation_id: int) -> bool:
        with self.conn:
            cur = self.conn.execute("DELETE FROM annotations WHERE id = ?", (int(annotation_id),))
        return bool(cur.rowcount)

    def merge_item_meta(self, item_id: str, patch: dict) -> None:
        """合并更新 items.meta_json（用于已有条目回填内嵌媒体元数据）。"""
        row = self.conn.execute("SELECT meta_json FROM items WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            return
        try:
            meta = json.loads(row["meta_json"] or "{}")
            if not isinstance(meta, dict):
                meta = {}
        except (TypeError, ValueError):
            meta = {}
        for key, value in (patch or {}).items():
            if value not in (None, "") and meta.get(key) in (None, "", [], {}):
                meta[key] = value
        with self.conn:
            self.conn.execute("UPDATE items SET meta_json = ? WHERE id = ?", (json.dumps(meta, ensure_ascii=False), item_id))

    def set_item_meta_keys(self, item_id: str, patch: dict | None = None, *, remove=()) -> None:
        """精确覆盖/移除 items.meta_json 的指定键（手动封面标记等，不碰其他元数据）。"""
        row = self.conn.execute("SELECT meta_json FROM items WHERE id = ?", (item_id,)).fetchone()
        if row is None:
            return
        try:
            meta = json.loads(row["meta_json"] or "{}")
            if not isinstance(meta, dict):
                meta = {}
        except (TypeError, ValueError):
            meta = {}
        for key, value in (patch or {}).items():
            if value is None:
                meta.pop(key, None)
            else:
                meta[key] = value
        for key in remove or ():
            meta.pop(key, None)
        with self.conn:
            self.conn.execute(
                "UPDATE items SET meta_json = ? WHERE id = ?",
                (json.dumps(meta, ensure_ascii=False), item_id),
            )

    def get_asset(self, asset_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM assets WHERE id = ?", (int(asset_id),)).fetchone()
        return dict(row) if row is not None else None

    def update_asset_meta(self, asset_id: int, patch: dict) -> dict | None:
        """合并更新单个资产的 meta_json（用于内部文件的显示标题/作者/简介/标签）。"""
        asset = self.get_asset(asset_id)
        if asset is None:
            return None
        try:
            meta = json.loads(asset.get("meta_json") or "{}")
            if not isinstance(meta, dict):
                meta = {}
        except (TypeError, ValueError):
            meta = {}
        meta.update(patch or {})
        self.conn.execute(
            "UPDATE assets SET meta_json = ? WHERE id = ?",
            (json.dumps(meta, ensure_ascii=False), int(asset_id)),
        )
        self.conn.commit()
        return self.get_asset(asset_id)

    def asset_media_summaries(self, item_ids: Iterable[str] | None = None) -> dict[str, dict]:
        """每个条目内部资产摘要（供图标视图角标区分照片/视频/音乐等）。

        item_ids 非空时只查当前页/新增页涉及的条目，避免每次刷新/加载更多都全表扫 assets。
        """
        out: dict[str, dict] = {}
        if item_ids is None:
            rows = self.conn.execute(
                "SELECT item_id, kind, role, format, meta_json FROM assets ORDER BY id"
            ).fetchall()
        else:
            ids = list(dict.fromkeys(str(i) for i in item_ids if str(i)))
            if not ids:
                return out
            rows = []
            for start in range(0, len(ids), 400):
                chunk = ids[start:start + 400]
                placeholders = ",".join("?" for _ in chunk)
                rows.extend(self.conn.execute(
                    "SELECT item_id, kind, role, format, meta_json FROM assets "
                    f"WHERE item_id IN ({placeholders}) ORDER BY id",
                    chunk,
                ).fetchall())
        for r in rows:
            iid = str(r["item_id"])
            info = out.setdefault(
                iid,
                {
                    "asset_count": 0, "image_count": 0, "video_count": 0, "audio_count": 0,
                    "image_format": "", "video_format": "", "audio_format": "", "doc_format": "",
                    "duration": 0.0,
                },
            )
            info["asset_count"] += 1
            kind = str(r["kind"] or "")
            fmt = str(r["format"] or "").upper()
            if kind == "image":
                info["image_count"] += 1
                if not info["image_format"]:
                    info["image_format"] = fmt
            elif kind == "video":
                info["video_count"] += 1
                if not info["video_format"]:
                    info["video_format"] = fmt
                if not info["duration"]:
                    try:
                        meta = json.loads(r["meta_json"] or "{}")
                        dur = meta.get("duration") if isinstance(meta, dict) else None
                        if isinstance(dur, (int, float)) and dur > 0:
                            info["duration"] = float(dur)
                    except (TypeError, ValueError):
                        pass
            elif kind == "audio":
                info["audio_count"] += 1
                if not info["audio_format"]:
                    info["audio_format"] = fmt
            elif kind in ("comic", "epub", "ebook", "pdf", "text", "document"):
                if not info["doc_format"]:
                    info["doc_format"] = fmt
        return out

    @staticmethod
    def _item_filter_conditions(
        kind: str | None,
        favorite: bool | None,
        progress: str | None,
        tags: list[str] | tuple[str, ...] | str | None,
        continue_only: bool = False,
        untagged: bool = False,
        scraped: bool | None = None,
    ) -> tuple[list[str], list[Any]]:
        conds: list[str] = []
        params: list[Any] = []
        if kind:
            conds.append("i.kind = ?")
            params.append(kind)
        if favorite is True:
            conds.append("i.favorite = 1")
        elif favorite is False:
            conds.append("i.favorite = 0")
        if progress == "finished":
            conds.append(_PROGRESS_DONE_SQL)
        elif progress == "in_progress":
            conds.append(_PROGRESS_STARTED_SQL)
        elif progress == "unstarted":
            conds.append(f"NOT {_PROGRESS_DONE_SQL} AND NOT {_PROGRESS_STARTED_SQL}")
        if continue_only:
            conds.append(_CONTINUE_AUDIO_ELIGIBLE_SQL)
            params.extend(_CONTINUE_AUDIO_TAG_KEYS)
            if progress is None:
                conds.append(_PROGRESS_STARTED_SQL)
        if untagged:
            conds.append("NOT EXISTS (SELECT 1 FROM item_tags uit WHERE uit.item_id = i.id)")
        if scraped is True:
            conds.append(
                "json_extract(COALESCE(NULLIF(i.meta_json, ''), '{}'), '$.metadata_scrape') IS NOT NULL"
            )
        elif scraped is False:
            conds.append(
                "json_extract(COALESCE(NULLIF(i.meta_json, ''), '{}'), '$.metadata_scrape') IS NULL"
            )
        tag_names = normalize_tag_list(tags or [])
        for name in tag_names:
            conds.append(
                "EXISTS (SELECT 1 FROM item_tags it JOIN tags tg ON tg.id = it.tag_id "
                "WHERE it.item_id = i.id AND tg.name = ? COLLATE NOCASE)"
            )
            params.append(name)
        return conds, params

    def _query_items(
        self,
        kind: str | None,
        query: str,
        *,
        limit: int,
        offset: int,
        sort_by: str | None,
        descending: bool,
        favorite: bool | None,
        progress: str | None,
        tags: list[str] | tuple[str, ...] | str | None,
        continue_only: bool,
        untagged: bool,
        use_fts: bool,
        scraped: bool | None = None,
        count_only: bool = False,
    ) -> int | list[dict]:
        conds, params = self._item_filter_conditions(
            kind, favorite, progress, tags, continue_only, untagged, scraped
        )
        from_sql = _ITEM_FROM
        order_sql = ""
        if query:
            if use_fts:
                match = '"' + query.replace('"', '""') + '"'
                if sort_by is None and not count_only:
                    from_sql = _ITEM_FROM.replace(
                        "FROM items i",
                        "FROM fts_items JOIN items i ON i.id = fts_items.item_id",
                        1,
                    )
                    conds.insert(0, "fts_items MATCH ?")
                    params.insert(0, match)
                    order_sql = (
                        "ORDER BY bm25(fts_items) ASC, i.updated_at DESC, "
                        "i.sort_title COLLATE NOCASE ASC, i.id ASC"
                    )
                else:
                    conds.insert(0, "i.id IN (SELECT item_id FROM fts_items WHERE fts_items MATCH ?)")
                    params.insert(0, match)
            else:
                like = f"%{_escape_like(query)}%"
                cond = (
                    "(i.title LIKE ? ESCAPE '\\' OR i.creator LIKE ? ESCAPE '\\' "
                    "OR i.tags LIKE ? ESCAPE '\\' OR i.description LIKE ? ESCAPE '\\' "
                    "OR EXISTS (SELECT 1 FROM assets sa WHERE sa.item_id = i.id AND "
                    "(sa.original_name LIKE ? ESCAPE '\\' OR sa.rel_path LIKE ? ESCAPE '\\')))"
                )
                conds.insert(0, cond)
                params[0:0] = [like] * 6
        where = (" WHERE " + " AND ".join(conds)) if conds else ""
        if count_only:
            row = self.conn.execute("SELECT COUNT(*) " + from_sql + where, params).fetchone()
            return int(row[0]) if row else 0
        if not order_sql:
            if sort_by is None:
                order_sql = "ORDER BY i.updated_at DESC, i.sort_title COLLATE NOCASE ASC, i.id ASC"
            else:
                key = sort_by if sort_by in ITEM_SORT_EXPRESSIONS else "updated_at"
                direction = "DESC" if descending else "ASC"
                order_sql = (
                    f"ORDER BY {ITEM_SORT_EXPRESSIONS[key]} {direction}, "
                    "i.sort_title COLLATE NOCASE ASC, i.id ASC"
                )
        sql = (
            "SELECT " + _ITEM_FIELDS + " " + from_sql + where + " " + order_sql
            + " LIMIT ? OFFSET ?"
        )
        rows = self.conn.execute(sql, params + [int(limit), int(offset)]).fetchall()
        return [dict(r) for r in rows]

    def list_items(
        self,
        kind: str | None = None,
        query: str = "",
        *,
        limit: int = 500,
        offset: int = 0,
        sort_by: str | None = None,
        descending: bool = True,
        favorite: bool | None = None,
        progress: str | None = None,
        tags: list[str] | tuple[str, ...] | str | None = None,
        continue_only: bool = False,
        untagged: bool = False,
        scraped: bool | None = None,
    ) -> list[dict]:
        """条目列表；query 先走 FTS5(trigram)，词法错误时回退 LIKE。

        sort_by=None 保持旧行为（搜索默认 bm25 / 无搜索按 updated_at）；显式排序走白名单 SQL。
        favorite / progress(in_progress|finished|unstarted) / tags(全部满足) 可叠加；
        continue_only=True 供「继续观看·阅读·收听」使用：music 分类仅放行带
        AUDIO_CONTINUE_TAGS（有声书/播客等）标签的条目，未传 progress 时默认 in_progress。
        """
        q = (query or "").strip()
        tag_tuple = tuple(tags) if isinstance(tags, (list, tuple)) else tags
        if q and len(q) >= 3:
            try:
                return self._query_items(
                    kind, q, limit=limit, offset=offset, sort_by=sort_by,
                    descending=descending, favorite=favorite, progress=progress,
                    tags=tag_tuple, continue_only=continue_only, use_fts=True,
                    untagged=untagged, scraped=scraped,
                )
            except sqlite3.OperationalError:
                pass  # 查询词法不被 FTS 接受时回退 LIKE
        return self._query_items(
            kind, q, limit=limit, offset=offset, sort_by=sort_by,
            descending=descending, favorite=favorite, progress=progress,
            tags=tag_tuple, continue_only=continue_only, use_fts=False,
            untagged=untagged, scraped=scraped,
        )

    def count_items(
        self,
        kind: str | None = None,
        query: str = "",
        *,
        favorite: bool | None = None,
        progress: str | None = None,
        tags: list[str] | tuple[str, ...] | str | None = None,
        continue_only: bool = False,
        untagged: bool = False,
        scraped: bool | None = None,
    ) -> int:
        """与 list_items 同一套范围/搜索/过滤条件的计数（不受 limit/offset 影响）。"""
        q = (query or "").strip()
        tag_tuple = tuple(tags) if isinstance(tags, (list, tuple)) else tags
        if q and len(q) >= 3:
            try:
                return int(self._query_items(
                    kind, q, limit=0, offset=0, sort_by=None, descending=True,
                    favorite=favorite, progress=progress, tags=tag_tuple,
                    continue_only=continue_only, use_fts=True, count_only=True,
                    untagged=untagged, scraped=scraped,
                ))
            except sqlite3.OperationalError:
                pass
        return int(self._query_items(
            kind, q, limit=0, offset=0, sort_by=None, descending=True,
            favorite=favorite, progress=progress, tags=tag_tuple,
            continue_only=continue_only, use_fts=False, count_only=True,
            untagged=untagged, scraped=scraped,
        ))

    def set_items_favorite(self, item_ids: list[str], favorite: bool) -> int:
        """批量设置收藏（不改 updated_at；不影响排序/最近更新语义）。返回命中条目数。"""
        ids = [str(i) for i in dict.fromkeys(item_ids or []) if str(i)]
        if not ids:
            return 0
        marks = ",".join("?" for _ in ids)
        with self.conn:
            cur = self.conn.execute(
                f"UPDATE items SET favorite = ? WHERE id IN ({marks})", [1 if favorite else 0] + ids
            )
        return int(cur.rowcount or 0)

    def batch_update_items(
        self,
        item_ids: list[str],
        *,
        add_tags: list[str] | tuple[str, ...] | None = None,
        remove_tags: list[str] | tuple[str, ...] | None = None,
        favorite: bool | None = None,
        rating: Any = UNSET,
    ) -> dict:
        """增量批量编辑元数据（不改标题/作者/简介/分类/文件）。

        标签：保留每条原有标签，仅添加 add_tags、仅从拥有 remove_tags 的条目移除；
        favorite=None / rating=UNSET 表示不修改；rating=None 清除评分，0–5 数值写入。
        返回 updated 数、各字段实际变化 id 列表。收藏单独变化不改 updated_at。
        """
        ids = [str(i) for i in dict.fromkeys(item_ids or []) if str(i)]
        add_norm = normalize_tag_list(add_tags or [])
        remove_norm = normalize_tag_list(remove_tags or [])
        rating_val: Any = UNSET
        if rating is not UNSET:
            if rating is None:
                rating_val = None
            else:
                if isinstance(rating, bool):
                    raise ValueError("评分必须是 0–5 的数字或 None")
                try:
                    num = float(rating)
                except (TypeError, ValueError) as exc:
                    raise ValueError("评分必须是 0–5 的数字或 None") from exc
                if not (0.0 <= num <= 5.0):
                    raise ValueError("评分超出 0–5 范围")
                rating_val = num
        out: dict[str, Any] = {
            "updated": 0, "tag_changed": [], "favorite_changed": [], "rating_changed": [],
        }
        if not ids:
            return out
        ts = now_ms()
        changed_ids: set[str] = set()
        with self.conn:
            for iid in ids:
                row = self.conn.execute(
                    "SELECT id, favorite, rating FROM items WHERE id = ?", (iid,)
                ).fetchone()
                if row is None:
                    continue
                sets: list[str] = []
                params: list[Any] = []
                tag_changed = False
                if add_norm or remove_norm:
                    current = self.get_item_tags(iid)
                    merged = apply_batch_tags(current, add_norm, remove_norm)
                    if [t.casefold() for t in merged] != [t.casefold() for t in current]:
                        self.conn.execute("DELETE FROM item_tags WHERE item_id = ?", (iid,))
                        for name in merged:
                            trow = self.conn.execute(
                                "SELECT id FROM tags WHERE name = ? COLLATE NOCASE", (name,)
                            ).fetchone()
                            if trow is not None:
                                tid = int(trow["id"])
                            else:
                                cur = self.conn.execute("INSERT INTO tags(name) VALUES (?)", (name,))
                                tid = int(cur.lastrowid)
                            self.conn.execute(
                                "INSERT OR IGNORE INTO item_tags(item_id, tag_id) VALUES (?, ?)",
                                (iid, tid),
                            )
                        sets.append("tags = ?")
                        params.append(", ".join(merged))
                        sets.append("updated_at = ?")
                        params.append(ts)
                        tag_changed = True
                        out["tag_changed"].append(iid)
                        changed_ids.add(iid)
                if favorite is not None:
                    want = 1 if favorite else 0
                    if int(row["favorite"] or 0) != want:
                        sets.append("favorite = ?")
                        params.append(want)
                        out["favorite_changed"].append(iid)
                        changed_ids.add(iid)
                if rating_val is not UNSET:
                    cur_rating = row["rating"]
                    same = (
                        (cur_rating is None and rating_val is None)
                        or (
                            cur_rating is not None and rating_val is not None
                            and abs(float(cur_rating) - float(rating_val)) < 1e-6
                        )
                    )
                    if not same:
                        sets.append("rating = ?")
                        params.append(rating_val)
                        sets.append("updated_at = ?")
                        params.append(ts)
                        out["rating_changed"].append(iid)
                        changed_ids.add(iid)
                if sets:
                    self.conn.execute(
                        f"UPDATE items SET {', '.join(sets)} WHERE id = ?", params + [iid]
                    )
                    if tag_changed:
                        self._reindex_item(iid)
        out["updated"] = len(changed_ids)
        return out

    # ------------------------------------------------------------------- tags
    def set_item_tags(self, item_id: str, names: list[str] | str) -> list[str]:
        """替换条目标签：规范化、大小写不敏感去重、全局标签表按名复用。"""
        normalized = normalize_tag_list(names)
        with self.conn:
            self.conn.execute("DELETE FROM item_tags WHERE item_id = ?", (item_id,))
            for name in normalized:
                row = self.conn.execute(
                    "SELECT id FROM tags WHERE name = ? COLLATE NOCASE", (name,)
                ).fetchone()
                if row is not None:
                    tag_id = int(row["id"])
                else:
                    cur = self.conn.execute("INSERT INTO tags(name) VALUES (?)", (name,))
                    tag_id = int(cur.lastrowid)
                self.conn.execute(
                    "INSERT OR IGNORE INTO item_tags(item_id, tag_id) VALUES (?, ?)",
                    (item_id, tag_id),
                )
            self.conn.execute(
                "UPDATE items SET tags = ? WHERE id = ?", (", ".join(normalized), item_id)
            )
            self._reindex_item(item_id)
        return normalized

    def get_item_tags(self, item_id: str) -> list[str]:
        rows = self.conn.execute(
            """SELECT t.name FROM tags t JOIN item_tags it ON it.tag_id = t.id
               WHERE it.item_id = ? ORDER BY t.name COLLATE NOCASE""",
            (item_id,),
        ).fetchall()
        return [r["name"] for r in rows]

    def all_tags(self) -> list[dict]:
        rows = self.conn.execute(
            """SELECT t.name, COUNT(it.item_id) AS uses
               FROM tags t LEFT JOIN item_tags it ON it.tag_id = t.id
               GROUP BY t.id ORDER BY uses DESC, t.name COLLATE NOCASE"""
        ).fetchall()
        return [dict(r) for r in rows]

    # ------------------------------------------------------- tag management
    def _sync_item_tags_columns(self, item_ids: list[str]) -> None:
        """标签表发生重命名/合并/删除后，同步 items.tags 文本列与 FTS 索引。"""
        for iid in item_ids:
            names = self.get_item_tags(iid)
            self.conn.execute(
                "UPDATE items SET tags = ? WHERE id = ?", (", ".join(names), iid)
            )
            self._reindex_item(iid)

    def rename_tag(self, old_name: str, new_name: str) -> dict:
        """重命名标签；若目标名已存在则把关联条目合并到目标标签（去重）。

        返回 {"from","to","affected","merged"}；条目本身与文件不改动。
        """
        old_key = str(old_name or "").strip()
        new = normalize_tag(new_name)
        if not old_key:
            raise ValueError("旧标签名不能为空")
        if not new:
            raise ValueError("新标签名不能为空")
        row = self.conn.execute(
            "SELECT id, name FROM tags WHERE name = ? COLLATE NOCASE", (old_key,)
        ).fetchone()
        if row is None:
            raise ValueError(f"标签不存在: {old_key}")
        old_id = int(row["id"])
        old_canonical = str(row["name"])
        target = self.conn.execute(
            "SELECT id, name FROM tags WHERE name = ? COLLATE NOCASE AND id != ?",
            (new, old_id),
        ).fetchone()
        affected_ids = [
            str(r["item_id"])
            for r in self.conn.execute(
                "SELECT item_id FROM item_tags WHERE tag_id = ? ORDER BY item_id", (old_id,)
            ).fetchall()
        ]
        merged = target is not None
        with self.conn:
            if target is not None:
                target_id = int(target["id"])
                target_name = str(target["name"])
                self.conn.execute(
                    "INSERT OR IGNORE INTO item_tags(item_id, tag_id) "
                    "SELECT item_id, ? FROM item_tags WHERE tag_id = ?",
                    (target_id, old_id),
                )
                self.conn.execute("DELETE FROM item_tags WHERE tag_id = ?", (old_id,))
                self.conn.execute("DELETE FROM tags WHERE id = ?", (old_id,))
                to_name = target_name
            else:
                self.conn.execute("UPDATE tags SET name = ? WHERE id = ?", (new, old_id))
                to_name = new
            self._sync_item_tags_columns(affected_ids)
        return {
            "from": old_canonical,
            "to": to_name,
            "affected": len(affected_ids),
            "merged": merged,
        }

    def delete_tag(self, name: str) -> int:
        """从库内所有条目移除该标签并删除标签表记录；返回受影响条目数。"""
        key = str(name or "").strip()
        if not key:
            raise ValueError("标签名不能为空")
        row = self.conn.execute(
            "SELECT id FROM tags WHERE name = ? COLLATE NOCASE", (key,)
        ).fetchone()
        if row is None:
            raise ValueError(f"标签不存在: {key}")
        tag_id = int(row["id"])
        affected_ids = [
            str(r["item_id"])
            for r in self.conn.execute(
                "SELECT item_id FROM item_tags WHERE tag_id = ? ORDER BY item_id", (tag_id,)
            ).fetchall()
        ]
        with self.conn:
            self.conn.execute("DELETE FROM item_tags WHERE tag_id = ?", (tag_id,))
            self.conn.execute("DELETE FROM tags WHERE id = ?", (tag_id,))
            self._sync_item_tags_columns(affected_ids)
        return len(affected_ids)

    def remove_unused_tags(self) -> int:
        """清理没有任何条目使用的标签记录；返回删除数量。"""
        rows = self.conn.execute(
            "SELECT t.id FROM tags t WHERE NOT EXISTS "
            "(SELECT 1 FROM item_tags it WHERE it.tag_id = t.id)"
        ).fetchall()
        ids = [int(r["id"]) for r in rows]
        if not ids:
            return 0
        marks = ",".join("?" for _ in ids)
        with self.conn:
            self.conn.execute(f"DELETE FROM tags WHERE id IN ({marks})", ids)
        return len(ids)

    # ----------------------------------------------------------------- assets
    def find_asset_by_sha(self, sha256: str) -> dict | None:
        row = self.conn.execute(
            """SELECT a.*, i.title AS item_title, i.kind AS item_kind
               FROM assets a JOIN items i ON i.id = a.item_id
               WHERE a.sha256 = ?""",
            (sha256,),
        ).fetchone()
        return dict(row) if row else None

    def add_asset(
        self,
        item_id: str,
        *,
        kind: str,
        rel_path: str,
        original_name: str,
        format: str,
        size: int,
        sha256: str,
        role: str = "main",
        mtime_ns: int | None = None,
        meta: dict[str, Any] | None = None,
    ) -> int:
        ts = now_ms()
        with self.conn:
            cur = self.conn.execute(
                """INSERT INTO assets(item_id, role, kind, rel_path, original_name, format,
                                      size, sha256, mtime_ns, meta_json, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    item_id,
                    role,
                    kind,
                    rel_path,
                    original_name,
                    format,
                    int(size),
                    sha256,
                    mtime_ns,
                    json.dumps(meta or {}, ensure_ascii=False),
                    ts,
                ),
            )
            self.conn.execute("UPDATE items SET updated_at = ? WHERE id = ?", (ts, item_id))
            self._reindex_item(item_id)
            return int(cur.lastrowid)

    # ------------------------------------------------------------------ stats
    def counts_by_kind(self) -> dict[str, int]:
        keys = [c["key"] for c in self.list_categories(enabled_only=False)]
        counts = {k: 0 for k in keys}
        counts["all"] = 0
        for row in self.conn.execute("SELECT kind, COUNT(*) AS n FROM items GROUP BY kind"):
            if row["kind"] in counts:
                counts[row["kind"]] = int(row["n"])
                counts["all"] += int(row["n"])
        return counts

    def stats(self) -> dict:
        items = int(self.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0])
        assets = int(self.conn.execute("SELECT COUNT(*) FROM assets").fetchone()[0])
        total = int(self.conn.execute("SELECT COALESCE(SUM(size), 0) FROM assets").fetchone()[0])
        return {"items": items, "assets": assets, "bytes": total}

    # ------------------------------------------------------------------- jobs
    @staticmethod
    def _job_dict(row: sqlite3.Row) -> dict:
        d = dict(row)
        try:
            d["payload"] = json.loads(d.get("payload_json") or "{}")
        except json.JSONDecodeError:
            d["payload"] = {}
        try:
            d["result"] = json.loads(d["result_json"]) if d.get("result_json") else None
        except json.JSONDecodeError:
            d["result"] = None
        return d

    def enqueue_job(self, kind: str, payload: dict, *, priority: int = 100) -> int:
        ts = now_ms()
        with self.conn:
            cur = self.conn.execute(
                "INSERT INTO jobs(kind, status, priority, payload_json, created_at) VALUES (?, 'queued', ?, ?, ?)",
                (kind, priority, json.dumps(payload, ensure_ascii=False), ts),
            )
            return int(cur.lastrowid)

    def get_job(self, job_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._job_dict(row) if row else None

    def list_jobs(self, status: str | None = None, *, limit: int = 50) -> list[dict]:
        if status:
            rows = self.conn.execute(
                "SELECT * FROM jobs WHERE status = ? ORDER BY id DESC LIMIT ?", (status, limit)
            ).fetchall()
        else:
            rows = self.conn.execute("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [self._job_dict(r) for r in rows]

    def mark_job_running(self, job_id: int) -> None:
        ts = now_ms()
        with self.conn:
            cur = self.conn.execute(
                "UPDATE jobs SET status = 'running', started_at = ?, attempts = attempts + 1 WHERE id = ? AND status IN ('queued', 'failed')",
                (ts, job_id),
            )
            if cur.rowcount == 0:
                raise ValueError(f"任务 {job_id} 不存在或不在可执行状态")

    def finish_job(
        self,
        job_id: int,
        status: str = "done",
        *,
        result: dict | None = None,
        error: str | None = None,
    ) -> None:
        ts = now_ms()
        with self.conn:
            self.conn.execute(
                "UPDATE jobs SET status = ?, result_json = ?, error = ?, progress = ?, finished_at = ? WHERE id = ?",
                (
                    status,
                    json.dumps(result, ensure_ascii=False) if result is not None else None,
                    error,
                    1.0 if status == "done" else 0.0,
                    ts,
                    job_id,
                ),
            )
