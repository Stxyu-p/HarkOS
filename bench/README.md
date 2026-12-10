# bench — does hark pick the right tool?

`cases.json` is the spec: 30 Thai utterances in six categories (`fact job monitor memory steer stop`),
each with the tool a competent routing table would pick. It is a script to speak on a real call,
never something to send as text — the product is full-duplex audio, so a text turn asks the model a
different question than a call does and its numbers mean nothing.

## The only measurement that counts: a real call

1. Start a call and say the scripted phrases in order (`--script` ids from `cases.json`).
2. Every tool the voice picks is written to the log by the plugin backend:
   `hark: tool call recall_memory {"query": "ฟอนต์"}`.
3. Score it:

```bash
python bench/score_call.py --since "2026-12-05 00:40" --script fact-disk,mem-font,stop-now
```

`score_call.py` compares what was heard, in order, against the script and prints per-case `ok`/`MISS`
plus an accuracy line.

Rules for a number worth quoting:

- one call, one script, spoken in the listed order, nothing else in between;
- a key with Live quota (a free key that answers `429` measures nothing);
- record the call's start time and the accuracy line in whatever change claims the improvement.

A tool name matching is not the whole story: the arguments matter too. `score_call.py` prints them so
they can be checked by eye; until a case pins them in `cases.json`, they are not scored.

## Baseline

Measured 2026-12-06 from real calls, not a text bench. Two profiles, two logs:

| profile | window | turns | turn median / p90 | first audio median / p90 | tool calls | tool errors | tool p90 |
|---|---|---|---|---|---|---|---|
| standalone (`.hark`) | 17:18–23:40 | 216 | 6161 / 10165 ms | 107 / 567 ms | 97 | 15 (15.5%) | 1814 ms |
| legacy (pre-standalone) | 12-05 18:25 → 12-06 19:13 | 201 | 4748 / 8132 ms | 21 / 602 ms | 113 | 8 (7.1%) | 1536 ms |

Errors by tool — standalone: `read_file` 5, `read_aloud` 3, `ask_web` 2, `mission` 1,
`remember` 1, `shell` 1. (Legacy rows below predate the standalone cut.)
Legacy delegation jobs (historical, no longer emitted): 25 started, 24 ended, 4 duplicate `job.end`, 2 started without end, 3 failed.

Refresh it after a change, then compare the same field:

```bash
python bench/score_call.py --events ~/.hark/hark/events.jsonl --since "2026-12-06 17:18" \
  --summary --out bench/baselines/standalone-<date>.json
```

`bench/baselines/` holds the JSON, `bench/out/` is scratch and gitignored. 12 turns on the standalone
call carried no `first_audio_ms`; treat that field as a sample, not a census.

`postconditions` answers the two questions a tool error rate cannot: `wrong_target_rate` is the share of
verified actions whose window did not change (`act` now reports `verified` on every click), and
`recovery_rate` is the share of failed tools that the same tool later completed in that call.

What this does **not** cover: routing accuracy. That needs the script in `cases.json` spoken on one
live call (`--script fact-disk,...`), which no run has done yet — so any claim about picking the right
tool is still an opinion.
