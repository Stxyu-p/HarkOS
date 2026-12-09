# Child Artifact and Evidence Store — Design

- **Status:** Proposed implementation for Phase 2.3; stacked on the bounded child-delegation foundation.
- **Base:** `feat/bounded-agent-delegation-contract`
- **Scope:** Internal MissionRunner APIs only. No model-facing tools, HTTP endpoints, second runtime, memory store, or approval system.

## 1. Problem

Phase 2.2 can collect and accept a bounded child summary, but `TaskResult.artifact_refs` is always empty. A summary alone is not enough for a parent to inspect research, test output, or other supporting evidence. Exposing delegation before references can be stored and verified would let a child claim evidence that the parent cannot retrieve.

## 2. Ownership and source of truth

- `MissionRunner` remains the sole owner of parent/child execution and lineage.
- The existing SQLite `MissionJournal` remains the source of truth for artifact reference metadata and the child/task/parent relationship. No new database is introduced.
- A new HARK-owned content store keeps immutable bytes below the resolved per-user HARK data root: `<HARK_HOME>/artifacts/blobs/<sha256-prefix>/<sha256>`.
- The store never accepts a filesystem path. Bytes are supplied by trusted internal callers; future tool schemas must accept bounded content, not arbitrary paths.
- Hermes/MemCore and other provider-owned memory are outside this store and outside its deletion boundary.

## 3. Artifact reference contract

An immutable, versioned `ArtifactRef` records:
- opaque reference ID;
- SHA-256 digest and byte size;
- display filename and media type;
- parent mission ID, task ID, and child mission ID;
- creation timestamp and schema version.

The filename is metadata only and never contributes to a storage path. The blob path is derived exclusively from the validated digest. Reads verify owner lineage, expected byte size, and SHA-256 before returning content.

## 4. Bounds

Initial conservative limits:
- maximum 2 MiB per artifact;
- maximum 10 references per child (same ceiling as `TaskResult`);
- maximum 5 MiB total bytes per child;
- only direct children at delegation depth 1;
- no recursive delegation or parent-supplied owner IDs.

The store deduplicates identical content by digest, while each child receives a distinct opaque reference with its own ownership metadata. A corrupt blob, malformed reference, foreign owner, or out-of-budget write fails closed.

## 5. Internal interface

- `ArtifactStore.put(bytes, owner..., filename, media_type) -> ArtifactRef`
- `ArtifactStore.read(ref, expected_owner...) -> bytes`
- `MissionRunner.attach_child_artifact(parent_id, child_id, bytes, ...)`
- `MissionRunner.list_child_artifacts(parent_id, child_id)`
- `MissionRunner.read_child_artifact(parent_id, child_id, artifact_ref_id)`

The runner derives owner identity from its persisted direct-child record. The caller cannot assign or widen ownership. Attaching is allowed only while the child worker is active, the parent has not become terminal/cancelled, and the call originates from that child mission's worker thread. The transient worker-thread ID is never persisted or exposed.

Child reference metadata is persisted in that child's existing journal payload. Result collection validates every reference and its bytes before returning the reference IDs in `TaskResult`. Parent acceptance therefore cannot accept a result with missing, corrupt, or foreign artifacts.

## 6. Integrity versus truth

SHA-256 establishes byte integrity, not factual accuracy. A valid reference proves that the stored bytes match the recorded digest and belong to the direct child; it does not prove that a cited source supports a claim or that a test was correctly designed. Parent acceptance criteria remain a human/parent decision in this phase. Independent evidence evaluation belongs to the verifier stage and must not be inferred from the existence of an attachment.

The acceptance digest must bind each artifact reference to its digest, byte size, and media type, not only the human-readable summary.

## 7. Failure and recovery

- Blob bytes are atomically written before the child journal is updated. A crash in between may leave an unreferenced blob; it cannot be collected or accepted and can be pruned only by a later explicit garbage-collection policy.
- A reference without a valid blob is rejected on collection/read/acceptance.
- A blob whose actual digest/size differs from its journal reference is rejected.
- No automatic deletion or destructive garbage collection is added in this phase.

## 8. Explicit non-goals and follow-up

- No model-facing `delegate.attach_artifact` or `delegate.read_artifact` tool yet.
- No arbitrary local file-path import, URL fetch, executable loading, or automatic rendering.
- No retention/export/delete UI. Artifact lifecycle must be included in the later HARK-owned Mission data lifecycle work, with explicit reporting of the stores affected.
- No claim of tamper resistance against another process running as the same OS user.

## 9. Acceptance tests

1. Content-addressed writes are atomic, deduplicated, and readable only after size/hash verification.
2. Invalid metadata, oversized bytes, path-like filenames, corrupt blobs, and wrong owner IDs fail closed.
3. Only a direct child worker can attach bytes while active; parent/task/child identity is derived by MissionRunner.
4. Child artifacts survive MissionRunner journal restoration and appear as reference IDs in collected TaskResult.
5. Parent reads only the specified direct child's reference; another parent/child cannot read it.
6. Collection and acceptance reject missing or corrupted blobs.
7. Acceptance digest changes when an artifact's digest/size/media type changes.
8. Existing delegation behavior and all repository gates remain green.
