"""Live Logged-In Browser & Same-Tab Media Driver backed by ``bsk`` CLI (fail-open).

Connects hark to the user's real browser via ``bsk.exe`` when its daemon/extension is live:
- Read-only actions (Tier 0): ``tabs``, ``switch_tab``, ``open``, ``read``, ``scroll``, ``snapshot``
- Same-tab media control (Tier 1): ``media_tab`` (play/pause/toggle/seek/next/previous/status/
  list_tracks/pick_track/search_in_tab on YouTube, YouTube Music, Spotify, or HTML5 video/audio)
- Interactive actions (Tier 2-4): ``click``, ``fill``
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Optional
import urllib.parse

RunnerFn = Callable[..., subprocess.CompletedProcess[str]]

_FORBIDDEN_SCHEMES = frozenset({"javascript", "file", "data", "vbscript", "about", "chrome", "edge", "blob"})
_DOMAIN_LIKE_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9-]+)+(?:[:/?#].*)?$")
_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")

_BSK_BORROW_CONFIRMATION_TIMEOUT = "60s"
_BSK_BORROW_PROCESS_TIMEOUT_S = 85.0


def normalize_http_url(raw: str) -> tuple[Optional[str], Optional[str]]:
    """Auto-prepend https:// to bare domains; strictly reject dangerous non-http(s) schemes."""
    text = str(raw or "").strip()
    if not text:
        return None, "open needs an http(s) url."
    if any(ch in text for ch in ("\r", "\n", "\x00")):
        return None, "open needs an http(s) url."
    m = _SCHEME_RE.match(text)
    if m:
        scheme = m.group(1).lower()
        if scheme in ("http", "https"):
            parsed = urllib.parse.urlparse(text)
            if not parsed.netloc:
                return None, "open needs an http(s) url."
            return text, None
        return None, f"open needs an http(s) url (scheme '{scheme}:' is not allowed)."
    if _DOMAIN_LIKE_RE.match(text) and " " not in text:
        return f"https://{text}", None
    return None, "open needs an http(s) url."


def _parse_seek_delta(seek: str) -> tuple[str, float]:
    """Parse '+30', '-15', '120', or '2:15' into ('delta'|'abs', seconds)."""
    s = str(seek or "").strip().lower().rstrip("s")
    if not s:
        return "delta", 0.0
    if s[0] in ("+", "-"):
        try:
            return "delta", float(s)
        except ValueError:
            return "delta", 0.0
    if ":" in s:
        parts = s.split(":")
        try:
            nums = [float(p) for p in parts]
            if len(nums) == 2:
                return "abs", nums[0] * 60.0 + nums[1]
            if len(nums) == 3:
                return "abs", nums[0] * 3600.0 + nums[1] * 60.0 + nums[2]
        except ValueError:
            return "delta", 0.0
    try:
        return "abs", float(s)
    except ValueError:
        return "delta", 0.0


def _parse_json_output(raw: str) -> Any:
    text = str(raw or "").strip()
    if not text:
        return None
    try:
        return json.loads(text)
    except ValueError:
        for line in reversed(text.splitlines()):
            line = line.strip()
            if line.startswith("{") or line.startswith("["):
                try:
                    return json.loads(line)
                except ValueError:
                    continue
    return None


