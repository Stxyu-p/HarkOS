"""MCP servers & OAuth endpoints domain router."""

from __future__ import annotations

import asyncio
from typing import Any, Callable

from hark.http import HttpError, Router
from hark.tools import mcp_oauth


def build_mcp_router(core_fn: Callable[[], Any]) -> Router:
    """Register `/mcp*` configuration, inspection, and OAuth routes on a standalone Router."""
    r = Router()

    @r.get("/mcp")
    async def get_mcp(inspect: str = "") -> dict[str, Any]:
        core = core_fn()
        mcp_mod = core._mcp()
        home = core._home()
        if inspect.strip():
            res = await asyncio.to_thread(mcp_mod.list_server_tools, inspect.strip(), home_dir=home)
            if "error" in res:
                raise HttpError(404, res["error"])
            return {"ok": True, **res}
        servers = await asyncio.to_thread(mcp_mod.load_mcp_servers, home_dir=home)
        items = [{"name": name, **cfg} for name, cfg in sorted(servers.items())]
        return {
            "ok": True,
            "servers": items,
            "names": sorted(servers.keys()),
            "config": str(mcp_mod.mcp_config_path(home)),
        }

    @r.post("/mcp")
    async def post_mcp(body: dict[str, Any]) -> dict[str, Any]:
        body = body if isinstance(body, dict) else {}
        core = core_fn()
        mcp_mod = core._mcp()
        res = await asyncio.to_thread(
            mcp_mod.add_mcp_server,
            str(body.get("name") or ""),
            str(body.get("command") or ""),
            body.get("args"),
            body.get("env") if isinstance(body.get("env"), dict) else {},
            home_dir=core._home(),
            url=str(body.get("url") or ""),
            auth=str(body.get("auth") or ""),
        )
        if "error" in res:
            raise HttpError(400, res["error"])
        return {"ok": True, **res}

    @r.post("/mcp/{name}/enable")
    async def post_mcp_enable(name: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Turn one MCP server on or off without deleting its configuration."""
        core = core_fn()
        payload = body if isinstance(body, dict) else {}
        enabled = bool(payload.get("enabled", True))
        res = await asyncio.to_thread(core._mcp().set_mcp_enabled, name, enabled, home_dir=core._home())
        if "error" in res:
            raise HttpError(404, res["error"])
        return {"ok": True, **res}

    @r.post("/mcp/{name}/authorize")
    async def post_mcp_authorize(name: str) -> dict[str, Any]:
        """Start the OAuth flow for one remote server; poll /mcp/{name}/auth for the outcome."""
        core = core_fn()
        servers = await asyncio.to_thread(core._mcp().load_mcp_servers, core._home())
        cfg = servers.get(name) or {}
        url = str(cfg.get("url") or "").strip()
        if not url:
            raise HttpError(400, f"'{name}' is not a remote MCP server.")
        res = await asyncio.to_thread(mcp_oauth.start_authorization, name, url, home_dir=core._home())
        if "error" in res:
            raise HttpError(400, res["error"])
        return {"ok": True, **res}

    @r.get("/mcp/{name}/auth")
    async def get_mcp_auth(name: str) -> dict[str, Any]:
        core = core_fn()
        return {"ok": True, **await asyncio.to_thread(mcp_oauth.authorization_status, name, home_dir=core._home())}

    @r.post("/mcp/{name}/revoke")
    async def post_mcp_revoke(name: str) -> dict[str, Any]:
        core = core_fn()
        return {"ok": True, **await asyncio.to_thread(mcp_oauth.revoke, name, home_dir=core._home())}

    @r.delete("/mcp/{name}")
    async def delete_mcp(name: str) -> dict[str, Any]:
        core = core_fn()
        mcp_mod = core._mcp()
        res = await asyncio.to_thread(mcp_mod.remove_mcp_server, name, home_dir=core._home())
        if "error" in res:
            raise HttpError(404, res["error"])
        return {"ok": True, **res}

    return r
