"""优化第一批（Must 2/6/7）：封面修复保留原件、GBK 解码、回收站分类引用保护。"""
from __future__ import annotations

import hashlib
import io
import json

import pytest
from PIL import Image


def _make_item(vault, kind: str = "book", title: str = "测试"):
    return vault.catalog.create_item(kind, title)


def test_repair_bad_covers_keeps_manual_and_scraped_originals(tmp_path):
    from dslb.core.library_health import repair_bad_covers, scan_library_health
    from dslb.core.thumbnails import ThumbnailService
    from dslb.core.vault import Vault

    vault = Vault.open(tmp_path / "vault")
    try:
        catalog = vault.catalog
        service = ThumbnailService(catalog, vault.root)
        source = tmp_path / "cover.jpg"
        Image.new("RGB", (32, 32), (20, 120, 220)).save(source, format="JPEG")

        manual_id = _make_item(vault, "book", "手动封面")
        service.set_manual_cover(manual_id, source)
        manual_cover = vault.root / ".vault" / "covers" / f"{manual_id}.jpg"
        assert manual_cover.is_file()

        scraped_id = _make_item(vault, "book", "刮削封面")
        buf = io.BytesIO()
        Image.new("RGB", (32, 32), (220, 80, 40)).save(buf, format="JPEG")
        service.set_scraped_cover(scraped_id, buf.getvalue())
        scraped_cover = vault.root / ".vault" / "covers" / f"{scraped_id}.jpg"
        assert scraped_cover.is_file()

        # 缩略图缓存缺失（模拟换机/清理 thumbs），但显式封面原件完好
        for item_id in (manual_id, scraped_id):
            thumb = vault.root / ".vault" / "thumbs" / f"{item_id}.jpg"
            thumb.unlink(missing_ok=True)
            catalog.set_cover_rel(item_id, f".vault/thumbs/{item_id}.jpg")

        report = scan_library_health(catalog, vault.root)
        explicit = {e["item_id"] for e in report.missing_covers if e.get("explicit")}
        assert {manual_id, scraped_id} <= explicit

        fixed = repair_bad_covers(catalog, vault.root, report)
        assert fixed >= 2
        assert manual_cover.is_file(), "手动封面原件被误删"
        assert scraped_cover.is_file(), "刮削封面原件被误删"
        manual_meta = json.loads(catalog.get_item(manual_id)["meta_json"])
        scraped_meta = json.loads(catalog.get_item(scraped_id)["meta_json"])
        assert manual_meta.get("cover_mode") == "manual"
        assert scraped_meta.get("cover_mode") == "scraped"
        assert catalog.get_item(manual_id)["cover_rel"] is None
        assert catalog.get_item(scraped_id)["cover_rel"] is None
    finally:
        vault.close()


def test_gbk_text_and_html_not_misdecoded_as_utf16(tmp_path):
    from dslb.core.readers import _decode_html, read_text_auto

    text = "中文测试内容"
    raw_gbk = text.encode("gb18030")
    assert len(raw_gbk) % 2 == 0  # 偶数长度 GB18030 正是旧实现误走 utf-16 的情况

    gbk_file = tmp_path / "gbk.txt"
    gbk_file.write_bytes(raw_gbk)
    decoded, encoding = read_text_auto(gbk_file)
    assert decoded == text
    assert encoding.lower() in ("gb18030", "gbk")
    assert _decode_html(raw_gbk) == text

    # 带 BOM 的 UTF-16 仍应正常解码
    raw_utf16 = text.encode("utf-16")
    utf16_file = tmp_path / "utf16.txt"
    utf16_file.write_bytes(raw_utf16)
    assert read_text_auto(utf16_file)[0] == text
    assert _decode_html(raw_utf16) == text


def test_delete_custom_category_refused_while_trash_references_it(tmp_path):
    from dslb.core.organize import LibraryManager
    from dslb.core.vault import Vault

    vault = Vault.open(tmp_path / "vault")
    try:
        catalog = vault.catalog
        custom = catalog.create_category("临时分类")
        key = custom["key"]
        item_id = catalog.create_item(key, "资料A")
        rel = f"library/{key}/{item_id}/a.txt"
        path = vault.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("data", encoding="utf-8")
        catalog.add_asset(
            item_id, kind="text", rel_path=rel, original_name="a.txt", format="txt",
            size=4, sha256=hashlib.sha256(rel.encode("utf-8")).hexdigest(),
        )
        manager = LibraryManager(catalog, vault.root)
        manager.delete_items([item_id])
        assert catalog.get_item(item_id) is None

        with pytest.raises(ValueError) as exc:
            catalog.delete_category(key)
        assert "回收站" in str(exc.value)

        trash = manager.list_trash()
        assert trash and trash[0]["item_id"] == item_id
        manager.restore_trash(trash[0]["trash_id"])
        assert catalog.get_item(item_id) is not None
    finally:
        vault.close()
