"""0.59.0：B 站清晰度 / 音质 / 仅音源（有声书）后端选项。"""
from __future__ import annotations

import threading
from pathlib import Path


def _formats_info() -> dict:
    return {
        "formats": [
            {"format_id": "30080", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 192, "ext": "m4a", "filesize": 3000},
            {"format_id": "30032", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 132, "ext": "m4a", "filesize": 2000},
            {"format_id": "30064", "vcodec": "none", "acodec": "mp4a.40.2", "abr": 64, "ext": "m4a", "filesize": 1000},
            {"format_id": "80", "vcodec": "avc1", "acodec": "none", "height": 1080, "tbr": 3000, "ext": "mp4", "filesize": 9000},
            {"format_id": "64", "vcodec": "avc1", "acodec": "none", "height": 720, "tbr": 1500, "ext": "mp4", "filesize": 5000},
            {"format_id": "32", "vcodec": "avc1", "acodec": "none", "height": 480, "tbr": 800, "ext": "mp4", "filesize": 2500},
        ]
    }


def test_select_formats_audio_only_and_quality_limits():
    from dslb_downloader.adapters.backends.bilibili_engine import select_formats

    info = _formats_info()
    default = select_formats(info, max_height=1080)
    assert default["kind"] == "separate"
    assert default["quality"] == "1080P" and default["audio_quality"] == "192K"
    assert select_formats(info, max_height=720)["quality"] == "720P"

    audio = select_formats(info, audio_only=True)
    assert audio["kind"] == "audio_only" and audio["audio_only"] is True
    assert audio["audio"]["format_id"] == "30080" and audio["quality"] == ""
    audio132 = select_formats(info, audio_only=True, audio_quality="132K")
    assert audio132["audio"]["format_id"] == "30032" and audio132["audio_quality"] == "132K"
    # 指定音质不可用时回退最佳可用
    assert select_formats(info, audio_only=True, audio_quality="999K")["audio"]["format_id"] == "30080"
    # 视频模式同样可按音质选择音轨
    assert select_formats(info, max_height=1080, audio_quality="132K")["audio"]["format_id"] == "30032"


def test_select_formats_audio_only_falls_back_to_combined():
    from dslb_downloader.adapters.backends.bilibili_engine import select_formats

    combined_only = {
        "formats": [
            {"format_id": "22", "vcodec": "avc1", "acodec": "mp4a.40.2", "height": 720, "tbr": 1200, "ext": "mp4", "filesize": 4000}
        ]
    }
    picked = select_formats(combined_only, audio_only=True)
    assert picked["kind"] == "audio_from_combined" and picked["audio_only"] is True
    assert picked["video"]["format_id"] == "22"


def test_prepare_bilibili_tasks_carries_download_options(monkeypatch):
    from dslb_downloader.adapters.backends import bilibili as bili_mod
    from dslb_downloader.adapters.backends.bilibili import prepare_bilibili_tasks

    class FakeBackend:
        def parse_url(self, url, limit=100):
            return {
                "category": "USER_UPLOADS",
                "total": 1,
                "returned": 1,
                "episodes": [
                    {
                        "episode_id": "1",
                        "title": "P1",
                        "number": 1,
                        "duration": 60,
                        "bvid": "BV1xx411c7mD",
                        "url": "https://www.bilibili.com/video/BV1xx411c7mD?p=1",
                        "cid": 99,
                    }
                ],
                "available": {"video_quality": ["1080P", "720P"], "audio_quality": ["192K", "132K"], "video_codec": ["AVC/H.264"]},
            }

        def get_episodes(self, limit=100):
            return {}

    monkeypatch.setattr(
        bili_mod,
        "fetch_video_detail",
        lambda http, bvid: {
            "bvid": bvid,
            "title": "测试视频",
            "author": "UP",
            "cover_url": "",
            "description": "",
            "pages": [{"page": 1, "part": "P1", "cid": 99, "duration": 60}],
            "duration_seconds": 60,
        },
    )
    url = "https://www.bilibili.com/video/BV1xx411c7mD"
    specs = prepare_bilibili_tasks(
        url, backend=FakeBackend(), http=object(), audio_only=True, max_height=720, audio_quality="132K"
    )
    assert len(specs) == 1
    spec = specs[0]
    assert spec["media_type"] == "music" and spec["target_kind"] == "music"
    assert spec["meta"]["bili_audio_only"] is True
    assert spec["meta"]["bili_max_height"] == 720
    assert spec["meta"]["bili_audio_quality"] == "132K"
    assert spec["meta"]["bili_episode_url"].endswith("?p=1")

    video_specs = prepare_bilibili_tasks(url, backend=FakeBackend(), http=object(), max_height=480)
    assert video_specs[0]["media_type"] == "movie" and video_specs[0]["target_kind"] == "home_video"
    assert video_specs[0]["meta"].get("bili_max_height") == 480
    assert "bili_audio_only" not in video_specs[0]["meta"]


