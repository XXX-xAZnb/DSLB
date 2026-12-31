"""入库后整理弹窗：编辑标题/分类/作者/简介/标签；拆分多文件作品、移除库内文件；显示封面预览。"""
from __future__ import annotations

import json
from pathlib import Path

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QGuiApplication, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..core import shell as shell_ops
from ..core.catalog import Catalog
from ..core.detect import format_duration
from ..core.organize import LibraryManager
from ..core.thumbnails import ThumbnailService
from .animations import install_fade_in
from .frameless_dialog import FramelessDialog
from .icons import KindIconFactory
from .merge_dialog import MoveTargetDialog
from .models import format_ms, format_size
from .open_with_menu import build_open_with_menu, choose_other_application
from .tag_editor import TagEditorWidget


def _asset_detail(asset: dict) -> str:
    fmt = str(asset.get("format") or "").upper()
    parts = [p for p in [fmt] if p]
    try:
        meta = json.loads(asset.get("meta_json") or "{}")
    except (ValueError, TypeError):
        meta = {}
    if isinstance(meta, dict):
        w, h = meta.get("width"), meta.get("height")
        if isinstance(w, (int, float)) and isinstance(h, (int, float)) and w and h:
            parts.append(f"{int(round(w))}×{int(round(h))}")
        elif isinstance(meta.get("pages"), (int, float)):
            parts.append(f"{int(meta['pages'])} 页")
        dur = meta.get("duration")
        if isinstance(dur, (int, float)) and dur > 0:
            parts.append(format_duration(float(dur)))
    return " · ".join(parts)


