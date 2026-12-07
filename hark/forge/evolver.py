"""Unified Forge Routine Executor, Verify-Before-Activate Gate & Self-Evolver.

Enforces:
- Canonical routine step tool allowlist (forbids recursion/perimeter tools).
- Upfront max-tier calculation and non-escalating per-step execution.
- Runtime-safe rejection of banned model ``gemma-4-31b-it`` (raises ``ValueError``, never ``assert``).
- Overlap detection (>= 0.72) proposing merge over duplication.
- Verify-Before-Activate smoke testing for all 4 Forge kinds.
"""

from __future__ import annotations

import copy
import json
import re
from typing import Any, Callable, Optional

from hark.core.policy import secret_block_reason
from hark.forge.router import find_overlap
from hark.forge.sandbox import run_sandboxed_script, validate_script_ast
from hark.forge.store import FORGE_STORE, ForgeStore, VALID_KINDS, validate_css_selector
from hark.forge.widgets import render_widget
from hark.tools.registry import _scan_args_for_secrets

ALLOWED_ROUTINE_TOOLS: frozenset[str] = frozenset({
    "files", "screen", "act", "browser", "ask_web", "read_aloud",
    "set_timer", "recall_memory", "remember", "shell", "local_mcp",
})

BANNED_MODELS: frozenset[str] = frozenset({"gemma-4-31b-it"})
_PLACEHOLDER_RE = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")


def check_model_allowed(model_id: str) -> str:
    """Runtime-safe guard ensuring banned models like gemma-4-31b-it are never used."""
    mid = str(model_id or "").strip().lower()
    if mid in BANNED_MODELS:
        raise ValueError(f"Model '{model_id}' is permanently banned from Hark Forge.")
    return str(model_id or "").strip()


def _subst_value(val: Any, params: dict[str, Any]) -> Any:
    if isinstance(val, str):
        return _PLACEHOLDER_RE.sub(lambda m: str(params.get(m.group(1), "")), val)
    if isinstance(val, dict):
        return {k: _subst_value(v, params) for k, v in val.items()}
    if isinstance(val, list):
        return [_subst_value(v, params) for v in val]
    return val


def render_routine_steps(steps: list[dict[str, Any]], params: dict[str, Any] | None = None) -> tuple[list[dict[str, Any]], Optional[str]]:
    """Validate routine step allowlist, substitute {{params}}, and scan rendered args for secrets."""
    if not isinstance(steps, list) or not steps:
        return [], "Routine must contain at least one step."
    if len(steps) > 20:
        return [], "Routine exceeds maximum of 20 steps."
    p = dict(params or {})
    rendered: list[dict[str, Any]] = []
    for idx, step in enumerate(steps):
        if not isinstance(step, dict):
            return [], f"Step {idx + 1} must be an object."
        tool = str(step.get("tool") or "").strip()
        if tool not in ALLOWED_ROUTINE_TOOLS:
            return [], f"Tool '{tool}' is not allowed inside Forge routines."
        raw_args = step.get("args") if isinstance(step.get("args"), dict) else {}
        args = _subst_value(raw_args, p)
        if not isinstance(args, dict):
            args = {}
        secret_err = _scan_args_for_secrets(args, secret_block_reason)
        if secret_err:
            return [], f"Step {idx + 1} blocked by secret guard: {secret_err}"
        rendered.append({"tool": tool, "args": args})
    return rendered, None


def compute_routine_max_tier(
    steps: list[dict[str, Any]],
    params: dict[str, Any] | None,
    *,
    tier_fn: Callable[[str, dict[str, Any]], int],
) -> tuple[int, list[str]]:
    """Compute maximum tier across all rendered routine steps upfront (fail-closed)."""
    rendered, err = render_routine_steps(steps, params)
    if err:
        return 4, [err]
    max_t = 0
    mutating_notes: list[str] = []
    for step in rendered:
        t = int(tier_fn(step["tool"], step["args"]))
        if t > max_t:
            max_t = t
        if t >= 2:
            mutating_notes.append(f"T{t} {step['tool']}({json.dumps(step['args'], ensure_ascii=False)[:80]})")
    return max_t, mutating_notes


def verify_forge_item(item: dict[str, Any]) -> tuple[bool, str]:
    """Verify-Before-Activate deterministic smoke check for every Forge kind."""
    kind = str(item.get("kind") or "").strip().lower()
    if kind not in VALID_KINDS:
        return False, f"Unsupported kind '{kind}'."
    spec = item.get("spec") if isinstance(item.get("spec"), dict) else {}
    smoke = item.get("smoke_input") if isinstance(item.get("smoke_input"), dict) else {}

    if kind == "widget":
        out = render_widget(item, smoke)
        return (True, "") if out.get("ok") else (False, str(out.get("error") or "Widget render failed"))

    if kind == "adapter":
        sels = spec.get("selectors")
        if not isinstance(sels, dict) or not sels:
            return False, "Adapter requires a non-empty spec.selectors object."
        for k, v in sels.items():
            ok, reason = validate_css_selector(str(v))
            if not ok:
                return False, f"Selector '{k}': {reason}"
        return True, ""

    if kind == "routine":
        steps = spec.get("steps")
        _, err = render_routine_steps(steps if isinstance(steps, list) else [], smoke)
        return (False, err) if err else (True, "")

    if kind == "script":
        source = str(spec.get("source") or "")
        ok, reason = validate_script_ast(source)
        if not ok:
            return False, reason
        res = run_sandboxed_script(source, smoke, timeout_s=5.0)
        return (True, "") if res.get("ok") else (False, f"Smoke test failed: {res.get('error')}")

    return False, f"Unhandled kind '{kind}'."


