"""Story / document aloud reader for hark tools.

Extracted mechanically from ``hark_tools.py`` (``read_aloud``, lines 485-670,
at rev 441855a) -- pure code motion, with the deliberate seam change required
for the facade contract: the core resolver, local TTS voice provider, and
the clipboard / story-source / bookmark / summarise helpers are passed in by
``hark_tools`` wrappers at call time (``core_resolver``,
``local_tts_voice_fn``, ``read_clipboard_fn``, ``load_story_source_fn``,
``load_bookmarks_fn``, ``save_bookmark_fn``, ``bookmark_match_fn``,
``list_readable_files_fn``, ``summarise_for_reading_fn``), so tests patching
``hark_tools._core`` / ``_local_tts_voice`` / ``read_clipboard`` /
``_load_story_source`` / ``_load_bookmarks`` / ``_save_bookmark`` /
``_bookmark_match`` / ``_list_readable_files`` / ``_summarise_for_reading``
still reach the real consumers. ``_READER_LOCK`` / ``_READER_STATE`` /
``_READER_DEFAULT_CHARS`` are the shared instances from
``hark.tools.reader`` (the Slice A facade in ``hark_tools`` re-exports the
same objects), so per-profile reading state stays one dict per process.
"""

from __future__ import annotations

import sys
import urllib.error
from pathlib import Path
from typing import Any, Optional

from hark.tools import reader as _reader_mod

_READER_LOCK = _reader_mod._READER_LOCK
_READER_STATE = _reader_mod._READER_STATE
_READER_DEFAULT_CHARS = _reader_mod._READER_DEFAULT_CHARS
_split_chunks = _reader_mod._split_chunks


def _facade_fn(attr: str):
    mod = sys.modules.get("hark_tools")
    return getattr(mod, attr, None) if mod is not None else None


def _core_fallback():
    fn = _facade_fn("_core")
    if callable(fn):
        return fn()
    return sys.modules.get("hark_core")


def _local_tts_voice_fallback() -> str:
    fn = _facade_fn("_local_tts_voice")
    if callable(fn):
        return fn()
    core = _core_fallback()
    if core is None:
        return ""
    voice = str(core.load_settings().get("tts_voice") or "auto").strip()
    return "" if voice in ("", "auto") else voice


def _read_clipboard_fallback(args: dict[str, Any]) -> dict[str, Any]:
    fn = _facade_fn("read_clipboard")
    if callable(fn):
        return fn(args)
    from hark.tools.desktop_local import read_clipboard as _pkg_read_clipboard
    return _pkg_read_clipboard(args, core_resolver=_core_fallback)


def _load_story_source_fallback(source: str, project_root: Optional[Path]) -> tuple[str, str]:
    fn = _facade_fn("_load_story_source")
    if callable(fn):
        return fn(source, project_root)
    return _reader_mod.load_story_source(source, project_root)


def _load_bookmarks_fallback() -> dict[str, Any]:
    fn = _facade_fn("_load_bookmarks")
    if callable(fn):
        return fn()
    return _reader_mod.load_bookmarks()


def _save_bookmark_fallback(source: str, title: str, index: int, total: int, chars: int) -> None:
    fn = _facade_fn("_save_bookmark")
    if callable(fn):
        return fn(source, title, index, total, chars)
    return _reader_mod.save_bookmark(source, title, index, total, chars)


def _bookmark_match_fallback(name: str) -> str:
    fn = _facade_fn("_bookmark_match")
    if callable(fn):
        return fn(name)
    return _reader_mod.bookmark_match(name)


def _list_readable_files_fallback(project_root: Optional[Path]) -> list[str]:
    fn = _facade_fn("_list_readable_files")
    if callable(fn):
        return fn(project_root)
    return _reader_mod.list_readable_files(project_root)


def _summarise_for_reading_fallback(text: str, title: str) -> Optional[str]:
    fn = _facade_fn("_summarise_for_reading")
    if callable(fn):
        return fn(text, title)
    return None


