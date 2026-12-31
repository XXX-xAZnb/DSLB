"""QQ 音乐 QRC 歌词解码与 LRC 转换（0.44.0）。

QRC 解密核心（非标准 3DES 变体 + zlib）改编自 T1m3Prt/QrcKit（MIT License，Copyright (c) 2026 Timeprt）：
https://github.com/T1m3Prt/QrcKit —— 仅移植纯 Python 解密核心（SB/SHIFT/PC_*/_bit_*/ip/invip/f/key_setup/crypt_block/_des）。
在线接口字段与 QRC 逐字时间戳 → 标准 LRC / 译文 / 罗马音对齐思路参考 lyswhut/lx-music-desktop
（Apache-2.0，src/renderer/utils/musicSdk/tx/lyric.js 与 qrcDecode.js），未复制其代码。
"""
from __future__ import annotations

from bisect import bisect_left
import re
import zlib

# ------------------------------------------------------------------ DES core（QrcKit MIT）
SB = [
    [14, 4, 13, 1, 2, 15, 11, 8, 3, 10, 6, 12, 5, 9, 0, 7, 0, 15, 7, 4, 14, 2, 13, 1, 10, 6, 12, 11, 9, 5, 3, 8, 4, 1, 14, 8, 13, 6, 2, 11, 15, 12, 9, 7, 3, 10, 5, 0, 15, 12, 8, 2, 4, 9, 1, 7, 5, 11, 3, 14, 10, 0, 6, 13],
    [15, 1, 8, 14, 6, 11, 3, 4, 9, 7, 2, 13, 12, 0, 5, 10, 3, 13, 4, 7, 15, 2, 8, 15, 12, 0, 1, 10, 6, 9, 11, 5, 0, 14, 7, 11, 10, 4, 13, 1, 5, 8, 12, 6, 9, 3, 2, 15, 13, 8, 10, 1, 3, 15, 4, 2, 11, 6, 7, 12, 0, 5, 14, 9],
    [10, 0, 9, 14, 6, 3, 15, 5, 1, 13, 12, 7, 11, 4, 2, 8, 13, 7, 0, 9, 3, 4, 6, 10, 2, 8, 5, 14, 12, 11, 15, 1, 13, 6, 4, 9, 8, 15, 3, 0, 11, 1, 2, 12, 5, 10, 14, 7, 1, 10, 13, 0, 6, 9, 8, 7, 4, 15, 14, 3, 11, 5, 2, 12],
    [7, 13, 14, 3, 0, 6, 9, 10, 1, 2, 8, 5, 11, 12, 4, 15, 13, 8, 11, 5, 6, 15, 0, 3, 4, 7, 2, 12, 1, 10, 14, 9, 10, 6, 9, 0, 12, 11, 7, 13, 15, 1, 3, 14, 5, 2, 8, 4, 3, 15, 0, 6, 10, 10, 13, 8, 9, 4, 5, 11, 12, 7, 2, 14],
    [2, 12, 4, 1, 7, 10, 11, 6, 8, 5, 3, 15, 13, 0, 14, 9, 14, 11, 2, 12, 4, 7, 13, 1, 5, 0, 15, 10, 3, 9, 8, 6, 4, 2, 1, 11, 10, 13, 7, 8, 15, 9, 12, 5, 6, 3, 0, 14, 11, 8, 12, 7, 1, 14, 2, 13, 6, 15, 0, 9, 10, 4, 5, 3],
    [12, 1, 10, 15, 9, 2, 6, 8, 0, 13, 3, 4, 14, 7, 5, 11, 10, 15, 4, 2, 7, 12, 9, 5, 6, 1, 13, 14, 0, 11, 3, 8, 9, 14, 15, 5, 2, 8, 12, 3, 7, 0, 4, 10, 1, 13, 11, 6, 4, 3, 2, 12, 9, 5, 15, 10, 11, 14, 1, 7, 6, 0, 8, 13],
    [4, 11, 2, 14, 15, 0, 8, 13, 3, 12, 9, 7, 5, 10, 6, 1, 13, 0, 11, 7, 4, 9, 1, 10, 14, 3, 5, 12, 2, 15, 8, 6, 1, 4, 11, 13, 12, 3, 7, 14, 10, 15, 6, 8, 0, 5, 9, 2, 6, 11, 13, 8, 1, 4, 10, 7, 9, 5, 0, 15, 14, 2, 3, 12],
    [13, 2, 8, 4, 6, 15, 11, 1, 10, 9, 3, 14, 5, 0, 12, 7, 1, 15, 13, 8, 10, 3, 7, 4, 12, 5, 6, 11, 0, 14, 9, 2, 7, 11, 4, 1, 9, 12, 14, 2, 0, 6, 10, 13, 15, 3, 5, 8, 2, 1, 14, 7, 4, 10, 8, 13, 15, 12, 9, 0, 3, 5, 6, 11],
]
SHIFT = (1, 1, 2, 2, 2, 2, 2, 2, 1, 2, 2, 2, 2, 2, 2, 1)
PC_C = (56, 48, 40, 32, 24, 16, 8, 0, 57, 49, 41, 33, 25, 17, 9, 1, 58, 50, 42, 34, 26, 18, 10, 2, 59, 51, 43, 35)
PC_D = (62, 54, 46, 38, 30, 22, 14, 6, 61, 53, 45, 37, 29, 21, 13, 5, 60, 52, 44, 36, 28, 20, 12, 4, 27, 19, 11, 3)
PC2 = (13, 16, 10, 23, 0, 4, 2, 27, 14, 5, 20, 9, 22, 18, 11, 3, 25, 7, 15, 6, 26, 19, 12, 1, 40, 51, 30, 36, 46, 54, 29, 39, 50, 44, 32, 47, 43, 48, 38, 55, 33, 52, 45, 41, 49, 35, 28, 31)


