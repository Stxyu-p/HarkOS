"""A5 (Task 9): voice search over past call digests via recall_memory.

``CallContinuityStore.search_digests`` already searches summary/open_tasks/
files/tools/tags with full Thai+English Unicode matching, and the voice sees
only the latest digests injected at call start. The missing surface is a
searchable recall path: ``recall_memory`` must include matching digests from
the continuity store it already owns in ``hark_memory``.

Digests are the user's own call history under their own home, so this is a
local read-only search (Tier 0). Fail-open: a missing/unreadable store must
never break the existing builtin/memcore recall.
"""
from __future__ import annotations


def _seed_digest(core, summary, **kw):
    return core._memory().continuity_store().record_digest(summary, **kw)


def test_recall_memory_includes_matching_continuity_digest(home, core):
    _seed_digest(core, "ช่วยจัดไฟล์รายงานประจำเดือน", open_tasks=["สรุปตัวเลข"])
    _seed_digest(core, "คุยเรื่องเที่ยวญี่ปุ่น", open_tasks=["จองตั๋ว"])

    out = core.recall_memory("สรุปตัวเลข")
    digests = out.get("continuity") or []
    assert any("รายงานประจำเดือน" in d.get("summary", "") for d in digests), out
    assert all("เที่ยวญี่ปุ่น" not in d.get("summary", "") for d in digests), out


def test_recall_memory_continuity_searches_all_digest_fields(home, core):
    _seed_digest(
        core, "งานปรับปรุงระบบค้นหา",
        files_touched=["hark/agent/continuity.py"], tools_used=["pytest"],
        tags=["memory"],
    )
    out = core.recall_memory("pytest")
    digests = out.get("continuity") or []
    assert any("งานปรับปรุงระบบค้นหา" in d.get("summary", "") for d in digests), out
    assert digests[0].get("files_touched") == ["hark/agent/continuity.py"]


def test_recall_memory_no_continuity_hit_keeps_existing_shape(home, core):
    _seed_digest(core, "คุยเรื่องเที่ยวญี่ปุ่น")
    out = core.recall_memory("เรื่องที่ไม่มีอยู่ในบทสนทนาเลย")
    assert out.get("continuity") in (None, []), out
    assert "builtin" in out, out


def test_recall_memory_continuity_survives_broken_store(home, core, monkeypatch):
    def boom(*_a, **_k):
        raise OSError("store unreadable")

    monkeypatch.setattr(core._memory(), "continuity_store", boom)
    out = core.recall_memory("anything")
    assert "error" not in out, out
    assert "builtin" in out, out


def test_recall_memory_off_still_short_circuits(home, core, monkeypatch):
    _seed_digest(core, "ช่วยจัดไฟล์รายงานประจำเดือน")
    monkeypatch.setattr(core, "effective_memory_provider", lambda: "off")
    out = core.recall_memory("รายงาน")
    assert out == {"note": "Memory is off for this voice."}, out
