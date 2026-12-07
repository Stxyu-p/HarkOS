"""Thread-safe multi-item ApprovalQueue enforcing the Tier 4 click-only invariant.

Hard Security Invariant:
    Any approval item with ``tier >= 4`` ALWAYS has ``click_only=True`` and MUST ONLY be
    answered with ``source="ui_click"``. Answering a Tier 4 item from voice or any other
    source raises ``PermissionError`` (mapped to HTTP 403 by the server).
"""

from __future__ import annotations

from dataclasses import dataclass, field
import threading
import time
from typing import Any, Callable, Optional
import uuid

TIER4_FORBIDDEN_MSG = "Tier 4 approvals require explicit UI click; voice approval is forbidden."


@dataclass
class ApprovalItem:
    """Single pending or resolved approval proposal."""

    id: str
    action: str
    summary: str
    detail: str
    tier: int
    click_only: bool
    payload: dict[str, Any] = field(default_factory=dict)
    status: str = "pending"
    created_at: float = 0.0
    expires_at: float = 0.0
    decided_at: Optional[float] = None
    decision_source: Optional[str] = None
    test_proof: Any = None
    callback: Optional[Callable[["ApprovalItem", bool], Any]] = field(default=None, repr=False)
    callback_result: Any = field(default=None, repr=False)

    def __post_init__(self) -> None:
        self.tier = int(self.tier)
        # Hard invariant: tier >= 4 is unconditionally click_only.
        self.click_only = bool(self.click_only or self.tier >= 4)

    def to_dict(self, now: Optional[float] = None) -> dict[str, Any]:
        ts_now = time.time() if now is None else now
        remaining = max(0.0, self.expires_at - ts_now) if self.status == "pending" else 0.0
        return {
            "id": self.id,
            "action": self.action,
            "summary": self.summary,
            "detail": self.detail,
            "tier": self.tier,
            "click_only": self.click_only,
            "payload": dict(self.payload),
            "status": self.status,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
            "decided_at": self.decided_at,
            "decision_source": self.decision_source,
            "test_proof": self.test_proof,
            "remaining_s": round(remaining, 2),
        }


