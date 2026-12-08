"""Shared result contract for browser actions across BSK and Playwright."""

from __future__ import annotations

from typing import Any, Optional


def action_unknown_result(
    action: str,
    detail: str = "",
    *,
    driver: Optional[str] = None,
    target: Any = None,
) -> dict[str, Any]:
    """Report an invoked action whose dispatch/effect cannot be established."""
    result: dict[str, Any] = {
        "code": "browser_action_outcome_unknown",
        "action": action,
        "outcome": "unknown",
        "dispatch_state": "unknown",
        "retry_safe": False,
        "retryable": False,
        "recovery_action": "snapshot_and_inspect",
        "recovery_hint": (
            "The action may have completed before the error. Take a fresh snapshot and inspect "
            "the current page state; do not repeat the action automatically."
        ),
        "verification": {
            "command_completed": False,
            "reported_ok": None,
            "effect_confirmed": False,
            "verification_level": "unknown",
        },
    }
    if detail:
        result["error"] = str(detail)
    if driver:
        result["driver"] = driver
    if target is not None:
        result["ref"] = target
    return result


def action_completed_result(
    action: str,
    target: Any,
    *,
    driver: str,
    reported_ok: Optional[bool],
    effect_confirmed: bool = False,
    verification: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Report a completed command separately from independent effect confirmation."""
    confirmed = bool(effect_confirmed)
    checks: dict[str, Any] = dict(verification or {})
    checks.update({
        "command_completed": True,
        "reported_ok": reported_ok,
        "effect_confirmed": confirmed,
        "verification_level": "effect_confirmed" if confirmed else "command_acknowledged",
    })
    result: dict[str, Any] = {
        "status": "clicked" if action == "click" else "filled",
        "driver": driver,
        "ref": target,
        "outcome": "effect_confirmed" if confirmed else "command_completed_unverified",
        "dispatch_state": "dispatched",
        "retry_safe": False,
        "retryable": False,
        "recovery_action": "none" if confirmed else "snapshot_and_inspect",
        "verification": checks,
    }
    if not confirmed:
        result["recovery_hint"] = (
            "The command completed but the page-level effect is not confirmed. Take a fresh "
            "snapshot and inspect the current page state; do not repeat the action automatically."
        )
    return result


def action_rejected_result(
    action: str,
    detail: str,
    *,
    driver: Optional[str] = None,
    target: Any = None,
    code: str = "browser_action_rejected_before_dispatch",
    verification_level: str = "precondition_rejected",
) -> dict[str, Any]:
    """Report a known validation/precondition failure before input dispatch."""
    result: dict[str, Any] = {
        "error": str(detail),
        "code": code,
        "action": action,
        "outcome": "rejected_before_dispatch",
        "dispatch_state": "not_dispatched",
        "action_dispatched": False,
        "retry_safe": False,
        "retryable": False,
        "recovery_action": "snapshot_and_inspect",
        "recovery_hint": (
            "No input was dispatched. Take a fresh snapshot, inspect the target and its current "
            "state, then make a new decision before acting."
        ),
        "verification": {
            "command_completed": False,
            "reported_ok": None,
            "effect_confirmed": False,
            "verification_level": verification_level,
        },
    }
    if driver:
        result["driver"] = driver
    if target is not None:
        result["ref"] = target
    return result
