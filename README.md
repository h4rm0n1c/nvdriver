# GTX 750 Ti: bandwidth and compute at the #798 operating point (research reference)

Board: EVGA GTX 750 Ti (GM107, `10de:1380`, subsystem `3842:3751`), Thunderbolt enclosure, Debian 6.12, CUDA userspace 580.178.04.

## Benchmark source (`src/`)
- `gm107-perf.cu`: kernels (`clock_probe`, `fma_probe`, `fill_words`, `contiguous_read`, `sparse_read`). Compiled for sm_50; the cubin used has SHA-256 `cdc7d6c571d574d474909afc0308b2b413d91da40ae6aa25daf9d6e3af49a4d2`.
- `gm107-perf.cpp`: host program (CUDA driver API) with the new `contiguous` mode. That mode allocates device memory and runs only the checksum-verified contiguous reads (64 MiB and 1 GiB, 5 samples of 8 launches), skipping the sparse pass. `contiguous-mode.patch` is the change from the earlier version. The binary used has SHA-256 `fb1544f63a9da79217a659723020f8377a0e35cae0fe513bee6c746198471301`. Build:

      g++ -O2 -std=c++17 -I<cuda-include> gm107-perf.cpp -o gm107-perf -L<stubs> -lcuda

## 60 s operating-point A/B (`ab-60s/`)
- **Procedure:** one fresh boot, stock 580.178.04 preparation, then nvdriver.
  - **A1:** boot point.
  - **B:** #798's GM107 graphics point, held for a qualified 60 s window.
  - **A2:** after the deadline restore.
- **Memory clock:** unchanged (405 MHz) throughout.
- **`summary.json`:** every workload with its exit status and the trial state at start and end. Every B workload started and ended boosted (state 2), and A2 ran restored (state 4). It also holds the greedy llama.cpp text, the timing lines with model load separate, and the llama-bench rates.
- **Raw results:** `*-compute.csv` and `*-contiguous.csv`.

## Earlier working-set sweep (`sweep/`)
Explicit-context sparse sweep (262,144 loads per launch over N slots at 32 B, 4 KiB and 128 KiB spacing). Runs: stock default page-table placement, stock SYS placement, a stock repeat, and nvdriver (an earlier stack). Medians and the cliff analysis are discussed in nvdriver issue #245.