class ApprovalQueue:
    """Thread-safe multi-item approval queue supporting Tiers 2, 3, and 4 (click-only)."""

    def __init__(self, *, clock: Optional[Callable[[], float]] = None) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._clock = clock or time.time
        self._items: dict[str, ApprovalItem] = {}

    def _now(self) -> float:
        return float(self._clock())

    def _expire_locked(self, now: float) -> list[ApprovalItem]:
        expired: list[ApprovalItem] = []
        for item in self._items.values():
            if item.status == "pending" and now >= item.expires_at:
                item.status = "expired"
                item.decided_at = now
                expired.append(item)
        if expired:
            self._cond.notify_all()
        return expired

    def propose(
        self,
        action: str,
        summary: str,
        detail: str = "",
        tier: int = 2,
        payload: Optional[dict[str, Any]] = None,
        ttl: float = 180.0,
        *,
        callback: Optional[Callable[[ApprovalItem, bool], Any]] = None,
        test_proof: Any = None,
    ) -> ApprovalItem:
        """Create and enqueue a new approval item."""
        tier_int = int(tier)
        now = self._now()
        ttl_s = max(0.01, float(ttl))
        item = ApprovalItem(
            id=f"apr_{uuid.uuid4().hex[:12]}",
            action=str(action or ""),
            summary=str(summary or ""),
            detail=str(detail or ""),
            tier=tier_int,
            click_only=tier_int >= 4,
            payload=dict(payload) if isinstance(payload, dict) else {},
            status="pending",
            created_at=now,
            expires_at=now + ttl_s,
            test_proof=test_proof,
            callback=callback,
        )
        with self._cond:
            self._expire_locked(now)
            self._items[item.id] = item
            self._cond.notify_all()
        return item

    def answer(
        self,
        approval_id: str,
        approve: bool,
        source: str = "ui_click",
    ) -> ApprovalItem:
        """Approve or reject a pending item, enforcing Tier 4 click-only security."""
        cb: Optional[Callable[[ApprovalItem, bool], Any]] = None
        approved = bool(approve)

        with self._cond:
            now = self._now()
            self._expire_locked(now)
            item = self._items.get(approval_id)
            if item is None:
                raise KeyError(f"Unknown approval id: {approval_id}")

            # HARD INVARIANT: check BEFORE any state mutation.
            if item.tier >= 4 and source != "ui_click":
                raise PermissionError(TIER4_FORBIDDEN_MSG)

            if item.status != "pending":
                raise ValueError(f"Approval {approval_id} is already {item.status}.")

            item.status = "approved" if approved else "rejected"
            item.decided_at = now
            item.decision_source = str(source or "ui_click")
            cb = item.callback
            self._cond.notify_all()

        if cb is not None:
            item.callback_result = cb(item, approved)
        return item

    def get(self, approval_id: str) -> Optional[ApprovalItem]:
        """Fetch an approval item by ID (expiring stale entries first)."""
        with self._cond:
            self._expire_locked(self._now())
            return self._items.get(approval_id)

    def list_pending(self) -> list[ApprovalItem]:
        """Return all currently pending approval items in creation order."""
        with self._cond:
            self._expire_locked(self._now())
            return [item for item in self._items.values() if item.status == "pending"]

    def list_all(self) -> list[ApprovalItem]:
        """Return all tracked approval items (pending and resolved)."""
        with self._cond:
            self._expire_locked(self._now())
            return list(self._items.values())

    def expire_stale(self) -> list[ApprovalItem]:
        """Explicitly expire any pending approvals past their TTL and return them."""
        with self._cond:
            return self._expire_locked(self._now())

    def attach_proof(self, approval_id: str, test_proof: Any) -> ApprovalItem:
        """Attach verification/test proof to an approval item."""
        with self._cond:
            item = self._items.get(approval_id)
            if item is None:
                raise KeyError(f"Unknown approval id: {approval_id}")
            item.test_proof = test_proof
            return item

    def wait(self, approval_id: str, timeout: Optional[float] = None) -> ApprovalItem:
        """Block until the item leaves 'pending' state or *timeout* elapses."""
        deadline = None if timeout is None else (time.monotonic() + max(0.0, float(timeout)))
        with self._cond:
            while True:
                self._expire_locked(self._now())
                item = self._items.get(approval_id)
                if item is None:
                    raise KeyError(f"Unknown approval id: {approval_id}")
                if item.status != "pending":
                    return item
                remaining_ttl = max(0.0, item.expires_at - self._now())
                wait_s = remaining_ttl
                if deadline is not None:
                    rem_timeout = deadline - time.monotonic()
                    if rem_timeout <= 0:
                        return item
                    wait_s = min(wait_s, rem_timeout)
                self._cond.wait(timeout=max(0.005, wait_s))

    def clear(self) -> None:
        with self._cond:
            self._items.clear()
            self._cond.notify_all()


SCOPE_GRANT_FORBIDDEN_MSG = "Scope approval grants require explicit UI click and are forbidden for Tier 4."


class ApprovalScopeStore:
    """In-memory call-scoped permission grants for Tier 2-3 actions (strictly click-only)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._scopes: dict[str, int] = {}

    def grant(self, scope_key: str, *, tier: int = 2, source: str = "ui_click") -> str:
        key = str(scope_key or "").strip()
        if not key:
            raise ValueError("scope_key is required.")
        tier_int = int(tier)
        if tier_int >= 4 or str(source or "") != "ui_click":
            raise PermissionError(SCOPE_GRANT_FORBIDDEN_MSG)
        with self._lock:
            prev = self._scopes.get(key, 0)
            self._scopes[key] = max(prev, tier_int)
        return key

    def is_allowed(self, scope_key: str, tier: int) -> bool:
        tier_int = int(tier)
        if tier_int >= 4:
            return False
        key = str(scope_key or "").strip()
        if not key:
            return False
        with self._lock:
            granted_tier = self._scopes.get(key, 0)
            return granted_tier >= tier_int

    def list_scopes(self) -> list[str]:
        with self._lock:
            return sorted(self._scopes.keys())

    def clear(self) -> int:
        with self._lock:
            n = len(self._scopes)
            self._scopes.clear()
            return n


APPROVAL_QUEUE = ApprovalQueue()
APPROVAL_SCOPES = ApprovalScopeStore()
