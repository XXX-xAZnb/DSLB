"""音频/视频内嵌元数据（mutagen / PyAV）、规划入库与子文件窗口回退显示测试。"""
from __future__ import annotations

import json
import wave
from pathlib import Path

import pytest

from dslb.core import importer as importer_mod
from dslb.core import metadata as md
from dslb.core import planning as planning_mod
from dslb.core.importer import ImportService
from dslb.ui.asset_picker_dialog import asset_display

SAMPLE_MP3 = Path(r"D:\music\musicData\0d48_9bc9_3fa8_53075c5c2ed22380569fb92b64adec24.mp3")


def test_audio_tags_via_mutagen(monkeypatch):
    class Info:
        length = 184.06
        bitrate = 320000
        sample_rate = 44100
        channels = 2

    class FakeEasy:
        info = Info()
        tags = {
            "title": ["El Pueblo Unido"],
            "artist": ["Inti-Illimani"],
            "albumartist": ["Inti-Illimani"],
            "album": ["Antologia I"],
            "genre": ["Nueva canción"],
            "date": ["1973"],
            "tracknumber": ["3/10"],
            "discnumber": ["1/2"],
            "composer": ["Sergio Ortega"],
            "comment": ["现场录音"],
        }

    monkeypatch.setattr(md.mutagen, "File", lambda path, easy=False: FakeEasy())
    meta = md.extract_audio_metadata("song.mp3")
    assert meta["title"] == "El Pueblo Unido"
    assert meta["creator"] == "Inti-Illimani" and meta["artist"] == "Inti-Illimani"
    assert meta["albumartist"] == "Inti-Illimani"
    assert meta["album"] == "Antologia I"
    assert meta["composer"] == "Sergio Ortega"
    assert meta["genre"] == "Nueva canción"
    assert meta["date"] == "1973"
    assert meta["track"] == "3/10" and meta["disc"] == "1/2"
    assert meta["description"] == "现场录音" and meta["comment"] == "现场录音"
    assert meta["duration"] == 184.06 and meta["bitrate"] == 320000
    assert meta["sample_rate"] == 44100 and meta["channels"] == 2


def test_audio_raw_frame_fallback(monkeypatch):
    class Empty:
        info = None
        tags = {}

    class Raw:
        info = None
        tags = {
            "TIT2": "原始帧标题", "TPE1": ["原始帧作者"], "TALB": "原始帧专辑",
            "TPE2": "专辑作者", "TCOM": "作曲者", "TCON": "民谣", "TYER": "1999",
            "TRCK": "4/12", "COMM": "原始注释",
        }

    calls = []
    def fake_file(path, easy=False):
        calls.append(bool(easy))
        return Empty() if easy else Raw()

    monkeypatch.setattr(md.mutagen, "File", fake_file)
    meta = md.extract_audio_metadata("raw.mp3")
    assert calls == [True, False]
    assert meta["title"] == "原始帧标题"
    assert meta["creator"] == "原始帧作者"
    assert meta["album"] == "原始帧专辑"
    assert meta["albumartist"] == "专辑作者"
    assert meta["composer"] == "作曲者"
    assert meta["genre"] == "民谣"
    assert meta["date"] == "1999"
    assert meta["track"] == "4/12"
    assert meta["description"] == "原始注释"


def test_video_container_tags_via_av(monkeypatch):
    class FakeContainer:
        metadata = {
            "title": "一部测试影片", "artist": "导演甲", "album": "系列合集",
            "genre": "纪录片", "date": "2021", "track": "2", "description": "剧情简介",
            "comment": "附注",
        }
        duration = 5_420_000_000

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(md.av, "open", lambda path, **kwargs: FakeContainer())
    monkeypatch.setattr(md.av, "time_base", 1_000_000)
    meta = md.extract_video_metadata("movie.mkv")
    assert meta["title"] == "一部测试影片"
    assert meta["creator"] == "导演甲" and meta["artist"] == "导演甲"
    assert meta["album"] == "系列合集" and meta["genre"] == "纪录片"
    assert meta["date"] == "2021" and meta["track"] == "2"
    assert meta["description"] == "剧情简介" and meta["comment"] == "附注"
    assert meta["duration"] == 5420.0


@pytest.mark.skipif(not SAMPLE_MP3.exists(), reason="本机样例 MP3 不存在")
def test_real_sample_mp3_tags():
    meta = md.extract_metadata(SAMPLE_MP3)
    assert meta["title"] == "El Pueblo Unido Jamas Sera Vencido"
    assert meta["creator"] == "Inti-Illimani" and meta["artist"] == "Inti-Illimani"
    assert meta["album"] == "Antologia I"
    assert meta["duration"] == pytest.approx(184.06, abs=0.1)
    assert meta["bitrate"] == 320000


def _write_wav(path: Path) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(8000)
        w.writeframes(b"\x00\x00" * 800)
    return path


