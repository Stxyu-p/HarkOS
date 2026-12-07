"""Hermes memory, call journal, conversation search, and stored thread reader for hark."""

from __future__ import annotations

import datetime as _dt
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any, Optional

_CORE_REF: Any = None


def bind_core(core_module: Any) -> None:
    global _CORE_REF
    _CORE_REF = core_module


def _core() -> Any:
    if _CORE_REF is not None:
        return _CORE_REF
    return sys.modules.get("hermes_hark_core") or sys.modules.get("hark_core")


def active_memory_provider_name() -> str:
    try:
        from hermes_cli.config import load_config_readonly
        return str(((load_config_readonly() or {}).get("memory") or {}).get("provider") or "").strip()
    except Exception:
        return ""


def builtin_memory(query: str) -> list[str]:
    words = {w for w in re.findall(r"[\u0E00-\u0E7F]{2,}|[a-z0-9]{3,}", query.lower())}
    hits: list[str] = []
    for fname in ("USER.md", "MEMORY.md"):
        path = _core()._home() / "memories" / fname
        try:
            entries = [e.strip() for e in path.read_text(encoding="utf-8").split("§") if e.strip()]
        except OSError:
            continue
        for entry in entries:
            low = entry.lower()
            if not words or any(w in low for w in words):
                hits.append(entry[:800])
    return hits[:12]


def _ensure_pkg_path() -> None:
    root = str(Path(__file__).resolve().parent)
    if root not in sys.path:
        sys.path.insert(0, root)


def _continuity_store_path() -> Path:
    core = _core()
    home = Path(core._home())
    if core._host().is_standalone():
        return home / "sessions.jsonl"
    return home / "hark" / "sessions.jsonl"


def continuity_store():
    """Return a CallContinuityStore scoped to the active profile/standalone home."""
    _ensure_pkg_path()
    from hark.agent.continuity import CallContinuityStore
    return CallContinuityStore(store_path=_continuity_store_path())


def recent_call_digests(limit: int = 3) -> list[dict[str, Any]]:
    try:
        return continuity_store().recent_digests(limit=limit)
    except Exception:
        return []


def build_continuity_context(limit: int = 3) -> str:
    try:
        core = _core()
        mode = core._host().mode()
        return continuity_store().build_call_context(limit=limit, mode=mode)
    except Exception:
        return ""


def _personal_phonetic_map() -> dict[str, str]:
    """Load personal Thai/English phonetic dictionary & aliases for MemCore query expansion."""
    try:
        core = _core()
        home = Path(core._home())
        candidates = [home / "dictionary.json", home / "hark" / "dictionary.json"]
        merged: dict[str, str] = {}
        for path in candidates:
            if not path.is_file():
                continue
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for bucket in ("phonetic_map", "aliases"):
                    sub = data.get(bucket)
                    if isinstance(sub, dict):
                        for k, v in sub.items():
                            ks, vs = str(k or "").strip(), str(v or "").strip()
                            if ks and vs:
                                merged[ks] = vs
        return merged
    except Exception:
        return {}


def expand_memory_query(query: str) -> str:
    """Expand Thai phonetic aliases before searching MemCore."""
    base = str(query or "").strip()
    if not base:
        return base
    pmap = _personal_phonetic_map()
    if not pmap:
        return base
    try:
        _ensure_pkg_path()
        from hark.plugins.trinity import expand_phonetic_query
        return expand_phonetic_query(base, pmap)
    except Exception:
        return base


def effective_memory_provider() -> str:
    """What this voice reads and writes: the setting, or the profile's own provider when set to auto."""
    core = _core()
    choice = str(core.load_settings().get("memory_provider") or "auto").strip().lower()
    if choice not in core.MEMORY_PROVIDERS:
        choice = "auto"
    if choice == "auto":
        return (core._active_memory_provider_name() or "native").lower()
    return choice


