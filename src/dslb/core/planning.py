"""把用户选择的路径整理成待确认的导入草稿（探测基础信息 + 建议分类/标签）。"""
from __future__ import annotations

from pathlib import Path
from typing import Callable

from .detect import filename_tag_hints, probe_file
from .drafts import ItemDraft
from .importer import _skip_in_folder
from .kinds import (
    ALLOWED_FAMILIES,
    KINDS,
    guess_kind_for_name,
    guess_kind_for_paths,
    quick_family_for_name,
)
from .metadata import extract_metadata
from .tag_presets import match_preset, normalize_tag_list, preset_names_for, preset_name_set


def _filtered_tags(suggested: list[str], kind: str) -> list[str]:
    names = preset_names_for(kind)
    out: list[str] = []
    for tag in suggested or []:
        matched = match_preset(tag, names)
        if matched:
            out.append(matched)
    return normalize_tag_list(out)


def _pick_primary(files: list[Path], kind: str) -> Path:
    allowed = ALLOWED_FAMILIES.get(kind, set())
    for f in files:
        if quick_family_for_name(f.name) in allowed:
            return f
    return files[0]


def plan_candidates(
    paths: list[str | Path],
    *,
    progress: Callable[[dict], None] | None = None,
) -> tuple[list[ItemDraft], list[str]]:
    """扫描选择：文件夹=一个条目、零散文件=各自条目；返回 (草稿列表, 跳过/错误提示列表)。

    progress（可选）：每识别一个文件回调 {percent,message,done,total}，供模态读条窗口显示。
    """
    drafts: list[ItemDraft] = []
    errors: list[str] = []

    # 先预展开文件数量，让进度条总量确定（不逐个读文件内容）
    tasks: list[tuple[Path, list[Path] | None, str | None]] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            try:
                files = [f for f in sorted(p.rglob("*")) if f.is_file() and not _skip_in_folder(p, f)]
            except OSError as exc:
                tasks.append((p, None, f"{p.name}：无法读取文件夹（{exc}）"))
                continue
            tasks.append((p, files, None))
        elif p.is_file():
            tasks.append((p, [p], None))
        else:
            tasks.append((p, None, f"{p}：路径不存在或不可访问"))
    total_steps = sum(max(1, len(files)) if files is not None else 1 for _p, files, _err in tasks) or 1
    done_steps = 0
    last_percent = -1

    def _emit(message: str, *, force: bool = False) -> None:
        nonlocal last_percent
        if progress is None:
            return
        percent = min(100, int(done_steps * 100 / total_steps))
        if not force and percent == last_percent:
            return
        last_percent = percent
        try:
            progress(
                {
                    "percent": percent,
                    "message": message,
                    "done": done_steps,
                    "total": total_steps,
                }
            )
        except Exception:
            pass

    _emit("准备扫描所选文件…", force=True)
    for p, files, task_error in tasks:
        if task_error is not None:
            errors.append(task_error)
            done_steps += 1
            _emit(f"跳过：{p.name}")
            continue
        if p.is_dir() and not files:
            errors.append(f"{p.name}：文件夹里没有可导入的支持格式文件")
            done_steps += 1
            _emit(f"跳过：{p.name}")
            continue
        if p.is_dir() and files:
            kind = guess_kind_for_paths([f.name for f in files]) or "docs"
            if kind not in KINDS:
                kind = "docs"
            primary = _pick_primary(files, kind)
            probe = probe_file(primary)
            meta = extract_metadata(primary)
            hint_tags: list[str] = []
            for f in files:
                _emit(f"正在识别文件（{done_steps + 1}/{total_steps}）：{f.name}")
                hint_tags.extend(filename_tag_hints(f.name, kind))
                done_steps += 1
            tags = _filtered_tags(hint_tags or probe.suggested_tags, kind)
            summary = probe.summary
            if len(files) > 1:
                summary = f"{summary} · 共 {len(files)} 个文件"
            drafts.append(
                ItemDraft(
                    title=p.name or "未命名",
                    kind=kind,
                    tags=tags,
                    files=[(f, f.relative_to(p).as_posix()) for f in files],
                    creator=meta.get("creator", ""),
                    description=meta.get("description", ""),
                    meta=meta,
                    detected_summary=summary,
                    detected_family=probe.family,
                    warning=probe.warning,
                    is_folder=True,
                )
            )
            _emit(f"已识别文件夹：{p.name}（{len(files)} 个文件）", force=True)
        else:
            _emit(f"正在识别文件（{done_steps + 1}/{total_steps}）：{p.name}")
            probe = probe_file(p)
            kind = probe.suggested_kind or guess_kind_for_name(p.name) or "docs"
            if kind not in KINDS:
                kind = "docs"
            meta = extract_metadata(p)
            title = meta.get("title") or p.stem
            tags = _filtered_tags(probe.suggested_tags, kind)
            drafts.append(
                ItemDraft(
                    title=title,
                    kind=kind,
                    tags=tags,
                    files=[(p, p.name)],
                    creator=meta.get("creator", ""),
                    description=meta.get("description", ""),
                    meta=meta,
                    detected_summary=probe.summary,
                    detected_family=probe.family,
                    warning=probe.warning,
                    is_folder=False,
                )
            )
            done_steps += 1
            _emit(f"已识别：{p.name}", force=True)
    if progress is not None:
        try:
            progress({"percent": 100, "message": "扫描完成", "done": total_steps, "total": total_steps})
        except Exception:
            pass
    return drafts, errors
