# Tesla M10 stock run, reach row at a 4 GiB tested allocation span (third board)

4 GiB is the span of the tested allocation, not the memory installed on the die (8 GiB).

- **Measured by SAFry76**, on his own hardware. He posted the run in #1381 (comment 7670160438, 2026-12-13 09:58:59 UTC) with the CSV in his gist `bc0364b45deb6eddaba7d08489d2f7a8`, and in the same comment permitted its inclusion here on a credit-only basis ("same credit-only basis" as his answer for this report in comment 7669820703: credit, not co-authorship).
- **Board:** Tesla M10, die 3 (GM107, `0000:08:00.0`), 8 GiB.
- **Software:** stock 580.178.04 only (`nvidia_rs_module=absent` in the CSV header), kernel `7.0.0-44-generic`. The stock run came first in that boot, before any `nvidia_rs` run.
- **Configured big-page size:** 128 KiB. `0x100c80` read `0x00208000` (bit 0 clear) after stock initialisation on dies 2 and 3 (SAFry76, 6 December; joint report in #1381). It was not read in this run. The PTE size of the allocation was not observed.
- **Tool:** `tools/cuda_stride_sweep.c` at `f93565ba` (#1424). SHA-256 of that file at `f93565ba`: `aa522e222fc46b848eb3710ea2689589589fdb83dc27a19fb8c9062cdeef4fc5`. His comment gives it abbreviated as `aa522e22…eeff4fc5`; the binary he built has SHA-256 `f384244d…` (as he gave it).
- **Command (flags as posted):** `--min-span 64M --max-span 4G --min-stride 64K --max-stride 8M`. The CSV header records `label=stock-reach-4g`, `pci=0000:08:00.0`, grid `64x128`, `reps=3`; it contains no legacy rows.
- **Result:** `# complete=1`, 15.2 s, 55 pairs x 3 repetitions. One 4 GiB allocation at VA `0x701fe0000` (1.875 MiB into an aligned 2 MiB group, as on the M2000M). SM clock 1,161.4 MHz before and 1,162.1 MHz after. He reports exit 0 and no Xid or DMAR errors for the session.
- **File:** `reach-stock-4g.csv` is the raw gist file, byte for byte, SHA-256 `20228de5933a3b1d3e97e3de65c60b680acc15b7811eb4eb09d1aa5ec8998b3b`, the same as he posted.
- **Order of events:**
  1. 2026-12-12 22:14:17 UTC, comment 7660940801 (draft at fork commit `5f11b359`): the command and the prediction, slow at 2 GiB with a stride of 2 MiB or less and at 4 GiB with a stride of 4 MiB or less (13 pairs), fast elsewhere.
  2. 2026-12-13 00:23:37 UTC, comment 7662761825: the group counts for the 4 GiB row (2,048 at a stride of 2 MiB or less, 1,024 at 4 MiB, 512 at 8 MiB).
  3. 2026-12-13 09:58:59 UTC, comment 7670160438: his run.
  4. 2026-12-13 11:13:43 UTC, comment 7671162619: our check of the CSV (checksum, 55/55).
- **Check:** `python3 -I figure_reach_4g.py` counts the aligned 2 MiB groups of each cell from the allocation VA and compares "1,024 groups or more" with the measured medians (slow cells are below 140 Mreads/s, fast cells above 1,130, so any cut between them gives the same result). It prints `agree=55/55` and writes `m10-reach-4g.png` and `.svg`.
