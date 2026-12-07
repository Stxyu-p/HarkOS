"""Smart Model Routing powered by gemini-decision-1 with strict fail-closed fallback.

- ``classify_browser_click``: preserves Tiers 0 | 2 | 3 | 4; runs deterministic policy first
  (never downgrading Tier 3/4), keeps generic/empty labels at Tier 2, and bounds optional
  ``gemini-decision-1`` calls to a single <= 1.8s wall-clock deadline (failing closed to Tier 2).
- ``select_widget``: selects a starter Forge widget according to ``visual_widgets_mode``
  (``off`` | ``on_demand`` | ``smart_auto``).
"""

from __future__ import annotations

import os
import re
from typing import Any, Callable, Optional, Sequence

from hark.core import policy as policy_mod
from hark.llm.models import MODEL_REGISTRY
from hark.llm.pool import API_ROOT, DECISION_MODEL, POOL, _post_json

_BENIGN_NAV_RE = re.compile(
    r"\b(next|prev|previous|more|read|open|show|expand|collapse|tab|chapter|page|"
    r"home|back|forward|article|episode|section|video|track|song|result|menu|toc|contents)\b|"
    r"(ตอนต่อไป|หน้าถัดไป|ตอนก่อนหน้า|อ่านต่อ|เปิดดู|เล่นเพลง|ข้าม|ขยาย|แท็บ)",
    re.IGNORECASE,
)

_GENERIC_LABEL_RE = re.compile(r"^(?:control|button|link|element|item)\s*\d*$", re.IGNORECASE)

_WIDGET_KEYWORDS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("compare_table", re.compile(r"\b(compare|comparison|vs|versus|pros?\s+and\s+cons?)\b|เปรียบเทียบ|เทียบข้อดี", re.I)),
    ("diagram", re.compile(r"\b(diagram|flowchart|architecture|pipeline|flow)\b|แผนภาพ|ไดอะแกรม|โครงสร้าง", re.I)),
    ("chart", re.compile(r"\b(chart|graph|bar\s*chart|benchmark|metrics)\b|กราฟ|สถิติ", re.I)),
    ("code_diff", re.compile(r"\b(diff|before\s+and\s+after|patch)\b|เทียบโค้ด|แก้โค้ด", re.I)),
    ("step_guide", re.compile(r"\b(steps?|checklist|roadmap|guide)\b|ขั้นตอน|เช็กลิสต์", re.I)),
    ("animated_scene", re.compile(r"\b(animate|animation|visuali[sz]e|scene|illustrate)\b|ภาพประกอบ|อนิเมชัน", re.I)),
)

_EXPLICIT_VISUAL_RE = re.compile(
    r"\b(show|draw|render|visual|widget|diagram|chart|table|diff|checklist|scene|card)\b|"
    r"(วาด|โชว์|แสดง|แผนภาพ|ตาราง|กราฟ|ภาพประกอบ|เปรียบเทียบ)",
    re.IGNORECASE,
)


def _single_shot_decision(
    input_text: str,
    questions: dict[str, dict[str, Any]],
    *,
    timeout_s: float = 1.8,
) -> dict[str, Any]:
    """Bounded single-attempt call to gemini-decision-1 (never loops across 10 keys)."""
    keys = POOL.candidate_keys(DECISION_MODEL, scope="decision")
    if not keys:
        return {}
    key = keys[0]
    payload = {"model": DECISION_MODEL, "input": str(input_text or "")[:1200], "questions": questions}
    try:
        raw = _post_json(f"{API_ROOT}/v1beta/decisions", key, payload, timeout=max(0.5, min(float(timeout_s), 1.8)))
        POOL.mark_ok(key, DECISION_MODEL, scope="decision")
        MODEL_REGISTRY.record_usage(DECISION_MODEL, ok=True)
        answers = raw.get("answers") if isinstance(raw, dict) else {}
        return answers if isinstance(answers, dict) else {}
    except Exception as exc:
        status = int(getattr(exc, "status", 0) or 0)
        MODEL_REGISTRY.record_usage(DECISION_MODEL, ok=False, rate_limited=(status == 429))
        if status in (401, 403, 429):
            POOL.mark_cooldown(key, DECISION_MODEL, 60.0, scope="decision")
        return {}


