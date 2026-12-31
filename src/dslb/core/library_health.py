"""库体检（只读扫描 + 可恢复的确认清理）。

不修改源文件、不写库，除非调用显式的清理函数：
- 缺失资产/缺失封面/重复项：只报告，不自动处理；
- 孤儿文件（library 下未被 assets.rel_path 引用的文件）：确认后移入
  `.vault/quarantine/orphans/<时间戳>/`（保留相对路径与 manifest，可手动恢复）；
- 坏/缺失缩略图：仅重置封面状态或恢复自动封面，下次刷新重新生成。
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path


@dataclass
class HealthReport:
    missing_assets: list[dict] = field(default_factory=list)
    orphan_files: list[dict] = field(default_factory=list)
    missing_covers: list[dict] = field(default_factory=list)
    duplicate_groups: list[dict] = field(default_factory=list)
    scanned_items: int = 0
    scanned_assets: int = 0
    scanned_files: int = 0
    scanned_at: int = 0

    @property
    def has_issues(self) -> bool:
        return bool(self.missing_assets or self.orphan_files or self.missing_covers or self.duplicate_groups)

    def counts(self) -> dict[str, int]:
        return {
            "missing_assets": len(self.missing_assets),
            "orphan_files": len(self.orphan_files),
            "missing_covers": len(self.missing_covers),
            "duplicate_groups": len(self.duplicate_groups),
        }


def _safe_under(root: Path, rel: str) -> Path | None:
    """把相对库根的路径解析到 root 内；越界/非法路径返回 None。"""
    text = str(rel or "").replace("\\", "/").strip()
    if not text or text.startswith("/"):
        return None
    try:
        root = root.resolve()
        path = (root / text).resolve()
        path.relative_to(root)
        return path
    except (OSError, ValueError):
        return None


def _cover_is_readable(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size <= 0:
            return False
    except OSError:
        return False
    try:
        from PIL import Image

        with Image.open(path) as image:
            image.verify()
    except Exception:
        return False
    return True


def scan_library_health(catalog, vault_root: str | Path) -> HealthReport:
    """只读扫描：缺失资产、孤儿文件、坏/缺失封面缩略图、重复资产（同 sha256）。"""
    root = Path(vault_root).expanduser().resolve()
    report = HealthReport(scanned_at=int(time.time() * 1000))
    try:
        items = [dict(r) for r in catalog.conn.execute(
            "SELECT id, title, kind, cover_rel, meta_json FROM items ORDER BY id"
        ).fetchall()]
        assets = [dict(r) for r in catalog.conn.execute(
            "SELECT id, item_id, rel_path, original_name, kind, format, size, sha256 "
            "FROM assets ORDER BY id"
        ).fetchall()]
    except sqlite3.Error:
        items, assets = [], []
    item_titles = {str(i["id"]): str(i.get("title") or "") for i in items}
    report.scanned_items = len(items)
    report.scanned_assets = len(assets)

    referenced: set[str] = set()
    for a in assets:
        rel = str(a.get("rel_path") or "").replace("\\", "/").strip()
        referenced.add(rel)
        path = _safe_under(root, rel)
        if path is None or not path.is_file():
            report.missing_assets.append({
                "asset_id": int(a["id"]),
                "item_id": str(a.get("item_id") or ""),
                "title": item_titles.get(str(a.get("item_id") or ""), ""),
                "rel_path": rel,
                "original_name": str(a.get("original_name") or ""),
                "reason": "路径非法" if path is None else "文件缺失",
            })

    for item in items:
        rel = str(item.get("cover_rel") or "").strip()
        if not rel or rel == "-":
            continue
        path = _safe_under(root, rel)
        if path is None or not path.is_file():
            reason = "路径非法" if path is None else "缩略图缺失"
        elif not _cover_is_readable(path):
            reason = "缩略图无法读取"
        else:
            continue
        try:
            meta = json.loads(str(item.get("meta_json") or "{}"))
        except Exception:
            meta = {}
        report.missing_covers.append({
            "item_id": str(item["id"]),
            "title": str(item.get("title") or ""),
            "kind": str(item.get("kind") or ""),
            "cover_rel": rel,
            "manual": str(meta.get("cover_mode") or "") == "manual",
            "explicit": str(meta.get("cover_mode") or "") in ("manual", "scraped"),
            "reason": reason,
        })

    lib_dir = root / "library"
    if lib_dir.is_dir():
        for path in sorted(lib_dir.rglob("*")):
            if not path.is_file():
                continue
            report.scanned_files += 1
            try:
                rel = path.relative_to(root).as_posix()
            except ValueError:
                continue
            if rel not in referenced:
                try:
                    size = path.stat().st_size
                except OSError:
                    size = 0
                report.orphan_files.append({"rel_path": rel, "size": int(size)})

    # 重复条目：库内 assets.sha256 有唯一约束（导入时已按哈希去重），
    # 因此“重复项”按同名 + 同作者（大小写/首尾空白忽略）的条目组报告，只读不自动合并。
    groups = catalog.conn.execute(
        "SELECT lower(trim(title)) AS tkey, lower(trim(creator)) AS ckey, COUNT(*) AS n "
        "FROM items GROUP BY tkey, ckey HAVING COUNT(*) > 1 "
        "ORDER BY n DESC, tkey, ckey"
    ).fetchall()
    for g in groups:
        rows = catalog.conn.execute(
            "SELECT id, title, kind, creator, created_at FROM items "
            "WHERE lower(trim(title)) = ? AND lower(trim(creator)) = ? ORDER BY id",
            (str(g["tkey"]), str(g["ckey"])),
        ).fetchall()
        found = [dict(r) for r in rows]
        if len(found) < 2:
            continue
        report.duplicate_groups.append({
            "title": str(found[0].get("title") or ""),
            "creator": str(found[0].get("creator") or ""),
            "count": len(found),
            "items": found,
        })
    return report


def quarantine_orphan_files(catalog, vault_root: str | Path, report: HealthReport | None = None) -> dict:
    """把确认的孤儿文件移入库内隔离区（不删除、不写库）；返回隔离目录与文件清单。"""
    root = Path(vault_root).expanduser().resolve()
    fresh = scan_library_health(catalog, root)
    listed = {str(e["rel_path"]) for e in (report.orphan_files if report is not None else fresh.orphan_files)}
    targets = [e for e in fresh.orphan_files if str(e["rel_path"]) in listed]
    if not targets:
        return {"quarantine_dir": "", "moved": [], "skipped": []}
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest_root = root / ".vault" / "quarantine" / "orphans" / stamp
    n = 2
    while dest_root.exists():
        dest_root = root / ".vault" / "quarantine" / "orphans" / f"{stamp}-{n}"
        n += 1
    lib_root = (root / "library").resolve()
    moved: list[dict] = []
    skipped: list[dict] = []
    for entry in targets:
        rel = str(entry["rel_path"])
        src = _safe_under(root, rel)
        if src is None or not src.is_file():
            skipped.append({"rel_path": rel, "reason": "文件已不存在"})
            continue
        try:
            src.resolve().relative_to(lib_root)
        except ValueError:
            skipped.append({"rel_path": rel, "reason": "不在 library 目录"})
            continue
        dest = dest_root / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            skipped.append({"rel_path": rel, "reason": "目标已存在"})
            continue
        try:
            shutil.move(str(src), str(dest))
        except OSError as exc:
            skipped.append({"rel_path": rel, "reason": str(exc)})
            continue
        moved.append({"rel_path": rel, "dest": dest.relative_to(root).as_posix()})
    if moved:
        manifest = {
            "created_at": int(time.time() * 1000),
            "kind": "orphan_files",
            "vault_root": str(root),
            "files": moved,
            "skipped": skipped,
        }
        tmp = dest_root / "manifest.json.part"
        tmp.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(dest_root / "manifest.json")
    elif dest_root.exists() and not any(dest_root.iterdir()):
        try:
            dest_root.rmdir()
        except OSError:
            pass
    return {
        "quarantine_dir": str(dest_root) if moved else "",
        "moved": moved,
        "skipped": skipped,
    }


def repair_bad_covers(catalog, vault_root: str | Path, report: HealthReport | None = None) -> int:
    """重置坏/缺失封面的状态（不动原书/原文件）；返回处理条目数。"""
    from .thumbnails import ThumbnailService

    root = Path(vault_root).expanduser().resolve()
    fresh = report if report is not None else scan_library_health(catalog, root)
    service = ThumbnailService(catalog, root)
    fixed = 0
    seen: set[str] = set()
    for entry in fresh.missing_covers:
        item_id = str(entry.get("item_id") or "")
        if not item_id or item_id in seen:
            continue
        seen.add(item_id)
        try:
            explicit_rel = service.manual_cover_rel(item_id) or service.scraped_cover_rel(item_id)
            explicit_path = _safe_under(root, explicit_rel) if explicit_rel else None
            explicit_ok = bool(explicit_path is not None and _cover_is_readable(explicit_path))
            if explicit_ok:
                # 显式封面原件完好时只重建缩略图缓存；restore_auto_cover 会删掉
                # .vault/covers/<id>.* 并清 cover_mode，会把用户手动/刮削的封面永久删掉。
                service.invalidate_cache(item_id)
            elif entry.get("explicit") or entry.get("manual") or service.has_explicit_cover(item_id):
                # 只有显式封面文件本身缺失或损坏、确实无法再渲染时才回退自动封面。
                service.restore_auto_cover(item_id)
            else:
                service.invalidate_cache(item_id)
            fixed += 1
        except Exception:
            continue
    return fixed
