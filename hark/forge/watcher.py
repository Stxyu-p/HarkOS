"""Watch & Learn v1 — Privacy-Safe Semantic Transition Capture & Routine Compiler.

Hard privacy invariants:
- ZERO global keyboard hooks, ZERO keystroke capture, ZERO password/credential scraping.
- Captures ONLY semantic foreground-app transitions and active browser tab URLs (when a browser
  window is focused), strictly stripping ``#fragments``, ``user:pass@`` authority credentials,
  and sensitive query parameters before compiling deterministically (<50ms) into a Forge routine.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any, Callable, Optional
import urllib.parse

from hark.agent.evolve import _redact_text
from hark.forge.evolver import ForgeEvolver
from hark.forge.store import FORGE_STORE, ForgeStore

_BROWSER_PROCS = frozenset({"chrome", "msedge", "firefox", "brave", "opera", "vivaldi", "arc"})
_PROC_TO_APP: dict[str, str] = {
    "code": "vscode",
    "vscode": "vscode",
    "spotify": "spotify",
    "obsidian": "obsidian",
    "notepad": "notepad",
    "windowsterminal": "terminal",
    "wt": "terminal",
    "discord": "discord",
    "line": "line",
    "notion": "notion",
    "explorer": "explorer",
    "chrome": "chrome",
    "msedge": "edge",
    "firefox": "firefox",
}
_SENSITIVE_QPARAM_RE = re.compile(
    r"(?:token|key|secret|auth|code|state|session|jwt|pass|pwd|sig|cred|cookie|oauth)",
    re.IGNORECASE,
)


def scrub_watch_url(raw_url: str) -> str:
    """Strip credentials, #fragments, and sensitive query params from observed http(s) URLs."""
    text = str(raw_url or "").strip()
    if not text:
        return ""
    try:
        parts = urllib.parse.urlsplit(text)
    except ValueError:
        return ""
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https") or not parts.hostname:
        return ""
    host = parts.hostname.lower()
    netloc = f"{host}:{parts.port}" if parts.port else host
    kept_q: list[tuple[str, str]] = []
    if parts.query:
        for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=False):
            if _SENSITIVE_QPARAM_RE.search(k):
                continue
            kept_q.append((k, _redact_text(v, 80)))
    clean_query = urllib.parse.urlencode(kept_q)
    # Fragment is ALWAYS dropped to prevent #access_token=... leaks.
    return urllib.parse.urlunsplit((scheme, netloc, parts.path or "/", clean_query, ""))


def _slugify(name: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "_", str(name or "").strip().lower()).strip("_")
    if len(base) < 2:
        base = f"routine_{int(time.time()) % 100000}"
    return base[:48]


def _default_window_probe() -> dict[str, str]:
    try:
        from hark.tools.desktop import active_window
        info = active_window()
        return {
            "process": str(info.get("process") or info.get("app") or "").strip(),
            "title": str(info.get("title") or "").strip(),
        }
    except Exception:
        return {"process": "", "title": ""}


def _default_tab_probe() -> str:
    try:
        from hark.tools.bsk_driver import BSK_DRIVER
        if not BSK_DRIVER.available(timeout=0.5):
            return ""
        listed = BSK_DRIVER.tabs()
        tabs = listed.get("tabs") if isinstance(listed, dict) else []
        for tab in (tabs or []):
            if isinstance(tab, dict) and (tab.get("active") or tab.get("focused")):
                return str(tab.get("url") or "")
        if tabs and isinstance(tabs[0], dict):
            return str(tabs[0].get("url") or "")
    except Exception:
        pass
    return ""