def _bit_a(a, b, c):
    byteidx = b // 32 * 4 + 3 - (b % 32) // 8
    bit = (a[byteidx] >> (7 - (b % 8))) & 1
    return bit << c


def _bit_intr(a, b, c):
    return ((a >> (31 - b)) & 1) << c


def _bit_intl(a, b, c):
    return ((a << b) & 0x80000000) >> c


def _sboxbit(a):
    return (a & 0x20) | ((a & 0x1F) >> 1) | ((a & 1) << 4)


def _ip(inp):
    s0 = 0
    s1 = 0
    for b, sh in [(57, 31), (49, 30), (41, 29), (33, 28), (25, 27), (17, 26), (9, 25), (1, 24), (59, 23), (51, 22), (43, 21), (35, 20), (27, 19), (19, 18), (11, 17), (3, 16), (61, 15), (53, 14), (45, 13), (37, 12), (29, 11), (21, 10), (13, 9), (5, 8), (63, 7), (55, 6), (47, 5), (39, 4), (31, 3), (23, 2), (15, 1), (7, 0)]:
        s0 |= _bit_a(inp, b, sh)
    for b, sh in [(56, 31), (48, 30), (40, 29), (32, 28), (24, 27), (16, 26), (8, 25), (0, 24), (58, 23), (50, 22), (42, 21), (34, 20), (26, 19), (18, 18), (10, 17), (2, 16), (60, 15), (52, 14), (44, 13), (36, 12), (28, 11), (20, 10), (12, 9), (4, 8), (62, 7), (54, 6), (46, 5), (38, 4), (30, 3), (22, 2), (14, 1), (6, 0)]:
        s1 |= _bit_a(inp, b, sh)
    return s0, s1


