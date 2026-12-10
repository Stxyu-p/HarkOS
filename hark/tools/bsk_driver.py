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
from functools import wraps
from typing import Any, Callable, Optional
import urllib.parse

from .browser_contract import (
    action_completed_result, action_rejected_result, action_unknown_result,
)

RunnerFn = Callable[..., subprocess.CompletedProcess[str]]

_FORBIDDEN_SCHEMES = frozenset({"javascript", "file", "data", "vbscript", "about", "chrome", "edge", "blob"})
_DOMAIN_LIKE_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9-]+)+(?:[:/?#].*)?$")
_SCHEME_RE = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")

_BSK_BORROW_CONFIRMATION_TIMEOUT = "60s"
_BSK_BORROW_PROCESS_TIMEOUT_S = 85.0
_MAX_EXPECTED_TEXT_CHARS = 256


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


def _bsk_response_error(data: Any) -> Optional[str]:
    if not isinstance(data, dict):
        return None
    code = str(data.get("code") or "").strip().lower()
    status = str(data.get("status") or "").strip().lower()
    if data.get("ok") is False or data.get("error") or (code and code not in {"0", "ok", "success"}):
        return str(data.get("error") or data.get("message") or f"bsk returned {code or status or 'an error'}")
    if status in {"error", "failed", "failure"}:
        return str(data.get("message") or f"bsk returned {status}")
    return None


def _precondition_rejection_result(action: str, target: str, data: Any, message: str = "") -> Optional[dict[str, Any]]:
    """Classify BSK's explicit pre-dispatch expectation rejections."""
    if not isinstance(data, dict):
        return None
    code = str(data.get("code") or "").strip().lower()
    detail_text = str(data.get("message") or data.get("error") or message or "").strip()
    if code not in {"precondition_failed", "precondition_invalid"}:
        # BSK 0.6 may report the same rejection as a plain message
        # ("Precondition failed: @e71 text") on stdout with a nonzero exit.
        if "precondition failed" not in detail_text.casefold():
            return None
        code = "precondition_failed"

    detail = str(data.get("message") or data.get("error") or message or code.replace("_", " "))
    result = action_rejected_result(
        action,
        f"BSK rejected {action} before dispatch: {detail}. Take a fresh snapshot, "
        "inspect the target, and make a new decision before acting again.",
        driver="bsk", target=target, code=code, verification_level="precondition_rejected",
    )
    result["data"] = data
    precondition = {
        key: data[key]
        for key in ("target", "field", "expected", "actual")
        if key in data
    }
    if precondition:
        result["precondition"] = precondition
    return result


def _is_stale_session_failure(data: Any, message: str = "") -> bool:
    detail = str(message or "")
    if isinstance(data, dict):
        detail += " " + str(data.get("code") or "") + " " + str(data.get("message") or data.get("error") or "")
    lowered = detail.casefold()
    return "session_window_closed" in lowered or ("session" in lowered and "has ended" in lowered)


def _ambiguous_action_timeout(
    action: str, message: str, target: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    """Describe a timed-out UI action whose side effect may already have landed."""
    if "timed out" not in str(message or "").casefold():
        return None
    return action_unknown_result(action, message, driver="bsk", target=target)


def _completed_action_result(action: str, target: str, data: Any) -> dict[str, Any]:
    """Separate a successful CLI acknowledgement from proof of the page-level effect."""
    return action_completed_result(
        action, target, driver="bsk",
        reported_ok=data.get("ok") if isinstance(data, dict) else None,
        effect_confirmed=False,
    )


_VOM_REF_RE = re.compile(r'(?m)^[ \t]*@?e(\d+)[ \t]+([A-Za-z][A-Za-z0-9_-]*)[ \t]+"((?:\\.|[^"\\])*)"')
_VOM_REF_BRACKET_RE = re.compile(r'([A-Za-z][A-Za-z0-9_-]*)[ \t]+"((?:\\.|[^"\\])*)"[^\n]*\[ref=e(\d+)\]')


def _parse_vom_refs(text: str, cap: int) -> list[dict[str, Any]]:
    """Parse @eN refs from a BSK VOM text snapshot, e.g. '@e1 link "Learn more"'."""
    rows: list[dict[str, Any]] = []
    seen: set[int] = set()
    blob = str(text or "")
    for m in _VOM_REF_RE.finditer(blob):
        ref_id = int(m.group(1))
        if ref_id in seen:
            continue
        seen.add(ref_id)
        label = m.group(3).replace('\\"', '"').strip()
        rows.append({"ref": f"@e{ref_id}", "tag": m.group(2), "name": label[:160]})
        if len(rows) >= cap:
            return rows
    for m in _VOM_REF_BRACKET_RE.finditer(blob):
        ref_id = int(m.group(3))
        if ref_id in seen:
            continue
        seen.add(ref_id)
        label = m.group(2).replace('\\"', '"').strip()
        rows.append({"ref": f"@e{ref_id}", "tag": m.group(1), "name": label[:160]})
        if len(rows) >= cap:
            return rows
    return rows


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


def _proc_error_message(proc: Any, err: Optional[str], fallback: str = "") -> str:
    """Best error text for a failed bsk exec: err > stdout JSON error > stderr.

    bsk reports failures as JSON on stdout even with a nonzero exit code
    (e.g. {"code": "not_found", "message": "no active session ..."}), so a
    stderr-only read collapses to an empty error string.
    """
    if err:
        return err
    if proc is None:
        return fallback
    data = _parse_json_output(proc.stdout)
    if isinstance(data, dict):
        detail = str(data.get("error") or data.get("message") or "").strip()
        if detail:
            return detail
        code = str(data.get("code") or "").strip()
        hint = str(data.get("hint") or "").strip()
        if code or hint:
            extra = f" {hint}" if hint else ""
            return f"bsk returned {code or 'an error'}.{extra}".strip()
    stderr = (proc.stderr or "").strip()
    if stderr:
        return stderr
    if fallback:
        return fallback
    return f"bsk failed (exit code {proc.returncode})"


def _serialized(method):
    """Serialize operations that share one live browser session and ref namespace."""
    @wraps(method)
    def wrapped(self, *args, **kwargs):
        with self._operation_lock:
            return method(self, *args, **kwargs)
    return wrapped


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
        self._operation_lock = threading.RLock()
        self._alive_cache: tuple[float, bool] = (0.0, False)
        self._session_id: Optional[str] = None
        self._active_tab_id: Optional[str] = None
        self._active_tab_url: str = ""
        self._ref_labels: dict[int, str] = {}
        self._ref_texts: dict[int, str] = {}
        self._snapshot_refs: set[int] = set()
        self._snapshot_context_id: str = ""
        self._snapshot_observation_id: str = ""

    def _clear_session_state(self) -> None:
        """Discard local state that is valid only inside the expired browser session."""
        with self._lock:
            self._session_id = None
            self._active_tab_id = None
            self._active_tab_url = ""
            self._ref_labels.clear()
            self._ref_texts.clear()
            self._snapshot_refs.clear()
            self._snapshot_context_id = ""
            self._snapshot_observation_id = ""

    @_serialized
    def invalidate_local_context(self) -> None:
        """Forget session and snapshot refs before handing browser control to another provider."""
        self._clear_session_state()

    def _session_expired_result(self, data: Any = None, message: str = "") -> Optional[dict[str, Any]]:
        """Classify stale-session failures without silently opening or changing a tab."""
        if not _is_stale_session_failure(data, message):
            return None
        self._clear_session_state()
        detail = message or _bsk_response_error(data) or "The browser session has expired."
        return {
            "error": detail,
            "error_type": "session_expired",
            "retryable": False,
            "recovery_action": "open_url",
            "recovery_hint": "Open a URL to create a fresh browser session. Existing tabs are not changed automatically.",
        }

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
        with self._lock:
            session_id = self._session_id
            tid = tab_id or self._active_tab_id
        flags: list[str] = []
        if session_id:
            flags += ["--session", session_id]
        if tid:
            flags += ["--tab-id", str(tid)]
        return flags

    def _control_flags(self) -> list[str]:
        """BSK 0.6 gates input actions on the latest cooperate-sync control context."""
        with self._lock:
            ctx = self._snapshot_context_id
            oid = self._snapshot_observation_id
        flags: list[str] = []
        if ctx:
            flags += ["--context", ctx]
        if oid:
            flags += ["--observation", oid]
        return flags

    def _capture_session(self, data: Any) -> None:
        if isinstance(data, dict):
            sid = str(data.get("session_id") or data.get("session") or "").strip()
            if sid:
                with self._lock:
                    self._session_id = sid

    def _ensure_tab_in_session(self, tab: dict[str, Any]) -> tuple[Optional[str], Optional[str]]:
        tid = str(tab.get("id") or tab.get("tabId") or "").strip()
        if not tid:
            return None, "Matched tab has no id."
        scope = str(tab.get("scope") or "").strip().lower()
        in_agent = scope == "agent" or bool(tab.get("in_agent_window"))
        if not in_agent:
            borrow_cmd = ["tab", "borrow", tid]
            with self._lock:
                session_id = self._session_id
            if session_id:
                borrow_cmd += ["--session", session_id]
            borrow_cmd += [f"--timeout={_BSK_BORROW_CONFIRMATION_TIMEOUT}", "--json"]
            proc, err = self._exec(borrow_cmd, timeout=_BSK_BORROW_PROCESS_TIMEOUT_S)
            if err:
                # A timeout may still be awaiting user confirmation; never bypass consent.
                return None, err
            if proc is None:
                return None, "bsk tab borrow returned no process result."
            if proc.returncode == 0:
                data = _parse_json_output(proc.stdout)
                response_error = _bsk_response_error(data)
                if response_error:
                    return None, response_error
                self._capture_session(data)
                with self._lock:
                    if not self._session_id:
                        return None, "bsk tab borrow succeeded without returning a session id."
                    self._active_tab_id = tid
                return tid, None
            detail = (proc.stderr or proc.stdout or f"bsk tab borrow failed (exit code {proc.returncode})").strip()
            lowered = detail.casefold()
            if any(marker in lowered for marker in ("denied", "declined", "rejected", "permission", "cancelled", "timed out")):
                return None, detail
            if "unavailable" not in lowered and "not supported" not in lowered and "unsupported" not in lowered:
                return None, detail
        sel_cmd = ["tab", "select", tid]
        with self._lock:
            session_id = self._session_id
        if session_id:
            sel_cmd += ["--session", session_id]
        sel_cmd.append("--json")
        proc, err = self._exec(sel_cmd, timeout=6.0)
        if err or proc is None or proc.returncode != 0:
            detail = _proc_error_message(proc, err, "bsk tab select failed")
            return None, detail
        with self._lock:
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

    @_serialized
    def available(self, *, force: bool = False, timeout: float = 2.5) -> bool:
        if not self.binary_path():
            return False
        now = time.monotonic()
        with self._lock:
            if not force and (now - self._alive_cache[0]) < self._status_ttl_s:
                return self._alive_cache[1]
        proc, err = self._exec(["status", "--json"], timeout=max(0.2, float(timeout)))
        data = _parse_json_output(proc.stdout) if proc is not None else None
        ok = bool(
            err is None and proc is not None and proc.returncode == 0
            and not (isinstance(data, dict) and (data.get("ok") is False or data.get("error")))
        )
        with self._lock:
            self._alive_cache = (time.monotonic(), ok)
        return ok

    @_serialized
    def tabs(self) -> dict[str, Any]:
        if not self.available():
            return {"error": "Requires live browser bridge (bsk daemon/extension not connected)."}
        proc, err = self._exec(["tab", "list", "--json"])
        if err or proc is None or proc.returncode != 0:
            message = _proc_error_message(proc, err, "bsk tab list failed")
            data = _parse_json_output(proc.stdout) if proc is not None else None
            expired = self._session_expired_result(data, message)
            if expired:
                return expired
            return {"error": message, "code": data.get("code") if isinstance(data, dict) else None, "data": data}
        data = _parse_json_output(proc.stdout)
        response_error = _bsk_response_error(data)
        if response_error:
            expired = self._session_expired_result(data, response_error)
            return expired or {"error": response_error, "code": data.get("code") if isinstance(data, dict) else None, "data": data}
        items = data if isinstance(data, list) else (data.get("tabs") if isinstance(data, dict) else None)
        if not isinstance(items, list):
            return {"error": "bsk tab list returned an unexpected response.", "data": data}
        return {"status": "ok", "driver": "bsk", "tabs": items, "count": len(items)}

    @_serialized
    def switch_tab(self, target: str) -> dict[str, Any]:
        t = str(target or "").strip()
        if not t:
            return {"error": "tab id or title/domain keyword is required."}
        listed = self.tabs()
        if "error" in listed:
            return listed
        rows = [row for row in (listed.get("tabs") or []) if isinstance(row, dict)]
        exact = [row for row in rows if str(row.get("id") or row.get("tabId") or "") == t]
        if exact:
            matched_tab = exact[0]
        else:
            needle = t.casefold()
            matches = [
                row for row in rows
                if needle in str(row.get("title") or "").casefold()
                or needle in str(row.get("url") or "").casefold()
            ]
            if len(matches) > 1:
                options = [
                    {"id": str(row.get("id") or row.get("tabId") or ""), "title": str(row.get("title") or ""), "url": str(row.get("url") or "")}
                    for row in matches
                ]
                return {"error": "Tab target is ambiguous; use an exact tab id.", "matches": options}
            matched_tab = matches[0] if matches else None
        if matched_tab is None:
            return {"error": f"No matching tab found for '{t}'. Refresh the tab list and choose an open tab."}
        tab_id = str(matched_tab.get("id") or matched_tab.get("tabId") or t)
        resolved, selection_error = self._ensure_tab_in_session(matched_tab)
        if selection_error:
            expired = self._session_expired_result(None, selection_error)
            return expired or {"error": f"Unable to select tab '{tab_id}': {selection_error}"}
        with self._lock:
            self._active_tab_url = str(matched_tab.get("url") or "").strip()
            self._ref_labels = {}
            self._ref_texts = {}
            self._snapshot_refs = set()
        return {"status": "switched", "driver": "bsk", "tab_id": resolved}

    @_serialized
    def open(self, url: str) -> dict[str, Any]:
        clean_url, uerr = normalize_http_url(url)
        if uerr or not clean_url:
            return {"error": uerr or "open needs an http(s) url."}
        with self._lock:
            session_id = self._session_id
            self._ref_labels.clear()
            self._ref_texts.clear()
            self._snapshot_refs.clear()

        def run_open(active_session: Optional[str]):
            cmd = ["open", clean_url, "--json"]
            if active_session:
                cmd = ["open", "--session", active_session, clean_url, "--json"]
            proc, err = self._exec(cmd, timeout=18.0)
            data = _parse_json_output(proc.stdout) if proc is not None else None
            message = _proc_error_message(proc, err, "") if (err or proc is None or proc.returncode != 0) else ""
            return proc, err, data, message

        proc, err, data, message = run_open(session_id)
        recovered = False
        if session_id and _is_stale_session_failure(data, message):
            # A dead session must not poison future calls; retry once in a fresh BSK session.
            self._clear_session_state()
            proc, err, data, message = run_open(None)
            recovered = True
        if err or proc is None or proc.returncode != 0:
            detail = err or message or "bsk open failed"
            expired = self._session_expired_result(data, detail)
            return expired or {"error": detail, "session_recovered": recovered}
        response_error = _bsk_response_error(data)
        if response_error:
            expired = self._session_expired_result(data, response_error)
            return expired or {"error": response_error, "data": data, "session_recovered": recovered}
        self._capture_session(data)
        actual_url = str(data.get("url") or data.get("current_url") or clean_url) if isinstance(data, dict) else clean_url
        with self._lock:
            self._active_tab_url = actual_url
        return {
            "status": "opened", "driver": "bsk", "url": actual_url, "data": data,
            "session_recovered": recovered,
            "verification": {"command_completed": True, "url_confirmed": bool(isinstance(data, dict) and (data.get("url") or data.get("current_url")))},
        }

    @_serialized
    def read(self, limit: int = 4000) -> dict[str, Any]:
        proc, err = self._exec(["read", *self._session_flags(), "--json"], timeout=12.0)
        if err or proc is None or proc.returncode != 0:
            message = _proc_error_message(proc, err, "bsk read failed")
            data = _parse_json_output(proc.stdout) if proc is not None else None
            expired = self._session_expired_result(data, message)
            return expired or {"error": message, "data": data}
        data = _parse_json_output(proc.stdout)
        response_error = _bsk_response_error(data)
        if response_error:
            expired = self._session_expired_result(data, response_error)
            return expired or {"error": response_error, "data": data}
        text = ""
        if isinstance(data, dict):
            text = str(data.get("text") or data.get("content") or json.dumps(data, ensure_ascii=False))
        elif data is not None:
            text = json.dumps(data, ensure_ascii=False)
        else:
            text = str(proc.stdout or "")
        try:
            cap = max(200, min(int(limit or 4000), 16000))
        except (TypeError, ValueError):
            return {"error": "read limit must be an integer between 200 and 16000."}
        clipped = text[:cap] + (" …[truncated]" if len(text) > cap else "")
        return {"status": "ok", "driver": "bsk", "text": clipped, "chars": len(text)}

    @_serialized
    def scroll(self, direction: str = "down", amount: int = 600) -> dict[str, Any]:
        d = str(direction or "down").strip().lower()
        if d not in {"up", "down", "top", "bottom"}:
            return {"error": "direction must be up, down, top, or bottom."}
        try:
            mag = 50000 if d in ("top", "bottom") else min(50000, abs(int(amount or 600)))
        except (TypeError, ValueError):
            return {"error": "scroll amount must be an integer."}
        dy = -mag if d in ("up", "top") else mag
        proc, err = self._exec(["wheel", *self._session_flags(), f"--delta-y={dy}", "--json"], timeout=8.0)
        if err or proc is None or proc.returncode != 0:
            message = _proc_error_message(proc, err, "bsk wheel failed")
            data = _parse_json_output(proc.stdout) if proc is not None else None
            expired = self._session_expired_result(data, message)
            return expired or {"error": message}
        data = _parse_json_output(proc.stdout)
        response_error = _bsk_response_error(data)
        if response_error:
            expired = self._session_expired_result(data, response_error)
            return expired or {"error": response_error, "data": data}
        with self._lock:
            self._ref_labels.clear()
            self._ref_texts.clear()
            self._snapshot_refs.clear()
        return {"status": "scrolled", "driver": "bsk", "direction": d}

    @_serialized
    def snapshot(self, limit: int = 60) -> dict[str, Any]:
        try:
            cap = max(1, min(int(limit or 60), 80))
        except (TypeError, ValueError):
            return {"error": "snapshot limit must be an integer between 1 and 80."}
        with self._lock:
            self._ref_labels.clear()
            self._ref_texts.clear()
            self._snapshot_refs.clear()
            self._snapshot_context_id = ""
            self._snapshot_observation_id = ""
        # BSK 0.6: `bsk snapshot` alone does not grant a control context, and its
        # observation_id cannot drive input actions. `bsk sync` returns a short
        # context alias plus a top-level observation_id that click/fill require.
        proc, err = self._exec(["sync", *self._session_flags(), "--json"], timeout=12.0)
        if err or proc is None or proc.returncode != 0:
            message = _proc_error_message(proc, err, "bsk snapshot failed")
            data = _parse_json_output(proc.stdout) if proc is not None else None
            expired = self._session_expired_result(data, message)
            return expired or {"error": message}
        data = _parse_json_output(proc.stdout)
        response_error = _bsk_response_error(data)
        if response_error:
            expired = self._session_expired_result(data, response_error)
            return expired or {"error": response_error, "data": data}
        if isinstance(data, dict):
            url = str(data.get("url") or "").strip()
            nodes_key = next((key for key in ("nodes", "elements", "refs") if isinstance(data.get(key), list)), None)
            nodes = data.get(nodes_key, []) if nodes_key else []
            total = 0
            if not nodes:
                # BSK 0.6 returns VOM text (top-level "text" from `bsk snapshot`,
                # or nested observation.text from `bsk sync`) with @eN refs inline
                # instead of a nodes array. Parse those refs so click/fill can use them.
                nested = data.get("observation") if isinstance(data.get("observation"), dict) else {}
                vom_text = str(data.get("text") or data.get("vom") or nested.get("text") or "")
                parsed = _parse_vom_refs(vom_text, cap)
                if parsed:
                    nodes = parsed
                    reported = data.get("ref_count")
                    try:
                        total = int(reported) if reported is not None else len(parsed)
                    except (TypeError, ValueError):
                        total = len(parsed)
                    data["nodes"] = list(nodes)
                    data["returned_count"] = len(nodes)
                    data["truncated"] = total > cap
            else:
                total = len(nodes)
                nodes = nodes[:cap]
                if nodes_key:
                    data[nodes_key] = nodes
                    data["returned_count"] = len(nodes)
                    data["truncated"] = total > cap
        elif isinstance(data, list):
            total = len(data)
            data = data[:cap]
            nodes = data
            url = ""
        else:
            nodes = []
            url = ""
            total = 0
        labels: dict[int, str] = {}
        texts: dict[int, str] = {}
        refs: set[int] = set()
        for node in nodes:
            if not isinstance(node, dict):
                continue
            raw_ref = str(node.get("ref") or node.get("id") or "").lstrip("@eE")
            if not raw_ref.isdigit():
                continue
            ref_id = int(raw_ref)
            refs.add(ref_id)
            lbl = str(node.get("name") or node.get("label") or node.get("text") or "").strip()
            if lbl:
                labels[ref_id] = lbl[:160]
            observed_text = node.get("text")
            if (
                isinstance(observed_text, str)
                and observed_text.strip()
                and len(observed_text) <= _MAX_EXPECTED_TEXT_CHARS
            ):
                texts[ref_id] = observed_text
        with self._lock:
            self._snapshot_refs = refs
            self._ref_labels = labels
            self._ref_texts = texts
            if isinstance(data, dict):
                self._snapshot_context_id = str(data.get("context_id") or data.get("ctx") or "").strip()
                # Prefer the top-level observation_id (sync/step contract); the
                # nested observation.observation_id is a different capture id.
                self._snapshot_observation_id = str(data.get("observation_id") or "").strip()
            if url:
                self._active_tab_url = url
        return {
            "status": "snapshot", "driver": "bsk", "data": data if data is not None else proc.stdout[:4000],
            "returned_count": len(nodes), "total_count": total, "truncated": total > cap,
        }

    @_serialized
    def click(self, ref: Any) -> dict[str, Any]:
        raw_ref = str(ref or "").strip()
        if raw_ref.startswith("@e"):
            raw_ref = raw_ref[2:]
        elif raw_ref.startswith("@"):
            return action_rejected_result(
                "click", "Invalid ref; take a fresh snapshot and use one of its refs.",
                driver="bsk", target=ref, verification_level="validation_rejected",
            )
        if not raw_ref.isdigit() or int(raw_ref) < 1:
            return action_rejected_result(
                "click", "Invalid ref; take a fresh snapshot and use one of its refs.",
                driver="bsk", target=ref, verification_level="validation_rejected",
            )
        ref_id = int(raw_ref)
        target = f"@e{ref_id}"
        with self._lock:
            if ref_id not in self._snapshot_refs:
                return action_rejected_result(
                    "click", "Unknown or stale ref; take a fresh snapshot before acting.",
                    driver="bsk", target=target, verification_level="stale_observation",
                )
        # Preserve only the exact observed text as a precondition; never infer it from the label.
        control_flags = self._control_flags()
        with self._lock:
            expected_text = self._ref_texts.get(ref_id)
            self._snapshot_refs.clear()
            self._ref_labels.clear()
            self._ref_texts.clear()
            self._snapshot_context_id = ""
            self._snapshot_observation_id = ""
        cmd = ["click", *self._session_flags(), *control_flags, target]
        if expected_text is not None:
            expected = [{"target": target, "field": "text", "equals": expected_text}]
            cmd.extend(["--expect", json.dumps(expected, ensure_ascii=False)])
        cmd.append("--json")
        proc, err = self._exec(cmd, timeout=10.0)
        if err or proc is None or proc.returncode != 0:
            message = _proc_error_message(proc, err, "bsk click failed")
            data = _parse_json_output(proc.stdout) if proc is not None else None
            precondition = _precondition_rejection_result("click", target, data, message)
            expired = self._session_expired_result(data, message)
            return precondition or expired or _ambiguous_action_timeout("click", message, target) or action_unknown_result("click", message, driver="bsk", target=target)
        data = _parse_json_output(proc.stdout)
        precondition = _precondition_rejection_result("click", target, data)
        if precondition:
            return precondition
        response_error = _bsk_response_error(data)
        if response_error:
            expired = self._session_expired_result(data, response_error)
            return expired or {"error": response_error, "data": data}
        with self._lock:
            self._snapshot_refs.clear()
            self._ref_labels.clear()
            if isinstance(data, dict) and (data.get("url") or data.get("current_url")):
                self._active_tab_url = str(data.get("url") or data.get("current_url"))
        return _completed_action_result("click", target, data)

    @_serialized
    def fill(self, ref: Any, text: str) -> dict[str, Any]:
        raw_ref = str(ref or "").strip()
        if raw_ref.startswith("@e"):
            raw_ref = raw_ref[2:]
        elif raw_ref.startswith("@"):
            return action_rejected_result(
                "fill", "Invalid ref; take a fresh snapshot and use one of its refs.",
                driver="bsk", target=ref, verification_level="validation_rejected",
            )
        if not raw_ref.isdigit() or int(raw_ref) < 1:
            return action_rejected_result(
                "fill", "Invalid ref; take a fresh snapshot and use one of its refs.",
                driver="bsk", target=ref, verification_level="validation_rejected",
            )
        ref_id = int(raw_ref)
        target = f"@e{ref_id}"
        with self._lock:
            if ref_id not in self._snapshot_refs:
                return action_rejected_result(
                    "fill", "Unknown or stale ref; take a fresh snapshot before acting.",
                    driver="bsk", target=target, verification_level="stale_observation",
                )
        control_flags = self._control_flags()
        with self._lock:
            self._snapshot_refs.clear()
            self._ref_labels.clear()
            self._ref_texts.clear()
            self._snapshot_context_id = ""
            self._snapshot_observation_id = ""
        proc, err = self._exec(["fill", *self._session_flags(), *control_flags, "--value", str(text), target, "--json"], timeout=10.0)
        if err or proc is None or proc.returncode != 0:
            message = _proc_error_message(proc, err, "bsk fill failed")
            data = _parse_json_output(proc.stdout) if proc is not None else None
            expired = self._session_expired_result(data, message)
            return expired or _ambiguous_action_timeout("fill", message, target) or action_unknown_result("fill", message, driver="bsk", target=target)
        data = _parse_json_output(proc.stdout)
        response_error = _bsk_response_error(data)
        if response_error:
            expired = self._session_expired_result(data, response_error)
            return expired or {"error": response_error, "data": data}
        with self._lock:
            self._snapshot_refs.clear()
            self._ref_labels.clear()
            if isinstance(data, dict) and (data.get("url") or data.get("current_url")):
                self._active_tab_url = str(data.get("url") or data.get("current_url"))
        return _completed_action_result("fill", target, data)

    def _find_media_tab(self, site: str = "auto") -> Optional[dict[str, Any]]:
        listed = self.tabs()
        if "error" in listed:
            return listed
        tabs = [t for t in (listed.get("tabs") or []) if isinstance(t, dict)]
        want = str(site or "auto").strip().lower()
        domains = {
            "youtube": ("youtube.com", "youtu.be"),
            "spotify": ("open.spotify.com",),
            "auto": ("youtube.com", "youtu.be", "open.spotify.com"),
        }
        allowed = domains.get(want)
        if allowed is None:
            return None
        for tab in tabs:
            host = (urllib.parse.urlsplit(str(tab.get("url") or "")).hostname or "").lower().rstrip(".")
            if any(host == domain or host.endswith("." + domain) for domain in allowed):
                return tab
        # Audible-tab fallback is useful only for auto-detection. An explicit site
        # request must never select an unrelated page that merely happens to play audio.
        if want == "auto":
            for tab in tabs:
                if tab.get("audible"):
                    return tab
        return None

    @_serialized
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
        site = str(site or "auto").strip().lower()
        tab = self._find_media_tab(site=site)
        if isinstance(tab, dict) and "error" in tab:
            return tab
        target_tid = ""
        if tab is not None:
            target_tid, selection_error = self._ensure_tab_in_session(tab)
            if selection_error:
                expired = self._session_expired_result(None, selection_error)
                return expired or {"error": f"Unable to select media tab: {selection_error}"}
            with self._lock:
                self._active_tab_url = str(tab.get("url") or "").strip()
                self._ref_labels.clear()
                self._ref_texts.clear()
                self._snapshot_refs.clear()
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
                message = _proc_error_message(proc, err, "bsk same-tab navigate failed")
                data = _parse_json_output(proc.stdout) if proc is not None else None
                expired = self._session_expired_result(data, message)
                return expired or {"error": message}
            data = _parse_json_output(proc.stdout)
            if isinstance(data, dict) and (data.get("ok") is False or data.get("error")):
                message = str(data.get("error") or "bsk same-tab navigate failed")
                expired = self._session_expired_result(data, message)
                return expired or {"error": message, "data": data}
            with self._lock:
                self._active_tab_url = target_url
                self._ref_labels.clear()
                self._ref_texts.clear()
                self._snapshot_refs.clear()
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
            "if (p.action === 'next') { const b = document.querySelector(sel.next_button || '.ytp-next-button'); if (!b) return {ok: false, error: 'No next button found in tab.'}; b.click(); return {ok: true, action: 'next'}; } "
            "if (p.action === 'previous') { const b = document.querySelector(sel.prev_button || '.ytp-prev-button'); if (!b) return {ok: false, error: 'No previous button found in tab.'}; b.click(); return {ok: true, action: 'previous'}; } "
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
            message = _proc_error_message(proc, err, "bsk media evaluate failed")
            data = _parse_json_output(proc.stdout) if proc is not None else None
            expired = self._session_expired_result(data, message)
            return expired or {"error": message}
        data = _parse_json_output(proc.stdout)
        response_error = _bsk_response_error(data)
        if response_error:
            expired = self._session_expired_result(data, response_error)
            return expired or {"error": response_error, "driver": "bsk", "data": data}
        if not isinstance(data, dict):
            return {"error": "bsk media action returned no structured result.", "driver": "bsk", "raw": str(proc.stdout or "").strip()[:400]}
        with self._lock:
            self._ref_labels.clear()
            self._ref_texts.clear()
            self._snapshot_refs.clear()
            if data.get("url") or data.get("current_url"):
                self._active_tab_url = str(data.get("url") or data.get("current_url"))
        return {"driver": "bsk", **data}


BSK_DRIVER = BskLiveDriver()
