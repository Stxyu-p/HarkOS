"""Reader + web-fetch internals for hark tools.

Extracted mechanically from ``hark_tools.py`` (reader/fetch cluster,
lines 543-879 at rev b9160da) — pure code motion, no logic change.
The public facade stays in ``hark_tools`` (``read_aloud``, ``ask_web``,
``_register_builtin_desktop_tools``); this module owns the pure fetch /
parse / bookmark layer. ``_core`` is passed in as ``core_resolver`` so
callers resolve the live core module at call time (the previous
module-global ``_core()`` lookup moved with the code).

Note: ``_READER_STATE`` / ``_READER_LOCK`` here are the single shared
instance also re-exported by ``hark_tools`` — ``read_aloud`` mutates
``hark_tools._READER_STATE``, which is this same dict object.
"""

from __future__ import annotations

import html as _html
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Optional

from hark.tools.bsk_driver import normalize_http_url


def _normalize_http_url(raw: str) -> str:
    clean, err = normalize_http_url(raw)
    if err or not clean:
        raise ValueError(f"Only http:// and https:// web URLs are allowed ({err or 'invalid url'}).")
    return clean



# ── Story / Document Aloud Reader (chunked + bookmarked per profile) ────────────────────────────

_READER_LOCK = threading.Lock()


_READER_STATE: dict[str, dict[str, Any]] = {}


_READER_MAX_BYTES = 1_500_000  # 1.5 MB text/HTML cap per story/chapter


_READER_DEFAULT_CHARS = 1200




class _TextExtractor(HTMLParser):
    """Strip scripts, styles, and HTML tags into clean speech-ready paragraphs."""

    def __init__(self) -> None:
        super().__init__()
        self._skip = 0
        self._parts: list[str] = []
        self._in_title = False
        self.title = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript", "svg", "nav", "footer"):
            self._skip += 1
        elif t == "title":
            self._in_title = True
        elif t in ("p", "div", "br", "li", "h1", "h2", "h3", "h4", "blockquote"):
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower()
        if t in ("script", "style", "noscript", "svg", "nav", "footer") and self._skip > 0:
            self._skip -= 1
        elif t == "title":
            self._in_title = False
        elif t in ("p", "div", "li", "h1", "h2", "h3", "h4", "blockquote"):
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._in_title and not self.title:
            self.title = re.sub(r"\s+", " ", data).strip()[:120]
        if self._skip == 0:
            self._parts.append(data)

    def text(self) -> str:
        raw = _html.unescape("".join(self._parts))
        lines = [re.sub(r"[ \t]+", " ", ln).strip() for ln in raw.splitlines()]
        return "\n".join(ln for ln in lines if ln)




def _strip_html(raw: str) -> tuple[str, str]:
    parser = _TextExtractor()
    parser.feed(raw)
    parser.close()
    return parser.title, parser.text()




def _split_chunks(text: str, chunk_chars: int) -> list[str]:
    """Split text into natural paragraph/sentence chunks of roughly chunk_chars."""
    text = text.strip()
    if not text:
        return []
    chunks: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        end = min(n, pos + chunk_chars)
        if end < n:
            # Prefer paragraph break, then sentence/space break.
            window = text[pos:end]
            cut = window.rfind("\n")
            if cut < chunk_chars // 3:
                for sep in (". ", "! ", "? ", "ฯ ", " "):
                    idx = window.rfind(sep)
                    if idx >= chunk_chars // 2:
                        cut = idx + len(sep)
                        break
            if cut > 0:
                end = pos + cut
        piece = text[pos:end].strip()
        if piece:
            chunks.append(piece)
        pos = end if end > pos else pos + chunk_chars
    return chunks




def _resolve_public_fetch_target(raw: str) -> tuple[str, str, int, str]:
    """Validate and resolve a public target once; the returned IP is used for the socket."""
    url = _normalize_http_url(raw)
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").rstrip(".").lower()
    if not host or parsed.username is not None or parsed.password is not None:
        raise ValueError("Web fetch requires a public http(s) URL without embedded credentials.")
    try:
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
    except ValueError as exc:
        raise ValueError("Web fetch URL has an invalid port.") from exc
    if port not in (80, 443):
        raise ValueError("Web fetch only allows standard HTTP/HTTPS ports (80 and 443).")
    if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".lan", ".home")):
        raise ValueError("Web fetch cannot access local or private network hosts.")
    try:
        addresses = [ipaddress.ip_address(host)]
    except ValueError:
        try:
            resolved = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ValueError(f"Web fetch could not resolve the public host: {host}") from exc
        addresses = list(dict.fromkeys(
            ipaddress.ip_address(item[4][0].split("%", 1)[0]) for item in resolved
        ))
    if not addresses or any(not address.is_global for address in addresses):
        raise ValueError("Web fetch cannot access local or private network addresses.")
    # Pin the validated address. The HTTP Host header and TLS SNI still use the hostname.
    return url, host, port, addresses[0].compressed




