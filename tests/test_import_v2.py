import json
import sqlite3
import wave
from pathlib import Path

import pytest

from dslb.core import db as dbmod
from dslb.core.catalog import Catalog
from dslb.core.detect import MediaProbe, format_duration, probe_file
from dslb.core.drafts import ItemDraft
from dslb.core.importer import ImportService
from dslb.core.jobs import run_import_job
from dslb.core.kinds import KIND_ORDER
from dslb.core.planning import plan_candidates


def _write_video(path: Path, width: int = 64, height: int = 48, seconds: float = 1.0, fps: int = 25) -> Path:
    import av

    path.parent.mkdir(parents=True, exist_ok=True)
    container = av.open(str(path), mode="w")
    try:
        stream = container.add_stream("mpeg4", rate=fps)
        stream.cctx.width = width
        stream.cctx.height = height
        stream.cctx.pix_fmt = "yuv420p"
        for i in range(max(1, int(seconds * fps))):
            frame = av.VideoFrame(width, height, "yuv420p")
            frame.pts = i
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    finally:
        container.close()
    return path


def _write_wav(path: Path, seconds: float = 1.0, rate: int = 8000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(b"\x00\x00" * int(rate * seconds))
    return path


def _write_image(path: Path, size=(320, 200), fmt: str | None = None) -> Path:
    from PIL import Image

    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size, (40, 120, 200))
    kw = {"format": fmt} if fmt else {}
    img.save(str(path), **kw)
    return path


# ----------------------------------------------------------------- 迁移 / 标签
def test_migration_v1_to_v2_preserves_data(tmp_path):
    db_path = tmp_path / "old.db"
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.executescript(dbmod.MIGRATIONS[0])
    conn.execute("PRAGMA user_version=1")
    conn.execute(
        "INSERT INTO items(id,kind,title,sort_title,creator,description,tags,meta_json,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("ani_old1", "anime", "旧番", "旧番", "", "", "", "{}", 1700000000000, 1700000000000),
    )
    conn.execute(
        "INSERT INTO assets(item_id,role,kind,rel_path,original_name,format,size,sha256,meta_json,created_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
        ("ani_old1", "main", "video", "library/anime/ani_old1/ep01.mkv", "ep01.mkv", "mkv", 123, "a" * 64, "{}", 1700000000000),
    )
    conn.execute("INSERT INTO jobs(kind,status,payload_json,created_at) VALUES ('import','done','{}',1700000000000)")
    conn.commit()
    conn.close()

    cat = Catalog(db_path)
    try:
        assert cat.conn.execute("PRAGMA user_version").fetchone()[0] == 3
        cols = {r[1] for r in cat.conn.execute("PRAGMA table_info(items)")}
        assert "favorite" in cols
        assert [c["key"] for c in cat.list_categories()] == list(KIND_ORDER)
        item = cat.get_item("ani_old1")
        assert item["kind"] == "anime" and item["title"] == "旧番" and item["asset_count"] == 1
        assets = cat.list_assets("ani_old1")
        assert len(assets) == 1 and assets[0]["sha256"] == "a" * 64
        assert len(cat.list_jobs()) == 1
        assert [r["id"] for r in cat.list_items(query="旧番")] == ["ani_old1"]
        # 外键约束仍生效：不可能引用不存在的分类
        with pytest.raises(sqlite3.IntegrityError):
            cat.conn.execute(
                "INSERT INTO items(id,kind,title,created_at,updated_at) VALUES ('bad','not_a_kind','x',1,1)"
            )
    finally:
        cat.close()


def test_new_categories_and_invalid_kind(vault):
    c = vault.catalog
    for kind in ("anime", "movie", "series", "home_video", "photo", "manga", "novel", "book", "music", "docs"):
        item_id = c.create_item(kind, f"条目-{kind}")
        assert c.get_item(item_id)["kind"] == kind
    assert c.counts_by_kind()["all"] == 10
    with pytest.raises(ValueError):
        c.create_item("podcast", "不支持")


