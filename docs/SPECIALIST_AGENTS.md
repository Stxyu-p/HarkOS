# HARK Specialist Agents

**Status:** Phase 2 foundation — specialist profiles, bounded routing, and internal child lifecycle primitives  
**Owner:** HARK  
**Runtime:** Existing MissionRunner + configured BrainClient (Hermes Bridge when the active host resolves to Hermes; Gemini in standalone mode)

## Purpose

Give HARK distinct specialist roles without creating a second orchestrator, a second memory store, or a parallel approval system. A specialist is a versioned role contract with:
- a stable ID and clear responsibility;
- task-intent trigger terms for deterministic routing;
- a bounded tool allowlist (or the existing generalist tool surface);
- role instructions subordinate to HARK policy;
- an explicit list of tools that still require existing approval.

The profile is not a permission grant. Runtime tool dispatch enforces the allowlist even if a model emits an out-of-scope tool call.

## Ownership boundaries

| Component | Owns | Does not own |
|---|---|---|
| HARK MissionRunner | Mission lifecycle, durable journal, progress, steering, approval pause/resume, cancellation, snapshots, verification | A second runtime or memory database |
| Specialist profile | Task focus, instructions, tool scope, routing metadata | Approval, permission escalation, recursive delegation |
| Child task contract | Immutable parent/task identity, read-only role, intersected tool/action scope, bounded steps/time/result | Execution, approval, parent acceptance |
| MissionRunner child lifecycle | Parent/child lineage, shared journal, per-runner child concurrency cap, filtered child tool schemas, one-level cancellation, cooperative deadline settlement | Hard interruption of a synchronous provider/tool call, model-facing delegation UX, artifact acceptance |
| Hermes / BrainClient | Model/runtime execution selected by the active HARK host/configuration | HARK mission persistence or authority policy |
| MemCore | Long-term memory and recall through Trinity | A duplicate specialist memory store |
| Skill-Proof / TrimTok | Existing skill selection and context optimization | Specialist identity or approval policy |
| ASES | Engineering governance, evidence, and ASES-owned repository policy | HARK runtime orchestration |

## Initial specialist catalog

| ID | Responsibility | Tool posture |
|---|---|---|
| `generalist` | Mixed or ambiguous work; preserves the existing HARK path | Existing HARK tool policy |
| `researcher` | Source discovery, comparison, evidence synthesis | `ask_web`, memory recall, and read-only `files` actions |
| `architect` | System boundaries, contracts, trade-offs, implementation plans | Read-only `files` actions and tier-classified shell diagnostics |
| `implementer` | Small, test-led, bounded changes | `files.write` and shell operations remain behind HARK's existing approval/tier gates; `files.undo` is excluded |
| `tester` | Regression coverage and acceptance verification | Read-only `files` actions and tier-classified shell test commands |
| `security` | Threat modeling, trust boundaries, secrets, and permissions | Read-only `files` actions, shell diagnostics, and research |
| `reviewer` | Independent code/PR review | Read-only `files` actions, shell diagnostics, and research |
| `verifier` | Independent postcondition and outcome verification | Read-only `files` actions and shell diagnostics |

Automatic routing is deterministic and intentionally conservative:
- an explicit `agent_id` always wins if it is registered;
- a unique clear intent match selects one specialist;
- unmatched or tied intent falls back to `generalist`;
- an unknown explicit ID is rejected rather than silently mapped to a different agent.

## API

Discover roles:

```http
GET /api/plugins/hark/agents
```

Start a mission with automatic routing:

```http
POST /api/plugins/hark/missions
Content-Type: application/json

{
  "goal": "Research and compare durable multi-agent delegation patterns"
}
```

Pin a role explicitly:

```json
{
  "goal": "Review the agent routing changes for permission bypasses",
  "agent_id": "security"
}
```

The response includes `agent_id`; mission journal records retain that identity across restart.

## Safety and failure semantics

