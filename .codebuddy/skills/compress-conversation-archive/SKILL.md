---
name: compress-conversation-archive
description: Compress oversized JSON conversation archives that exceed an import size cap (e.g. a 20 MB limit). Use when a user reports an archive "too large to import" or asks to compress/split a conversation export, especially CodeBuddy-style exports with `conversations[].requests[].messages[]` and a bulky per-message `extra` field. Produces a gzip artifact and, when needed, standard-JSON shards with element-conservation checks.
---

# Compress Conversation Archive

## Overview

Reduce a conversation-archive JSON from hundreds of megabytes to below an import
size cap without losing messages. The method removes one redundant per-message
metadata field at the **byte level** (avoiding `json.load()` MemoryError on large
files), then emits a gzip artifact and/or schema-valid JSON shards.

## When to use

- An archive import fails because the file exceeds a size limit (20 MB in the
  observed case).
- A user asks to "compress", "shrink", or "split" a conversation export.
- The archive follows the CodeBuddy export shape described in
  `references/archive_format.md`.

Do **not** use this for arbitrary JSON where `message`/`extra` semantics are
unknown. Inspect first, then decide.

## Workflow

### Step 1 - Inspect before touching anything

Read `references/archive_format.md` for the observed schema and pitfalls. Then
measure the file:

```bash
python -c "import os; p=r'PATH'; print(os.path.getsize(p)/1024/1024)"
```

Determine the real size contributors by walking the structure **only if the file
is small enough to parse**; for 100+ MB files, rely on raw-byte regex counts and
the field patterns described in the reference.

Key question: which large field is **not** the conversation body? In the observed
export, `extra` (a string, ~42 MB across 32,846 messages) was removable while
`message` (~87 MB) had to be preserved.

### Step 2 - Run the compressor

```bash
python scripts/archive_compressor.py INPUT.json \
    --limit-mb 20 \
    --drop-field extra \
    --split-array requests
```

Options:

- `--drop-field` - redundant string field to strip (default `extra`).
- `--split-array` - array whose elements are counted and sharded (default `requests`).
- `--out-dir` - output directory (default: input's directory).
- `--keep-shards` - also emit shards when gzip already fits.

The script never modifies the input. It prints structural-vs-literal field hit
counts, removal count, gzip size, shard sizes, and an element-conservation check.

### Step 3 - Verify the artifacts

Confirm all of the following before reporting success:

1. The gzip artifact is below the limit (`< 20 MB` in the observed case).
2. Every shard is below the limit and parses as valid JSON.
3. `element conservation` printed by the script is `OK` (e.g. 32,846 == 32,846).
4. The source file's size and hash are unchanged.

If structural hits and removed counts differ, stop: the field has non-string
values or the regex is wrong. Adjust `--drop-field` or patch the pattern.

### Step 4 - Recommend the import path

- If the importer accepts `.gz`, recommend the single gzip artifact.
- If it only accepts `.json`, recommend the shards **in order**, and warn that an
  importer which overwrites rather than appends will keep only the last shard.
- State plainly that the source file was untouched.

## Critical rules

- Never call `json.load()` on a 100+ MB archive; use byte-level operations.
- Never write a field regex before checking the file's literal separator style
  (`,"field":"..."` vs `,"field": "..."`).
- Never report success without the element-conservation check.
- Keep the user's original file intact; write new artifacts alongside it.

## Resources

- `scripts/archive_compressor.py` - byte-level compressor / sharding CLI. Run it
  directly; it is deterministic and keeps the source read-only.
- `references/archive_format.md` - observed schema, measured field sizes, the five
  pitfalls, and the importer decision guide. Read before customizing the script.
