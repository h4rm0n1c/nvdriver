# GM107 (Maxwell): the mapper's PTE size, aligned 16-PTE groups and sparse-read throughput

This report relates a driver decision, the size of the page-table entries (PTEs) the mapper writes, to translation behaviour measured on GM107. All rates and onsets refer to one tested access pattern (below), not to arbitrary random access.

- **Controlled mapper-policy comparison (GTX 750 Ti).** Two `nvidia_rs` builds differ only in the mapper's 128 KiB big-page path. With 4 KiB PTEs written, 58 of 143 cells are slow (1.7 to 4.4 Mreads/s, 64x to 232x below the 128 KiB build at the same clock); with 128 KiB PTEs written, none are.
- **Rule fitted after the data (750 Ti).** The slow cells are those that touch **1,024 or more distinct aligned groups of 16 PTEs**; cells at 512 or fewer are fast. With 4 KiB PTEs a group is 64 KiB, so in the tested pattern cells are slow from a **64 MiB** span when 1,024 or more slots are read.
- **Prospective tests (Quadro M2000M, stock, independent tester).** With 128 KiB big pages configured (PTE size of the allocation not observed), the rule with 2 MiB groups predicted slow cells at a **2 GiB** span. Both tests matched every cell. Together they bracket the threshold at **(513, 1,024]** aligned groups.
- **Third board (Tesla M10, stock, measured by SAFry76).** A row at a 4 GiB tested allocation span, predicted before the run, matched all 55 cells (same bracket); the collapse deepens at 2,048 groups.

**Tested pattern.** One allocation; every span is a prefix of it. Slots = span / stride, both powers of two; each read is one 32-bit `ld.global.cg` at a slot, in a fixed pseudo-random order (`(i * 0x9e3779b1) & (slots - 1)`) that repeats within and across launches; at least 2^20 reads per launch. 750 Ti: spans 1 MiB to 1 GiB, strides 256 B to 2 MiB. M2000M test 1: spans 64 MiB to 2 GiB, strides 64 KiB to 8 MiB. Test 2: five fixed address sets in one 2 GiB span. M10 row: spans 64 MiB to 4 GiB, strides 64 KiB to 8 MiB. Other patterns (denser reuse, several allocations, non-power-of-two layouts, mixed access) were not measured.

Data, scripts and checksums are here; the joint report in #1381 has the starting measurements.

![GTX 750 Ti, 4 KiB against 128 KiB PTEs written, same clock: read rate by distinct addresses (a) and by distinct 16-PTE groups (b)](gm107-translation-groups.png)

## Prior work, what this report adds, hypotheses

- **Prior work.** Higher TLB levels on NVIDIA GPUs hold entries that cover 16 pages, about 1,000 in the last level (Karnagel et al., K80; Jia et al., Maxwell M60; Nayak et al., Pascal); Mei & Chu measured a 16-entry L1 TLB (GTX 980). Zhang et al. (CCS 2023) showed with eviction sets on Turing and Ampere that translations share an entry when they fall in one **aligned** 16-page range, at 64 KB and 2 MB pages; their driver did not allocate 4 KB device pages. Li et al. use aligned 16-sub-entry TLBs and a 1,024-entry last level as a simulator baseline. Grouping, alignment, the factor 16 and a last level near 1,000 entries are prior work. **This report makes no discovery claim about them.**
- **What this report adds**, within the papers we checked:
  1. a controlled mapper-policy comparison on one board: 4 KiB against 128 KiB PTEs written by the same driver (stock drivers do not offer 4 KiB device mappings);
  2. the throughput onset stated as a group count a driver can compute from its own PTE size and allocation alignment;
  3. GM107 measurements (the nearest prior Maxwell data are GM204);
  4. prospective tests: predictions posted before runs by an independent tester on hardware we never accessed.
- **Retrospective (rule found after the data).** The 1,024-group rule was fitted to the 750 Ti data after nine units were tried. Its threshold of 1,024 is the largest value consistent with that data, not a measured capacity.
- **Prospective (established independently).** On the M2000M the rule's predictions held in all 47 + 6 cells (and in all 55 cells of the M10 4 GiB row), and the slow and fast cells of the two tests bracket the threshold at (513, 1,024] aligned groups (section 4).
- **Behaviour, not structure.** Agreement with an aligned-group model is behavioural. It does not show how the GM107 TLBs or a page-walk cache are organised. Competing explanations stay open (section 4).
- **Hypotheses.** Which structure holds the groups; the capacity inside the bracket; that the M2000M allocation is mapped with 128 KiB PTEs (a post-hoc inference that uses the rule); a span effect at 16 allocation pages.

