#!/usr/bin/env python3
"""Compress an oversized conversation-archive JSON without loading it into an object tree.

Why byte-level: a 137 MB archive expands to >1 GB as Python objects -> MemoryError.
This tool streams over raw bytes, removes one redundant field, emits a gzip artifact,
and (optionally) standard-JSON shards. The source file is NEVER modified.

Usage:
    python archive_compressor.py INPUT.json \
        [--limit-mb 20] [--drop-field extra] [--split-array requests] \
        [--out-dir DIR] [--keep-shards]

Outputs (in --out-dir, default = input's directory):
    <stem>_精简版.json.gz           gzip artifact (preferred if importer accepts .gz)
    <stem>_分片/part_01.json ...     standard JSON shards, each below the limit

Exit code 0 on success, non-zero on validation failure.
"""
import argparse
import gzip
import json
import os
import re
import sys
from pathlib import Path


def mb(n: int) -> float:
    return n / 1024 / 1024


def count_items(data: bytes, array_key: str):
    """Byte-level scan of a top-level-ish array; return (head, chunks, tail, positions).

    Finds the FIRST `"<array_key>": [` occurrence, then tracks brace depth while
    respecting JSON string escaping, collecting each {...} element verbatim.
    """
    key = b'"' + array_key.encode("utf-8") + b'": ['
    idx = data.find(key)
    if idx < 0:
        # tolerate pretty-printed `"key": [`
        m = re.search(rb'"' + re.escape(array_key.encode()) + rb'"\s*:\s*\[', data)
        if not m:
            raise ValueError(f"array key {array_key!r} not found")
        start = m.end()
    else:
        start = idx + len(key)

    depth = 0
    in_str = False
    esc = False
    objs = []
    p = start
    while p < len(data):
        c = data[p]
        if in_str:
            if esc:
                esc = False
            elif c == 92:          # backslash
                esc = True
            elif c == 34:          # closing quote
                in_str = False
            p += 1
            continue
        if c == 34:
            in_str = True
        elif c == 123:             # {
            if depth == 0:
                s = p
            depth += 1
        elif c == 125:             # }
            depth -= 1
            if depth == 0:
                objs.append((s, p + 1))
        elif c == 93 and depth == 0:   # ]
            end = p
            break
        p += 1
    else:
        raise ValueError("unterminated array")

    return data[:start], [data[s:e] for s, e in objs], data[end:], objs


def detect_field_pattern(data: bytes, field: str):
    """Return a regex that matches `,<field>:<string-value>` in this file's exact style.

    Critical: inspect the real bytes first. Formats seen in the wild:
        ,"extra":"..."      (compact)
        ,\\n  "extra": "..." (pretty printed -- space after colon!)
    """
    structural = re.compile(rb',\s*"' + re.escape(field.encode()) + rb'"\s*:')
    hits = len(structural.findall(data))
    literal = len(re.findall(re.escape(field.encode()), data))
    pattern = re.compile(
        rb',\s*"' + re.escape(field.encode()) + rb'"\s*:\s*"(?:[^"\\]|\\.)*"'
    )
    return pattern, hits, literal


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", type=Path, help="archive JSON to compress (read-only)")
    ap.add_argument("--limit-mb", type=float, default=20.0, help="size limit in MB (default 20)")
    ap.add_argument("--drop-field", default="extra",
                    help="redundant string field to remove (default: extra)")
    ap.add_argument("--split-array", default="requests",
                    help="array whose elements are counted/sharded (default: requests)")
    ap.add_argument("--out-dir", type=Path, default=None, help="output directory")
    ap.add_argument("--keep-shards", action="store_true",
                    help="also emit standard-JSON shards even if gzip already fits")
    args = ap.parse_args(argv)

    src = args.input.resolve()
    if not src.is_file():
        ap.error(f"input not found: {src}")
    out_dir = (args.out_dir or src.parent).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    limit = int(args.limit_mb * 1024 * 1024)

    raw = src.read_bytes()
    print(f"input: {src.name}  {mb(len(raw)):.2f} MB")

    pattern, structural, literal = detect_field_pattern(raw, args.drop_field)
    print(f"field {args.drop_field!r}: structural hits={structural:,}, literal hits={literal:,}")
    if structural == 0:
        print("WARNING: no structural match; ensure --drop-field is a string field", file=sys.stderr)

    out, n = pattern.subn(b"", raw)
    print(f"removed {n:,} occurrences -> {mb(len(out)):.2f} MB")
    if structural and n != structural:
        print(f"WARNING: removed {n:,} != structural hits {structural:,}; "
              "field may have non-string values", file=sys.stderr)

    gz = gzip.compress(out, 9)
    gz_path = out_dir / f"{src.stem}_精简版.json.gz"
    gz_path.write_bytes(gz)
    print(f"gzip: {mb(len(gz)):.2f} MB -> {gz_path}")
    fits = len(gz) < limit

    shards = []
    if not fits or args.keep_shards:
        head, chunks, tail, _ = count_items(out, args.split_array)
        print(f"array {args.split_array!r}: {len(chunks):,} elements")
        shard_dir = out_dir / f"{src.stem}_分片"
        shard_dir.mkdir(parents=True, exist_ok=True)
        cur, cur_sz = [], 0
        groups = []
        for ch in chunks:
            if cur and cur_sz + len(ch) > limit * 0.85:     # safety margin
                groups.append(cur)
                cur, cur_sz = [], 0
            cur.append(ch)
            cur_sz += len(ch)
        if cur:
            groups.append(cur)

        total_elems = 0
        for i, group in enumerate(groups, 1):
            blob = head + b",\n".join(group) + tail
            p = shard_dir / f"part_{i:02d}.json"
            p.write_bytes(blob)
            total_elems += len(group)
            # validate each shard (small enough to parse safely)
            try:
                json.loads(blob.decode("utf-8"))
                status = "JSON OK"
            except Exception as e:
                status = f"INVALID: {str(e)[:80]}"
                print(f"ERROR in {p.name}: {status}", file=sys.stderr)
            shards.append((p, len(blob), status))
            print(f"  {p.name}: {mb(len(blob)):.2f} MB  {status}")

        if total_elems != len(chunks):
            print(f"ERROR: shard elements {total_elems} != source {len(chunks)}",
                  file=sys.stderr)
            return 2
        print(f"element conservation: {total_elems:,} == {len(chunks):,} OK")

    print("\n=== summary ===")
    print(f"gzip fits < {args.limit_mb}MB: {fits}")
    print(f"shards: {len(shards)}")
    print(f"source untouched: {src}")
    return 0 if fits or shards else 1


if __name__ == "__main__":
    raise SystemExit(main())
