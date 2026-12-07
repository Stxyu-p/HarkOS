# Privacy and local activity data

## What HARK stores locally

HARK keeps operational activity metadata in the active profile's `hark/events.jsonl`
and Call Continuity digests in `sessions.jsonl`. Event records retain timestamps,
event/tool names, status, duration metrics, and opaque job/session identifiers. Tool
arguments, free-text details, and file contents are not stored in the event log.

When HARK reads or appends to an existing event log, it migrates older records by
removing payload/detail fields and dropping malformed lines. This migration is
one-way: removed content cannot be recovered from the event log.

Call Continuity is separate from durable memory. The existing **Call Continuity
Journal** setting controls whether HARK writes future call summaries and injects
recent digests into new sessions. When the MemCore CLI is available, HARK also writes a copy
of the call note to the configured MemCore journal project.

## Export and deletion

Open **Settings → Memory & Continuity → Your Activity Data** to export or clear
HARK-owned local activity files.

The ZIP export contains only:
- `events.jsonl`: local operational metadata
- `sessions.jsonl`: local Call Continuity digests
- `README.txt`: scope and handling notes

The export intentionally excludes configuration, API keys, Hermes conversation
history, and external memory-provider records.

**Clear Local Activity** deletes only HARK's event log and local Call Continuity
file. It does not delete:
- Copies of call journal notes already written to MemCore (including the configured
  journal project)
- Hermes conversation/session history
- Durable memories managed by Hermes or another memory provider
- HARK configuration, API keys, or project files

Those stores have their own owners and deletion mechanisms. HARK does not claim to
erase data from them through this control.

## External processing

Gemini Live audio and enabled session context are sent to Google for processing.
When a user enables external memory providers, those providers receive the data
required by their own operations. Check each provider's retention and deletion
controls separately.

## File protection

HARK's activity export is an ordinary ZIP archive and may contain personal task
summaries and file paths. Store it securely and delete it when no longer needed.