def _invip(s0, s1):
    out = [0] * 8
    out[3] = _bit_intr(s1, 7, 7) | _bit_intr(s0, 7, 6) | _bit_intr(s1, 15, 5) | _bit_intr(s0, 15, 4) | _bit_intr(s1, 23, 3) | _bit_intr(s0, 23, 2) | _bit_intr(s1, 31, 1) | _bit_intr(s0, 31, 0)
    out[2] = _bit_intr(s1, 6, 7) | _bit_intr(s0, 6, 6) | _bit_intr(s1, 14, 5) | _bit_intr(s0, 14, 4) | _bit_intr(s1, 22, 3) | _bit_intr(s0, 22, 2) | _bit_intr(s1, 30, 1) | _bit_intr(s0, 30, 0)
    out[1] = _bit_intr(s1, 5, 7) | _bit_intr(s0, 5, 6) | _bit_intr(s1, 13, 5) | _bit_intr(s0, 13, 4) | _bit_intr(s1, 21, 3) | _bit_intr(s0, 21, 2) | _bit_intr(s1, 29, 1) | _bit_intr(s0, 29, 0)
    out[0] = _bit_intr(s1, 4, 7) | _bit_intr(s0, 4, 6) | _bit_intr(s1, 12, 5) | _bit_intr(s0, 12, 4) | _bit_intr(s1, 20, 3) | _bit_intr(s0, 20, 2) | _bit_intr(s1, 28, 1) | _bit_intr(s0, 28, 0)
    out[7] = _bit_intr(s1, 3, 7) | _bit_intr(s0, 3, 6) | _bit_intr(s1, 11, 5) | _bit_intr(s0, 11, 4) | _bit_intr(s1, 19, 3) | _bit_intr(s0, 19, 2) | _bit_intr(s1, 27, 1) | _bit_intr(s0, 27, 0)
    out[6] = _bit_intr(s1, 2, 7) | _bit_intr(s0, 2, 6) | _bit_intr(s1, 10, 5) | _bit_intr(s0, 10, 4) | _bit_intr(s1, 18, 3) | _bit_intr(s0, 18, 2) | _bit_intr(s1, 26, 1) | _bit_intr(s0, 26, 0)
    out[5] = _bit_intr(s1, 1, 7) | _bit_intr(s0, 1, 6) | _bit_intr(s1, 9, 5) | _bit_intr(s0, 9, 4) | _bit_intr(s1, 17, 3) | _bit_intr(s0, 17, 2) | _bit_intr(s1, 25, 1) | _bit_intr(s0, 25, 0)
    out[4] = _bit_intr(s1, 0, 7) | _bit_intr(s0, 0, 6) | _bit_intr(s1, 8, 5) | _bit_intr(s0, 8, 4) | _bit_intr(s1, 16, 3) | _bit_intr(s0, 16, 2) | _bit_intr(s1, 24, 1) | _bit_intr(s0, 24, 0)
    return bytes(out)


