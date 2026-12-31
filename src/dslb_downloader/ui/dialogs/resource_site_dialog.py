"""添加 / 编辑资源站入口。"""
from __future__ import annotations

from typing import Any

from PySide6.QtWidgets import QDialog, QHBoxLayout, QLineEdit, QPushButton, QVBoxLayout

from ..widgets import NoticeBar, make_label


class ResourceSiteDialog(QDialog):
    def __init__(self, runtime: Any, site: dict[str, Any] | None = None, parent=None):
        super().__init__(parent)
        self.runtime = runtime
        self.site = dict(site) if isinstance(site, dict) else None
        self.saved_site: dict[str, Any] | None = None
        self.setWindowTitle("编辑资源站" if self.site else "添加资源站")
        self.setModal(True)
        self.setMinimumWidth(540)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(10)
        root.addWidget(make_label("资源站", "Eyebrow"))
        root.addWidget(make_label("编辑资源站" if self.site else "添加资源站", "PageTitle"))
        root.addWidget(
            make_label(
                "填写网站名称和入口网址；之后可从资源站页打开内置浏览器，登录状态会保存在本机。",
                "PageSubtitle",
                wrap=True,
            )
        )
        root.addWidget(make_label("名称", "FieldLabel"))
        self.name_edit = QLineEdit(str((self.site or {}).get("name") or ""))
        self.name_edit.setPlaceholderText("例如：我的常用资源站")
        self.name_edit.setMaxLength(80)
        root.addWidget(self.name_edit)
        root.addWidget(make_label("网址", "FieldLabel"))
        self.url_edit = QLineEdit(str((self.site or {}).get("url") or ""))
        self.url_edit.setPlaceholderText("https://example.com")
        root.addWidget(self.url_edit)
        root.addWidget(make_label("备注（可选）", "FieldLabel"))
        self.note_edit = QLineEdit(str((self.site or {}).get("note") or ""))
        self.note_edit.setPlaceholderText("例如：看漫画 / 找电子书")
        self.note_edit.setMaxLength(300)
        root.addWidget(self.note_edit)
        self.notice = NoticeBar("", "info")
        self.notice.hide()
        root.addWidget(self.notice)
        row = QHBoxLayout()
        row.setSpacing(8)
        row.addStretch(1)
        cancel = QPushButton("取消")
        cancel.setObjectName("Secondary")
        cancel.clicked.connect(self.reject)
        row.addWidget(cancel)
        save = QPushButton("保存")
        save.setObjectName("Primary")
        save.clicked.connect(self._save)
        row.addWidget(save)
        root.addLayout(row)
        self.name_edit.setFocus()
        self.name_edit.selectAll()

    def _save(self) -> None:
        try:
            saved = self.runtime.save_resource_site(
                self.name_edit.text(),
                self.url_edit.text(),
                self.note_edit.text(),
                site_id=(self.site or {}).get("id"),
            )
        except Exception as exc:  # noqa: BLE001
            self.notice.set_state(f"保存失败：{exc}", "danger")
            self.notice.show()
            return
        self.saved_site = dict(saved or {})
        self.accept()


__all__ = ["ResourceSiteDialog"]
