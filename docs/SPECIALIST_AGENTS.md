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
| MissionRunner child lifecycle | Parent/child lineage, shared journal, global child concurrency cap, one-level cancellation propagation | Hard interruption of a synchronous provider/tool call, model-facing delegation UX, artifact acceptance |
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

MissionRunner.start_child_mission() starts a child through the existing MissionRunner and journal. It persists parent_mission_id, task_id, and the parent's child IDs. Child fan-out uses one global bounded semaphore (default two active children). A slot is released only in the worker's finally block after the synchronous BrainClient/tool call returns and the worker exits. Cancelling a parent propagates one level to its children. The runtime never claims a blocked worker has stopped just because cancellation was requested.

This is an internal lifecycle primitive only. It is not yet exposed as a model-facing tool or HTTP endpoint, and the parent does not yet receive a structured child-result/acceptance pipeline. The contract's timeout field is still a budget declaration; it does not preempt a synchronous call. A blocked call retains its concurrency slot until it actually returns. No parallel delegation should be enabled in the product flow until provider/tool deadlines and result acceptance are implemented.

## Phase boundaries

**Phase 1:** specialist catalog, deterministic routing, role instructions, tool-schema filtering, runtime allowlist enforcement, API discovery/selection, and durable specialist identity.

**Phase 2 foundation (this change):** immutable child contract/result schemas, strict least-privilege validation, parent/child journal lineage, bounded child concurrency, and one-level parent cancellation propagation.

**Not yet implemented:** model-facing delegation tool/API, provider/tool hard deadlines, timed-out outcome settlement after a worker returns, parent-side result acceptance, immutable artifact storage/handoff, cross-agent debate, and specialist performance scoring.

## Next acceptance gates

- Verify the catalog and mission-selection API in the running HARK host.
- Verify the selected runtime is Hermes in Bridge mode and standalone BrainClient in standalone mode.
- Test one researcher child through the internal MissionRunner primitive, then validate a reviewer child remains read-only.
- Add a model-facing delegation entrypoint only after provider/tool deadline semantics and parent-side result acceptance are independently tested.