1. The model receives only tool schemas allowed by the selected profile.
2. MissionRunner independently checks every emitted tool call and configured action against the same scope before dispatch. The model receives filtered tool schemas (including filtered `files.action` enums), but runtime enforcement remains authoritative.
3. Out-of-scope calls return `agent_tool_not_allowed`; they are not dispatched and do not create a file snapshot.
4. Existing HARK tool policy and approval queue remain authoritative. The implementer may propose `files.write`, but cannot approve it; `files.undo` is excluded because it is click-only and outside the first implementer scope.
5. Role instructions are appended beneath the global MissionRunner safety rules. They cannot override user instructions, policy, or approvals.
6. If routing is ambiguous, HARK uses the existing generalist behavior instead of guessing.

## Delegation foundation (Phase 2, partial)

The first delegation slice adds immutable TaskContract and TaskResult types. Contracts:
- bind a child task ID to one parent mission ID and one registered read-only specialist;
- intersect the child's tool/action scope with the parent's scope and always materialize profile-level action restrictions;
- reject recursive depth, invalid identity, and non-integer or out-of-range resource budgets;
- bound the child result summary and artifact reference count; child output is still untrusted evidence, not parent acceptance.

MissionRunner.start_child_mission() starts a child through the existing MissionRunner and journal. It persists parent_mission_id, task_id, the parent's child IDs, and the effective tool/action scope. Child fan-out uses a per-MissionRunner bounded semaphore (default two active children) and a hard cap of 16 child tasks per parent mission. Child-visible tool schemas are filtered by the contract, including action-enum narrowing, while runtime dispatch independently enforces the same scope. Cancelling a parent propagates one level to its children. A parent cannot report done while a child worker is still active; a failed parent requests cancellation of its children.

Child deadlines are cooperative and now enforced by MissionRunner. It checks before new work and after synchronous BrainClient, tool, verifier, and approval calls. If a call returns after the deadline, its completed outcome is journaled first and no subsequent action is dispatched; the child settles with mission state failed and task_status timed_out. The runtime cannot forcibly interrupt an in-flight synchronous call. Such a worker retains its concurrency slot until the call returns and the worker exits. Cancellation follows the same rule: a request is not proof that the worker has stopped.

Parent-side result handling now exists as an internal MissionRunner API:
- `collect_child_result(parent_id, child_id)` verifies direct-child lineage and waits for the worker's completion event before returning a bounded TaskResult. It maps completed, failed, cancelled, timed-out, and interrupted worker outcomes without treating them as equivalent.
- `accept_child_result(parent_id, child_id, accepted=..., note=..., criteria_met=...)` records one durable parent decision. Acceptance is allowed only for a completed result and only when every contract acceptance criterion is explicitly marked met. Failed or incomplete results may be rejected with a reason, but cannot be accepted.
- `get_child_acceptance(parent_id, child_id)` retrieves the immutable TaskAcceptance receipt. The receipt binds parent, task, and child IDs, result status, a SHA-256 digest of the bounded result, review note, criteria, and review timestamp.
- Repeating the same decision is idempotent. A conflicting second decision is rejected. The parent journal is the durable source of acceptance state.

Phase 2.3 adds an internal immutable ArtifactStore for child evidence:
- Content bytes are stored by SHA-256 under the HARK per-user data root; the existing MissionJournal stores each artifact reference and its parent/task/child ownership metadata. No second database or memory store is introduced.
- Each reference has a random opaque ID, digest, byte size, media type, display filename, schema version, and direct-child ownership. The filename is metadata only and is never used to construct a storage path.
- A single artifact is limited to 2 MiB; a child may attach at most 10 artifacts and 5 MiB total. Identical bytes share a content blob but each owner receives a distinct reference.
- Only MissionRunner derives ownership and attaches bytes while the child worker and parent are active; attachment must originate from that child's worker thread, not a parent-side or external thread. Parent-side list/read/collection re-check direct-child lineage and verify byte size and SHA-256. Missing, corrupt, or foreign artifacts fail closed.
- The parent acceptance digest now binds artifact IDs, digests, sizes, and media types as well as the child result. A digest proves byte integrity and reference ownership, not factual truth; independent evidence verification remains a separate step.
- Blob publication precedes journal persistence. A crash can leave an unreferenced blob, but it cannot be collected or accepted; no destructive garbage collection is part of this phase.

