"""hark v3 Plugins package: auto-detected, toggleable Global Agent Trinity bridge."""

from .trinity import (
    MemCoreBridge,
    SkillProofBridge,
    TrimtokBridge,
    expand_phonetic_query,
    trinity_status,
)

__all__ = [
    "SkillProofBridge",
    "TrimtokBridge",
    "MemCoreBridge",
    "expand_phonetic_query",
    "trinity_status",
]
