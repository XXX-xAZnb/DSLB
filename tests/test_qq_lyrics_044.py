"""0.44.0 QQ 音乐 QRC 歌词解码：解密/解析/译文与罗马音对齐、客户端取词与下载元数据接入。"""
from __future__ import annotations

from dslb.core.music_download import _collect_track_metadata
from dslb.core.music_providers import QQMusicClient
from dslb.core.netease_music import NeteaseTrack
from dslb.core.qrc import (
    decode_qq_lyric_fields, decrypt_qrc_hex, extract_lyric_content, format_lrc_time,
    parse_plain_timed_lines, parse_qrc_content, qrc_to_lrc,
)

# 由 MIT 许可的 QrcKit 参考实现加密生成的自包含测试向量（非真实歌曲歌词）
MAIN_HEX = (
    "0C8D67DD3E549974B64ED2680459F13881AA15D10DB4CC8324B86311D0D741BD6AF5D8724F2B75716C3A763AFD2E12953"
    "7CA1FA437EEC9C339DBFA5969F598BF21076E589715BE8F0CB4A1BA388EEC2D53238E91B2CF42B2A2E18B1F54C860C77B"
    "7D04E372E291F40688AB443A7E51A9C6B0C4DC260BD163312DFDE32D65D68CC6D1FB58E1079822FA6538D4448148FD0FC648"
    "4E6B968A957765E286A01A021C1558B074E6ACA279FF7615CC85173B06673E8835B43642C4CE76110ACD3B4114B4807F348"
    "6B50F65CF09D3A88E0FA4A49FAD8B2F2E8596005BEED6C29948086DB87A043A6D1A7C27ADA1E6FF499730E39575C7125C9CA"
    "65AAD5B685C95BD96CC"
)
TRANS_HEX = (
    "AF52CCCEDF3E0E06477045B673BB5F75DE65A6972D1921EF20EF06C4922BE89EDAF242449E1E531E19FCC4024432D187A4"
    "39C84ACE5727F96C5E17617E3D8A524682F82855D9F1E4E31300C2F5313E5D2AAD9161AC88B26EE849F5BA1CB482184281"
    "55F4EE12FCC928DBA35621D07FC2"
)
ROMA_HEX = (
    "0C8D67DD3E549974B64ED2680459F13881AA15D10DB4CC8324B86311D0D741BD6AF5D8724F2B75716C3A763AFD2E12954"
    "40B85EA0FE0BC84E3E9E35CF02D8CD9378E8568C45FC144C4C8D9B70CB163DA9D4A809AAEFBF8619072CDF759E53CB235"
    "BA75BFE06957C054D7D5A422ED4D3EF465538C8A06819B045E55313E066AFD702FF791ADCE5BEBBCF4E23018C5982DC989"
    "A9D2018B068EDFA5C41C24E5404A373FA71C7132F2CB4F66EE60DD2CE19E2E814387306134FC5BA47F9A2909B7CCA2963A"
    "79DFAE123A52641D563D9DA8FA"
)
EXPECTED_LRC = "[ti:测试之歌]\n[ar:测试歌手]\n[offset:0]\n[00:00.000]你好 世界\n[00:01.500]第二句"
EXPECTED_TRANS = "[00:00.000]你好，世界\n[00:01.500]第二句译文"
EXPECTED_ROMA = "[00:00.000]ni hao\n[00:01.500]di erju"


def test_qrc_vectors_decode_to_lrc_translation_and_roma():
    # 主歌词/译文/罗马音三个字段均从真实接口同款密文解码并规范化
    decoded = decode_qq_lyric_fields(MAIN_HEX, TRANS_HEX, ROMA_HEX)
    assert decoded["lrc"] == EXPECTED_LRC
    assert decoded["translation"] == EXPECTED_TRANS
    assert decoded["romalrc"] == EXPECTED_ROMA
    assert decrypt_qrc_hex(MAIN_HEX).startswith('<?xml version="1.0"')
    # 无译文/罗马音时只返回主歌词
    only = decode_qq_lyric_fields(MAIN_HEX)
    assert only["lrc"] == EXPECTED_LRC and only["translation"] == "" and only["romalrc"] == ""
    # 篡改/截断/奇数长度/空值/非十六进制：安全返回空，不抛异常也不返回乱码
    assert decrypt_qrc_hex("") == "" and decrypt_qrc_hex("ABC") == "" and decrypt_qrc_hex("ZZZZ") == ""
    assert decode_qq_lyric_fields(MAIN_HEX[:64])["lrc"] == ""
    assert decode_qq_lyric_fields("00" * 16)["lrc"] == ""
    assert decode_qq_lyric_fields("not-hex-at-all")["lrc"] == ""
    # 已是明文（LRC/QRC XML）时原样返回，解析器仍可处理
    plain_xml = decode_qq_lyric_fields('<Lyric_1 LyricContent="[0,500]明文(0,100)歌词(100,100)"/>')
    assert plain_xml["lrc"] == "[00:00.000]明文歌词"