def execute_routine(
    item: dict[str, Any],
    params: dict[str, Any] | None,
    *,
    tool_runner: Callable[[str, dict[str, Any], dict[str, Any]], dict[str, Any]],
    tier_fn: Callable[[str, dict[str, Any]], int],
    outer_approved_tier: int = 0,
    approval_source: str = "",
) -> dict[str, Any]:
    """Execute routine steps sequentially with strict non-escalating approval propagation."""
    spec = item.get("spec") if isinstance(item.get("spec"), dict) else {}
    rendered, err = render_routine_steps(spec.get("steps") or [], params)
    if err:
        return {"ok": False, "error": err}

    results: list[dict[str, Any]] = []
    for idx, step in enumerate(rendered, start=1):
        step_tier = int(tier_fn(step["tool"], step["args"]))
        # NEVER escalate approval past outer_approved_tier and NEVER bypass Tier 4 ui_click
        step_ctx: dict[str, Any] = {}
        if step_tier <= outer_approved_tier and (step_tier < 4 or approval_source == "ui_click"):
            if step_tier >= 2:
                step_ctx["approved"] = True
                step_ctx["approval_source"] = approval_source or "ui_click"
        out = tool_runner(step["tool"], step["args"], step_ctx)
        results.append({"step": idx, "tool": step["tool"], "output": out})
        if isinstance(out, dict) and (out.get("error") or out.get("status") == "needs_approval"):
            return {
                "ok": False,
                "status": out.get("status") or "error",
                "error": str(out.get("error") or f"Step {idx} ({step['tool']}) paused or failed."),
                "completed_steps": results,
            }
    return {"ok": True, "status": "ok", "id": item.get("id"), "steps": results}


class ForgeEvolver:
    """Governed CRUD, Overlap-Merge, Verify-Before-Activate & Brain-assisted Forge synthesis."""

    def __init__(self, store: Optional[ForgeStore] = None) -> None:
        self.store = store or FORGE_STORE

    def create_or_update(
        self,
        candidate: dict[str, Any],
        *,
        force_new: bool = False,
        update_existing: bool = False,
    ) -> dict[str, Any]:
        ok, reason = verify_forge_item(candidate)
        if not ok:
            return {"ok": False, "error": f"Verify-Before-Activate rejected: {reason}"}

        existing = self.store.get_item(str(candidate.get("id") or ""))
        if existing is None and not force_new and not update_existing:
            ov = find_overlap(candidate, self.store.list_items())
            if ov is not None:
                dup, score = ov
                return {
                    "ok": False,
                    "status": "overlap_detected",
                    "overlap_id": dup["id"],
                    "overlap_score": score,
                    "suggestion": f"Overlaps existing '{dup['id']}' ({score:.0%}). Use action='merge' or force_new=true.",
                }

        saved = self.store.upsert_item(candidate)
        return {"ok": True, "status": "updated" if existing else "created", "item": saved}

    def merge_items(self, target_id: str, source_ids: list[str]) -> dict[str, Any]:
        target = self.store.get_item(target_id)
        if target is None:
            return {"ok": False, "error": f"Target Forge item '{target_id}' not found."}
        merged = copy.deepcopy(target)
        trigs = list(merged.get("triggers") or [])
        merged_sources: list[str] = []
        for sid in source_ids:
            if sid == target_id:
                continue
            src = self.store.get_item(sid)
            if src is None or src.get("kind") != target.get("kind"):
                continue
            for t in (src.get("triggers") or []):
                if t not in trigs:
                    trigs.append(t)
            if target.get("kind") == "adapter":
                sels = dict((merged.get("spec") or {}).get("selectors") or {})
                sels.update((src.get("spec") or {}).get("selectors") or {})
                merged.setdefault("spec", {})["selectors"] = sels
            merged_sources.append(sid)
        merged["triggers"] = trigs[:20]
        ok, reason = verify_forge_item(merged)
        if not ok:
            return {"ok": False, "error": f"Merged item failed verification: {reason}"}
        saved = self.store.upsert_item(merged)
        for sid in merged_sources:
            try:
                self.store.delete_item(sid)
            except Exception:
                pass
        return {"ok": True, "status": "merged", "item": saved, "merged_ids": merged_sources}

    def synthesize_with_brain(
        self,
        instruction: str,
        *,
        kind: str = "routine",
        brain: Any = None,
        model: str = "",
    ) -> dict[str, Any]:
        """Ask BrainClient to draft a Forge item JSON while rejecting banned models."""
        if model:
            check_model_allowed(model)
        if brain is not None:
            cfg = getattr(brain, "config", None)
            if cfg is not None and getattr(cfg, "model", ""):
                check_model_allowed(str(cfg.model))
        if brain is None:
            return {"ok": False, "error": "No BrainClient available for Forge synthesis."}
        sys_prompt = (
            f"Draft a single Hark Forge '{kind}' item as strict JSON with keys: "
            "id, kind, name, description, triggers, spec, smoke_input. "
            "Never use disallowed imports or external network scripts."
        )
        reply = brain.chat([{"role": "user", "content": str(instruction or "")}], system=sys_prompt, max_tokens=900)
        text = str((reply or {}).get("text") or "").strip()
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            return {"ok": False, "error": "Brain did not return valid Forge item JSON."}
        try:
            draft = json.loads(m.group(0))
        except ValueError as exc:
            return {"ok": False, "error": f"Invalid JSON from Brain: {exc}"}
        if not isinstance(draft, dict):
            return {"ok": False, "error": "Forge draft must be a JSON object."}
        draft.setdefault("kind", kind)
        return self.create_or_update(draft)