def test_tags_normalization_search_and_reuse(vault):
    c = vault.catalog
    item = c.create_item("movie", "沙丘", tags=["科幻", "  好看  ", "科幻", "SciFi"])
    assert c.get_item_tags(item) == sorted(["科幻", "好看", "SciFi"], key=lambda s: s.lower())
    assert c.get_item(item)["tags"] == "科幻, 好看, SciFi"
    # 2 字中文走 LIKE；3+ 字/英文走 FTS
    assert [r["id"] for r in c.list_items(query="科幻")] == [item]
    assert [r["id"] for r in c.list_items(query="scifi")] == [item]
    # 另一条目复用同名标签（大小写不敏感），标签表不重复
    other = c.create_item("anime", "另一部", tags=["科幻", "sciFi"])
    assert c.get_item_tags(other) == ["sciFi", "科幻"] or set(c.get_item_tags(other)) == {"SciFi", "科幻"}
    tags = {t["name"]: t["uses"] for t in c.all_tags()}
    assert tags["科幻"] == 2 and "SciFi" in tags and "sciFi" not in tags
    # 替换标签后旧标签不再命中
    c.set_item_tags(item, ["奇幻"])
    assert c.list_items(query="科幻") == [] or [r["id"] for r in c.list_items(query="科幻")] == [other]
    assert c.get_item_tags(item) == ["奇幻"]
    assert [r["id"] for r in c.list_items(query="奇幻")] == [item]
    # 作者/简介里的标签文本同步到 FTS
    c.set_item_tags(item, ["史诗", "太空歌剧"])
    assert [r["id"] for r in c.list_items(query="太空歌剧")] == [item]


# --------------------------------------------------------------------- 探测
def test_probe_video_resolution_duration_format(tmp_path):
    p = _write_video(tmp_path / "sample.mp4", 96, 54, 1.0, 25)
    probe = probe_file(p)
    assert probe.family == "video" and probe.asset_kind == "video"
    assert probe.format == "MP4"
    assert probe.meta["width"] == 96 and probe.meta["height"] == 54
    assert probe.meta["duration"] == pytest.approx(1.0, abs=0.08)
    assert probe.meta["fps"] == pytest.approx(25.0, abs=0.1)
    assert probe.meta["video_codec"] == "mpeg4"
    assert "96×54" in probe.summary and "MP4" in probe.summary and "25 fps" in probe.summary
    assert format_duration(probe.meta["duration"]) in probe.summary
    assert probe.suggested_kind == "movie"


def test_probe_video_suggestions_and_filename_tags(tmp_path):
    tv = probe_file(_write_video(tmp_path / "S01E02.mp4"))
    assert tv.suggested_kind == "series"
    home = probe_file(_write_video(tmp_path / "VID_20260101_120000.mp4"))
    assert home.suggested_kind == "home_video"
    movie = probe_file(_write_video(tmp_path / "Dune.2024.2160p.中英双语.mp4"))
    assert movie.suggested_kind == "movie"
    assert "双语" in movie.suggested_tags and "4K" in movie.suggested_tags


def test_probe_image_and_screenshot_tag(tmp_path):
    p = _write_image(tmp_path / "photo.png", (320, 200))
    probe = probe_file(p)
    assert probe.family == "image" and probe.format == "PNG"
    assert probe.meta["width"] == 320 and probe.meta["height"] == 200
    assert "320×200" in probe.summary and probe.suggested_kind == "photo"
    assert probe.suggested_tags == []
    shot = probe_file(_write_image(tmp_path / "Screenshot_20261224.png", (640, 480)))
    assert shot.suggested_kind == "photo" and shot.suggested_tags == ["截图"]


FIXTURES = Path(__file__).resolve().parent / "fixtures"


def test_probe_dng_raw(tmp_path):
    dng = FIXTURES / "sample_synthetic.dng"
    assert dng.exists() and dng.read_bytes()[:2] == b"II"
    probe = probe_file(dng)
    assert probe.family == "image" and probe.asset_kind == "image"
    assert probe.format == "DNG"
    assert probe.meta["width"] == 384 and probe.meta["height"] == 256
    assert probe.meta.get("raw") is True
    assert "DNG" in probe.summary and "384×256" in probe.summary and "RAW" in probe.summary
    assert probe.suggested_kind == "photo" and probe.warning == ""


def test_probe_heic_and_svg(tmp_path):
    import pillow_heif
    from PIL import Image

    heic = tmp_path / "IMG_0001.HEIC"
    pillow_heif.from_pillow(Image.new("RGB", (160, 120), (10, 20, 30))).save(heic)
    probe = probe_file(heic)
    assert probe.family == "image" and probe.asset_kind == "image"
    assert probe.format in {"HEIC", "HEIF"} and probe.suggested_kind == "photo"
    assert probe.meta["width"] == 160 and probe.meta["height"] == 120 and probe.warning == ""
    assert "160×120" in probe.summary

    svg = tmp_path / "cover.svg"
    svg.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180" viewBox="0 0 320 180">'
        '<rect width="10" height="10"/></svg>',
        encoding="utf-8",
    )
    sp = probe_file(svg)
    assert sp.family == "image" and sp.format == "SVG" and sp.suggested_kind == "photo"
    assert sp.meta.get("vector") is True and "320×180" in sp.summary and "矢量" in sp.summary
    # 只有 viewBox 时也能取尺寸；损坏 XML 只给提示不抛异常
    svg2 = tmp_path / "only-viewbox.svg"
    svg2.write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0,0,640,360"/>', encoding="utf-8")
    assert "640×360" in probe_file(svg2).summary
    bad = tmp_path / "bad.svg"
    bad.write_text("<svg><unclosed>", encoding="utf-8")
    bp = probe_file(bad)
    assert bp.family == "image" and bp.warning and bp.format == "SVG"


