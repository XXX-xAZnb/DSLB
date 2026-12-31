"""0.31.0 三态批量编辑对话框（预览优先、不覆盖单条差异）。

- 添加标签：复用 TagEditorWidget 的输入/补全/自定义 chips（隐藏分类预设区）；
- 移除标签：仅列所选条目持有的标签并显示「全部 / 部分」持有状态，逐个勾选才移除；
- 分类：不修改或统一改到某分类；收藏：不修改/设为收藏/取消收藏；评分：不修改/清除/1–5 星；
- 实时预览实际受影响条数、移动数与各字段变化，未选择任何修改时禁用应用。
"""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QScrollArea, QVBoxLayout, QWidget,
)

from ..core.catalog import UNSET
from ..core.tag_presets import apply_batch_tags, normalize_tag_list
from .animations import install_fade_in
from .frameless_dialog import FramelessDialog
from .tag_editor import TagEditorWidget


class _RemoveTagsPanel(QWidget):
    changed = Signal()

    def __init__(self, rows: list[dict], known_tags: list[str], parent=None):
        super().__init__(parent)
        self._total = len(rows)
        self._presence: dict[str, str] = {}
        self._checks: dict[str, QCheckBox] = {}
        self._state_labels: dict[str, QLabel] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        union_names: list[str] = []
        counts: dict[str, int] = {}
        display_name: dict[str, str] = {}
        for row in rows:
            seen: set[str] = set()
            for name in row.get("tag_names") or []:
                key = name.casefold()
                if key in seen:
                    continue
                seen.add(key)
                counts[key] = counts.get(key, 0) + 1
                display_name.setdefault(key, name)
                if key not in {n.casefold() for n in union_names}:
                    union_names.append(name)
        # 按全局标签使用数降序，再按名称，保证常用标签在前
        rank = {
            (str(t.get("name") if isinstance(t, dict) else t) or "").casefold(): i
            for i, t in enumerate(known_tags or [])
        }
        union_names.sort(key=lambda n: (rank.get(n.casefold(), 10_000), n.casefold()))
        if not union_names:
            empty = QLabel("无标签", self)
            empty.setObjectName("hintLabel")
            layout.addWidget(empty)
            return
        for name in union_names:
            key = name.casefold()
            have = counts[key]
            presence = "all" if have == self._total else "some"
            self._presence[key] = presence
            row_widget = QWidget(self)
            hl = QHBoxLayout(row_widget)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(8)
            chk = QCheckBox(name, row_widget)
            chk.setObjectName("batchRemoveCheck")
            chk.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            chk.setToolTip(
                "从所选条目移除该标签" if presence == "all"
                else f"仅从持有该标签的 {have} 项移除"
            )
            chk.stateChanged.connect(lambda _s=0: self.changed.emit())
            hl.addWidget(chk, 1)
            state = QLabel(
                f"● 全部 {have}/{self._total}" if presence == "all" else f"◐ 部分 {have}/{self._total}",
                row_widget,
            )
            state.setProperty("presence", presence)
            state.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            state.setToolTip(
                "所选条目全部持有该标签" if presence == "all" else f"仅 {have}/{self._total} 项持有该标签（混合）"
            )
            hl.addWidget(state)
            layout.addWidget(row_widget)
            self._checks[key] = chk
            self._state_labels[key] = state

    def remove_tags(self) -> list[str]:
        return [str(chk.text()) for key, chk in self._checks.items() if chk.isChecked()]

    def presence(self, name: str) -> str:
        return self._presence.get(name.casefold(), "none")

    def checks(self) -> dict[str, QCheckBox]:
        return dict(self._checks)

