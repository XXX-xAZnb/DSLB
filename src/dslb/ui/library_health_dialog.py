"""库体检对话框：只读报告 + 孤儿文件隔离 + 坏缩略图状态重置。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QLabel, QMessageBox, QPushButton, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from ..core.library_health import (
    HealthReport, quarantine_orphan_files, repair_bad_covers, scan_library_health,
)
from .animations import install_fade_in
from .frameless_dialog import FramelessDialog
from .models import format_size


class LibraryHealthDialog(FramelessDialog):
    changed = Signal()

    def __init__(self, catalog, vault_root: str | Path, parent=None):
        super().__init__(parent)
        self.catalog = catalog
        self.vault_root = Path(vault_root).expanduser().resolve()
        self.report = HealthReport()
        self.setObjectName("libraryHealthDialog")
        self.setWindowTitle("库体检")
        self.resize(760, 580)
        self.setMinimumSize(620, 440)
        self._build_ui()
        self.reload_report()
        install_fade_in(self, 130)

    def _build_ui(self) -> None:
        root = self.body_layout
        root.setContentsMargins(18, 14, 18, 12)
        root.setSpacing(10)
        title = QLabel("库体检", self)
        title.setObjectName("settingsTitle")
        root.addWidget(title)
        intro = QLabel(
            "只读扫描当前内容库。缺失文件、重复项只报告不自动处理；"
            "孤儿文件确认后移入库内隔离区（可恢复）；坏缩略图只重置封面状态，不动原书与原文件。",
            self,
        )
        intro.setObjectName("hintLabel")
        intro.setWordWrap(True)
        root.addWidget(intro)
        self.summary_label = QLabel("正在扫描…", self)
        self.summary_label.setObjectName("fieldLabel")
        self.summary_label.setWordWrap(True)
        root.addWidget(self.summary_label)
        self.tree = QTreeWidget(self)
        self.tree.setObjectName("healthTree")
        self.tree.setHeaderLabels(["检查项", "说明"])
        self.tree.setAlternatingRowColors(False)
        self.tree.setSelectionMode(QTreeWidget.SelectionMode.NoSelection)
        self.tree.setColumnWidth(0, 280)
        root.addWidget(self.tree, 1)
        bottom = QHBoxLayout()
        bottom.setSpacing(8)
        self.btn_rescan = QPushButton("重新检查", self)
        self.btn_rescan.setAutoDefault(False)
        self.btn_rescan.clicked.connect(self.reload_report)
        bottom.addWidget(self.btn_rescan)
        bottom.addStretch(1)
        self.btn_repair = QPushButton("重置坏缩略图…", self)
        self.btn_repair.setAutoDefault(False)
        self.btn_repair.setToolTip("只重置坏/缺失封面的状态，下次刷新重新生成；不改原书")
        self.btn_repair.clicked.connect(self._repair_covers)
        bottom.addWidget(self.btn_repair)
        self.btn_quarantine = QPushButton("隔离孤儿文件…", self)
        self.btn_quarantine.setAutoDefault(False)
        self.btn_quarantine.setToolTip("移入 .vault/quarantine/orphans/<时间戳>/，保留相对路径与清单，可手动恢复")
        self.btn_quarantine.clicked.connect(self._quarantine_orphans)
        bottom.addWidget(self.btn_quarantine)
        self.btn_close = QPushButton("关闭", self)
        self.btn_close.setObjectName("primaryButton")
        self.btn_close.setAutoDefault(False)
        self.btn_close.clicked.connect(self.accept)
        bottom.addWidget(self.btn_close)
        root.addLayout(bottom)

    def reload_report(self) -> HealthReport:
        try:
            self.report = scan_library_health(self.catalog, self.vault_root)
        except Exception as exc:
            self.report = HealthReport()
            self.summary_label.setText(f"扫描失败：{exc}")
            self.tree.clear()
            self.btn_quarantine.setEnabled(False)
            self.btn_repair.setEnabled(False)
            return self.report
        c = self.report.counts()
        self.summary_label.setText(
            f"已扫描 {self.report.scanned_items} 个条目 / {self.report.scanned_assets} 个资产 / "
            f"{self.report.scanned_files} 个库内文件：缺失资产 {c['missing_assets']} · "
            f"孤儿文件 {c['orphan_files']} · 坏缩略图 {c['missing_covers']} · "
            f"重复条目组 {c['duplicate_groups']}"
        )
        self._populate_tree()
        self.btn_quarantine.setEnabled(bool(self.report.orphan_files))
        self.btn_repair.setEnabled(bool(self.report.missing_covers))
        return self.report

    def _populate_tree(self) -> None:
        self.tree.clear()
        r = self.report
        if not r.has_issues:
            item = QTreeWidgetItem(["未发现问题", "库内文件、缩略图与重复项检查通过"])
            self.tree.addTopLevelItem(item)
            return
        if r.missing_assets:
            root = QTreeWidgetItem([f"缺失资产（{len(r.missing_assets)}）", "数据库有记录，库内文件不存在；只报告"])
            for e in r.missing_assets:
                child = QTreeWidgetItem([
                    f"{e.get('title') or e.get('item_id') or '未命名'} · {e.get('original_name') or e.get('rel_path')}",
                    str(e.get("reason") or "文件缺失"),
                ])
                child.setToolTip(0, str(e.get("rel_path") or ""))
                child.setToolTip(1, f"条目 {e.get('item_id')} · 资产 #{e.get('asset_id')}\n{e.get('rel_path')}")
                root.addChild(child)
            self.tree.addTopLevelItem(root)
            root.setExpanded(True)
        if r.orphan_files:
            total = sum(int(e.get("size") or 0) for e in r.orphan_files)
            root = QTreeWidgetItem([f"孤儿文件（{len(r.orphan_files)} · {format_size(total)}）", "库内存在但数据库未登记；可确认后隔离"])
            for e in r.orphan_files:
                child = QTreeWidgetItem([str(e.get("rel_path") or ""), format_size(e.get("size") or 0)])
                root.addChild(child)
            self.tree.addTopLevelItem(root)
            root.setExpanded(True)
        if r.missing_covers:
            root = QTreeWidgetItem([f"坏/缺失缩略图（{len(r.missing_covers)}）", "可重置封面状态后按需重建；不改原文件"])
            for e in r.missing_covers:
                child = QTreeWidgetItem([
                    f"{e.get('title') or e.get('item_id')} · {e.get('reason')}",
                    "手动封面" if e.get("manual") else "自动缩略图",
                ])
                child.setToolTip(1, str(e.get("cover_rel") or ""))
                root.addChild(child)
            self.tree.addTopLevelItem(root)
            root.setExpanded(True)
        if r.duplicate_groups:
            root = QTreeWidgetItem([f"重复条目组（{len(r.duplicate_groups)}）", "同名同作者条目；只报告，不自动合并"])
            for g in r.duplicate_groups:
                group_item = QTreeWidgetItem([
                    f"{g.get('title') or '未命名'} · {g.get('creator') or '无作者'} · {g.get('count')} 个条目",
                    "同名同作者",
                ])
                for a in g.get("items") or []:
                    child = QTreeWidgetItem([
                        f"{a.get('title') or '未命名'} · {a.get('id')}",
                        str(a.get("kind") or ""),
                    ])
                    group_item.addChild(child)
                root.addChild(group_item)
            self.tree.addTopLevelItem(root)
            root.setExpanded(True)

    def _quarantine_orphans(self) -> None:
        if not self.report.orphan_files:
            return
        answer = QMessageBox.question(
            self,
            "隔离孤儿文件",
            f"将把 {len(self.report.orphan_files)} 个未被数据库登记的库内文件移入 "
            ".vault/quarantine/orphans/<时间戳>/。\n\n"
            "不会删除文件，也不改原始来源文件；隔离区保留相对路径与 manifest.json 可手动恢复。是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            result = quarantine_orphan_files(self.catalog, self.vault_root, self.report)
        except Exception as exc:
            QMessageBox.warning(self, "隔离失败", f"无法隔离孤儿文件：\n{exc}")
            return
        moved = result.get("moved") or []
        skipped = result.get("skipped") or []
        self.changed.emit()
        self.reload_report()
        tail = f"\n隔离目录：\n{result.get('quarantine_dir')}" if result.get("quarantine_dir") else ""
        if skipped:
            tail += f"\n另有 {len(skipped)} 个跳过（文件已变化或不存在），可看 manifest.json。"
        QMessageBox.information(self, "隔离完成", f"已隔离 {len(moved)} 个孤儿文件（未删除）。{tail}")

    def _repair_covers(self) -> None:
        if not self.report.missing_covers:
            return
        answer = QMessageBox.question(
            self,
            "重置坏缩略图",
            f"将重置 {len(self.report.missing_covers)} 个条目的坏/缺失封面状态；"
            "只清理缩略图缓存或恢复自动封面，不改原书、原文件或条目内容。\n\n是否继续？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            fixed = repair_bad_covers(self.catalog, self.vault_root, self.report)
        except Exception as exc:
            QMessageBox.warning(self, "重置失败", f"无法重置坏缩略图：\n{exc}")
            return
        self.changed.emit()
        self.reload_report()
        QMessageBox.information(
            self, "已重置", f"已重置 {fixed} 个条目的封面状态；返回主界面刷新后会按需重新生成缩略图。"
        )