def test_extended_file_type_registry(tmp_path):
    from dslb.core.kinds import (
        AUDIO_EXT,
        DOC_EXT,
        EBOOK_EXT,
        IMAGE_EXT,
        RAW_EXT,
        SUBTITLE_EXT,
        SUPPORTED_EXT,
        VIDEO_EXT,
        asset_kind_for_name,
        guess_kind_for_name,
    )

    expected = {
        # 照片：RAW / HEIC / 矢量 / 设计稿 / 动图等
        ".dng": "image", ".cr2": "image", ".cr3": "image", ".nef": "image", ".arw": "image",
        ".raf": "image", ".orf": "image", ".rw2": "image", ".x3f": "image",
        ".heic": "image", ".heif": "image", ".avif": "image", ".jxl": "image", ".jp2": "image",
        ".svg": "image", ".psd": "image", ".tga": "image", ".exr": "image", ".hdr": "image",
        ".ico": "image", ".apng": "image", ".jfif": "image", ".qoi": "image", ".pcx": "image",
        # 视频
        ".m2ts": "video", ".mts": "video", ".vob": "video", ".ogv": "video", ".3gp": "video",
        ".3g2": "video", ".asf": "video", ".rmvb": "video", ".rm": "video", ".f4v": "video",
        ".mxf": "video", ".divx": "video", ".xvid": "video", ".dv": "video", ".wtv": "video",
        # 音频
        ".aiff": "audio", ".aif": "audio", ".aifc": "audio", ".mka": "audio", ".m4b": "audio",
        ".amr": "audio", ".ac3": "audio", ".eac3": "audio", ".dts": "audio", ".wv": "audio",
        ".dsf": "audio", ".dff": "audio", ".tta": "audio", ".tak": "audio", ".mpc": "audio",
        ".mp2": "audio", ".caf": "audio", ".au": "audio",
        # 电子书 / 漫画
        ".azw3": "ebook", ".azw4": "ebook", ".prc": "ebook", ".pdb": "ebook", ".lit": "ebook",
        ".lrf": "ebook", ".fb2": "ebook", ".djvu": "ebook", ".kfx": "ebook",
        ".cb7": "comic", ".cbt": "comic", ".cba": "comic",
        # 文档
        ".odt": "document", ".ods": "document", ".odp": "document", ".xps": "document",
        ".oxps": "document", ".pages": "document", ".numbers": "document", ".key": "document",
        ".wps": "document", ".et": "document", ".dps": "document", ".tex": "document",
        ".docm": "document", ".xlsm": "document", ".xlsb": "document", ".pptm": "document",
        ".ppsx": "document", ".tsv": "document", ".yaml": "document", ".yml": "document",
        ".toml": "document", ".mht": "document", ".mhtml": "document", ".vsdx": "document",
        ".ipynb": "document", ".chm": "document",
        # 字幕 / 歌词伴随文件
        ".lrc": "subtitle", ".sup": "subtitle", ".idx": "subtitle", ".smi": "subtitle",
        ".sami": "subtitle", ".ttml": "subtitle", ".dfxp": "subtitle", ".sbv": "subtitle",
        ".usf": "subtitle", ".pjs": "subtitle", ".mpl2": "subtitle",
    }
    for ext, kind in expected.items():
        assert ext in SUPPORTED_EXT, ext
        assert asset_kind_for_name("file" + ext) == kind, (ext, kind)
    # 扩展名 -> 建议分类
    assert RAW_EXT <= IMAGE_EXT
    assert {".dng", ".cr2", ".cr3", ".nef", ".arw", ".raf", ".x3f"} <= RAW_EXT
    assert {".m2ts", ".rmvb", ".mxf", ".vob"} <= VIDEO_EXT
    assert {".aiff", ".m4b", ".dsf", ".tak"} <= AUDIO_EXT
    assert {".odt", ".wps", ".tex"} <= DOC_EXT
    assert {".azw3", ".mobi", ".djvu"} <= EBOOK_EXT
    assert {".lrc", ".sup"} <= SUBTITLE_EXT
    assert guess_kind_for_name("IMG_0001.dng") == "photo"
    assert guess_kind_for_name("DSC_0001.CR3") == "photo"
    assert guess_kind_for_name("IMG_0001.HEIC") == "photo"
    assert guess_kind_for_name("cover.svg") == "photo"
    assert guess_kind_for_name("movie.rmvb") == "movie"
    assert guess_kind_for_name("01.flac") == "music"
    assert guess_kind_for_name("book.azw3") == "book"
    assert guess_kind_for_name("doc.odt") == "docs"
    # 文件夹扫描不再漏掉 DNG/HEIC 等照片格式
    folder = tmp_path / "相机原片"
    folder.mkdir()
    (folder / "IMG_0001.DNG").write_bytes((FIXTURES / "sample_synthetic.dng").read_bytes())
    _write_image(folder / "IMG_0002.jpg", (200, 100))
    drafts, errors = plan_candidates([folder])
    assert not errors and len(drafts) == 1
    d = drafts[0]
    assert d.kind == "photo" and len(d.files) == 2
    assert d.detected_family == "image" and "RAW" in d.detected_summary