def test_qrc_parser_variants_and_aux_parsing_helpers():
    # 多时间戳 LRC、两位/三位毫秒、逐字时间戳剥离
    plain = "<Lyric_1 LyricContent=\"[offset:0]\n[0,2000]你(0,200)好(200,200)\n[2000,500]再(2000,100)见(2100,100)\"/>"
    assert extract_lyric_content(plain).startswith("[offset:0]")
    meta, timed = parse_qrc_content(plain)
    assert meta == ["[offset:0]"] and timed == [(0, "你好"), (2000, "再见")]
    assert qrc_to_lrc(plain) == "[offset:0]\n[00:00.000]你好\n[00:02.000]再见"
    assert format_lrc_time(61_005) == "[01:01.005]" and format_lrc_time(0) == "[00:00.000]"
    # 普通 LRC：一行多时间戳、[mm:ss.xx] 两位小数按 10ms 计，空内容跳过
    plain_lrc = "[ti:标题]\n[00:01.5]甲\n[00:02.25][00:03.250]乙\n[00:04.00]\n[ar:歌手]\n"
    assert parse_plain_timed_lines(plain_lrc) == [(1500, "甲"), (2250, "乙"), (3250, "乙")]
    # 对齐：容差 100ms 内的行映射到主歌词时间戳，超出容差或空文本丢弃
    main = [(1000, "甲"), (2000, "乙"), (3000, "丙")]
    from dslb.core.qrc import align_timed_lines

    aligned = align_timed_lines([(1090, "A"), (2050, "B"), (2500, "C"), (2990, "  ")], main)
    assert aligned == "[00:01.000]A\n[00:02.000]B"


def test_qq_fetch_lyric_requests_detail_then_play_lyric_info(monkeypatch):
    import dslb.core.music_providers as mp

    calls = []

    def fake_post(url, body, *, headers=None, timeout=12):
        calls.append({"url": url, "body": body, "headers": dict(headers or {})})
        req = body.get("req") or {}
        if req.get("method") == "get_song_detail_yqq":
            assert req.get("module") == "music.pf_song_detail_svr"
            assert req.get("param", {}).get("song_mid") == "0039MnYb0qxYhV"
            return {"code": 0, "req": {"code": 0, "data": {"track_info": {"id": 97773, "mid": "0039MnYb0qxYhV"}}}}
        assert req.get("method") == "GetPlayLyricInfo"
        assert req.get("module") == "music.musichallSong.PlayLyricInfo"
        param = req.get("param") or {}
        assert param.get("songID") == 97773 and param.get("crypt") == 1 and param.get("qrc") == 1
        assert param.get("trans") == 1 and param.get("roma") == 1 and param.get("format") == "json"
        return {"code": 0, "req": {"code": 0, "data": {"lyric": MAIN_HEX, "trans": TRANS_HEX, "roma": ROMA_HEX}}}

    monkeypatch.setattr(mp, "_json_post", fake_post)
    lyric = QQMusicClient().fetch_lyric("0039MnYb0qxYhV")
    assert lyric.lrc == EXPECTED_LRC and lyric.translation == EXPECTED_TRANS and lyric.romalrc == EXPECTED_ROMA
    assert len(calls) == 2 and calls[0]["url"] == "https://u.y.qq.com/cgi-bin/musicu.fcg"
    assert calls[1]["url"] == calls[0]["url"] and "y.qq.com" in calls[0]["headers"].get("Referer", "")
    # 空 song_id 不发请求
    calls.clear()
    assert QQMusicClient().fetch_lyric("  ").lrc == "" and calls == []


def test_qq_fetch_lyric_failure_paths_return_empty(monkeypatch):
    import dslb.core.music_providers as mp

    # 1) 歌曲详情没有数值 id（如部分失效/受限曲目）
    monkeypatch.setattr(mp, "_json_post", lambda url, body, **kw: {"code": 0, "req": {"code": 0, "data": {"track_info": {"id": 0}}}})
    assert QQMusicClient().fetch_lyric("bad-mid").lrc == ""
    # 2) 歌词接口业务码非 0
    def detail_ok(url, body, **kw):
        if (body.get("req") or {}).get("method") == "get_song_detail_yqq":
            return {"code": 0, "req": {"code": 0, "data": {"track_info": {"id": 97773}}}}
        return {"code": 0, "req": {"code": -1, "data": {}}}

    monkeypatch.setattr(mp, "_json_post", detail_ok)
    assert QQMusicClient().fetch_lyric("mid").lrc == ""
    # 3) 网络异常：下载流程不应因歌词失败而失败
    def boom(url, body, **kw):
        raise OSError("network down")

    monkeypatch.setattr(mp, "_json_post", boom)
    assert QQMusicClient().fetch_lyric("mid").lrc == ""
    # 4) 返回被截断的歌词密文
    def detail_trunc(url, body, **kw):
        if (body.get("req") or {}).get("method") == "get_song_detail_yqq":
            return {"code": 0, "req": {"code": 0, "data": {"track_info": {"id": 1}}}}
        return {"code": 0, "req": {"code": 0, "data": {"lyric": MAIN_HEX[:64], "trans": "", "roma": ""}}}

    monkeypatch.setattr(mp, "_json_post", detail_trunc)
    assert QQMusicClient().fetch_lyric("mid").lrc == ""


def test_qq_download_metadata_includes_decoded_lyrics(monkeypatch):
    import dslb.core.music_providers as mp

    def fake_post(url, body, **kw):
        if (body.get("req") or {}).get("method") == "get_song_detail_yqq":
            return {"code": 0, "req": {"code": 0, "data": {"track_info": {"id": 97773}}}}
        return {"code": 0, "req": {"code": 0, "data": {"lyric": MAIN_HEX, "trans": TRANS_HEX, "roma": ROMA_HEX}}}

    monkeypatch.setattr(mp, "_json_post", fake_post)
    track = NeteaseTrack(id="0039MnYb0qxYhV", title="测试之歌", artist="测试歌手", album="测试专辑", platform="qqmusic")
    out: dict = {}
    _collect_track_metadata(QQMusicClient(), track, out)
    assert out["lyrics"] == EXPECTED_LRC
    assert out["lyrics_translation"] == EXPECTED_TRANS
    assert out["lyrics_romalrc"] == EXPECTED_ROMA
    assert out["source"] == "qqmusic" and out["source_id"] == "0039MnYb0qxYhV"
    assert out["lyrics_instrumental"] is False
