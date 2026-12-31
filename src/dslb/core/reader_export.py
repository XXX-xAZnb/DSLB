"""阅读标注导出：把本地书签/高亮/批注导出为 Markdown 或 JSON，不改动原书文件。"""
from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from typing import Any

KIND_LABELS = {"highlight": "高亮", "note": "批注", "bookmark": "书签"}
EXPORT_KINDS = ("highlight", "note", "bookmark")


def _fmt_ms(value: Any) -> str:
    try:
        ms = int(value or 0)
    except (TypeError, ValueError):
        return ""
    if ms <= 0:
        return ""
    try:
        return datetime.fromtimestamp(ms / 1000.0).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return ""


def _normalized_rows(annotations: list[dict]) -> list[dict]:
    rows: list[dict] = []
    for a in annotations or []:
        kind = str(a.get("kind") or "")
        if kind not in EXPORT_KINDS:
            continue
        payload = a.get("payload") or {}
        if not isinstance(payload, dict):
            payload = {}
        created = payload.get("created_at") or a.get("created_at") or a.get("updated_at") or 0
        rows.append({
            "id": a.get("id"),
            "kind": kind,
            "quote": str(payload.get("quote") or ""),
            "note": str(payload.get("note") or ""),
            "label": str(payload.get("label") or ""),
            "color": str(payload.get("color") or ""),
            "chapter": str(payload.get("chapter_title") or ""),
            "chapter_index": payload.get("chapter"),
            "line": payload.get("line"),
            "page": payload.get("page"),
            "page_label": str(payload.get("page_label") or ""),
            "percent": payload.get("percent"),
            "created_at": created,
            "created_at_text": _fmt_ms(created),
        })
    return rows


def render_annotations_markdown(title: str, creator: str, annotations: list[dict],
                                exported_at: str | None = None) -> str:
    rows = _normalized_rows(annotations)
    when = exported_at or datetime.now().strftime("%Y-%m-%d %H:%M")
    out: list[str] = [f"# {title or '未命名'} · 阅读标注", ""]
    out.append(f"- 作者：{creator or '未知'}")
    out.append(f"- 导出时间：{when}")
    out.append(f"- 标注数：{len(rows)}")
    out.append("")
    for row in rows:
        kind_label = KIND_LABELS.get(row["kind"], row["kind"])
        heading = f"## {kind_label}"
        if row["chapter"]:
            heading += f" · {row['chapter']}"
        out.append(heading)
        if row["quote"]:
            out.append("")
            for line in row["quote"].splitlines() or [""]:
                out.append(f"> {line}")
        if row["note"]:
            out.append("")
            out.append(f"批注：{row['note']}")
        if row["label"]:
            out.append("")
            out.append(f"标签：{row['label']}")
        meta: list[str] = []
        if row["kind"] == "highlight" and row["color"]:
            color_label = {"yellow": "黄色", "green": "绿色", "blue": "蓝色", "pink": "粉色"}.get(row["color"], row["color"])
            meta.append(f"颜色：{color_label}")
        if row["percent"] is not None:
            try:
                meta.append(f"位置：{int(float(row['percent']) + 0.5)}%")
            except (TypeError, ValueError, OverflowError):
                pass
        if row["created_at_text"]:
            meta.append(f"时间：{row['created_at_text']}")
        if meta:
            out.append("")
            out.append(" · ".join(meta))
        out.append("")
        out.append("---")
        out.append("")
    if not rows:
        out.append("暂无标注。")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def render_annotations_json(title: str, creator: str, annotations: list[dict],
                            exported_at: str | None = None) -> str:
    rows = _normalized_rows(annotations)
    when = exported_at or datetime.now().strftime("%Y-%m-%d %H:%M")
    data = {
        "title": title or "未命名",
        "creator": creator or "",
        "exported_at": when,
        "count": len(rows),
        "annotations": rows,
    }
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def default_export_filename(title: str, suffix: str = ".md") -> str:
    safe = "".join("_" if ch in '\\/:*?"<>|' else ch for ch in str(title or "")).strip(" .")
    if not safe:
        safe = "阅读标注"
    return f"{safe}-标注{suffix}"


def write_annotations_export(path: str | Path, title: str, creator: str,
                             annotations: list[dict]) -> Path:
    target = Path(path)
    if target.suffix.lower() != ".json":
        if not target.suffix:
            target = target.with_suffix(".md")
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.suffix.lower() == ".json":
        content = render_annotations_json(title, creator, annotations)
    else:
        content = render_annotations_markdown(title, creator, annotations)
    target.write_text(content, encoding="utf-8")
    return target
