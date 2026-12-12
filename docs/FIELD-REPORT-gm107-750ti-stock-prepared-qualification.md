# Field report: GeForce GTX 750 Ti (GM107), what a stock-prepared qualification does and does not show

Status: **analysis of archived captures, 2026-12-12.** No new hardware run. Four mmiotrace captures of BAR0 from
6 December 2026 on one EVGA GTX 750 Ti (`10de:1380`, `3842:3751`, VBIOS `82.07.32.00.50`) in a Thunderbolt enclosure.

- **Result:** every nvdriver measurement that we have published for this card ran after stock 580.178.04 had
  initialised the card earlier in the same boot. In these captures stock wrote 2,015 different BAR0 registers.
  Its shutdown wrote 138 of them again. The nvdriver build that ran next read 29 of the 2,015 before it wrote
  them. So for about 98 % of the registers that stock wrote, the captures do not show the value the card held
  when nvdriver ran.
- **Meaning:** a pass on a stock-prepared card is a pass of "stock initialisation plus nvdriver". It is not a
  pass of nvdriver on a card that only the system firmware or nobody has started.
- **Demonstrated and not demonstrated:** it is demonstrated that nvdriver used one piece of configuration that
  stock established (the big-page geometry, observation 7). It is **not** demonstrated that stock preparation
  is necessary. These captures have no nvdriver run without it, so they cannot show what would fail, or that
  anything would.
- **Not a result:** this report does not say that a register which nvdriver did not write is a missing
  function. The count is a description of two captures, and 55 % of the difference is the ROM init script.

[![Distinct BAR0 registers written per block by stock 580.178.04 and by one nvidia_rs build that ran later in the same boot, GTX 750 Ti](assets/gm107-750ti-stock-prepared-block-writes.png)](assets/gm107-750ti-stock-prepared-block-writes.svg)

*Distinct register offsets written at least once, per BAR0 block. Blue: stock (captures S1 and S2). Orange: one
nvidia_rs build, **its two runs added together** (N1, which stalled, and N2), on a card that stock had started
and shut down in the same boot. A bar of 0 means "not written in these captures". The memory windows (instance
memory, ROM shadow) are left out.*

Two nvdriver counts appear in this report and they are not the same thing:

| Count | Registers written | Blocks | What it is |
|---|---:|---:|---|
| N2 alone | 832 | 11 | the one nvdriver run that completed its workload |
| N1 and N2 together | 860 | 12 | the figure's orange bars; N1 stalled, and its extra 28 registers include all 25 of the twelfth block (PBDMA) |

The comparison with stock (1,198 registers written by stock and not by nvdriver) uses the combined count, so
it is the smaller of the two possible differences.

## Capture scope. Read this first.

| Id | Driver | Boot | Result | Card before the capture | Contents |
|---|---|---|---|---|---|
| S1 | stock 580.178.04 | `6b69f307` | **failed start**: Xid 79 about 1.8 s into initialisation; no workload | this boot had run nvdriver before | probe and the start of initialisation |
| S2 | stock 580.178.04 | `dd0dc202` | complete; 5 samples at 1028 to 1126 MHz | new boot after an enclosure power cycle | probe, initialisation, idle, CUDA probe, idle, shutdown at last close |
| N1 | nvidia_rs | `dd0dc202` | stalled; no sample | S2 had initialised and shut down the card 75 s before | load, start at first open, stall, a poll loop |
| N2 | nvidia_rs | `dd0dc202` | 5 samples at 404.8 MHz; the process exit status was 1 | S2 and then N1 | load, start at first open, workload, 3.7 s idle |

- The workload is the same small CUDA compute probe in all four. No capture lost events.
- **The nvdriver commit is not known.** N1 and N2 use one module, SHA-256 `591c90d6…b098c`, built on 6 December.
  The capture files record the hash and not the commit. Current master was not traced, and master has device
  initialisation code that this build did not run.
- S1 is not a second stock sample. It is a start that failed. 5,337 of its 5,341 register writes occur in S2 in
  the same order with the same value, so it only confirms the first part of S2.
- N1 and N2 are not two samples. They are two runs of one build with the same start sequence.
- mmiotrace records CPU accesses through kernel mappings. It does not record what the PMU or FECS processors
  write, and it does not record accesses through user mappings.
- The nvdriver shutdown and the stock module unload are in no capture.
- Phase limits that come from runner markers are exact. The end of stock initialisation and the start of stock
  shutdown come from gaps in the access timeline and are estimates.
- SHA-256 of each `mmiotrace.txt`: S1 `9c612dbc…49a295`, S2 `6dd55967…f56fbb`, N1 `413cafdc…e7170c`,
  N2 `ed450e65…cc97d`. The captures are not in the repository.

## Observations

All counts leave out the two memory windows.

| | reads | writes | registers read | registers written | written in init / run / shutdown |
|---|---:|---:|---:|---:|---|
| S1 (failed start) | 24,371 | 5,341 | 337 | 722 | 722 / – / – |
| S2 | 92,174 | 43,311 | 1,075 | 2,015 | 1,979 / 67 / 138 |
| N1 (stalled) | 326,412 | 23,164 | 214 | 860 | 832 / 37 / not captured |
| N2 | 14,914 | 21,298 | 184 | 832 | 831 / 31 / not captured |

A register that is written in two phases counts in both phase columns.

1. **Stock wrote 2,015 registers in 44 blocks. The nvdriver build wrote 860 in 12** (832 in 11 in the completed
   run N2; the twelfth block appears only in the stalled run N1).