def memory_state() -> dict[str, Any]:
    core = _core()
    settings = core.load_settings()
    return {
        "hermes": core._active_memory_provider_name() or "native",
        "effective": core.effective_memory_provider(),
        "choice": settings.get("memory_provider") or "auto",
        "options": list(core.MEMORY_PROVIDERS),
        "project": settings.get("memory_project") or "default",
        "writable": core.effective_memory_provider() == "memcore",
    }


def _inventory_artifact(path: Path, label: str) -> dict[str, Any]:
    """Metadata only: never read local memory or continuity contents for the inventory."""
    item: dict[str, Any] = {"name": label, "present": False, "size_bytes": None}
    try:
        if path.is_symlink():
            item["blocked_symlink"] = True
            return item
        if path.is_file():
            item["present"] = True
            item["size_bytes"] = path.stat().st_size
    except OSError:
        item["unreadable"] = True
    return item


def _inventory_status(artifacts: list[dict[str, Any]]) -> str:
    if any(item.get("blocked_symlink") for item in artifacts):
        return "blocked_symlink"
    if any(item.get("unreadable") for item in artifacts):
        return "unreadable"
    return "present" if any(item["present"] for item in artifacts) else "not_found"


def memory_inventory() -> dict[str, Any]:
    """Read-only inventory of memory stores and only the capabilities HARK can verify."""
    core = _core()
    settings = core.load_settings()
    home = Path(core._home())
    provider = str(core.effective_memory_provider() or "native").strip().lower()
    call_journal = settings.get("call_journal", True) is not False
    _ensure_pkg_path()
    from hark.agent.continuity import DEFAULT_MAX_DIGESTS

    native_artifacts = [
        _inventory_artifact(home / "memories" / "MEMORY.md", "memories/MEMORY.md"),
        _inventory_artifact(home / "memories" / "USER.md", "memories/USER.md"),
    ]
    native_present = any(item["present"] for item in native_artifacts)
    stores: list[dict[str, Any]] = [{
        "id": "hermes-native",
        "name": "Hermes Native Memory",
        "provider": "native",
        "owner": "Hermes profile",
        "status": _inventory_status(native_artifacts),
        "storage": "Profile memory files",
        "artifacts": native_artifacts,
        "role": "Additive profile memory; it may remain active alongside an external provider.",
        "provider_capabilities": ["add", "patch", "remove"],
        "hark_capabilities": {
            "read": native_present,
            "write": False,
            "remove": False,
            "export": False,
            "delete": False,
        },
        "notes": "Native memory management is owned by Hermes. HARK does not expose its add/patch/remove controls yet.",
    }]

    continuity_path = _continuity_store_path()
    continuity_artifacts = [_inventory_artifact(continuity_path, "sessions.jsonl")]
    continuity_status = _inventory_status(continuity_artifacts)
    continuity_safe = continuity_status not in {"blocked_symlink", "unreadable"}
    stores.append({
        "id": "hark-continuity",
        "name": "HARK Call Continuity",
        "provider": "hark",
        "owner": "HARK profile",
        "status": continuity_status,
        "storage": "Profile-local sessions.jsonl",
        "artifacts": continuity_artifacts,
        "retention": {
            "policy": "max_items",
            "max_items": DEFAULT_MAX_DIGESTS,
            "expires_after_days": None,
        },
        "hark_capabilities": {
            "read": continuity_status == "present",
            "write": call_journal and continuity_safe,
            "export": continuity_safe,
            "delete": continuity_safe,
        },
        "notes": f"Count-bounded to {DEFAULT_MAX_DIGESTS} digests; no age-based expiration. Clearing local activity does not remove MemCore journal copies.",
    })

    events_path = home / "hark" / "events.jsonl"
    event_artifacts = [_inventory_artifact(events_path, "hark/events.jsonl")]
    event_status = _inventory_status(event_artifacts)
    events_safe = event_status not in {"blocked_symlink", "unreadable"}
    stores.append({
        "id": "hark-events",
        "name": "HARK Activity Metadata",
        "provider": "hark",
        "owner": "HARK profile",
        "status": event_status,
        "storage": "Profile-local hark/events.jsonl",
        "artifacts": event_artifacts,
        "hark_capabilities": {
            "read": event_status == "present",
            "write": events_safe,
            "export": events_safe,
            "delete": events_safe,
        },
        "notes": "Operational metadata only; event payloads and tool arguments are discarded.",
    })

    memcore_available = bool(shutil.which("memcore"))
    if provider == "memcore" or memcore_available or call_journal:
        stores.append({
            "id": "memcore",
            "name": "MemCore",
            "provider": "memcore",
            "owner": "MemCore store and project membership",
            "status": "cli_available" if memcore_available else "cli_missing",
            "storage": "MemCore-managed database",
            "namespaces": {
                "memory_project": str(settings.get("memory_project") or "default"),
                "journal_project": str(settings.get("journal_project") or "hark"),
            },
            "provider_capabilities": ["search", "remember", "supersede", "reject"],
            "engine_capabilities": ["disable", "restore", "maintenance_gc"],
            "hark_capabilities": {
                "search": memcore_available,
                "remember": memcore_available and provider == "memcore",
                "journal_write": memcore_available and call_journal,
                "export": False,
                "delete": False,
                "lifecycle_management": False,
            },
            "notes": "MemCore lifecycle operations are provider-governed. HARK does not yet expose them as management actions.",
        })

    if provider not in {"native", "builtin", "default", "none", "off", "memcore"}:
        stores.append({
            "id": f"external-provider:{provider}",
            "name": f"{provider} Memory Provider",
            "provider": provider,
            "owner": f"{provider} provider / Hermes profile",
            "status": "configured",
            "storage": "Provider-managed; location not inspected",
            "artifacts": [],
            "provider_capabilities": "unknown",
            "hark_capabilities": {
                "read": "delegated",
                "write": False,
                "forget": False,
                "delete": False,
                "export": False,
            },
            "notes": "HARK delegates provider-specific memory work to Hermes. Provider mutation capabilities have not been introspected.",
        })

    standalone = bool(core._host().is_standalone())
    stores.append({
        "id": "hermes-conversations",
        "name": "Hermes Conversation History",
        "provider": "hermes-session-db",
        "owner": "Hermes profile",
        "status": "unavailable_standalone" if standalone else "managed_externally",
        "storage": "Hermes SessionDB",
        "artifacts": [],
        "hark_capabilities": {
            "search": not standalone,
            "read": not standalone,
            "export": False,
            "delete": False,
        },
        "notes": (
            "Unavailable in Standalone mode; Hermes SessionDB is only accessible when hosted by Hermes."
            if standalone else
            "HARK can search/read through Hermes session APIs; export and deletion remain Hermes-managed."
        ),
    })

    return {
        "schema_version": 1,
        "effective_provider": provider,
        "stores": stores,
        "notice": "Read-only inventory. Capabilities describe verified HARK access separately from provider capabilities; no data was changed.",
    }