def read_aloud(
    args: dict[str, Any],
    context: Optional[dict[str, Any]] = None,
    core_resolver=None,
    local_tts_voice_fn=None,
    read_clipboard_fn=None,
    load_story_source_fn=None,
    load_bookmarks_fn=None,
    save_bookmark_fn=None,
    bookmark_match_fn=None,
    list_readable_files_fn=None,
    summarise_for_reading_fn=None,
) -> dict[str, Any]:
    """Universal reader: read any file, web URL, or clipboard aloud in passages with persistent bookmarks."""
    core_resolver = core_resolver if callable(core_resolver) else _core_fallback
    local_tts_voice = local_tts_voice_fn if callable(local_tts_voice_fn) else _local_tts_voice_fallback
    read_clipboard_local = read_clipboard_fn if callable(read_clipboard_fn) else _read_clipboard_fallback
    load_story_source = load_story_source_fn if callable(load_story_source_fn) else _load_story_source_fallback
    load_bookmarks = load_bookmarks_fn if callable(load_bookmarks_fn) else _load_bookmarks_fallback
    save_bookmark = save_bookmark_fn if callable(save_bookmark_fn) else _save_bookmark_fallback
    bookmark_match = bookmark_match_fn if callable(bookmark_match_fn) else _bookmark_match_fallback
    list_readable_files = list_readable_files_fn if callable(list_readable_files_fn) else _list_readable_files_fallback
    summarise_for_reading = summarise_for_reading_fn if callable(summarise_for_reading_fn) else _summarise_for_reading_fallback
    ctx = context or {}
    scope = str(ctx.get("scope") or "default")
    project_root: Optional[Path] = ctx.get("project_root")

    source = str(args.get("source") or "").strip()
    action = str(args.get("action") or ("start" if source else "next")).strip().lower()
    mode = str(args.get("mode") or "verbatim").strip().lower()
    speak = str(args.get("speak") or "voice").strip().lower()
    if mode not in ("verbatim", "summary"):
        return {"error": "mode must be verbatim or summary.", "code": "invalid_arg"}
    if speak not in ("voice", "local"):
        return {"error": "speak must be voice or local.", "code": "invalid_arg"}
    if action == "stop":
        core = core_resolver()
        return core._tts().SPEAKER.stop() if core is not None else {"status": "idle"}
    if action == "list":
        bm = load_bookmarks()
        return {
            "status": "library",
            "last": bm.get("last") or "",
            "bookmarks": [
                {"source": src, "title": info.get("title", src), "chunk": int(info.get("index", 0)) + 1, "total": info.get("total", 0)}
                for src, info in (bm.get("books") or {}).items()
            ][:15],
            "files": list_readable_files(project_root),
        }

    max_chunk = 6000 if speak == "local" else 3000
    default_chunk = 3500 if speak == "local" else _READER_DEFAULT_CHARS
    try:
        chunk_chars = int(args.get("chars") or default_chunk)
    except (TypeError, ValueError):
        return {"error": "chars must be a whole number of characters per passage, for example 3500.", "code": "invalid_arg"}
    chunk_chars = max(300, min(chunk_chars, max_chunk))

    if source and action in ("start", "next", "resume"):
        if source.lower() == "clipboard":
            clip = read_clipboard_local({})
            if clip.get("refused") or clip.get("error"):
                return clip
            full_text = str(clip.get("text") or "").strip()
            title = "Clipboard"
        else:
            try:
                title, full_text = load_story_source(source, project_root)
            except (ValueError, OSError, urllib.error.URLError) as exc:
                saved = bookmark_match(source)
                if not saved or saved == source:
                    return {"error": str(exc),
                            "note": "No saved reading matches that name either. Call read_aloud with "
                                    "action='list' to see what is open."}
                source, action = saved, "resume"
                try:
                    title, full_text = load_story_source(source, project_root)
                except (ValueError, OSError, urllib.error.URLError) as again:
                    return {"error": str(again)}
        if mode == "summary" and len(full_text) > 600:
            summarised = summarise_for_reading(full_text, title)
            if summarised:
                full_text = summarised
        chunks = _split_chunks(full_text, chunk_chars)
        if not chunks:
            return {"error": "That source has no readable text."}
        start_idx = 0
        if action == "resume" and source.lower() != "clipboard":
            saved = (load_bookmarks().get("books") or {}).get(source)
            if isinstance(saved, dict):
                start_idx = max(0, min(int(saved.get("index", 0)), len(chunks) - 1))
        book = {"source": source, "title": title, "chunks": chunks, "index": start_idx, "chars": chunk_chars}
        with _READER_LOCK:
            _READER_STATE[scope] = book
        if source.lower() != "clipboard":
            save_bookmark(source, title, start_idx, len(chunks), chunk_chars)
        if speak == "local":
            tts_res = core_resolver()._tts().SPEAKER.speak(chunks[start_idx], voice=local_tts_voice())
            if "error" in tts_res:
                return tts_res
            if tts_res.get("status") == "stopped":
                # Synthesis was stopped mid-flight; nothing is playing.
                return {
                    "status": "stopped",
                    "engine": tts_res.get("engine", ""),
                    "title": title,
                    "mode": mode,
                    "chunk": start_idx + 1,
                    "total_chunks": len(chunks),
                    "has_more": start_idx + 1 < len(chunks),
                }
            return {
                "status": "speaking_local",
                "engine": tts_res.get("engine", ""),
                "title": title,
                "mode": mode,
                "chunk": start_idx + 1,
                "total_chunks": len(chunks),
                "has_more": start_idx + 1 < len(chunks),
                "note": "Local TTS is reading this passage aloud on the computer. Confirm in a few words; do not read the passage yourself.",
            }
        return {
            "status": "reading",
            "title": title,
            "mode": mode,
            "chunk": start_idx + 1,
            "total_chunks": len(chunks),
            "has_more": start_idx + 1 < len(chunks),
            "text": chunks[start_idx],
            "note": "Read this passage aloud naturally. Pause at the end and wait for the user to say continue, stop, or skip.",
        }

    with _READER_LOCK:
        book = _READER_STATE.get(scope)

    if book is None:
        bm = load_bookmarks()
        last_src = bm.get("last") or ""
        if last_src:
            saved = (bm.get("books") or {}).get(last_src) or {}
            saved_chars = max(300, min(int(saved.get("chars") or _READER_DEFAULT_CHARS), max_chunk))
            try:
                title, full_text = load_story_source(last_src, project_root)
                chunks = _split_chunks(full_text, saved_chars)
                if chunks:
                    saved_idx = max(0, min(int(saved.get("index", 0)), len(chunks) - 1))
                    book = {"source": last_src, "title": title, "chunks": chunks, "index": saved_idx, "chars": saved_chars}
                    with _READER_LOCK:
                        _READER_STATE[scope] = book
            except Exception:
                book = None

    if not book:
        return {"error": "Nothing is open to read yet. Pass a file path, web URL, 'clipboard', or action='list'."}

    with _READER_LOCK:
        chunks = book["chunks"]
        idx = int(book["index"])
        if action == "status":
            return {
                "status": "bookmarked",
                "title": book["title"],
                "source": book["source"],
                "chunk": idx + 1,
                "total_chunks": len(chunks),
                "has_more": idx + 1 < len(chunks),
            }
        if action == "next":
            if idx + 1 >= len(chunks):
                return {
                    "status": "finished",
                    "title": book["title"],
                    "chunk": len(chunks),
                    "total_chunks": len(chunks),
                    "has_more": False,
                    "note": "Reached the end of this source.",
                }
            idx += 1
            book["index"] = idx
        elif action == "previous":
            idx = max(0, idx - 1)
            book["index"] = idx
        elif action == "start":
            idx = 0
            book["index"] = 0
        elif action == "resume":
            pass
        else:
            return {"error": "action must be start, resume, next, previous, status, or list."}
        text = chunks[idx]
        total = len(chunks)
        title = book["title"]
        src_name = book["source"]
        c_size = int(book.get("chars") or chunk_chars)

    if src_name.lower() != "clipboard":
        save_bookmark(src_name, title, idx, total, c_size)
    if speak == "local":
        tts_res = core_resolver()._tts().SPEAKER.speak(text, voice=local_tts_voice())
        if "error" in tts_res:
            return tts_res
        if tts_res.get("status") == "stopped":
            # Synthesis was stopped mid-flight; nothing is playing.
            return {
                "status": "stopped",
                "engine": tts_res.get("engine", ""),
                "title": title,
                "chunk": idx + 1,
                "total_chunks": total,
                "has_more": idx + 1 < total,
            }
        return {
            "status": "speaking_local",
            "engine": tts_res.get("engine", ""),
            "title": title,
            "chunk": idx + 1,
            "total_chunks": total,
            "has_more": idx + 1 < total,
            "note": "Local TTS is reading this passage aloud on the computer. Confirm briefly; do not read it yourself.",
        }
    return {
        "status": "reading",
        "title": title,
        "chunk": idx + 1,
        "total_chunks": total,
        "has_more": idx + 1 < total,
        "text": text,
        "note": "Read this passage aloud naturally. Pause at the end and wait for the user.",
    }