## Written and configured page size

- **Written**: the PTE size the mapper wrote for the measured allocation. Known only for the two `nvidia_rs` builds on the GTX 750 Ti.
  - **BP- (4 KiB), by code.** Build `3ef8ff3f` has no big-PTE path.
  - **BP+ (128 KiB), by the mapper log** of the run's own boot (`kernel-after.log`, SHA-256 `cd2e5907…2fdf27fc`, kept privately). Tag 77 (big page table linked under a directory slot) appears for slots `0xa0` and `0xa1`-`0xa8`, the slots of the 1 GiB sweep allocation (`0x501ce0000 >> 27 = 0xa0`, end `>> 27 = 0xa8`). Tag 78 (one 128 KiB PTE write) appears 195 times, capped at 64 per tree, none inside the sweep allocation (the cap is reached first). In `44b9f43b` a big table is linked only in `write_pte_v1_big`, just before a 128 KiB PTE write, so each slot got at least one written 128 KiB PTE. **Not shown:** that every 128 KiB unit was written big (the mapper can fall back to 4 KiB per unit). No BP+ cell was slow, so any 4 KiB remainder never reached 1,024 groups.
- **Configured**: the big-page size selected by `0x100c80` bit 0 (750 Ti: #1370; M2000M: `0x00208000` before and after test 1, 128 KiB). It does not say which PTE size maps an allocation. Under stock that was never observed.

## 1. Controlled mapper-policy comparison, GTX 750 Ti (written PTE sizes; retrospective rule)

- **Setup.** GTX 750 Ti (GM107, 2 GiB). `nvidia_rs` BP+ (`109570c2`) and BP- (`3ef8ff3f`), both at SM 404 MHz; stock 580.178.04 as a reference (1,029 to 1,151 MHz). Tool `tools/cuda_stride_sweep.c` (#1350), tested pattern above. 139 (span, stride) pairs plus 4 legacy points, 3 repetitions. Input: the CSVs of #1351.
- **What differs between BP- and BP+.** The builds (stages `nvdriver-commit.h1PC22eB` = `3ef8ff3f`, `nvdriver-commit.eIkmccBD` = `109570c2`, by their build manifests) differ in one file: `git diff 109570c2 3ef8ff3f` is `src/nvidia/kernel/uvm_node.rs`, +3/-109, line for line the reverse of SAFry76's `44b9f43b`. By code, that path changes three things together:
  1. **PTE size.** For a local-VRAM run whose VA and physical address are 128 KiB-aligned, BP+ writes one 128 KiB PTE where BP- writes 32 PTEs of 4 KiB (BP+ falls back to 4 KiB for a unit where a small PTE is already set).
  2. **Table walked.** BP+ allocates an 8 KiB big page table (1,024 PTEs) per 128 MiB directory slot and sets the big half of that slot's dual PDE. BP- leaves the big half invalid and maps through the small table (32,768 PTEs per slot).
  3. **Page-table memory.** In BP+ a small table is allocated only where a 4 KiB PTE is written, so the tables, and the PTE lines that cover a span, differ in size and number. One 128-byte PTE line covers 64 KiB in BP- and 2 MiB in BP+.

  Teardown also differs (BP+ clears big PTEs on unmap). **Unchanged** by the commit: VA and physical allocation and their alignment (the sweep allocation is at VA `0x501ce0000` in both runs), PTE attributes (same arguments and the same version-2 to version-1 conversion), page-table memory type (both allocate tables with `dma_alloc_coherent`, in system memory), TLB invalidation (the same `flush_gpu_tlb` after each map; the commit adds or removes none), configured big-page size, CUDA library and benchmark binary (SHA-256 `209610b7…cd4a`). The runs were on two boots with the same steps, except that the BP- boot ran the stock sweep first. On GM107 the PTE size and the table that holds it cannot be changed separately, so this is a comparison of two mapper policies, not of PTE size alone.
- **Observed.** BP-: 58 of 143 cells slow (1.74 to 4.42 Mreads/s); all others 39.8 or more. BP+: none slow, and 64x to 232x faster in the 55 slow sweep pairs. Slow/stock ratios are at most 0.0053, fast ones at least 0.0866.
- **Rule (fitted).** G = min(distinct addresses, span / 64 KiB). "Slow if G ≥ T" misclassifies 0 of 143 cells for T from 640 to 1,024. Units from 4 KiB to 1 MiB misclassify 5 (32 KiB) to 25 (1 MiB) cells at their best thresholds (`classify-output.txt`). Spans and strides are powers of two, so the 750 Ti brackets the threshold at **(512, 1,024]**. The allocation starts at a 64 KiB boundary, and the sweep reads no address table, so no extra group is counted.
- **Limits.** Fitted after the data, nine units tried; on this matrix the same partition as "span ≥ 64 MiB and ≥ 1,024 addresses" (#1351). BP+ cannot test the threshold: inside 1 GiB a launch touches at most 512 groups of 2 MiB.
- **Graded slow region.** Median BP- 3.2 Mreads/s at 1,024 groups, 1.8 from 8,192: some reuse survives, which suggests non-LRU replacement or a second level (hypothesis).

## 2. Prospective test 1: uniform strides at 2 GiB (Quadro M2000M, stock)

![Quadro M2000M, stock: read rate by aligned 2 MiB groups](m2000m-ruckc/m2000m-prospective-test.png)

- **Prediction**, #1381 comment 7660940801 (2026-12-12 22:14:17 UTC; fork `5f11b359`): under stock with 128 KiB big pages, *if* the allocation is mapped with 128 KiB PTEs and the rule holds, slow if and only if min(addresses, span / 2 MiB) ≥ 1,024; that is, 2 GiB at a stride of 2 MiB or less, fast at 1 GiB or less. It stated in advance that the run could not show the PTE size, and that a 4 KiB mapping above 1 GiB would make the same cells slow.
- **Run**, by ruckc, comment 7662328428 (23:52:42 UTC, 1 h 38 min later): M2000M (GM107, 4 GiB), stock 580.196.07, tool `f93565ba`, `--no-legacy --min-span 64M --max-span 2G --min-stride 64K --max-stride 8M`. `# complete=1`, exit 0, no Xid. We reproduced the 47 cells from his CSV (comment 7662761825).
- **Result.** 2 GiB at strides of 64 KiB to 2 MiB: 94 to 136 Mreads/s; at 4 and 8 MiB: 1,122 and 1,160; the 39 cells at 1 GiB or less: 1,130 to 9,299. The allocation starts 1.875 MiB into an aligned group and the sweep reads no address table, so slow cells touch 1,025 groups (**1,024 at 2 MiB stride**), fast cells at most 513. **All 47 cells match**; test 1 alone brackets the threshold at (513, 1,024].
- **Adds:** the rule on a second board and stock version, with 2 MiB groups, conditional on the unobserved PTE size. It does not exclude H-spread (section 3).
- **Unexplained:** the drop is shallow (0.08 to 0.12 of the ~1,131 Mreads/s plateau, against 0.002 to 0.005 for written 4 KiB on the 750 Ti) and not monotonic in stride.

## 3. Prospective test 2: clustered addresses (Quadro M2000M, stock)

![Clustered-address test: medians per cell and the rules each agrees with](m2000m-ruckc-clustered/m2000m-clustered-test.png)

Three rules fit test 1: **H-group** (slow at ≥ 1,024 aligned groups), **H-spread** (slow when the PTE range is large and ≥ 1,024 addresses are read), **H-anchor** (as H-group, but a miss fills the 16 pages from the missing page). The address-pattern mode (fork `6d8676b0`) reads five fixed address sets in one 2 GiB span, all else equal. Each read first loads its address from an 8 KiB table.

- **Predictions**: comment 7664061638 (2026-12-13 02:01:46 UTC). The mode was committed at 02:00:25 and had not run on any GPU.
- **Run**, by ruckc, comment 7664184591 (02:11:24 UTC): stock 580.196.07, `--address-pattern P1,P2,P3,P4,P5,P1 --pattern-span 2G --pattern-group 2M --reps 5`. Complete, checksums passed, counts as predicted.
- **Adjudication**: comment 7664396788 (02:28:03 UTC), reproduced from the CSV.

Group counts are of the data addresses, as in the tool's output. The address table lies in a group of its own (VA `0x1301ee8000`) and adds one to every cell: 1,025 for P1 and P4, 513 for the others.

| Cell | Addresses | Aligned groups (+1 table) | Unaligned windows | Median Mreads/s | H-group | H-spread | H-anchor |
|---|---|---|---|---|---|---|---|
| P1 (control) | 1,024 | 1,024 (1,025) | 1,024 | 108.0 | ✓ | ✓ | ✓ |
| P2 2 per group | 1,024 | 512 (513) | 512 | 1,095.6 | ✓ | ✗ | ✓ |
| P3 (control) | 512 | 512 (513) | 512 | 1,095.9 | ✓ | ✓ | ✓ |
| P4 pairs at a boundary ± 128 KiB | 1,024 | 1,024 (1,025) | 512 | 108.5 | ✓ | ✓ | ✗ |
| P5 4 per group | 2,048 | 512 (513) | 512 | 1,090.7 | ✓ | ✗ | ✓ |
| P1 (repeat) | 1,024 | 1,024 (1,025) | 1,024 | 108.7 | ✓ | ✓ | ✓ |

- **Checks.** P1 first and last within 0.7 %; repetitions within 2.3 %; clock +2.3 %; launch overhead at most ~1.4 %. P5 touches more 128-byte lines than P1 and is fast, so L2 capacity is not the cause.
- **Established.** On this GM107 under stock (128 KiB configured), in this pattern, throughput follows the number of distinct **aligned** 2 MiB groups. With that count fixed, the address count does not matter, and the fill unit is the aligned group. Test 2 alone brackets the threshold at (513, 1,025].
- **PTE size, post-hoc inference (not a prediction).** In P2 and P5 every address is in its own 128 KiB page. With 4 KiB PTEs and the 750 Ti's 4 KiB behaviour, P2 would touch 1,025 and P5 2,049 aligned 64 KiB groups and both would be slow; with only the upper 1 GiB at 4 KiB, P5 would still touch about 1,280. Both are fast, which argues against a 4 KiB mapping. **The inference depends on the rule it supports.** The PTEs were not read.

## Third board (Tesla M10, stock): row at a 4 GiB tested span

4 GiB is the span of the tested allocation, not the memory installed on the M10 die (8 GiB).

![Tesla M10 die 3, stock: read rate by aligned 2 MiB groups](m10-safry76-reach-4g/m10-reach-4g.png)

- **Prediction**: comment 7660940801 (2026-12-12 22:14:17 UTC), the same one as test 1: slow at 2 GiB with a stride of 2 MiB or less and at 4 GiB with a stride of 4 MiB or less (13 of 55 pairs). The group counts for the 4 GiB row (2,048 / 1,024 / 512) followed in comment 7662761825 (00:23:37 UTC).
- **Run**, measured by SAFry76, comment 7670160438 (2026-12-13 09:58:59 UTC, about 11.7 h after the prediction): Tesla M10 die 3 (GM107, 8 GiB), stock 580.178.04, tool `f93565ba`, `--min-span 64M --max-span 4G --min-stride 64K --max-stride 8M`, 3 repetitions. `# complete=1`. Allocation at VA `0x701fe0000`, 1.875 MiB into an aligned group as on the M2000M. Data and provenance: `m10-safry76-reach-4g/`.
- **Result.** **55/55 cells agree** with "slow at 1,024 or more aligned 2 MiB groups". Fast cells (at most 513 groups) read 1,138 Mreads/s or more (plateau about 1,160); the 13 slow cells read 66 to 134. Fast at 2 GiB / 4 MiB (1,138) and 4 GiB / 8 MiB (1,159, 512 groups); slow at 4 GiB / 4 MiB (93.2, 1,024 groups). The six slow 2 GiB cells are within 2.1 % of the M2000M's, including the peak at 512 KiB. Bracket (513, 1,024], the same as the M2000M.
- **The collapse deepens with the group count**: 66 to 79 Mreads/s at 2,048 groups (4 GiB, strides of 2 MiB or less), against 93 to 134 at 1,024 (2 GiB row and 4 GiB / 4 MiB). The 750 Ti's slow region shows the same trend (section 1, graded slow region). Both depths stay far above the 750 Ti's written-4 KiB collapse.
- **Limits.** Stock, so only the configured big-page size (128 KiB, read on this board in earlier runs, not in this one) is known; the PTE size of the allocation was not observed. Same tested pattern; one run. SAFry76 wrote the mapper used in section 1, so this is a third board, not a further independent tester.

## 4. Threshold bracket and competing explanations

**Threshold bracket.** Counts include every group the measured reads touch (data and, in test 2, the address table); other resident translations (code, constants, output) are not counted.

| Source | Kind | Most groups in a fast cell | Fewest groups in a slow cell | Bracket |
|---|---|---|---|---|
| 750 Ti, BP- (64 KiB groups) | retrospective, rule fitted | 512 | 1,024 | (512, 1,024] |
| M2000M test 1 (no table) | prospective | 513 | 1,024 (2 MiB stride) | (513, 1,024] |
| M2000M test 2 (8 KiB table) | prospective | 513 | 1,025 | (513, 1,025] |
| M2000M, tests 1 and 2 | prospective | 513 | 1,024 | **(513, 1,024]** |
| Tesla M10, 4 GiB tested span (no table) | prospective | 513 | 1,024 (2 GiB / 2 MiB; 4 GiB / 4 MiB) | (513, 1,024] |

The adjudication comment (7664396788) gave (513, 1,025] for test 2 alone, which still holds. Test 1's slow cell at exactly 1,024 groups narrows the joint M2000M bracket to (513, 1,024]. This is a combination of the two tests, not a correction. If the three boards share one structure, the bracket over all three is also (513, 1,024]. All three are slow at 1,024 groups, which a fully associative LRU structure of ~1,032 entries (K80) would hold; with the graded slow region this points away from fully associative LRU (hypothesis).

| Explanation | Status |
|---|---|
| **E1** TLB entries covering 16 aligned PTEs, capacity ~1,024 | fits every result |
| **E2** page-walk cache of aligned 128-byte PTE lines, same capacity | fits every result |
| PTE lines in the L2 with ordinary replacement | excluded: 32 MiB at 256 B stride (512 groups) streams 16 MiB of lines per launch through the 2 MiB L2 and stays fast |
| low-bit power-of-two set index | excluded: at 512 groups, group spacings 1 to 32 are all fast |
| page-directory structure | excluded: 64 MiB at 1,024 groups (one directory entry) is slow; 1 GiB at 512 groups (nine entries) is fast |
| H-spread, H-anchor | excluded by P2/P5 and P4 |
| other resident translations (code, constants, output) | possible; lowers the effective threshold by a few entries |
| hashed set index (Zhang et al., Turing and Ampere) or a non-power-of-two set count | not excluded |

**E1 against E2.** Maxwell PTEs are 8 bytes, so a 128-byte line holds 16 PTEs and an aligned 16-PTE group is exactly one PTE line at either page size. A 16-sub-entry TLB entry filled from one line and a cache of PTE lines make the same throughput predictions for every pattern here, P4 included. The measurements fit both and identify neither; the behavioural rule is not evidence for one organisation of the TLBs or the walk cache.

## 5. Secondary results (GTX 750 Ti only)

- **L2 step.** In all three builds the rate drops between 16,384 and 32,768 distinct addresses per launch at every span from 8 MiB to 1 GiB (stock 1,144 to 830 Mreads/s at 1 GiB; BP+ 404 to 281). A pre-registered stock run with 32 to 256 B strides (`l2-subline/`) was inconclusive; a same-span comparison made afterwards fits only 128-byte lines (~16,384 lines, 2 MiB), in tension with Mei & Chu's 32-byte L2 line.
- **Span effect (retrospective).** At a fixed address count the rate drops between 2 and 4 MiB spans (stock 5,457 to 1,501; BP+ 1,948 to 534). With 128 KiB written, 2 MiB is 16 PTEs, matching a 16-entry level (K80, M60). Hypothesis; untested with 4 KiB PTEs.

## 6. Limitations

1. Only one board (GTX 750 Ti) has written 4 KiB PTEs.
2. **Written 128 KiB PTEs never reach the threshold** (a 2 GiB card cannot allocate a 2 GiB span). The 2 MiB-group threshold was seen only under stock, PTE size unobserved.
3. **The 64 MiB against 2 GiB contrast is not one controlled comparison**: written 4 KiB on the 750 Ti under `nvidia_rs` at 404 MHz, against configured 128 KiB on the M2000M under stock. The same-clock pair shows only that the 128 KiB mapper policy removes the collapse up to 1 GiB.
4. **The pair changes a mapper policy, not PTE size alone**: the table walked and the page-table memory change with it (section 1). Both builds keep page tables in system memory; where stock keeps them on the M2000M was not observed.
5. Drop depth differs by more than 10x between boards, unexplained.
6. E1 and E2 not separated; capacity bracketed only (power-of-two slot counts).
7. **One access pattern**: the onsets (64 MiB, 2 GiB) hold for the tested sparse pattern only.
8. Throughput only: no latency, counters or PTE reads. GM107 only. One run per configuration.

Not claimed: any GM107 TLB size, associativity, replacement policy, walk cost or page-walk-cache organisation, or the PTE size stock writes.

## 7. References

- Zhang, Allen, Yao, Gao, Ge. "TunneLs for Bootlegging: Fully Reverse-Engineering GPU TLBs for Challenging Isolation Guarantees of NVIDIA MIG." ACM CCS 2023, doi:10.1145/3576915.3616672. Turing, Ampere; eviction sets.
- Li, Wang, Wang, Eeckhout, Yang, Jaleel, Tang. "Improving Multi-Instance GPU Efficiency via Sub-Entry Sharing TLB Design." arXiv:2404.18361, 2024. A100 simulator.
- Karnagel, Ben-Nun, Werner, Habich, Lehner. "Big data causing big (TLB) problems." DaMoN 2017, doi:10.1145/3076113.3076115. K80; their speculative miss-anchored fill is contradicted by P4.
- Nayak, Pratheek B., Ganapathy, Basu. "(Mis)managed: A Novel TLB-based Covert Channel on GPUs." ASIA CCS 2021, doi:10.1145/3433210.3453077. Pascal.
- Jia, Maggioni, Staiger, Scarpazza. "Dissecting the NVIDIA Volta GPU Architecture via Microbenchmarking." arXiv:1804.06826. Includes Maxwell M60.
- Mei, Chu. "Dissecting GPU Memory Hierarchy through Microbenchmarking." IEEE TPDS 28(1), 2017, doi:10.1109/TPDS.2016.2549523. GTX 980.

## 8. Reproduce

| Use | `tools/cuda_stride_sweep.c` revision | Source SHA-256 |
|---|---|---|
| 750 Ti sweeps (#1351) | `fdf2f99a` (#1350 branch) | `63c4db34…7c343a0b` |
| merged tool; L2 sub-line runs | `c1121e07` (#1350) | `f12c414c…42447334` |
| prospective test 1; M10 4 GiB-span row | `f93565ba` (#1424) | `aa522e22…deef4fc5` |
| prospective test 2 | `6d8676b0` (h4rm0n1c fork, on `f93565ba`) | `55cc6c6a…fb12b891` |

Build: `cc -O2 -Wall -Wextra tools/cuda_stride_sweep.c -ldl -lm`. Hardware commands: sections 2-3, the M10 section and the `PROVENANCE.md` files. Mapper difference: `git diff 109570c2 3ef8ff3f --stat` (one file) and `git show 44b9f43b`. Analysis (offline; matplotlib 3.10.1):

```
cd reports/gm107-translation-groups
sha256sum -c SHA256SUMS
python3 -I classify.py ../gm107-750ti-stride-sweep > classify-output.txt
python3 -I figure.py
(cd m2000m-ruckc && python3 -I figure_prospective.py)
(cd m2000m-ruckc-clustered && python3 -I figure_clustered.py)
(cd m10-safry76-reach-4g && python3 -I figure_reach_4g.py)
python3 -I l2-subline/l2_subline.py
sha256sum -c SHA256SUMS
```

With the same matplotlib version every output reproduces byte for byte (the scripts fix SVG ids and omit the SVG date). Input CSVs (#1351): `sweep-bp-minus.csv` `1b616fe8…7e1eb7a0`, `sweep-bp-plus.csv` `627b5ad4…6c7a7509`, `sweep-stock-580.178.04.csv` `de5b3784…7b403526`; their data rows equal the sealed run CSVs of the two boots (one summary title line differs). The M2000M CSVs are as ruckc posted them, checksums matching his. The M10 CSV is SAFry76's raw gist file, checksum matching his.

## Credits

ruckc ran both prospective tests on his Quadro M2000M (independent tester). The BP+ runs use the 128 KiB big-page mapper written by SAFry76 (`44b9f43b`). The Tesla M10 4 GiB row was measured by SAFry76.
