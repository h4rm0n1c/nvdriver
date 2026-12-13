#!/usr/bin/env python3
"""Third board: SAFry76's stock-only Tesla M10 4 GiB reach row against the 1,024-group rule.
Input: reach-stock-4g.csv (SAFry76, #1381 7670160438; included on a credit-only basis, same comment).
Checks every cell against the rule (slow iff >= 1,024 aligned 2 MiB groups) and draws the figure."""
import csv, collections, re, statistics
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
plt.rcParams["svg.hashsalt"] = "gm107-translation-groups"  # fixed SVG element ids, so the SVG checksum reproduces
t = open("reach-stock-4g.csv").read()
va = int(re.search(r"va=0x([0-9a-f]+)", t).group(1), 16)
rows = [l for l in t.splitlines() if l.startswith(("section,", "sweep,"))]
c = collections.defaultdict(list)
for r in csv.DictReader(rows):
    c[(int(r["span_bytes"]), int(r["stride_bytes"]))].append(float(r["mreads_per_s"]))
G = 2 << 20
def groups(span, stride):
    return len({(va + k * stride) // G for k in range(span // stride)})
# Classification: fast cells sit on a plateau near 1,160 Mreads/s, slow cells below 140.
SLOW_BELOW = 500.0
agree, slow = 0, []
for (span, stride), v in sorted(c.items()):
    g, m = groups(span, stride), statistics.median(v)
    agree += (g >= 1024) == (m < SLOW_BELOW)
    if m < SLOW_BELOW:
        slow.append((span >> 20, stride >> 10, g, m))
print(f"cells={len(c)} reps={sorted({len(v) for v in c.values()})} agree={agree}/{len(c)} va=0x{va:x}")
for span, stride, g, m in slow:
    print(f"slow span={span}MiB stride={stride}KiB groups={g} median={m:.1f}")
BLUE, ORANGE, INK, INK2, GRID, SURF = "#2a78d6", "#eb6834", "#0b0b0b", "#52514e", "#e4e3df", "#fcfcfb"
fig, ax = plt.subplots(figsize=(7.2, 4.4), facecolor=SURF)
ax.set_facecolor(SURF); ax.set_xscale("log", base=2); ax.set_yscale("log")
ax.grid(True, color=GRID, linewidth=0.8); ax.set_axisbelow(True)
for s in ("top", "right"): ax.spines[s].set_visible(False)
ax.axvspan(724, 4096, color="#f1efe9", zorder=0)
ax.axvline(724, color=INK2, linewidth=1, linestyle=(0, (3, 3)))
for (span, stride), v in sorted(c.items()):
    g, m = groups(span, stride), statistics.median(v)
    four = span == 4 << 30
    ax.scatter([g * (1.06 if four else 0.94)], [m], s=30 if four else 18, marker="o",
               facecolor=ORANGE if four else BLUE, edgecolor=SURF, linewidth=0.8, zorder=3)
ax.scatter([], [], s=30, facecolor=ORANGE, edgecolor=SURF, label="4 GiB span (the new row)")
ax.scatter([], [], s=18, facecolor=BLUE, edgecolor=SURF, label="64 MiB to 2 GiB spans")
ax.legend(frameon=False, loc="lower left")
ax.text(780, 3000, "predicted slow:\n1,024 groups or more", fontsize=9, color=INK, va="top")
ax.set_xlabel("distinct aligned 2 MiB groups per launch (16 x 128 KiB, configured size)")
ax.set_ylabel("median reads per second (millions)")
ax.set_title(f"Tesla M10 die 3, stock 580.178.04 (SAFry76): {agree}/{len(c)} cells as predicted",
             loc="left", fontsize=10.5, color=INK)
fig.text(0.01, 0.01, "Prediction posted before the run (#1381 7660940801, 22:14 UTC 12 Dec; group counts 7662761825, 00:23 UTC);\n"
         "run posted 09:58 UTC 13 Dec (#1381 7670160438). Run and data: SAFry76. Configured geometry only; PTE size not observed.\n"
         "Allocation 1.875 MiB into an aligned group: slow cells touch 1,024 to 2,049 groups, fast cells at most 513. One run.",
         fontsize=7.5, color=INK2)
fig.tight_layout(rect=(0, 0.10, 1, 1))
for ext in ("png", "svg"):
    fig.savefig(f"m10-reach-4g.{ext}", dpi=150, facecolor=SURF, metadata={"Date": None} if ext == "svg" else None)
print("ok")
