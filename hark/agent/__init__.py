"""hark v3 Agent package: Call Continuity, MissionRunner, Self-Evolution, and Dictate."""

from __future__ import annotations

from .continuity import (
    CallContinuityEngine,
    CallContinuityStore,
    CallDigest,
    build_call_context,
    recent_digests,
    record_digest,
    score_unicode_match,
    search_digests,
    sync_to_memcore,
)
from .dictate import (
    TRANSCRIBE_LADDER,
    VALID_MODES,
    DictateDictionary,
    DictateEngine,
    WinMicRecorder,
    clean_smart_text,
    is_terminal_window,
    paste_at_cursor,
    read_selection,
)
from .evolve import EvolutionEngine
from .artifacts import ArtifactRef, ArtifactStore
from .specialists import AgentSpec, get_agent, list_agents, route_agent
from .delegation import (
    TaskAcceptance,
    TaskContract,
    TaskDecision,
    TaskResult,
    TaskStatus,
    build_task_contract,
    validate_task_result,
)
from .runner import MissionRecord, MissionRunner, MissionSnapshot, MissionState

__all__ = [
    "CallContinuityEngine",
    "CallContinuityStore",
    "CallDigest",
    "build_call_context",
    "recent_digests",
    "record_digest",
    "score_unicode_match",
    "search_digests",
    "sync_to_memcore",
    "ArtifactRef",
    "ArtifactStore",
    "AgentSpec",
    "get_agent",
    "list_agents",
    "route_agent",
    "TaskContract",
    "TaskResult",
    "TaskStatus",
    "TaskDecision",
    "TaskAcceptance",
    "build_task_contract",
    "validate_task_result",
    "MissionRecord",
    "MissionRunner",
    "MissionSnapshot",
    "MissionState",
    "EvolutionEngine",
    "DictateDictionary",
    "DictateEngine",
    "WinMicRecorder",
    "TRANSCRIBE_LADDER",
    "VALID_MODES",
    "clean_smart_text",
    "is_terminal_window",
    "paste_at_cursor",
    "read_selection",
]
