# Addendum to #1381: what sets the two boundaries in the GM107 sparse-read map

**Status: draft for review by SAFry76. Not yet posted on #1381.**

Authors: h4rm0n1c (analysis). SAFry76 contributed the Tesla M10 data and the 128 KiB big-page implementation; whether he is a co-author is his decision. Independent hardware tests (prediction 1 and the clustered-address test): ruckc (Quadro M2000M).

This addendum re-analyses data that is already public. There are no new runs.
- Its input is the three GTX 750 Ti CSV files in `reports/gm107-750ti-stride-sweep/` (#1351) and the Tesla M10 per-pair table of #1381.
- The scripts in this directory reproduce every number from those files.
- **Everything under "Findings" was found after looking at the data.** It is a description of the data, not a confirmed prediction.
- The predictions at the end were written down before any test of them.

![GTX 750 Ti sweeps: (a) read rate against distinct addresses, slow and fast cells overlap; (b) read rate against distinct 16-entry page-table groups, one step between 512 and 1,024](gm107-translation-groups.png)

## Findings (retrospective)

### 1. The collapse without big pages follows one count: distinct 16-entry page-table groups

- Define G = min(distinct addresses per launch, span / 64 KiB). With 4 KiB pages, 64 KiB is 16 page-table entries, which is one 128-byte line of 8-byte entries.
- In the GTX 750 Ti run without big pages (BP-), every pair with G ≥ 1,024 is slow (1.7 to 4.4 Mreads/s), and every pair with G ≤ 512 is not (39.8 Mreads/s or more).
  - This holds for all 139 pairs of the sweep matrix and for the 4 legacy points (143 cells, 58 slow).
  - The legacy points use their own allocations and a different launch pattern. The ratio between the slowest fast cell and the fastest slow cell is 16.
- Other group sizes fit worse. At its best threshold, 32 KiB misclassifies 5 cells and 128 KiB misclassifies 6. 4 KiB, 16 KiB, 256 KiB and larger misclassify between 10 and 25.
- On this matrix the rule is the same partition as the earlier one, "span ≥ 64 MiB and ≥ 1,024 distinct addresses". It uses one number instead of two, but it is not extra evidence: both rules were fitted to the same data.
- **The boundary is observed, not a measured capacity.** The data only bracket it: 512 groups are fast and 1,024 are slow, because spans and strides are powers of two. No count between them was measured.
- With 128 KiB pages (BP+), 16 entries cover 2 MiB, so a launch inside 1 GiB touches at most 512 groups. That is consistent with "no collapse with big pages anywhere in the map". It does not test the rule: BP+ never reaches 1,024 groups.
- Inside the slow region the rate is graded. The median is 3.2 Mreads/s at 1,024 groups, 2.2 at 2,048, 1.9 at 4,096 and 1.8 from 8,192.
- At 512 groups, the pairs stay fast even when they read 131,072 distinct 128-byte lines (16 MiB) per launch through the 2 MiB L2 (32 MiB span, 256 B stride). So whatever holds the translations for those 512 groups is not displaced by ordinary L2 data traffic.

### 2. The lower plateau is an L2 effect, the same on both boards and both drivers

- The rate drops between 16,384 and 32,768 distinct addresses at every span from 8 MiB to 1 GiB.
  - The same drop is on the 750 Ti and on the M10.
  - It is under stock and under `nvidia_rs`, with and without big pages.
- It does not depend on page size or span. It agrees with a capacity limit in the L2: the kernel reads with `ld.global.cg`, which caches in L2 only.
- Whether 16,384 equals "the 2 MiB L2" depends on the unit the L2 allocates.
  - It does if the unit is a 128-byte line.
  - It does not if the unit is the 32-byte sector that Mei & Chu report as the L2 line size (effective capacity 0.5 to 1 MiB).
  - This is not settled.

## Prospective test of prediction 1 (independent hardware test by ruckc)

**Run by:** ruckc, on his Quadro M2000M (GM107, 4 GiB) under stock 580.196.07, using this tool at `f93565ba`. The prediction (prediction 1 below) was written and posted before his run. Data and full provenance: `m2000m-ruckc/`.

![Quadro M2000M, stock: every cell at 1,024 or more 2 MiB groups is slow, every other cell is fast](m2000m-ruckc/m2000m-prospective-test.png)

- **What was predicted:** slow at a 2 GiB span with a stride of 2 MiB or less; fast at 4 and 8 MiB; nothing slow at 1 GiB or less.
- **What was observed:**
  - The six 2 GiB cells at 64 KiB to 2 MiB read 94 to 136 Mreads/s.
  - The 4 and 8 MiB cells read 1,122 and 1,160.
  - All 39 cells at 1 GiB or less read between 1,130 and 9,299.
- **Exact group counts:** the allocation starts 1.875 MiB into a 2 MiB-aligned group. Counting aligned groups exactly, the slow cells touch 1,025 groups (1,024 at the 2 MiB stride), and the 4 MiB cell touches 512.
  - With "slow when 1,024 or more groups", all 47 cells are classified correctly (`m2000m-ruckc/figure_prospective.py` recomputes the counts).
- **This confirms a prospective prediction** on a second board, a different stock version, and 128 KiB pages (configured geometry, `0x100c80` bit 0 clear).
- **It does not establish:**
  - the page size that maps the allocation;
  - the hardware mechanism;
  - the capacity of the structure involved.
- **It does not separate** the group rule from "page-table spread plus 1,024 or more distinct addresses". For uniform strides both predict the same cells. A clustered-address test is being prepared.
- **Unexplained:** the collapse here is shallow (0.08 to 0.12 of the plateau) compared with the 750 Ti's 4 KiB-page collapse (0.002 to 0.005). Its depth also does not change monotonically with stride.

## Prospective test 2: clustered addresses (independent hardware test by ruckc)

**Run by:** ruckc, on his Quadro M2000M under stock 580.196.07, using the address-pattern mode of this tool (fork commit `6d8676b0`, stacked on #1424). The predictions were written before the run (#1381 7664061638). Data and provenance: `m2000m-ruckc-clustered/`.

![Clustered-address test: measured medians per cell, and which of the three rules each cell's result agrees with](m2000m-ruckc-clustered/m2000m-clustered-test.png)

- **Purpose.** The uniform-stride sweeps could not separate three rules:
  - **H-group:** slow at 1,024 or more aligned groups;
  - **H-spread:** slow when the page-table range is large and 1,024 or more addresses are read;
  - **H-anchor:** like H-group, but a miss fills the 16 pages starting at the missing page.
- **Design.** Five fixed address sets in one 2 GiB span were read with the same kernel, visiting order, reads per launch and timing.
- **Result.** All six cells came out as H-group predicted:
  - P2 (1,024 addresses in 512 groups) and P5 (2,048 in 512) are fast (1,096 and 1,091 Mreads/s), like the P3 control. That rules out H-spread.
  - P4 (1,024 aligned groups, but only 512 unaligned windows) is slow (108), like the P1 control. That rules out H-anchor.
- **Checks** (reproduced from the CSV):
  - The two P1 cells, first and last, agree within 0.7 %.
  - Repetitions agree within 2.3 %.
  - The clock moved by +2.3 %.
  - Fast cells ran 64 launches and slow cells about 20, as the tool sizes each sample. The per-launch host cost (about 10 µs against 1-10 ms per launch) cannot account for a tenfold difference.
  - The address table adds one group to every cell equally.
  - P5 touches more distinct cache lines than P1 and is still fast, so this is not L2 data capacity.
- **Established.** A behavioural rule for this GM107 under stock with 128 KiB pages configured: throughput depends on the number of distinct **aligned** 2 MiB groups a launch touches. The threshold lies between 513 and 1,025 groups. The number of addresses does not matter once the group count is fixed.
- **Not established:**
  - which structure holds the groups (aligned grouped TLB entries and a cache of aligned 128-byte page-table lines both predict every cell);
  - the page size that maps the allocation;
  - the capacity, beyond the bracket.

## Test of prediction 4 (run on 2026-12-13, after this draft was first shared)

One stock-only session on the GTX 750 Ti (stock 580.178.04, no `nvidia_rs`, no clock change):
- Tool: `tools/cuda_stride_sweep.c` built from master `c1121e07`.
- Workload: strides of 32, 64, 128 and 256 B over spans from 256 KiB to 16 MiB, with 4,194,304 reads per launch and 5 repetitions. The same sweep ran twice.
- Quality: both runs completed and every repetition passed its checksum. The allocation was 128-byte aligned (VA `0x501fe0000`). The SM clock was 1,126 to 1,151 MHz, and the two runs differ by at most 2.1 % on any pair.
- Data and script: `l2-subline/`.

Median Mreads/s, second run (distinct addresses in brackets):

| stride | 1 MiB span | 2 MiB | 4 MiB | 8 MiB |
|---|---|---|---|---|
| 32 B | 5,628 (32,768) | 5,409 (65,536) | 1,013 (131,072) | 910 |
| 64 B | 5,628 (16,384) | 5,414 (32,768) | 1,007 (65,536) | 916 |
| 128 B | 5,627 (8,192) | 5,298 (16,384) | 995 (32,768) | 899 |
| 256 B | 5,628 (4,096) | 5,627 (8,192) | 1,825 (16,384) | 900 (32,768) |

- **The pre-registered reading rule does not separate the three units.** That rule looked for one step per stride. An effect that the predictions did not include sits at the same place: above a 2 MiB span the rate falls even when the L2 is not full (finding 3).
- **Comparing cells at the same span separates them.** This comparison was made after seeing the data, so it is weaker than the pre-registered test. Each reading has to explain all cells with one capacity:
  - **32-byte sectors:** 32 B stride at 2 MiB is fast with 65,536 sectors (2 MiB), so the capacity would have to be at least 2 MiB. 128 B stride at 4 MiB is slow with 32,768 sectors (1 MiB), so it would have to be less than 1 MiB. No single capacity fits both.
  - **64-byte units:** fast at 32,768 units (32 B stride, 2 MiB), and slow at 32,768 units (128 B stride, 4 MiB). No single capacity fits.
  - **128-byte lines:** fast at 16,384 lines in every stride, and slow at 32,768. This fits.
  - The 4 MiB cells at 256 B and 128 B are in the same translation regime. Only their line count differs (16,384 against 32,768), and their rates differ (1,825 against 995).
- **The reading that survives** is that the L2 consumes capacity per 128-byte line touched, about 16,384 lines (2 MiB).
  - Whether the L2 tags whole lines, or allocates 32-byte sectors but fills whole lines, is not separated. Mei & Chu's "32-byte line" may be the transfer size.
  - This is the remaining reading after a post-hoc comparison. It is not a confirmed prediction.

## Finding 3 (retrospective): a 16-page span effect

- In the published 750 Ti CSV files, the rate drops between a 2 MiB and a 4 MiB span when the number of distinct addresses stays fixed, far below any L2 limit:
  - stock: 5,457 to 1,501 Mreads/s at 1,024 and at 4,096 addresses alike;
  - BP+ (128 KiB pages): 1,948 to 534.
- BP- (4 KiB pages) is already low at 1 MiB (608). The BP+/BP- ratio is 4.1 at 2 MiB, 1.25 at 4 MiB and 1.0 at 32 MiB.
- 2 MiB is 16 pages of 128 KiB. That matches a 16-entry translation level that holds the allocation page, as Karnagel et al. measured on K80 (L1 TLB of 16 × 128 KB).
- This is a hypothesis for GM107, not established.
- It predicts that with 4 KiB pages the same drop happens at a span of 64 KiB. That has not been run.

## Prior literature

The grouping and its alignment are not new. Prior measurements on other NVIDIA GPUs, all under stock drivers:

- **Zhang, Allen, Yao, Gao and Ge**, "TunneLs for Bootlegging: Fully Reverse-Engineering GPU TLBs for Challenging Isolation Guarantees of NVIDIA MIG", ACM CCS 2023, DOI 10.1145/3576915.3616672. Turing and Ampere.
  - Translations share one L2/L3 TLB entry when the pages are in the same *aligned* 16-page range (1 MB for 64 KB pages, 32 MB for 2 MB pages).
  - They report this "disproves" dynamically coalescing entries.
  - Their eviction-set method identifies the TLB structure. Ours does not: it cannot separate a grouped TLB from a page-walk cache.
- **Jia, Maggioni, Staiger and Scarpazza**, "Dissecting the NVIDIA Volta GPU Architecture via Microbenchmarking", arXiv:1804.06826, 2018. Their table includes a Maxwell M60 (GM204):
  - L1 TLB of 128 KiB entries (about 2 MiB reach);
  - L2 TLB of 2 MiB entries (about 128 MiB);
  - L3 of about 2,048 MiB in 2 MiB entries, so about 1,024 entries.
  This is the closest prior Maxwell data. It agrees with our 1,024-group threshold and our 2 MiB span effect.
- **Karnagel, Ben-Nun, Werner, Habich and Lehner**, "Big Data causing Big (TLB) Problems", DaMoN 2017. K80 and P100.
  - The factor 16, and an L3 of about 1,032 entries on K80.
  - They suggest, explicitly as speculation, a 16-page fill on a miss. Our P4 cell contradicts a fill anchored at the missing page.
- **Nayak, Pratheek B., Ganapathy and Basu**, "(Mis)managed", ACM ASIA CCS 2021. Pascal: 16-page units and a last level near 1,025 MB. They read this as dynamic coalescing, which Zhang et al. dispute.
- **Mei and Chu**, "Dissecting GPU Memory Hierarchy through Microbenchmarking", arXiv:1509.02308 (TPDS 2017). GTX 980:
  - a 16-entry L1 TLB with "2 MB" entries, which the later papers read as 128 KB entries probed at 2 MB stride;
  - a 32-byte L2 line, which is in tension with our post-hoc per-128-byte-line reading;
  - non-LRU replacement and hashed mapping.

**What this work adds,** within the papers we checked:
- data for GM107;
- the same rule under one driver with two page-table entry sizes, 4 KiB (64 KiB groups) and 128 KiB (2 MiB groups);
- predictions published before independent tests on another person's board, under another stock version.

It does not add a TLB structure; Zhang et al. measure that directly for later generations. Full comparison with verified citations: private working manuscript, to be published with this report.

## Competing explanations (none is established)

| Explanation | Against this data |
|---|---|
| Translation entries that each cover 16 aligned pages, with a capacity between 512 and 1,024 | fits |
| A page-walk cache of 128-byte page-table lines, same capacity | fits; same predictions on these access patterns |
| Page-table lines kept in the L2 data cache with ordinary replacement | does not fit (finding 1, last point) |
| A set-associative structure indexed by low address bits, with a power-of-two number of sets | does not fit: at 512 groups, group spacings of 1, 2, 4, 8, 16 and 32 are all fast |
| The page-directory structure | does not fit: 1,024 groups inside one directory entry are slow; 512 groups over nine entries are fast |
| "Spread of page-table memory plus ≥ 1,024 distinct addresses" | ruled out by the clustered-address test (P2, P5 fast) |
| A miss fills 16 pages starting at the missing page (unaligned window) | ruled out by the clustered-address test (P4 slow) |
| Other translations (code, constants, output buffer) taking entries | possible addition; would put the effective limit a few entries below the nominal size |

## Predictions (written before any test)

1. **Stock only, a Maxwell board with at least 4 GiB, 128 KiB big pages.** (Tested by ruckc on 2026-12-12; see "Prospective test of prediction 1". The text below is unchanged from before the run.)
   - If the whole allocation is mapped with 128 KiB pages and the group rule holds:
     - slow if and only if min(distinct addresses, span / 2 MiB) ≥ 1,024;
     - that is, 2 GiB at a stride of 2 MiB or less, and 4 GiB at a stride of 4 MiB or less;
     - fast at 2 GiB/4 MiB, at 4 GiB/8 MiB, and everywhere at 1 GiB or less.
   - **What the run can and cannot tell about the mapping:**
     - A sweep does not measure page size. The configured big-page size (`0x100c80` bit 0), the allocation granularity reported by CUDA, and the page size of the PTEs that map this allocation are three different things. The run observes none of them directly.
     - Fast pairs from 64 MiB to 1 GiB would show only that the first 1 GiB behaves unlike 4 KiB mapping under the same rule. That inference uses the rule under test.
     - If the upper part of the allocation were mapped with 4 KiB pages, the 2 GiB and 4 GiB pairs would collapse at the same strides as predicted. A collapse at exactly the predicted pairs is therefore consistent with the prediction, but it does not exclude that case.
     - A run with no collapse at 2 GiB or 4 GiB is informative either way: the group size then does not scale with the page size under stock, or something else holds the translations.
     - Only reading the page-table entries of the allocation would establish its mapping size.
2. **Clustered addresses:** 1,024 addresses that fall in 512 groups spread over 1 GiB. The group explanation predicts fast; "spread plus addresses" predicts slow. This needs a new access-pattern option in the tool. (Tested by ruckc on 2026-12-13 with a 2 GiB span; see "Prospective test 2". The text is unchanged from before the run.)
3. **Finer sampling** of G between 512 and 1,024. A sharp onset near 1,024 points to a fully associative structure. A gradual onset below 1,024 points to non-LRU replacement or associativity. This needs non-power-of-two slot counts in the tool.
4. **L2 allocation unit**, stock only, strides of 32, 64 and 128 B (run on 2026-12-13; see "Test of prediction 4"; the text below is unchanged from before the run):
   - A 32-byte allocation unit keeps the step between 16,384 and 32,768 addresses at every stride.
   - 64-byte units move it to 32,768 to 65,536 at 32 B stride.
   - 128-byte lines move it to 32,768 to 65,536 at 64 B stride, and to 65,536 to 131,072 at 32 B stride.
5. **64 KiB pages** (a future point; no implementation is proposed): the group would be 1 MiB, so 1 GiB at a stride of 1 MiB or less would collapse on a 2 GiB card.

## Not claimed

- No GM107 TLB size, associativity, replacement policy or page-walk cost. The number of entries in any translation structure is not established by this data.
- Nothing about what stock does at 2 GiB.
- No reason for the M10's lower plateau being 0.88 of the 750 Ti under stock only.

## Files and reproduction

| File | Content |
|---|---|
| `classify.py` | reads the three CSVs of `reports/gm107-750ti-stride-sweep/`, takes per-cell medians, tests group sizes and thresholds, and writes `cells.csv` |
| `classify-output.txt` | its output |
| `cells.csv` | the 143 cells: groups of 64 KiB and 2 MiB, stock, BP- and BP+ medians, and the slow flag |
| `figure.py` | draws `gm107-translation-groups.png` / `.svg` from `cells.csv` (matplotlib) |
| `m2000m-ruckc-clustered/` | ruckc's clustered-address run (CSV as posted), its provenance, and `figure_clustered.py` |
| `m2000m-ruckc/` | ruckc's stock-only M2000M run (CSV as he posted it), its provenance, and `figure_prospective.py` |
| `l2-subline/` | the two stock-only sub-line-stride sweeps (CSV) and `l2_subline.py`, which prints the tables above |

```
cd reports/gm107-translation-groups
python3 -I classify.py ../gm107-750ti-stride-sweep > classify-output.txt
python3 -I figure.py
```

The three input CSVs are the files published with #1351. They match the files the analysis was first run on in every data row; the only difference is one summary title line that the published copies leave out.
