"""终末地工业风「帮助与关于」弹窗：版本、技术栈、路线图、快捷键、文档入口。"""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QVBoxLayout,
    QWidget,
)

from .. import (
    APP_NAME, AUTHOR_CREDIT, BRAND_NAME, COPYRIGHT_LINE, GITHUB_URL, OWNER_GITHUB_URL, __version__,
)
from .animations import install_fade_in
from .endfield import CutCornerButton, brand_pixmap
from .frameless_dialog import FramelessDialog


class AboutDialog(FramelessDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("aboutDialog")
        self.setWindowTitle(f"帮助与关于 — {APP_NAME}")
        self.resize(780, 690)
        self.setMinimumSize(700, 600)
        self._build_ui()
        install_fade_in(self, 140)

    def _card(self, root: QVBoxLayout, heading: str) -> QVBoxLayout:
        title = QLabel(heading)
        title.setObjectName("aboutIndex")
        root.addWidget(title)
        frame = QFrame(self)
        frame.setObjectName("card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(6)
        root.addWidget(frame)
        return layout

    def _row(self, layout: QVBoxLayout, code: str, text: str) -> None:
        row = QHBoxLayout()
        row.setSpacing(10)
        idx = QLabel(code)
        idx.setObjectName("aboutIndex")
        idx.setFixedWidth(64)
        idx.setAlignment(Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignLeft)
        val = QLabel(text)
        val.setWordWrap(True)
        val.setObjectName("aboutBody")
        row.addWidget(idx)
        row.addWidget(val, 1)
        layout.addLayout(row)

    def _build_ui(self) -> None:
        root = self.body_layout
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        header = QFrame(self)
        header.setObjectName("aboutHeader")
        hl = QHBoxLayout(header)
        hl.setContentsMargins(22, 16, 22, 16)
        hl.setSpacing(12)
        logo = QLabel(header)
        logo.setPixmap(brand_pixmap(42))
        hl.addWidget(logo)
        texts = QVBoxLayout()
        texts.setSpacing(2)
        title = QLabel(BRAND_NAME, header)
        title.setObjectName("aboutTitle")
        sub = QLabel("帮助与关于  //  HELP & ABOUT", header)
        sub.setObjectName("aboutSub")
        texts.addWidget(title)
        texts.addWidget(sub)
        hl.addLayout(texts, 1)
        ver = QLabel(f"VER {__version__}", header)
        ver.setObjectName("aboutIndex")
        hl.addWidget(ver, 0, Qt.AlignmentFlag.AlignTop)
        root.addWidget(header)

        body = QVBoxLayout()
        body.setContentsMargins(22, 16, 22, 16)
        body.setSpacing(10)

        c1 = self._card(body, "// SYSTEM  系统信息")
        for line in (
            "DS'Local Base（DSLB）是一个本地优先的内容库、播放与阅读中心。",
            f"版本 {__version__} · Windows 原生桌面应用（PySide6 / Qt 6）",
            "本地优先：内容、封面、进度与下载数据默认保存在主库中，不上传云端。",
            AUTHOR_CREDIT,
            f"{COPYRIGHT_LINE}",
            "开源组件：PySide6（LGPL-3.0）、libmpv / FFmpeg、7-Zip、yt-dlp（Unlicense）、libtorrent（BSD-3-Clause）等；版权归原作者所有。",
            "等高线底纹：Hero Patterns — Topography by Steve Schoger（CC BY 4.0，heropatterns.com）",
        ):
            lbl = QLabel(line)
            lbl.setWordWrap(True)
            lbl.setObjectName("aboutBody")
            c1.addWidget(lbl)
        gh = QLabel(
            f'GitHub：<a href="{OWNER_GITHUB_URL}">HATAYA-Xiao</a> · '
            f'<a href="{GITHUB_URL}">予诺-Fathom</a>',
            self,
        )
        gh.setObjectName("aboutBody")
        gh.setOpenExternalLinks(True)
        gh.setTextInteractionFlags(Qt.TextInteractionFlag.TextBrowserInteraction)
        c1.addWidget(gh)

        c2 = self._card(body, "// FEATURES  功能")
        self._row(c2, "LIB", "导入识别、分类标签、整理合并拆分、回收站与库导出/转移")
        self._row(c2, "PLAY", "内置视频 / 音乐播放器、TXT / EPUB / PDF / 漫画阅读与进度记忆")
        self._row(c2, "DL", "订阅、下载队列、网盘、B 站、资源站、在线音乐与自动入库")
        self._row(c2, "META", "Bangumi / 网易云 / QQ音乐 / TVmaze / Open Library / 维基百科刮削")

        c3 = self._card(body, "// SHORTCUTS  快捷键")
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(4)
        shortcuts = [
            ("Ctrl+O", "导入文件"),
            ("Ctrl+Shift+O", "导入文件夹"),
            ("Ctrl+E", "编辑 / 整理"),
            ("Delete", "删除所选条目"),
        ("Ctrl+1 / 3", "图标 / 详细视图"),
            ("Ctrl+F", "聚焦搜索"),
            ("F5", "刷新"),
            ("Ctrl+A", "全选"),
            ("Ctrl+B", "显示/隐藏侧栏"),
            ("Ctrl+,", "设置中心"),
            ("Ctrl+Q", "退出 DSLB"),
        ]
        for i, (key, desc) in enumerate(shortcuts):
            k = QLabel(key)
            k.setObjectName("aboutKey")
            d = QLabel(desc)
            d.setObjectName("aboutBody")
            row, col = divmod(i, 2)
            pair = QHBoxLayout()
            pair.setSpacing(8)
            k.setFixedWidth(98)
            pair.addWidget(k)
            pair.addWidget(d, 1)
            wrap = QWidget()
            wrap.setLayout(pair)
            grid.addWidget(wrap, row, col)
        c3.addLayout(grid)

        body.addStretch(1)
        root.addLayout(body, 1)

        footer = QFrame(self)
        footer.setObjectName("settingsFooter")
        fl = QHBoxLayout(footer)
        fl.setContentsMargins(22, 10, 22, 10)
        fl.setSpacing(10)
        docs = Path(__file__).resolve().parents[3] / "docs"
        hint = QLabel(
            f"文档目录：{docs}"
            if docs.exists()
            else f"{AUTHOR_CREDIT}  ·  本地优先，数据属于你。"
        )
        hint.setObjectName("hintLabel")
        hint.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        fl.addWidget(hint, 1)
        if docs.exists():
            btn_docs = CutCornerButton("打开文档目录", footer, variant="ghost")
            btn_docs.clicked.connect(self._open_docs)
            fl.addWidget(btn_docs)
        btn_close = CutCornerButton("关闭", footer, variant="primary")
        btn_close.setAutoDefault(False)
        btn_close.clicked.connect(self.accept)
        fl.addWidget(btn_close)
        root.addWidget(footer)

    def _open_docs(self) -> None:
        docs = Path(__file__).resolve().parents[3] / "docs"
        if not docs.exists():
            QMessageBox.information(self, "文档目录", "源码仓库的 docs 目录不存在（可能是安装版）。")
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(docs)))
