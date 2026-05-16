#!/usr/bin/env python3
"""
SRT modifier:
  1) Converts Simplified Chinese -> Traditional Chinese (Hong Kong variant).
  2) Splits long subtitle lines into TV-style chunks at natural pauses.
  3) Strips trailing punctuation from each subtitle line.

Usage:
    python3 srt_modifier.py input.srt [-o output.srt]
"""

import argparse
import re
import sys
from pathlib import Path
from opencc import OpenCC

# TV-style subtitle sizing (Chinese characters).
TARGET_LEN = 14   # ideal length per line
MAX_LEN = 20      # hard upper bound; longer lines are split

# Punctuation we split on (in order of preference: strongest break first).
BREAK_PUNCT_STRONG = "。！？!?"
BREAK_PUNCT_MEDIUM = "，、；：,;:"
BREAK_PUNCT_WEAK = " "

# Punctuation to strip from edges of each subtitle line.
EDGE_PUNCT = "。！？，、；：,.!?;:… 　"

# Minimum on-screen duration per subtitle line (ms). Chunks shorter than this
# borrow time from longer neighbors so nothing flashes by unreadably.
MIN_DURATION_MS = 700


def parse_srt(text: str):
    """Parse SRT into [(index, start, end, body_text)]."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    blocks = re.split(r"\n\s*\n", text)
    entries = []
    for block in blocks:
        lines = block.split("\n")
        if len(lines) < 2:
            continue
        idx = lines[0].strip()
        time_line = lines[1].strip()
        body = "\n".join(lines[2:]).strip()
        m = re.match(r"(\d{2}:\d{2}:\d{2},\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2},\d{3})", time_line)
        if not m:
            continue
        entries.append((idx, m.group(1), m.group(2), body))
    return entries


def time_to_ms(t: str) -> int:
    h, m, rest = t.split(":")
    s, ms = rest.split(",")
    return ((int(h) * 60 + int(m)) * 60 + int(s)) * 1000 + int(ms)


def ms_to_time(ms: int) -> str:
    ms = max(0, ms)
    h = ms // 3600000
    ms -= h * 3600000
    m = ms // 60000
    ms -= m * 60000
    s = ms // 1000
    ms -= s * 1000
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def strip_edge_punct(s: str) -> str:
    return s.strip(EDGE_PUNCT).strip()


BRACKET_PAIRS = {"(": ")", "（": "）", "[": "]", "【": "】", "「": "」", "『": "』"}
LATIN_PHRASE_RE = re.compile(r"[A-Za-z0-9]+(?:[ \-_·][A-Za-z0-9]+)*")


def compute_nocut_zones(text: str):
    """Return [(start, end)] ranges where a cut between two chars is forbidden.
    A cut at index i is unsafe if any zone has start < i < end."""
    zones = []
    # Latin phrases (incl. internal single spaces/hyphens between Latin runs).
    for m in LATIN_PHRASE_RE.finditer(text):
        if m.end() - m.start() > 1:
            zones.append((m.start(), m.end()))
    # Matched brackets.
    stack = []
    closes = {v: k for k, v in BRACKET_PAIRS.items()}
    for i, ch in enumerate(text):
        if ch in BRACKET_PAIRS:
            stack.append((ch, i))
        elif ch in closes and stack and stack[-1][0] == closes[ch]:
            _, oi = stack.pop()
            zones.append((oi, i + 1))
    return zones


def is_safe_cut(text: str, i: int, zones=()) -> bool:
    """A cut at i splits text[i-1] from text[i]. Returns False inside a no-cut zone."""
    if i <= 0 or i >= len(text):
        return True
    left, right = text[i - 1], text[i]
    if left.isalnum() and right.isalnum():
        return False
    for s, e in zones:
        if s < i < e:
            return False
    return True


def find_best_split(text: str, zones=()) -> int:
    """
    Choose a split index for `text` so the left piece is <= MAX_LEN and as close
    to TARGET_LEN as possible. Prefer strong punctuation, then medium, then
    whitespace, then any safe cut. Never cuts inside an alphanumeric run.
    """
    n = len(text)
    if n <= MAX_LEN:
        return n

    window_end = min(n, MAX_LEN + 1)
    window_start = max(1, TARGET_LEN - 6)

    def best_in_window(chars: str):
        best = -1
        for i in range(window_start, window_end):
            if text[i - 1] in chars and is_safe_cut(text, i, zones):
                if best == -1 or abs(i - TARGET_LEN) < abs(best - TARGET_LEN):
                    best = i
        return best

    for charset in (BREAK_PUNCT_STRONG, BREAK_PUNCT_MEDIUM, BREAK_PUNCT_WEAK):
        idx = best_in_window(charset)
        if idx != -1:
            return idx

    # Fallback: any safe cut, searching outward from TARGET_LEN. Allow a few
    # chars past MAX_LEN if needed to keep a Latin phrase or bracket pair whole.
    soft_cap = min(n, MAX_LEN + 10)
    for offset in range(0, n + 1):
        for cand in (TARGET_LEN - offset, TARGET_LEN + offset):
            if 1 <= cand <= soft_cap and is_safe_cut(text, cand, zones):
                return cand

    return min(TARGET_LEN, n)


def split_text(text: str):
    """Split a single subtitle body into TV-style chunks."""
    # Normalize whitespace/newlines inside a single subtitle.
    text = re.sub(r"\s+", "", text)  # Chinese subtitles don't use spaces
    if not text:
        return []

    chunks = []
    remaining = text
    while len(remaining) > MAX_LEN:
        zones = compute_nocut_zones(remaining)
        cut = find_best_split(remaining, zones)
        chunks.append(remaining[:cut])
        remaining = remaining[cut:]
    if remaining:
        chunks.append(remaining)

    # Strip edge punctuation (leading + trailing) per chunk.
    chunks = [strip_edge_punct(c) for c in chunks]
    chunks = [c for c in chunks if c]
    return chunks


def redistribute_time(start_ms: int, end_ms: int, chunks):
    """
    Allocate [start_ms, end_ms] across chunks, proportional to char count, with
    a per-chunk minimum (MIN_DURATION_MS) so no line flashes too fast.

    Guarantees: spans are contiguous; first starts at start_ms; last ends at
    end_ms exactly; every span is non-empty.
    """
    n = len(chunks)
    duration = max(0, end_ms - start_ms)
    if n == 0:
        return []
    if n == 1:
        return [(start_ms, end_ms)]

    # If the whole slot can't even fit n * MIN_DURATION_MS, just split evenly
    # — the source itself was too tight; nothing else we can do.
    min_total = MIN_DURATION_MS * n
    if duration <= min_total:
        step = duration / n
        spans = []
        for i in range(n):
            s = start_ms + int(round(step * i))
            e = end_ms if i == n - 1 else start_ms + int(round(step * (i + 1)))
            spans.append((s, e))
        return spans

    # Proportional allocation with a floor.
    total_chars = sum(len(c) for c in chunks) or 1
    raw = [duration * (len(c) / total_chars) for c in chunks]
    floored = [max(MIN_DURATION_MS, r) for r in raw]

    # Scale back so the sum matches duration exactly (taking only from the
    # chunks that are above the floor).
    overflow = sum(floored) - duration
    if overflow > 0:
        # Pool of chunks that can give time back without breaching the floor.
        give = [(i, floored[i] - MIN_DURATION_MS) for i in range(n) if floored[i] > MIN_DURATION_MS]
        total_give = sum(g for _, g in give) or 1
        for i, g in give:
            floored[i] -= overflow * (g / total_give)

    spans = []
    cursor = start_ms
    for i, dur in enumerate(floored):
        if i == n - 1:
            spans.append((cursor, end_ms))
        else:
            nxt = cursor + int(round(dur))
            # Never let cursor pass end_ms; keep a slot for remaining chunks.
            nxt = min(nxt, end_ms - MIN_DURATION_MS * (n - i - 1))
            spans.append((cursor, nxt))
            cursor = nxt
    return spans


def process(srt_text: str, variant: str = "s2hk") -> str:
    cc = OpenCC(variant)
    entries = parse_srt(srt_text)

    out_blocks = []
    new_idx = 1
    for _, start, end, body in entries:
        converted = cc.convert(body)
        chunks = split_text(converted)
        if not chunks:
            continue
        spans = redistribute_time(time_to_ms(start), time_to_ms(end), chunks)
        for (s, e), text in zip(spans, chunks):
            out_blocks.append(
                f"{new_idx}\n{ms_to_time(s)} --> {ms_to_time(e)}\n{text}\n"
            )
            new_idx += 1
    return "\n".join(out_blocks)


def main():
    ap = argparse.ArgumentParser(description="Convert SRT: Simplified -> Traditional, TV-style chunking, no trailing punctuation.")
    ap.add_argument("input", type=Path, help="Path to input .srt file")
    ap.add_argument("-o", "--output", type=Path, help="Output path (default: <input>_modified.srt)")
    ap.add_argument("--variant", default="s2hk", choices=["s2t", "s2hk", "s2tw", "s2twp"], help="OpenCC conversion variant (default: s2hk)")
    ap.add_argument("--target-len", type=int, default=TARGET_LEN, help="Target characters per subtitle line")
    ap.add_argument("--max-len", type=int, default=MAX_LEN, help="Max characters per subtitle line")
    args = ap.parse_args()

    globals()["TARGET_LEN"] = args.target_len
    globals()["MAX_LEN"] = args.max_len

    in_path: Path = args.input
    out_path: Path = args.output or in_path.with_name(in_path.stem + "_modified.srt")

    srt_text = in_path.read_text(encoding="utf-8")
    result = process(srt_text, variant=args.variant)
    out_path.write_text(result, encoding="utf-8")
    print(f"Wrote: {out_path}")


if __name__ == "__main__":
    main()
