# Hermes Native Lifecycle Bridge — Design

- **Status:** Phase implementation contract for the optional Hermes plugin adapter.
- **Base:** `feat/parent-delegation-tool-interface`
- **Scope:** A native Hermes plugin transports work to Hermes' public Subagent Lifecycle API. HARK remains the authority for Mission lineage, specialist scopes, evidence, and acceptance.
- **Non-goal:** Do not make HARK core depend on Hermes internals, import `AIAgent`, call `agent.subagents.spawn`, or add a second runtime/database.

## 1. Runtime boundary

HARK is a standalone app today, not a native Hermes plugin. Hermes mode therefore cannot be enabled by the standalone BrainClient. This phase adds an optional native plugin under `integrations/hermes_plugin/`; users install/enable that plugin in Hermes separately.

The adapter calls only `PluginContext.subagent_lifecycle`, `PluginContext.register_tool`, and the public `SubagentLaunchRequest` / handle / status / result contracts. Lifecycle calls happen inside the active Hermes tool handler. Do not move the service or handle calls into a HARK background thread: Hermes binds the owning parent agent to the live execution ContextVar for the handler's duration.

## 2. Toolsets and least privilege

The plugin registers two separate toolsets. Both must be enabled on the parent Hermes session because Hermes requires each requested child toolset to be a subset of the parent's active toolsets.

- `hark_orchestration`: parent-only `hark_delegate`, `hark_reconcile`, `hark_read_evidence`, and `hark_accept`.
- `hark_child_execution`: child-only `hark_child_execute` and `hark_child_attach_evidence`.

Hermes launches children with `role="leaf"` and only `allowed_toolsets=("hark_child_execution",)`. Never map HARK read-only tools to Hermes' broad `file` or `terminal` toolsets. The child gets only generic HARK wrapper tools. The wrapper checks HARK's persisted TaskContract on every call and dispatches only the exact allowed HARK tool and action.

The initial bridge allowlist is `ask_web`, `recall_memory`, and `files`; `files.action` is limited to `list/find/read/grep`. No shell, write, desktop, browser, approval-gated, or elevated tool is available. HARK's tier resolver must return tier 0; missing/invalid tier metadata fails closed.

## 3. Identity and capabilities

- Hermes `conversation_id` is hashed before it is persisted. No raw conversation/session ID is written to HARK.
- HARK creates/recovers one external parent MissionRecord per live conversation.
- HARK generates its own mission/task IDs and a random per-child capability. Only the capability SHA-256 is stored; the raw token is sent to that child in private task context and never returned in tool output.
- Every child wrapper call verifies: token hash, conversation hash, direct parent/child lineage, provider child ID, active status, HARK tool allowlist, action enum, step budget, and deadline.
- Token text is redacted from summaries and attached evidence content before storing/returning it.
- Artifacts reuse the existing immutable ArtifactStore and MissionJournal metadata. No second mission, memory, or artifact database is introduced.

## 4. Execution and lifecycle

The parent `hark_delegate` handler performs a bounded sequence in the active Hermes turn:
1. Create the HARK child record and opaque capability.
2. Launch Hermes child through the public lifecycle API with `role=leaf` and the HARK child toolset.
3. Persist the returned provider child ID (never the provider capability).
4. Poll/wait up to the HARK timeout. If timed out, request Hermes cancellation and wait a short bounded grace period.
5. If Hermes reports a terminal result, map its state into HARK TaskStatus, redact the capability from the summary, persist completion, and release the HARK child slot.
6. If cancellation is not terminal after the grace period, revoke the HARK capability but leave the HARK child pending with its slot held. The parent receives an explicit `reconcile_required` response. `hark_reconcile` may settle it later using the in-process handle cache. Never claim cancellation or completion without terminal evidence.

Hermes' public lifecycle API does not provide a hard deadline or working-directory override. HARK therefore enforces deadlines before/after every wrapper tool call and requests cancellation at the parent handler's timeout. A provider still running after cancellation remains `unknown/reconcile_required`, not successful.

## 5. Persistence and restart

HARK stores external runtime metadata in its existing MissionJournal: provider kind/id, conversation hash, child capability hash, wall-clock deadline, tool-call count, slot ownership, and state. Raw capability and raw conversation identifiers are never persisted.

On MissionRunner restore, any non-terminal external parent/child is marked interrupted; child capability hashes are revoked and no worker is auto-resumed. Hermes process restart also makes public lifecycle handles non-reconnectable. No old child is replayed.

## 6. Evidence and acceptance

Child evidence is UTF-8 or binary content supplied through the wrapper, not arbitrary paths or URLs. HARK enforces existing 2 MiB per-artifact, 10 references and 5 MiB per-child limits and verifies SHA-256 on parent read/collection. Evidence is marked untrusted; integrity is not factual correctness.

Parent `hark_read_evidence` reads only direct-child results/artifacts within the current conversation. `hark_accept` uses HARK's existing durable TaskAcceptance receipt and requires all declared criteria for acceptance. Rejection may record incomplete/unknown outcomes; a still-running child cannot be accepted.

## 7. Acceptance tests

1. External parent identity is stable within one conversation and isolated across conversations.
2. Raw conversation IDs and raw child capability tokens never appear in MissionJournal payloads or public mission serialization.
3. Child launch rejects recursive/foreign parents, duplicate task IDs, unsupported tools/actions, and over-budget contracts.
4. Wrapper execution rejects wrong token, wrong conversation, foreign child, expired/revoked child, forbidden tool/action, elevated tool tier, and calls over the step budget.
5. Every accepted wrapper call is counted/persisted before dispatch; exceptions do not refund the step.
6. Evidence attachments redact capability text, obey existing byte/count limits, and remain owned by the direct child.
7. Terminal provider states map to HARK TaskStatus, acceptance uses existing receipt/digest, and slot release is idempotent.
8. Cancellation that is not terminal revokes the capability but retains the child slot until reconciliation.
9. MissionJournal restoration marks external in-flight work interrupted, revokes capability and does not auto-resume.
10. The optional Hermes plugin registers separate parent/child toolsets, uses only public lifecycle APIs, and gracefully fails closed when Hermes is unavailable.
