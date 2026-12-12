"""Approval-mode policy, Hard Secret Blocklist, and Shell Classifier.

All safety decisions in Hark v3 flow through this module:
- Approval modes: "confirm" parks mutating work, "yolo" auto-runs everything.
- Hard Secret Blocklist protecting credentials, keys, SSH/GPG/AWS dirs, and browser vaults.
- Direct-Tool-First priority table favoring deterministic native tools over pixel GUI driving.
- Deterministic shell classifier marking a command mutating or read-only (fail-closed).
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
import re
import shlex
from typing import Any, Optional


_ERROR_CODES: tuple[tuple[str, str], ...] = (
    ("path_refused", r"outside the (allowed|project|workspace|perimeter)|refused|not permitted|denied|blocked path"),
    ("missing_arg", r"is required|needs |must be provided|missing |pass a "),
    ("invalid_arg", r"must be a whole number|must be an integer|must be a number|must be one of|must be a time|choose one of|unknown .*action"),
    ("not_found", r"no such file|not found|no visible window|does not exist|unknown or stale|not in the file|no match"),
    ("unavailable", r"requires live browser|not available|no local tts|no api key|unavailable|no engine"),
    ("timeout", r"timed out|timeout|took too long"),
    ("needs_approval", r"needs_approval|requires approval|ui click"),
)


ERROR_CODE_LABELS: dict[str, str] = {
    "path_refused": "path refused",
    "missing_arg": "missing argument",
    "invalid_arg": "invalid argument",
    "not_found": "not found",
    "unavailable": "unavailable",
    "unsupported": "unsupported request",
    "timeout": "timed out",
    "needs_approval": "awaiting approval",
    "refused": "refused",
    "tool_error": "tool error",
    "unknown": "error",
}

OK_RETURN_KEYS = frozenset({"refused", "approval_pending"})
CODE_RETURN_KEYS = frozenset({"error", "code", "ok", "refused", "reason"})


def error_code(message: str) -> str:
    """A closed-set reason for a failure. Never returns caller text, so it is safe to persist."""
    text = str(message or "").lower()
    for code, pattern in _ERROR_CODES:
        if re.search(pattern, text):
            return code
    return "tool_error" if text else "unknown"


DIRECT_TOOL_PRIORITY: tuple[dict[str, Any], ...] = (
    {
        "rank": 1,
        "layer": "direct_tool",
        "examples": ("fs_list", "fs_find", "fs_read", "fs_grep", "fs_write", "ask_web", "memcore"),
        "rationale": "Deterministic structured I/O with zero pixel cost and lowest latency.",
    },
    {
        "rank": 2,
        "layer": "win32_uia",
        "examples": ("list_windows", "focus_window", "uia_invoke", "uia_value"),
        "rationale": "Background-first native OS handles without stealing the user cursor.",
    },
    {
        "rank": 3,
        "layer": "cli_shell",
        "examples": ("win_run", "git", "pytest", "python", "node"),
        "rationale": "Structured text automation when no dedicated direct tool exists.",
    },
    {
        "rank": 4,
        "layer": "vision_gui",
        "examples": ("vision_capture", "desktop_click_point", "desktop_type", "desktop_hotkey"),
        "rationale": "Last-resort pixel inspection and pointer input when UIA/API is unavailable.",
    },
)

_PRIORITY_MAP: dict[str, int] = {entry["layer"]: int(entry["rank"]) for entry in DIRECT_TOOL_PRIORITY}


def tool_priority_rank(layer: str) -> int:
    """Return priority rank (1=highest, 99=unknown) for a tool execution layer."""
    return _PRIORITY_MAP.get(str(layer or "").strip().lower(), 99)


SECRET_BLOCKLIST_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("dotenv file (.env*)", re.compile(r"(^|/)\.env(\.[^/]*)?$", re.IGNORECASE)),
    ("secret-named path (*secret*)", re.compile(r"(^|/)[^/]*secret[^/]*(/|$)", re.IGNORECASE)),
    ("credential-named path (*credential*)", re.compile(r"(^|/)[^/]*credential[^/]*(/|$)", re.IGNORECASE)),
    ("API key pool (keys.json)", re.compile(r"(^|/)keys\.json$", re.IGNORECASE)),
    ("SSH private directory (.ssh/)", re.compile(r"(^|/)\.ssh(/|$)", re.IGNORECASE)),
    ("GPG keyring directory (.gnupg/)", re.compile(r"(^|/)\.gnupg(/|$)", re.IGNORECASE)),
    ("AWS config/credentials (.aws/)", re.compile(r"(^|/)\.aws(/|$)", re.IGNORECASE)),
    (
        "browser credentials/cookies",
        re.compile(
            r"(^|/)(login data( for account)?|cookies(\.sqlite)?|web data|local state|logins\.json|key[34]\.db)$",
            re.IGNORECASE,
        ),
    ),
    ("private key/certificate (.pem/.key/.pfx/.p12/.kdbx)", re.compile(r"\.(pem|key|pfx|p12|kdbx)$", re.IGNORECASE)),
    ("SSH key filename", re.compile(r"(^|/)id_(rsa|dsa|ecdsa|ed25519)(\.pub)?$", re.IGNORECASE)),
    ("package/auth rc file", re.compile(r"(^|/)(\.netrc|\.npmrc|\.pypirc|\.git-credentials|master\.key)$", re.IGNORECASE)),
)


def _normalize_path_for_check(raw: str | Path) -> str:
    text = str(raw or "").strip().strip('"').strip("'")
    if not text:
        return ""
    expanded = os.path.expanduser(text)
    posix = expanded.replace("\\", "/")
    while "//" in posix:
        posix = posix.replace("//", "/")
    try:
        return str(PurePosixPath(posix))
    except Exception:
        return posix


def secret_block_reason(path: str | Path) -> Optional[str]:
    """Return a block reason if *path* hits the Hard Secret Blocklist, else None."""
    norm = _normalize_path_for_check(path)
    if not norm:
        return None
    for label, pattern in SECRET_BLOCKLIST_RULES:
        if pattern.search(norm):
            return f"Blocked by Hard Secret Blocklist ({label}): {path}"
    return None


def is_secret_path(path: str | Path) -> bool:
    """Return True if *path* is unconditionally forbidden by the Hard Secret Blocklist."""
    return secret_block_reason(path) is not None


def assert_not_secret(path: str | Path) -> None:
    """Raise PermissionError if *path* hits the Hard Secret Blocklist."""
    reason = secret_block_reason(path)
    if reason:
        raise PermissionError(reason)



_SEGMENT_SPLIT_RE = re.compile(r"\s*(?:&&|\|\||;|\|)\s*")

_MUTATING_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("destructive delete command", re.compile(r"^\s*(?:rm|rmdir|del|erase|rd|ri|remove-item|sdelete|shred|clear-content)\b", re.IGNORECASE)),
    ("disk or partition utility", re.compile(r"^\s*(?:format|diskpart|mkfs|dd|cipher)\b", re.IGNORECASE)),
    ("git remote push", re.compile(r"^\s*git\s+push\b", re.IGNORECASE)),
    ("git destructive reset/clean/rebase", re.compile(r"^\s*git\s+(?:reset|clean|rebase)\b", re.IGNORECASE)),
    ("git forced branch/tag delete", re.compile(r"^\s*git\s+(?:branch\s+-[dD]|tag\s+-d|checkout\s+--)\b", re.IGNORECASE)),
    ("package install/uninstall", re.compile(r"^\s*(?:(?:python(?:\d+(?:\.\d+)?)?|py)\s+-m\s+)?(?:pip|pip3)\s+(?:install|uninstall)\b", re.IGNORECASE)),
    ("uv/conda/poetry install", re.compile(r"^\s*(?:uv\s+(?:pip\s+)?(?:install|uninstall)|conda\s+(?:install|remove)|poetry\s+(?:add|remove))\b", re.IGNORECASE)),
    ("node package install/uninstall", re.compile(r"^\s*(?:npm|pnpm|yarn)\s+(?:install|i|add|uninstall|remove|rm)\b", re.IGNORECASE)),
    ("system package manager", re.compile(r"^\s*(?:winget|choco|scoop|msiexec|apt|apt-get|brew|yum|dnf)\b", re.IGNORECASE)),
    ("Windows registry modification", re.compile(r"^\s*(?:reg(?:\.exe)?|regedit)\b", re.IGNORECASE)),
    ("PowerShell registry hive access", re.compile(r"\b(?:hklm:|hkcu:|hkcr:|hku:|registry::)", re.IGNORECASE)),
    (
        "system/service/power/admin control",
        re.compile(
            r"^\s*(?:sc(?:\.exe)?|netsh|net\s+(?:user|localgroup|stop|start)|"
            r"stop-service|restart-service|set-service|set-executionpolicy|"
            r"shutdown|restart-computer|stop-computer|taskkill|stop-process|"
            r"schtasks|icacls|takeown|bcdedit|sfc|dism|sudo|runas|chmod|chown)\b",
            re.IGNORECASE,
        ),
    ),
    ("dynamic code execution", re.compile(r"^\s*(?:iex|invoke-expression)\b", re.IGNORECASE)),
    ("system path write target", re.compile(r"(?:>|>>|out-file|set-content)\s*['\"]?(?:c:\\windows|/etc/|/usr/|/boot/)", re.IGNORECASE)),
)

_READ_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*git\s+(?:status|diff|log|show|rev-parse|ls-files|ls-tree|describe|shortlog)\b", re.IGNORECASE),
    re.compile(r"^\s*git\s+branch(?:\s+(?:--list|-a|--all|-r|--remotes|-v|--verbose|--show-current))*\s*$", re.IGNORECASE),
    re.compile(r"^\s*git\s+remote(?:\s+-v)?\s*$", re.IGNORECASE),
    re.compile(r"^\s*git\s+stash\s+list\b", re.IGNORECASE),
    re.compile(
        r"^\s*(?:get-childitem|gci|dir|ls|get-location|pwd|get-content|cat|type|head|tail|"
        r"select-string|findstr|rg|grep|tasklist|get-process|ps|where(?:\.exe)?|which|"
        r"get-command|whoami|hostname|ver|systeminfo|get-date|echo|write-output|test-path|"
        r"select-object|measure-object|sort-object|where-object|format-table|format-list|set-location|sl|pwd|cd|"
        r"git\s+--version|python(?:\d+(?:\.\d+)?)?\s+--version|py\s+--version|"
        r"node\s+--version|npm\s+--version|pytest\s+--version)\b",
        re.IGNORECASE,
    ),
)

_SAFE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^\s*(?:(?:python(?:\d+(?:\.\d+)?)?|py)\s+-m\s+)?pytest\b", re.IGNORECASE),
    re.compile(r"^\s*(?:python(?:\d+(?:\.\d+)?)?|py)\s+scripts[/\\]build\.py\s+.*--check\b", re.IGNORECASE),
    re.compile(r"^\s*(?:python(?:\d+(?:\.\d+)?)?|py)\s+-m\s+(?:py_compile|unittest)\b", re.IGNORECASE),
    re.compile(r"^\s*node\s+(?:--check|--test)\b", re.IGNORECASE),
    re.compile(r"^\s*npm\s+(?:test|run\s+(?:test|lint|check|typecheck))\b", re.IGNORECASE),
    re.compile(r"^\s*(?:ruff\s+check|flake8|mypy|pyright|eslint|tsc\s+--noemit|cargo\s+(?:check|test)|go\s+(?:test|vet))\b", re.IGNORECASE),
)

_REDIRECT_RE = re.compile(r"(?:^|[^0-9])>>?(?!=)")


_SECRET_ENV_RE = re.compile(
    r"(?:^env:|\$env:|get-childitem\s+env:|get-item\s+env:|"
    r"(?:gemini_(?:live_)?api_key|google_api_key|hark_auth_token|openai_api_key|"
    r"github_personal_access_token|[a-z0-9_]*(?:secret|token|password|api_key)[a-z0-9_]*))",
    re.IGNORECASE,
)


def _command_touches_secret(segment: str) -> Optional[str]:
    if re.search(r"^\s*(?:printenv|env|set)(?:\s|$)", segment, re.IGNORECASE):
        return "Blocked by Hard Secret Blocklist (environment variable dump)"
    if re.search(r"\b(?:gci|get-childitem|dir|ls|get-item|gi|cat|type|get-content)\s+(?:-[a-z]+\s+)*env:", segment, re.IGNORECASE):
        return "Blocked by Hard Secret Blocklist (PowerShell env: drive access)"
    try:
        tokens = shlex.split(segment, posix=False)
    except ValueError:
        tokens = segment.split()
    for token in tokens:
        cleaned = token.strip().strip('"').strip("'")
        if not cleaned or cleaned.startswith("-"):
            continue
        if _SECRET_ENV_RE.search(cleaned):
            return f"Blocked by Hard Secret Blocklist (sensitive env reference): {cleaned}"
        reason = secret_block_reason(cleaned)
        if reason:
            return reason
    return None


def _classify_segment(segment: str) -> tuple[bool, str]:
    seg = segment.strip()
    if not seg:
        return True, "Empty command segment (fail-closed mutating)."

    secret_hit = _command_touches_secret(seg)
    if secret_hit:
        return True, secret_hit

    for label, pat in _MUTATING_PATTERNS:
        if pat.search(seg):
            return True, f"Mutating: {label}"

    if _REDIRECT_RE.search(seg):
        return True, "Mutating: shell output redirection"

    for pat in _READ_PATTERNS:
        if pat.search(seg):
            return False, "Read-only inspection command"

    for pat in _SAFE_PATTERNS:
        if pat.search(seg):
            return False, "Safe check/test command"

    return True, "Mutating: non-read workspace command"


def _has_unsupported_shell_syntax(raw: str) -> bool:
    return bool(re.search(
        r"(?<![&>])&(?!&|\d)|[\x0d\x0a`]|\$\s*\(|[<>]\s*\(|"
        r"(?:^|\s)(?:cmd(?:\.exe)?\s+/c|"
        r"powershell(?:\.exe)?\s+-(?:command|c)|pwsh\s+-(?:command|c)|"
        r"(?:bash|sh|zsh)\s+-c|python(?:\d+(?:\.\d+)?)?\s+-c|node\s+-e)\b",
        raw,
        re.IGNORECASE,
    ))


def classify_shell_command(cmd: str) -> dict[str, Any]:
    """Classify a shell command: mutating (needs confirm in confirm mode) or read-only."""
    raw = str(cmd or "").strip()
    if not raw:
        return {"mutating": True, "reason": "Empty command (fail-closed mutating)."}
    if _has_unsupported_shell_syntax(raw):
        return {"mutating": True, "reason": "Mutating: unsupported shell syntax or nested execution (fail-closed)"}
    if re.search(r"\b(?:curl|wget|irm|invoke-webrequest|invoke-restmethod)\b.*\|\s*(?:sh|bash|pwsh|powershell|iex|invoke-expression)\b", raw, re.IGNORECASE):
        return {"mutating": True, "reason": "Mutating: remote download piped into shell execution"}
    segments = [s for s in _SEGMENT_SPLIT_RE.split(raw) if s.strip()]
    for seg in segments:
        mutating, reason = _classify_segment(seg)
        if mutating:
            return {"mutating": True, "reason": reason}
    return {"mutating": False, "reason": "Read-only inspection command"}




_OUTBOUND_LABELS = ("send", "submit", "login", "sign in", "sign out", "logout", "confirm", "accept",
                    "ส่ง", "ยืนยัน", "เข้าสู่ระบบ", "ออกจากระบบ")
_DESTRUCTIVE_LABELS = ("delete", "remove", "uninstall", "format", "shutdown", "restart", "pay",
                       "purchase", "buy", "checkout", "ลบ", "ถอนการติดตั้ง", "ชำระ", "ซื้อ", "ปิดเครื่อง")


def classify_desktop_action(action: str, target: str = "") -> dict[str, Any]:
    """Mark a desktop click mutating by what it would do, not by the fact that it is a click.

    Binary result used everywhere after the tier removal: destructive/outbound
    labels are mutating (park in confirm mode), everything else is not.
    """
    text = f"{action} {target}".strip().lower()
    for word in _DESTRUCTIVE_LABELS:
        if word in text:
            return {"mutating": True, "risky": True,
                    "reason": f"Destructive control ({word})."}
    for word in _OUTBOUND_LABELS:
        if word in text:
            return {"mutating": True, "risky": True,
                    "reason": f"Outbound control ({word})."}
    return {"mutating": False, "risky": False, "reason": ""}
