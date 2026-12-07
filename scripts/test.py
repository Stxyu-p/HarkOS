#!/usr/bin/env python3
"""One command that answers "is this repo healthy?" (100% standalone).

    python scripts/test.py            # python tests + node tests, one verdict
    python scripts/test.py --no-deps  # skip the dependency bootstrap
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEPS = ROOT / ".devdeps"
NEEDED = ("ruamel", "fastapi", "httpx", "websockets")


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
    if "--no-deps" not in args and not bootstrap_deps():
        print("! dependency bootstrap failed (pip install -r requirements-dev.txt --target .devdeps)")
        return 2

    env = dict(os.environ)
    env["PYTHONPATH"] = str(DEPS)

    gates = [
        run("python suite", [sys.executable, "-m", "pytest", "tests/", "-q"], env),
        run("node engine suite", ["node", "tests/engine.test.mjs"], env),
        run("node task queue suite", ["node", "tests/task_queue_order.test.mjs"], env),
    ]
    passed = sum(gates)
    print(f"\n{passed}/{len(gates)} gates passed (standalone)")
    return 0 if passed == len(gates) else 1


if __name__ == "__main__":
    raise SystemExit(main())