def recall_memory(query: str) -> dict[str, Any]:
    core = _core()
    query = str(query or "").strip()[:500]
    if not query:
        return {"error": "query is required"}
    name = core.effective_memory_provider()
    if name == "off":
        return {"note": "Memory is off for this voice."}
    out: dict[str, Any] = {"builtin": core._builtin_memory(query)}
    try:
        from agent.memory_provider import is_core_memory_provider
        external = bool(name) and not is_core_memory_provider(name)
    except Exception:
        external = bool(name) and name.lower() not in {"builtin", "default", "none", "built-in"}
    if external:
        hits = core._memcore_search(query) if name.lower() == "memcore" else None
        journal_project = str(core.load_settings().get("journal_project") or "")
        if hits is not None and journal_project and journal_project != str(core.load_settings().get("memory_project") or "default"):
            notes = core._memcore_search(query, limit=3, project=journal_project) or []
            hits = hits + [note for note in notes if note not in hits]
        if hits:
            out["memcore"] = hits
        elif hits is None:
            out["provider"] = name
        if "memcore" not in out:
            out["provider"] = name
            out["note"] = (f"This profile also uses {name} memory. If the notes here do not answer it, call "
                           "ask_hermes with: Search your memory for this and reply in one or two sentences: "
                           f"{query}")
    elif not out["builtin"]:
        out["note"] = "No matching memories."
    return out


