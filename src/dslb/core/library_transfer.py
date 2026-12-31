"""整库导出/转移：复制内容库到空目标目录；SQLite 数据库使用在线备份 API 保证一致快照。"""
from __future__ import annotations

import os
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Callable

_COPY_CHUNK = 4 * 1024 * 1024
_MIN_FREE_MARGIN = 64 * 1024 * 1024

# 内容库导出：媒体文件 + 目录数据库 + 封面/缩略图/歌单/会话等库内状态。
_EXPORT_FILES = (
    ".vault/vault.json",
    ".vault/music_playlists.json",
    ".vault/music_session.json",
)
_EXPORT_DIRS = (
    "library",
    ".vault/covers",
    ".vault/thumbs",
    ".vault/asset_thumbs",
)

# 库转移额外携带：下载任务/订阅数据库、下载暂存、B 站 Cookie 文件与 DPAPI 凭据。
# 不带 resource_sites 浏览器 Profile、下载缓存、日志等可重建数据。
_TRANSFER_FILES = (
    ".vault/downloader/secrets.dpapi.json",
)
_TRANSFER_DIRS = (
    ".vault/downloader/cookies",
    ".vault/downloader/staging",
)


def _db_targets(mode: str) -> tuple[tuple[str, str], ...]:
    pairs = [(".vault/catalog.db", ".vault/catalog.db")]
    if mode == "transfer":
        pairs.append((".vault/downloader/downloader.db", ".vault/downloader/downloader.db"))
    return tuple(pairs)


def validate_target(vault_root: str | Path, dest_root: str | Path) -> tuple[Path, Path]:
    """校验导出/转移目标：必须是独立且为空（或不存在）的目录，不能与当前库互相包含。"""
    src = Path(vault_root).expanduser().resolve()
    dst = Path(dest_root).expanduser().resolve()
    if not src.is_dir():
        raise ValueError(f"当前库目录不存在：{src}")
    if dst == src:
        raise ValueError("目标不能与当前库是同一个目录")
    if src in dst.parents:
        raise ValueError("目标不能位于当前库目录内")
    if dst in src.parents:
        raise ValueError("目标不能是当前库的上级目录")
    if dst.exists():
        if not dst.is_dir():
            raise ValueError("目标不是文件夹")
        if any(dst.iterdir()):
            raise ValueError("目标文件夹必须为空")
    return src, dst


def _backup_sqlite(src: Path, dst: Path) -> None:
    """SQLite 在线备份：包含 WAL 中已提交的内容，避免直接复制运行中的 db 文件丢数据。"""
    dst.parent.mkdir(parents=True, exist_ok=True)
    source = sqlite3.connect(str(src), timeout=30)
    target = sqlite3.connect(str(dst))
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


def _snapshot_asset_rels(snapshot_db: Path) -> set[str]:
    """读取数据库快照里引用到的库内资产路径（统一为 Vault 相对 POSIX 路径）。"""
    conn = sqlite3.connect(str(snapshot_db))
    try:
        rows = conn.execute("SELECT rel_path FROM assets").fetchall()
    finally:
        conn.close()
    out: set[str] = set()
    for row in rows:
        rel = str(row[0] or "").replace("\\", "/").lstrip("/")
        if rel:
            out.add(rel)
    return out


def _collect_entries(
    vault_root: Path, mode: str, *, library_rels: set[str] | None = None
) -> list[tuple[Path, Path, int]]:
    entries: list[tuple[Path, Path, int]] = []
    files = list(_EXPORT_FILES)
    dirs = list(_EXPORT_DIRS)
    if mode == "transfer":
        files.extend(_TRANSFER_FILES)
        dirs.extend(_TRANSFER_DIRS)
    for rel in files:
        src = vault_root / rel
        if src.is_file():
            entries.append((src, Path(rel), int(src.stat().st_size)))
    for rel in dirs:
        base = vault_root / rel
        if not base.is_dir():
            if rel == "library" and library_rels:
                raise OSError(f"库内文件缺失，无法生成一致快照：library（共 {len(library_rels)} 个）")
            continue
        found_rels: set[str] = set()
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames.sort()
            for name in sorted(filenames):
                src = Path(dirpath) / name
                rel_to_vault = src.relative_to(vault_root).as_posix()
                # 库快照之后才导入的文件不在 assets 清单里，不能一起复制；否则
                # 目标库会出现数据库不认识的孤儿文件。只有当前库文件清单才需要核对缺失。
                if rel == "library" and library_rels is not None and rel_to_vault not in library_rels:
                    continue
                try:
                    size = int(src.stat().st_size)
                except OSError as exc:
                    raise OSError(f"无法读取待复制文件：{src}（{exc}）") from exc
                entries.append((src, src.relative_to(vault_root), size))
                found_rels.add(rel_to_vault)
        if rel == "library" and library_rels is not None:
            missing = sorted(library_rels - found_rels)
            if missing:
                # 数据库快照引用了库内不存在的文件：宁可失败并清理目标，也不要交出坏备份。
                raise OSError(f"库内文件缺失，无法生成一致快照：{missing[0]}（共 {len(missing)} 个）")
    return entries


def _emit(progress: Callable[[dict], None] | None, payload: dict) -> None:
    if progress is not None:
        progress(payload)


