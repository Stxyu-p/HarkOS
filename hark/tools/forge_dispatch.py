"""Unified Reusable Forge tier classification and dispatcher."""

from __future__ import annotations

import json
import sys
import time
from typing import Any, Callable, Optional


def _noop_emit(*_args: Any, **_kwargs: Any) -> None:
    return None


def _resolve_registry(registry: Any = None) -> Any:
    if registry is not None:
        return registry
    mod = sys.modules.get("hark_tools")
    return getattr(mod, "REGISTRY", None) if mod is not None else None


def _parse_forge_params(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return dict(parsed) if isinstance(parsed, dict) else {}
        except ValueError:
            return {}
    return {}


def _step_tool_tier(tool_name: str, step_args: dict[str, Any], *, registry: Any = None) -> int:
    if tool_name == "files":
        act = str(step_args.get("action") or "list").strip().lower()
        if act in ("write", "edit", "create", "append"):
            try:
                from hark.core.policy import classify_file_write_tier
                return max(2, int(classify_file_write_tier(str(step_args.get("path") or ""))))
            except Exception:
                return 2
        if act == "undo":
            return 4
        return 0
    reg = _resolve_registry(registry)
    spec = reg.get(tool_name) if reg is not None else None
    if spec is None:
        return 4
    if callable(spec.tier):
        try:
            return int(spec.tier(step_args, {}))
        except Exception:
            return 2
    return int(spec.tier or 0)


def _forge_tier(args: dict[str, Any], _ctx: dict[str, Any], *, registry: Any = None) -> int:
    from hark.forge.evolver import compute_routine_max_tier
    from hark.forge.router import resolve_forge_item
    from hark.forge.store import FORGE_STORE

    reg = _resolve_registry(registry)
    tier_lookup = lambda tn, sa: _step_tool_tier(tn, sa, registry=reg)
    store = (_ctx or {}).get("forge_store") or FORGE_STORE
    action = str(args.get("action") or "list").strip().lower()
    if action in ("list", "show", "health", "watch_start", "watch_stop"):
        return 0
    params = _parse_forge_params(args.get("params"))
    item_id = str(args.get("id") or params.get("id") or "").strip().lower()
    existing = store.get_item(item_id) if item_id else None
    kind = str(
        args.get("kind")
        or params.get("kind")
        or (existing.get("kind") if isinstance(existing, dict) else "")
        or ""
    ).strip().lower()

    if action in ("prune", "rollback"):
        return 4 if kind == "script" else 2

    if action in ("create", "update", "merge"):
        if kind == "script":
            return 4
        if action == "merge":
            raw_tids = args.get("target_ids") or params.get("target_ids") or ""
            tids = (
                [s.strip() for s in raw_tids.split(",") if s.strip()]
                if isinstance(raw_tids, str)
                else [str(s).strip() for s in (raw_tids or []) if str(s).strip()]
            )
            for sid in tids:
                src = store.get_item(sid)
                if isinstance(src, dict) and src.get("kind") == "script":
                    return 4
        if kind == "adapter":
            new_spec = params.get("spec") if isinstance(params.get("spec"), dict) else {}
            if existing is not None and "url_patterns" in new_spec:
                old_pats = (existing.get("spec") or {}).get("url_patterns")
                if new_spec.get("url_patterns") != old_pats:
                    return 2
            return 0
        if kind == "widget":
            return 0
        if kind == "routine":
            steps = (params.get("spec") or {}).get("steps") if isinstance(params.get("spec"), dict) else []
            if not steps and isinstance(existing, dict):
                steps = (existing.get("spec") or {}).get("steps") or []
            max_t, _ = compute_routine_max_tier(
                steps if isinstance(steps, list) else [], params.get("smoke_input"), tier_fn=tier_lookup,
            )
            return max_t
        return 2

    if action == "run":
        target = str(args.get("id") or args.get("query") or "").strip()
        item = store.get_item(target) or resolve_forge_item(target, store.list_items(), kind=kind or None)
        if item is None:
            return 0
        ikind = str(item.get("kind") or "")
        if ikind in ("widget", "adapter"):
            return 0
        if ikind == "script":
            return 2
        if ikind == "routine":
            steps = (item.get("spec") or {}).get("steps") or []
            max_t, _ = compute_routine_max_tier(steps, params, tier_fn=tier_lookup)
            return max_t
    return 2


def v3_forge(
    args: dict[str, Any],
    context: Optional[dict[str, Any]] = None,
    *,
    core_resolver: Optional[Callable[[], Any]] = None,
    emit_progress_fn: Optional[Callable[..., None]] = None,
    registry: Any = None,
) -> dict[str, Any]:
    """Unified Reusable Forge dispatcher: run, list, show, create, update, merge, prune, rollback, health, watch."""
    from hark.core.policy import secret_block_reason
    from hark.forge.evolver import ForgeEvolver, execute_routine
    from hark.forge.router import resolve_forge_item
    from hark.forge.sandbox import run_sandboxed_script
    from hark.forge.store import FORGE_STORE
    from hark.forge.widgets import render_widget
    from hark.tools.registry import _scan_args_for_secrets

    core = core_resolver() if callable(core_resolver) else sys.modules.get("hark_core")
    emit = emit_progress_fn if callable(emit_progress_fn) else _noop_emit
    reg = _resolve_registry(registry)
    tier_lookup = lambda tn, sa: _step_tool_tier(tn, sa, registry=reg)

    ctx = context if isinstance(context, dict) else {}
    store = ctx.get("forge_store") or FORGE_STORE
    evolver = ForgeEvolver(store)
    action = str(args.get("action") or "list").strip().lower()
    params = _parse_forge_params(args.get("params"))
    secret_hit = _scan_args_for_secrets(params, secret_block_reason)
    if secret_hit:
        return {"error": str(secret_hit), "code": "secret_blocked"}

    kind = str(args.get("kind") or params.get("kind") or "").strip().lower()
    item_id = str(args.get("id") or params.get("id") or "").strip().lower()

    if action == "list":
        rows = store.list_items(kind=kind or None)
        return {
            "status": "ok",
            "count": len(rows),
            "items": [
                {"id": r["id"], "kind": r["kind"], "name": r["name"], "version": r["version"], "triggers": r.get("triggers", [])[:5]}
                for r in rows
            ],
        }
    if action == "show":
        item = store.get_item(item_id) or resolve_forge_item(str(args.get("query") or item_id), store.list_items())
        if item is None:
            return {"error": f"Forge item '{item_id or args.get('query')}' not found."}
        return {"status": "ok", "item": item, "snapshots": store.list_snapshots(item["id"])}
    if action == "health":
        rows = store.list_items(kind=kind or None)
        return {
            "status": "ok",
            "items": [{"id": r["id"], "kind": r["kind"], "version": r["version"], "health": r.get("health", {})} for r in rows],
            "prune_candidates": store.prune_candidates(),
        }
    if action == "run":
        query = str(args.get("id") or args.get("query") or "").strip()
        item = store.get_item(query) or resolve_forge_item(query, store.list_items(), kind=kind or None)
        if item is None:
            return {"error": f"No Forge item matched '{query}'."}
        t0 = time.monotonic()
        ikind = str(item.get("kind") or "")
        if ikind == "widget":
            rendered = render_widget(item, params or item.get("smoke_input"))
            elapsed = round((time.monotonic() - t0) * 1000.0, 1)
            if not rendered.get("ok"):
                rb = store.record_run(item["id"], ok=False, elapsed_ms=elapsed, error=str(rendered.get("error") or ""))
                if rb.get("rolled_back"):
                    emit("forge", "rollback", f"Auto-rolled back {item['id']} to v{rb['restored_version']}", status="done")
                return {"error": rendered.get("error") or "Widget render failed."}
            store.record_run(item["id"], ok=True, elapsed_ms=elapsed)
            emit(
                "forge", "widget", rendered["title"], status="done",
                meta={"widget_id": rendered["widget_id"], "title": rendered["title"], "html": rendered["html"], "data": rendered["data"]},
            )
            return {
                "status": "rendered",
                "widget_id": rendered["widget_id"],
                "title": rendered["title"],
                "summary": rendered["summary"],
            }
        if ikind == "adapter":
            store.record_run(item["id"], ok=True, elapsed_ms=1.0)
            return {"status": "ok", "id": item["id"], "kind": "adapter", "spec": item.get("spec") or {}}
        if ikind == "script":
            src = str((item.get("spec") or {}).get("source") or "")
            out = run_sandboxed_script(src, params or item.get("smoke_input"))
            elapsed = float(out.get("elapsed_ms") or round((time.monotonic() - t0) * 1000.0, 1))
            rb = store.record_run(item["id"], ok=bool(out.get("ok")), elapsed_ms=elapsed, error=str(out.get("error") or ""))
            if rb.get("rolled_back"):
                emit("forge", "rollback", f"Auto-rolled back {item['id']} to v{rb['restored_version']}", status="done")
                out["auto_rolled_back"] = rb["restored_version"]
            return out
        if ikind == "routine":
            outer_tier = _forge_tier(args, ctx, registry=reg) if ctx.get("approved") else 0
            approval_src = str(ctx.get("approval_source") or "")
            out = execute_routine(
                item,
                params,
                tool_runner=lambda tn, ta, sc: core.run_server_tool(tn, ta, sc),
                tier_fn=tier_lookup,
                outer_approved_tier=outer_tier,
                approval_source=approval_src,
            )
            elapsed = round((time.monotonic() - t0) * 1000.0, 1)
            if out.get("status") != "needs_approval":
                rb = store.record_run(item["id"], ok=bool(out.get("ok")), elapsed_ms=elapsed, error=str(out.get("error") or ""))
                if rb.get("rolled_back"):
                    emit("forge", "rollback", f"Auto-rolled back {item['id']} to v{rb['restored_version']}", status="done")
                    out["auto_rolled_back"] = rb["restored_version"]
            return out
        return {"error": f"Unsupported Forge kind '{ikind}'."}

    if action in ("create", "update"):
        candidate = dict(params)
        if item_id:
            candidate["id"] = item_id
        if kind:
            candidate["kind"] = kind
        instr = str(args.get("instruction") or candidate.get("instruction") or "").strip()
        if instr and not candidate.get("spec"):
            brain = ctx.get("forge_brain")
            if brain is None:
                brain = core.get_brain_client() if core is not None else None
            if brain is None:
                return {"ok": False, "error": "No brain available for Forge synthesis (set a brain model/key or pass one via context)."}
            return evolver.synthesize_with_brain(
                instr,
                kind=kind or "routine",
                brain=brain,
            )
        return evolver.create_or_update(
            candidate,
            force_new=bool(params.get("force_new")),
            update_existing=(action == "update"),
        )
    if action == "merge":
        raw_tids = args.get("target_ids") or params.get("target_ids") or ""
        if isinstance(raw_tids, str):
            tids = [s.strip() for s in raw_tids.split(",") if s.strip()]
        elif isinstance(raw_tids, list):
            tids = [str(s).strip() for s in raw_tids if str(s).strip()]
        else:
            tids = []
        return evolver.merge_items(item_id, tids)
    if action == "rollback":
        try:
            ver = params.get("version")
            return store.rollback_item(item_id, version=int(ver) if ver is not None else None)
        except Exception as exc:
            return {"error": str(exc)}
    if action == "prune":
        if item_id:
            try:
                return store.delete_item(item_id)
            except Exception as exc:
                return {"error": str(exc)}
        return {"status": "ok", "candidates": store.prune_candidates()}
    if action in ("watch_start", "watch_stop"):
        try:
            from hark.forge.watcher import WATCH_LEARNER
            if action == "watch_start":
                return WATCH_LEARNER.start(
                    name=str(args.get("query") or params.get("name") or item_id or "custom_routine"),
                    trigger=str(params.get("trigger") or args.get("instruction") or ""),
                    store=store,
                )
            return WATCH_LEARNER.stop()
        except Exception as exc:
            return {"error": str(exc)}
    return {"error": f"Unknown forge action '{action}'."}