def _f(state, key):
    t1 = _bit_intl(state, 31, 0) | ((state & 0xF0000000) >> 1) | _bit_intl(state, 4, 5) | _bit_intl(state, 3, 6) | ((state & 0x0F000000) >> 3) | _bit_intl(state, 8, 11) | _bit_intl(state, 7, 12) | ((state & 0x00F00000) >> 5) | _bit_intl(state, 12, 17) | _bit_intl(state, 11, 18) | ((state & 0x000F0000) >> 7) | _bit_intl(state, 16, 23)
    t2 = _bit_intl(state, 15, 0) | ((state & 0x0000F000) << 15) | _bit_intl(state, 20, 5) | _bit_intl(state, 19, 6) | ((state & 0x00000F00) << 13) | _bit_intl(state, 24, 11) | _bit_intl(state, 23, 12) | ((state & 0x000000F0) << 11) | _bit_intl(state, 28, 17) | _bit_intl(state, 27, 18) | ((state & 0x0000000F) << 9) | _bit_intl(state, 0, 23)
    lr = [(t1 >> 24) & 255, (t1 >> 16) & 255, (t1 >> 8) & 255, (t2 >> 24) & 255, (t2 >> 16) & 255, (t2 >> 8) & 255]
    for i in range(6):
        lr[i] ^= key[i]
    s = (SB[0][_sboxbit(lr[0] >> 2)] << 28) | (SB[1][_sboxbit(((lr[0] & 3) << 4) | (lr[1] >> 4))] << 24) | (SB[2][_sboxbit(((lr[1] & 15) << 2) | (lr[2] >> 6))] << 20) | (SB[3][_sboxbit(lr[2] & 63)] << 16) | (SB[4][_sboxbit(lr[3] >> 2)] << 12) | (SB[5][_sboxbit(((lr[3] & 3) << 4) | (lr[4] >> 4))] << 8) | (SB[6][_sboxbit(((lr[4] & 15) << 2) | (lr[5] >> 6))] << 4) | SB[7][_sboxbit(lr[5] & 63)]
    pbits = [15, 6, 19, 20, 28, 11, 27, 16, 0, 14, 22, 25, 4, 17, 30, 9, 1, 7, 23, 13, 31, 26, 2, 8, 18, 12, 29, 5, 21, 10, 3, 24]
    out = 0
    for i, b in enumerate(pbits):
        out |= _bit_intl(s, b, i)
    return out