def _check_free_space(dst: Path, total_bytes: int) -> None:
    anchor = dst if dst.exists() else dst.parent
    while not anchor.exists() and anchor != anchor.parent:
        anchor = anchor.parent
    free = shutil.disk_usage(anchor).free
    if free < total_bytes + _MIN_FREE_MARGIN:
        raise ValueError(
            f"目标磁盘可用空间不足：需要约 {total_bytes / (1024 * 1024):.1f} MB，"
            f"可用 {free / (1024 * 1024):.1f} MB"
        )


def _copy_file(
    src: Path,
    dst: Path,
    size: int,
    *,
    progress: Callable[[dict], None] | None,
    state: dict,
) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        while True:
            chunk = fin.read(_COPY_CHUNK)
            if not chunk:
                break
            fout.write(chunk)
            state["done_bytes"] += len(chunk)
            now = time.monotonic()
            total = state["total_bytes"]
            percent = int(state["done_bytes"] * 100 / total) if total else 100
            if percent != state["last_percent"] or now - state["last_emit"] >= 0.1:
                state["last_percent"] = percent
                state["last_emit"] = now
                _emit(
                    progress,
                    {
                        "percent": min(99, percent),
                        "message": f"正在复制：{src.name}",
                        "files_done": state["done_files"],
                        "files_total": state["total_files"],
                        "bytes_done": state["done_bytes"],
                        "bytes_total": total,
                    },
                )
    try:
        shutil.copystat(src, dst, follow_symlinks=False)
    except OSError:
        pass
    if dst.stat().st_size != size:
        raise OSError(f"复制后大小不一致：{src}（期望 {size}，实际 {dst.stat().st_size}）")
    state["done_files"] += 1
    state["copy_counts"][src] = dst


def _verify_sqlite(path: Path) -> None:
    conn = sqlite3.connect(str(path))
    try:
        check = conn.execute("PRAGMA quick_check").fetchone()
        if not check or str(check[0]).lower() != "ok":
            raise ValueError(f"数据库校验失败：{path}")
    finally:
        conn.close()


def _snapshot(vault_root: str | Path, dest_root: str | Path, mode: str, progress=None) -> dict:
    if mode not in ("export", "transfer"):
        raise ValueError(f"未知模式：{mode}")
    src, dst = validate_target(vault_root, dest_root)
    db_pairs = _db_targets(mode)
    created_dest = not dst.exists()
    dst.mkdir(parents=True, exist_ok=True)
    try:
        # 先固定数据库快照，再按快照里的 assets 清单复制文件：期间后台新入库的文件
        # 不会进入目标（不在快照里），从而避免"数据库有记录但文件没复制"或孤儿文件。
        for db_src_rel, db_dst_rel in db_pairs:
            db_src = src / db_src_rel
            if not db_src.is_file():
                continue
            _emit(
                progress,
                {"percent": 0, "message": f"正在写入数据库快照：{db_src.name}",
                 "files_done": 0, "files_total": 0, "bytes_done": 0, "bytes_total": 0},
            )
            db_dst = dst / db_dst_rel
            _backup_sqlite(db_src, db_dst)
            _verify_sqlite(db_dst)
        catalog_snapshot = dst / ".vault" / "catalog.db"
        library_rels = _snapshot_asset_rels(catalog_snapshot) if catalog_snapshot.is_file() else None
        entries = _collect_entries(src, mode, library_rels=library_rels)
        total_bytes = sum(size for _src, _rel, size in entries)
        _check_free_space(dst, total_bytes)
        state = {
            "total_bytes": total_bytes,
            "total_files": len(entries),
            "done_bytes": 0,
            "done_files": 0,
            "last_percent": -1,
            "last_emit": 0.0,
            "copy_counts": {},
        }
        for index, (item_src, rel, size) in enumerate(entries, start=1):
            state["done_files"] = index - 1
            _copy_file(item_src, dst / rel, size, progress=progress, state=state)
        for file_src, file_dst in state["copy_counts"].items():
            if not file_dst.is_file() or file_dst.stat().st_size != file_src.stat().st_size:
                raise OSError(f"校验失败，目标文件不完整：{file_dst}")
        _emit(
            progress,
            {
                "percent": 100,
                "message": "复制完成，正在收尾…",
                "files_done": len(entries),
                "files_total": len(entries),
                "bytes_done": total_bytes,
                "bytes_total": total_bytes,
            },
        )
        return {
            "mode": mode,
            "dest": str(dst),
            "files": len(entries),
            "bytes": total_bytes,
            "databases": [rel for _src_rel, rel in db_pairs if (dst / rel).is_file()],
        }
    except Exception:
        if created_dest:
            shutil.rmtree(dst, ignore_errors=True)
        else:
            for child in list(dst.iterdir()):
                try:
                    if child.is_dir():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
                except OSError:
                    pass
        raise


def export_library(vault_root: str | Path, dest_root: str | Path, *, progress=None) -> dict:
    """导出内容库到空目录：媒体文件 + 目录数据库 + 封面/缩略图等库内元数据；不含下载与账号数据。"""
    return _snapshot(vault_root, dest_root, "export", progress=progress)


def transfer_library(vault_root: str | Path, dest_root: str | Path, *, progress=None) -> dict:
    """转移库到空目录：导出内容 + 下载任务/订阅数据库、B 站 Cookie 与 DPAPI 凭据。"""
    return _snapshot(vault_root, dest_root, "transfer", progress=progress)
