#!/usr/bin/env python3
"""Prospective test figure: ruckc's stock-only M2000M run against the prediction written before it.
Input: reach-stock-m2000m.csv (ruckc, #1381 7662328428; included with his permission, 7662846671)."""
import csv, collections, re, statistics
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
plt.rcParams["svg.hashsalt"] = "gm107-translation-groups"  # fixed SVG element ids, so the SVG checksum reproduces
t = open("reach-stock-m2000m.csv").read()
va = int(re.search(r"va=0x([0-9a-f]+)", t).group(1), 16)
rows = [l for l in t.splitlines() if l.startswith(("section,", "sweep,"))]
c = collections.defaultdict(list)
for r in csv.DictReader(rows):
    c[(int(r["span_bytes"]), int(r["stride_bytes"]))].append(float(r["mreads_per_s"]))
G = 2 << 20
def groups(span, stride):
    return len({(va + k * stride) // G for k in range(span // stride)})
BLUE, ORANGE, INK, INK2, GRID, SURF = "#2a78d6", "#eb6834", "#0b0b0b", "#52514e", "#e4e3df", "#fcfcfb"
fig, ax = plt.subplots(figsize=(7.2, 4.4), facecolor=SURF)
ax.set_facecolor(SURF); ax.set_xscale("log", base=2); ax.set_yscale("log")
ax.grid(True, color=GRID, linewidth=0.8); ax.set_axisbelow(True)
for s in ("top", "right"): ax.spines[s].set_visible(False)
ax.axvspan(724, 4096, color="#f1efe9", zorder=0)
ax.axvline(724, color=INK2, linewidth=1, linestyle=(0, (3, 3)))
for (span, stride), v in sorted(c.items()):
    g, m = groups(span, stride), statistics.median(v)
    two = span == 2 << 30
    ax.scatter([g * (1.06 if two else 0.94)], [m], s=30 if two else 18, marker="o",
               facecolor=ORANGE if two else BLUE, edgecolor=SURF, linewidth=0.8, zorder=3)
ax.scatter([], [], s=30, facecolor=ORANGE, edgecolor=SURF, label="2 GiB span (the predicted row)")
ax.scatter([], [], s=18, facecolor=BLUE, edgecolor=SURF, label="64 MiB to 1 GiB spans")
ax.legend(frameon=False, loc="lower left")
ax.text(780, 3000, "predicted slow:\n1,024 groups or more", fontsize=9, color=INK, va="top")
ax.set_xlabel("distinct aligned 2 MiB groups per launch (16 x 128 KiB, configured size)")
ax.set_ylabel("median reads per second (millions)")
ax.set_title("Quadro M2000M, stock 580.196.07 (ruckc): the prediction held", loc="left", fontsize=10.5, color=INK)
fig.text(0.01, 0.01, "Prediction written before the run (fork 5f11b359; #1381 22:14 UTC); run posted 23:52 UTC (#1381 7662328428).\n"
         "Run and data: ruckc. Consistent with the group rule; mapping page size and mechanism not observed.\n"
         "No address table: slow cells touch 1,024 (2 MiB stride) or 1,025 groups, fast cells at most 513; "
         "bracket (513, 1,024].", fontsize=7.5, color=INK2)
fig.tight_layout(rect=(0, 0.10, 1, 1))
for ext in ("png", "svg"):
    fig.savefig(f"m2000m-prospective-test.{ext}", dpi=150, facecolor=SURF, metadata={"Date": None} if ext == "svg" else None)
print("ok")