def _key_setup(key, decrypt):
    c = 0
    d = 0
    for i in range(28):
        c |= _bit_a(key, PC_C[i], 31 - i)
        d |= _bit_a(key, PC_D[i], 31 - i)
    sched = [[0] * 6 for _ in range(16)]
    for i in range(16):
        c = ((c << SHIFT[i]) | (c >> (28 - SHIFT[i]))) & 0xFFFFFFF0
        d = ((d << SHIFT[i]) | (d >> (28 - SHIFT[i]))) & 0xFFFFFFF0
        tg = 15 - i if decrypt else i
        for j in range(24):
            sched[tg][j // 8] |= _bit_intr(c, PC2[j], 7 - (j % 8))
        for j in range(24, 48):
            sched[tg][j // 8] |= _bit_intr(d, PC2[j] - 27, 7 - (j % 8))
    return sched


def _crypt_block(inp, sched):
    s0, s1 = _ip(inp)
    for idx in range(15):
        t = s1
        s1 = _f(s1, sched[idx]) ^ s0
        s0 = t
    s0 = _f(s1, sched[15]) ^ s0
    return _invip(s0, s1)


# QRC 固定密钥：!@#)(*$%123ZXC!@!@#)(NHL（与 LX Music qrcDecode.js 的 24 字节 QRC_KEY 一致）
K1 = b"!@#)(NHLiuy*$%^&"
K2 = b"123ZXC!@#)(*$%^&"
K3 = b"!@#)(*$%^&abcDEF"
_S1 = _key_setup(K1, True)
_S2 = _key_setup(K2, False)
_S3 = _key_setup(K3, True)


def _des(data: bytes) -> bytes:
    out = bytearray()
    for i in range(0, len(data), 8):
        block = data[i:i + 8]
        for sched in (_S1, _S2, _S3):
            block = _crypt_block(block, sched)
        out += block
    return bytes(out)


# ------------------------------------------------------------------ decrypt + parse
_QRC_LINE = re.compile(r"^\[(\d+),(\d+)\](.*)$")
_WORD_TIME = re.compile(r"\(\d+,\d+\)")
_LEADING_STAMP = re.compile(r"^\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_META_LINE = re.compile(r"^\[(ti|ar|al|by|offset|re|ve|length):", re.I)
MAX_QRC_DECOMPRESSED_BYTES = 4 * 1024 * 1024


def _zlib_decompress_limited(raw: bytes, limit: int) -> bytes:
    """带输出上限的 zlib 解压；用 decompress(..., limit+1) 防止压缩炸弹撑爆内存。"""
    dec = zlib.decompressobj()
    out = dec.decompress(raw, limit + 1)
    if len(out) > limit or dec.unconsumed_tail:
        raise ValueError("QRC 歌词解压数据超过大小上限")
    tail = dec.flush(limit + 1 - len(out))
    if len(out) + len(tail) > limit:
        raise ValueError("QRC 歌词解压数据超过大小上限")
    return out + tail


def decrypt_qrc_bytes(data: bytes) -> bytes:
    """QRC 密文字节 → zlib 解压后的 UTF-8 字节；长度非法/解密失败抛异常。"""
    if not data or len(data) % 8 != 0:
        raise ValueError("QRC 数据长度不是 8 的倍数")
    raw = _des(data)
    try:
        return _zlib_decompress_limited(raw, MAX_QRC_DECOMPRESSED_BYTES)
    except zlib.error:
        # 兼容部分尾部不完整的 zlib 流（LX Music 用 Z_SYNC_FLUSH 容忍）
        dec = zlib.decompressobj()
        out = dec.decompress(raw, MAX_QRC_DECOMPRESSED_BYTES + 1)
        if not out:
            raise
        if len(out) > MAX_QRC_DECOMPRESSED_BYTES or dec.unconsumed_tail:
            raise ValueError("QRC 歌词解压数据超过大小上限")
        return out


def decrypt_qrc_hex(hex_text: str) -> str:
    """解密 QQ 接口返回的十六进制 QRC 歌词；空/奇数长度/解密失败返回 ""。已是明文则原样返回。"""
    text = str(hex_text or "").strip().lstrip("\ufeff")
    if not text:
        return ""
    if text[0] in "<[{":
        return text
    if len(text) % 2:
        return ""
    try:
        plain = decrypt_qrc_bytes(bytes.fromhex(text)).decode("utf-8", errors="replace")
    except Exception:
        return ""
    return plain.lstrip("\ufeff")


def _lrc_ms(mm: str, ss: str, frac: str | None) -> int:
    frac = frac or ""
    if len(frac) == 1:
        ms = int(frac) * 100
    elif len(frac) == 2:
        ms = int(frac) * 10
    elif len(frac) >= 3:
        ms = int(frac[:3])
    else:
        ms = 0
    return (int(mm) * 60 + int(ss)) * 1000 + ms


def format_lrc_time(ms: int) -> str:
    ms = max(0, int(ms))
    return f"[{ms // 60000:02d}:{(ms % 60000) // 1000:02d}.{ms % 1000:03d}]"


def extract_lyric_content(plain: str) -> str:
    """从 QQ QRC XML（<Lyric_1 LyricContent="..." />）中取出歌词正文；无包装时原样返回。"""
    text = str(plain or "")
    idx = text.find('LyricContent="')
    if idx < 0:
        return text
    body = text[idx + len('LyricContent="'):]
    end = body.rfind('"/>')
    if end >= 0:
        body = body[:end]
    return body


def parse_qrc_content(plain: str) -> tuple[list[str], list[tuple[int, str]]]:
    """解析 QRC 正文/明文 LRC，返回 (元数据行, [(起始毫秒, 纯文本歌词行)])。"""
    body = extract_lyric_content(plain).replace("\r\n", "\n").replace("\r", "\n")
    meta: list[str] = []
    timed: list[tuple[int, str]] = []
    for raw in body.split("\n"):
        line = raw.strip()
        if not line:
            continue
        match = _QRC_LINE.match(line)
        if match:
            text = _WORD_TIME.sub("", match.group(3)).strip()
            timed.append((int(match.group(1)), text))
            continue
        stamp = _LEADING_STAMP.match(line)
        if stamp:
            # 标准 LRC 可能一行多个时间戳；逐字时间标签在 QRC 之外直接忽略
            rest = line
            stamps: list[int] = []
            while True:
                m = _LEADING_STAMP.match(rest)
                if not m:
                    break
                stamps.append(_lrc_ms(m.group(1), m.group(2), m.group(3)))
                rest = rest[m.end():]
            content = rest.strip()
            if content:
                for ms in stamps:
                    timed.append((ms, content))
            continue
        if _META_LINE.match(line):
            meta.append(line)
    timed.sort(key=lambda item: item[0])
    return meta, timed


def parse_plain_timed_lines(text: str) -> list[tuple[int, str]]:
    """解析普通/多时间标签 LRC，返回 [(毫秒, 文本)]；无时间戳或纯元数据行忽略。"""
    body = extract_lyric_content(text).replace("\r\n", "\n").replace("\r", "\n")
    out: list[tuple[int, str]] = []
    for raw in body.split("\n"):
        line = raw.strip()
        if not line or not _LEADING_STAMP.match(line):
            continue
        stamps: list[int] = []
        rest = line
        while True:
            m = _LEADING_STAMP.match(rest)
            if not m:
                break
            stamps.append(_lrc_ms(m.group(1), m.group(2), m.group(3)))
            rest = rest[m.end():]
        content = rest.strip()
        if not content:
            continue
        for ms in stamps:
            out.append((ms, content))
    return out


def qrc_to_lrc(plain: str) -> str:
    """QRC 正文/明文 → 标准 LRC（含 [ti:]/[ar:]/[al:]/[offset:] 等元数据，逐字时间标签已剥离）。"""
    meta, timed = parse_qrc_content(plain)
    lines = list(meta)
    lines.extend(format_lrc_time(ms) + text for ms, text in timed)
    return "\n".join(lines)


def align_timed_lines(items: list[tuple[int, str]], reference: list[tuple[int, str]], tolerance_ms: int = 100) -> str:
    """把译文/罗马音行的起始时间对齐到主歌词的最近时间戳（容差 100ms），输出标准 LRC。"""
    if not items or not reference:
        return ""
    ref_times = [int(ms) for ms, _ in reference]
    out: list[str] = []
    for ms, text in items:
        content = str(text or "").strip()
        if not content:
            continue
        pos = bisect_left(ref_times, ms)
        candidates = []
        if pos < len(ref_times):
            candidates.append(pos)
        if pos > 0:
            candidates.append(pos - 1)
        if not candidates:
            continue
        best = min(candidates, key=lambda idx: abs(ref_times[idx] - ms))
        if abs(ref_times[best] - ms) <= tolerance_ms:
            out.append(format_lrc_time(ref_times[best]) + content)
    return "\n".join(out)


def decode_qq_lyric_fields(lyric_value: str, trans_value: str = "", roma_value: str = "") -> dict:
    """解密并规范化 GetPlayLyricInfo 返回的 lyric/trans/roma 三个字段。

    返回 ``{"lrc": 主歌词标准 LRC, "translation": 对齐后的译文 LRC, "romalrc": 对齐后的罗马音 LRC}``；
    任一字段缺失/解密失败时对应结果为空串。主歌词解析失败（无有效行）时也返回空结果，避免写入乱码。
    """
    empty = {"lrc": "", "translation": "", "romalrc": ""}
    main_plain = decrypt_qrc_hex(str(lyric_value or ""))
    if not main_plain:
        return empty
    meta, timed = parse_qrc_content(main_plain)
    if not timed:
        return empty
    lrc = "\n".join(list(meta) + [format_lrc_time(ms) + text for ms, text in timed])

    trans_lrc = ""
    trans_plain = decrypt_qrc_hex(str(trans_value or ""))
    if trans_plain:
        tlines = parse_plain_timed_lines(trans_plain)
        trans_lrc = align_timed_lines(tlines, timed)

    roma_lrc = ""
    roma_plain = decrypt_qrc_hex(str(roma_value or ""))
    if roma_plain:
        _r_meta, rlines = parse_qrc_content(roma_plain)
        roma_lrc = align_timed_lines(rlines, timed)

    return {"lrc": lrc, "translation": trans_lrc, "romalrc": roma_lrc}
