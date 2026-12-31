"""在线音乐流落盘：校验、写标签与后处理。

只保存账号/平台返回的完整音频（试听/无权限在 ``NeteaseClient.resolve_best_stream`` 已拒绝）；
下载先写 ``.part``，Content-Type/首字节/音频可解析校验通过后再替换最终文件。
"""
from __future__ import annotations

import base64
import io
import re
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Callable

from .netease_music import (
    LEVEL_INFO, NeteaseError, NeteaseLyric, NeteaseStream, NeteaseTrack, _DEFAULT_UA,
)

ProgressFn = Callable[[int, int], None]
_CHUNK = 64 * 1024
MAX_AUDIO_DOWNLOAD_BYTES = 512 * 1024 * 1024
_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_AUDIO_MAGIC = (b"ID3", b"fLaC", b"OggS", b"RIFF")


class DownloadError(RuntimeError):
    pass


def sanitize_filename(name: str, *, max_len: int = 110) -> str:
    text = _INVALID_FILENAME.sub("_", str(name or "")).strip().rstrip(". ")
    text = re.sub(r"\s+", " ", text)
    if not text:
        text = "track"
    if len(text) > max_len:
        text = text[:max_len].rstrip(". ")
    return text or "track"


def audio_looks_valid(head: bytes) -> bool:
    """快速拒绝 HTML/JSON 错误页；完整有效性最后由 mutagen 解析确认。"""
    if not head:
        return False
    stripped = head.lstrip()
    if not stripped:
        return False
    if stripped[:1] in (b"<", b"{", b"["):
        return False
    if any(head.startswith(m) for m in _AUDIO_MAGIC):
        return True
    if len(head) >= 8 and head[4:8] == b"ftyp":  # m4a/mp4
        return True
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:  # mp3 frame
        return True
    return True


def audio_is_parseable(path: Path) -> bool:
    try:
        import mutagen

        audio = mutagen.File(str(path))
        if audio is None:
            return False
        info = getattr(audio, "info", None)
        length = float(getattr(info, "length", 0) or 0)
        return length > 0
    except Exception:
        return False


def write_audio_tags(
    path: Path, *, title: str, artist: str, album: str,
    album_artist: str = "", track_no: int | None = None, disc_no: int | None = None,
    year: str = "", cover_bytes: bytes = b"", lyrics: str = "",
    lyrics_translation: str = "",
) -> bool:
    """写标题/歌手/专辑/音轨/年份/封面/歌词标签。

    基础标签写入失败不影响音频文件本身（返回 False）；封面/歌词为尽力嵌入，
    失败也不回滚已写好的基础标签。下载时同时把原歌词保存到资料库元数据。
    """
    try:
        import mutagen

        audio = mutagen.File(str(path), easy=True)
        if audio is None:
            return False
        if audio.tags is None:
            audio.add_tags()
        easy_values = [
            ("title", title), ("artist", artist), ("album", album),
            ("albumartist", album_artist), ("date", year),
        ]
        for key, value in easy_values:
            value = str(value or "").strip()
            if value:
                audio[key] = [value]
        if track_no:
            audio["tracknumber"] = [str(int(track_no))]
        if disc_no:
            audio["discnumber"] = [str(int(disc_no))]
        audio.save()
    except Exception:
        return False
    if not cover_bytes and not lyrics and not lyrics_translation:
        return True
    # 封面/歌词嵌入是辅助增强，任何格式不支持或字段异常都不应让下载失败。
    try:
        import mutagen
        from mutagen.id3 import APIC, ID3, TXXX, USLT
        from mutagen.flac import FLAC, Picture
        from mutagen.mp4 import MP4, MP4Cover, MP4FreeForm

        mime = "image/png" if cover_bytes.startswith(b"\x89PNG") else "image/jpeg"
        audio = mutagen.File(str(path))
        if audio is None:
            return True
        if isinstance(audio, FLAC):
            if cover_bytes:
                pic = Picture()
                pic.type = 3
                pic.mime = mime
                pic.desc = "Cover"
                pic.data = bytes(cover_bytes)
                audio.clear_pictures()
                audio.add_picture(pic)
            if lyrics:
                audio["lyrics"] = [lyrics]
            if lyrics_translation:
                audio["lyrics_translation"] = [lyrics_translation]
            audio.save()
        elif isinstance(audio, MP4):
            if cover_bytes:
                fmt = MP4Cover.FORMAT_PNG if mime == "image/png" else MP4Cover.FORMAT_JPEG
                audio["covr"] = [MP4Cover(bytes(cover_bytes), imageformat=fmt)]
            if lyrics:
                audio["\xa9lyr"] = [lyrics]
            if lyrics_translation:
                audio["----:com.apple.iTunes:LYRICS_TRANSLATION"] = [
                    MP4FreeForm(lyrics_translation.encode("utf-8"))
                ]
            audio.save()
        elif isinstance(audio, ID3) or hasattr(audio, "tags") and isinstance(audio.tags, ID3):
            tags = audio.tags
            if tags is None:
                audio.add_tags()
                tags = audio.tags
            tags.delall("APIC")
            if cover_bytes:
                tags.add(APIC(encoding=3, mime=mime, type=3, desc="Cover", data=bytes(cover_bytes)))
            tags.setall("USLT", [USLT(encoding=3, lang="und", desc="", text=lyrics)] if lyrics else [])
            tags.setall(
                "TXXX:LYRICS_TRANSLATION",
                [TXXX(encoding=3, desc="LYRICS_TRANSLATION", text=lyrics_translation)] if lyrics_translation else [],
            )
            audio.save()
        else:
            # Ogg Vorbis / Opus 等 VorbisComment 容器：歌词为文本字段，封面为 base64 图片块。
            if lyrics:
                audio["lyrics"] = [lyrics]
            if lyrics_translation:
                audio["lyrics_translation"] = [lyrics_translation]
            if cover_bytes:
                pic = Picture()
                pic.type = 3
                pic.mime = mime
                pic.desc = "Cover"
                pic.data = bytes(cover_bytes)
                audio["metadata_block_picture"] = [base64.b64encode(pic.write()).decode("ascii")]
            audio.save()
    except Exception:
        pass
    return True


