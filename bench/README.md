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

None yet. The key on this machine is out of free quota: the Live socket closes `1011` right after
`setup`, and `generateContent` answers `429 RESOURCE_EXHAUSTED` for a request carrying the real
instruction and tool declarations (verified 2026-12-05). Until a real call has been scored, any claim
about routing accuracy is an opinion.
