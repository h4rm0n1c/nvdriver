#!/usr/bin/env python3
"""Tables for the stock-only L2 sub-line-stride sweeps (GTX 750 Ti, 2026-12-13).

Reads sweep-stock-l2-subline-{a,b}.csv (cuda_stride_sweep, 5 repetitions per pair), prints the median Mreads/s per
stride and span with distinct addresses, the a/b difference, and the same-span cells that separate the three
allocation-unit readings (32 B sectors, 64 B units, 128 B lines).
Usage: python3 -I l2_subline.py
"""
import collections, csv, pathlib, statistics

HERE = pathlib.Path(__file__).resolve().parent


def load(name):
    rows = [l for l in (HERE / name).read_text().splitlines() if l.startswith(("section,", "sweep,"))]
    cells = collections.defaultdict(list)
    for r in csv.DictReader(rows):
        cells[(int(r["stride_bytes"]), int(r["span_bytes"]))].append(float(r["mreads_per_s"]))
    return {k: statistics.median(v) for k, v in cells.items()}


a, b = load("sweep-stock-l2-subline-a.csv"), load("sweep-stock-l2-subline-b.csv")
print("worst a/b difference: %.1f %%" % (100 * max(abs(a[k] / b[k] - 1) for k in a)))
spans = sorted({k[1] for k in b})
print("stride | " + " | ".join(f"{s >> 10} KiB" for s in spans))
for stride in sorted({k[0] for k in b}):
    print(f"{stride} B | " + " | ".join(f"{b[(stride, s)]:.0f} ({s // stride})" for s in spans))
print("\nsame-span cells (sweep b): stride, span, lines(128 B), units(64 B), sectors(32 B), Mreads/s")
for stride, span in ((256, 4 << 20), (128, 4 << 20), (32, 2 << 20), (64, 2 << 20)):
    n = span // stride
    print(stride, f"{span >> 20} MiB", min(n, span // 128), min(n, span // 64), min(n, span // 32), round(b[(stride, span)]))
