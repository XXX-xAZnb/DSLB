import hashlib
import zipfile

from dslb.core.importer import ImportService, sha256_file


def _epub(path, title="测试之书", creator="某作者"):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            '<?xml version="1.0"?><container xmlns="urn:oasis:names:tc:opendocument:xmlns:container" version="1.0">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles></container>',
        )
        zf.writestr(
            "OEBPS/content.opf",
            f'<?xml version="1.0" encoding="utf-8"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
            f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"><dc:title>{title}</dc:title>'
            f'<dc:creator>{creator}</dc:creator><dc:language>zh</dc:language></metadata></package>',
        )


def test_single_file_copy_and_metadata(vault, make_file):
    src = make_file("demo.txt", "第一章 你好，世界\n")
    before = src.read_bytes()
    svc = ImportService(vault.catalog, vault.root)
    rep = svc.import_paths([src])
    assert len(rep.copied) == 1 and not rep.errors and not rep.duplicates
    item_id = rep.item_ids[0]
    item = vault.catalog.get_item(item_id)
    assert item["kind"] == "novel" and item["title"] == "demo"
    assert item["asset_count"] == 1 and item["total_size"] == len(before)
    assets = vault.catalog.list_assets(item_id)
    a = assets[0]
    assert a["kind"] == "text" and a["format"] == "txt" and a["role"] == "main"
    assert a["sha256"] == hashlib.sha256(before).hexdigest() == sha256_file(src)
    assert a["rel_path"] == f"library/novel/{item_id}/demo.txt"
    copied = vault.root / a["rel_path"]
    assert copied.read_bytes() == before
    # 原件未动、未被删除
    assert src.read_bytes() == before


def test_duplicate_sha_skips_new_item(vault, make_file):
    a = make_file("one.txt", "same-content")
    b = make_file("other-name.txt", "same-content")
    other = make_file("different.txt", "different-content")
    svc = ImportService(vault.catalog, vault.root)
    r1 = svc.import_paths([a])
    r2 = svc.import_paths([b])
    assert len(r1.copied) == 1
    assert len(r2.duplicates) == 1 and not r2.copied
    assert r2.duplicates[0].item_id == r1.item_ids[0]
    assert vault.catalog.counts_by_kind()["all"] == 1
    r3 = svc.import_paths([other])
    assert len(r3.copied) == 1 and vault.catalog.counts_by_kind()["all"] == 2
    assert vault.catalog.stats()["assets"] == 2


def test_folder_import_preserves_structure(vault, make_file, tmp_path):
    folder = tmp_path / "src" / "葬送的芙莉莲"
    (folder / "sub").mkdir(parents=True)
    (folder / "01.mkv").write_bytes(b"episode-one")
    (folder / "02.mkv").write_bytes(b"episode-two")
    (folder / "sub" / "01.ass").write_text("subtitle", encoding="utf-8")
    (folder / "note.xyz").write_bytes(b"ignored")
    (folder / "Thumbs.db").write_bytes(b"ignored")
    svc = ImportService(vault.catalog, vault.root)
    rep = svc.import_folder(folder)
    assert len(rep.copied) == 3 and not rep.errors, rep.outcomes
    item_id = rep.item_ids[0]
    item = vault.catalog.get_item(item_id)
    assert item["kind"] == "movie" and item["title"] == "葬送的芙莉莲"
    assets = {a["original_name"]: a for a in vault.catalog.list_assets(item_id)}
    assert set(assets) == {"01.mkv", "02.mkv", "01.ass"}
    assert assets["01.ass"]["role"] == "subtitle" and assets["01.ass"]["kind"] == "subtitle"
    assert assets["01.ass"]["rel_path"].endswith("/sub/01.ass")
    assert (vault.root / assets["01.mkv"]["rel_path"]).read_bytes() == b"episode-one"
    # 文件夹原件仍在
    assert (folder / "01.mkv").read_bytes() == b"episode-one"
    assert (folder / "sub" / "01.ass").exists()


def test_grouped_files_one_item(vault, make_file):
    a = make_file("ep01.mp3", b"audio-one")
    b = make_file("ep02.mp3", b"audio-two")
    svc = ImportService(vault.catalog, vault.root)
    rep = svc.import_files_grouped([a, b], kind=None, title="专辑 A")
    assert len(rep.copied) == 2 and len(rep.item_ids) == 1
    item = vault.catalog.get_item(rep.item_ids[0])
    assert item["kind"] == "music" and item["title"] == "专辑 A" and item["asset_count"] == 2
    assert all(x["kind"] == "audio" for x in vault.catalog.list_assets(rep.item_ids[0]))


def test_explicit_kind_and_epub_metadata(vault, tmp_path):
    svc = ImportService(vault.catalog, vault.root)
    # 显式类型：pdf 归资料
    pdf = tmp_path / "src" / "paper.pdf"
    pdf.parent.mkdir(parents=True, exist_ok=True)
    pdf.write_bytes(b"%PDF-1.4 fake")
    rep = svc.import_paths([pdf], kind="docs")
    item = vault.catalog.get_item(rep.item_ids[0])
    assert item["kind"] == "docs" and item["title"] == "paper"
    assert vault.catalog.list_assets(item["id"])[0]["kind"] == "document"
    # EPUB 自动归书籍并取 OPF 标题/作者
    epub = tmp_path / "src" / "随便文件名.epub"
    _epub(epub)
    rep2 = svc.import_paths([epub])
    item2 = vault.catalog.get_item(rep2.item_ids[0])
    assert item2["kind"] == "book" and item2["title"] == "测试之书" and item2["creator"] == "某作者"


def test_errors_for_unknown_and_missing(vault, make_file, tmp_path):
    svc = ImportService(vault.catalog, vault.root)
    weird = make_file("blob.xyz", b"?")
    r1 = svc.import_paths([weird])
    assert len(r1.errors) == 1 and "无法自动识别" in r1.errors[0].message
    r2 = svc.import_paths([tmp_path / "no-such-file.txt"])
    assert len(r2.errors) == 1 and "不存在" in r2.errors[0].message
    assert vault.catalog.counts_by_kind()["all"] == 0


def test_name_collision_in_group(vault, make_file):
    a = make_file("a/cover.jpg", b"image-one")
    b = make_file("b/cover.jpg", b"image-two")
    svc = ImportService(vault.catalog, vault.root)
    rep = svc.import_files_grouped([a, b], kind="docs", title="图册")
    assert len(rep.copied) == 2
    names = sorted((vault.root / o.rel_path).name for o in rep.copied)
    assert names == ["cover (2).jpg", "cover.jpg"]
