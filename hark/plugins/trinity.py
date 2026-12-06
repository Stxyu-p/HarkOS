"""Auto-Detected, Toggleable, Fail-Open Global Agent Trinity Bridge for hark v3.

Connects hark to locally installed Trinity CLIs when present:
  - skill-proof (SkillProofBridge)
  - trimtok     (TrimtokBridge with strict fail-open + Fault Polarity Preservation)
  - memcore     (MemCoreBridge with Thai phonetic alias expansion)

Zero errors when any or all CLIs are absent on a clean machine.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from typing import Any, Callable, Optional

_FAULT_LINE_RE = re.compile(
    r"(Traceback \(most recent call last\)|^\s*(?:[A-Za-z_]*Error|Exception|FAILED|ERROR|CRITICAL|FATAL)\b|"
    r"AssertionError|PermissionError|ModuleNotFoundError|SyntaxError|exit code [1-9])",
    re.IGNORECASE | re.MULTILINE,
)

RunnerFn = Callable[..., subprocess.CompletedProcess[str]]


def _run_cli(
    argv: list[str],
    *,
    input_text: Optional[str] = None,
    guard_ms: int = 1500,
    runner: Optional[RunnerFn] = None,
) -> tuple[Optional[subprocess.CompletedProcess[str]], Optional[str], float]:
    fn = runner or subprocess.run
    timeout_s = max(0.05, float(guard_ms) / 1000.0)
    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")
    t0 = time.monotonic()
    try:
        proc = fn(
            argv,
            input=input_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            stdin=subprocess.DEVNULL if input_text is None else None,
            env=env,
        )
        return proc, None, round((time.monotonic() - t0) * 1000.0, 1)
    except subprocess.TimeoutExpired:
        return None, "timeout", round((time.monotonic() - t0) * 1000.0, 1)
    except OSError as exc:
        return None, f"os_error: {exc}", round((time.monotonic() - t0) * 1000.0, 1)


def _parse_json_maybe(raw: str) -> Any:
    text = (raw or "").strip()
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


class SkillProofBridge:
    """Fail-open bridge to ``skill-proof`` CLI."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        binary: Optional[str] = None,
        runner: Optional[RunnerFn] = None,
    ) -> None:
        self.enabled = bool(enabled)
        self._binary_override = binary
        self._runner = runner

    def binary_path(self) -> Optional[str]:
        return self._binary_override if self._binary_override is not None else shutil.which("skill-proof")

    def available(self) -> bool:
        return bool(self.binary_path())

    def select_skill(self, goal: str, guard_ms: int = 1500, limit: int = 3) -> dict[str, Any]:
        exe = self.binary_path()
        if not self.enabled or not exe or not str(goal or "").strip():
            return {"ok": False, "available": bool(exe), "enabled": self.enabled, "selected": None, "candidates": []}
        argv = [exe, "select", "--json", "--limit", str(max(1, int(limit))), str(goal).strip()]
        proc, err, ms = _run_cli(argv, guard_ms=guard_ms, runner=self._runner)
        if err or proc is None or proc.returncode != 0:
            return {"ok": False, "available": True, "selected": None, "candidates": [],
                    "reason": err or f"exit_{proc.returncode if proc else -1}", "elapsed_ms": ms}
        data = _parse_json_maybe(proc.stdout)
        selected = data.get("selected") if isinstance(data, dict) else None
        candidates = data.get("candidates", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        return {"ok": True, "available": True, "selected": selected, "candidates": candidates, "raw": data, "elapsed_ms": ms}

    def evolve_queue(self, limit: int = 20, guard_ms: int = 2000) -> dict[str, Any]:
        exe = self.binary_path()
        if not self.enabled or not exe:
            return {"ok": False, "available": bool(exe), "enabled": self.enabled, "items": []}
        argv = [exe, "evolve", "queue", "--json", "--limit", str(max(1, int(limit)))]
        proc, err, ms = _run_cli(argv, guard_ms=guard_ms, runner=self._runner)
        if err or proc is None or proc.returncode != 0:
            return {"ok": False, "available": True, "items": [], "reason": err or "failed", "elapsed_ms": ms}
        data = _parse_json_maybe(proc.stdout)
        items = data.get("tickets", data.get("items", [])) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        return {"ok": True, "available": True, "items": items, "raw": data, "elapsed_ms": ms}

    def evolve_digest(self, limit: int = 20, guard_ms: int = 2000) -> dict[str, Any]:
        exe = self.binary_path()
        if not self.enabled or not exe:
            return {"ok": False, "available": bool(exe), "enabled": self.enabled, "digest": None}
        argv = [exe, "evolve", "digest", "--json", "--limit", str(max(1, int(limit)))]
        proc, err, ms = _run_cli(argv, guard_ms=guard_ms, runner=self._runner)
        if err or proc is None or proc.returncode != 0:
            return {"ok": False, "available": True, "digest": None, "reason": err or "failed", "elapsed_ms": ms}
        data = _parse_json_maybe(proc.stdout)
        return {"ok": True, "available": True, "digest": data if data is not None else proc.stdout.strip(), "elapsed_ms": ms}


def _extract_fault_lines(text: str) -> list[str]:
    """Return critical error/traceback lines that must never be dropped during folding."""
    lines = text.splitlines()
    faults: list[str] = []
    in_tb = False
    for line in lines:
        if "Traceback (most recent call last)" in line:
            in_tb = True
            faults.append(line)
            continue
        if in_tb:
            faults.append(line)
            if line and not line.startswith((" ", "\t")) and ":" in line:
                in_tb = False
            continue
        if _FAULT_LINE_RE.search(line):
            faults.append(line)
    return faults


class TrimtokBridge:
    """Strict fail-open Trimtok compressor with Fault Polarity Preservation."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        binary: Optional[str] = None,
        runner: Optional[RunnerFn] = None,
    ) -> None:
        self.enabled = bool(enabled)
        self._binary_override = binary
        self._runner = runner

    def binary_path(self) -> Optional[str]:
        return self._binary_override if self._binary_override is not None else shutil.which("trimtok")

    def available(self) -> bool:
        return bool(self.binary_path())

    def compress_output(
        self,
        text: str,
        kind: str = "terminal",
        guard_ms: int = 1200,
        min_chars: int = 600,
    ) -> dict[str, Any]:
        raw = str(text or "")
        exe = self.binary_path()
        if not self.enabled or not exe:
            return {"text": raw, "compressed": False, "reason": "disabled" if not self.enabled else "unavailable"}
        if len(raw) < int(min_chars):
            return {"text": raw, "compressed": False, "reason": "below_min_chars"}

        mode_flag = ["--tool", "hark"] if str(kind).lower() == "tool" else ["--command", "win_run"]
        argv = [exe, "compress", *mode_flag, "--min-chars", str(int(min_chars)), "-"]
        proc, err, ms = _run_cli(argv, input_text=raw, guard_ms=guard_ms, runner=self._runner)
        if err or proc is None or proc.returncode != 0 or not (proc.stdout or "").strip():
            # Strict fail-open under deadline or CLI error
            return {
                "text": raw,
                "compressed": False,
                "fail_open": True,
                "reason": err or f"exit_{proc.returncode if proc else -1}",
                "elapsed_ms": ms,
            }

        folded = proc.stdout
        # Fault Polarity Preservation: never drop errors/tracebacks present in input!
        faults = _extract_fault_lines(raw)
        missing_faults = [ln for ln in faults if ln.strip() and ln.strip() not in folded]
        if missing_faults:
            preserved_block = "\n".join(missing_faults[-30:])
            candidate = folded.rstrip() + "\n[fault-preserved]\n" + preserved_block
            if len(candidate) >= len(raw):
                return {
                    "text": raw,
                    "compressed": False,
                    "fault_preserved": True,
                    "reason": "fault_polarity_fallback",
                    "elapsed_ms": ms,
                }
            folded = candidate

        return {
            "text": folded,
            "compressed": len(folded) < len(raw),
            "orig_chars": len(raw),
            "new_chars": len(folded),
            "fault_preserved": bool(missing_faults),
            "elapsed_ms": ms,
        }


def expand_phonetic_query(query: str, dictionary: Optional[dict[str, str]] = None) -> str:
    """Expand Thai phonetic aliases / personal dictionary terms before MemCore FTS5 search."""
    base = str(query or "").strip()
    if not base or not dictionary:
        return base
    extras: list[str] = []
    low = base.lower()
    for spoken, canonical in dictionary.items():
        s = str(spoken or "").strip()
        c = str(canonical or "").strip()
        if not s or not c:
            continue
        if s.lower() in low and c.lower() not in low and c not in extras:
            extras.append(c)
    return f"{base} {' '.join(extras)}".strip() if extras else base


class MemCoreBridge:
    """Fail-open bridge to ``memcore`` CLI with dictionary query expansion."""

    def __init__(
        self,
        *,
        enabled: bool = True,
        binary: Optional[str] = None,
        runner: Optional[RunnerFn] = None,
    ) -> None:
        self.enabled = bool(enabled)
        self._binary_override = binary
        self._runner = runner

    def binary_path(self) -> Optional[str]:
        return self._binary_override if self._binary_override is not None else shutil.which("memcore")

    def available(self) -> bool:
        return bool(self.binary_path())

    def search_with_expansion(
        self,
        query: str,
        dictionary: Optional[dict[str, str]] = None,
        project: str = "hark",
        limit: int = 8,
        guard_ms: int = 1500,
    ) -> dict[str, Any]:
        expanded = expand_phonetic_query(query, dictionary)
        exe = self.binary_path()
        if not self.enabled or not exe or not expanded:
            return {"ok": False, "available": bool(exe), "enabled": self.enabled,
                    "query": query, "expanded_query": expanded, "results": []}
        argv = [exe, "search", "--project", project, "--limit", str(max(1, int(limit))), expanded]
        proc, err, ms = _run_cli(argv, guard_ms=guard_ms, runner=self._runner)
        if err or proc is None or proc.returncode != 0:
            return {"ok": False, "available": True, "query": query, "expanded_query": expanded,
                    "results": [], "reason": err or "failed", "elapsed_ms": ms}
        data = _parse_json_maybe(proc.stdout)
        results = data if isinstance(data, list) else (
            data.get("results", []) if isinstance(data, dict) else [ln for ln in proc.stdout.splitlines() if ln.strip()]
        )
        return {"ok": True, "available": True, "query": query, "expanded_query": expanded,
                "results": results, "elapsed_ms": ms}

    def remember_governed(
        self,
        text: str,
        kind: str = "fact",
        project: str = "hark",
        when_to_use: str = "",
        guard_ms: int = 2000,
    ) -> dict[str, Any]:
        exe = self.binary_path()
        if not self.enabled or not exe or not str(text or "").strip():
            return {"ok": False, "available": bool(exe), "enabled": self.enabled}
        argv = [exe, "remember", "--project", project, "--type", str(kind or "fact")]
        if when_to_use:
            argv.extend(["--when-to-use", str(when_to_use)])
        argv.append(str(text).strip())
        proc, err, ms = _run_cli(argv, guard_ms=guard_ms, runner=self._runner)
        if err or proc is None or proc.returncode != 0:
            return {"ok": False, "available": True, "reason": err or "failed",
                    "stderr": (proc.stderr if proc else "")[:300], "elapsed_ms": ms}
        return {"ok": True, "available": True, "output": proc.stdout.strip(), "elapsed_ms": ms}

    def pre_tool_lessons(
        self,
        tool_name: str,
        query: str = "",
        *,
        project: str = "hark",
        dictionary: Optional[dict[str, str]] = None,
        limit: int = 5,
        guard_ms: int = 1500,
    ) -> dict[str, Any]:
        combined = f"{tool_name} {query}".strip()
        return self.search_with_expansion(combined, dictionary=dictionary, project=project, limit=limit, guard_ms=guard_ms)


def trinity_status(
    enabled: Optional[dict[str, bool]] = None,
    *,
    which_fn: Callable[[str], Optional[str]] = shutil.which,
) -> dict[str, Any]:
    """Return availability & enabled state of all 3 Trinity tools for the Plugins UI."""
    flags = enabled or {}
    mapping = (("skill_proof", "skill-proof"), ("trimtok", "trimtok"), ("memcore", "memcore"))
    status: dict[str, Any] = {}
    any_avail = False
    for key, cli in mapping:
        path = which_fn(cli)
        avail = bool(path)
        any_avail = any_avail or avail
        status[key] = {
            "available": avail,
            "enabled": bool(flags.get(key, True)) and avail,
            "configured_enabled": bool(flags.get(key, True)),
            "binary": path,
        }
    status["any_available"] = any_avail
    return status