def _validate_public_fetch_url(raw: str) -> str:
    return _resolve_public_fetch_target(raw)[0]




class _PinnedHTTPConnection(http.client.HTTPConnection):
    def __init__(self, host, *args, pinned_ip: str, **kwargs):
        self._pinned_ip = pinned_ip
        super().__init__(host, *args, **kwargs)

    def connect(self):
        self.sock = socket.create_connection((self._pinned_ip, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self._tunnel()




class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, *args, pinned_ip: str, **kwargs):
        self._pinned_ip = pinned_ip
        super().__init__(host, *args, **kwargs)

    def connect(self):
        sock = socket.create_connection((self._pinned_ip, self.port), self.timeout, self.source_address)
        if self._tunnel_host:
            self.sock = sock
            self._tunnel()
            sock = self.sock
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)




class _PinnedHTTPHandler(urllib.request.HTTPHandler):
    handler_order = 490

    def __init__(self, pins):
        super().__init__()
        self._pins = pins

    def http_open(self, req):
        def connection(host, **kwargs):
            parsed = urllib.parse.urlsplit("//" + host)
            key = ((parsed.hostname or "").lower(), parsed.port or 80)
            return _PinnedHTTPConnection(host, pinned_ip=self._pins[key], **kwargs)
        return self.do_open(connection, req)




class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    handler_order = 490

    def __init__(self, pins):
        super().__init__(context=ssl.create_default_context())
        self._pins = pins

    def https_open(self, req):
        def connection(host, **kwargs):
            parsed = urllib.parse.urlsplit("//" + host)
            key = ((parsed.hostname or "").lower(), parsed.port or 443)
            return _PinnedHTTPSConnection(host, pinned_ip=self._pins[key], **kwargs)
        return self.do_open(connection, req, context=self._context, check_hostname=self._check_hostname)




class _PublicFetchRedirectHandler(urllib.request.HTTPRedirectHandler):
    handler_order = 490

    def __init__(self, pins):
        super().__init__()
        self._pins = pins

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urljoin(req.full_url, newurl)
        _, host, port, pinned_ip = _resolve_public_fetch_target(target)
        self._pins[(host, port)] = pinned_ip
        return super().redirect_request(req, fp, code, msg, headers, target)




def _fetch_url_text(url: str) -> tuple[str, str]:
    safe_url, host, port, pinned_ip = _resolve_public_fetch_target(url)
    pins = {(host, port): pinned_ip}
    req = urllib.request.Request(safe_url, headers={"User-Agent": "hark-reader/1.0"})
    opener = urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        _PublicFetchRedirectHandler(pins),
        _PinnedHTTPHandler(pins),
        _PinnedHTTPSHandler(pins),
    )
    with opener.open(req, timeout=15) as resp:
        ctype = str(resp.headers.get("Content-Type") or "").lower()
        final_url = resp.geturl()
        data = resp.read(_READER_MAX_BYTES + 1)
    if len(data) > _READER_MAX_BYTES:
        data = data[:_READER_MAX_BYTES]
    text = data.decode("utf-8", errors="replace")
    if "html" in ctype or "<html" in text[:400].lower() or "<body" in text[:1000].lower():
        return _strip_html(text)
    return urllib.parse.urlsplit(final_url).path.rsplit("/", 1)[-1] or final_url, text




