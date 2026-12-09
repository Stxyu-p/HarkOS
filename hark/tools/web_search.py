"""Web search / ask_web internals for hark tools.

Extracted mechanically from ``hark_tools.py`` (ask_web cluster,
lines 1211-1342 at rev e1627c8) — pure code motion, with the deliberate
seam change required for the facade contract: ``_core`` and the
progress/fetch/search providers are passed in by ``hark_tools``
wrappers at call time (``core_resolver``, ``emit_progress_fn``,
``validate_http_url_fn``, ``fetch_url_text_fn``, ``search_snippets_fn``),
so tests patching ``hark_tools`` still reach the real consumers.
``_emit_progress`` itself stays in ``hark_tools`` because the v3 tool
families also emit through it.
"""

from __future__ import annotations

import html as _html
import re
import sys
import urllib.parse
import urllib.request
from typing import Any, Optional


def _core_from_resolver(core_resolver=None):
    """Resolve the live hark_core module without importing hark_tools."""
    if core_resolver is not None:
        return core_resolver()
    return sys.modules.get("hark_core")


def _emit_progress_default(core_resolver, kind: str, step: str, detail: str = "", pct: Optional[float] = None,
                           status: str = "working", meta: Optional[dict[str, Any]] = None) -> None:
    core = _core_from_resolver(core_resolver)
    bus = getattr(core, "PROGRESS_BUS", None) if core is not None else None
    if bus is not None:
        try:
            bus.emit(kind, step, detail, pct=pct, status=status, meta=meta)
        except Exception:
            pass


def _validate_http_url_fallback(raw: str) -> str:
    from hark.tools.bsk_driver import normalize_http_url
    clean, err = normalize_http_url(raw)
    if err or not clean:
        raise ValueError(f"Only http:// and https:// web URLs are allowed ({err or 'invalid url'}).")
    return clean


def _fetch_url_text_fallback(url: str) -> tuple[str, str]:
    from hark.tools.reader import _fetch_url_text
    return _fetch_url_text(url)


def _reader_max_bytes(reader_max_bytes: Optional[int] = None) -> int:
    if reader_max_bytes:
        return reader_max_bytes
    from hark.tools.reader import _READER_MAX_BYTES
    return _READER_MAX_BYTES


