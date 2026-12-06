"""Hark v3 core primitives: autonomy policy, progress bus, and approval queue."""

from __future__ import annotations

from hark.core.approvals import APPROVAL_QUEUE, ApprovalItem, ApprovalQueue
from hark.core.events import PROGRESS_BUS, ProgressBus, ProgressEvent, ProgressSubscription
from hark.core.policy import (
    DIRECT_TOOL_PRIORITY,
    SECRET_BLOCKLIST_RULES,
    TIER_DESCRIPTIONS,
    AutonomyTier,
    assert_not_secret,
    classify_shell_command,
    classify_shell_tier,
    is_secret_path,
    requires_click_only,
    secret_block_reason,
    tool_priority_rank,
)

__all__ = [
    "APPROVAL_QUEUE",
    "ApprovalItem",
    "ApprovalQueue",
    "AutonomyTier",
    "DIRECT_TOOL_PRIORITY",
    "PROGRESS_BUS",
    "ProgressBus",
    "ProgressEvent",
    "ProgressSubscription",
    "SECRET_BLOCKLIST_RULES",
    "TIER_DESCRIPTIONS",
    "assert_not_secret",
    "classify_shell_command",
    "classify_shell_tier",
    "is_secret_path",
    "requires_click_only",
    "secret_block_reason",
    "tool_priority_rank",
]