def _load_story_source(source: str, project_root: Optional[Path], core_resolver=None) -> tuple[str, str]:
    source = source.strip()
    if source.startswith(("http://", "https://")):
        url = _normalize_http_url(source)
        return _fetch_url_text(url)

    # Local text/markdown/html file inside project_root (never hidden or outside root).
    if project_root is None:
        raise ValueError("No project folder is set for local files. Pass an http(s) URL or set project_root.")
    raw = source.replace("\\", "/")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        raise ValueError("Give the file path relative to the project folder, or an http(s) URL.")
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts or ".." in parts:
        raise ValueError("That path is outside the project folder.")
    if any(p.startswith(".") for p in parts):
        raise ValueError("Hidden files and folders are off limits.")
    target = (project_root / "/".join(parts)).resolve()
    if target != project_root and project_root not in target.parents:
        raise ValueError("That path is outside the project folder.")
    if not target.is_file():
        near = (core_resolver() if core_resolver else None)._files()._near_miss(source)
        if near:
            raise ValueError(f"No file at {source}. Closest matches: {near}. Pass one of those as source.")
        if "/" not in raw and "." not in Path(raw).name:
            raise ValueError(f"No file at {source}, and that looks like a title rather than a path. "
                             "Find the file with grep_project first, then pass its path, or pass an http(s) URL.")
        raise ValueError(f"No file at {source}.")
    suf = target.suffix.lower()
    if suf == ".docx":
        from hark.tools.files import _extract_docx_lines

        try:
            lines = _extract_docx_lines(target)
        except Exception as exc:
            raise ValueError(f"Could not read .docx file: {exc}") from exc
        return target.name, "\n".join(lines)
    if suf == ".pdf":
        from hark.tools.files import _extract_pdf_lines

        lines, err = _extract_pdf_lines(target)
        if err or lines is None:
            raise ValueError(err or "Could not extract PDF text.")
        return target.name, "\n".join(lines)
    data = target.read_bytes()[:_READER_MAX_BYTES]
    if b"\x00" in data[:4096]:
        raise ValueError("That is a binary file, not readable text.")
    text = data.decode("utf-8", errors="replace")
    if suf in (".html", ".htm"):
        title, clean = _strip_html(text)
        return title or target.name, clean
    return target.name, text




def _bookmark_file(core_resolver=None) -> Optional[Path]:
    core = (core_resolver() if core_resolver else None)
    if core is None:
        return None
    try:
        return Path(core._home()) / "hark" / "reading.json"
    except Exception:
        return None




def _load_bookmarks(core_resolver=None) -> dict[str, Any]:
    path = _bookmark_file(core_resolver)
    if path is None or not path.is_file():
        return {"last": "", "books": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return {"last": str(data.get("last") or ""), "books": dict(data.get("books") or {})}
    except (OSError, ValueError):
        pass
    return {"last": "", "books": {}}




def _bookmark_match(name: str, core_resolver=None) -> str:
    """Canonical source for a bookmark whose title or source the user just said."""
    want = str(name or "").strip().lower()
    if not want:
        return ""
    for src, info in (_load_bookmarks(core_resolver).get("books") or {}).items():
        title = str((info or {}).get("title") or "").strip().lower()
        if want in (str(src).strip().lower(), title):
            return str(src)
    return ""




def _save_bookmark(source: str, title: str, index: int, total: int, chars: int, core_resolver=None) -> None:
    path = _bookmark_file(core_resolver)
    if path is None:
        return
    try:
        data = _load_bookmarks(core_resolver)
        data["last"] = source
        data["books"][source] = {
            "title": title, "index": index, "total": total, "chars": chars, "updated": int(time.time())
        }
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass




def _list_readable_files(project_root: Optional[Path]) -> list[str]:
    if project_root is None or not project_root.is_dir():
        return []
    exts = {".txt", ".md", ".html", ".htm", ".pdf", ".docx"}
    skip = {".git", "node_modules", "__pycache__", ".venv", "venv", "dist", "build"}
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(project_root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d not in skip)
        base = Path(dirpath)
        for fn in sorted(filenames):
            if fn.startswith(".") or Path(fn).suffix.lower() not in exts:
                continue
            try:
                rel = str((base / fn).relative_to(project_root)).replace("\\", "/")
            except ValueError:
                continue
            found.append(rel)
            if len(found) >= 30:
                return found
    return found




def _summarise_for_reading(text: str, title: str, core_resolver=None) -> Optional[str]:
    """Condense long articles/docs for spoken reading via workhorse pool (best-effort)."""
    core = (core_resolver() if core_resolver else None)
    if core is None:
        return None
    try:
        pool_mod = core._pool()
        fallback_key, _ = core.resolve_api_key()
        out = pool_mod.generate_text(
            f"Summarise '{title}' for spoken audio in clear, natural paragraphs (same language as the text, no markdown):\n\n{text[:12000]}",
            models=pool_mod.FAST_TEXT_LADDER,
            max_tokens=500,
            timeout=12,
            fallback_key=fallback_key or "",
        )
        return str(out.get("text") or "").strip() or None
    except Exception:
        return None