def test_planning_and_import_use_embedded_audio_video_tags(vault, tmp_path, monkeypatch):
    wav_dir = tmp_path / "album"
    wav_dir.mkdir()
    wav = _write_wav(wav_dir / "track01.wav")
    fake = {"title": "歌曲真实标题", "creator": "真实歌手", "artist": "真实歌手",
            "album": "真实专辑", "description": "歌曲注释", "genre": "民谣"}

    monkeypatch.setattr(planning_mod, "extract_metadata", lambda p: dict(fake) if Path(p).suffix == ".wav" else {})
    monkeypatch.setattr(importer_mod, "extract_metadata", lambda p: dict(fake) if Path(p).suffix == ".wav" else {})

    # 单文件：标题取内嵌标题，作者/简介取标签
    drafts, errors = planning_mod.plan_candidates([wav])
    assert not errors and len(drafts) == 1
    d = drafts[0]
    assert d.title == "歌曲真实标题"
    assert d.creator == "真实歌手"
    assert d.description == "歌曲注释"
    assert d.meta["album"] == "真实专辑" and d.meta["artist"] == "真实歌手"

    service = ImportService(vault.catalog, vault.root)
    report = service.import_drafts(drafts)
    assert len(report.copied) == 1 and not report.errors
    assert report.item_ids
    item = vault.catalog.list_items(limit=10)[0]
    assert item["title"] == "歌曲真实标题"
    assert item["creator"] == "真实歌手"
    assert item["description"] == "歌曲注释"
    item_meta = json.loads(item["meta_json"] or "{}")
    assert item_meta.get("album") == "真实专辑"
    asset = vault.catalog.list_assets(item["id"])[0]
    asset_meta = json.loads(asset["meta_json"] or "{}")
    assert asset_meta["title"] == "歌曲真实标题"
    assert asset_meta["artist"] == "真实歌手" and asset_meta["album"] == "真实专辑"
    assert asset_meta["embedded"]["album"] == "真实专辑"
    assert asset_meta["duration"] > 0
    # 子文件窗口（含详细视图）优先显示内嵌标题/作者，而不是哈希文件名（此处原文件名保留）
    disp = asset_display(asset)
    assert disp["title"] == "歌曲真实标题"
    assert disp["original_name"] == "track01.wav"
    assert disp["author"] == "真实歌手"
    assert disp["description"] == "歌曲注释"

    # 文件夹合集：标题仍是文件夹名，但作者/简介/标签 meta 来自主文件内嵌信息
    wav2 = _write_wav(wav_dir / "track02.wav")
    drafts2, errors2 = planning_mod.plan_candidates([wav_dir])
    assert not errors2 and len(drafts2) == 1
    folder = drafts2[0]
    assert folder.title == "album" and folder.is_folder
    assert folder.creator == "真实歌手" and folder.description == "歌曲注释"
    assert folder.meta["album"] == "真实专辑"


def test_backfill_existing_imported_media_is_idempotent(vault, tmp_path, monkeypatch):
    wav = _write_wav(tmp_path / "old_track.wav")
    vault.catalog.create_item("music", "old_track")  # 旧版导入：标题=文件名 stem，无作者/简介
    item = vault.catalog.list_items(limit=5)[0]
    rel = f"library/music/{item['id']}/old_track.wav"
    target = vault.root / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(wav.read_bytes())
    vault.catalog.add_asset(
        item["id"], role="main", kind="audio", rel_path=rel, original_name="old_track.wav",
        format="wav", size=target.stat().st_size, sha256="a" * 64, meta={},
    )
    fake = {"title": "旧库歌曲标题", "creator": "旧库歌手", "artist": "旧库歌手",
            "album": "旧库专辑", "description": "旧库注释"}
    monkeypatch.setattr(md, "extract_metadata", lambda p: dict(fake))
    changed = md.backfill_embedded_metadata(vault.catalog, vault.root)
    assert changed == 1
    item2 = vault.catalog.get_item(item["id"])
    assert item2["title"] == "旧库歌曲标题"
    assert item2["creator"] == "旧库歌手" and item2["description"] == "旧库注释"
    assert json.loads(item2["meta_json"])["album"] == "旧库专辑"
    asset = vault.catalog.list_assets(item["id"])[0]
    meta = json.loads(asset["meta_json"])
    assert meta["title"] == "旧库歌曲标题" and meta["embedded"]["artist"] == "旧库歌手"
    assert meta["album"] == "旧库专辑"
    disp = asset_display(asset)
    assert disp["title"] == "旧库歌曲标题" and disp["author"] == "旧库歌手"
    assert disp["original_name"] == "old_track.wav"
    # 第二次运行：已有 embedded，不重复处理（幂等）
    assert md.backfill_embedded_metadata(vault.catalog, vault.root) == 0
