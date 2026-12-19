# GV100 cold-devinit admission: scratch 0

This note records the stock instruction facts used to add one admission gate to
the GV100 cold-POST path. Stock is NVIDIA 580.178.04, `nv-kernel.o_binary`.
Evidence is static disassembly (`[D]`); the cited cold-card hardware reports
remain `[O]` and did not observe scratch 0.

## Derived facts

- `[D]` `_nv060180rm` entry `0x0642c5e0`, `+0x3d` (`0x0642c61d`) calls the
  OBJVBIOS method at `+0x238` with index 0. `_nv060173rm` entry
  `0x0642c7a0`, `+0x13` (`0x0642c7b3`) forms `0x1580 + index*4`, then tail
  jumps to `_nv053907rm`. Thus the normal non-cached read is BAR0 `0x1580`.
- `[D]` `_nv060180rm +0x45` (`0x0642c625`) ANDs the returned word with 1.
  The normal no-display result is scratch-0 bit 0.
- `[D]` `_nv000790rm` entry `0x06edd480`, `+0xe6b` (`0x06ede2eb`) calls
  `_nv060180rm`; `+0xe7a` (`0x06ede2fa`) writes `GPU+0x929 = 1` on a true
  result; `+0xf7c` (`0x06ede3fc`) skips cold devinit when that byte is nonzero.
  The `0x2240c` selector-2 call occurs later at `+0xfa8` (`0x06ede428`).
- `[D]` `_nv060180rm +0x1e` (`0x0642c5fe`) branches to its cached result when
  `OBJVBIOS+0x1728 != 0`, returning `GPU+0x929` at `+0xa0..+0xb0`.
- `[D]` Its display refinement checks `GPU+0x1f70` at `+0x28` and display
  fields `+0x190a` / `+0x1a70` at `+0x4e..+0x62`; it invokes the display
  method at `+0x72` with selector `0x81`, then, only when that and scratch bit
  0 are true, invokes display method `+0x518` at `+0x89`. This cached route
  and display refinement are not modelled by the PR's direct register gate.
- `[D]` `_nv000790rm` checks `0x2240c` only after the scratch-derived
  `GPU+0x929` gate. PR code now reads `0x1580`, then `0x2240c`, and admits the
  existing cold path only when scratch bit 0 is clear and the existing
  `decode_devinit_posted_word` says bit 1 is clear.
- `[D]` `_nv031121rm` selector 2 reads `0x2240c` at `+0x153` and returns bit 1
  at `+0x158/+0x15a`, without invalid-word filtering. The PR's existing
  read-error and all-ones/`0xbad` refusals remain stricter than stock. No
  supplied hardware report observed a `0xbad` value at `0x2240c`.
- `[D] Not modelled (A2)`: `_nv000283rm +0x59` (`0x063d9a59`) refuses when
  `OBJVBIOS+0x2de != 0`, returning `0x40`.
- `[D] Not modelled (A3)`: `_nv000283rm +0x167..+0x194` branches on
  `OBJVBIOS+0x2c6`, `+0x2b9`, `+0x2cd`, and `+0x1654` to choose PMU or
  alternate paths. `_nv000286rm` (`0x0641a970`) requires nonzero pointers at
  `OBJVBIOS+0x1670` and `+0x1678` at `+0x4d` (`0x0641a9bd`) and `+0x60`
  (`0x0641a9d0`); if either is null, control exits without launching.
- `[D] Not modelled (A4)`: `_nv000790rm +0xf8a` (`0x06ede40a`) requires
  `GPU+0xe00 == 0`; `+0xfc8` (`0x06ede448`) requires the resolved GPU object's
  `+0xe01 == 0`; `_nv000283rm +0x44` (`0x063d9a44`) requires `GPU+0x921 == 0`.
- `[D] Not modelled (A5)`: `_nv000283rm +0x93` (`0x063d9a93`) calls
  `OBJVBIOS+0x268` and skips when it returns zero.
- `[D] Not modelled (A6)`: `_nv000283rm +0xff` (`0x063d9afb`) returns success
  without launching on the resume fast path when the `+0x1ee`, `GPU+0x998`,
  `GPU+0x69e4 == 4`, and `GPU+0x378` conditions pass.
- `[D] Not modelled (alternate caller)`: `_nv030186rm +0xb7`
  (`0x06774a97`) calls `_nv000283rm` after only the selector-2
  `0x2240c`-bit test, bypassing `_nv000790rm`'s `GPU+0x929`/`GPU+0xe00` /
  OBJVBIOS-null / `+0xe01` gates. The PR has no corresponding production
  caller in this path.
- `[D]` `_nv052403rm` entry `0x06b8c520` reads scratch 1 and ORs `0x200` at
  `+0x1b..+0x35`, then writes it at `+0x3a..+0x41` without an all-ones guard.
  The PR's unconditional `0x1584 |= 0x200` behavior is unchanged.

## Scope and limits

This correction covers only row A1 from the comparison: with `0x2240c` bit 1
clear and BAR0 `0x1580` bit 0 set, the PR now refuses the cold launch. A2-A6
remain unimplemented because the PR has no readers for their OBJVBIOS/GPU
fields; they need separate stock/harness evidence before code changes. Classes
B and C are unchanged. The new read fails closed on provider error because
the PR's register API has an error channel while stock's helper result does
not expose one. A successful all-ones scratch read also fails closed because
bit 0 is set. No hardware report has observed `0x1580` on a cold card.
