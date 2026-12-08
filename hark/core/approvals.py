"""Thread-safe multi-item ApprovalQueue enforcing server-verifiable UI click proofs.

Hard Security Invariant:
    Any approval item with ``tier >= 4`` ALWAYS has ``click_only=True`` and MUST ONLY be
    answered with ``source="ui_click"`` backed by a server-issued, single-use, session-bound
    proof. Answering a Tier 4 item from voice, missing source, forged ``source="ui_click"``,
    or an invalid/replayed/expired/cross-session proof raises ``PermissionError`` (HTTP 403).
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import hashlib
import hmac
import json
import secrets
import threading
import time
from typing import Any, Callable, Optional
import uuid

TIER4_FORBIDDEN_MSG = "Tier 4 approvals require explicit UI click; voice approval is forbidden."
TIER4_PROOF_REQUIRED_MSG = (
    "Tier 4 approvals require a server-verifiable UI click proof; forged source='ui_click' is forbidden."
)
SCOPE_GRANT_FORBIDDEN_MSG = (
    "Scope approval grants require a verified explicit UI click proof and are forbidden for Tier 4."
)


def _canonical_digest(action: str, payload: dict[str, Any]) -> str:
    raw = json.dumps(
        {"action": str(action or ""), "payload": payload if isinstance(payload, dict) else {}},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True)
class ApprovalReceipt:
    """Server-verified proof receipt proving a single-use UI click approval occurred."""

    approval_id: str
    action: str
    session_id: str
    nonce: str
    verified_at: float
    kind: str = "ui_click"


class UISessionRegistry:
    """Server-side registry binding HttpOnly UI session cookies to per-session UI tokens."""

    def __init__(self, *, max_sessions: int = 128) -> None:
        self._lock = threading.Lock()
        self._max_sessions = max(8, int(max_sessions))
        self._sessions: dict[str, str] = {}

    def create_session(self) -> tuple[str, str]:
        sid = f"uis_{secrets.token_urlsafe(24)}"
        token = secrets.token_urlsafe(24)
        with self._lock:
            if len(self._sessions) >= self._max_sessions:
                oldest = next(iter(self._sessions))
                self._sessions.pop(oldest, None)
            self._sessions[sid] = token
        return sid, token

    def ensure_session(self, existing_session_id: Optional[str]) -> tuple[str, str, bool]:
        sid = str(existing_session_id or "").strip()
        if sid:
            with self._lock:
                tok = self._sessions.get(sid)
                if tok:
                    return sid, tok, False
        new_sid, new_tok = self.create_session()
        return new_sid, new_tok, True

    def verify(self, session_id: Optional[str], ui_token: Optional[str]) -> bool:
        sid = str(session_id or "").strip()
        tok = str(ui_token or "").strip()
        if not sid or not tok:
            return False
        with self._lock:
            expected = self._sessions.get(sid)
        if not expected:
            return False
        return hmac.compare_digest(expected, tok)

    def clear(self) -> None:
        with self._lock:
            self._sessions.clear()


class SingleUseProofAuthority:
    """HMAC-SHA256 single-use proof issuer/verifier bound to target id, action/payload, and session."""

    def __init__(self, *, clock: Optional[Callable[[], float]] = None) -> None:
        self._lock = threading.Lock()
        self._clock = clock or time.time
        self._secret = secrets.token_bytes(32)
        self._used_nonces: dict[str, float] = {}

    def _now(self) -> float:
        return float(self._clock())

    def _sign(self, payload_b64: str) -> str:
        return hmac.new(self._secret, payload_b64.encode("ascii"), hashlib.sha256).hexdigest()

    def _prune_nonces_locked(self, now: float) -> None:
        if len(self._used_nonces) < 512:
            return
        cutoff = now
        stale = [n for n, exp in self._used_nonces.items() if exp < cutoff]
        for n in stale:
            self._used_nonces.pop(n, None)

    def issue(
        self,
        target_id: str,
        action: str,
        payload: dict[str, Any],
        *,
        session_id: str,
        ttl: float = 60.0,
    ) -> dict[str, Any]:
        sid = str(session_id or "").strip()
        if not sid:
            raise PermissionError("A verified UI session is required to issue an approval proof.")
        tid = str(target_id or "").strip()
        if not tid:
            raise ValueError("target_id is required.")
        now = self._now()
        exp = now + max(1.0, min(float(ttl), 300.0))
        claims = {
            "v": 1,
            "aid": tid,
            "act": str(action or ""),
            "dig": _canonical_digest(action, payload),
            "sid": sid,
            "nonce": secrets.token_urlsafe(16),
            "exp": exp,
        }
        raw = json.dumps(claims, sort_keys=True, separators=(",", ":")).encode("utf-8")
        b64 = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
        sig = self._sign(b64)
        return {
            "proof": f"{b64}.{sig}",
            "approval_id": tid,
            "session_id": sid,
            "expires_at": exp,
        }

    def verify_and_consume(
        self,
        target_id: str,
        action: str,
        payload: dict[str, Any],
        proof: Optional[str],
        *,
        session_id: Optional[str],
    ) -> ApprovalReceipt:
        raw_proof = str(proof or "").strip()
        sid = str(session_id or "").strip()
        if not raw_proof or "." not in raw_proof:
            raise PermissionError("Missing or malformed approval proof.")
        if not sid:
            raise PermissionError("Approval proof session mismatch: UI session is required.")
        b64, sig = raw_proof.split(".", 1)
        expected_sig = self._sign(b64)
        if not hmac.compare_digest(expected_sig, sig):
            raise PermissionError("Invalid approval proof signature.")
        try:
            padded = b64 + "=" * (-len(b64) % 4)
            claims = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8"))
        except Exception as exc:
            raise PermissionError("Corrupted approval proof.") from exc
        if not isinstance(claims, dict) or claims.get("v") != 1:
            raise PermissionError("Unsupported approval proof version.")
        nonce = str(claims.get("nonce") or "").strip()
        if not nonce:
            raise PermissionError("Approval proof is missing nonce.")

        now = self._now()
        with self._lock:
            if nonce in self._used_nonces:
                raise PermissionError("Approval proof has already been used (replay rejected).")
            if not hmac.compare_digest(str(claims.get("sid") or ""), sid):
                raise PermissionError("Approval proof session mismatch.")
            if str(claims.get("aid") or "") != str(target_id or ""):
                raise PermissionError("Approval proof does not match target approval item.")
            exp = float(claims.get("exp") or 0.0)
            if now > exp:
                raise PermissionError("Approval proof has expired.")
            if str(claims.get("act") or "") != str(action or ""):
                raise PermissionError("Approval proof action mismatch.")
            if not hmac.compare_digest(str(claims.get("dig") or ""), _canonical_digest(action, payload)):
                raise PermissionError("Approval proof payload mismatch.")
            self._used_nonces[nonce] = exp
            self._prune_nonces_locked(now)

        return ApprovalReceipt(
            approval_id=str(target_id),
            action=str(action or ""),
            session_id=sid,
            nonce=nonce,
            verified_at=now,
            kind="ui_click",
        )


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
    approval_receipt: Optional[ApprovalReceipt] = field(default=None, repr=False)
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
            "proof_verified": self.approval_receipt is not None,
            "test_proof": self.test_proof,
            "remaining_s": round(remaining, 2),
        }


class ApprovalQueue:
    """Thread-safe multi-item approval queue supporting Tiers 2, 3, and 4 (proof-locked click-only)."""

    def __init__(self, *, clock: Optional[Callable[[], float]] = None) -> None:
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._clock = clock or time.time
        self._items: dict[str, ApprovalItem] = {}
        self._proofs = SingleUseProofAuthority(clock=self._clock)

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

    def issue_proof(
        self,
        approval_id: str,
        *,
        session_id: str,
        approve: bool = True,
        ttl: float = 60.0,
    ) -> dict[str, Any]:
        """Mint a server-verifiable single-use UI click proof bound to an active pending approval."""
        with self._cond:
            now = self._now()
            self._expire_locked(now)
            item = self._items.get(approval_id)
            if item is None:
                raise KeyError(f"Unknown approval id: {approval_id}")
            if item.status != "pending":
                raise ValueError(f"Approval {approval_id} is already {item.status}.")
            remaining = max(1.0, item.expires_at - now)
            effective_ttl = min(max(1.0, float(ttl)), remaining)
            proof_payload = dict(item.payload) if isinstance(item.payload, dict) else {}
            proof_payload["__approval_decision__"] = bool(approve)
            return self._proofs.issue(
                item.id,
                item.action,
                proof_payload,
                session_id=session_id,
                ttl=effective_ttl,
            )

    def answer(
        self,
        approval_id: str,
        approve: bool,
        source: str = "ui_click",
        *,
        proof: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> ApprovalItem:
        """Approve or reject a pending item, enforcing server-verifiable Tier 4 click-only proofs."""
        cb: Optional[Callable[[ApprovalItem, bool], Any]] = None
        approved = bool(approve)
        receipt: Optional[ApprovalReceipt] = None

        with self._cond:
            now = self._now()
            self._expire_locked(now)
            item = self._items.get(approval_id)
            if item is None:
                raise KeyError(f"Unknown approval id: {approval_id}")

            # HARD INVARIANT: check Tier 4 source & cryptographic proof BEFORE any state mutation.
            if item.tier >= 4:
                if source != "ui_click":
                    raise PermissionError(TIER4_FORBIDDEN_MSG)
                if not proof or not session_id:
                    raise PermissionError(TIER4_PROOF_REQUIRED_MSG)
                proof_payload = dict(item.payload) if isinstance(item.payload, dict) else {}
                proof_payload["__approval_decision__"] = approved
                receipt = self._proofs.verify_and_consume(
                    item.id, item.action, proof_payload, proof, session_id=session_id
                )
            elif proof:
                proof_payload = dict(item.payload) if isinstance(item.payload, dict) else {}
                proof_payload["__approval_decision__"] = approved
                receipt = self._proofs.verify_and_consume(
                    item.id, item.action, proof_payload, proof, session_id=session_id
                )

            if item.status != "pending":
                raise ValueError(f"Approval {approval_id} is already {item.status}.")

            item.status = "approved" if approved else "rejected"
            item.decided_at = now
            item.decision_source = str(source or "ui_click")
            item.approval_receipt = receipt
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


class ApprovalScopeStore:
    """In-memory call-scoped permission grants for Tier 2-3 actions (verified UI click proof only)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._scopes: dict[str, int] = {}

    def grant(
        self,
        scope_key: str,
        *,
        tier: int = 2,
        source: str = "ui_click",
        approval_receipt: Optional[ApprovalReceipt] = None,
    ) -> str:
        key = str(scope_key or "").strip()
        if not key:
            raise ValueError("scope_key is required.")
        tier_int = int(tier)
        if tier_int >= 4 or str(source or "") != "ui_click":
            raise PermissionError(SCOPE_GRANT_FORBIDDEN_MSG)
        if (
            not isinstance(approval_receipt, ApprovalReceipt)
            or approval_receipt.kind != "ui_click"
            or not approval_receipt.nonce
            or not approval_receipt.session_id
        ):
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


UI_SESSIONS = UISessionRegistry()
EDIT_PROOFS = SingleUseProofAuthority()
APPROVAL_QUEUE = ApprovalQueue()
APPROVAL_SCOPES = ApprovalScopeStore()
