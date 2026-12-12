# RM control 0x2080a034 and the VBIOS PERF TEST SPEC table

Date: 2026-12-13. Issue #1382.

Evidence types are kept apart:
- `[D]` static REA of 580.178.04 (`nv-kernel.o_binary`, SHA-256 `5269a23f…`).
- `[E]` stock instructions run under Unicorn.
- `[O]` stock observed on hardware.

## Stock path `[D]`

- `_nv037435rm` stores BIT 'P' version 2 data dword 17 at OBJVBIOS `+0x418`. `_nv060070rm` returns it, applying the expansion-ROM adjustment.
- Perf init `_nv050986rm` calls `_nv050473rm` -> `_nv000248rm(gpu, perf + 0x88198)` and ignores the status (`0x86247f`).
- `_nv000248rm` unpacks `2b` at the pointer. It does not check byte 0 (the version). Byte 1 is the header size:
  - 13: the format is `3b1w1d4b`;
  - 14 or more: the format is `3b1w1d5b`;
  - less than 13: it returns `0xffff` and writes nothing.

  It stores `byte2 << 8`, the word at 3, the dword at 5, bytes 9-12 and `byte13 << 8` (`shl $0x8` at `0x283549` and `0x283576`).
- `_nv058407rm`, the only reader of the record, copies it to reply bytes 0-5 and 8-19. Bytes 6-7 are not written.

## Stock instructions on synthetic tables `[E]`

`perf_test_spec_oracle.py` uses the Unicorn harness of `tools/check_gpu_graphics_load_binary.py`. Params are pre-filled with `aa` and the perf object with `cc`.

| Table | Reader status | Reply |
|---|---|---|
| size 14 | 0 | `00 45 00 00 00 00 aa aa 3f 42 0f 00 02 82 00 1e 00 47 00 00` |
| size 13 | 0 | the same, with `00` in place of `47` |
| version byte `0x20`, or size `0x40` | 0 | the same as size 14 |
| all zero after the header | 0 | zero fields |
| size 12 | `0xffff` | record not written (`cc`) |
| table past the end of the image | `0x37` | record not written (`cc`) |
| pointer 0 | 0 | the image header decoded as a table (`00 08 00 ...`) |

## Hardware qualification `[O]`, by SAFry76 (#1382, comment 7650840270)

The control was issued under stock 580.178.04 on kernel 7.0.0-44 from a userspace RM client, with params pre-filled with `00` and then with `a5`:
- **Quadro K1200** (`10de:13bc`, VBIOS 82.07.A2.00.04): `00 4c 00 00 00 00 a5 a5 3f 42 0f 00 01 82 00 1e 00 51 00 00`.
- **Tesla M10**, each of the four dies (82.07.BC.00.01-04): zero fields with `a5 a5` at bytes 6-7. Its table is a 14-byte header with zeros after it.

The status was 0 on all five. The oracle above gives the same 20 bytes on both ROMs, apart from its own fill.

## Implementation and its differences from stock

- `nvml_ctrl::read_prom_perf_test_spec` reads the table once at activation from the PROM. It follows stock's form selection and also ignores the version byte. The record goes into the GPU facts.
- `perf_get_info_a034` keeps its length check and status. It fills bytes 0-5 and 8-19 from the record and leaves bytes 6-7 as they are.
- Without a record, the fields are zero, which is the earlier reply. That covers:
  - no version 2 'P' token reaching dword 17;
  - pointer 0;
  - a header size below 13;
  - a table past the PROM window;
  - no GPU facts;
  - the ACPI `_ROM` fallback path.
- **Deliberate difference:** for pointer 0, stock decodes the image header at offset 0 as a table. That read is accidental, and the implementation does not reproduce it.
- **Unknown:** for the unwritten-record cases, stock replies with whatever the perf object held. This record does not derive whether that object is zero-filled.
