# Quadro M2000M stock run (independent prospective test)

- **Run by:** ruckc, on his own hardware. He posted the CSV in #1381 (comment 7662328428, 2026-12-12 23:52 UTC) and permitted its inclusion here (comment 7662846671).
- **Board:** Quadro M2000M (GM107, `10de:13b0`), 4 GiB.
- **Software:** stock 580.196.07 only (`nvidia_rs_module=absent`), kernel 7.0.0-48.
- **Tool:** `tools/cuda_stride_sweep.c` at `f93565ba` (SHA-256 of that file at `f93565ba`, verified from the repository: `aa522e222fc46b848eb3710ea2689589589fdb83dc27a19fb8c9062cdeef4fc5`; the run comment abbreviates it as `aa522e22…eeff4fc5`, which differs in the tail and is a transcription slip. The hash of the file actually built on his machine was not independently observed.), built with the documented `cc` line.
- **Command:** `--bdf 0000:01:00.0 --no-legacy --min-span 64M --max-span 2G --min-stride 64K --max-stride 8M --label stock-reach`
- **Result:** `# complete=1`, exit 0, 10.6 s, no Xid. One 2 GiB allocation at VA `0x1301fe0000`. SM clock 1,065.6 MHz before the run and 1,133.5 MHz after, set by stock; ruckc wrote no clocks. `0x100c80` read `0x00208000` before and after the run.
- **File:** `reach-stock-m2000m.csv` is exactly the CSV block from that comment, SHA-256 `1fe48aead9aff12bae73397bab96840f74cbc06740aab1196653e3f9abda512b`.
- **Order of events:** the prediction this run tests was written before the run. It is in the draft at commit `5f11b359` and was posted in #1381 at 22:14 UTC (comment 7660940801).
