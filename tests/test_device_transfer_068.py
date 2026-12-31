"""0.68.0：移动设备导入/导出（本地 HTTP 互传会话 + 二维码对话框 + 主窗口入口）。"""
from __future__ import annotations

import hashlib
import io
import json
import shutil
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path

import pytest


@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def _post(url: str, data: bytes) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=5) as resp:
        return resp.status, resp.read()


def _get(url: str) -> tuple[int, bytes]:
    with urllib.request.urlopen(url, timeout=5) as resp:
        return resp.status, resp.read()


def _add_item(vault, kind: str = "anime", title: str = "作品", name: str = "clip.mp4") -> str:
    c = vault.catalog
    item_id = c.create_item(kind, title)
    rel = f"library/{kind}/{item_id}/{name}"
    path = vault.root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * 16)
    sha = hashlib.sha256(rel.encode("utf-8")).hexdigest()
    c.add_asset(
        item_id,
        kind="video" if name.endswith(".mp4") else "image",
        rel_path=rel,
        original_name=name,
        format=name.rsplit(".", 1)[-1],
        size=16,
        sha256=sha,
    )
    return item_id


def test_import_session_upload_token_guard_and_name_handling(tmp_path):
    from dslb.core.device_transfer import TransferSession

    upload_dir = tmp_path / "uploads"
    received: list[Path] = []
    session = TransferSession(
        "import", upload_dir=upload_dir, host="127.0.0.1", on_upload=received.append
    )
    url = session.start()
    try:
        assert session.port > 0 and url.endswith("/")
        status, body = _get(url)
        assert status == 200
        page = body.decode("utf-8")
        assert "导入到电脑" in page and "upload?name=" in page

        name = urllib.parse.quote("测试 文件.txt")
        status, body = _post(url + "upload?name=" + name, "hello 世界".encode("utf-8"))
        assert status == 200 and json.loads(body)["ok"] is True
        saved = upload_dir / "测试 文件.txt"
        assert saved.read_bytes() == "hello 世界".encode("utf-8")
        assert received == [saved]

        # 同名不覆盖，自动加序号
        _post(url + "upload?name=" + name, b"second")
        assert (upload_dir / "测试 文件 (1).txt").read_bytes() == b"second"

        # 路径穿越只保留文件名，仍落在上传目录内
        evil = urllib.parse.quote("../../evil.txt")
        _post(url + "upload?name=" + evil, b"evil")
        assert (upload_dir / "evil.txt").read_bytes() == b"evil"
        assert not (tmp_path / "evil.txt").exists()

        # 空文件也能上传（Content-Length: 0）
        status, _body = _post(url + "upload?name=empty.txt", b"")
        assert status == 200
        assert (upload_dir / "empty.txt").read_bytes() == b""

        # 错误令牌 / 非上传路由一律 404
        with pytest.raises(urllib.error.HTTPError) as exc:
            _get(url.replace(session.token, "wrong-token"))
        assert exc.value.code == 404
        with pytest.raises(urllib.error.HTTPError) as exc:
            _get(url + "file/0")
        assert exc.value.code == 404
    finally:
        session.stop()

    # 调用方提供的目录不会被 cleanup_upload_dir 删掉
    session.cleanup_upload_dir()
    assert upload_dir.is_dir()


def test_export_session_lists_files_and_serves_zip(tmp_path):
    from dslb.core.device_transfer import TransferSession

    a = tmp_path / "a.txt"
    a.write_text("alpha", encoding="utf-8")
    b = tmp_path / "b.bin"
    b.write_bytes(b"\x00\x01\x02")
    missing = tmp_path / "missing.mp4"
    session = TransferSession("export", files=[a, b, missing], host="127.0.0.1")
    url = session.start()
    try:
        assert [name for name, _path in session.entries] == ["a.txt", "b.bin"]
        _status, page = _get(url)
        text = page.decode("utf-8")
        assert "a.txt" in text and "b.bin" in text and "zip" in text

        assert _get(url + "file/0")[1] == b"alpha"
        assert _get(url + "file/1")[1] == b"\x00\x01\x02"
        with pytest.raises(urllib.error.HTTPError) as exc:
            _get(url + "file/2")
        assert exc.value.code == 404

        archive = zipfile.ZipFile(io.BytesIO(_get(url + "zip")[1]))
        assert sorted(archive.namelist()) == ["a.txt", "b.bin"]
        assert archive.read("a.txt") == b"alpha"

        # 导出会话不接受上传
        with pytest.raises(urllib.error.HTTPError) as exc:
            _post(url + "upload?name=x.txt", b"x")
        assert exc.value.code == 404
    finally:
        session.stop()