def test_bilibili_backend_audio_only_writes_m4a(tmp_path, monkeypatch):
    from dslb_downloader.adapters.backends import bilibili as bili_mod

    staging = tmp_path / "staging"
    backend = bili_mod.BilibiliNativeBackend(download_dir=staging)
    info = {"duration": 60.0, "formats": _formats_info()["formats"]}
    backend._extract = lambda url: info
    downloaded: list[str] = []

    def fake_download(url, format_id, outtmpl, *, progress_hooks=None, **kwargs):
        downloaded.append(format_id)
        path = Path(outtmpl.replace("%(ext)s", "m4a"))
        path.write_bytes(b"audio-bytes")
        if progress_hooks:
            progress_hooks[0]({"status": "downloading", "downloaded_bytes": 10, "total_bytes": 10, "speed": 1})
        return {}

    backend._download_stream = fake_download
    remuxed: list[tuple[str, str]] = []

    def fake_remux(source, output):
        remuxed.append((Path(source).name, Path(output).name))
        Path(output).write_bytes(b"m4a-data")
        return Path(output)

    monkeypatch.setattr(bili_mod, "remux_audio", fake_remux)
    task_dir = staging / "t1"
    state = {
        "task_id": "t1",
        "task_dir": task_dir,
        "url": "https://www.bilibili.com/video/BV1xx411c7mD",
        "title": "有声书 第1集",
        "status": "queued",
        "message": "",
        "progress": 0.0,
        "speed_bps": 0,
        "downloaded_bytes": 0,
        "total_bytes": 0,
        "error": "",
        "save_path": "",
        "result": None,
        "audio_only": True,
        "max_height": 1080,
        "audio_quality": "132K",
        "cancel_event": threading.Event(),
        "pause_requested": False,
    }
    backend._tasks["t1"] = state
    backend._run("t1", state)
    assert state["status"] == "completed", state
    assert downloaded == ["30032"]  # 仅下载选定的音频流，不下视频
    assert remuxed and remuxed[0][0].startswith("audio.")
    final = task_dir / "有声书 第1集.m4a"
    assert final.is_file() and final.read_bytes() == b"m4a-data"
    assert not list(task_dir.glob("audio.*"))
    result = state["result"]
    assert result["audio_only"] is True and result["video_quality"] == ""
    assert result["audio_quality"] == "132K" and result["file_name"] == final.name


def test_bilibili_backend_add_reads_option_meta(tmp_path, monkeypatch):
    import time

    from dslb_downloader.adapters.backends.bilibili import BilibiliNativeBackend
    from dslb_downloader.core.models import DownloadTask

    backend = BilibiliNativeBackend(download_dir=tmp_path)
    seen: dict = {}
    monkeypatch.setattr(backend, "_run", lambda remote_id, state: seen.update(state))
    task = DownloadTask(
        id="t1",
        status="queued",
        backend="bilibili",
        source_url="https://www.bilibili.com/video/BV1xx411c7mD",
        title="x",
        meta={
            "bili_episode_url": "https://www.bilibili.com/video/BV1xx411c7mD?p=1",
            "bili_audio_only": True,
            "bili_max_height": 480,
            "bili_audio_quality": "132K",
        },
    )
    try:
        backend.add(task)
        deadline = time.time() + 2
        while time.time() < deadline and not seen:
            time.sleep(0.01)
        assert seen.get("audio_only") is True
        assert seen.get("max_height") == 480
        assert seen.get("audio_quality") == "132K"
        assert seen.get("url", "").endswith("?p=1")
    finally:
        backend.close()


def test_runtime_download_bilibili_hit_forwards_options(tmp_path, monkeypatch):
    from dslb_downloader.core.models import SearchHit
    from dslb_downloader.core.paths import AppPaths
    from dslb_downloader.ui import runtime as rt_mod

    calls: dict = {}

    def fake_prepare(url, **kwargs):
        calls["url"] = url
        calls.update(kwargs)
        return []

    monkeypatch.setattr(rt_mod, "prepare_bilibili_tasks", fake_prepare)
    runtime = rt_mod.Runtime(paths=AppPaths.from_home(tmp_path / "dl"), start_timer=False)
    try:
        monkeypatch.setattr(runtime, "_ensure_backend", lambda: None)
        monkeypatch.setattr(runtime.service, "dispatch", lambda: None)
        hit = SearchHit(
            source="bilibili",
            kind="release",
            title="x",
            url="https://www.bilibili.com/video/BV1xx411c7mD",
            extra={"provider": "bilibili"},
        )
        tasks = runtime.download_bilibili_hit(
            hit, audio_only=True, max_height=720, audio_quality="132K", episode_id="2", title_override="P2"
        )
        assert tasks == []
        assert calls["audio_only"] is True and calls["max_height"] == 720
        assert calls["audio_quality"] == "132K" and calls["only_episode"] == "2"
        assert calls["title_override"] == "P2"
    finally:
        runtime.shutdown()
