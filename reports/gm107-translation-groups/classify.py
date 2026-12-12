#!/usr/bin/env python3
"""Independent reproduction of the BP- cliff classification from the raw published sweep CSVs.

Input: the three raw CSVs of reports/gm107-750ti-stride-sweep/ (sweep-stock-580.178.04.csv, sweep-bp-minus.csv,
sweep-bp-plus.csv). Does not read medians.csv.
Median over repetitions per (section, span, stride). Classifies each BP- cell by the ratio to the stock cell.
Tests the one-parameter rule  G = min(slots, span // U) >= T  for units U and thresholds T,
and the two-threshold rule (span >= 64 MiB and slots >= 1024).
Usage: python3 -I classify.py ../gm107-750ti-stride-sweep   (writes cells.csv in the current directory)
"""
import csv, statistics, sys, collections
d = sys.argv[1]
def load(name):
    cells = collections.defaultdict(list); meta = {}
    with open(f"{d}/{name}") as f:
        rows = [l for l in f if not l.startswith('#') and not l.startswith(('metric', 'gflops', 'sm_mhz'))]
    for r in csv.DictReader(rows):
        if r['section'] not in ('legacy', 'sweep') or not (r['span_bytes'] or '').strip().isdigit() or not (r.get('rep') or '').strip().isdigit(): continue
        k = (r['section'], int(r['span_bytes']), int(r['stride_bytes']))
        cells[k].append(float(r['mreads_per_s'])); meta[k] = int(r['slots'])
    return {k: statistics.median(v) for k, v in cells.items()}, meta, {k: len(v) for k, v in cells.items()}
st, slots, nst = load('sweep-stock-580.178.04.csv')
bm, _, nbm = load('sweep-bp-minus.csv')
bp, _, nbp = load('sweep-bp-plus.csv')
keys = sorted(set(st) & set(bm) & set(bp))
sec = collections.Counter(k[0] for k in keys)
print("cells:", len(keys), dict(sec), "reps per cell (bp-minus):", sorted(set(nbm.values())))
ratio = {k: bm[k] / st[k] for k in keys}
slow = {k for k in keys if ratio[k] < 0.05}
r_slow = max(ratio[k] for k in slow); r_fast = min(ratio[k] for k in keys if k not in slow)
print(f"slow: {len(slow)} (sweep {sum(k[0]=='sweep' for k in slow)}, legacy {sum(k[0]=='legacy' for k in slow)}); "
      f"max slow ratio {r_slow:.4f}, min fast ratio {r_fast:.4f}, gap x{r_fast/r_slow:.0f}")
# absolute check without stock: BP- Mreads/s
print("BP- slow Mreads/s range %.2f-%.2f; fast min %.1f" % (min(bm[k] for k in slow), max(bm[k] for k in slow),
      min(bm[k] for k in keys if k not in slow)))
def G(k, U): return slots[k] if k[2] >= U else k[1] // U
res = {}
for U in [2**i for i in range(12, 21)]:
    for T in [256, 384, 512, 640, 768, 896, 1024, 1536, 2048]:
        for subset in ('all', 'sweep'):
            ks = [k for k in keys if subset == 'all' or k[0] == 'sweep']
            mis = sum((G(k, U) >= T) != (k in slow) for k in ks)
            res[(U, T, subset)] = mis
for subset, n in (('all', len(keys)), ('sweep', sec['sweep'])):
    best = sorted((m, U, T) for (U, T, s), m in res.items() if s == subset)[:5]
    print(f"{subset} ({n} cells): best (misclassified, unit, threshold):", best)
    for U in [2**i for i in range(12, 21)]:
        print(f"   unit {U>>10:5d} KiB: min misclassified {min(res[(U,T,subset)] for T in [256,384,512,640,768,896,1024,1536,2048])}")
two = sum(((k[1] >= 64 << 20) and slots[k] >= 1024) != (k in slow) for k in keys)
print("two-threshold rule misclassified (all):", two)
# BP+ : groups of 16 x 128 KiB
bp_ratio = {k: bp[k] / st[k] for k in keys}
print("BP+ min ratio %.3f; max groups(2 MiB) %d" % (min(bp_ratio.values()), max(G(k, 2 << 20) for k in keys)))
# groups at the boundary and their group stride
print("cells at 512 and 1024 groups (64 KiB):")
for k in keys:
    g = G(k, 65536)
    if g in (512, 1024):
        gs = max(1, k[2] // 65536)
        print(f"  {k[0]:6s} span {k[1]>>20:5d} MiB stride {k[2]>>10:5d} KiB slots {slots[k]:7d} groups {g:5d} "
              f"group-stride {gs:3d} ratio {ratio[k]:.4f} {'SLOW' if k in slow else 'fast'}")
with open("cells.csv", "w", newline="") as f:
    w = csv.writer(f)
    w.writerow(["section", "span_bytes", "stride_bytes", "slots", "groups_64k", "groups_2m", "stock_mreads",
                "bp_minus_mreads", "bp_plus_mreads", "bp_minus_slow"])
    for k in sorted(keys):
        w.writerow([k[0], k[1], k[2], slots[k], G(k, 65536), G(k, 2 << 20), round(st[k], 4), round(bm[k], 4),
                    round(bp[k], 4), int(k in slow)])
