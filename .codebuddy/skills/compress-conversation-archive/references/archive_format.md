# Conversation archive format and hard-won pitfalls

## Observed schema (CodeBuddy conversation export, 2026-12)

```
{
  "schema": "...",
  "schemaVersion": 1,
  "exportedAt": "...",
  "data": {
    "conversations": [
      {
        "id": "...", "name": "...", "originalId": "...",
        "requests": [
          {
            "id": "...", "type": "...", "startedAt": "...", "state": "...",
            "usage": {...},
            "messages": [
              {
                "createdAt": "...",
                "extra": "{...}",     # string, often large, NOT the message body
                "id": "...",
                "message": "...",     # actual conversation text -- preserve
                "references": [...],
                "role": "user|assistant|tool"
              }
            ]
          }
        ]
      }
    ],
    "lastMessageAt": "..."
  }
}
```

Measured example (137.42 MB, 1 conversation / 950 requests / 32,846 messages):

| Field | Bytes | MB | Drop? |
|---|---:|---:|---|
| `message` | 90,867,406 | 86.66 | **No** - the conversation itself |
| `extra` | 43,799,950 | 41.77 | **Yes** - per-message metadata string |
| `id`, `createdAt`, `role`, `references`, `usage` | ~3 MB | ~3 | No |

Full gzip of the untouched file was **20.89 MB** -- still over a 20 MB import cap.
Removing `extra` first produced **18.78 MB**, with zero messages lost.

## Pitfalls (each one cost a run)

1. **`json.load()` on 100+ MB dies with `MemoryError`.** A 137 MB JSON expands to
   >1 GB of Python objects. Parse raw bytes with regex/byte scanning instead. Peak
   memory with the byte-level approach: ~250 MB.

2. **Inspect the field's exact byte format before writing the regex.** The export
   was pretty-printed: `"extra": "..."` -- **a space after the colon**. A compact-style
   pattern `,"extra":"..."` matched **0** occurrences. Use `,\s*"field":\s*"..."`.

3. **Field-name hits in raw bytes are not field occurrences.** `"extra"` appeared
   34,575 times while only 32,846 were actual fields; the rest were conversation
   text discussing the field. Always anchor on the structural form `,"field":`.

4. **Never trust "success" without a conservation check.** Count the target array's
   elements before and after sharding (e.g. 32,846 messages before and across all
   parts). Silent drops produce a perfectly valid-looking but incomplete archive.

5. **Keep the source untouched.** Write artifacts to new paths; verification can
   re-read and compare. Users may need the original to retry with a different strategy.

## Decision guide

- Importer accepts `.gz` -> use the single gzip artifact (fewest moving parts).
- Importer only accepts `.json` -> import shards in order (each is a schema-valid
  archive with a subset of `requests`).
- If shards are imported into the same destination, check whether the importer
  **appends or overwrites** before proceeding; overwriting means only the last
  shard survives. In that case request a different approach from the user.
