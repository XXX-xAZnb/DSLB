"""条目表格模型与显示格式化。"""
from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QAbstractListModel, QAbstractTableModel, QModelIndex, Qt
from PySide6.QtGui import QIcon

from ..core.kinds import KINDS

COLUMNS = ("标题", "类型", "文件", "大小", "作者", "进度", "入库时间")
PROGRESS_COLUMN = 5


def format_size(n: int | float) -> str:
    value = float(n or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def format_ms(ts_ms: int | float | None) -> str:
    if not ts_ms:
        return "—"
    try:
        return datetime.fromtimestamp(float(ts_ms) / 1000.0).strftime("%Y-%m-%d %H:%M")
    except (OverflowError, OSError, ValueError):
        return "—"


def progress_percent(row: dict) -> float:
    try:
        return max(0.0, min(100.0, float(row.get("progress_percent") or 0.0)))
    except (TypeError, ValueError):
        return 0.0


def progress_is_finished(row: dict) -> bool:
    if not row:
        return False
    if row.get("progress_asset_id") is None and row.get("last_played_at") is None and not progress_percent(row):
        return False
    try:
        return bool(int(row.get("progress_finished") or 0)) or progress_percent(row) >= 99.0
    except (TypeError, ValueError):
        return progress_percent(row) >= 99.0


def progress_is_started(row: dict) -> bool:
    if progress_is_finished(row):
        return False
    try:
        pos = float(row.get("progress_position") or 0.0)
    except (TypeError, ValueError):
        pos = 0.0
    return pos > 0 or progress_percent(row) > 0


def progress_label(row: dict) -> str:
    """进度列/列表文案：已看完 > 百分比 > 进行中（仅位置无百分比）> —。"""
    if progress_is_finished(row):
        return "已看完"
    if not progress_is_started(row):
        return "—"
    pct = progress_percent(row)
    if pct > 0:
        if pct < 0.5:
            return "<1%"
        return f"{int(round(pct))}%"
    return "进行中"


class LibraryTableModel(QAbstractTableModel):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list[dict] = []
        self._kind_labels: dict[str, str] = dict(KINDS)
        self._icons: dict[str, QIcon] = {}
        self._show_progress = False

    def set_show_progress(self, show: bool) -> None:
        self._show_progress = bool(show)
        if self._rows:
            self.dataChanged.emit(
                self.index(0, 0), self.index(len(self._rows) - 1, len(COLUMNS) - 1),
                [Qt.ItemDataRole.ToolTipRole],
            )

    def set_kind_labels(self, labels: dict[str, str]) -> None:
        self._kind_labels = dict(labels)

    def set_icons(self, icons: dict[str, QIcon]) -> None:
        self._icons = dict(icons)
        if self._rows:
            self.dataChanged.emit(
                self.index(0, 0), self.index(len(self._rows) - 1, 0), [Qt.ItemDataRole.DecorationRole]
            )

    def set_items(self, items: list[dict]) -> None:
        self.beginResetModel()
        self._rows = list(items)
        self.endResetModel()

    def append_items(self, items: list[dict]) -> None:
        """增量追加一批条目，不重置已有行/选中/滚动位置（大库滚动加载用）。"""
        rows = list(items or [])
        if not rows:
            return
        start = len(self._rows)
        self.beginInsertRows(QModelIndex(), start, start + len(rows) - 1)
        self._rows.extend(rows)
        self.endInsertRows()

    def set_icon(self, item_id: str, icon: QIcon) -> None:
        self.set_icons_batch({item_id: icon})

    def set_icons_batch(self, icons: dict[str, QIcon], *, emit: bool = True) -> None:
        """批量替换若干条目图标：更新字典后只发一次覆盖区间的 dataChanged，避免逐行刷新卡顿。"""
        if not icons:
            return
        self._icons.update(icons)
        if not emit:
            return
        rows = [r for r, data in enumerate(self._rows) if data.get("id") in icons]
        if rows:
            self.dataChanged.emit(
                self.index(min(rows), 0), self.index(max(rows), 0), [Qt.ItemDataRole.DecorationRole]
            )

    def row_at(self, row: int) -> dict | None:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        if parent.isValid():
            return 0
        return len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        if parent.isValid():
            return 0
        return len(COLUMNS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole):  # noqa: N802
        if role == Qt.ItemDataRole.DisplayRole and orientation == Qt.Orientation.Horizontal:
            if 0 <= section < len(COLUMNS):
                return COLUMNS[section]
        return None

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid():
            return None
        row = self._rows[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == 0:
                return row.get("title", "")
            if col == 1:
                return self._kind_labels.get(row.get("kind", ""), row.get("kind", ""))
            if col == 2:
                return int(row.get("asset_count") or 0)
            if col == 3:
                return format_size(row.get("total_size") or 0)
            if col == 4:
                return row.get("creator") or "—"
            if col == 5:
                return progress_label(row)
            if col == 6:
                return format_ms(row.get("created_at"))
        if role == Qt.ItemDataRole.DecorationRole and col == 0:
            return self._icons.get(row.get("id", ""))
        if role == Qt.ItemDataRole.TextAlignmentRole and col in (2, 5):
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.UserRole:
            return row
        if role == Qt.ItemDataRole.ToolTipRole:
            prog = progress_label(row)
            fav = "已收藏" if int(row.get("favorite") or 0) else "未收藏"
            base = f"{row.get('title', '')}\n{row.get('id', '')} · {fav}"
            if not self._show_progress:
                return base
            tail = f"进度：{prog}" if prog != "—" else "进度：未开始"
            return f"{base} · {tail}"
        return None


class LibraryListModel(QAbstractListModel):
    """大图标网格视图模型：Decoration 为缩略图或分类兜底图标，Display 为条目标题。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list[dict] = []
        self._kind_labels: dict[str, str] = dict(KINDS)
        self._icons: dict[str, QIcon] = {}
        self._show_progress = False

    def set_show_progress(self, show: bool) -> None:
        self._show_progress = bool(show)
        if self._rows:
            self._emit_all([Qt.ItemDataRole.ToolTipRole])

    def set_kind_labels(self, labels: dict[str, str]) -> None:
        self._kind_labels = dict(labels)
        self._emit_all([Qt.ItemDataRole.DisplayRole])

    def set_icons(self, icons: dict[str, QIcon]) -> None:
        self._icons = dict(icons)
        self._emit_all([Qt.ItemDataRole.DecorationRole])

    def set_items(self, items: list[dict]) -> None:
        self.beginResetModel()
        self._rows = list(items)
        self.endResetModel()

    def append_items(self, items: list[dict]) -> None:
        """增量追加一批条目，不重置已有行/选中/滚动位置（大库滚动加载用）。"""
        rows = list(items or [])
        if not rows:
            return
        start = len(self._rows)
        self.beginInsertRows(QModelIndex(), start, start + len(rows) - 1)
        self._rows.extend(rows)
        self.endInsertRows()

    def set_icon(self, item_id: str, icon: QIcon) -> None:
        self.set_icons_batch({item_id: icon})

    def set_icons_batch(self, icons: dict[str, QIcon], *, emit: bool = True) -> None:
        if not icons:
            return
        self._icons.update(icons)
        if not emit:
            return
        rows = [r for r, data in enumerate(self._rows) if data.get("id") in icons]
        if rows:
            self.dataChanged.emit(
                self.index(min(rows), 0), self.index(max(rows), 0), [Qt.ItemDataRole.DecorationRole]
            )

    def _emit_all(self, roles: list[int]) -> None:
        if self._rows:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._rows) - 1, 0), roles)

    def row_at(self, row: int) -> dict | None:
        if 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: N802
        if parent.isValid():
            return 0
        return len(self._rows)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not (0 <= index.row() < len(self._rows)):
            return None
        row = self._rows[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return row.get("title", "")
        if role == Qt.ItemDataRole.DecorationRole:
            return self._icons.get(row.get("id", ""))
        if role == Qt.ItemDataRole.UserRole:
            return row
        if role == Qt.ItemDataRole.ToolTipRole:
            label = self._kind_labels.get(row.get("kind", ""), row.get("kind", ""))
            count = int(row.get("asset_count") or 0)
            creator = row.get("creator") or "—"
            prog = progress_label(row)
            fav = "已收藏" if int(row.get("favorite") or 0) else "未收藏"
            tip = (
                f"{row.get('title', '')}\n{label} · {count} 个文件 · {format_size(row.get('total_size') or 0)}"
                f"\n作者：{creator} · {fav}"
            )
            if self._show_progress:
                tip += f" · 进度：{prog}"
            return tip
        return None
