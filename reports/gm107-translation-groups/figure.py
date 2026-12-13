#!/usr/bin/env python3
"""Principal figure of the GM107 translation-group report: the 2-D cliff collapses to one axis (distinct 16-entry groups).
Input: cells.csv from classify.py (published raw CSVs). Sweep section only (139 cells per arm)."""
import math, sys
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
plt.rcParams["svg.hashsalt"] = "gm107-translation-groups"  # fixed SVG element ids, so the SVG checksum reproduces
import csv
cells = {}
for r in csv.DictReader(open("cells.csv")):
    cells[f"{r['section']},{r['span_bytes']},{r['stride_bytes']}"] = {"slots": int(r["slots"]), "groups64k": int(r["groups_64k"]),
        "groups2m": int(r["groups_2m"]), "bp_minus": float(r["bp_minus_mreads"]), "bp_plus": float(r["bp_plus_mreads"])}
sw = {k: v for k, v in cells.items() if k.startswith("sweep,")}
BLUE, ORANGE = "#2a78d6", "#eb6834"
INK, INK2, GRID, SURF = "#0b0b0b", "#52514e", "#e4e3df", "#fcfcfb"
plt.rcParams.update({"font.size": 10, "axes.edgecolor": INK2, "axes.labelcolor": INK, "xtick.color": INK2,
                     "ytick.color": INK2, "font.family": "DejaVu Sans"})
fig, axes = plt.subplots(1, 2, figsize=(11, 4.6), sharey=True, facecolor=SURF)
def jitter(k, side):  # deterministic small horizontal offset: arms side by side, cells spread a little
    span, stride = (int(x) for x in k.split(",")[1:])
    return (0.86 if side == 0 else 1.16) * (1 + 0.05 * ((span.bit_length() + stride.bit_length()) % 5 - 2) / 2)
for ax in axes:
    ax.set_facecolor(SURF); ax.set_xscale("log", base=2); ax.set_yscale("log")
    ax.grid(True, which="major", color=GRID, linewidth=0.8); ax.set_axisbelow(True)
    for s in ("top", "right"): ax.spines[s].set_visible(False)
# (a) old axis: distinct addresses per launch
ax = axes[0]
for side, (name, key, col, mk, z) in enumerate((("BP- (4 KiB PTEs written)", "bp_minus", BLUE, "o", 4), ("BP+ (128 KiB PTEs written)", "bp_plus", ORANGE, "s", 3))):
    xs = [v["slots"] * jitter(k, side) for k, v in sw.items()]; ys = [v[key] for v in sw.values()]
    ax.scatter(xs, ys, s=22, marker=mk, facecolor=col, edgecolor=SURF, linewidth=0.8, label=name, zorder=z)
ax.set_xlabel("distinct addresses read per launch")
ax.set_ylabel("median reads per second (millions)")
ax.set_title("(a) By distinct addresses: slow and fast cells overlap", loc="left", color=INK, fontsize=10.5)
ax.legend(frameon=False, loc="center left", bbox_to_anchor=(0.0, 0.42))
# (b) new axis: distinct 16-entry groups
ax = axes[1]
ax.axvspan(724, 2 ** 19, color="#f1efe9", zorder=0)
ax.axvline(724, color=INK2, linewidth=1, linestyle=(0, (3, 3)))
ax.text(800, 1500, "1,024 groups and more:\nall 55 BP- cells slow", color=INK, fontsize=9, va="top")
ax.text(500, 1500, "up to 512 groups:\nno slow cell", color=INK, fontsize=9, va="top", ha="right")
for side, (name, key, gk, col, mk, z) in enumerate((("BP- (group = 16 x 4 KiB = 64 KiB)", "bp_minus", "groups64k", BLUE, "o", 4),
                               ("BP+ (group = 16 x 128 KiB = 2 MiB)", "bp_plus", "groups2m", ORANGE, "s", 3))):
    xs = [v[gk] * jitter(k, side) for k, v in sw.items()]; ys = [v[key] for v in sw.values()]
    ax.scatter(xs, ys, s=22, marker=mk, facecolor=col, edgecolor=SURF, linewidth=0.8, label=name, zorder=z)
ax.set_xlabel("distinct 16-entry page-table groups touched per launch")
ax.legend(frameon=False, loc="center left", bbox_to_anchor=(0.0, 0.42))
ax.set_title("(b) By distinct 16-entry groups: one step, between 512 and 1,024", loc="left", color=INK, fontsize=10.5)
ax.set_xlim(0.7, 2 ** 19); axes[0].set_xlim(16 * 0.7, 2 ** 19)
axes[0].set_ylim(1, 3000)
fig.text(0.01, 0.01, "GTX 750 Ti BP-/BP+ sweeps of 2026-12-12 published with #1351 (139 pairs each, median of 3), both at SM 404 MHz; "
         "the builds differ only in the mapper's 128 KiB path.\n"
         "Pattern: one 32-bit read per slot, slots = span / stride, fixed pseudo-random order over a prefix of one allocation; "
         "not arbitrary random access.\n"
         "Group count = min(distinct addresses, span / group size). Rule fitted after the data (threshold in (512, 1,024]); "
         "not a prospective test.",
         fontsize=8, color=INK2)
fig.tight_layout(rect=(0, 0.09, 1, 1))
for ext in ("png", "svg"):
    fig.savefig(f"gm107-translation-groups.{ext}", dpi=150, facecolor=SURF, metadata={"Date": None} if ext == "svg" else None)
print("ok")
