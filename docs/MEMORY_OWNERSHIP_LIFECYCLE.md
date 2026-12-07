# Memory Ownership & Lifecycle Audit

**Status:** Architecture decision record  
**Audited:** 2026-12-07  
**Scope:** HARK, Hermes Native Memory, Hermes MemoryProvider plugins, MemCore, and HARK Call Continuity  
**Related work:** PR #12 (HARK-owned activity export/delete)

## Decision

HARK must not present a single generic “delete memory” action across stores. Each store has a different owner, identity model, lifecycle, and deletion contract. HARK may report or invoke an operation only when the active backend exposes a verified operation for that exact resource.

The next implementation should use a provider capability contract and explicit per-store results. Unsupported operations must be reported as unsupported; partial success must never be reported as complete deletion.

## 1. Ownership and data-flow map

| Store | Owner / authority | What it contains | Current HARK relationship |
|---|---|---|---|
| Hermes Native Memory | Hermes profile | `MEMORY.md` agent notes and `USER.md` user profile | HARK reads these files for native recall; HARK does not own their lifecycle |
| Hermes external MemoryProvider | Selected provider/plugin | Provider-specific memories, observations, conclusions, files, or synced turns | Hermes manages provider lifecycle; provider-specific tools define available mutations |
| MemCore database | MemCore store + project/agent membership | Canonical governed memories, versions, audit events, tombstones, ingest journals | HARK can call MemCore CLI/search and writes journal notes into a configured project |
| HARK Call Continuity | HARK profile | Structured call digests in `sessions.jsonl` | HARK owns this file; currently bounded by count, not age |
| Hermes conversation/session history | Hermes profile / SessionDB | Conversation transcripts and tool/session records | Hermes owns it; HARK reads through Hermes session APIs |
| HARK activity log | HARK profile | Operational event metadata | HARK owns it; PR #12 sanitizes, exports, and clears this specific artifact |

### Important distinction

Hermes documents external memory providers as **additive**: built-in `MEMORY.md` / `USER.md` remain active alongside the selected external provider. Therefore “external provider selected” does not mean “all memory is in that provider” or “Native Memory is disabled”.

HARK's own `memory_provider=auto` resolves to the active Hermes provider (or native when none is selected). HARK's current settings enum is narrower than Hermes' plugin catalog: `auto`, `native`, `memcore`, `off`. For a non-MemCore external provider, HARK delegates deeper recall to Hermes rather than assuming a generic provider API.

## 2. Observed duplicate-write path

When HARK's Call Continuity Journal is enabled:

1. `journal_note()` writes a structured digest to HARK's local `sessions.jsonl`.
2. It also writes a text note to the configured MemCore `journal_project` (default: `hark`).
3. When MemCore is the effective memory provider, `recall_memory()` searches the configured durable `memory_project` and may additionally search `journal_project`.

This is intentional cross-store continuity, but it creates two independently owned copies. Clearing HARK local activity cannot remove the MemCore copy. Disabling the journal stops future writes; it does not erase either existing copy.

The local Call Continuity store defaults to 200 digests and has no time-based expiration. Count-bounding is not equivalent to retention-by-age.

## 3. Lifecycle vocabulary — do not collapse these operations