def test_probe_audio_and_other_files(tmp_path):
    wav = probe_file(_write_wav(tmp_path / "sample.wav", 1.0))
    assert wav.family == "audio" and wav.asset_kind == "audio"
    assert wav.format == "WAV" and wav.suggested_kind == "music"
    assert wav.meta["duration"] == pytest.approx(1.0, abs=0.08)
    assert format_duration(wav.meta["duration"]) in wav.summary
    txt = tmp_path / "note.txt"
    txt.write_text("hello", encoding="utf-8")
    assert probe_file(txt).suggested_kind == "novel"
    md = tmp_path / "readme.md"
    md.write_text("# hi", encoding="utf-8")
    assert probe_file(md).suggested_kind == "docs"
    unknown = tmp_path / "blob.xyz"
    unknown.write_bytes(b"??")
    u = probe_file(unknown)
    assert u.family == "other" and u.suggested_kind == "docs" and "未识别" in u.warning


# ----------------------------------------------------------------- 候选计划
def test_plan_candidates_photo_folder(tmp_path):
    folder = tmp_path / "我的照片"
    _write_image(folder / "Screenshot_20260101.png", (320, 200))
    _write_image(folder / "photo2.jpg", (200, 100))
    drafts, errors = plan_candidates([folder])
    assert not errors and len(drafts) == 1
    d = drafts[0]
    assert d.kind == "photo" and d.title == "我的照片"
    assert len(d.files) == 2 and d.detected_family == "image"
    assert ("PNG" in d.detected_summary or "JPEG" in d.detected_summary)
    assert "共 2 个文件" in d.detected_summary
    assert "截图" in d.tags


def test_plan_candidates_video_folder_and_single_files(tmp_path):
    folder = tmp_path / "某剧"
    _write_video(folder / "S01E01.mp4")
    _write_video(folder / "S01E02.mp4")
    (folder / "sub.ass").write_text("sub", encoding="utf-8")
    drafts, errors = plan_candidates([folder])
    assert not errors and len(drafts) == 1
    assert drafts[0].kind == "series" and len(drafts[0].files) == 3
    assert "MP4" in drafts[0].detected_summary and "64×48" in drafts[0].detected_summary

    movie = _write_video(tmp_path / "movie.mp4")
    drafts, errors = plan_candidates([movie, tmp_path / "缺失.mkv"])
    assert len(drafts) == 1 and drafts[0].kind == "movie"
    assert len(errors) == 1 and "不存在" in errors[0]