def test_device_transfer_dialog_import_upload_accept_and_reject_cleanup(qapp):
    from dslb.ui.device_transfer_dialog import DeviceTransferDialog

    dialog = DeviceTransferDialog(mode="import", host="127.0.0.1")
    dialog.show()
    qapp.processEvents()
    upload_dir = Path(dialog._session.upload_dir)
    try:
        assert dialog.qr_label.pixmap() is not None and not dialog.qr_label.pixmap().isNull()
        assert not dialog.btn_primary.isEnabled()
        assert "等待" in dialog.status_label.text()
        url = dialog._url
        _status, page = _get(url)
        qapp.processEvents()
        assert "设备已连接" in dialog.status_label.text()

        _post(url + "upload?name=photo.jpg", b"jpeg-data")
        qapp.processEvents()
        assert [p.name for p in dialog.uploaded_files] == ["photo.jpg"]
        assert dialog.btn_primary.isEnabled()
        assert "1 个文件" in dialog.status_label.text()

        dialog.accept()
        qapp.processEvents()
        # 接收后目录交给主窗口导入流程清理，此时仍保留
        assert (upload_dir / "photo.jpg").read_bytes() == b"jpeg-data"
    finally:
        if dialog.isVisible():
            dialog.close()
        shutil.rmtree(upload_dir, ignore_errors=True)

    # 未上传就取消：服务停止且临时目录被清理
    rejected = DeviceTransferDialog(mode="import", host="127.0.0.1")
    rejected.show()
    qapp.processEvents()
    dlg_dir = Path(rejected._session.upload_dir)
    assert dlg_dir.is_dir()
    rejected.reject()
    qapp.processEvents()
    assert not dlg_dir.exists()
    with pytest.raises(Exception):
        _get(rejected._url)


def test_main_window_mobile_import_and_export_wiring(qapp, vault, tmp_path, monkeypatch):
    from dslb.config import AppConfig
    from dslb.ui import main_window as mw_mod
    from dslb.ui.main_window import MainWindow

    item_a = _add_item(vault, "anime", "作品 A", "a.mp4")
    item_b = _add_item(vault, "photo", "作品 B", "b.png")
    w = MainWindow(
        vault,
        config=AppConfig(
            vault_root=str(vault.root), default_view="detail",
            auto_thumbnails=False, close_to_tray=False,
        ),
    )
    w.show()
    qapp.processEvents()
    try:
        import_texts = [a.text() for a in w._import_menu.actions()]
        assert "通过移动设备导入…" in import_texts

        rows = [{"id": item_a, "favorite": 0}, {"id": item_b, "favorite": 0}]
        export_files = w._mobile_export_files(rows)
        assert [p.name for p in export_files] == ["a.mp4", "b.png"]

        menu = w._build_item_context_menu(rows)
        export_actions = [a for a in menu.actions() if a.text() == "导出到移动设备…"]
        assert len(export_actions) == 1 and export_actions[0].isEnabled()

        missing_menu = w._build_item_context_menu([{"id": "missing", "favorite": 0}])
        missing_actions = [a for a in missing_menu.actions() if a.text() == "导出到移动设备…"]
        assert len(missing_actions) == 1 and not missing_actions[0].isEnabled()

        # 多文件作品的文件选择窗口也能对单个文件导出
        from dslb.ui.asset_picker_dialog import AssetPickerDialog

        # 只验证菜单接线，不启动真实缩略图线程（避免破坏后续测试的线程环境）
        monkeypatch.setattr(AssetPickerDialog, "_start_thumb_worker", lambda self: None)
        picker = AssetPickerDialog(vault.catalog, vault.root, item_a)
        picker.show()
        qapp.processEvents()
        try:
            asset_id = int(vault.catalog.list_assets(item_a)[0]["id"])
            asset_menu = picker._build_context_menu(asset_id)
            asset_actions = [a for a in asset_menu.actions() if a.text() == "导出到移动设备…"]
            assert len(asset_actions) == 1 and asset_actions[0].isEnabled()
        finally:
            picker.close()
            qapp.processEvents()

        # 模拟扫码上传完成并确认：走原扫描/导入入口，临时文件归主窗口清理
        upload_dir = tmp_path / "mobile_in"
        upload_dir.mkdir()
        upload_file = upload_dir / "incoming.txt"
        upload_file.write_text("incoming", encoding="utf-8")
        opened: list[list[Path]] = []

        class FakeMobileDialog:
            def __init__(self, parent=None, *, mode, files=None, host=None, vault_root=None):
                self.mode = mode
                self.uploaded_files = [upload_file] if mode == "import" else []

            def exec(self):
                from PySide6.QtWidgets import QDialog

                return QDialog.DialogCode.Accepted

        monkeypatch.setattr(mw_mod, "DeviceTransferDialog", FakeMobileDialog)
        monkeypatch.setattr(w, "_open_import_dialog", lambda paths: opened.append(list(paths)))
        w.import_from_mobile()
        assert opened == [[upload_file]]
        assert upload_dir in w._mobile_import_dirs

        # 成功的源文件清理；失败的源文件保留
        w._cleanup_mobile_import_dirs(set())
        assert not upload_file.exists() and not upload_dir.exists()
        assert not w._mobile_import_dirs

        keep_dir = tmp_path / "mobile_in_2"
        keep_dir.mkdir()
        keep_file = keep_dir / "retry.txt"
        keep_file.write_text("retry", encoding="utf-8")
        w._mobile_import_dirs.add(keep_dir)
        w._cleanup_mobile_import_dirs({str(keep_file)})
        assert keep_file.exists() and keep_dir in w._mobile_import_dirs
        w._cleanup_mobile_import_dirs(set())
        assert not keep_dir.exists() and not w._mobile_import_dirs
    finally:
        w._quitting = True
        w.close()
        qapp.processEvents()