def _memcore_plugin_settings() -> dict[str, Any]:
    """Read Hermes MemCore binding only when HARK is hosted by Hermes."""
    try:
        core = _core()
        if core is not None and core._host().is_standalone():
            return {}
    except Exception:
        pass
    try:
        from hermes_cli.config import load_config_readonly
        entries = (((load_config_readonly() or {}).get("plugins") or {}).get("entries") or {})
        settings = (entries.get("memcore") or {}).get("settings") or {}
        return settings if isinstance(settings, dict) else {}
    except Exception:
        return {}


def memcore_agent_name() -> str:
    raw = os.environ.get("MEMCORE_AGENT", "").strip()
    if raw:
        return raw
    name = str(_memcore_plugin_settings().get("agent_name") or "").strip()
    if name:
        return name
    try:
        if _core()._host().is_standalone():
            return "hark"
    except Exception:
        pass
    return "hermes"


def memcore_store_path() -> str:
    """Optional explicit store binding; never infer a machine-specific path."""
    raw = os.environ.get("MEMCORE_DB", "").strip()
    if raw:
        return str(Path(raw).expanduser().resolve())
    configured = str(_memcore_plugin_settings().get("store_path") or "").strip()
    return str(Path(configured).expanduser().resolve()) if configured else ""


def _memcore_cli(*args: str) -> Optional[subprocess.CompletedProcess]:
    """Run MemCore against the selected store, preserving its default when unset."""
    core = _core()
    db_path = memcore_store_path()
    prefix = ("--db", db_path) if db_path else ()
    return core._memcore_cli(*prefix, *args)


_READY_PROJECTS: set[tuple[str, str, str]] = set()


def ensure_project(name: str) -> bool:
    """Provision project, agent, and membership; cache readiness only after all succeed."""
    name = str(name or "").strip()
    if not name:
        return False
    agent = memcore_agent_name()
    store = memcore_store_path()
    key = (store, name, agent)
    if key in _READY_PROJECTS:
        return True
    created = _memcore_cli("project", "add", name)
    if memcore_error(created):
        return False
    registered = _memcore_cli("agent", "add", agent)
    if memcore_error(registered):
        return False
    member = _memcore_cli("member", "add", name, agent)
    if memcore_error(member):
        return False
    _READY_PROJECTS.add(key)
    return True


_MEMCORE_CACHE: dict[tuple[str, str, str, str, int], tuple[float, list[str]]] = {}
_MEMCORE_TTL = 30.0


def memcore_search(query: str, limit: int = 5, project: str = "") -> Optional[list[str]]:
    """Matching memories straight from the profile's MemCore store, or None when unavailable."""
    core = _core()
    project = project or str(core.load_settings().get("memory_project") or "default")
    expanded = expand_memory_query(query)
    agent = memcore_agent_name()
    store = memcore_store_path()
    safe_limit = max(1, int(limit))
    key = (store, project, agent, expanded.strip().lower(), safe_limit)
    hit = _MEMCORE_CACHE.get(key)
    if hit and time.time() - hit[0] < _MEMCORE_TTL:
        return hit[1]
    done = _memcore_cli(
        "search", expanded, "--project", project, "--limit", str(safe_limit), "--agent", agent
    )
    if done is None:
        return None
    if memcore_error(done):
        return []
    rows = [line.strip() for line in (done.stdout or "").splitlines() if line.strip()]
    found = [row for row in rows if not row.startswith("rank=")][:safe_limit]
    _MEMCORE_CACHE[key] = (time.time(), found)
    return found


