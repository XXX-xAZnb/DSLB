"""手动添加下载对话框：填入下载地址/磁力，或选择本地 .torrent 种子文件。"""
from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from PySide6.QtWidgets import (
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QVBoxLayout,
)

from ..widgets import NoticeBar, make_label


class ManualDownloadDialog(QDialog):
    """返回 ``payload``：source（URL/magnet/本地绝对路径）、title、file_path、kind、media_type。"""

    def __init__(self, runtime, parent=None, *, initial_url: str = ""):
        super().__init__(parent)
        self.runtime = runtime
        self.payload: dict[str, str] | None = None
        self.file_path: str = ""
        self.setWindowTitle("添加下载")
        self.setModal(True)
        self.resize(680, 430)
        self.setMinimumSize(560, 360)

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 18)
        root.setSpacing(10)
        root.addWidget(make_label("添加下载", "Eyebrow"))
        root.addWidget(make_label("添加下载", "PageTitle"))
        root.addWidget(
            make_label(
                "填入下载地址/磁力链接，或选择本地 .torrent 种子文件；由内置引擎自动识别并创建下载任务。",
                "PageSubtitle",
                wrap=True,
            )
        )

        root.addWidget(make_label("下载地址 / 磁力链接", "FieldLabel"))
        self.url_edit = QLineEdit(initial_url)
        self.url_edit.setPlaceholderText("https://… 直链 / 网页链接 / .torrent 地址，或 magnet:?xt=urn:btih:…")
        self.url_edit.setClearButtonEnabled(True)
        self.url_edit.returnPressed.connect(self._submit)
        self.url_edit.textEdited.connect(self._on_url_edited)
        root.addWidget(self.url_edit)

        root.addWidget(make_label("本地种子文件（可选，优先于上方地址）", "FieldLabel"))
        file_row = QHBoxLayout()
        file_row.setSpacing(8)
        self.file_label = make_label("未选择本地种子文件", "CardMeta")
        self.file_label.setToolTip("")
        file_row.addWidget(self.file_label, 1)
        self.clear_file_button = QPushButton("清除")
        self.clear_file_button.setObjectName("Ghost")
        self.clear_file_button.clicked.connect(self._clear_selected_file)
        self.clear_file_button.setVisible(False)
        file_row.addWidget(self.clear_file_button)
        self.choose_button = QPushButton("选择种子文件…")
        self.choose_button.setObjectName("Secondary")
        self.choose_button.clicked.connect(self._choose_file)
        file_row.addWidget(self.choose_button)
        root.addLayout(file_row)

        root.addWidget(make_label("任务标题（可选）", "FieldLabel"))
        self.title_edit = QLineEdit()
        self.title_edit.setPlaceholderText("留空则用文件名 / 链接自动生成标题")
        self.title_edit.returnPressed.connect(self._submit)
        root.addWidget(self.title_edit)

        self.notice = NoticeBar("", "info")
        self.notice.set_state("", "info")
        root.addWidget(self.notice)

        root.addWidget(
            make_label(
                "支持 HTTP/HTTPS 直链、网页视频链接（内置 yt-dlp 解析）、磁力链接与 .torrent 地址/本地文件。"
                "磁力与种子下载需要等待做种/对端连接，下载页会显示做种数、对端数与已等待时长；"
                "手动添加的默认媒体类型为番剧。",
                "Hint",
                wrap=True,
            )
        )
        root.addStretch(1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        self.cancel_button = QPushButton("取消")
        self.cancel_button.setObjectName("Secondary")
        self.cancel_button.clicked.connect(self.reject)
        footer.addWidget(self.cancel_button)
        self.submit_button = QPushButton("开始下载")
        self.submit_button.setObjectName("Primary")
        self.submit_button.setDefault(True)
        self.submit_button.clicked.connect(self._submit)
        footer.addWidget(self.submit_button)
        root.addLayout(footer)
        self.url_edit.setFocus()
        if initial_url:
            self.url_edit.selectAll()

    def _set_error(self, message: str) -> None:
        self.notice.set_state(message, "danger")

    def _clear_error(self) -> None:
        self.notice.set_state("", "info")

    def _on_url_edited(self, _text: str) -> None:
        # 用户在地址框重新输入/粘贴地址时，清掉之前选择的本地文件，避免文件优先级造成意外
        if self.file_path:
            self._clear_selected_file()

    def _choose_file(self) -> None:
        start_dir = str(Path(self.file_path).parent) if self.file_path else ""
        if not start_dir:
            downloads = Path.home() / "Downloads"
            start_dir = str(downloads if downloads.is_dir() else Path.home())
        selected, _selected_filter = QFileDialog.getOpenFileName(
            self,
            "选择种子文件",
            start_dir,
            "种子文件 (*.torrent);;所有文件 (*)",
        )
        path = str(selected or "").strip()
        if not path:
            return
        self.file_path = path
        name = Path(path).name
        self.file_label.setText(f"已选择：{name}")
        self.file_label.setToolTip(path)
        self.clear_file_button.setVisible(True)
        self._clear_error()

    def _clear_selected_file(self) -> None:
        self.file_path = ""
        self.file_label.setText("未选择本地种子文件")
        self.file_label.setToolTip("")
        self.clear_file_button.setVisible(False)

    @staticmethod
    def _default_title(source: str, kind: str) -> str:
        if kind == "magnet":
            try:
                query = parse_qs(urlsplit(source).query)
                values = query.get("dn") or []
                if values and str(values[0]).strip():
                    return str(values[0]).strip()
            except Exception:  # noqa: BLE001
                pass
            return "磁力下载任务"
        if kind in ("url", "torrent_url"):
            try:
                parts = urlsplit(source)
                name = unquote(Path(parts.path).name).strip()
                if name.casefold().endswith(".torrent"):
                    name = name[: -len(".torrent")].rstrip(". ")
                if name:
                    return name
                if parts.hostname:
                    return parts.hostname
            except Exception:  # noqa: BLE001
                pass
            return "下载任务"
        return "下载任务"

    def _submit(self) -> None:
        url = self.url_edit.text().strip()
        title = self.title_edit.text().strip()
        file_path = self.file_path.strip()
        if file_path:
            path = Path(file_path)
            if not path.is_file():
                self._set_error(f"种子文件不存在：{file_path}")
                return
            if path.suffix.casefold() != ".torrent":
                self._set_error("请选择 .torrent 格式的种子文件")
                return
            resolved = str(path.resolve())
            self.payload = {
                "source": resolved,
                "file_path": resolved,
                "url": "",
                "title": title or path.stem or "种子下载任务",
                "kind": "torrent_file",
                "media_type": "anime",
            }
            self._clear_error()
            self.accept()
            return
        if not url:
            self._set_error("请输入下载地址，或选择一个 .torrent 种子文件")
            return
        low = url.casefold()
        if low.startswith("magnet:"):
            if "xt=urn:btih:" not in low and "xt=urn:btmh:" not in low:
                self._set_error("磁力链接缺少 xt=urn:btih: 或 xt=urn:btmh: 信息")
                return
            kind = "magnet"
            default_title = self._default_title(url, kind)
        elif low.startswith(("http://", "https://")):
            parts = urlsplit(url)
            if not parts.hostname:
                self._set_error("下载地址缺少主机名，请检查 URL")
                return
            kind = "torrent_url" if parts.path.casefold().endswith(".torrent") else "url"
            default_title = self._default_title(url, kind)
        else:
            self._set_error("下载地址需以 http://、https:// 或 magnet: 开头；本地种子请点击「选择种子文件…」")
            return
        self.payload = {
            "source": url,
            "file_path": "",
            "url": url,
            "title": title or default_title,
            "kind": kind,
            "media_type": "anime",
        }
        self._clear_error()
        self.accept()


__all__ = ["ManualDownloadDialog"]
