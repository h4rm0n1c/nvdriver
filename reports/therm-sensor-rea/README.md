# GPU die temperature sensor per chip: what 580.178.04 reads

Date: 2026-12-13. Evidence classes: `[D]` static REA of `nv-kernel.o_binary` 580.178.04 (SHA-256
`5269a23ffba19a17fe16f076463e7ad4151254659441d1711bee6c6221ff6f4b`, Ghidra read-only), `[E]` the original
instructions under Unicorn, `[O]` archived captures. No hardware was used for this change.

## Call path `[D]`

- The temperature path calls `_nv059099rm(gpu, therm, 1, 0, out)`; it calls the thermal HAL slot `+0x1b0`
  with sensor index 0 and retries while the slot returns `0x40` (record in the private temperature study;
  the slot and the sensor index are what this change depends on).
- The thermal HAL constructor `_nv006048rm` (`0x06e14de0`) fills `+0x1b0` from the chip index, the u16 at
  `+0x10` of the chip descriptor (`index >> 5` group, `index & 0x1f` bit). It calls nothing.
- The functions it stores there:

| Function | Address | Register | Rule |
|---|---|---|---|
| `_nv059301rm` | `0x06bf8d60` | `0x200f8` (read first) | sensor != 0: `0x56`; `(raw >> 29) & 3 == 0`: `0x40`; else `out = ((int32)(raw << 15) >> 18) << 3` |
| `_nv059302rm` | `0x06bf96c0` | `0x20460 + 4 * sensor` | sensor >= count (slot `+0x260`): `0x1f`, no read; then as above |
| `_nv059303rm` | `0x06bfaf60` | `0x20460 + 4 * sensor` | as `_nv059302rm` (only the log condition differs) |
| `_nv059300rm` | | `0x20460 + 4 * sensor` | other validity rule; GSP-RM chips; not modelled |
| `_nv059299rm` | `0x06e14a50` | none | returns `0x56` |

The output is 1/256 °C (bits 16:3 of the word, signed, in 1/32 °C).

## Emulation `[E]`

`tools/generate_therm_sensor_oracle.py` (`--check` in `make check-maintainer`) runs `_nv006048rm` for
chip indices 0..=127 and the three readers for sensors 0 and 1 over 16 raw words. It writes
`src/nvidia/src/gpu/therm_sensor_vectors.rs`. Result, as masks per 32-index group:

| Function at `+0x1b0` | group 0 | group 1 | groups 2, 3 |
|---|---|---|---|
| `_nv059301rm` | `0x1f000000` (0x18..=0x1c: GM107, GM108, GM200, GM204, GM206) | 0 | 0 |
| `_nv059302rm` | `0xe0000000` (0x1d..=0x1f: GP100, GP102, GP104) | `0x7` (0x20..=0x22: GP106, GP107, GP108) | 0 |
| `_nv059303rm` | 0 | `0x7e8` (0x23 = GV100, ...) | 0 |
| `_nv059300rm` | 0 | `0x19f8f800` | 0 |
| `_nv059299rm` | everything else | | |

Chip indices are those of `legacy_hal_data.rs` (GM107 `0x18` .. GP108 `0x22`).

## Observation `[O]`

- GTX 750 Ti (GM107), `clock-re/stock-clock.HCQg1REx` (mmiotrace, stock 580.178.04): 158 reads of `0x200f8`,
  none of `0x20400` or `0x20460`; words `0x20001bf0` (27.94 °C) to `0x20001f08` (31.03 °C), all with
  bits 30:29 = 1.
- Same board, `clock-re/nvdriver-clock.fA1HrfDQ` and `.Kkrapyyc` (nvidia_rs): `0x20400` only, read as
  whole degrees (`0x1d`/`0x1e`).
- GTX 850M (GM107), master test `control_temperature_ignores_pri_errors_gtx_850m`: three stock samples
  where nvidia-smi equals the `0x200f8` value rounded down, and `0x20460` reads `0xbadf5040`.

## What nvidia_rs does after this change

- `thermal_power::DieSensor::for_chip_index` is the table above for the three modelled readers.
  `DieSensor::for_pmc_boot0` applies it to the chips in the Maxwell/Pascal profiles.
- `die_temperature_celsius` reads the one register of the chip's sensor, decodes it as stock does and
  rounds down to whole degrees (1..=125, else no reading). A PRI-error or all-ones word is no reading;
  stock has no such test because it reads only a register the chip has.
- Chips outside the profiles (GV100, Tegra, GSP-RM chips) keep `0x20400`. GV100 maps to `_nv059303rm`
  (`0x20460`) in stock, and nvidia_rs's GV100 control tick already reads `0x20460` first; moving the
  GV100 telemetry is left for a change that can be checked on a V100.
- Users: `update_live_telemetry` (legacy runtime telemetry, hwmon `temp1_input`, the thermal controls)
  and the attach snapshot (`node::ATTACH_REGISTERS` gains `0x200f8` and `0x20460`).

## Not established

- How NVML turns the 1/256 °C value into whole degrees (round down is suggested by the 850M samples only).
- A paired stock/nvidia_rs reading on the same board and moment (none in the archive).
- Whether `0x200f8` is valid on a card that stock has never initialised.