class BskLiveDriver:
    """Thin fail-open wrapper around ``bsk`` CLI for live browser tabs & media control."""

    def __init__(
        self,
        *,
        binary: Optional[str] = None,
        runner: Optional[RunnerFn] = None,
        status_ttl_s: float = 5.0,
        adapter_loader: Optional[Callable[[str], Optional[dict[str, Any]]]] = None,
    ) -> None:
        self._binary_override = binary
        self._runner = runner
        self._status_ttl_s = max(0.5, float(status_ttl_s))
        self._adapter_loader = adapter_loader
        self._lock = threading.Lock()
        self._alive_cache: tuple[float, bool] = (0.0, False)
        self._session_id: Optional[str] = None
        self._active_tab_id: Optional[str] = None
        self._active_tab_url: str = ""
        self._ref_labels: dict[int, str] = {}

    def _load_media_selectors(self, site: str) -> dict[str, str]:
        defaults = {
            "list_tracks": 'a#video-title, ytd-compact-video-renderer a#thumbnail, [data-testid="tracklist-row"]',
            "pick_track": 'a#video-title, ytd-compact-video-renderer a#video-title, [data-testid="tracklist-row"] button',
            "next_button": '.ytp-next-button, [data-testid="control-button-skip-forward"]',
            "prev_button": '.ytp-prev-button, [data-testid="control-button-skip-back"]',
        }
        try:
            from hark.forge.store import FORGE_STORE, validate_css_selector
        except Exception:
            return defaults
        raw: Optional[dict[str, Any]] = None
        try:
            if callable(self._adapter_loader):
                raw = self._adapter_loader(site)
            else:
                item = FORGE_STORE.get_adapter(site)
                raw = item.get("spec") if isinstance(item, dict) else None
        except Exception:
            raw = None
        if not isinstance(raw, dict):
            return defaults
        sels = raw.get("selectors") if isinstance(raw.get("selectors"), dict) else {}
        merged = dict(defaults)
        for key in defaults:
            val = sels.get(key)
            if isinstance(val, str):
                ok, _ = validate_css_selector(val)
                if ok:
                    merged[key] = val.strip()
        return merged

    @property
    def active_tab_url(self) -> str:
        with self._lock:
            return self._active_tab_url

    def label_for_ref(self, ref: Any) -> str:
        try:
            key = int(str(ref or "").lstrip("@eE"))
        except (TypeError, ValueError):
            return ""
        with self._lock:
            return self._ref_labels.get(key, "")

    def _session_flags(self, *, tab_id: Optional[str] = None) -> list[str]:
        flags: list[str] = []
        if self._session_id:
            flags += ["--session", self._session_id]
        tid = tab_id or self._active_tab_id
        if tid:
            flags += ["--tab-id", str(tid)]
        return flags

    def _capture_session(self, data: Any) -> None:
        if isinstance(data, dict):
            sid = str(data.get("session_id") or data.get("session") or "").strip()
            if sid:
                self._session_id = sid

    def _ensure_tab_in_session(self, tab: dict[str, Any]) -> tuple[Optional[str], Optional[str]]:
        tid = str(tab.get("id") or tab.get("tabId") or "").strip()
        if not tid:
            return None, "Matched tab has no id."
        scope = str(tab.get("scope") or "").strip().lower()
        in_agent = scope == "agent" or bool(tab.get("in_agent_window"))
        if not in_agent:
            borrow_cmd = ["tab", "borrow", tid]
            if self._session_id:
                borrow_cmd += ["--session", self._session_id]
            borrow_cmd += [f"--timeout={_BSK_BORROW_CONFIRMATION_TIMEOUT}", "--json"]
            proc, err = self._exec(borrow_cmd, timeout=_BSK_BORROW_PROCESS_TIMEOUT_S)
            if err and "timed out" in err.lower():
                # Do not fall back to tab select after a borrow timeout: BrowserSkill
                # may still be awaiting user confirmation for this tab.
                return None, err
            if err is None and proc is not None and proc.returncode == 0:
                self._capture_session(_parse_json_output(proc.stdout))
                self._active_tab_id = tid
                return tid, None
        sel_cmd = ["tab", "select", tid]
        if self._session_id:
            sel_cmd += ["--session", self._session_id]
        sel_cmd.append("--json")
        proc, err = self._exec(sel_cmd, timeout=6.0)
        if err or proc is None or proc.returncode != 0:
            detail = err or (proc.stderr.strip() if proc else "") or (
                f"bsk tab select failed (exit code {proc.returncode})" if proc else "bsk tab select failed"
            )
            return None, detail
        self._active_tab_id = tid
        return tid, None

    def binary_path(self) -> Optional[str]:
        if self._binary_override is not None:
            return self._binary_override or None
        return shutil.which("bsk")

    def _exec(self, args: list[str], *, timeout: float = 12.0) -> tuple[Optional[subprocess.CompletedProcess[str]], Optional[str]]:
        exe = self.binary_path()
        if not exe:
            return None, "Requires live browser bridge (bsk CLI not installed)."
        fn = self._runner or subprocess.run
        env = dict(os.environ)
        env.setdefault("PYTHONUTF8", "1")
        try:
            proc = fn(
                [exe, *args],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                stdin=subprocess.DEVNULL,
                env=env,
            )
            return proc, None
        except subprocess.TimeoutExpired:
            return None, "bsk timed out waiting for browser bridge."
        except OSError as exc:
            return None, f"bsk unavailable: {exc}"

    def available(self, *, force: bool = False, timeout: float = 2.5) -> bool:
        if not self.binary_path():
            return False
        now = time.monotonic()
        with self._lock:
            if not force and (now - self._alive_cache[0]) < self._status_ttl_s:
                return self._alive_cache[1]
        proc, err = self._exec(["status", "--json"], timeout=max(0.2, float(timeout)))
        ok = bool(err is None and proc is not None and proc.returncode == 0)
        with self._lock:
            self._alive_cache = (time.monotonic(), ok)
        return ok

    def tabs(self) -> dict[str, Any]:
        if not self.available():
            return {"error": "Requires live browser bridge (bsk daemon/extension not connected)."}
        proc, err = self._exec(["tab", "list", "--json"])
        if err or proc is None or proc.returncode != 0:
            return {"error": err or (proc.stderr.strip() if proc else "bsk tab list failed")}
        data = _parse_json_output(proc.stdout)
        items = data if isinstance(data, list) else (data.get("tabs") if isinstance(data, dict) else [])
        return {"status": "ok", "driver": "bsk", "tabs": items or [], "count": len(items or [])}

    def switch_tab(self, target: str) -> dict[str, Any]:
        t = str(target or "").strip()
        if not t:
            return {"error": "tab id or title/domain keyword is required."}
        listed = self.tabs()
        if "error" in listed:
            return listed
        matched_tab: Optional[dict[str, Any]] = None
        tab_id = t
        needle = t.casefold()
        for row in listed.get("tabs") or []:
            if not isinstance(row, dict):
                continue
            rid = str(row.get("id") or row.get("tabId") or "")
            title = str(row.get("title") or "").casefold()
            url = str(row.get("url") or "").casefold()
            if rid == t or needle in title or needle in url:
                tab_id = rid or t
                matched_tab = row
                break
        if matched_tab is not None:
            resolved, selection_error = self._ensure_tab_in_session(matched_tab)
            if selection_error:
                return {"error": f"Unable to select tab '{tab_id}': {selection_error}"}
            with self._lock:
                self._active_tab_url = str(matched_tab.get("url") or "").strip()
                self._ref_labels = {}
            return {"status": "switched", "driver": "bsk", "tab_id": resolved}
        proc, err = self._exec(["tab", "select", str(tab_id), "--json"])
        if err or proc is None or proc.returncode != 0:
            return {"error": err or (proc.stderr.strip() if proc else "bsk tab select failed")}
        with self._lock:
            self._active_tab_id = tab_id
            self._active_tab_url = ""
            self._ref_labels = {}
        return {"status": "switched", "driver": "bsk", "tab_id": tab_id}

    def open(self, url: str) -> dict[str, Any]:
        clean_url, uerr = normalize_http_url(url)
        if uerr or not clean_url:
            return {"error": uerr or "open needs an http(s) url."}
        cmd = ["open", clean_url, "--json"]
        if self._session_id:
            cmd = ["open", "--session", self._session_id, clean_url, "--json"]
        proc, err = self._exec(cmd, timeout=18.0)
        if err or proc is None or proc.returncode != 0:
            return {"error": err or (proc.stderr.strip() if proc else "bsk open failed")}
        data = _parse_json_output(proc.stdout) or {}
        self._capture_session(data)
        with self._lock:
            self._active_tab_url = clean_url
        return {"status": "opened", "driver": "bsk", "url": clean_url, "data": data}

    def read(self, limit: int = 4000) -> dict[str, Any]:
        proc, err = self._exec(["read", *self._session_flags(), "--json"], timeout=12.0)
        if err or proc is None or proc.returncode != 0:
            return {"error": err or (proc.stderr.strip() if proc else "bsk read failed")}
        data = _parse_json_output(proc.stdout)
        text = ""
        if isinstance(data, dict):
            text = str(data.get("text") or data.get("content") or json.dumps(data, ensure_ascii=False))
        elif data is not None:
            text = json.dumps(data, ensure_ascii=False)
        else:
            text = str(proc.stdout or "")
        cap = max(200, min(int(limit or 4000), 16000))
        clipped = text[:cap] + (" …[truncated]" if len(text) > cap else "")
        return {"status": "ok", "driver": "bsk", "text": clipped, "chars": len(text)}

    def scroll(self, direction: str = "down", amount: int = 600) -> dict[str, Any]:
        d = str(direction or "down").strip().lower()
        mag = 50000 if d in ("top", "bottom") else abs(int(amount or 600))
        dy = -mag if d in ("up", "top") else mag
        proc, err = self._exec(["wheel", *self._session_flags(), f"--delta-y={dy}", "--json"], timeout=8.0)
        if err or proc is None or proc.returncode != 0:
            return {"error": err or (proc.stderr.strip() if proc else "bsk wheel failed")}
        return {"status": "scrolled", "driver": "bsk", "direction": d}

    def snapshot(self, limit: int = 60) -> dict[str, Any]:
        proc, err = self._exec(["snapshot", *self._session_flags(), "--json"], timeout=12.0)
        if err or proc is None or proc.returncode != 0:
            return {"error": err or (proc.stderr.strip() if proc else "bsk snapshot failed")}
        data = _parse_json_output(proc.stdout)
        if isinstance(data, dict):
            url = str(data.get("url") or "").strip()
            labels: dict[int, str] = {}
            for node in (data.get("nodes") or data.get("elements") or data.get("refs") or []):
                if not isinstance(node, dict):
                    continue
                raw_ref = str(node.get("ref") or node.get("id") or "").lstrip("@eE")
                if raw_ref.isdigit():
                    lbl = str(node.get("name") or node.get("label") or node.get("text") or "").strip()
                    if lbl:
                        labels[int(raw_ref)] = lbl[:160]
            with self._lock:
                if url:
                    self._active_tab_url = url
                if labels:
                    self._ref_labels = labels
        return {"status": "snapshot", "driver": "bsk", "data": data if data is not None else proc.stdout[:4000]}

    def click(self, ref: Any) -> dict[str, Any]:
        target = str(ref) if str(ref).startswith("@") else f"@e{ref}"
        proc, err = self._exec(["click", *self._session_flags(), target, "--json"], timeout=10.0)
        if err or proc is None or proc.returncode != 0:
            return {"error": err or (proc.stderr.strip() if proc else "bsk click failed")}
        return {"status": "clicked", "driver": "bsk", "ref": target}

    def fill(self, ref: Any, text: str) -> dict[str, Any]:
        target = str(ref) if str(ref).startswith("@") else f"@e{ref}"
        proc, err = self._exec(["fill", *self._session_flags(), "--value", str(text), target, "--json"], timeout=10.0)
        if err or proc is None or proc.returncode != 0:
            return {"error": err or (proc.stderr.strip() if proc else "bsk fill failed")}
        return {"status": "filled", "driver": "bsk", "ref": target}

    def _find_media_tab(self, site: str = "auto") -> Optional[dict[str, Any]]:
        listed = self.tabs()
        if "error" in listed:
            return None
        tabs = [t for t in (listed.get("tabs") or []) if isinstance(t, dict)]
        want = str(site or "auto").strip().lower()
        patterns = {
            "youtube": ("youtube.com", "youtu.be", "music.youtube.com"),
            "spotify": ("open.spotify.com",),
            "auto": ("music.youtube.com", "youtube.com", "open.spotify.com"),
        }.get(want, ("youtube.com", "open.spotify.com"))
        for tab in tabs:
            url = str(tab.get("url") or "").lower()
            if any(p in url for p in patterns):
                return tab
        for tab in tabs:
            if tab.get("audible"):
                return tab
        return None

    def media_tab(
        self,
        media_action: str,
        *,
        query: str = "",
        seek: str = "",
        index: Optional[int] = None,
        site: str = "auto",
    ) -> dict[str, Any]:
        """Control YouTube/Spotify/HTML5 media directly inside an existing browser tab."""
        if not self.available():
            return {"error": "Requires live browser bridge (bsk daemon/extension not connected)."}

        act = str(media_action or "status").strip().lower()
        tab = self._find_media_tab(site=site)
        target_tid = ""
        if tab is not None:
            target_tid, selection_error = self._ensure_tab_in_session(tab)
            if selection_error:
                return {"error": f"Unable to select media tab: {selection_error}"}
            with self._lock:
                self._active_tab_url = str(tab.get("url") or "").strip()
                self._ref_labels = {}
        elif act == "search_in_tab" and query:
            target_url = (
                f"https://open.spotify.com/search/{urllib.parse.quote(query)}"
                if site == "spotify"
                else f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(query)}"
            )
            return self.open(target_url)
        else:
            return {"error": f"No open {site} media tab found. Use media_action='search_in_tab' with a query to open one."}

        if act == "search_in_tab":
            if not str(query or "").strip():
                return {"error": "query is required for search_in_tab."}
            url_str = str(tab.get("url") or "").lower()
            is_spotify = (site == "spotify") or ("spotify.com" in url_str)
            target_url = (
                f"https://open.spotify.com/search/{urllib.parse.quote(query)}"
                if is_spotify
                else f"https://www.youtube.com/results?search_query={urllib.parse.quote_plus(query)}"
            )
            nav_js = f"(() => {{ window.location.href = {json.dumps(target_url)}; return {{ok: true, url: {json.dumps(target_url)}, same_tab: true}}; }})()"
            proc, err = self._exec(["evaluate", "--unverified", *self._session_flags(tab_id=target_tid), nav_js, "--json"], timeout=10.0)
            if err or proc is None or proc.returncode != 0:
                return {"error": err or (proc.stderr.strip() if proc else "bsk same-tab navigate failed")}
            return {"ok": True, "status": "navigated", "driver": "bsk", "same_tab": True, "url": target_url, "tab_id": target_tid}

        mode, sec = _parse_seek_delta(seek)
        tab_url = str(tab.get("url") or "").lower()
        resolved_site = "spotify" if (site == "spotify" or "spotify.com" in tab_url) else "youtube"
        selectors = self._load_media_selectors(resolved_site)
        js_payload = {
            "action": act,
            "mode": mode,
            "seconds": sec,
            "index": int(index) if index is not None else 1,
            "query": str(query or ""),
            "selectors": selectors,
        }
        js = (
            f"(() => {{ const p = {json.dumps(js_payload, ensure_ascii=False)}; "
            "const sel = p.selectors || {}; "
            "const v = document.querySelector('video, audio'); "
            "if (p.action === 'list_tracks') { "
            "  const els = Array.from(document.querySelectorAll(sel.list_tracks || 'a#video-title')); "
            "  const items = els.slice(0, 12).map((el, i) => ({index: i+1, title: (el.getAttribute('title') || el.innerText || '').trim().slice(0, 100)})).filter(x => x.title); "
            "  return {ok: true, tracks: items, title: document.title}; "
            "} "
            "if (p.action === 'pick_track') { "
            "  const els = Array.from(document.querySelectorAll(sel.pick_track || 'a#video-title')); "
            "  let target = null; "
            "  if (p.query) { const q = p.query.toLowerCase(); target = els.find(el => ((el.getAttribute('title')||el.innerText||'').toLowerCase()).includes(q)); } "
            "  if (!target) target = els[Math.max(0, (p.index || 1) - 1)]; "
            "  if (!target) return {ok: false, error: 'No matching track in tab.'}; "
            "  target.click(); return {ok: true, picked: (target.getAttribute('title') || target.innerText || '').trim().slice(0, 100)}; "
            "} "
            "if (p.action === 'next') { const b = document.querySelector(sel.next_button || '.ytp-next-button'); if (b) { b.click(); return {ok: true, action: 'next'}; } } "
            "if (p.action === 'previous') { const b = document.querySelector(sel.prev_button || '.ytp-prev-button'); if (b) { b.click(); return {ok: true, action: 'previous'}; } } "
            "if (!v) return {ok: false, error: 'No video/audio element found in tab.', title: document.title}; "
            "if (p.action === 'play') v.play(); "
            "else if (p.action === 'pause') v.pause(); "
            "else if (p.action === 'toggle') { if (v.paused) v.play(); else v.pause(); } "
            "else if (p.action === 'seek') { const nextT = p.mode === 'delta' ? (v.currentTime + p.seconds) : p.seconds; v.currentTime = Math.max(0, Math.min(v.duration || nextT, nextT)); } "
            "return {ok: true, title: document.title, paused: v.paused, currentTime: Math.round(v.currentTime || 0), duration: Math.round(v.duration || 0)}; "
            "})()"
        )
        proc, err = self._exec(["evaluate", "--unverified", *self._session_flags(tab_id=target_tid), js, "--json"], timeout=10.0)
        if err or proc is None or proc.returncode != 0:
            return {"error": err or (proc.stderr.strip() if proc else "bsk media evaluate failed")}
        data = _parse_json_output(proc.stdout)
        if isinstance(data, dict):
            return {"driver": "bsk", **data}
        return {"ok": True, "driver": "bsk", "raw": str(proc.stdout or "").strip()[:400]}


BSK_DRIVER = BskLiveDriver()
