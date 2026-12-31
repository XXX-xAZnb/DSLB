"""0.69.0：移动设备导入支持任意文件（文档等），并针对微信内置浏览器给出指引。"""
from __future__ import annotations

import urllib.parse
import urllib.request
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _get(url: str) -> bytes:
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.read()


def _post(url: str, data: bytes) -> None:
    req = urllib.request.Request(url, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        assert resp.status == 200


def test_mobile_import_page_offers_document_and_media_inputs(tmp_path):
    from dslb.core.device_transfer import TransferSession
    from dslb.core.planning import plan_candidates

    session = TransferSession("import", upload_dir=tmp_path / "uploads", host="127.0.0.1")
    url = session.start()
    try:
        page = _get(url).decode("utf-8")
        assert "选择文档 / 任意文件" in page and "选择照片 / 视频" in page
        assert 'accept="*/*"' in page and 'accept="image/*,video/*"' in page
        assert "MicroMessenger" in page and "在浏览器打开" in page
        assert "PDF" in page and "Word" in page and "Excel" in page and "PPT" in page

        docx = tmp_path / "uploads" / "周报.docx"
        _post(url + "upload?name=" + urllib.parse.quote("周报.docx"), b"PK\x03\x04docx-bytes")
        assert docx.read_bytes() == b"PK\x03\x04docx-bytes"
        drafts, errors = plan_candidates([docx])
        assert not errors and len(drafts) == 1
        assert drafts[0].kind == "docs" and drafts[0].detected_family == "document"

        unknown = tmp_path / "uploads" / "资料包.zip"
        _post(url + "upload?name=" + urllib.parse.quote("资料包.zip"), b"PK\x03\x04zip")
        drafts, errors = plan_candidates([unknown])
        assert not errors and len(drafts) == 1 and drafts[0].kind == "docs"
    finally:
        session.stop()


def test_import_dialog_hint_mentions_documents_and_wechat_browser(qapp):
    from dslb.ui.device_transfer_dialog import DeviceTransferDialog

    dialog = DeviceTransferDialog(mode="import", host="127.0.0.1")
    dialog.show()
    qapp.processEvents()
    try:
        hint = dialog.hint_label.text()
        assert "文档" in hint and "浏览器" in hint and "微信" in hint
        assert dialog.qr_label.pixmap() is not None and not dialog.qr_label.pixmap().isNull()
        assert "等待" in dialog.status_label.text()
    finally:
        dialog.reject()
        qapp.processEvents()
