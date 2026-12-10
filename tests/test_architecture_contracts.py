"""Architecture consolidation contracts (Step 3): single ToolSpec, zero reverse imports, split routers."""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_single_canonical_tool_spec_and_registry():
    import hark_tools
    from hark.tools.registry import ToolRegistry, ToolSpec

    assert hark_tools.ToolSpec is ToolSpec
    assert isinstance(hark_tools.REGISTRY, ToolRegistry)
    pipe = hark_tools.REGISTRY.pipeline()
    assert pipe.registry is hark_tools.REGISTRY


def test_hark_package_has_no_reverse_imports_to_flat_modules():
    offenders: list[tuple[str, str]] = []
    for path in sorted((ROOT / "hark").rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.startswith("hark_"):
                        offenders.append((path.relative_to(ROOT).as_posix(), alias.name))
            elif isinstance(node, ast.ImportFrom) and not node.level:
                mod = node.module or ""
                if mod.startswith("hark_"):
                    offenders.append((path.relative_to(ROOT).as_posix(), mod))
    assert offenders == [], f"Unexpected package->flat reverse imports: {offenders}"


def test_domain_routers_have_zero_fastapi_imports_and_preserve_mount():
    import hark_api

    banned = {"fastapi", "starlette", "pydantic", "uvicorn", "httpx", "anyio"}
    api_dir = ROOT / "hark" / "api"
    files = sorted(api_dir.glob("*.py"))
    expected = {
        "__init__.py",
        "approvals.py",
        "dictate.py",
        "forge.py",
        "hotkeys.py",
        "mcp.py",
        "missions.py",
        "orb.py",
        "telemetry.py",
    }
    assert {f.name for f in files} >= expected
    for path in files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in banned, f"{path.name} imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and not node.level:
                root = (node.module or "").split(".")[0]
                assert root not in banned, f"{path.name} imports {root}"

    paths = {(m, p) for m, p, _h in hark_api.router.routes}
    assert ("GET", "/missions") in paths
    assert ("GET", "/mcp") in paths
    assert ("GET", "/forge") in paths
    assert ("GET", "/approvals") in paths
    assert ("GET", "/dictate/status") in paths
    assert ("GET", "/hotkeys") in paths
    assert ("POST", "/orb/drop") in paths
    assert ("GET", "/telemetry") in paths