| Operation | Meaning | Data retained? | Reversible? | Safe generic label |
|---|---|---:|---:|---|
| **Remove** (Hermes Native) | Remove a matched entry from `MEMORY.md` or `USER.md` | No entry in that file after write | Not guaranteed by the memory tool | “Remove entry” |
| **Forget** (provider-specific) | Provider-defined removal, e.g. OpenViking's exact `viking://` URI | Provider-dependent | Provider-dependent | “Forget in [provider]” |
| **Reject** (MemCore) | Mark a claim rejected and create a tombstone refusal guard; duplicate claims in the covered lane may also be swept | Yes: audit/tombstone history remains | Not a normal undo | “Reject claim” |
| **Supersede** (MemCore) | Create a new bitemporal version and preserve history; the old claim may be tombstoned when the claim changes | Yes: immutable version history remains | Historical version remains | “Replace with new version” |
| **Disable / deactivate** (MemCore engine) | Soft-delete by changing lifecycle to `disabled` | Yes | Yes, via restore when allowed | “Disable memory” |
| **Purge / GC** (MemCore maintenance) | Maintenance operation may purge eligible records/tombstones under GC policy | Potentially no | Treat as irreversible | “Purge permanently” |
| **Turn off** | Stop using a provider or stop future journal writes | Yes: existing data remains | Yes | “Disable provider/writes” |
| **Clear local activity** (HARK PR #12) | Delete only HARK-owned `events.jsonl` and local `sessions.jsonl` | No for those exact files | No | “Clear HARK local activity” |

MemCore's documented MCP surface exposes governed actions such as remember, supersede, reject, promote, feedback, and review. Its lifecycle model also includes disabled/superseded/rejected states and tombstones. The engine's soft-disable/restore and maintenance GC behavior must not be silently represented as a generic permanent-delete API.

## 4. Provider capability boundary

Hermes' base `MemoryProvider` interface does not define one universal delete/forget method. It exposes common lifecycle hooks (initialize, prefetch, sync, session events) and provider-specific tool schemas/handlers. Provider plugins can therefore expose different management operations.

Examples verified in Hermes' provider documentation:

- Native Hermes memory supports `add`, `patch`, and `remove` against a selected target (`memory` or `user`).
- OpenViking exposes `viking_forget`, which deletes a memory file by exact `viking://` URI.
- Honcho exposes `honcho_conclude` for creating/deleting conclusions.
- Other providers must be inspected individually; the presence of a search or remember tool does not imply delete support.

HARK must not infer provider capabilities from a provider name, nor assume that disabling a provider deletes its remote data.

## 5. Required HARK contract

A future provider-aware lifecycle API should expose capabilities as explicit, machine-readable values. Suggested shape (design only; not implemented by this audit):

```json
{
  "store_id": "memcore:profile:project",
  "provider": "memcore",
  "ownership": "provider_managed",
  "scope": "project",
  "capabilities": {
    "list": true,
    "read": true,
    "remove_entry": false,
    "forget": false,
    "reject": true,
    "supersede": true,
    "disable": true,
    "restore": true,
    "purge": false,
    "export": true
  }
}
```

Rules:

- Capabilities are discovered from verified adapter support, not guessed from labels.
- Every operation targets one explicit store and resource ID/URI.
- Results distinguish `succeeded`, `unsupported`, `failed`, and `unknown`.
- Multi-store operations return one result per store; no “all deleted” success unless every requested store confirms it.
- Provider-owned records are changed through provider APIs/tools, never by editing provider files behind its back.
- Destructive operations require confirmation that names the store, scope, and whether history/tombstones/backups remain.
- Provider outage or timeout yields **unknown**, not success; retries must not accidentally duplicate destructive effects.
- Turning a provider off changes routing only. It does not imply data deletion.
- Retention is configured per store and must state whether it is age-based, count-based, or provider-defined.

## 6. Recommended implementation sequence

1. **PR #13 (this audit):** document ownership, duplicate-write paths, operation semantics, and capability boundary. No runtime behavior changes.
2. **Next PR:** add a read-only ownership/capability inventory endpoint and Settings view. Show stores and verified capabilities without mutating data.
3. **Following PR:** add explicit MemCore lifecycle actions using supported IDs and audited operations; do not expose permanent purge until the GC semantics and safeguards are fully tested.
4. **Following PR:** add Native Hermes entry removal using the native memory tool contract, with target and exact-match confirmation.
5. **Provider adapters:** add provider-specific forget/delete only where the plugin exposes a stable documented API. Unsupported providers remain clearly marked.

## 7. Evidence and source references

- HARK `hark_memory.py`: effective provider selection, Native recall, MemCore project recall, and journal note writes.
- HARK `hark/agent/continuity.py`: local Call Digest storage, 200-entry default bound, and optional MemCore sync.
- HARK `hark_core.py`: supported HARK memory provider settings (`auto`, `native`, `memcore`, `off`).
- HARK PR #12: `docs/PRIVACY_DATA.md` and `dashboard/plugin_api.py` define the exact local activity export/delete boundary.
- Hermes `website/docs/user-guide/features/memory.md`: Native memory files and `add` / `patch` / `remove` semantics.
- Hermes `website/docs/user-guide/features/memory-providers.md`: external provider lifecycle and provider-specific tools.
- Hermes `agent/memory_provider.py`: common provider interface and provider-specific tool schemas/handlers.
- MemCore `README.md`, `memcore/write.py`, `memcore/write_governance.py`, and `memcore/mcp_server.py`: bitemporal versions, lifecycle states, tombstones, supersede/reject, and provider tool surface.

## Non-goals

- No data is deleted, migrated, or rewritten by this audit.
- No attempt is made to unify the storage engines or replace provider-specific governance.
- No promise of complete account-wide erasure is made.
