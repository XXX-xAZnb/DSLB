"""局域网移动设备互传（本地 HTTP 会话）。

手机扫码打开本机临时页面：导入模式把文件上传到临时目录，导出模式下载所选文件。
每个会话带随机令牌，只监听本次会话的临时端口，关闭即停止。
"""
from __future__ import annotations

import html
import json
import os
import secrets
import shutil
import socket
import tempfile
import threading
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

MAX_UPLOAD_BYTES = 8 * 1024**3
MAX_SESSION_UPLOAD_BYTES = 32 * 1024**3
UPLOAD_DISK_MARGIN_BYTES = 256 * 1024 * 1024
_CHUNK = 1024 * 1024


def get_lan_ip() -> str:
    """取本机在局域网中的 IPv4 地址；没有可用地址时回退 127.0.0.1。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.255.255.255", 1))
            ip = str(sock.getsockname()[0] or "")
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    return "127.0.0.1"


def safe_filename(name: str) -> str:
    """只保留文件名本身，去掉路径分隔符、控制字符与 Windows 非法字符。"""
    raw = str(name or "").replace("\\", "/").rsplit("/", 1)[-1].strip()
    raw = "".join(ch for ch in raw if ch >= " " and ch not in '<>:"|?*')
    raw = raw.strip(". ")
    return (raw or "file")[:180]


def _unique_name(name: str, used: set[str]) -> str:
    stem, suffix = os.path.splitext(name)
    candidate = name
    index = 1
    while candidate.lower() in used:
        candidate = f"{stem} ({index}){suffix}"
        index += 1
    used.add(candidate.lower())
    return candidate


def _page(title: str, body: str, script: str = "") -> str:
    return (
        "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        "<meta name=\"viewport\" content=\"width=device-width,initial-scale=1\">"
        f"<title>{html.escape(title)}</title><style>"
        "body{font-family:-apple-system,'Segoe UI','Microsoft YaHei',sans-serif;"
        "margin:0;padding:28px 20px;background:#f5f7fa;color:#111;}"
        "main{max-width:560px;margin:0 auto;}"
        "h1{font-size:22px;font-weight:700;margin:0 0 8px;}"
        "p{font-size:14px;line-height:1.5;color:#555;margin:8px 0;}"
        "button,a.button,label.button{display:inline-block;border:0;border-radius:10px;padding:12px 18px;"
        "font-size:15px;font-weight:600;background:#0071e3;color:#fff;cursor:pointer;"
        "text-decoration:none;margin:8px 6px 8px 0;}"
        "button:disabled{opacity:.4;cursor:default;}"
        ".hint{font-size:12px;color:#888;}"
        ".wx{background:#fff3cd;color:#7a5b00;border-radius:10px;padding:12px 14px;"
        "font-size:13px;line-height:1.5;margin:10px 0;}"
        "ul{list-style:none;padding:0;margin:14px 0;}"
        "li{background:#fff;border-radius:10px;padding:12px 14px;margin:8px 0;"
        "display:flex;justify-content:space-between;gap:12px;align-items:center;"
        "font-size:14px;word-break:break-all;}"
        "li span.size{color:#777;flex:none;}"
        "</style></head><body><main>"
        f"{body}"
        f"</main>{script}</body></html>"
    )


def _import_page_html() -> str:
    body = (
        "<h1>导入到电脑</h1>"
        "<p>选择手机里的照片、视频或文档，上传到电脑的 DSLB。</p>"
        "<div id=\"wx\" class=\"wx\"></div>"
        "<p><label class=\"button\" for=\"f\">选择文档 / 任意文件</label>"
        "<input id=\"f\" type=\"file\" multiple accept=\"*/*\" style=\"display:none\"></p>"
        "<p><label class=\"button\" for=\"m\">选择照片 / 视频</label>"
        "<input id=\"m\" type=\"file\" multiple accept=\"image/*,video/*\" style=\"display:none\"></p>"
        "<p class=\"hint\">支持 PDF、Word、Excel、PPT、TXT、EPUB、压缩包等任意文件；"
        "其他类型会按「资料」收纳。</p>"
        "<button id=\"go\" disabled>上传到电脑</button>"
        "<ul id=\"list\"></ul>"
        "<p id=\"status\"></p>"
    )
    script = """<script>
