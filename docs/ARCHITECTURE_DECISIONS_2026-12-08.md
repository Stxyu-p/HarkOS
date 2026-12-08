# HARK Architecture Decision Record — 2026-12-08

- **Status:** Decision record approved by the project owner in the HARK planning conversation
- **Change type:** Documentation only
- **Decision baseline:** `master` at `12887746c88528014ff96c3486c49757490e0191`
- **Audit basis:** Static source review and repository metadata; no new local/runtime test execution was performed for this record
- **Related open work:** [PR #23](https://github.com/Stxyu-p/hark/pull/23), [PR #24](https://github.com/Stxyu-p/hark/pull/24)

---

## 1. Executive decision

HARK will evolve toward **Agent-native Intelligence Infrastructure**.

HARK should own the intelligence and governance that make tools safe, composable, observable, and verifiable. It should not attempt to own or reimplement every execution engine.

The ownership boundary is:

- **HARK owns:** task orchestration, policy and approvals, provider contracts, evidence, evaluation, reusable recipes, learning governance, and agent-facing capability contracts.
- **HARK reuses/adapts:** mature browser and OS runtimes, model APIs, MCP implementations, and proven external evaluation methods.
- **Agents consume HARK:** Hermes, Codex, Claude, and other compatible agents should be able to request capabilities without depending on HARK's internal browser or model implementation.

This is an architectural direction, not authorization to rewrite the repository in one change.

## 2. Build the core; harvest proven capabilities

### HARK-owned capabilities

1. **Intelligence orchestration** — plan, observe, decide, act, recover, and extract.
2. **Governance** — policy, permission scopes, approval proofs, human-control boundaries, and fail-closed behavior.
3. **Provider contracts** — stable interfaces and lifecycle semantics independent of concrete runtimes.
4. **Evidence and trace** — provenance for observations and actions, correlation across tasks, and independently checkable outcomes.
5. **Evaluation** — repeatable benchmarks, regression cases, reliability/recovery measures, and quality gates.
6. **Reusable knowledge** — versioned recipes/adapters with verification, health tracking, and rollback.
7. **Agent compatibility** — stable external contracts so multiple agent runtimes can consume HARK capabilities.

### Reuse rather than rebuild

- BrowserSkill (BSK) for the user's live, logged-in browser.
- Playwright for HARK-owned browser contexts.
- Stagehand concepts for semantic observe/act/extract workflows.
- BrowserGym and verified-evaluation methodology for benchmark design.
- Existing OS APIs and mature libraries for desktop execution.
- Existing model providers and memory systems through explicit adapters.

### Explicit non-goals

Do not build a new browser engine, rendering engine, CDP implementation, proxy fleet, CAPTCHA-solving system, or cloud-browser service as part of this roadmap. Do not add a second durable memory database without a demonstrated ownership gap. Do not introduce a feature merely because another repository has it.

## 3. Preserve the valuable foundation

The following existing systems are foundations to extend, not candidates for wholesale replacement:

| Existing subsystem | Decision |
|---|---|
| `MissionRunner` and durable mission journal | Preserve; strengthen evidence, retention, and provider interaction contracts |
| `ToolPipeline` and autonomy policy | Preserve; close trust gaps and converge registry contracts incrementally |
| `ApprovalQueue` and scope store | Preserve; make high-risk approval provenance server-verifiable |
| `EvolutionEngine` | Preserve as governed code-evolution functionality; keep source changes review-gated |
| Unified Forge | Preserve and evolve; do not create a competing recipe store |
| Watch & Learn | Preserve as a bounded capture path; improve privacy, evaluation, and recipe quality gates |
| ProgressBus and telemetry | Extend for correlated evidence; do not create a duplicate event/metrics stack |
| Existing BSK and Playwright drivers | Preserve as execution adapters behind a provider contract |

### Current-main correction

The earlier architecture review was performed against an older repository snapshot. The current decision baseline is `12887746c88528014ff96c3486c49757490e0191`.

Since that earlier review, Wave 2 added or changed important capabilities, including Unified Forge, Watch & Learn, Forge verification/rollback behavior, and BSK-aware click-label lookup. Therefore:

- Recipe/adapter/widget storage and Watch & Learn are **not missing** on this baseline.
- The earlier concern that BSK click-tier classification only consulted Playwright labels is **addressed in current source**: `_browser_tier()` checks `BSK_DRIVER.label_for_ref()` when the Playwright label is absent.
- The broader provider/session identity and cross-provider stale-reference problem remains a design concern to validate; the current routing still selects BSK or Playwright within `v3_browser()` and does not expose a complete provider-pinned workflow contract.
- All findings below are tied to the baseline stated above and must be rechecked if the base SHA changes.

## 4. Priority decisions

### P0 — Approval trust and server exposure boundary

Before expanding high-impact capabilities, make approval provenance verifiable by the server.

Current static-review concern:
- `POST /approvals/answer` accepts a caller-supplied `source` value.
- `_answer_approval_sync()` permits Tier 4 when that value equals `ui_click`.
- The API check distinguishes the string `ui_click` from other values, but the inspected path does not itself prove that a trusted UI interaction occurred.

Decision:
- Do not treat a client-supplied source label as proof of human approval.
- Introduce a server-verifiable, single-use approval capability/proof bound to the approval ID, action/payload, and relevant session/context.
- Keep Tier 4 click-only semantics. Voice, mission-generated, or arbitrary API-originated approval must not satisfy this proof.
- Review all mutating API routes and standalone host binding together. Non-loopback exposure must require an explicit authenticated boundary; otherwise reject or remain loopback-only.
- Apply the same trust model to scope grants and any future Forge mutation endpoints.

Acceptance criteria:
- Forged `source="ui_click"` requests cannot approve Tier 4.
- Replayed, expired, cross-action, or cross-session proofs are rejected.
- A genuine UI approval succeeds through the intended UI path.
- Non-loopback binding cannot expose mutating routes without the approved authentication boundary.
- Tests cover API, voice, mission, and UI-originated approval paths.

### P1 — Browser target provenance and session integrity

Decision:
- Treat BSK and Playwright as distinct providers with distinct session and reference namespaces.
- Never use a reference, label, or observation from one provider to authorize an action on another provider.
- Pin a workflow/mission to its selected provider and session unless an explicit, verified handoff occurs.
- A provider disconnect, tab switch, document navigation, or stale observation must invalidate affected references and require a fresh observation.
- Serialize state-changing operations within the same browser session.
- Keep the user's live browser and HARK-owned browser as different ownership modes; do not silently fall back between them during an in-flight workflow.

Acceptance criteria:
- Every observation receipt identifies provider, session, tab, document/navigation epoch, and capture time/version.
- Every action validates the receipt against the active provider/session before dispatch.
- Provider loss returns an explicit unavailable/unknown outcome; it does not silently redirect the action.
- Concurrent operations on one session cannot race the same target state.
- BSK and Playwright pass the same provider contract suite, with provider-specific capability declarations.

### P2 — Evidence and Mission data lifecycle

Decision:
- Extend the existing ProgressBus/telemetry rather than adding a parallel event stack.
- Standardize action outcome states as `PASS`, `FAIL`, `UNKNOWN`, and `PARTIAL`.
- Separate “tool returned” from “postcondition verified”; a dispatched action is not automatically a successful task.
- Minimize raw Mission step arguments and outputs before persistence.
- Define retention, export, and deletion for Mission journal/snapshots separately from the existing HARK activity log and provider-owned memory.
- Keep store ownership explicit. HARK must not claim to delete Hermes or MemCore data through HARK-local controls.

Acceptance criteria:
- High-impact actions have a machine-readable observation/precondition/action/postcondition evidence chain.
- Mission success rules distinguish verified success from unverified execution.
- Secrets and unnecessary personal payloads are redacted before durable storage.
- Users can inspect and manage the lifecycle of HARK-owned mission records without affecting provider-owned stores.
- Delete/export results identify exactly which stores were affected.

### P3 — Evaluation before learning

Decision:
- Reuse the existing `bench/` cases and Wave 1/Wave 2 reports as starting points.
- Add independent assertions for task outcomes; do not score an agent solely by its own success message or tool-name selection.
- Evaluate correctness, argument quality, first-attempt success, recovery, latency, and regression rate separately.
- Treat voice routing, browser task completion, and backend reliability as different evaluation dimensions.

Acceptance criteria:
- Repeated runs are reproducible and record model, harness, environment, case version, and evidence.
- A benchmark improvement does not hide a regression in safety or recovery.
- Recipe/adapter changes must pass relevant evaluation gates before activation.

### P4 — Semantic interaction and Forge quality

Decision:
- Build HARK-native semantic `observe()`, `act()`, and `extract()` capabilities on top of the provider contracts.
- Use Stagehand as a source of methodology, not an automatic runtime dependency.
- Extend Unified Forge rather than creating another recipe/adapter store.
- Keep verify-before-activate, versioning, health tracking, and rollback.
- A learned routine is a candidate, not trusted policy. It must not bypass tool policy, approvals, or per-step verification.
- Watch & Learn remains bounded and must not capture keystrokes, passwords, or credential fields.

Acceptance criteria:
- Semantic actions bind to fresh observations and explicit preconditions.
- Extracted data has a declared schema and validation result.
- Recipe changes are versioned, evaluated, reversible, and non-escalating in their approval scope.
- A recipe cannot grant itself additional permissions or invoke forbidden recursive tools.

### P5 — Agent compatibility and registry convergence

Decision:
- Define an agent-neutral capability contract before adding multiple agent-specific implementations.
- Support adapters for Hermes, Codex, Claude, and other agents without exposing provider internals.
- Treat the current `hark_mcp.py` stdio implementation as an outbound MCP client; do not assume it already exposes HARK as an MCP server.
- Converge the legacy `hark_tools.py` registry and `hark/tools/registry.py` pipeline around one canonical ToolSpec/registry contract, but do so incrementally through compatibility adapters and parity tests.
- Do not move all handlers or delete legacy aliases in one high-blast-radius refactor.

Acceptance criteria:
- External agents can discover and call the same governed HARK capabilities.
- All callers pass through the same policy, approval, evidence, and verification boundaries.
- Catalog/schema behavior is consistent across voice, mission, REST, and MCP adapters.
- Legacy aliases remain covered until migration is proven complete.

## 5. Implementation sequence

1. **Security boundary:** server-verifiable approval proof and non-loopback exposure guard.
2. **Browser integrity:** provider provenance, session pinning, stale-reference handling, and per-session serialization.
3. **Evidence/privacy:** correlated action evidence plus Mission retention/export/delete.
4. **Evaluation harness:** independent assertions and repeatable reliability measurements.
5. **Semantic interaction:** HARK-native observe/act/extract over provider contracts.
6. **Forge improvement:** strengthen the existing Forge and Watch & Learn using evaluation gates.
7. **Agent compatibility:** external capability adapters and MCP server/API contract.
8. **Registry convergence:** canonical ToolSpec/registry migration after the contracts stabilize.

This order is intentional. Security and identity boundaries must precede broader autonomy. Evidence and evaluation must precede self-improvement. Registry consolidation is delayed to avoid a large migration before the target contracts are stable.

## 6. PR governance

Every implementation PR must state:
- exact base SHA and scope;
- source evidence and problem statement;
- expected success and failure behavior;
- tests added before the fix when practical (RED → GREEN);
- relevant Python, Node, integration, and live-runtime verification separately;
- security/privacy impact and migration compatibility;
- rollback plan.

Use `PASS`, `FAIL`, `UNKNOWN`, and `PARTIAL` for verification results. Do not claim a live Browser/OS test based only on fake-runner tests or GitHub CI.

Source changes require explicit approval of the specific repository, base SHA, scope, and acceptance criteria. Merge, release, deployment, destructive migration, and credential administration remain separately operator-controlled.

## 7. Existing work and boundaries

- [PR #23](https://github.com/Stxyu-p/hark/pull/23) and [PR #24](https://github.com/Stxyu-p/hark/pull/24) were still open draft PRs when this record was prepared. PR #24 is stacked on PR #23. Preserve that dependency and verify current status before changing either.
- This record does not merge, retarget, close, or modify those PRs.
- This record does not change runtime behavior, settings, permissions, host binding, Forge data, or user data.
- This record does not authorize changes to the ASES/EVO automation or its approval snapshot.
- This record is a strategic architecture decision and implementation order, not a claim that the listed gaps have already been fixed.

## 8. Key source locations

- Tool registration and compatibility bridge: `hark_tools.py`, `hark/tools/registry.py`
- Approval and API boundaries: `hark_api.py`, `hark_serve.py`, `hark/core/approvals.py`, `hark/core/policy.py`
- Browser providers: `hark/tools/bsk_driver.py`, `hark/tools/browser.py`
- Mission lifecycle: `hark/agent/runner.py`
- Evidence/telemetry: `hark/core/events.py`, `hark/core/telemetry.py`
- Existing Forge: `hark/forge/store.py`, `hark/forge/evolver.py`, `hark/forge/router.py`, `hark/forge/watcher.py`
- Model and agent boundary: `hark/llm/brain.py`, `hark/llm/router.py`, `hark_mcp.py`
- Existing evaluation assets: `bench/README.md`, `bench/cases.json`, `bench/wave1-report.json`, `bench/wave2-report.json`