def ask_web(args: dict[str, Any], _context: Optional[dict[str, Any]] = None, core_resolver=None, emit_progress_fn=None, validate_http_url_fn=None, fetch_url_text_fn=None, search_snippets_fn=None) -> dict[str, Any]:
    """Universal web Q&A: search the web via Gemini Grounding OR read and answer about a specific URL."""
    query = str(args.get("query") or "").strip()[:500]
    raw_url = str(args.get("url") or "").strip()
    if not query and not raw_url:
        return {"error": "query or url is required"}
    emit_progress = emit_progress_fn if callable(emit_progress_fn) else lambda *a, **k: _emit_progress_default(core_resolver, *a, **k)
    validate_http_url = validate_http_url_fn if callable(validate_http_url_fn) else _validate_http_url_fallback
    fetch_url_text = fetch_url_text_fn if callable(fetch_url_text_fn) else _fetch_url_text_fallback
    search_snippets = search_snippets_fn if callable(search_snippets_fn) else _search_snippets
    core = _core_from_resolver(core_resolver)
    pool_mod = core._pool()
    fallback_key, _ = core.resolve_api_key()
    system = (
        "Answer accurately in 2-4 concise spoken sentences in the same language as the user. "
        "No markdown, no bullet symbols, no raw URLs."
    )

    if raw_url:
        emit_progress("web", "🔍 กำลังค้นหา...", raw_url, pct=20)
        try:
            url = validate_http_url(raw_url)
            title, page_text = fetch_url_text(url)
        except Exception as exc:
            emit_progress("web", "❌ ดึงหน้าเว็บไม่สำเร็จ", str(exc)[:120], pct=100, status="error")
            return {"error": f"Could not fetch URL: {exc}"}
        emit_progress("web", "📄 กำลังสรุป...", title or url, pct=65)
        prompt = f"Page title: {title}\nQuestion: {query or 'Summarise the main points of this page.'}\n\nContent:\n{page_text[:10000]}"
        try:
            out = pool_mod.generate_text(
                prompt,
                models=pool_mod.FAST_TEXT_LADDER,
                google_search=False,
                system=system,
                max_tokens=360,
                timeout=15,
                fallback_key=fallback_key or "",
            )
        except Exception as exc:
            emit_progress("web", "❌ สรุปหน้าเว็บไม่สำเร็จ", str(exc)[:120], pct=100, status="error")
            return {"error": f"Page summary failed: {exc}"}
        if not out.get("text"):
            return {"error": "No answer came back from page summary."}
        emit_progress("web", "✅ ได้ข้อมูลแล้ว", title or url, pct=100, status="done")
        return {"answer": out["text"], "sources": [title or url], "model": out.get("model") or ""}

    emit_progress("web", "🔍 กำลังค้นหา...", query, pct=20)
    grounded = None
    grounded_error = ""
    pool_inst = getattr(pool_mod, "POOL", None)
    grounding_cooling = bool(
        pool_inst is not None and callable(getattr(pool_inst, "is_grounding_cooling", None))
        and pool_inst.is_grounding_cooling()
    )
    if not grounding_cooling:
        try:
            grounded = pool_mod.generate_text(
                query,
                models=pool_mod.SEARCH_LADDER,
                google_search=True,
                system=system,
                max_tokens=320,
                timeout=15,
                fallback_key=fallback_key or "",
            )
        except Exception as exc:
            grounded_error = str(exc)
    else:
        grounded_error = "Search grounding cooling down"
    if grounded and grounded.get("text"):
        emit_progress("web", "📄 กำลังสรุป...", query, pct=75)
        emit_progress("web", "✅ ได้ข้อมูลแล้ว", query, pct=100, status="done")
        return {
            "answer": grounded["text"],
            "sources": grounded.get("sources") or [],
            "model": grounded.get("model") or "",
        }

    # Grounding is unavailable or cooling down, so search snippets directly and summarise.
    try:
        hits = search_snippets(query)
    except Exception as exc:
        emit_progress("web", "❌ ค้นหาไม่สำเร็จ", str(exc)[:120], pct=100, status="error")
        details = [f"search fallback: {str(exc)[:240]}"]
        if grounded_error:
            details.append(f"grounding: {grounded_error[:240]}")
        return {"error": "Web lookup failed (" + "; ".join(details) + ")."}
    if not hits:
        emit_progress("web", "❌ ไม่พบข้อมูล", query, pct=100, status="error")
        return {"error": f"Web lookup failed: {grounded_error or 'no results'}"}
    emit_progress("web", "📄 กำลังสรุป...", f"{len(hits)} แหล่งข้อมูล", pct=65)
    listing = "\n".join(f"- {h['title']}: {h['snippet']} ({h['url']})" for h in hits)
    try:
        out = pool_mod.generate_text(
            f"Search results:\n{listing}\n\nQuestion: {query}",
            models=pool_mod.FAST_TEXT_LADDER,
            google_search=False,
            system=system,
            max_tokens=320,
            timeout=20,
            fallback_key=fallback_key or "",
        )
    except Exception as exc:
        emit_progress("web", "❌ สรุปข้อมูลไม่สำเร็จ", str(exc)[:120], pct=100, status="error")
        return {"error": f"Web lookup failed: {exc}"}
    if not out.get("text"):
        return {"error": "No answer came back from web lookup."}
    emit_progress("web", "✅ ได้ข้อมูลแล้ว", query, pct=100, status="done")
    return {"answer": out["text"], "sources": [h["url"] for h in hits[:3]],
            "model": out.get("model") or "", "via": "search"}



def _search_snippets(query: str, limit: int = 6, reader_max_bytes: Optional[int] = None) -> list[dict[str, str]]:
    """DuckDuckGo lite results as title/url/snippet, for when Gemini grounding is unavailable."""
    q = urllib.parse.quote(str(query or "")[:300])
    req = urllib.request.Request(f"https://lite.duckduckgo.com/lite/?q={q}",
                                 headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        body = resp.read(_reader_max_bytes(reader_max_bytes)).decode("utf-8", "replace")
    links = re.findall(r"<a[^>]*href=\"([^\"]+)\"[^>]*class='result-link'[^>]*>(.*?)</a>", body, re.S)
    snips = re.findall(r"class='result-snippet'[^>]*>(.*?)</td>", body, re.S)
    hits: list[dict[str, str]] = []
    for (href, title), snippet in zip(links, snips):
        redirect = re.search(r"uddg=([^&]+)", href)
        hits.append({
            "title": _plain(title),
            "url": urllib.parse.unquote(redirect.group(1)) if redirect else href,
            "snippet": _plain(snippet)[:400],
        })
        if len(hits) >= limit:
            break
    return [h for h in hits if h["snippet"]]


def _plain(fragment: str) -> str:
    return _html.unescape(re.sub(r"<[^>]+>", " ", fragment or "")).strip()