# ------------------------------------------------------------- 草稿入库 / 任务
def test_import_drafts_with_tags_and_asset_meta(vault, tmp_path):
    mp4 = _write_video(tmp_path / "movie.mp4", 96, 54, 1.0)
    draft = ItemDraft(
        title="我的电影",
        kind="movie",
        tags=["科幻", "好看", "科幻"],
        files=[(mp4, mp4.name)],
        detected_summary="MP4 · 96×54",
    )
    svc = ImportService(vault.catalog, vault.root)
    rep = svc.import_drafts([draft])
    assert len(rep.copied) == 1 and not rep.errors
    item_id = rep.item_ids[0]
    item = vault.catalog.get_item(item_id)
    assert item["kind"] == "movie" and item["title"] == "我的电影"
    assert set(vault.catalog.get_item_tags(item_id)) == {"科幻", "好看"}
    assert [r["id"] for r in vault.catalog.list_items(query="科幻")] == [item_id]
    asset = vault.catalog.list_assets(item_id)[0]
    meta = json.loads(asset["meta_json"])
    assert meta["width"] == 96 and meta["height"] == 54
    assert meta["duration"] == pytest.approx(1.0, abs=0.08)
    assert asset["kind"] == "video"
    # 重复内容再次导入会被去重
    rep2 = svc.import_drafts([draft])
    assert len(rep2.duplicates) == 1 and not rep2.copied
    # 非法分类报错但不抛
    bad = ItemDraft(title="x", kind="nope", files=[(mp4, mp4.name)])
    rep3 = svc.import_drafts([bad])
    assert len(rep3.errors) == 1 and "未知内容分类" in rep3.errors[0].message


def test_import_job_drafts_payload(vault, tmp_path):
    png = _write_image(tmp_path / "photo.png", (120, 80))
    draft = ItemDraft(title="一张照片", kind="photo", tags=["旅行", "原片"], files=[(png, png.name)])
    payload = {"drafts": [draft.to_dict()]}
    job_id = vault.catalog.enqueue_job("import", payload)
    data = run_import_job(vault.db_path, vault.root, job_id, payload)
    assert data["copied"] == 1 and data["errors"] == 0
    item = vault.catalog.get_item(data["item_ids"][0])
    assert item["kind"] == "photo" and item["title"] == "一张照片"
    assert set(vault.catalog.get_item_tags(item["id"])) == {"旅行", "原片"}
    assert vault.catalog.get_job(job_id)["status"] == "done"


# ------------------------------------------------------------------- 导入弹窗
@pytest.fixture(scope="module")
def qapp():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    yield app


def test_import_dialog_flow(qapp, vault, tmp_path):
    from PySide6.QtCore import Qt
    from dslb.ui.import_dialog import ImportDialog

    png = _write_image(tmp_path / "Screenshot_20261224.png", (320, 200))
    mp4 = _write_video(tmp_path / "Dune.2024.1080p.中字.mp4", 96, 54, 1.0)
    candidates, errors = plan_candidates([png, mp4])
    assert not errors and len(candidates) == 2
    dialog = ImportDialog(candidates, vault.catalog.list_categories(), [], None)
    try:
        assert dialog.kind_combo.count() == 10
        assert dialog.list_widget.count() == 2
        # 当前是第 1 个候选（截图）
        assert dialog.kind_combo.currentData() == "photo"
        assert "PNG" in dialog.detect_label.text() and "320×200" in dialog.detect_label.text()
        assert dialog._preset_buttons["截图"].isChecked()
        dialog.custom_edit.setText("我的自定义,另一个标签")
        dialog._commit_custom_edit()
        tags = dialog.selected_drafts()[0].tags
        assert "我的自定义" in tags and "另一个标签" in tags

        # 选中第 2 个候选（电影视频）：识别结果含分辨率/时长/格式，标签建议自动勾上
        dialog.list_widget.setCurrentRow(1)
        qapp.processEvents()
        assert dialog.kind_combo.currentData() == "movie"
        text = dialog.detect_label.text()
        assert "MP4" in text and "96×54" in text and "0:01" in text
        assert dialog._preset_buttons["中字"].isChecked()
        assert dialog._preset_buttons["1080p"].isChecked()
        assert not dialog._preset_buttons["科幻"].isChecked()
        dialog._preset_buttons["科幻"].click()
        assert "科幻" in dialog.selected_drafts()[1].tags
        dialog._preset_buttons["科幻"].click()
        assert "科幻" not in dialog.selected_drafts()[1].tags

        # 改为不匹配的分类时给出提示但保留已选标签
        dialog.kind_combo.setCurrentIndex(dialog.kind_combo.findData("music"))
        qapp.processEvents()
        assert dialog.selected_drafts()[1].kind == "music"
        assert not dialog.kind_hint.isHidden()
        assert "「视频」" in dialog.kind_hint.text()
        assert "「音乐」" in dialog.kind_hint.text()
        assert "中字" in dialog.selected_drafts()[1].tags

        # 改标题同步到草稿与列表
        dialog.list_widget.setCurrentRow(0)
        dialog.title_edit.setText("新标题")
        dialog._on_title_changed("新标题")
        assert dialog.selected_drafts()[0].title == "新标题"
        dialog._on_accept()
        assert dialog.result() == int(dialog.DialogCode.Accepted)
    finally:
        dialog.close()
