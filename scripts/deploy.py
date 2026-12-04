#!/usr/bin/env python3
"""Install this checkout as a live Hermes plugin, idempotently.

    python scripts/deploy.py            # link ~/.hermes/plugins/<id> -> this checkout, enable, doctor
    python scripts/deploy.py --unlink   # remove the link (the checkout is untouched)

The link is a junction on Windows and a directory symlink elsewhere, so edits in this checkout are
what the gateway loads — no copy step to forget. Safe to run repeatedly.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def plugin_id() -> str:
    for line in (ROOT / "plugin.yaml").read_text(encoding="utf-8").splitlines():
        if line.startswith("name:"):
            return line.split(":", 1)[1].strip().strip("\"'")
    raise SystemExit("plugin.yaml has no name:")


def plugins_dir() -> Path:
    home = os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")
    return Path(home) / "plugins"


def is_link(path: Path) -> bool:
    return path.is_symlink() or (os.name == "nt" and path.exists() and
                                 bool(getattr(os.lstat(path), "st_file_attributes", 0) & 0x400))


def unlink(link: Path) -> None:
    if os.name == "nt":
        os.rmdir(link)  # removes the junction only, never its target
    else:
        link.unlink()


def link(link: Path) -> None:
    if os.name == "nt":
        subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(link), str(ROOT)], check=True,
                       capture_output=True)
    else:
        link.symlink_to(ROOT, target_is_directory=True)


def main(argv: list[str] | None = None) -> int:
    args = set(argv if argv is not None else sys.argv[1:])
    pid = plugin_id()
    link_path = plugins_dir() / pid

    if "--unlink" in args:
        if is_link(link_path):
            unlink(link_path)
            print(f"unlinked {link_path}")
        else:
            print(f"{link_path} is not a link — nothing removed")
        return 0

    plugins_dir().mkdir(parents=True, exist_ok=True)
    if is_link(link_path):
        if Path(os.path.realpath(link_path)) != ROOT:
            print(f"! {link_path} points somewhere else ({os.path.realpath(link_path)})")
            return 1
        print(f"• link already points here: {link_path}")
    elif link_path.exists():
        print(f"! {link_path} is a real folder, not a link — move it away first")
        return 1
    else:
        link(link_path)
        print(f"• linked {link_path} -> {ROOT}")

    for step in (["hermes", "plugins", "enable", pid], ["hermes", "plugins", "doctor", pid]):
        done = subprocess.run(step, capture_output=True, text=True)
        out = (done.stdout or done.stderr).strip()
        print(out if out else f"! {' '.join(step)} produced no output")
        if done.returncode != 0:
            return done.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
