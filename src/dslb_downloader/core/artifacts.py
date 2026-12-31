"""整理层（批次 4 / 0.5.0）：把下载完成的任务产物整理成 handoff draft。

默认策略（轻量，够番剧直下用）：
- 一个任务 → 一个 draft（交接一个 item）；
- 收集任务暂存目录下全部主产物（递归），忽略下载器辅助文件（.torrent/.part/.aria2/.dxl）
  与系统/隐藏垃圾文件（Thumbs.db、desktop.ini、.DS_Store、点开头文件/目录）；
- 相对名按 handoff 规则清洗，保留子目录层级；清洗后重名（大小写不敏感）自动加 (2)、(3)……；
- 不做重命名模板与 CBZ/EPUB 打包：番剧等直下文件原样交接；打包留给漫画/小说批次按需加；
- 标题取任务标题（空则任务 id），kind 走 media_type → DSLB kind（task.target_kind 可覆盖），
  tags 取任务标签，meta 只放来源/任务/订阅等标量，source_url 经 redact_url 脱敏。
"""
from __future__ import annotations

from pathlib import Path, PurePosixPath
from typing import Any, Iterable

from .handoff import MAX_REL_SEGMENT_LEN, make_draft, sanitize_rel_name
from .kinds import draft_kind_and_meta
from .models import DownloadTask
from .redact import redact_url

# 下载器辅助文件后缀（与 UI `classify_files` 共用同一份定义）。
SIDECAR_SUFFIXES: tuple[str, ...] = (".torrent", ".part", ".aria2", ".dxl")
IGNORED_NAMES: frozenset[str] = frozenset({"thumbs.db", "desktop.ini", ".ds_store"})


class ArtifactError(ValueError):
    """整理/导出失败（没有可交接产物、路径越界、产物不可读等）。"""


def is_ignored_artifact(name: str) -> bool:
    """是否为不应进入交接的辅助/垃圾文件名（只看文件名，不看完整路径）。"""
    lowered = str(name or "").casefold()
    if not lowered:
        return True
    if lowered in IGNORED_NAMES or lowered.startswith("."):
        return True
    return lowered.endswith(SIDECAR_SUFFIXES)


def collect_task_files(task_dir: Path) -> list[Path]:
    """递归列出任务目录下可交接的主产物（绝对路径，稳定排序；忽略辅助与隐藏文件）。"""
    root = Path(task_dir).resolve()
    rows: list[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        parts = path.relative_to(root).parts
        if any(is_ignored_artifact(part) for part in parts):
            continue
        rows.append(path)
    return rows


def _unique_rel_name(rel: str, used: set[str]) -> str:
    """清洗后的相对名若与已用名冲突（大小写不敏感），在文件名里追加 (2)、(3)……"""
    candidate = rel
    if candidate.casefold() not in used:
        return candidate
    posix = PurePosixPath(rel)
    parent = "" if str(posix.parent) == "." else str(posix.parent)
    stem, suffix = posix.stem, posix.suffix
    for index in range(2, 1000):
        tag = f" ({index})"
        room = max(1, MAX_REL_SEGMENT_LEN - len(tag) - len(suffix))
        name = stem[:room].rstrip(" .") + tag + suffix
        raw = f"{parent}/{name}" if parent else name
        candidate = sanitize_rel_name(raw)
        if candidate.casefold() not in used:
            return candidate
    raise ArtifactError(f"无法为产物文件生成不冲突的相对名：{rel}")


class DownloadArtifactBuilder:
    """默认 ArtifactBuilder：把已完成任务的主产物变成一个 draft。"""

    def select_files(
        self, task: DownloadTask, downloaded_paths: Iterable[str | Path]
    ) -> list[Path]:
        """过滤掉辅助/垃圾文件；校验剩余文件真实存在、可读且（若给了 staging_dir）在任务目录内。"""
        base = Path(task.staging_dir).resolve() if task.staging_dir else None
        rows: list[Path] = []
        for raw in downloaded_paths:
            path = Path(raw)
            if is_ignored_artifact(path.name):
                continue
            resolved = path.resolve()
            if base is not None and resolved != base and base not in resolved.parents:
                raise ArtifactError(f"产物文件不在任务暂存目录内：{raw}")
            if not resolved.is_file():
                raise ArtifactError(f"产物文件不存在或不是普通文件：{raw}")
            rows.append(resolved)
        rows.sort(key=lambda p: str(p).casefold())
        return rows

    def build(
        self, task: DownloadTask, downloaded_paths: Iterable[str | Path]
    ) -> list[dict[str, Any]]:
        files = self.select_files(task, downloaded_paths)
        if not files:
            raise ArtifactError("任务没有可交接的产物文件（只有下载器辅助文件或目录里没有主产物）")
        base = Path(task.staging_dir).resolve() if task.staging_dir else None
        used: set[str] = set()
        entries: list[list[str]] = []
        for path in files:
            if base is not None and (path == base or base in path.parents):
                raw_rel = path.relative_to(base).as_posix()
            else:
                raw_rel = path.name
            rel = sanitize_rel_name(raw_rel)
            rel = _unique_rel_name(rel, used)
            used.add(rel.casefold())
            entries.append([str(path), rel])

        meta: dict[str, Any] = {
            "origin": "download",
            "task_id": task.id,
            "backend": task.backend,
            "media_type": task.media_type,
            "source_url": redact_url(task.source_url) if task.source_url else "",
        }
        if task.subscription_id is not None:
            meta["subscription_id"] = task.subscription_id
        if task.entry_id is not None:
            meta["entry_id"] = task.entry_id
        if task.finished_at_ms is not None:
            meta["finished_at_ms"] = task.finished_at_ms
        raw_task_meta = task.meta if isinstance(task.meta, dict) else {}
        video_info = raw_task_meta.get("video_info")
        creator = ""
        description = ""
        extra_tags: list[str] = []
        if isinstance(video_info, dict) and video_info:
            creator = str(video_info.get("author") or "")
            description = str(video_info.get("description") or "")
            for tag in video_info.get("tags") or []:
                text = str(tag or "").strip()
                if text and text.casefold() not in {t.casefold() for t in extra_tags}:
                    extra_tags.append(text)
            meta["video_info"] = video_info
        download_result = raw_task_meta.get("download_result")
        if isinstance(download_result, dict) and download_result:
            meta["download_result"] = download_result
        tags: list[str] = []
        seen_tags: set[str] = set()
        for tag in [*(task.tags or []), *extra_tags]:
            text = str(tag or "").strip()
            if not text or text in seen_tags:
                continue
            seen_tags.add(text)
            tags.append(text)
        kind, meta = draft_kind_and_meta(
            task.media_type, override=(task.target_kind or None), meta=meta
        )
        title = (task.title or "").strip() or task.id
        draft = make_draft(
            title=title,
            kind=kind,
            files=entries,
            tags=tags,
            creator=creator,
            description=description,
            meta=meta,
        )
        return [draft]


__all__ = [
    "ArtifactError",
    "DownloadArtifactBuilder",
    "IGNORED_NAMES",
    "SIDECAR_SUFFIXES",
    "collect_task_files",
    "is_ignored_artifact",
]
