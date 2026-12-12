# Addendum to #1381: what sets the two boundaries in the GM107 sparse-read map

**Status: draft for review by SAFry76. Not yet posted on #1381.**

Authors: h4rm0n1c (analysis). SAFry76 contributed the Tesla M10 data and the 128 KiB big-page implementation; whether he is a co-author is his decision.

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

## Prior literature

- **Mei & Chu**, "Dissecting GPU Memory Hierarchy through Microbenchmarking", arXiv:1509.02308. GTX 980 under stock:
  - L1 TLB: 16 entries of "2 MB".
  - L2 TLB: 65 entries (one set of 17 and six of 8).
  - L2 cache: 32-byte line, replacement not LRU, hashed mapping.
- **Karnagel, Ben-Nun, Werner, Habich and Lehner**, "Big Data causing Big (TLB) Problems: Taming Random Memory Accesses on the GPU", DaMoN 2017. K80 (GK210) and P100 under stock:
  - K80 has three TLB levels: 16 × 128 KB, 65 × 2 MB and about 1,032 × 2 MB (about 2,064 MB).
  - The two larger levels use a page 16 times the allocation page. Section 4.5 offers, explicitly as speculation, that a miss loads 16 contiguous pages.
- **What agrees with this work:** the factor of 16 between the allocation page and the group.
- **What does not:**
  - Neither study could test 4 KiB pages, because stock maps big pages.
  - Our pairs at exactly 1,024 groups are slow, where a 1,032-entry LRU structure would hold them.
- Both studies measure other chips (GK210, GP100, GM204), not GM107. Their numbers are context here, not GM107 facts.

## Competing explanations (none is established)

| Explanation | Against this data |
|---|---|
| Translation entries that each cover 16 aligned pages, with a capacity between 512 and 1,024 | fits |
| A page-walk cache of 128-byte page-table lines, same capacity | fits; same predictions on these access patterns |
| Page-table lines kept in the L2 data cache with ordinary replacement | does not fit (finding 1, last point) |
| A set-associative structure indexed by low address bits, with a power-of-two number of sets | does not fit: at 512 groups, group spacings of 1, 2, 4, 8, 16 and 32 are all fast |
| The page-directory structure | does not fit: 1,024 groups inside one directory entry are slow; 512 groups over nine entries are fast |
| "Spread of page-table memory plus ≥ 1,024 distinct addresses" | fits these patterns; clustered addresses would separate it |
| Other translations (code, constants, output buffer) taking entries | possible addition; would put the effective limit a few entries below the nominal size |

## Predictions (written before any test)

1. **Stock only, a Maxwell board with at least 4 GiB, 128 KiB big pages.**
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
2. **Clustered addresses:** 1,024 addresses that fall in 512 groups spread over 1 GiB. The group explanation predicts fast; "spread plus addresses" predicts slow. This needs a new access-pattern option in the tool.
3. **Finer sampling** of G between 512 and 1,024. A sharp onset near 1,024 points to a fully associative structure. A gradual onset below 1,024 points to non-LRU replacement or associativity. This needs non-power-of-two slot counts in the tool.
4. **L2 allocation unit**, stock only, strides of 32, 64 and 128 B:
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

```
cd reports/gm107-translation-groups
python3 -I classify.py ../gm107-750ti-stride-sweep > classify-output.txt
python3 -I figure.py
```

The three input CSVs are the files published with #1351. They match the files the analysis was first run on in every data row; the only difference is one summary title line that the published copies leave out.
