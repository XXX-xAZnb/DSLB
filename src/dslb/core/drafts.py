"""导入草稿：弹窗编辑后的待入库条目。"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class ItemDraft:
    title: str
    kind: str
    tags: list[str] = field(default_factory=list)
    files: list[tuple[Path, str]] = field(default_factory=list)
    creator: str = ""
    description: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
    # 仅界面展示/建议用，入库 payload 不需要：
    detected_summary: str = ""
    detected_family: str = ""
    warning: str = ""
    is_folder: bool = False

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "kind": self.kind,
            "tags": list(self.tags),
            "creator": self.creator,
            "description": self.description,
            "meta": dict(self.meta),
            "files": [[str(p), rel] for p, rel in self.files],
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ItemDraft":
        files: list[tuple[Path, str]] = []
        for entry in data.get("files", []):
            if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                files.append((Path(entry[0]), str(entry[1])))
            elif isinstance(entry, str):
                files.append((Path(entry), Path(entry).name))
        return cls(
            title=str(data.get("title", "")),
            kind=str(data.get("kind", "docs")),
            tags=[str(t) for t in data.get("tags", [])],
            files=files,
            creator=str(data.get("creator", "")),
            description=str(data.get("description", "")),
            meta=dict(data.get("meta", {}) or {}),
        )
