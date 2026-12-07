"""Fail-Closed AST Allowlist & Isolated Subprocess Sandbox for Forge Python Micro-Scripts.

Enforces defense-in-depth:
1. Static AST allowlist (only pure-computation stdlib modules; zero dunders, zero I/O/network/reflection).
2. Isolated ``python -I`` child process with stripped environment (zero API keys/secrets),
   ``cwd=tmp_dir``, restricted ``__builtins__``, hard wall-clock timeout (<= 15s), and
   streaming stdout/stderr cap (<= 64 KB) to prevent OOM DoS.
"""

from __future__ import annotations

import ast
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from typing import Any

ALLOWED_STDLIB_MODULES: frozenset[str] = frozenset({
    "json", "math", "re", "datetime", "statistics", "collections",
    "itertools", "functools", "decimal", "fractions", "csv",
    "base64", "hashlib", "urllib.parse",
})

FORBIDDEN_NAMES: frozenset[str] = frozenset({
    "open", "eval", "exec", "compile", "getattr", "setattr", "delattr",
    "globals", "locals", "vars", "importlib", "builtins", "input",
    "breakpoint", "type", "object", "super", "memoryview", "dir",
    "sys", "os", "codecs", "types", "subprocess", "io", "warnings",
    "inspect", "gc", "ctypes", "posix", "nt", "pathlib", "shutil",
    "socket", "http", "urllib",
    "__import__", "__builtins__", "__loader__", "__spec__",
})

FORBIDDEN_ATTRS: frozenset[str] = frozenset({
    "sys", "os", "builtins", "codecs", "types", "importlib", "subprocess",
    "io", "warnings", "inspect", "gc", "ctypes", "posix", "nt", "pathlib",
    "shutil", "socket", "http", "urllib", "format", "format_map",
})

MAX_TIMEOUT_S = 15.0
MAX_STDOUT_BYTES = 65_536


def validate_script_ast(source: str) -> tuple[bool, str]:
    """Fail-closed static AST validation for Forge micro-scripts."""
    code = str(source or "")
    if not code.strip():
        return False, "Script source is empty."
    if len(code) > 24_000:
        return False, "Script source exceeds 24 KB limit."
    try:
        tree = ast.parse(code, mode="exec")
    except SyntaxError as exc:
        return False, f"SyntaxError: {exc.msg} (line {exc.lineno})"

    has_run = any(isinstance(n, ast.FunctionDef) and n.name == "run" for n in tree.body)
    if not has_run:
        return False, "Script must define a top-level `def run(params):` function."

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                mod = str(alias.name or "")
                if mod not in ALLOWED_STDLIB_MODULES:
                    return False, f"Import '{mod}' is not in the sandbox allowlist."
        elif isinstance(node, ast.ImportFrom):
            if node.level and node.level > 0:
                return False, "Relative imports are forbidden in sandbox scripts."
            mod = str(node.module or "")
            if mod not in ALLOWED_STDLIB_MODULES:
                return False, f"Import from '{mod}' is not in the sandbox allowlist."
            for alias in node.names:
                aname = str(alias.name or "")
                if aname == "*":
                    return False, "Wildcard imports are forbidden in sandbox scripts."
                if aname.startswith("_") or aname in FORBIDDEN_NAMES or aname in FORBIDDEN_ATTRS:
                    return False, f"Forbidden import symbol '{aname}' in sandbox script."
                if alias.asname and (alias.asname.startswith("_") or alias.asname in FORBIDDEN_NAMES):
                    return False, f"Forbidden import alias '{alias.asname}' in sandbox script."
        elif isinstance(node, ast.Attribute):
            attr = str(node.attr or "")
            if attr.startswith("_") or attr in FORBIDDEN_ATTRS:
                return False, f"Attribute access '{attr}' is forbidden in sandbox script."
        elif isinstance(node, ast.Name):
            name = str(node.id or "")
            if name.startswith("_") or name in FORBIDDEN_NAMES:
                return False, f"Forbidden identifier '{name}' in sandbox script."
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            if str(node.name or "").startswith("_"):
                return False, f"Private/dunder definition '{node.name}' is forbidden."
    return True, ""