def remember(text: str, kind: str = "") -> dict[str, Any]:
    """Save one durable fact through the profile's own memory provider (MemCore here)."""
    core = _core()
    text = re.sub(r"\s+", " ", str(text or "")).strip()[:2000]
    if not text:
        return {"error": "text is required"}
    name = core.effective_memory_provider()
    if name != "memcore":
        return {"error": f"Memory is set to {name}; switch it to memcore to save memories."}
    project = str(core.load_settings().get("memory_project") or "default")
    agent = memcore_agent_name()
    args = ["remember", text, "--project", project, "--agent", agent]
    kind = str(kind or "").strip().lower()
    if kind in ("fact", "decision", "preference", "note", "lesson"):
        args += ["--type", kind]
    if not ensure_project(project):
        return {"error": "MemCore project or agent membership could not be provisioned; retry later."}
    done = _memcore_cli(*args)
    failed = memcore_error(done)
    if failed:
        return {"error": core._clip(failed, 300)}
    clear_memcore_cache()
    found = re.search(r"mem-[0-9a-f]{12}", done.stdout or "")
    return {"status": "saved", "id": found.group(0) if found else "", "provider": "memcore"}


def memcore_cli(*args: str) -> Optional[subprocess.CompletedProcess]:
    exe = shutil.which("memcore")
    if not exe:
        return None
    try:
        return subprocess.run([exe, *args], capture_output=True, text=True, timeout=8,
                              stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None


def memcore_error(done: Optional[subprocess.CompletedProcess]) -> str:
    """MemCore may report an error on stdout and still exit zero."""
    if done is None:
        return "The memcore command is not available on this machine."
    output = ((done.stdout or "") + (done.stderr or "")).strip()
    if done.returncode != 0 or output.startswith("error:"):
        return output[:300] or "MemCore refused the operation."
    return ""


def clear_memcore_cache() -> None:
    """Clear process-local recall results after a durable write."""
    _MEMCORE_CACHE.clear()


def trim_event_log(path: Path, max_bytes: int = 2_000_000, keep: int = 5000) -> bool:
    """Keep the newest lines once the log passes max_bytes, so a long-lived profile stays cheap."""
    try:
        if path.stat().st_size <= max_bytes:
            return False
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()[-keep:]
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return True
    except OSError:
        return False


def journal_state(limit: int = 6) -> dict[str, Any]:
    """What the last call left behind: jobs still running, and jobs that finished while away."""
    core = _core()
    settings = core.load_settings()
    window = int(settings.get("journal_window_minutes") or 10)
    if not settings.get("call_journal", True):
        return {"window_minutes": 0, "running": [], "finished": []}
    path = core._home() / "hark" / "events.jsonl"
    if path.is_symlink():
        return {"window_minutes": window, "running": [], "finished": []}
    from hark_privacy import sanitize_event_log
    try:
        sanitize_event_log(path)
    except OSError:
        pass
    if not path.exists():
        return {"window_minutes": window, "running": [], "finished": []}
    jobs: dict[str, dict[str, Any]] = {}
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[-500:]:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        job, event = str(row.get("job") or ""), row.get("event")
        if not job or event not in ("job.start", "job.end"):
            continue
        if event == "job.start":
            jobs[job] = {
                "job": job,
                "session": str(row.get("session") or ""),
                "request": "Task details are not stored in the activity log",
                "started": str(row.get("ts") or ""),
            }
        elif job in jobs:
            jobs[job]["status"] = str(row.get("status") or "complete")
    now = _dt.datetime.now().astimezone()
    running, finished = [], []
    for entry in jobs.values():
        try:
            minutes = (now - _dt.datetime.fromisoformat(entry["started"])).total_seconds() / 60
        except ValueError:
            continue
        if minutes > window:
            continue
        entry["minutes_ago"] = max(0, round(minutes))
        (finished if entry.get("status") else running).append(entry)
    newest = lambda rows: sorted(rows, key=lambda r: r["started"], reverse=True)[:limit]
    return {"window_minutes": window, "running": newest(running), "finished": newest(finished)}


def journal_note(payload: dict[str, Any]) -> dict[str, Any]:
    """One line into the journal project when a call ends, so the next call is not a blank start."""
    core = _core()
    settings = core.load_settings()
    if not settings.get("call_journal", True):
        return {"status": "off"}
    asked = [str(x)[:160] for x in (payload.get("asked") or []) if str(x).strip()][:5]
    running = [str(x)[:160] for x in (payload.get("running") or []) if str(x).strip()][:5]
    if not asked and not running:
        return {"status": "nothing to note"}
    bits = []
    if asked:
        bits.append("asked " + " | ".join(asked))
    if running:
        bits.append("still running " + " | ".join(running))
    text = f"hark call {_dt.datetime.now().astimezone():%Y-%m-%d %H:%M} — " + "; ".join(bits)
    # Persist a never-expiring Call Digest in CallContinuityStore alongside MemCore journal.
    try:
        continuity_store().record_digest(
            summary=str(payload.get("summary") or "; ".join(bits))[:1200],
            open_tasks=running,
            files_touched=[str(x)[:200] for x in (payload.get("files_touched") or []) if str(x).strip()][:12],
            tools_used=[str(x)[:80] for x in (payload.get("tools_used") or []) if str(x).strip()][:12],
            mode=core._host().mode(),
        )
    except Exception:
        pass
    project = str(settings.get("journal_project") or "hark")
    if not ensure_project(project):
        return {"status": "refused", "detail": "MemCore project or agent membership could not be provisioned."}
    done = _memcore_cli("remember", text, "--project", project, "--agent", memcore_agent_name(), "--type", "note")
    failed = memcore_error(done)
    if failed:
        return {"status": "refused", "detail": core._clip(failed, 200)}
    clear_memcore_cache()
    return {"status": "saved"}


def search_conversations(query: str, sort: str = "relevance") -> dict[str, Any]:
    core = _core()
    from tools.registry import discover_builtin_tools, registry
    if registry.get_entry("session_search") is None:
        discover_builtin_tools()
    args: dict[str, Any] = {"query": str(query or "")[:300], "limit": 5}
    if sort in ("newest", "oldest"):
        args["sort"] = sort
    raw = registry.dispatch("session_search", args)
    try:
        return {"results": json.loads(raw) if isinstance(raw, str) else raw}
    except ValueError:
        return {"results": core._clip(raw)}


def read_stored_thread(session_id: str, limit: int = 8) -> dict[str, Any]:
    session_id = str(session_id or "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_.:\-]{1,128}", session_id):
        return {"error": "invalid thread id"}
    from hermes_state import SessionDB
    db = SessionDB()
    try:
        row = db.get_session(session_id)
        if not row:
            return {"error": "No thread with that id in this profile."}
        msgs = db.get_messages(session_id, limit=max(1, min(int(limit or 8), 30)) * 3, latest=True,
                               include_ancestors=True)
    finally:
        db.close()
    return {"thread_id": session_id, "title": row.get("title") or "", "source": row.get("source") or "",
            "messages": condense_messages(msgs, limit)}


def condense_messages(msgs: list[dict[str, Any]], limit: int = 8) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for m in msgs:
        role = str(m.get("role") or "")
        if role == "tool":
            name = str(m.get("name") or m.get("tool_name") or "tool")
            out.append({"role": "tool", "text": f"[{name} finished]"})
            continue
        if role not in ("user", "assistant"):
            continue
        content = m.get("text") if m.get("text") is not None else m.get("content")
        if isinstance(content, list):
            content = " ".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
        text = re.sub(r"\s+", " ", str(content or "")).strip()
        calls = m.get("tool_calls")
        if not text and calls:
            names = [str((c.get("function") or {}).get("name") or "") for c in calls if isinstance(c, dict)]
            text = "[calling " + ", ".join(n for n in names if n) + "]"
        if text:
            out.append({"role": role, "text": text[:900]})
    return out[-max(1, min(int(limit or 8), 30)):]
