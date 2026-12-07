"""Sub-millisecond pure in-memory router & overlap detector for Unified Forge."""

from __future__ import annotations

import re
from typing import Any, Optional, Sequence

_TOKEN_RE = re.compile(r"[a-z0-9\u0E00-\u0E7F]+", re.IGNORECASE)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip()).casefold()


def _trigrams(text: str) -> set[str]:
    s = re.sub(r"\s+", "", _norm(text))
    if len(s) < 3:
        return {s} if s else set()
    return {s[i : i + 3] for i in range(len(s) - 2)}


def _tokens(text: str) -> set[str]:
    return {m.group(0).casefold() for m in _TOKEN_RE.finditer(str(text or ""))}


def _jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _similarity(query: str, target: str) -> float:
    qn, tn = _norm(query), _norm(target)
    if not qn or not tn:
        return 0.0
    if qn == tn:
        return 1.0
    if tn in qn or qn in tn:
        return max(0.82, min(len(qn), len(tn)) / max(len(qn), len(tn)))
    tok_sim = _jaccard(_tokens(qn), _tokens(tn))
    tri_sim = _jaccard(_trigrams(qn), _trigrams(tn))
    return 0.55 * tok_sim + 0.45 * tri_sim


def resolve_forge_item(
    query: str,
    items: Sequence[dict[str, Any]],
    *,
    kind: Optional[str] = None,
    threshold: float = 0.55,
) -> Optional[dict[str, Any]]:
    """Resolve a spoken Thai/English query or exact id to the best Forge item in <1ms."""
    q = _norm(query)
    if not q:
        return None
    pool = [it for it in items if not kind or it.get("kind") == kind]
    # 1. Exact ID or trigger match
    for it in pool:
        if _norm(it.get("id", "")) == q:
            return it
    for it in pool:
        for trig in (it.get("triggers") or ()):
            tn = _norm(trig)
            if tn and (tn == q or tn in q):
                return it
    # 2. Best token+trigram score across name, triggers, description
    best: Optional[dict[str, Any]] = None
    best_score = 0.0
    for it in pool:
        candidates = [str(it.get("id") or ""), str(it.get("name") or ""), str(it.get("description") or "")]
        candidates.extend(str(t) for t in (it.get("triggers") or ()))
        score = max((_similarity(q, c) for c in candidates if c), default=0.0)
        if score > best_score:
            best_score = score
            best = it
    return best if best is not None and best_score >= threshold else None


def find_overlap(
    candidate: dict[str, Any],
    items: Sequence[dict[str, Any]],
    *,
    threshold: float = 0.72,
) -> Optional[tuple[dict[str, Any], float]]:
    """Detect whether a new Forge item substantially overlaps an existing item of the same kind."""
    kind = str(candidate.get("kind") or "").lower()
    cid = _norm(candidate.get("id", ""))
    cand_trigs = {_norm(t) for t in (candidate.get("triggers") or ()) if _norm(t)}
    cand_text = f"{candidate.get('name', '')} {candidate.get('description', '')} {' '.join(cand_trigs)}"
    cand_steps = [str(s.get("tool") or "") for s in ((candidate.get("spec") or {}).get("steps") or []) if isinstance(s, dict)]

    best_item: Optional[dict[str, Any]] = None
    best_score = 0.0
    for existing in items:
        if str(existing.get("kind") or "").lower() != kind:
            continue
        if _norm(existing.get("id", "")) == cid:
            continue
        ex_trigs = {_norm(t) for t in (existing.get("triggers") or ()) if _norm(t)}
        ex_text = f"{existing.get('name', '')} {existing.get('description', '')} {' '.join(ex_trigs)}"
        trig_overlap = (len(cand_trigs & ex_trigs) / min(len(cand_trigs), len(ex_trigs))) if (cand_trigs and ex_trigs) else 0.0
        text_sim = _similarity(cand_text, ex_text)
        ex_steps = [str(s.get("tool") or "") for s in ((existing.get("spec") or {}).get("steps") or []) if isinstance(s, dict)]
        step_sim = 1.0 if (cand_steps and cand_steps == ex_steps) else _jaccard(set(cand_steps), set(ex_steps))
        score = max(
            trig_overlap,
            0.5 * text_sim + 0.5 * step_sim if cand_steps else text_sim,
            0.4 * text_sim + 0.6 * trig_overlap if trig_overlap else 0.0,
        )
        if score > best_score:
            best_score = score
            best_item = existing
    if best_item is not None and best_score >= threshold:
        return best_item, round(best_score, 3)
    return None
