"""复制收纳入库：只读源文件、复制进受管库、SHA-256 去重、原子落盘。"""
from __future__ import annotations

import hashlib
import os
import shutil
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Callable

from .catalog import Catalog, generate_item_id
from .detect import probe_file
from .drafts import ItemDraft
from .kinds import (
    SUPPORTED_EXT,
    asset_kind_for_name,
    guess_kind_for_name,
    guess_kind_for_paths,
)
from .metadata import extract_metadata
from .shell import unique_rel

CHUNK = 1024 * 1024
_SKIP_NAMES = {"thumbs.db", "desktop.ini", "ehthumbs.db", ".ds_store"}


def sha256_file(path: str | Path, *, progress: Callable[[int], None] | None = None) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(CHUNK)
            if not block:
                break
            h.update(block)
            if progress is not None:
                progress(len(block))
    return h.hexdigest()


@dataclass
class ImportOutcome:
    status: str  # copied | duplicate | error
    source: str
    item_id: str | None = None
    asset_id: int | None = None
    rel_path: str | None = None
    message: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ImportReport:
    outcomes: list[ImportOutcome] = field(default_factory=list)

    @property
    def copied(self) -> list[ImportOutcome]:
        return [o for o in self.outcomes if o.status == "copied"]

    @property
    def duplicates(self) -> list[ImportOutcome]:
        return [o for o in self.outcomes if o.status == "duplicate"]

    @property
    def errors(self) -> list[ImportOutcome]:
        return [o for o in self.outcomes if o.status == "error"]

    @property
    def item_ids(self) -> list[str]:
        seen: list[str] = []
        for o in self.copied:
            if o.item_id and o.item_id not in seen:
                seen.append(o.item_id)
        return seen

    def extend(self, other: "ImportReport") -> None:
        self.outcomes.extend(other.outcomes)

    def to_dict(self) -> dict:
        return {
            "copied": len(self.copied),
            "duplicates": len(self.duplicates),
            "errors": len(self.errors),
            "item_ids": self.item_ids,
            "outcomes": [o.to_dict() for o in self.outcomes],
        }


def _skip_in_folder(folder: Path, path: Path) -> bool:
    """文件夹导入时：跳过隐藏/系统文件与不支持的扩展名。"""
    try:
        rel = path.relative_to(folder)
    except ValueError:
        return True
    for part in rel.parts:
        if part.startswith(".") or part == "__MACOSX" or part.lower() in _SKIP_NAMES:
            return True
    return path.suffix.lower() not in SUPPORTED_EXT