_RUNNER_HARNESS = r'''
import json, sys, types

ALLOWED = {
    "json", "math", "re", "datetime", "statistics", "collections",
    "itertools", "functools", "decimal", "fractions", "csv",
    "base64", "hashlib", "urllib.parse",
}
BLOCKED_ATTRS = {
    "sys", "os", "builtins", "codecs", "types", "importlib", "subprocess",
    "io", "warnings", "inspect", "gc", "ctypes", "posix", "nt", "pathlib",
    "shutil", "socket", "http", "urllib",
}
_real_import = __import__

def _proxy_module(mod):
    ns = types.SimpleNamespace()
    for name in dir(mod):
        if name.startswith("_") or name in BLOCKED_ATTRS:
            continue
        try:
            val = getattr(mod, name)
        except Exception:
            continue
        if isinstance(val, types.ModuleType):
            continue
        setattr(ns, name, val)
    return ns

def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    if level != 0 or name not in ALLOWED:
        raise ImportError(f"Sandbox blocked import: {name}")
    if fromlist:
        for sym in fromlist:
            s = str(sym or "")
            if s == "*" or s.startswith("_") or s in BLOCKED_ATTRS:
                raise ImportError(f"Sandbox blocked import symbol: {s}")
    mod = _real_import(name, globals, locals, fromlist, 0)
    if name == "urllib.parse" and not fromlist:
        return types.SimpleNamespace(parse=_proxy_module(mod.parse))
    return _proxy_module(mod)

SAFE_BUILTINS = {
    "__import__": _safe_import,
    "abs": abs, "all": all, "any": any, "bool": bool, "dict": dict,
    "divmod": divmod, "enumerate": enumerate, "filter": filter, "float": float,
    "frozenset": frozenset, "int": int, "isinstance": isinstance, "len": len,
    "list": list, "map": map, "max": max, "min": min, "pow": pow,
    "range": range, "repr": repr, "reversed": reversed, "round": round,
    "set": set, "slice": slice, "sorted": sorted, "str": str, "sum": sum,
    "tuple": tuple, "zip": zip, "Exception": Exception, "ValueError": ValueError,
    "TypeError": TypeError, "KeyError": KeyError, "IndexError": IndexError,
    "RuntimeError": RuntimeError, "ZeroDivisionError": ZeroDivisionError,
}

with open(sys.argv[1], "r", encoding="utf-8") as fh:
    payload = json.load(fh)

ns = {"__builtins__": SAFE_BUILTINS}
exec(compile(payload["source"], "<forge_script>", "exec"), ns, ns)
fn = ns.get("run")
if not callable(fn):
    raise RuntimeError("run(params) is not callable")
res = fn(payload.get("params") or {})
sys.stdout.write(json.dumps({"ok": True, "result": res}, ensure_ascii=False, default=str))
sys.stdout.flush()
'''


def _read_bounded(stream: Any, cap: int, bucket: list[bytes], overflow: list[bool]) -> None:
    total = 0
    try:
        while True:
            chunk = stream.read(4096)
            if not chunk:
                break
            total += len(chunk)
            if total > cap:
                overflow[0] = True
                break
            bucket.append(chunk)
    except Exception:
        pass


def run_sandboxed_script(
    source: str,
    params: dict[str, Any] | None = None,
    *,
    timeout_s: float = 10.0,
    max_stdout_bytes: int = MAX_STDOUT_BYTES,
) -> dict[str, Any]:
    """Validate AST and execute a Forge script in an isolated, secret-free Python subprocess."""
    ok, reason = validate_script_ast(source)
    if not ok:
        return {"ok": False, "error": reason}

    eff_timeout = max(0.5, min(float(timeout_s or 10.0), MAX_TIMEOUT_S))
    eff_cap = max(1024, min(int(max_stdout_bytes or MAX_STDOUT_BYTES), MAX_STDOUT_BYTES))

    with tempfile.TemporaryDirectory(prefix="hark_forge_") as tmp_dir:
        tmp_path = Path(tmp_dir)
        runner_file = tmp_path / "_runner.py"
        payload_file = tmp_path / "_payload.json"
        runner_file.write_text(_RUNNER_HARNESS, encoding="utf-8")
        payload_file.write_text(
            json.dumps({"source": source, "params": dict(params or {})}, ensure_ascii=False),
            encoding="utf-8",
        )

        # Minimal secret-free environment (zero API keys, tokens, or user secrets)
        clean_env = {"PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        if os.name == "nt" and os.environ.get("SYSTEMROOT"):
            clean_env["SYSTEMROOT"] = os.environ["SYSTEMROOT"]

        t0 = time.monotonic()
        proc = subprocess.Popen(
            [sys.executable, "-I", str(runner_file), str(payload_file)],
            cwd=tmp_dir,
            env=clean_env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        out_chunks: list[bytes] = []
        err_chunks: list[bytes] = []
        out_over = [False]
        err_over = [False]
        t_out = threading.Thread(target=_read_bounded, args=(proc.stdout, eff_cap, out_chunks, out_over), daemon=True)
        t_err = threading.Thread(target=_read_bounded, args=(proc.stderr, eff_cap, err_chunks, err_over), daemon=True)
        t_out.start()
        t_err.start()

        timed_out = False
        deadline = time.monotonic() + eff_timeout
        while proc.poll() is None:
            if out_over[0] or err_over[0]:
                proc.kill()
                break
            if time.monotonic() >= deadline:
                timed_out = True
                proc.kill()
                break
            time.sleep(0.02)

        try:
            proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            proc.kill()
        t_out.join(timeout=1.0)
        t_err.join(timeout=1.0)
        elapsed_ms = round((time.monotonic() - t0) * 1000.0, 1)

        if timed_out:
            return {"ok": False, "error": f"Sandbox script timed out after {eff_timeout:.1f}s.", "elapsed_ms": elapsed_ms}
        if out_over[0] or err_over[0]:
            return {"ok": False, "error": f"Sandbox output exceeded {eff_cap} byte cap.", "elapsed_ms": elapsed_ms}

        stdout = b"".join(out_chunks).decode("utf-8", errors="replace").strip()
        stderr = b"".join(err_chunks).decode("utf-8", errors="replace").strip()
        if proc.returncode != 0:
            return {"ok": False, "error": (stderr or stdout or f"exit {proc.returncode}")[:400], "elapsed_ms": elapsed_ms}
        try:
            parsed = json.loads(stdout)
            if isinstance(parsed, dict) and parsed.get("ok"):
                return {"ok": True, "result": parsed.get("result"), "elapsed_ms": elapsed_ms}
        except ValueError:
            pass
        return {"ok": False, "error": f"Invalid JSON output from sandbox script: {stdout[:200]}", "elapsed_ms": elapsed_ms}
