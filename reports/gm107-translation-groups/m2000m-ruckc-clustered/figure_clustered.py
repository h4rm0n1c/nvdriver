#!/usr/bin/env python3
"""Clustered-address test (ruckc, Quadro M2000M, stock 580.196.07): predictions written before the run vs measurement.
Input: pattern-stock-m2000m.csv (#1381 7664184591, SHA-256 47df4f4c...6117b)."""
import csv, statistics
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
plt.rcParams["svg.hashsalt"] = "gm107-translation-groups"  # fixed SVG element ids, so the SVG checksum reproduces
rows = [r for r in csv.DictReader(l for l in open("pattern-stock-m2000m.csv") if l.startswith(("section,", "address_pattern,")))]
cells = []
for r in rows:  # cells in file order; a new cell starts when the pattern changes or rep restarts at 0
    if not cells or cells[-1]["p"] != r["pattern"] or r["rep"] == "0":
        cells.append({"p": r["pattern"], "v": [], "a": int(r["addresses"]), "g": int(r["groups_aligned"]), "w": int(r["windows_unaligned"])})
    cells[-1]["v"].append(float(r["mreads_per_s"]))
PRED = {"P1": "SSS", "P2": "FSF", "P3": "FFF", "P4": "SSF", "P5": "FSF"}  # H-group, H-spread, H-anchor
NAME = {"P1": "P1 uniform", "P2": "P2 clustered", "P3": "P3 half", "P4": "P4 straddle", "P5": "P5 dense"}
SLOW, FAST, INK, INK2, GRID, SURF = "#eb6834", "#2a78d6", "#0b0b0b", "#52514e", "#e4e3df", "#fcfcfb"
fig, (ax, tb) = plt.subplots(2, 1, figsize=(9.8, 6.0), height_ratios=[3.1, 1.25], sharex=True, facecolor=SURF)
for a in (ax, tb):
    a.set_facecolor(SURF)
    for s in ("top", "right"): a.spines[s].set_visible(False)
ax.set_yscale("log"); ax.grid(True, axis="y", color=GRID, linewidth=0.8); ax.set_axisbelow(True)
for i, c in enumerate(cells):
    med = statistics.median(c["v"]); col = SLOW if PRED[c["p"]][0] == "S" else FAST
    ax.vlines(i, min(c["v"]), max(c["v"]), color=col, linewidth=2)
    ax.scatter([i] * len(c["v"]), c["v"], s=10, color=col, alpha=0.5, zorder=3)
    ax.scatter([i], [med], s=46, color=col, edgecolor=SURF, linewidth=1, zorder=4)
    ax.text(i, med * (1.35 if col == FAST else 0.7), f"{med:,.0f}", ha="center", va="center", fontsize=8.5, color=INK)
ax.set_ylim(50, 3000); ax.set_ylabel("Mreads/s (5 reps; dot = median)")
ax.set_title("Clustered-address test on a Quadro M2000M (stock): every cell as H-group predicted", loc="left", fontsize=10.5, color=INK)
ax.scatter([], [], color=SLOW, s=40, label="H-group predicted slow"); ax.scatter([], [], color=FAST, s=40, label="H-group predicted fast")
ax.legend(frameon=False, loc="center right", fontsize=8.5)
# prediction matrix: which hypotheses the measurement agrees with
hyps = ["H-group", "H-spread", "H-anchor"]
for i, c in enumerate(cells):
    meas = "S" if statistics.median(c["v"]) < 500 else "F"
    for j, h in enumerate(hyps):
        p = PRED[c["p"]][j]
        ok = p == meas
        tb.text(i, 2 - j, ("slow" if p == "S" else "fast") + (" ✓" if ok else " ✗"), ha="center", va="center",
                fontsize=8.5, color=INK if ok else SLOW, fontweight="normal" if ok else "bold")
tb.set_yticks([2, 1, 0]); tb.set_yticklabels([f"{h} predicted" for h in hyps], fontsize=8.5)
tb.set_ylim(-0.6, 2.6); tb.tick_params(axis="y", length=0); tb.spines["left"].set_visible(False)
tb.set_xticks(range(len(cells)))
labels = []
for i, c in enumerate(cells):
    name = NAME[c["p"]].replace("\n", " ")
    if c["p"] == "P1":
        name += " (first)" if i == 0 else " (last)"
    labels.append(f"{name}\n{c['a']:,} addresses\n{c['g']:,} groups\n{c['w']:,} windows")
tb.set_xticklabels(labels, fontsize=7.6)
fig.text(0.01, 0.005, "Predictions written before the run (#1381 7664061638). Run and data: ruckc (#1381 7664184591). "
         "✗ = prediction contradicted by the measurement.\nGroup counts are of the data addresses; the 8 KiB address table adds one group to every cell "
         "(1,025 or 513), so this test alone brackets the threshold at (513, 1,025].\nShows a behavioural rule (aligned 2 MiB groups); it does not identify the TLB structure, "
         "the mapping page size or the fill mechanism.", fontsize=7.3, color=INK2)
fig.tight_layout(rect=(0, 0.07, 1, 1))
for ext in ("png", "svg"):
    fig.savefig(f"m2000m-clustered-test.{ext}", dpi=150, facecolor=SURF, metadata={"Date": None} if ext == "svg" else None)
for c in cells:
    print(c["p"], len(c["v"]), round(statistics.median(c["v"]), 1), round(min(c["v"]), 1), round(max(c["v"]), 1))