class ImportService:
    def __init__(
        self,
        catalog: Catalog,
        vault_root: str | Path,
        *,
        progress: Callable[[dict], None] | None = None,
    ):
        self.catalog = catalog
        self.vault_root = Path(vault_root)
        self._progress = progress
        self._prog_files_total = 0
        self._prog_files_done = 0
        self._prog_bytes_done = 0
        self._prog_bytes_total = 0
        self._prog_last_percent = -1
        self._prog_message = ""

    # ------------------------------------------------------------- progress
    def _emit_progress(self, message: str | None = None, percent: int | None = None, *, force: bool = False) -> None:
        if self._progress is None:
            return
        if message is not None:
            self._prog_message = message
        if percent is None:
            percent = min(99, int(self._prog_bytes_done * 100 / max(1, self._prog_bytes_total)))
        percent = max(0, min(100, int(percent)))
        if not force and percent == self._prog_last_percent:
            return
        self._prog_last_percent = percent
        payload = {
            "percent": percent,
            "message": self._prog_message,
            "files_done": self._prog_files_done,
            "files_total": self._prog_files_total,
            "bytes_done": self._prog_bytes_done,
            "bytes_total": self._prog_bytes_total,
        }
        try:
            self._progress(payload)
        except Exception:
            pass

    def _prog_add_bytes(self, n: int) -> None:
        if self._progress is None:
            return
        self._prog_bytes_done += int(n)
        self._emit_progress()

    def _prog_init_totals(self, pairs: list[tuple[Path, str]]) -> None:
        if self._progress is None or self._prog_files_total > 0:
            return
        self._prog_files_total = len(pairs)
        total = 0
        for src, _rel in pairs:
            try:
                total += src.stat().st_size
            except OSError:
                pass
        self._prog_bytes_total = 2 * max(1, total)  # 校验读取 + 复制写出各计一遍
        self._emit_progress("准备导入…", 0, force=True)

    def _prog_finish_file(self, message: str | None = None) -> None:
        if self._progress is None:
            return
        self._prog_files_done += 1
        self._emit_progress(message, force=True)

    # ------------------------------------------------------------- public API
    def _is_valid_kind(self, kind: str | None) -> bool:
        return bool(kind) and self.catalog.get_category(str(kind)) is not None

    def import_paths(
        self, paths: list[str | Path], *, kind: str | None = None, title: str | None = None
    ) -> ImportReport:
        report = ImportReport()
        items = [Path(p) for p in paths]
        single = len(items) == 1
        for p in items:
            if p.is_dir():
                report.extend(self.import_folder(p, kind=kind, title=title if single else None))
            elif p.is_file():
                report.extend(self._import_single(p, kind=kind, title=title if single else None))
            else:
                report.outcomes.append(ImportOutcome("error", str(p), message="路径不存在"))
        return report

    def import_folder(
        self, folder: str | Path, *, kind: str | None = None, title: str | None = None
    ) -> ImportReport:
        report = ImportReport()
        folder = Path(folder)
        if kind is not None and not self._is_valid_kind(kind):
            report.outcomes.append(ImportOutcome("error", str(folder), message=f"未知内容分类: {kind}"))
            return report
        files = [
            p
            for p in sorted(folder.rglob("*"))
            if p.is_file() and not _skip_in_folder(folder, p)
        ]
        if not files:
            report.outcomes.append(
                ImportOutcome("error", str(folder), message="文件夹里没有可导入的支持格式文件")
            )
            return report
        resolved_kind = kind or guess_kind_for_paths([p.name for p in files])
        if resolved_kind is None or not self._is_valid_kind(resolved_kind):
            report.outcomes.append(
                ImportOutcome("error", str(folder), message="无法自动识别内容类型，请指定类型")
            )
            return report
        pairs = [(p, p.relative_to(folder).as_posix()) for p in files]
        return self._import_item(
            pairs, resolved_kind, title or folder.name, report=report, source_label=str(folder)
        )

    def import_files_grouped(
        self,
        paths: list[str | Path],
        *,
        kind: str | None = None,
        title: str | None = None,
    ) -> ImportReport:
        """多个文件作为同一作品导入（例如同一部番的多集/整张专辑）。"""
        report = ImportReport()
        files = [Path(p) for p in paths]
        if not files:
            report.outcomes.append(ImportOutcome("error", "", message="没有选择文件"))
            return report
        for p in files:
            if not p.is_file():
                report.outcomes.append(ImportOutcome("error", str(p), message="文件不存在"))
        files = [p for p in files if p.is_file()]
        if not files:
            return report
        resolved_kind = kind or guess_kind_for_paths([p.name for p in files])
        if resolved_kind is None or not self._is_valid_kind(resolved_kind):
            report.outcomes.append(
                ImportOutcome("error", str(files[0]), message="无法自动识别内容类型，请指定类型")
            )
            return report
        meta: dict = {}
        if len(files) == 1:
            meta = extract_metadata(files[0])
        resolved_title = title or meta.get("title") or files[0].stem
        pairs = [(p, p.name) for p in files]
        return self._import_item(
            pairs,
            resolved_kind,
            resolved_title,
            report=report,
            creator=meta.get("creator", ""),
            description=meta.get("description", ""),
            meta=meta,
            source_label=str(files[0].parent),
        )

    def import_drafts(self, drafts: list[ItemDraft | dict]) -> ImportReport:
        """按导入弹窗确认的草稿入库：每个草稿 = 一个条目（分类、标题、标签、文件列表）。"""
        report = ImportReport()
        items = [raw if isinstance(raw, ItemDraft) else ItemDraft.from_dict(raw) for raw in drafts]
        if self._progress is not None:
            all_pairs = [(Path(p), rel) for d in items for p, rel in d.files]
            self._prog_files_total = len(all_pairs)
            self._prog_files_done = 0
            self._prog_bytes_done = 0
            total_src = 0
            for src, _rel in all_pairs:
                try:
                    total_src += src.stat().st_size
                except OSError:
                    pass
            self._prog_bytes_total = 2 * max(1, total_src)
            self._prog_last_percent = -1
            self._emit_progress("准备导入…", 0, force=True)
        for draft in items:
            if not self._is_valid_kind(draft.kind):
                report.outcomes.append(
                    ImportOutcome("error", "", message=f"未知内容分类: {draft.kind}")
                )
                continue
            pairs = [(Path(p), rel) for p, rel in draft.files]
            if not pairs:
                report.outcomes.append(
                    ImportOutcome("error", draft.title, message="条目没有可导入的文件")
                )
                continue
            self._import_item(
                pairs,
                draft.kind,
                draft.title,
                report=report,
                creator=draft.creator,
                description=draft.description,
                meta=draft.meta,
                tags=draft.tags,
                source_label=draft.title,
            )
        if self._progress is not None:
            self._prog_files_done = self._prog_files_total
            self._emit_progress("导入完成", 100, force=True)
        return report

    # ---------------------------------------------------------------- private
    def _import_single(
        self, path: Path, *, kind: str | None = None, title: str | None = None
    ) -> ImportReport:
        report = ImportReport()
        resolved_kind = kind or guess_kind_for_name(path.name)
        if resolved_kind is None or not self._is_valid_kind(resolved_kind):
            report.outcomes.append(
                ImportOutcome("error", str(path), message="无法自动识别内容类型，请指定类型")
            )
            return report
        meta = extract_metadata(path)
        resolved_title = title or meta.get("title") or path.stem
        return self._import_item(
            [(path, path.name)],
            resolved_kind,
            resolved_title,
            report=report,
            creator=meta.get("creator", ""),
            description=meta.get("description", ""),
            meta=meta,
            source_label=str(path),
        )

    def _import_item(
        self,
        pairs: list[tuple[Path, str]],
        kind: str,
        title: str,
        *,
        report: ImportReport | None = None,
        creator: str = "",
        description: str = "",
        meta: dict | None = None,
        tags: list[str] | None = None,
        source_label: str = "",
    ) -> ImportReport:
        report = report or ImportReport()
        self._prog_init_totals(pairs)
        pending: list[tuple[Path, str, str]] = []
        seen_hashes: dict[str, str] = {}
        hash_errors = 0
        idx = self._prog_files_done
        for src, rel_name in pairs:
            self._emit_progress(
                f"正在校验并去重（{idx + 1}/{self._prog_files_total}）：{src.name}", force=True
            )
            try:
                sha = sha256_file(src, progress=self._prog_add_bytes)
            except OSError as exc:
                report.outcomes.append(
                    ImportOutcome("error", str(src), message=f"读取失败: {exc}")
                )
                hash_errors += 1
                idx += 1
                self._prog_finish_file()
                continue
            existing = self.catalog.find_asset_by_sha(sha)
            if existing is not None:
                report.outcomes.append(
                    ImportOutcome(
                        "duplicate",
                        str(src),
                        item_id=existing["item_id"],
                        asset_id=existing["id"],
                        rel_path=existing["rel_path"],
                        message=f"内容已存在：{existing.get('item_title', '')}",
                    )
                )
                idx += 1
                self._prog_finish_file()
                continue
            if sha in seen_hashes:
                report.outcomes.append(
                    ImportOutcome(
                        "duplicate",
                        str(src),
                        message=f"与本次导入中的 {seen_hashes[sha]} 内容相同",
                    )
                )
                idx += 1
                self._prog_finish_file()
                continue
            seen_hashes[sha] = src.name
            pending.append((src, rel_name, sha))
            idx += 1

        if not pending:
            return report
        if hash_errors:
            # 同一条目有一个文件读取失败时不创建半成品条目；重试时整条目一次导入。
            for src, _rel_name, _sha in pending:
                report.outcomes.append(
                    ImportOutcome("error", str(src), message="同一条目其他文件读取失败，未导入")
                )
                self._prog_finish_file()
            return report

        item_id = generate_item_id(kind)
        try:
            self.catalog.create_item(
                kind,
                title,
                creator=creator,
                description=description,
                meta=meta,
                item_id=item_id,
            )
            if tags:
                self.catalog.set_item_tags(item_id, tags)
        except Exception as exc:  # 创建阶段失败不应留下空条目
            try:
                self.catalog.delete_item(item_id)
            except Exception:
                pass
            report.outcomes.append(
                ImportOutcome("error", source_label or title, message=f"创建条目失败: {exc}")
            )
            return report
        used: set[str] = set()
        copied_paths: list[Path] = []
        item_outcomes: list[ImportOutcome] = []
        failed_at = -1
        for pos, (src, rel_name, sha) in enumerate(pending):
            rel_inside = unique_rel(PurePosixPath(rel_name).as_posix(), used)
            rel_path = f"library/{kind}/{item_id}/{rel_inside}"
            target = self.vault_root.joinpath(*PurePosixPath(rel_path).parts)
            self._emit_progress(
                f"正在复制（{self._prog_files_done + 1}/{max(1, self._prog_files_total)}）：{src.name}",
                force=True,
            )
            try:
                size, mtime_ns = self._copy_file(src, rel_path, progress=self._prog_add_bytes)
                probe = probe_file(src)
                ak = probe.asset_kind if probe.asset_kind != "other" else asset_kind_for_name(src.name)
                role = "subtitle" if ak == "subtitle" else ("image" if ak == "image" else "main")
                file_meta = dict(probe.meta)
                embedded = extract_metadata(src)
                if embedded:
                    for key, value in embedded.items():
                        file_meta.setdefault(key, value)
                    file_meta.setdefault("embedded", embedded)
                if probe.warning:
                    file_meta["probe_warning"] = probe.warning
                asset_id = self.catalog.add_asset(
                    item_id,
                    role=role,
                    kind=ak,
                    rel_path=rel_path,
                    original_name=src.name,
                    format=src.suffix.lower().lstrip("."),
                    size=size,
                    sha256=sha,
                    mtime_ns=mtime_ns,
                    meta=file_meta,
                )
            except Exception as exc:  # 复制/探测/写目录任一失败都回滚整条目
                self._safe_unlink(target)
                report.outcomes.append(
                    ImportOutcome("error", str(src), item_id=item_id, message=f"导入失败: {exc}")
                )
                self._prog_finish_file()
                failed_at = pos
                break
            copied_paths.append(target)
            item_outcomes.append(
                ImportOutcome(
                    "copied",
                    str(src),
                    item_id=item_id,
                    asset_id=asset_id,
                    rel_path=rel_path,
                    message="",
                )
            )
            self._prog_finish_file()
        if failed_at >= 0:
            # 审计 Should 9：一个条目内任一文件失败就回滚已复制文件与条目，
            # 避免留下半成品和重试时拆成两个条目；失败文件与后续文件都报错。
            self._rollback_item(item_id, kind, copied_paths)
            for out in item_outcomes:
                report.outcomes.append(
                    ImportOutcome("error", out.source, message="同一条目其他文件导入失败，已回滚")
                )
            for src, _rel_name, _sha in pending[failed_at + 1:]:
                report.outcomes.append(
                    ImportOutcome("error", str(src), message="同一条目其他文件导入失败，未导入")
                )
                self._prog_finish_file()
            return report
        report.outcomes.extend(item_outcomes)
        return report

    def _rollback_item(self, item_id: str, kind: str, copied_paths: list[Path]) -> None:
        """回滚本次导入新建条目的文件与数据库记录；只删除本方法记录的路径。"""
        for path in copied_paths:
            self._safe_unlink(path)
        try:
            self.catalog.delete_item(item_id)
        except Exception:
            pass
        item_dir = self.vault_root / "library" / kind / item_id
        try:
            root = self.vault_root.resolve()
            resolved = item_dir.resolve()
            if resolved != root and root in resolved.parents:
                shutil.rmtree(resolved, ignore_errors=True)
        except OSError:
            pass

    def _copy_file(
        self, src: Path, rel_path: str, *, progress: Callable[[int], None] | None = None
    ) -> tuple[int, int]:
        """复制到库内（分块复制到 .part 再原子改名，可上报进度），返回 (size, mtime_ns)。"""
        parts = PurePosixPath(rel_path).parts
        target = self.vault_root.joinpath(*parts)
        try:
            target.resolve().relative_to(self.vault_root.resolve())
        except ValueError as exc:  # 防御路径穿越
            raise OSError(f"非法的库内路径: {rel_path}") from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + f".part-{uuid.uuid4().hex[:8]}")
        try:
            with open(src, "rb") as fsrc, open(tmp, "wb") as fdst:
                while True:
                    block = fsrc.read(CHUNK)
                    if not block:
                        break
                    fdst.write(block)
                    if progress is not None:
                        progress(len(block))
            shutil.copystat(src, tmp)
            os.replace(tmp, target)
        except BaseException:
            self._safe_unlink(tmp)
            raise
        st = target.stat()
        return st.st_size, st.st_mtime_ns

    @staticmethod
    def _safe_unlink(path: Path) -> None:
        try:
            path.unlink()
        except OSError:
            pass
