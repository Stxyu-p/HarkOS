#!/usr/bin/env python3
"""One command that answers "is this repo healthy?".

    python scripts/test.py            # bundles fresh, python tests, node tests, one verdict
    python scripts/test.py --no-deps  # skip the dependency bootstrap

Exit code 0 means every gate passed. The Hermes source tree is found from HARK_HERMES_AGENT,
then $HERMES_HOME/hermes-agent, then ~/.hermes/hermes-agent: the suite imports
agent.secret_scope, hermes_cli.config and hermes_constants from it, so a checkout is required.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEPS = ROOT / ".devdeps"
NEEDED = ("ruamel", "fastapi", "httpx", "websockets")


def hermes_agent() -> Path | None:
    candidates = [os.environ.get("HARK_HERMES_AGENT", "")]
    home = os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    candidates += [
        str(Path(home) / "hermes-agent"),
        str(Path.home() / ".hermes" / "hermes-agent"),
        str(Path(local_app) / "hermes" / "hermes-agent"),
    ]
    for raw in candidates:
        path = Path(raw) if raw else None
        if path and (path / "hermes_cli").is_dir() and (path / "agent").is_dir():
            return path
    return None


def deps_present() -> bool:
    return all((DEPS / name).exists() for name in NEEDED)


def bootstrap_deps() -> bool:
    if deps_present():
        return True
    print("• installing dev dependencies into .devdeps")
    done = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "--target", str(DEPS),
                           "-r", str(ROOT / "requirements-dev.txt")])
    return done.returncode == 0


def run(label: str, argv: list[str], env: dict[str, str]) -> bool:
    print(f"• {label}")
    done = subprocess.run(argv, cwd=str(ROOT), env=env)
    ok = done.returncode == 0
    print(f"  {'PASS' if ok else 'FAIL'}  {label}")
    return ok


def main(argv: list[str] | None = None) -> int:
    args = set(argv if argv is not None else sys.argv[1:])
    agent = hermes_agent()
    if agent is None:
        print("! Hermes source not found. Set HARK_HERMES_AGENT to the folder holding hermes_cli/.")
        return 2
    if "--no-deps" not in args and not bootstrap_deps():
        print("! dependency bootstrap failed (pip install -r requirements-dev.txt --target .devdeps)")
        return 2

    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join([str(agent), str(DEPS)])

    gates = [
        run("generated bundles match src/", [sys.executable, "scripts/build.py", "--check"], env),
        run("python suite", [sys.executable, "-m", "pytest", "tests/", "-q"], env),
        run("node engine suite", ["node", "tests/engine.test.mjs"], env),
        run("node task queue suite", ["node", "tests/task_queue_order.test.mjs"], env),
    ]
    passed = sum(gates)
    print(f"\n{passed}/{len(gates)} gates passed · hermes source: {agent}")
    return 0 if passed == len(gates) else 1


if __name__ == "__main__":
    raise SystemExit(main())