Phase 2.4 adds a parent-only virtual delegation interface inside MissionRunner:
- `delegate_start` starts one bounded read-only specialist child. The task ID is generated by HARK; the parent ID and effective tool/action scopes are derived from the active MissionRecord and specialist profile. The model cannot supply parent IDs, task IDs, or permissions.
- `delegate_wait` performs a bounded poll (at most 15 seconds per call); it is not an unbounded join. Child timeout is capped by the parent mission's remaining deadline.
- `delegate_read_result` returns a completed direct child's bounded summary, criteria, and integrity-checked artifact metadata. An optional text artifact is returned only for allowlisted UTF-8 text media types, capped at 12,000 characters, and explicitly marked untrusted.
- `delegate_accept` records a durable parent acceptance or rejection through the existing TaskAcceptance API. Acceptance still requires a completed child and every declared criterion.
- Delegation schemas are appended only to top-level missions using a Brain that returns tool calls. Child schemas never include them, and runtime dispatch independently rejects recursive calls even when a model emits a hidden tool call.
- The four tool names are reserved internal virtual tools; they never go through the generic server tool registry.
- Current Hermes Bridge mode returns a `delegate=True` routing sentinel and HARK has no MissionRunner-to-Hermes runtime callback. Delegation schemas are therefore withheld in that mode, and the sentinel fails explicitly rather than producing false success. Gemini and OpenAI-compatible Brain modes can use this interface. A Hermes runtime adapter is a separate integration.
- No HTTP API, new runtime, orchestrator, memory store, or approval system is added. Existing MissionRunner lifecycle, scope enforcement, artifact store, and approval queue remain authoritative.

## Phase boundaries

**Phase 1:** specialist catalog, deterministic routing, role instructions, tool-schema filtering, runtime allowlist enforcement, API discovery/selection, and durable specialist identity.

**Phase 2 foundation:** immutable child contract/result/acceptance schemas, strict least-privilege validation, filtered child tool schemas, parent/child journal lineage, bounded child concurrency, one-level cancellation propagation, cooperative deadline settlement, and durable parent result collection/acceptance.

**Phase 2.3:** immutable content-addressed child artifacts, MissionJournal ownership metadata, bounded attachment/read paths, integrity validation during collection, and artifact-aware acceptance digests.

**Phase 2.4 (this change):** parent-only virtual tool interface for child start/wait/result review/acceptance; strict caller arguments; direct-child identity checks; scoped child execution; deadline-bounded waiting; explicit Hermes Bridge capability guard.

**Not yet implemented:** Hermes Bridge mission-runtime callback, provider/tool hard interruption or native request deadlines, automatic factual/source verification, independent automatic evaluation of acceptance criteria, HTTP delegation API, cross-agent debate, and specialist performance scoring. Retention/export/delete UI and explicit garbage-collection policy remain separate Mission data-lifecycle work.

## Next acceptance gates

- Run the full repository Python and Node verification gates on the stacked Phase 2.4 PR.
- Verify a real Gemini and OpenAI-compatible Brain call round-trips the virtual tools; fake Brain tests cover MissionRunner lifecycle but do not prove provider integration.
- Verify a parent specialist cannot request capabilities outside its own role scope; unsupported child roles should fail closed.
- Verify cancellation/deadline and approval-wake races with the configured BrainClient and canonical HARK tools on a running host.
- Implement a Hermes Bridge runtime adapter only if HARK needs child delegation in that execution mode; do not infer it from the existing Bridge sentinel.
