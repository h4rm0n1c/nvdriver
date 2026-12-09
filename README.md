# GM107 GPC PLL entry states: stock-transition oracle (research reference)

Replays the 580.178.04 GM107 graphics PLL transition caller `_nv020801rm` from several entry states. The question: which initial register values the stock transition accepts, and how it uses them. Context: nvdriver #798 (`gm107_p0_boost`) and the follow-up research commit `aa6a22a1` (offline-qualified, not hardware-validated).

## Contents
- `opencode-20261206-095548/check-stock-clock-entry-states.py`: the oracle.
  - It executes instructions from **your own** copy of `nv-kernel.o_binary` (580.178.04) under Unicorn, with `tools/rmapi_binary_emulator.py` from nvdriver master.
  - It reads **your own** board ROM (`NV_GM107_VBIOS`). The captured EVGA GTX 750 Ti (`10de:1380`, `3842:3751`) ROM has SHA-256 `6c9672475620452426d2bc538cc5a05cec39eb0e52b5e28bc0a7dd87d9ee1733`.
  - No NVIDIA code, firmware or ROM content is included.
- `opencode-20261206-095548/stock-first-pll-point-entry-states.json`: output. The `offline_outer_trials` entries are guest, native, native_latched_21408, native_latched_n_only, native_scale_only and native_reentry_12408.
- `opencode-20261206-095548/stock-first-pll-point.json`: the earlier #798 oracle output, for comparison.
- Inputs, all register observations of that board under the stock driver:
  - `vfio-clock/*/clock-tree-events.tsv`: filtered clock-register accesses from two QEMU VFIO captures;
  - `vfio-clock/trace.bKGTmqPy/qemu-excerpt.tsv`: the seven other BAR0 accesses the oracle checks. They include one calibration fuse read at `0x212ac` that is specific to this die;
  - `vfio-clock/trace.vhHItWxU/gdb.log`: clock request arguments from a breakpoint capture, with kernel addresses redacted;
  - `native-clock/nvdriver.pjHCMLLt/bar0-snapshot.csv`: a read-only native snapshot.

  The full QEMU traces are not distributed: they contain the board ROM and firmware uploads.

## Run
From this directory, with Python, unicorn and pyelftools:

    NV_GM107_VBIOS=/path/to/your/rom \
    NV_KERNEL_O_BINARY=/path/to/nv-kernel.o_binary \
    PYTHONPATH=/path/to/nvdriver/tools \
    python opencode-20261206-095548/check-stock-clock-entry-states.py

With the captured board's ROM and master 31338120's emulator, this regenerates `stock-first-pll-point-entry-states.json` byte for byte.

## Limitations
- One board.
- The stock caller runs with a synthesized request and policy record (as in the #798 oracle).
- These are offline results; the correction they motivate has not been run on hardware.

SHA256SUMS lists every file.
