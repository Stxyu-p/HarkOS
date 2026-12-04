# bench — does hark pick the right tool?

30 Thai utterances, six categories (`fact job monitor memory steer stop`), each with the tool a
competent routing table would pick. `cases.json` is the spec of good routing; the run measures how
often the model agrees.

```bash
# the real target: the realtime endpoint a call uses (needs Live quota)
python bench/routing.py --out bench/out/live.json

# proxy: same instruction and tool declarations, one generateContent call per case
python bench/routing.py --mode rest --out bench/out/baseline.json

# measure the configuration the user actually calls with, not hark's defaults
python bench/routing.py --like gemini-live --mode rest --out bench/out/baseline.json
```

`--like <plugin-id>` copies `plugins.entries.<id>.settings` on top of hark's own settings for the
run, so the numbers describe the setup in use rather than a fresh install.

## What measures the truth, and what does not

`--mode live` sends **text** over the realtime socket. The product path is full-duplex audio, so a
text turn is not the request the model answers on a real call — its numbers are a smoke test, never
the score.

The authoritative measurement is a real call:

1. Say the scripted phrases on a call (`--script` ids from `cases.json`, in order).
2. Every tool the voice picks is written to the log by the plugin backend:
   `hark: tool call recall_memory {"query": "ฟอนต์"}`.
3. Score it:

```bash
python bench/score_call.py --since "2026-12-05 00:40" --script fact-disk,mem-font,stop-now
```

`--mode rest` stays useful for iterating on the instruction and tool surface quickly (same
instruction, same declarations, one call per case), and is labelled a proxy wherever quoted.

## Baseline — 2026-12-04: NOT MEASURED

The key on this machine is out of free quota, so neither transport returns a number:

| transport | result |
|---|---|
| `--mode live` | WebSocket closes 1011 `You exceeded your current quota` right after `setup` |
| `--mode rest` (`gemini-3.5-flash`) | 429 `RESOURCE_EXHAUSTED` |

A single REST call did succeed earlier the same evening and returned the right tool
(`ask_hermes` for "ตอนนี้ดิสก์เหลือเท่าไหร่"), so the harness itself works — the quota is the
blocker, not the code. No policy or tool-surface change may land before this table has a real
number in it: without a baseline, "better" is an opinion.

Record here, with the date and the exact command, once quota is back:

```
baseline (before policy change): accuracy __% · fact __% · job __% · monitor __% · memory __% · steer __% · stop __%
after policy change:             accuracy __% · ...
```