class BatchEditDialog(FramelessDialog):
    """多选批量编辑；只应用明确设置的字段，保留每条差异。"""

    def __init__(self, catalog, item_ids: list[str], categories: list[dict], parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self._categories = list(categories or [])
        self._labels = {str(c["key"]): str(c["label"]) for c in self._categories}
        self._ids = [str(i) for i in item_ids or []]
        self._rows: list[dict] = []
        for iid in self._ids:
            item = catalog.get_item(iid)
            if item is None:
                continue
            row = dict(item)
            row["tag_names"] = list(catalog.get_item_tags(iid))
            self._rows.append(row)
        self._known_tags = [str(t.get("name") or "") for t in catalog.all_tags()]
        self._plan: dict = {}
        self._affected = 0
        self.setObjectName("batchEditDialog")
        self.setWindowTitle(f"批量编辑 · 已选 {len(self._rows)} 项")
        self.resize(720, 600)
        self.setMinimumSize(640, 520)
        self._build_ui()
        self._update_preview()
        install_fade_in(self, 130)

    # ------------------------------------------------------------------ build
    def _build_ui(self) -> None:
        root = self.body_layout
        root.setContentsMargins(18, 14, 18, 12)
        root.setSpacing(10)

        scroll = QScrollArea(self)
        scroll.setObjectName("batchScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet(
            "QScrollArea#batchScroll { background: transparent; border: none; }"
            "QScrollArea#batchScroll > QWidget > QWidget { background: transparent; }"
        )
        content = QWidget()
        form = QVBoxLayout(content)
        form.setContentsMargins(0, 0, 6, 0)
        form.setSpacing(10)

        # ---- 标签
        tag_card = QFrame(content)
        tag_card.setObjectName("card")
        tl = QVBoxLayout(tag_card)
        tl.setContentsMargins(14, 12, 14, 12)
        tl.setSpacing(6)
        tag_title = QLabel("标签", tag_card)
        tag_title.setObjectName("fieldLabel")
        tl.addWidget(tag_title)
        self.add_tag_editor = TagEditorWidget(self._known_tags, tag_card)
        self.add_tag_editor.tag_scroll.hide()  # 批量场景不需要某一分类的预设面板
        self.add_tag_editor.custom_edit.setPlaceholderText("添加标签…")
        self.add_tag_editor.changed.connect(self._update_preview)
        tl.addWidget(self.add_tag_editor)
        self.added_preview_edit = self.add_tag_editor.custom_edit  # 测试/调用别名
        remove_lbl = QLabel("移除标签", tag_card)
        remove_lbl.setObjectName("fieldLabel")
        tl.addWidget(remove_lbl)
        self.remove_panel = _RemoveTagsPanel(self._rows, self._known_tags, tag_card)
        self.remove_panel.changed.connect(self._update_preview)
        tl.addWidget(self.remove_panel)
        form.addWidget(tag_card)

        # ---- 分类/收藏/评分
        prop_card = QFrame(content)
        prop_card.setObjectName("card")
        grid = QGridLayout(prop_card)
        grid.setContentsMargins(14, 12, 14, 12)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(10)

        self.category_state = QLabel(prop_card)
        self.category_state.setObjectName("hintLabel")
        self.category_state.setWordWrap(True)
        self.category_combo = QComboBox(prop_card)
        self.category_combo.addItem("不修改分类", None)
        for c in self._categories:
            self.category_combo.addItem(str(c["label"]), str(c["key"]))
        self.category_combo.setToolTip("统一修改分类")
        self.category_combo.currentIndexChanged.connect(self._update_preview)

        self.favorite_state = QLabel(prop_card)
        self.favorite_state.setObjectName("hintLabel")
        self.favorite_state.setWordWrap(True)
        self.favorite_combo = QComboBox(prop_card)
        self.favorite_combo.addItem("不修改收藏", None)
        self.favorite_combo.addItem("设为收藏", True)
        self.favorite_combo.addItem("取消收藏", False)
        self.favorite_combo.setToolTip("统一修改收藏状态")
        self.favorite_combo.currentIndexChanged.connect(self._update_preview)

        self.rating_state = QLabel(prop_card)
        self.rating_state.setObjectName("hintLabel")
        self.rating_state.setWordWrap(True)
        self.rating_combo = QComboBox(prop_card)
        self.rating_combo.addItem("不修改评分", "keep")
        self.rating_combo.addItem("清除评分（未评分）", "clear")
        for n in range(1, 6):
            self.rating_combo.addItem("★" * n + f"  {n} 星", float(n))
        self.rating_combo.setToolTip("统一修改评分")
        self.rating_combo.currentIndexChanged.connect(self._update_preview)

        for idx, (title, state, combo) in enumerate((
            ("分类", self.category_state, self.category_combo),
            ("收藏", self.favorite_state, self.favorite_combo),
            ("评分", self.rating_state, self.rating_combo),
        )):
            lbl = QLabel(title, prop_card)
            lbl.setObjectName("fieldLabel")
            row = idx * 2
            grid.addWidget(lbl, row, 0, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(combo, row, 1, Qt.AlignmentFlag.AlignTop)
            grid.addWidget(state, row + 1, 1)
        grid.setColumnStretch(1, 1)
        form.addWidget(prop_card)

        # ---- 实时预览
        preview_card = QFrame(content)
        preview_card.setObjectName("card")
        pl = QVBoxLayout(preview_card)
        pl.setContentsMargins(14, 12, 14, 12)
        pl.setSpacing(6)
        preview_title = QLabel("预览", preview_card)
        preview_title.setObjectName("fieldLabel")
        pl.addWidget(preview_title)
        self.preview_label = QLabel(preview_card)
        self.preview_label.setObjectName("batchPreview")
        self.preview_label.setWordWrap(True)
        self.preview_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        pl.addWidget(self.preview_label)
        form.addWidget(preview_card)
        form.addStretch(1)
        scroll.setWidget(content)
        root.addWidget(scroll, 1)

        bottom = QHBoxLayout()
        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.setAutoDefault(False)
        self.btn_cancel.clicked.connect(self.reject)
        bottom.addWidget(self.btn_cancel)
        bottom.addStretch(1)
        self.btn_apply = QPushButton("应用更改", self)
        self.btn_apply.setObjectName("primaryButton")
        self.btn_apply.setAutoDefault(False)
        self.btn_apply.clicked.connect(self._on_apply)
        bottom.addWidget(self.btn_apply)
        root.addLayout(bottom)

    # ---------------------------------------------------------------- state/preview
    def _state_lines(self) -> tuple[str, str, str]:
        rows = self._rows
        total = len(rows)
        if not total:
            return "当前：无条目", "当前：无条目", "当前：无评分"
        kinds: dict[str, int] = {}
        for r in rows:
            label = self._labels.get(str(r.get("kind")), str(r.get("kind")))
            kinds[label] = kinds.get(label, 0) + 1
        cat_text = "当前：" + " · ".join(f"{k} {v} 项" for k, v in kinds.items())
        fav_n = sum(1 for r in rows if int(r.get("favorite") or 0))
        if fav_n == total:
            fav_text = f"当前：全部已收藏（{fav_n}/{total}）"
        elif fav_n == 0:
            fav_text = f"当前：全部未收藏（0/{total}）"
        else:
            fav_text = f"当前：部分已收藏（{fav_n}/{total}，混合）"
        rated: dict[int, int] = {}
        unrated = 0
        for r in rows:
            val = r.get("rating")
            if val is None:
                unrated += 1
            else:
                key = int(round(float(val)))
                rated[key] = rated.get(key, 0) + 1
        if not rated:
            rating_text = f"当前：全部未评分（{unrated}/{total}）"
        else:
            parts = [f"{'★' * n} {rated[n]}" for n in sorted(rated)]
            if unrated:
                parts.append(f"未评分 {unrated}")
            rating_text = "当前：" + " · ".join(parts)
        return cat_text, fav_text, rating_text

    def _add_tags(self) -> list[str]:
        return normalize_tag_list(self.add_tag_editor.tags())

    def _remove_tags(self) -> list[str]:
        return normalize_tag_list(self.remove_panel.remove_tags())

    def _selected_rating(self):
        data = self.rating_combo.currentData()
        if data == "keep":
            return UNSET
        if data == "clear":
            return None
        try:
            return float(data)
        except (TypeError, ValueError):
            return UNSET

    def _compute_plan(self) -> tuple[dict, dict]:
        add = self._add_tags()
        remove = self._remove_tags()
        category = self.category_combo.currentData()
        favorite = self.favorite_combo.currentData()
        rating = self._selected_rating()
        rows = self._rows
        total = len(rows)
        added_links = 0
        removed_links = 0
        affected = 0
        moved = 0
        fav_changed = 0
        rating_changed = 0
        for row in rows:
            cur = list(row.get("tag_names") or [])
            merged = apply_batch_tags(cur, add, remove)
            cur_keys = [t.casefold() for t in cur]
            merged_keys = [t.casefold() for t in merged]
            row_changed = False
            if merged_keys != cur_keys:
                row_changed = True
                added_links += len(set(merged_keys) - set(cur_keys))
                removed_links += len(set(cur_keys) - set(merged_keys))
            if category is not None and str(row.get("kind")) != str(category):
                row_changed = True
                moved += 1
            if favorite is not None and int(row.get("favorite") or 0) != (1 if favorite else 0):
                row_changed = True
                fav_changed += 1
            if rating is not UNSET:
                cur_r = row.get("rating")
                same = (
                    (cur_r is None and rating is None)
                    or (cur_r is not None and rating is not None and abs(float(cur_r) - float(rating)) < 1e-6)
                )
                if not same:
                    row_changed = True
                    rating_changed += 1
            if row_changed:
                affected += 1
        plan = {
            "add_tags": add,
            "remove_tags": remove,
            "category": category,
            "favorite": favorite,
            "rating": rating,
        }
        stats = {
            "total": total,
            "affected": affected,
            "added_links": added_links,
            "removed_links": removed_links,
            "moved": moved,
            "fav_changed": fav_changed,
            "rating_changed": rating_changed,
        }
        return plan, stats

    def _update_preview(self, *_args) -> None:
        cat_text, fav_text, rating_text = self._state_lines()
        self.category_state.setText(cat_text)
        self.favorite_state.setText(fav_text)
        self.rating_state.setText(rating_text)
        plan, stats = self._compute_plan()
        self._plan = plan
        self._affected = int(stats["affected"])
        lines: list[str] = []
        if stats["affected"] <= 0:
            lines.append("尚未选择任何修改")
        else:
            lines.append(f"将影响：{stats['affected']} / {stats['total']} 项")
            if plan["add_tags"]:
                lines.append(
                    "添加标签：" + "、".join(plan["add_tags"]) + f"（+{stats['added_links']} 条关联）"
                )
            if plan["remove_tags"]:
                lines.append(
                    "移除标签：" + "、".join(plan["remove_tags"]) + f"（移除 {stats['removed_links']} 条关联）"
                )
            if plan["category"] is not None:
                label = self._labels.get(str(plan["category"]), str(plan["category"]))
                lines.append(f"分类：全部改为「{label}」（移动 {stats['moved']} 项）")
            if plan["favorite"] is not None:
                lines.append(
                    ("收藏：设为收藏" if plan["favorite"] else "收藏：取消收藏")
                    + f"（改变 {stats['fav_changed']} 项）"
                )
            if plan["rating"] is not UNSET:
                if plan["rating"] is None:
                    lines.append(f"评分：清除评分（改变 {stats['rating_changed']} 项）")
                else:
                    stars = "★" * int(round(float(plan["rating"])))
                    lines.append(f"评分：设为 {stars}（改变 {stats['rating_changed']} 项）")
        self.preview_label.setText("\n".join(lines))
        self.btn_apply.setEnabled(self._affected > 0)
        self.btn_apply.setToolTip(
            "" if self._affected > 0 else "请先选择至少一项会实际改变条目的修改"
        )

    # ------------------------------------------------------------------ apply/result
    def _on_apply(self) -> None:
        self._update_preview()
        if self._affected <= 0:
            return
        self.accept()

    def values(self) -> dict:
        self._update_preview()
        return dict(self._plan)

    def affected_count(self) -> int:
        return int(self._affected)
