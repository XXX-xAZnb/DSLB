"""阅读器全局偏好：阅读主题、字体/字号、行距、页边距、翻页模式。"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path

from ..config import app_home

THEME_KEYS: tuple[str, ...] = ("day", "sepia", "green", "night")
PAGE_MODES: tuple[str, ...] = ("paged", "scroll")
FONT_SIZE_MIN = 12
FONT_SIZE_MAX = 36
LINE_HEIGHT_MIN = 1.2
LINE_HEIGHT_MAX = 2.4
MARGIN_MIN = 24
MARGIN_MAX = 120


@dataclass
class ReaderPrefs:
    theme: str = "sepia"
    font_family: str = "Microsoft YaHei UI"
    font_size: int = 17
    line_height: float = 1.7
    margin: int = 64
    page_mode: str = "paged"
    click_to_turn: bool = True

    def normalized(self) -> "ReaderPrefs":
        def _clamp_int(value, low: int, high: int, default: int) -> int:
            try:
                return max(low, min(high, int(round(float(value)))))
            except (TypeError, ValueError):
                return default

        def _clamp_float(value, low: float, high: float, default: float) -> float:
            try:
                return max(low, min(high, float(value)))
            except (TypeError, ValueError):
                return default

        return ReaderPrefs(
            theme=self.theme if self.theme in THEME_KEYS else "sepia",
            font_family=str(self.font_family or "").strip() or "Microsoft YaHei UI",
            font_size=_clamp_int(self.font_size, FONT_SIZE_MIN, FONT_SIZE_MAX, 17),
            line_height=round(_clamp_float(self.line_height, LINE_HEIGHT_MIN, LINE_HEIGHT_MAX, 1.7), 2),
            margin=_clamp_int(self.margin, MARGIN_MIN, MARGIN_MAX, 64),
            page_mode=self.page_mode if self.page_mode in PAGE_MODES else "paged",
            click_to_turn=bool(self.click_to_turn),
        )

    def to_dict(self) -> dict:
        return asdict(self.normalized())

    @classmethod
    def from_dict(cls, data: dict | None) -> "ReaderPrefs":
        if not isinstance(data, dict):
            return cls()
        base = cls()
        return cls(
            theme=data.get("theme", base.theme),
            font_family=data.get("font_family", base.font_family),
            font_size=data.get("font_size", base.font_size),
            line_height=data.get("line_height", base.line_height),
            margin=data.get("margin", base.margin),
            page_mode=data.get("page_mode", base.page_mode),
            click_to_turn=data.get("click_to_turn", base.click_to_turn),
        ).normalized()


def reader_prefs_file() -> Path:
    return app_home() / "reader.json"


def load_reader_prefs(path: str | Path | None = None) -> ReaderPrefs:
    target = Path(path) if path is not None else reader_prefs_file()
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return ReaderPrefs()
    return ReaderPrefs.from_dict(data if isinstance(data, dict) else None)


def save_reader_prefs(prefs: ReaderPrefs, path: str | Path | None = None) -> None:
    target = Path(path) if path is not None else reader_prefs_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        tmp.write_text(json.dumps(prefs.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)
    finally:
        try:
            if tmp.exists():
                tmp.unlink()
        except OSError:
            pass
