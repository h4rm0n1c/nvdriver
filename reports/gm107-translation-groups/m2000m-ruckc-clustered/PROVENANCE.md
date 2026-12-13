# Quadro M2000M clustered-address run (independent prospective test)

- **Run by:** ruckc, on his own hardware, as the independent hardware tester (credit as he asked; not co-author).
- **Source:** #1381 comment 7664184591 (https://github.com/nvdriver/nvdriver/issues/1381#issuecomment-7664184591), 2026-12-13 02:11 UTC (10:11 AWST). Copied verbatim to `source-comment-7664184591.md`.
- **Board:** Quadro M2000M (GM107, 4 GiB).
- **Software:** stock 580.196.07 only (`nvidia_rs_module=absent`), kernel 7.0.0-48.
- **Tool:** fork commit `6d8676b089638d951f79197a4c3cae04f0226f5e` (`tools/cuda_stride_sweep.c` SHA-256 `55cc6c6a…dfb12b891`, as reported), built with the documented `cc` line.
- **Command:** `--address-pattern P1,P2,P3,P4,P5,P1 --pattern-span 2G --pattern-group 2M --reps 5 --max-seconds 300` (label `stock-580.196.07-m2000m`).
- **Completion:** `# complete=1`, exit 0, 4.3 s, Xid 0, 30 `address_pattern` rows, all checksums passed.
- **Allocation:** VA `0x1301fe0000` (1.875 MiB into a 2 MiB group; first group `0x1302000000`). Table allocation 8 KiB at `0x1301ee8000`.
- **SM clock:** 1,104.4 MHz before the run, 1,130.2 MHz after (stock's own clocking).
- **File:** `pattern-stock-m2000m.csv` is the CSV block from that comment, SHA-256 `47df4f4c154aaa484bf8dc58a2476e874b38426abb220f7f1a80f0c56a76117b`. It matches the checksum ruckc reported.
- **Order of events:** the predictions were written before the run, in the request (#1381 7664061638, 02:01 UTC). The request draft was written before any run of this mode on any GPU.