def _is_public_cover_url(url: str) -> bool:
    """只允许 http(s) 的公网地址；每跳重定向都会再校验，阻断对 localhost/内网的探测。"""
    try:
        parsed = urllib.parse.urlparse(str(url or "").strip())
        host = (parsed.hostname or "").lower()
    except Exception:
        return False
    if parsed.scheme not in ("http", "https") or not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return False
    try:
        import ipaddress

        return bool(ipaddress.ip_address(host.strip("[]")).is_global)
    except ValueError:
        return True  # 域名放行；每一跳重定向仍会再校验


class _PublicCoverRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _is_public_cover_url(newurl):
            raise urllib.error.HTTPError(newurl, code, "redirect to disallowed host", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch_cover_bytes(url: str, *, timeout: float = 12.0) -> bytes:
    """下载并标准化专辑封面（转 JPEG，限制体积）；只接受 http(s) 图片。"""
    link = str(url or "").strip()
    if not _is_public_cover_url(link):
        raise DownloadError("专辑封面地址无效")
    req = urllib.request.Request(
        link, headers={"User-Agent": _DEFAULT_UA, "Referer": "https://music.163.com/"}, method="GET",
    )
    try:
        opener = urllib.request.build_opener(_PublicCoverRedirectHandler())
        with opener.open(req, timeout=timeout) as resp:
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            if ctype and not ctype.startswith("image/"):
                raise DownloadError(f"封面返回了非图片类型：{ctype}")
            raw = resp.read(6 * 1024 * 1024 + 1)
    except DownloadError:
        raise
    except (urllib.error.HTTPError, urllib.error.URLError, OSError, TimeoutError) as exc:
        raise DownloadError(f"下载专辑封面失败：{exc}") from exc
    if not raw or len(raw) > 6 * 1024 * 1024:
        raise DownloadError("专辑封面为空或超过 6MB")
    try:
        from PIL import Image

        with Image.open(io.BytesIO(raw)) as im:
            im.load()
            converted = im.convert("RGB")
            out = io.BytesIO()
            converted.save(out, format="JPEG", quality=90)
            return out.getvalue()
    except Exception as exc:
        raise DownloadError(f"专辑封面不是有效图片：{exc}") from exc


def download_stream_to_file(
    stream: NeteaseStream,
    track: NeteaseTrack,
    dest_dir: str | Path,
    *,
    progress: ProgressFn | None = None,
    timeout: float = 30.0,
    opener=None,
    cancel_event=None,
    on_response=None,
) -> Path:
    """流式下载到 ``dest_dir`` 的 ``.part``，校验后替换为最终音频文件。

    ``cancel_event`` 供后台线程取消；``on_response`` 把响应对象交给调用方，
    后者可在取消时 close 掉阻塞中的 socket 读取。
    """
    def _cancelled() -> bool:
        return cancel_event is not None and cancel_event.is_set()

    if _cancelled():
        raise DownloadError("下载已取消")
    fmt = str(stream.fmt or "").lower().strip()
    if fmt not in {"mp3", "flac", "m4a", "aac", "ogg"}:
        raise DownloadError(f"不支持的音频格式：{fmt or '未知'}")
    targets = Path(dest_dir)
    targets.mkdir(parents=True, exist_ok=True)
    base = sanitize_filename(f"{track.artist} - {track.title}" if track.artist else track.title)
    final = targets / f"{base}.{fmt}"
    part = targets / f"{base}.{fmt}.part"
    headers = {"User-Agent": _DEFAULT_UA, "Referer": "https://music.163.com/"}
    req = urllib.request.Request(stream.url, headers=headers, method="GET")
    open_fn = opener or urllib.request.urlopen
    try:
        try:
            resp = open_fn(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            raise DownloadError(f"音频下载 HTTP 失败 ({exc.code})") from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise DownloadError(f"音频下载网络失败：{exc}") from exc
        with resp:
            if on_response is not None:
                on_response(resp)
            if _cancelled():
                raise DownloadError("下载已取消")
            ctype = str(resp.headers.get("Content-Type") or "").lower()
            if (
                ctype.startswith("text/")
                or "json" in ctype
                or "xml" in ctype
                or "html" in ctype
            ):
                raise DownloadError(f"音频下载返回了错误内容类型：{ctype}")
            try:
                total = int(resp.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                total = 0
            if total <= 0 and stream.size > 0:
                total = int(stream.size)
            if total > MAX_AUDIO_DOWNLOAD_BYTES:
                raise DownloadError(
                    f"音频文件声称大小超过上限（{total} > {MAX_AUDIO_DOWNLOAD_BYTES} 字节）"
                )
            done = 0
            first = b""
            try:
                with open(part, "wb") as fh:
                    while True:
                        if _cancelled():
                            raise DownloadError("下载已取消")
                        block = resp.read(_CHUNK)
                        if not block:
                            break
                        if not first:
                            first = block[:64]
                            if not audio_looks_valid(first):
                                raise DownloadError("音频下载返回了 HTML/JSON 错误内容")
                        fh.write(block)
                        done += len(block)
                        if done > MAX_AUDIO_DOWNLOAD_BYTES:
                            raise DownloadError(
                                f"音频下载超过大小上限（{MAX_AUDIO_DOWNLOAD_BYTES} 字节），已中止"
                            )
                        if total > 0 and done > total:
                            raise DownloadError(
                                f"音频下载超过声称大小（{done} > {total} 字节），已中止"
                            )
                        if progress is not None:
                            progress(done, total)
            except DownloadError:
                raise
            except (OSError, urllib.error.URLError, TimeoutError) as exc:
                raise DownloadError(f"音频下载中断：{exc}") from exc
            if _cancelled():
                raise DownloadError("下载已取消")
            if done <= 0:
                raise DownloadError("音频下载为空文件")
            if total > 0 and done != total:
                raise DownloadError(f"音频下载不完整（{done}/{total} 字节）")
            if not audio_looks_valid(first):
                raise DownloadError("音频文件头无效")
            if not audio_is_parseable(part):
                raise DownloadError("下载内容无法被识别为有效音频")
        try:
            if final.exists():
                final.unlink()
            part.replace(final)
        except OSError as exc:
            raise DownloadError(f"保存音频文件失败：{exc}") from exc
        return final
    finally:
        if part.exists():
            try:
                part.unlink()
            except OSError:
                pass


def _collect_track_metadata(client, track: NeteaseTrack, out: dict) -> tuple[dict, bytes, str, str]:
    """取歌词、专辑信息与封面；单个辅助接口失败不阻塞音频下载。"""
    lyric = NeteaseLyric()
    if hasattr(client, "fetch_lyric"):
        try:
            lyric = client.fetch_lyric(track.id)
        except NeteaseError:
            pass
        except Exception:
            pass
    album_info: dict = {
        "id": str(track.album_id or ""), "name": str(track.album or ""),
        "pic_url": str(track.cover_url or ""), "publish_time": int(track.publish_time or 0),
        "company": "", "description": "",
    }
    if track.album_id and hasattr(client, "fetch_album_detail"):
        try:
            detail = client.fetch_album_detail(track.album_id)
            if isinstance(detail, dict):
                for key, value in detail.items():
                    if value not in (None, "", 0) or key not in album_info:
                        album_info[key] = value
                if not album_info.get("name"):
                    album_info["name"] = str(track.album or "")
                if not album_info.get("pic_url"):
                    album_info["pic_url"] = str(track.cover_url or "")
        except NeteaseError:
            pass
        except Exception:
            pass
    cover_url = str(track.cover_url or album_info.get("pic_url") or "")
    cover_bytes = b""
    if cover_url:
        try:
            if hasattr(client, "fetch_cover_bytes"):
                cover_bytes = bytes(client.fetch_cover_bytes(cover_url) or b"")
            else:
                cover_bytes = fetch_cover_bytes(cover_url)
        except Exception:
            cover_bytes = b""
    year = str(track.year or (time.strftime("%Y", time.localtime(int(album_info.get("publish_time") or 0) / 1000)) if int(album_info.get("publish_time") or 0) > 0 else ""))
    out.update({
        "source": str(getattr(track, "platform", "netease") or "netease"),
        "source_id": str(track.id), "album_id": str(track.album_id or album_info.get("id") or ""),
        "album": str(track.album or album_info.get("name") or ""),
        "artist": str(track.artist or ""), "track_no": track.track_no, "disc_no": track.disc_no,
        "year": year, "publish_time": int(track.publish_time or album_info.get("publish_time") or 0),
        "cover_url": cover_url, "cover_embedded": bool(cover_bytes),
        "lyrics": str(lyric.lrc or ""), "lyrics_translation": str(lyric.translation or ""),
        "lyrics_romalrc": str(lyric.romalrc or ""), "lyrics_instrumental": bool(lyric.instrumental),
        "album_info": album_info,
    })
    return album_info, cover_bytes, year, str(lyric.lrc or "")


def download_track(
    client, track: NeteaseTrack, dest_dir: str | Path, *, progress: ProgressFn | None = None,
    meta_out: dict | None = None, cancel_event=None, on_response=None,
) -> tuple[Path, NeteaseStream]:
    """取最高可用音质 → 下载 → 打包专辑信息/封面/歌词 → 写标签；返回 (最终文件, 实际音源信息)。"""
    levels = [q.get("level") for q in (track.qualities or []) if q.get("level") in LEVEL_INFO]
    media_mid = str(getattr(track, "media_mid", "") or "")
    if media_mid:
        stream = client.resolve_best_stream(track.id, levels=levels or None, media_mid=media_mid)
    else:
        stream = client.resolve_best_stream(track.id, levels=levels or None)
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadError("下载已取消")
    path = download_stream_to_file(
        stream, track, dest_dir, progress=progress,
        cancel_event=cancel_event, on_response=on_response,
    )
    if cancel_event is not None and cancel_event.is_set():
        raise DownloadError("下载已取消")
    bundle: dict = {}
    album_info, cover_bytes, year, lyrics = _collect_track_metadata(client, track, bundle)
    write_audio_tags(
        path, title=track.title, artist=track.artist, album=track.album or str(album_info.get("name") or ""),
        album_artist=track.artist if "/" not in str(track.artist or "") else "",
        track_no=track.track_no, disc_no=track.disc_no, year=year,
        cover_bytes=cover_bytes, lyrics=lyrics, lyrics_translation=str(bundle.get("lyrics_translation") or ""),
    )
    if meta_out is not None:
        meta_out.update(bundle)
    return path, stream


def remove_staging_file(path: str | Path) -> None:
    try:
        Path(path).unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass
