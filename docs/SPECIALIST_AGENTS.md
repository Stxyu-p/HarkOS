# HARK Specialist Agents

**Status:** Phase 1 — specialist profiles and bounded routing  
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
| Specialist profile | Task focus, instructions, tool scope, routing metadata | Approval, permissions, arbitrary child-agent spawning |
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

## Phase boundaries

**Phase 1 (this change):** specialist catalog, deterministic routing, role instructions, tool-schema filtering, runtime allowlist enforcement, API discovery/selection, and durable mission identity.

**Not yet implemented:** independent child-agent spawning, parallel specialist execution, parent/child artifact handoffs, cross-agent debate, or specialist-specific performance scoring. Those need a separate delegation contract and bounded resource policy; they must not be smuggled into MissionRunner as recursive unbounded missions.

## Next acceptance gates

- Verify the catalog and mission-selection API in the running HARK host.
- Verify the selected runtime is Hermes in Bridge mode and standalone BrainClient in standalone mode.
- Test a real researcher mission, an implementer proposal that pauses for approval, and a reviewer mission with no write tools.
- Only then design Phase 2: bounded parent/child delegation with explicit input/output artifacts, timeout/cancellation propagation, and independent verification.
