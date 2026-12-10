"""Native Windows CLI Runner (win_run) with deterministic Tier classification."""

from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import subprocess
import time
from typing import Any, Optional

DEFAULT_TIMEOUT_S = 25.0
MAX_TIMEOUT_S = 120.0
DEFAULT_MAX_OUTPUT = 12_000

# Destructive / privilege / package / registry / remote-mutation patterns -> Tier 4 Click-Only!
_TIER4_PATTERNS = (
    re.compile(r"(?:^|[;&|\s])(rm|del|erase|rmdir|rd)\s+", re.IGNORECASE),
    re.compile(r"(?:^|[;&|\s])(remove-item|clear-content|format-volume|diskpart)\b", re.IGNORECASE),
    re.compile(r"\bgit\s+(push|reset\s+--hard|clean\s+-[a-z]*f|branch\s+-D|rebase\b|force)\b", re.IGNORECASE),
    re.compile(r"\b(pip|pip3|uv\s+pip)\s+(install|uninstall)\b", re.IGNORECASE),
    re.compile(r"\b(npm|pnpm|yarn)\s+(install|uninstall|publish)\b", re.IGNORECASE),
    re.compile(r"(?:^|[;&|\s])(winget|choco|scoop|reg|regedit|bcdedit|takeown|icacls)\b", re.IGNORECASE),
    re.compile(r"\b(set-executionpolicy|stop-process|taskkill|shutdown|restart-computer|sc\s+delete)\b", re.IGNORECASE),
    re.compile(r"\b(invoke-expression|iex)\b|\|\s*(sh|bash|powershell|pwsh|iex)\b", re.IGNORECASE),
    re.compile(r"\bpowershell(?:\.exe)?\s+.*-(enc|encodedcommand)\b", re.IGNORECASE),
)

# Output redirection or shell-level mutation operators prevent Tier 0/1 classification.
_WRITE_OPS_RE = re.compile(r"(?:>>?|\b(?:out-file|set-content|add-content|new-item|move-item|copy-item|rename-item)\b)", re.IGNORECASE)
_CHAIN_RE = re.compile(r"[;&|]")

# Tier 0 pure read-only inspection commands
_TIER0_PATTERNS = (
    re.compile(r"^\s*git\s+(status|diff|log|show|rev-parse|branch(\s+(-a|--all|-v|--list|--show-current))?)\b", re.IGNORECASE),
    re.compile(r"^\s*(get-childitem|gci|dir|ls|tasklist|where(\.exe)?|whoami|hostname|pwd|get-location|get-process)\b", re.IGNORECASE),
    re.compile(r"^\s*(python|python3|py|node|git|pytest)\s+(--version|-v|-V)\s*$", re.IGNORECASE),
)

# Tier 1 safe local verification / test / check commands
_TIER1_PATTERNS = (
    re.compile(r"^\s*(pytest|python\s+-m\s+pytest|py\s+-m\s+pytest)\b", re.IGNORECASE),
    re.compile(r"^\s*python\s+scripts[\\/]build\.py\s+--check\b", re.IGNORECASE),
    re.compile(r"^\s*node\s+--check\b", re.IGNORECASE),
    re.compile(r"^\s*(ruff\s+check|mypy|flake8|python\s+-m\s+py_compile)\b", re.IGNORECASE),
)

_SECRET_CMD_RE = re.compile(
    r"(\.env(\.[a-z0-9_-]+)?|[\\/]\.ssh[\\/]|[\\/]\.gnupg[\\/]|[\\/]\.aws[\\/]|keys\.json|login\s+data|\.(pem|key|pfx)\b)",
    re.IGNORECASE,
)


def classify_shell_tier(cmd: str) -> int:
    """Deterministic Tier 0..4 classification for shell commands.

    Tier 4 (Click-Only) always wins over lower tiers if any destructive pattern appears.
    """
    text = str(cmd or "").strip()
    if not text:
        return 2

    # Hard Tier 4 check ALWAYS runs first (never downgraded by external policy).
    for rx in _TIER4_PATTERNS:
        if rx.search(text):
            return 4

    # Delegate to hark.core.policy if available, taking max with our Tier 4 floor.
    try:
        from hark.core import policy as _policy  # type: ignore[import-not-found]
        fn = getattr(_policy, "classify_shell_tier", None)
        if callable(fn):
            return max(0, min(4, int(fn(text))))
    except Exception:
        pass

    if _WRITE_OPS_RE.search(text) or _CHAIN_RE.search(text):
        return 2

    for rx in _TIER0_PATTERNS:
        if rx.search(text):
            return 0
    for rx in _TIER1_PATTERNS:
        if rx.search(text):
            return 1
    return 2


def _clamp_timeout(timeout: Any) -> float:
    try:
        val = float(timeout)
    except (TypeError, ValueError):
        val = DEFAULT_TIMEOUT_S
    return max(1.0, min(val, MAX_TIMEOUT_S))