class ItemDialog(FramelessDialog):
    def __init__(self, catalog: Catalog, vault_root: str | Path, item_id: str, parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self.root = Path(vault_root).expanduser().resolve()
        self.item_id = item_id
        self.manager = LibraryManager(catalog, self.root)
        self.thumbs = ThumbnailService(catalog, self.root)
        self._item = catalog.get_item(item_id)
        if self._item is None:
            raise ValueError(f"条目不存在: {item_id}")
        self.categories = catalog.list_categories()
        self._labels = {c["key"]: c["label"] for c in self.categories}
        self.assets: list[dict] = []
        self._cover_pixmap: QPixmap | None = None

        self.setObjectName("itemDialog")
        self.setWindowTitle("编辑 / 整理条目")
        self.resize(960, 760)
        self.setMinimumSize(880, 660)
        self._build_ui()
        self._load_assets()
        self.meta_label.setText(
            f"编号：{self.item_id} · 入库：{format_ms(self._item.get('created_at'))}"
        )
        self._reload_preview()
        install_fade_in(self, 130)

    # ------------------------------------------------------------------ build
    def _build_ui(self) -> None:
        root = self.body_layout
        root.setContentsMargins(18, 16, 18, 14)
        root.setSpacing(12)

        # ---- 基本信息 + 封面预览
        top = QFrame(self)
        top.setObjectName("card")
        top_layout = QHBoxLayout(top)
        top_layout.setContentsMargins(16, 14, 16, 14)
        top_layout.setSpacing(16)

        self.preview = QLabel(top)
        self.preview.setObjectName("itemPreview")
        self.preview.setFixedSize(210, 158)
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        top_layout.addWidget(self.preview, 0, Qt.AlignmentFlag.AlignTop)

        fields = QVBoxLayout()
        fields.setSpacing(8)
        grid_row = QHBoxLayout()
        grid_row.setSpacing(10)
        lbl_title = QLabel("标题", top)
        lbl_title.setObjectName("fieldLabel")
        self.title_edit = QLineEdit(str(self._item.get("title") or ""), top)
        self.title_edit.setObjectName("itemTitleEdit")
        grid_row.addWidget(lbl_title, 0, Qt.AlignmentFlag.AlignTop)
        grid_row.addWidget(self.title_edit, 1)
        fields.addLayout(grid_row)

        row2 = QHBoxLayout()
        row2.setSpacing(10)
        lbl_kind = QLabel("分类", top)
        lbl_kind.setObjectName("fieldLabel")
        self.kind_combo = QComboBox(top)
        for c in self.categories:
            self.kind_combo.addItem(c["label"], c["key"])
        idx = self.kind_combo.findData(self._item.get("kind", ""))
        if idx >= 0:
            self.kind_combo.setCurrentIndex(idx)
        lbl_creator = QLabel("作者", top)
        lbl_creator.setObjectName("fieldLabel")
        self.creator_edit = QLineEdit(str(self._item.get("creator") or ""), top)
        self.creator_edit.setPlaceholderText("作者 / 导演 / 艺术家 / 相机…（可空）")
        row2.addWidget(lbl_kind)
        row2.addWidget(self.kind_combo, 1)
        row2.addSpacing(8)
        row2.addWidget(lbl_creator)
        row2.addWidget(self.creator_edit, 2)
        fields.addLayout(row2)

        lbl_desc = QLabel("简介", top)
        lbl_desc.setObjectName("fieldLabel")
        fields.addWidget(lbl_desc)
        self.desc_edit = QPlainTextEdit(top)
        self.desc_edit.setPlainText(str(self._item.get("description") or ""))
        self.desc_edit.setPlaceholderText("简介 / 备注 / 说明（可空）")
        self.desc_edit.setFixedHeight(62)
        fields.addWidget(self.desc_edit)
        top_layout.addLayout(fields, 1)
        root.addWidget(top)

        # ---- 标签编辑（复用预设 + 自定义 chips）
        tags_card = QFrame(self)
        tags_card.setObjectName("card")
        tags_layout = QVBoxLayout(tags_card)
        tags_layout.setContentsMargins(16, 12, 16, 12)
        tags_layout.setSpacing(6)
        tags_header = QHBoxLayout()
        tags_title = QLabel("标签", tags_card)
        tags_title.setObjectName("sectionTitle")
        tags_header.addWidget(tags_title)
        tags_header.addStretch(1)
        known_tags = [t["name"] for t in self.catalog.all_tags()]
        tags_layout.addLayout(tags_header)
        self.tag_editor = TagEditorWidget(known_tags, tags_card)
        self.tag_editor.setMinimumHeight(192)
        self.tag_editor.set_kind(str(self._item.get("kind") or "docs"))
        self.tag_editor.set_tags(self.catalog.get_item_tags(self.item_id))
        tags_layout.addWidget(self.tag_editor, 1)
        root.addWidget(tags_card, 3)

        # ---- 文件列表与整理操作
        files_card = QFrame(self)
        files_card.setObjectName("card")
        files_layout = QVBoxLayout(files_card)
        files_layout.setContentsMargins(16, 12, 16, 12)
        files_layout.setSpacing(6)
        files_header = QHBoxLayout()
        self.files_title = QLabel("文件", files_card)
        self.files_title.setObjectName("sectionTitle")
        files_header.addWidget(self.files_title)
        files_header.addStretch(1)
        files_layout.addLayout(files_header)

        self.asset_list = QListWidget(files_card)
        self.asset_list.setObjectName("assetList")
        self.asset_list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.asset_list.setWordWrap(False)
        self.asset_list.itemSelectionChanged.connect(self._update_file_buttons)
        self.asset_list.itemDoubleClicked.connect(self._on_asset_activated)
        self.asset_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.asset_list.customContextMenuRequested.connect(self._on_assets_context_menu)
        files_layout.addWidget(self.asset_list, 1)

        actions = QHBoxLayout()
        actions.setSpacing(8)
        self.btn_split = QPushButton("拆分为新作品…", files_card)
        self.btn_split.setToolTip("拆分为新作品")
        self.btn_split.clicked.connect(self._on_split)
        actions.addWidget(self.btn_split)
        self.btn_move = QPushButton("加入其他作品…", files_card)
        self.btn_move.setToolTip("加入其他作品")
        self.btn_move.clicked.connect(self._on_move_selected)
        actions.addWidget(self.btn_move)
        self.btn_remove_files = QPushButton("移除所选文件…", files_card)
        self.btn_remove_files.setObjectName("dangerButton")
        self.btn_remove_files.setToolTip("移除库内副本")
        self.btn_remove_files.clicked.connect(self._on_remove_files)
        actions.addWidget(self.btn_remove_files)
        actions.addStretch(1)
        files_layout.addLayout(actions)
        root.addWidget(files_card, 2)

        # ---- 底部
        bottom = QHBoxLayout()
        self.meta_label = QLabel("", self)
        self.meta_label.setObjectName("hintLabel")
        bottom.addWidget(self.meta_label)
        bottom.addStretch(1)
        self.btn_cancel = QPushButton("取消", self)
        self.btn_cancel.clicked.connect(self.reject)
        bottom.addWidget(self.btn_cancel)
        self.btn_save = QPushButton("保存修改", self)
        self.btn_save.setObjectName("primaryButton")
        self.btn_save.setAutoDefault(False)
        self.btn_save.setDefault(False)
        self.btn_save.clicked.connect(self._on_save)
        bottom.addWidget(self.btn_save)
        root.addLayout(bottom)

        self.kind_combo.currentIndexChanged.connect(self._on_kind_changed)
        self._update_file_buttons()

    # ------------------------------------------------------------------- data
    def _reload_item(self) -> None:
        item = self.catalog.get_item(self.item_id)
        if item is not None:
            self._item = item

    def _load_assets(self) -> None:
        self.assets = self.catalog.list_assets(self.item_id)
        self.asset_list.clear()
        total = 0
        for a in self.assets:
            detail = _asset_detail(a)
            size = int(a.get("size") or 0)
            total += size
            line = f"{a['original_name']}"
            if detail:
                line += f"   ·   {detail}"
            line += f"   ·   {format_size(size)}"
            li = QListWidgetItem(line)
            li.setData(Qt.ItemDataRole.UserRole, int(a["id"]))
            li.setToolTip(f"库内路径：{a['rel_path']}\n原始文件名：{a['original_name']}")
            li.setSizeHint(QSize(10, 30))
            self.asset_list.addItem(li)
        self.files_title.setText(f"文件（{len(self.assets)} 个 · {format_size(total)}）")

    def _on_kind_changed(self, _index: int) -> None:
        kind = self.kind_combo.currentData()
        if kind:
            self.tag_editor.set_kind(str(kind))
        if self._cover_pixmap is None or self._cover_pixmap.isNull():
            self._set_fallback_preview(str(kind or "docs"))

    def _selected_asset_ids(self) -> list[int]:
        return [int(it.data(Qt.ItemDataRole.UserRole)) for it in self.asset_list.selectedItems()]

    # ------------------------------------------- external open (Explorer style)
    def _asset_by_id(self, asset_id: int) -> dict | None:
        for asset in self.assets:
            if int(asset.get("id") or 0) == int(asset_id):
                return asset
        return None

    def _open_asset(self, asset_id: int) -> None:
        asset = self._asset_by_id(asset_id)
        if asset is None:
            return
        path = shell_ops.asset_path(self.root, asset)
        if not path.exists():
            QMessageBox.warning(self, "文件不存在", f"库内文件不存在：\n{path}\n\n可能已被移除，请刷新条目。")
            return
        try:
            shell_ops.open_default(path)
        except Exception as exc:
            QMessageBox.warning(self, "无法打开", f"用系统默认程序打开失败：\n{exc}\n\n路径：{path}")

    def _open_asset_with_app(self, asset_id: int, app) -> None:
        asset = self._asset_by_id(asset_id)
        if asset is None:
            return
        path = shell_ops.asset_path(self.root, asset)
        if not path.exists():
            QMessageBox.warning(self, "文件不存在", f"库内文件不存在：\n{path}")
            return
        try:
            shell_ops.open_with_application(path, app)
        except Exception as exc:
            QMessageBox.warning(self, "无法打开", f"无法用所选程序打开该文件：\n{exc}\n\n路径：{path}")
            return
        self.meta_label.setText(f"已用 {getattr(app, 'name', '所选程序')} 打开：{path.name}")

    def _open_asset_with_other(self, asset_id: int) -> None:
        asset = self._asset_by_id(asset_id)
        if asset is None:
            return
        path = shell_ops.asset_path(self.root, asset)
        if not path.exists():
            QMessageBox.warning(self, "文件不存在", f"库内文件不存在：\n{path}")
            return
        exe = choose_other_application(self)
        if exe is None:
            return
        try:
            shell_ops.open_with_executable(path, exe)
        except Exception as exc:
            QMessageBox.warning(self, "无法打开", f"无法用所选程序打开该文件：\n{exc}\n\n路径：{path}")
            return
        self.meta_label.setText(f"已用 {exe.name} 打开：{path.name}")

    def _reveal_asset(self, asset_id: int) -> None:
        asset = self._asset_by_id(asset_id)
        if asset is None:
            return
        path = shell_ops.asset_path(self.root, asset)
        folder = self.root / "library" / str((self._item or {}).get("kind") or "") / self.item_id
        try:
            shell_ops.reveal_in_explorer(path if path.exists() else None, fallback_dir=folder)
        except Exception as exc:
            QMessageBox.warning(self, "无法在资源管理器中显示", f"未找到文件或文件夹：\n{exc}")

    def _copy_asset_path(self, asset_id: int) -> None:
        asset = self._asset_by_id(asset_id)
        if asset is None:
            return
        path = shell_ops.asset_path(self.root, asset)
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(str(path))
            self.meta_label.setText(f"已复制文件地址：{path}")

    def _build_asset_context_menu(self, asset_ids: list[int]) -> QMenu:
        menu = QMenu(self)
        single = len(asset_ids) == 1
        if single:
            asset_id = int(asset_ids[0])
            act_open = menu.addAction("打开")
            font = act_open.font()
            font.setBold(True)
            act_open.setFont(font)
            menu.setDefaultAction(act_open)
            act_open.triggered.connect(lambda _checked=False, aid=asset_id: self._open_asset(aid))
            with_menu = menu.addMenu("打开方式")
            asset = self._asset_by_id(asset_id)
            path = shell_ops.asset_path(self.root, asset) if asset is not None else None
            if path is not None and path.exists():
                build_open_with_menu(
                    with_menu,
                    path,
                    lambda app, aid=asset_id: self._open_asset_with_app(aid, app),
                    lambda aid=asset_id: self._open_asset_with_other(aid),
                )
            else:
                info = with_menu.addAction("文件不存在")
                info.setEnabled(False)
                with_menu.addSeparator()
                other = with_menu.addAction("选择其他程序…")
                other.setEnabled(False)
            menu.addSeparator()
            act_reveal = menu.addAction("在资源管理器中显示")
            act_reveal.triggered.connect(lambda _checked=False, aid=asset_id: self._reveal_asset(aid))
            act_copy = menu.addAction("复制文件地址")
            act_copy.triggered.connect(lambda _checked=False, aid=asset_id: self._copy_asset_path(aid))
            menu.addSeparator()
        act_remove = menu.addAction(f"移除所选文件（{len(asset_ids)}）…" if len(asset_ids) > 1 else "移除此文件…")
        act_remove.triggered.connect(self._on_remove_files)
        return menu

    def _on_assets_context_menu(self, pos) -> None:
        item = self.asset_list.itemAt(pos)
        if item is None:
            return
        if not item.isSelected():
            self.asset_list.clearSelection()
            self.asset_list.setCurrentItem(item)
            item.setSelected(True)
        ids = self._selected_asset_ids()
        if ids:
            self._build_asset_context_menu(ids).exec(self.asset_list.viewport().mapToGlobal(pos))

    def _on_asset_activated(self, item: QListWidgetItem) -> None:
        asset_id = item.data(Qt.ItemDataRole.UserRole)
        if asset_id is not None:
            self._open_asset(int(asset_id))

    def _update_file_buttons(self) -> None:
        n = len(self.asset_list.selectedItems())
        total = self.asset_list.count()
        self.btn_split.setEnabled(1 <= n < total)
        self.btn_move.setEnabled(n >= 1)
        self.btn_remove_files.setEnabled(n >= 1)
        if total <= 1:
            self.btn_split.setToolTip("至少保留 1 个文件")
            self.btn_move.setToolTip("加入其他作品")
        else:
            self.btn_split.setToolTip("拆分为新作品（至少保留 1 个）")
            self.btn_move.setToolTip("加入其他作品")

    # ---------------------------------------------------------------- preview
    def _set_fallback_preview(self, kind: str) -> None:
        pix = KindIconFactory.icon(kind).pixmap(96, 96)
        self.preview.setPixmap(pix)

    def _reload_preview(self) -> None:
        self._cover_pixmap = None
        rel = self.thumbs.ensure_thumbnail(self.item_id)
        if rel:
            p = self.root.joinpath(*rel.split("/"))
            pix = QPixmap(str(p))
            if not pix.isNull():
                self._cover_pixmap = pix.scaled(
                    self.preview.width() - 4,
                    self.preview.height() - 4,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
                self.preview.setPixmap(self._cover_pixmap)
                return
        self._set_fallback_preview(str(self._item.get("kind") or "docs"))

    # ---------------------------------------------------------------- actions
    def _apply_edits(self) -> bool:
        title = self.title_edit.text().strip()
        if not title:
            QMessageBox.warning(self, "标题不能为空", "请输入条目名称。")
            self.title_edit.setFocus()
            return False
        kind = str(self.kind_combo.currentData() or "")
        try:
            self.manager.update_item(
                self.item_id,
                title=title,
                kind=kind,
                creator=self.creator_edit.text().strip(),
                description=self.desc_edit.toPlainText().strip(),
                tags=self.tag_editor.tags(),
            )
        except Exception as exc:
            QMessageBox.warning(self, "保存失败", f"无法保存条目修改：\n{exc}")
            return False
        self._reload_item()
        # 标题可能被规范化（空→未命名）
        if self.title_edit.text().strip() != self._item.get("title"):
            self.title_edit.setText(str(self._item.get("title") or ""))
        return True

    def _on_save(self) -> None:
        if not self._apply_edits():
            return
        self.accept()

    def _on_split(self) -> None:
        ids = self._selected_asset_ids()
        if not ids or len(ids) >= len(self.assets):
            QMessageBox.information(self, "无法拆分", "请选择部分文件；至少保留 1 个文件在原条目。")
            return
        if not self._apply_edits():
            return
        base = self.title_edit.text().strip() or "新条目"
        title, ok = QInputDialog.getText(
            self, "拆分为新作品", "新作品标题：", QLineEdit.EchoMode.Normal, f"{base} - 拆出"
        )
        if not ok:
            return
        title = title.strip()
        if not title:
            QMessageBox.information(self, "标题为空", "新条目标题不能为空。")
            return
        try:
            new_id = self.manager.split_assets(self.item_id, ids, title)
        except Exception as exc:
            QMessageBox.warning(self, "拆分失败", f"未能拆分文件：\n{exc}")
            return
        self._load_assets()
        self._reload_item()
        self._reload_preview()
        QMessageBox.information(
            self, "已拆分", f"已拆分为新作品「{title}」。\n可关闭本窗口后在列表中继续编辑它。"
        )

    def _on_move_selected(self) -> None:
        ids = self._selected_asset_ids()
        if not ids:
            return
        if not self._apply_edits():
            return
        candidates = [
            row
            for row in self.catalog.list_items(limit=1000)
            if str(row.get("id")) != str(self.item_id)
        ]
        if not candidates:
            QMessageBox.information(
                self,
                "没有其他作品",
                "当前库里没有可加入的其他作品。\n可先用「拆分为新作品…」拆出，或导入新条目后再加入。",
            )
            return
        dlg = MoveTargetDialog(
            candidates,
            self.categories,
            default_merge_tags=(len(ids) >= len(self.assets)),
            parent=self,
        )
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        target_id = dlg.selected_target_id()
        if not target_id:
            return
        target = self.catalog.get_item(target_id)
        target_title = str(target.get("title") or "") if target else ""
        try:
            result = self.manager.move_assets(
                self.item_id, ids, target_id, merge_tags=dlg.merge_tags()
            )
        except Exception as exc:
            QMessageBox.warning(self, "加入失败", f"未能把文件加入目标作品：\n{exc}")
            return
        if result.get("item_deleted"):
            QMessageBox.information(
                self,
                "已加入",
                f"所选 {result.get('moved', 0)} 个文件已全部加入作品「{target_title}」，"
                "原条目已没有文件并被并入删除。",
            )
            self.accept()
            return
        self._load_assets()
        self._reload_item()
        self._reload_preview()
        QMessageBox.information(
            self,
            "已加入",
            f"已把 {result.get('moved', 0)} 个文件加入作品「{target_title}」；"
            f"本条目还剩 {result.get('remaining', 0)} 个文件。",
        )

    def _on_remove_files(self) -> None:
        ids = self._selected_asset_ids()
        if not ids:
            return
        if not self._apply_edits():
            return
        answer = QMessageBox.question(
            self,
            "移除所选文件",
            f"从本条目移除 {len(ids)} 个文件？\n\n只删除库内副本与记录，原始来源文件不受影响；"
            "若条目没有剩余文件，整个条目也会被删除。",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            result = self.manager.remove_assets(self.item_id, ids)
        except Exception as exc:
            QMessageBox.warning(self, "移除失败", f"未能移除文件：\n{exc}")
            return
        if result.get("item_deleted"):
            QMessageBox.information(self, "条目已删除", "条目已没有剩余文件，整个条目已从库中删除。")
            self.accept()
            return
        self._load_assets()
        self._reload_item()
        self._reload_preview()
        QMessageBox.information(
            self, "已移除", f"已移除 {result.get('removed', 0)} 个文件，原条目保留 {result.get('remaining', 0)} 个文件。"
        )