class SmartRouter:
    """Fast fail-closed router backed by gemini-decision-1 + deterministic policy guards."""

    def __init__(
        self,
        *,
        decision_fn: Optional[Callable[[str, dict[str, dict[str, Any]]], dict[str, Any]]] = None,
        timeout_s: float = 1.8,
    ) -> None:
        self._decision_fn = decision_fn
        self._timeout_s = max(0.3, min(float(timeout_s), 1.8))

    def _ask_decision(self, text: str, questions: dict[str, dict[str, Any]]) -> dict[str, Any]:
        if self._decision_fn is not None:
            try:
                return self._decision_fn(text, questions) or {}
            except Exception:
                return {}
        if os.environ.get("PYTEST_CURRENT_TEST"):
            return {}
        return _single_shot_decision(text, questions, timeout_s=self._timeout_s)

    def classify_browser_click(
        self,
        label: str,
        url: str = "",
        *,
        use_llm: bool = True,
    ) -> int:
        """Return safe approval tier (0 | 2 | 3 | 4) for a browser click target."""
        clean = str(label or "").strip()
        # 1. Empty or generic synthetic labels always fail-closed to Tier 2 (no LLM call)
        if not clean or _GENERIC_LABEL_RE.match(clean) or clean.lower().startswith(("control ", "button ", "link ")):
            return 2

        # 2. Deterministic safety policy ALWAYS runs first — Tier 3/4 can NEVER be downgraded
        classified = policy_mod.classify_desktop_action("click", clean)
        tier = int(classified.get("tier", 2))
        if tier >= 3 or classified.get("risky"):
            return max(2, min(tier, 4))

        # 3. Deterministic benign read/navigation controls -> Tier 0
        if _BENIGN_NAV_RE.search(clean):
            return 0

        # 4. Ambiguous natural-language label -> bounded gemini-decision-1 check (fail-closed Tier 2)
        if not use_llm:
            return 2

        answers = self._ask_decision(
            f"Browser click target: label={clean!r}, url={str(url or '')[:160]!r}",
            {
                "risk": {
                    "type": "choice",
                    "prompt": "Classify clicking this web element.",
                    "choices": ["safe_read", "state_change", "outbound", "destructive"],
                }
            },
        )
        ans = answers.get("risk") if isinstance(answers, dict) else None
        val = str(ans.get("value") if isinstance(ans, dict) else (ans or "")).strip().lower()
        if val == "safe_read":
            return 0
        if val == "outbound":
            return 3
        if val == "destructive":
            return 4
        return 2  # Fail-closed on unknown/timeout/offline

    def select_widget(
        self,
        intent: str,
        *,
        mode: str = "on_demand",
        available_widgets: Optional[Sequence[str]] = None,
        use_llm: bool = False,
    ) -> Optional[str]:
        """Select the best starter widget ID for a user intent, respecting visual_widgets_mode."""
        eff_mode = str(mode or "on_demand").strip().lower()
        if eff_mode == "off":
            return None
        text = str(intent or "").strip()
        if not text:
            return None
        allowed = set(available_widgets) if available_widgets else {wid for wid, _ in _WIDGET_KEYWORDS}

        if eff_mode == "on_demand" and not _EXPLICIT_VISUAL_RE.search(text):
            return None

        for wid, rx in _WIDGET_KEYWORDS:
            if wid in allowed and rx.search(text):
                return wid

        if eff_mode == "smart_auto" and use_llm:
            choices = ["none", *sorted(allowed)]
            answers = self._ask_decision(
                f"User intent: {text[:400]}",
                {"widget": {"type": "choice", "prompt": "Best visual widget or none.", "choices": choices}},
            )
            ans = answers.get("widget") if isinstance(answers, dict) else None
            val = str(ans.get("value") if isinstance(ans, dict) else (ans or "")).strip().lower()
            if val in allowed:
                return val
        return None


SMART_ROUTER = SmartRouter()