const inputs=[document.getElementById('f'),document.getElementById('m')];
const go=document.getElementById('go'),list=document.getElementById('list'),status=document.getElementById('status');
let picked=[];
function showPicked(){
  list.textContent='';
  picked.forEach(x=>{const li=document.createElement('li');li.textContent=x.name;list.appendChild(li);});
  go.disabled=!picked.length;
}
inputs.forEach(input=>{
  input.onchange=()=>{
    inputs.forEach(x=>{if(x!==input)x.value='';});
    picked=[...input.files];
    status.textContent='';
    showPicked();
  };
});
if(/MicroMessenger/i.test(navigator.userAgent)){
  document.getElementById('wx').textContent='你正在微信内打开：微信可能只允许选择照片或视频。请点右上角 ··· 选择「在浏览器打开」；微信收到的文档可先在聊天里保存到手机/文件，再用系统浏览器打开本页上传。';
}
go.onclick=async()=>{
  go.disabled=true;const files=picked.slice();let ok=0;
  for(let i=0;i<files.length;i++){
    status.textContent='正在上传 '+(i+1)+' / '+files.length+'：'+files[i].name;
    try{
      const r=await fetch('upload?name='+encodeURIComponent(files[i].name),{method:'POST',body:files[i]});
      if(!r.ok)throw new Error(r.status);
      ok++;
    }catch(e){status.textContent='上传失败：'+files[i].name+'，请重试';showPicked();return;}
  }
  status.textContent='已上传 '+ok+' 个文件，可以回到电脑上继续。';
  picked=[];
  inputs.forEach(x=>{x.value='';});
  list.textContent='';
};
</script>"""
    return _page("导入到电脑", body, script)


def _export_page_html(entries: list[tuple[str, Path]]) -> str:
    rows = []
    for index, (name, path) in enumerate(entries):
        size = 0
        try:
            size = path.stat().st_size
        except OSError:
            pass
        rows.append(
            "<li><span>"
            f"<a href=\"file/{index}\" download=\"{html.escape(name)}\">{html.escape(name)}</a>"
            f"</span><span class=\"size\">{_human_size(size)}</span></li>"
        )
    body = (
        "<h1>从电脑下载</h1>"
        f"<p>共 {len(entries)} 个文件；可逐个下载，或一次打包。</p>"
        + (f"<a class=\"button\" href=\"zip\">打包下载（ZIP）</a>" if len(entries) > 1 else "")
        + (f"<ul>{''.join(rows)}</ul>" if rows else "<p>电脑上没有可导出的文件。</p>")
    )
    return _page("从电脑下载", body)


def _human_size(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


class TransferSession:
    """一次导入或导出会话；start() 返回供二维码编码的访问地址。"""

    def __init__(
        self,
        mode: str,
        *,
        files: list[Path] | None = None,
        upload_dir: str | Path | None = None,
        upload_parent: str | Path | None = None,
        host: str | None = None,
        port: int = 0,
        token: str | None = None,
        on_upload=None,
        on_visit=None,
        max_total_bytes: int | None = None,
        disk_margin_bytes: int = UPLOAD_DISK_MARGIN_BYTES,
    ):
        if mode not in ("import", "export"):
            raise ValueError(f"unknown transfer mode: {mode!r}")
        self.mode = mode
        self.token = token or secrets.token_urlsafe(18)
        self.host = host or get_lan_ip()
        self._port = int(port)
        self.on_upload = on_upload
        self.on_visit = on_visit
        self.max_total_bytes = int(max_total_bytes) if max_total_bytes is not None else MAX_SESSION_UPLOAD_BYTES
        self.disk_margin_bytes = max(0, int(disk_margin_bytes))
        self._total_uploaded = 0
        # 导出条目：去重后的展示名与文件路径
        self.entries: list[tuple[str, Path]] = []
        used: set[str] = set()
        for item in files or []:
            path = Path(item)
            if not path.is_file():
                continue
            self.entries.append((_unique_name(safe_filename(path.name), used), path))
        self._owns_upload_dir = upload_dir is None
        if upload_parent is not None:
            parent_path = Path(upload_parent)
            parent_path.mkdir(parents=True, exist_ok=True)
            parent = str(parent_path)
        else:
            parent = None
        self.upload_dir = (
            Path(upload_dir) if upload_dir is not None
            else Path(tempfile.mkdtemp(prefix="dslb_device_import_", dir=parent))
        )
        self.upload_dir.mkdir(parents=True, exist_ok=True)
        self.uploaded: list[Path] = []
        self._used_names: set[str] = set()
        self._lock = threading.Lock()
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    # ------------------------------------------------------------------ url
    @property
    def url(self) -> str:
        return f"http://{self.host}:{self._port}/t/{self.token}/"

    @property
    def port(self) -> int:
        return self._port

    # ---------------------------------------------------------------- start/stop
    def start(self) -> str:
        if self._server is not None:
            return self.url
        session = self

        class _Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, fmt, *args):  # noqa: A003 - 保持终端安静
                return

            def _send(self, code: int, body: bytes = b"", ctype: str = "text/html; charset=utf-8", extra: dict | None = None) -> None:
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                for key, value in (extra or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                if body:
                    try:
                        self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError):
                        pass

            def _route(self) -> tuple[str, str] | None:
                parsed = urlparse(self.path)
                prefix = f"/t/{session.token}"
                path = parsed.path
                if path in (prefix, prefix + "/"):
                    return "", parsed.query
                if path.startswith(prefix + "/"):
                    return path[len(prefix) + 1:], parsed.query
                return None

            def _not_found(self) -> None:
                self._send(404, b"not found", "text/plain; charset=utf-8")

            def do_GET(self) -> None:  # noqa: N802
                route = self._route()
                if route is None:
                    self._not_found()
                    return
                sub, _query = route
                if sub == "":
                    if session.on_visit is not None:
                        try:
                            session.on_visit()
                        except Exception:
                            pass
                    if session.mode == "import":
                        self._send(200, _import_page_html().encode("utf-8"))
                    else:
                        self._send(200, _export_page_html(session.entries).encode("utf-8"))
                    return
                if sub == "zip" and session.mode == "export":
                    self._send_zip()
                    return
                if sub.startswith("file/") and session.mode == "export":
                    self._send_file(sub[5:])
                    return
                self._not_found()

            def _send_file(self, raw_index: str) -> None:
                try:
                    index = int(raw_index)
                    name, path = session.entries[index]
                except (ValueError, IndexError):
                    self._not_found()
                    return
                if not path.is_file():
                    self._not_found()
                    return
                try:
                    size = path.stat().st_size
                except OSError:
                    self._not_found()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.send_header(
                    "Content-Disposition",
                    "attachment; filename=\"download\"; filename*=UTF-8''" + quote(name, safe=""),
                )
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                try:
                    with path.open("rb") as handle:
                        shutil.copyfileobj(handle, self.wfile, _CHUNK)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

            def _send_zip(self) -> None:
                total_bytes = 0
                for _name, path in session.entries:
                    try:
                        total_bytes += int(path.stat().st_size)
                    except OSError:
                        pass
                try:
                    free = shutil.disk_usage(session.upload_dir).free
                    if free < total_bytes + 64 * 1024 * 1024:
                        self._send(507, b"insufficient storage", "text/plain; charset=utf-8")
                        return
                except OSError:
                    pass
                # ZIP 临时文件跟会话临时目录放在同一磁盘（导入对话框会选 Vault 盘），
                # 避免导出大库时系统盘被临时整包写满。
                tmp_fd, tmp_name = tempfile.mkstemp(
                    prefix="dslb_device_zip_", suffix=".zip", dir=str(session.upload_dir)
                )
                os.close(tmp_fd)
                tmp_path = Path(tmp_name)
                try:
                    with zipfile.ZipFile(tmp_path, "w", zipfile.ZIP_DEFLATED) as archive:
                        for name, path in session.entries:
                            if path.is_file():
                                archive.write(path, arcname=name)
                    size = tmp_path.stat().st_size
                    self.send_response(200)
                    self.send_header("Content-Type", "application/zip")
                    self.send_header("Content-Length", str(size))
                    self.send_header(
                        "Content-Disposition", "attachment; filename=\"dslb-files.zip\""
                    )
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    try:
                        with tmp_path.open("rb") as handle:
                            shutil.copyfileobj(handle, self.wfile, _CHUNK)
                    except (BrokenPipeError, ConnectionResetError, OSError):
                        pass
                finally:
                    try:
                        tmp_path.unlink()
                    except OSError:
                        pass

            def do_POST(self) -> None:  # noqa: N802
                route = self._route()
                if route is None or session.mode != "import":
                    self._not_found()
                    return
                sub, query = route
                if sub != "upload":
                    self._not_found()
                    return
                raw_length = self.headers.get("Content-Length")
                if raw_length is None:
                    self._send(411, b"length required", "text/plain; charset=utf-8")
                    return
                try:
                    length = int(raw_length)
                except ValueError:
                    length = -1
                if length < 0:
                    self._send(400, b"bad length", "text/plain; charset=utf-8")
                    return
                if length > MAX_UPLOAD_BYTES:
                    self._send(413, b"file too large", "text/plain; charset=utf-8")
                    return
                with session._lock:
                    used = session._total_uploaded
                if used + length > session.max_total_bytes:
                    self._send(413, b"session upload limit exceeded", "text/plain; charset=utf-8")
                    return
                # 接收前先看磁盘余量：手机一次选多段大视频时不能把电脑盘写满。
                try:
                    free = shutil.disk_usage(session.upload_dir).free
                except OSError:
                    free = None
                if free is not None and length + session.disk_margin_bytes > free:
                    self._send(507, b"insufficient storage", "text/plain; charset=utf-8")
                    return
                requested = parse_qs(query).get("name", ["file"])[0]
                try:
                    saved = session._receive_upload(self.rfile, requested, length)
                except Exception:
                    self._send(500, b"upload failed", "text/plain; charset=utf-8")
                    return
                if saved is None:
                    self._send(400, b"upload interrupted", "text/plain; charset=utf-8")
                    return
                payload = json.dumps({"ok": True, "name": saved.name}, ensure_ascii=False).encode("utf-8")
                self._send(200, payload, "application/json; charset=utf-8")

        server = ThreadingHTTPServer(("0.0.0.0", self._port), _Handler)
        server.daemon_threads = True
        self._server = server
        self._port = int(server.server_address[1])
        self._thread = threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.2},
            name="dslb-device-transfer", daemon=True,
        )
        self._thread.start()
        return self.url

    def stop(self) -> None:
        server = self._server
        thread = self._thread
        self._server = None
        self._thread = None
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass
            try:
                server.server_close()
            except Exception:
                pass
        if thread is not None and thread.is_alive():
            thread.join(timeout=2.0)

    def cleanup_upload_dir(self) -> None:
        """只清理本会话自己创建的临时目录（调用方传入的目录由调用方清理）。"""
        if self._owns_upload_dir:
            shutil.rmtree(self.upload_dir, ignore_errors=True)

    def _receive_upload(self, stream, requested_name: str, length: int) -> Path | None:
        name = safe_filename(requested_name)
        with self._lock:
            name = _unique_name(name, self._used_names)
            target = self.upload_dir / name
        remaining = int(length)
        try:
            with target.open("wb") as handle:
                while remaining > 0:
                    chunk = stream.read(min(_CHUNK, remaining))
                    if not chunk:
                        raise OSError("upload interrupted")
                    handle.write(chunk)
                    remaining -= len(chunk)
        except Exception:
            try:
                target.unlink()
            except OSError:
                pass
            return None
        with self._lock:
            self.uploaded.append(target)
            self._total_uploaded += int(length)
        if self.on_upload is not None:
            try:
                self.on_upload(target)
            except Exception:
                pass
        return target