def _kill_tree(proc: subprocess.Popen) -> None:
    """A timeout must stop the whole tree: a child holding the pipe keeps the call open."""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        import signal

        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _cap_text(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    head = int(limit * 0.7)
    tail = max(0, limit - head - 48)
    clipped = f"{text[:head]}\n...[truncated {len(text) - limit} chars]...\n{text[-tail:] if tail else ''}"
    return clipped, True


def _build_argv(command: str, shell: str) -> list[str]:
    mode = str(shell or "powershell").strip().lower()
    if os.name == "nt":
        if mode in ("powershell", "ps", "pwsh"):
            ps_exe = "powershell.exe"
            utf8_cmd = (
                "[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
                "$OutputEncoding = [System.Text.UTF8Encoding]::new($false); "
                f"{command}"
            )
            return [ps_exe, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", utf8_cmd]
        if mode == "cmd":
            return ["cmd.exe", "/d", "/s", "/c", f"chcp 65001>nul & {command}"]
        return shlex.split(command, posix=False)
    if mode in ("exec", "direct"):
        return shlex.split(command, posix=True)
    return ["sh", "-c", command]


def win_run(
    command: str,
    cwd: Optional[str] = None,
    shell: str = "powershell",
    timeout: float = DEFAULT_TIMEOUT_S,
    max_output: int = DEFAULT_MAX_OUTPUT,
    ctx: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Run a native Windows (or cross-platform) CLI command cleanly with UTF-8 stdout."""
    cmd = str(command or "").strip()
    if not cmd:
        return {"error": "Command is required.", "ok": False}
    if _SECRET_CMD_RE.search(cmd):
        return {"error": "Command blocked by hard secret guard.", "ok": False, "code": "secret_blocked"}

    tier = classify_shell_tier(cmd)
    c = ctx or {}
    if c.get("enforce_tier") and tier >= 2 and not c.get("approved"):
        return {
            "status": "needs_approval",
            "ok": False,
            "tier": tier,
            "click_only": tier >= 4,
            "command": cmd,
        }

    run_cwd = str(Path(cwd).expanduser().resolve()) if cwd else (
        str(Path(c["project_root"]).expanduser().resolve()) if c.get("project_root") else None
    )
    timeout_s = _clamp_timeout(timeout)
    cap = max(512, min(int(max_output), 100_000))
    argv = _build_argv(cmd, shell)

    if run_cwd and not os.path.isdir(run_cwd):
        root = str(Path(c.get("project_root") or "").expanduser()) if c.get("project_root") else ""
        return {
            "ok": False,
            "error": f"Working folder does not exist: {run_cwd}."
                     + (f" Run it in the project folder instead: {root}." if root else " Pass cwd as an existing folder."),
            "tier": tier,
            "command": cmd,
        }

    env = dict(os.environ)
    env.setdefault("PYTHONUTF8", "1")
    env.setdefault("PYTHONIOENCODING", "utf-8")

    t0 = time.monotonic()
    popen_kw: dict[str, Any] = dict(
        cwd=run_cwd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", env=env,
    )
    if os.name == "nt":
        popen_kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kw["start_new_session"] = True
    try:
        proc = subprocess.Popen(argv, **popen_kw)
    except OSError as exc:
        return {"ok": False, "error": f"Could not execute command: {exc}", "tier": tier, "command": cmd}

    try:
        out_raw, err_raw = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        # A grandchild holding the pipe keeps run() waiting long past the deadline: kill the tree.
        _kill_tree(proc)
        try:
            out_raw, err_raw = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            out_raw, err_raw = "", ""
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
        return {
            "ok": False,
            "error": f"Command timed out after {timeout_s:.1f}s (process tree stopped).",
            "returncode": -1,
            "stdout": (out_raw or "")[:cap],
            "stderr": (err_raw or "")[:cap],
            "tier": tier,
            "duration_ms": elapsed_ms,
            "truncated": len(out_raw or "") > cap or len(err_raw or "") > cap,
            "command": cmd,
            "cwd": run_cwd or os.getcwd(),
        }

    elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)
    stdout, trunc_out = _cap_text(out_raw or "", cap)
    stderr, trunc_err = _cap_text(err_raw or "", cap)
    result: dict[str, Any] = {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": stdout,
        "stderr": stderr,
        "output": stdout if stdout else stderr,
        "tier": tier,
        "duration_ms": elapsed_ms,
        "truncated": trunc_out or trunc_err,
        "command": cmd,
        "cwd": run_cwd or os.getcwd(),
    }
    if proc.returncode != 0:
        # Callers/incidents read `error` first; without it a failed command
        # collapses to the opaque "tool returned ok=False" and the actual
        # stderr/message is lost from Evolution history.
        detail = (stderr or stdout or "").strip().splitlines()
        tail = detail[-1].strip() if detail else ""
        result["error"] = (
            f"Command failed with exit code {proc.returncode}: {tail}"
            if tail else f"Command failed with exit code {proc.returncode}."
        )
    return result