class WatchLearner:
    """Bounded semantic transition observer compiling observed workflows into Forge routines."""

    def __init__(
        self,
        *,
        window_probe: Optional[Callable[[], dict[str, str]]] = None,
        tab_probe: Optional[Callable[[], str]] = None,
        poll_interval_s: float = 2.0,
        max_duration_s: float = 120.0,
        max_transitions: int = 40,
    ) -> None:
        self._window_probe = window_probe or _default_window_probe
        self._tab_probe = tab_probe or _default_tab_probe
        self._poll_s = max(0.05, float(poll_interval_s))
        self._max_dur = max(1.0, float(max_duration_s))
        self._max_steps = max(2, int(max_transitions))
        self._lock = threading.Lock()
        self._stop_ev = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._active = False
        self._name = ""
        self._trigger = ""
        self._store: Optional[ForgeStore] = None
        self._events: list[dict[str, Any]] = []
        self._last_sig = ""
        self._started_at = 0.0

    def status(self) -> dict[str, Any]:
        with self._lock:
            return {
                "watching": self._active,
                "name": self._name,
                "trigger": self._trigger,
                "step_count": len(self._events),
                "elapsed_s": round(time.monotonic() - self._started_at, 1) if self._active else 0.0,
            }

    def start(self, *, name: str = "custom_routine", trigger: str = "", store: Optional[ForgeStore] = None) -> dict[str, Any]:
        with self._lock:
            if self._active:
                return {"status": "already_watching", "name": self._name, "step_count": len(self._events)}
            self._active = True
            self._name = str(name or "custom_routine").strip()[:80]
            self._trigger = str(trigger or name or "").strip()[:80]
            self._store = store or FORGE_STORE
            self._events = []
            self._last_sig = ""
            self._started_at = time.monotonic()
            self._stop_ev.clear()
            self._thread = threading.Thread(target=self._poll_loop, name="hark-watch-learn", daemon=True)
            self._thread.start()
        return {"status": "watching", "name": self._name, "trigger": self._trigger}

    def _capture_once(self) -> None:
        win = self._window_probe() or {}
        proc_raw = str(win.get("process") or "").strip().lower().removesuffix(".exe")
        title = _redact_text(win.get("title") or "", 140)
        url = ""
        if proc_raw in _BROWSER_PROCS:
            url = scrub_watch_url(self._tab_probe() or "")
        sig = f"{proc_raw}|{url}" if url else f"{proc_raw}|{title[:40]}"
        if not proc_raw and not url:
            return
        with self._lock:
            if sig == self._last_sig:
                return
            self._last_sig = sig
            self._events.append({"process": proc_raw, "title": title, "url": url, "ts": time.monotonic()})

    def _poll_loop(self) -> None:
        deadline = self._started_at + self._max_dur
        while not self._stop_ev.is_set() and time.monotonic() < deadline:
            try:
                self._capture_once()
            except Exception:
                pass
            with self._lock:
                if len(self._events) >= self._max_steps:
                    break
            self._stop_ev.wait(timeout=self._poll_s)
        with self._lock:
            self._active = False

    @staticmethod
    def compile_transitions(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Compile deduplicated semantic transitions deterministically (<50ms) into Forge routine steps."""
        steps: list[dict[str, Any]] = []
        seen_steps: list[tuple[str, str]] = []
        for ev in events:
            url = str(ev.get("url") or "").strip()
            proc = str(ev.get("process") or "").strip().lower()
            if url:
                sig = ("browser", url)
                if not seen_steps or seen_steps[-1] != sig:
                    steps.append({"tool": "browser", "args": {"action": "open", "url": url}})
                    seen_steps.append(sig)
                continue
            app_id = _PROC_TO_APP.get(proc)
            if app_id:
                sig = ("act", app_id)
                if not seen_steps or seen_steps[-1] != sig:
                    steps.append({"tool": "act", "args": {"action": "open", "kind": "app", "target": app_id}})
                    seen_steps.append(sig)
        return steps[:20]

    def stop(self) -> dict[str, Any]:
        self._stop_ev.set()
        thr = None
        with self._lock:
            thr = self._thread
            self._active = False
        if thr is not None and thr.is_alive():
            thr.join(timeout=2.0)

        with self._lock:
            events = list(self._events)
            name = self._name or "custom_routine"
            trigger = self._trigger or name
            store = self._store or FORGE_STORE
            self._events = []

        steps = self.compile_transitions(events)
        if not steps:
            return {"ok": False, "status": "empty", "error": "No reproducible app or browser transitions captured."}

        rid = _slugify(name)
        triggers = list(dict.fromkeys([t for t in (trigger, name, rid.replace("_", " ")) if t]))
        candidate = {
            "id": rid,
            "kind": "routine",
            "name": name,
            "description": f"Watch & Learn routine with {len(steps)} captured steps.",
            "triggers": triggers,
            "mutating": False,
            "tier": 0,
            "spec": {"steps": steps},
            "smoke_input": {},
        }
        saved = ForgeEvolver(store).create_or_update(candidate, force_new=True)
        if not saved.get("ok"):
            return saved
        return {"ok": True, "status": "saved", "captured_steps": len(steps), "item": saved["item"]}


WATCH_LEARNER = WatchLearner()