2. **1,198 registers were written by stock and not by the nvdriver build.** 1,078 of them were written by stock
   during initialisation only.
3. **665 of the 1,198 are targets of the init scripts in the card's ROM**, as the public envytools `nvbios`
   tool decodes them: 268 of 281 in the memory controller, 125 of 130 in the `0x10e000` block, 44 of 54 in the
   clock block, 55 of 82 in the thermal block, all 14 in the fuse block. The match is by register address. The
   order and the values were not aligned with the script.
4. The other 533 are mostly in the graphics engine (130), display (72), the PMU processor (44), the thermal
   block (27), the PCI configuration mirror (26) and GPIO (24).
5. **Stock's shutdown wrote 138 registers and changed the value of 100.** The other 1,877 registers were last
   written during initialisation or the run. The captures show no reset of them. They also cannot show one:
   a reset is not a CPU write.
6. **The nvdriver build read 29 of the 2,015 before it wrote them** (N1: 29, N2: 25). 11 (N1) and 7 (N2) of
   these read back the value stock wrote last. The others are status and control registers where a read does
   not return the written value. The engine-enable register is one that read back: N1's kernel log reports
   `0xf011312c`, the last value stock wrote to it.
7. **One inherited value is a known functional dependency.** The MMU control register `0x100c80` read
   `0x00208001` before stock's first write. Stock wrote `0x00208000` once. The nvdriver build read `0x00208000`
   and did not write it. Bit 0 of this register selects the big-page geometry (0: 128 KiB big pages and 128 MiB
   per directory entry; 1: 64 KiB and 64 MiB). The nvdriver base of the stride-sweep runs reads the bit and builds
   its page tables to match; it has no write to this register. So the geometry
   of the nvdriver runs was the one stock left. Stock made that write in both stock captures, as a read and a
   write of the same register, about 0.2 s before its first BAR page-directory bind. This is the only register
   for which this report shows that nvdriver consumed a stock-set value; it is one of the 29 that were read
   back. It shows use, not need: nvdriver also has page-table code for the other geometry, and no capture
   here ran it.
8. During the idle and workload phases stock wrote few registers: 16 in the clock block, 5 in the PMU, 3 in
   PMC, 2 in the thermal block and a small number of others.
9. Read counts are mostly polling. In S2, 39 % of all BAR0 reads are two timer registers. In N1, 86 % are one
   FIFO register in a loop at the end of the stalled run.
10. Stock wrote instance memory through BAR3 (588 thousand writes). The nvdriver build used the BAR0 window
   (604 thousand writes). A BAR0-only count makes these look different in size. They are two paths.

## What this means for our published GTX 750 Ti results

The boot order of each published run was checked in its run log.

| Published result | Order in the boot | Stated in the report |
|---|---|---|
| Big pages, four points (#1284) | stock preparation, stock unload, nvdriver | yes (method, step 2) |
| Stride sweep, BP− arm (#1351) | **stock ran the complete sweep**, stock unload, nvdriver | yes (method) |
| Stride sweep, BP+ arm (#1351) | stock preparation only, stock unload, nvdriver | yes (method) |
| README hardware table, GTX 750 Ti row | stock preparation, then first nvdriver load | yes |

- The results stand as reported: each report states that stock prepared the card.
- The two arms of the stride sweep did not have the same stock history. Before BP− stock ran the full sweep at
  its own clocks; before BP+ it ran only the short preparation. We have no observation that this changed the
  result: outside the slow region, from a 32 MiB span up, the two arms agree within 4.5 %. We also have no
  capture that excludes it. The arms are "one commit apart", not "identical except for one commit".
- Both arms of the stride sweep ran the 128 KiB geometry (observation 7; the sweep log shows the big page tables
  under 128 MiB directory entries). No GTX 750 Ti result here is from the 64 KiB geometry.
- The SM clock that nvdriver measured after stock (404.5 to 404.8 MHz) is a measurement on a stock-prepared
  card. These captures do not show what set it.
- No GTX 750 Ti number in the repository is from a card that stock did not start first.

## What cannot be concluded

- That any of the 1,198 registers is necessary for compute, or that it is not.
- That the card keeps stock's values until nvdriver runs, or that it loses them. Only 29 registers were observed.
- What this nvdriver build does on a card that stock did not start. What current master does in either case.
- Anything about board-dependent blocks (clocks, memory, display, fan) on another board.
- Anything about PMU or FECS firmware writes.

## Smallest next qualification step (not done here)

A capture of current master on a card that stock has not started in that boot, with the commit recorded in the
capture, and with a read-back of a fixed register list before the first nvdriver write. That would replace
"not observed" with a value for the registers that matter most (clock, memory controller, thermal, clock gating).
It needs a hardware session and is not part of this report.

## Data and method

- `reports/gm107-750ti-stock-prepared-qualification/blocks.csv`: per block, distinct registers written by
  each capture and phase (the data of the figure).
- `reports/gm107-750ti-stock-prepared-qualification/post_stock_state.csv`: one row for each of the 2,015
  registers stock wrote in S2: the first value read before stock's first write, the last value written before
  shutdown, the last value written, whether shutdown wrote it, and the first value each nvdriver run read before
  its own first write. A written value is not a read-back.
- Block names are from envytools rnndb and nouveau (Linux v6.18). A range with no name there is "unnamed". The
  bases of NVDEC, SEC and NVENC are from the card's own device-info table.
- Evidence classes: every count here is an observation of a capture. The ROM-script overlap uses a public
  decode of the ROM. Nothing here is a derivation from the 580 binaries and nothing here is a parity claim.
