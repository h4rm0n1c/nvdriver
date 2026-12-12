# Field report: one sparse-read map on two GM107 boards (Tesla M10 and GTX 750 Ti)

**Authors: SAFry76 (Tesla M10 measurements, big-page implementation) and h4rm0n1c (GTX 750 Ti measurements, analysis).** SAFry76 reviewed the description and the numbers before publication (#1337).

**118 of 139 span and stride pairs agree within 1 % between a Tesla M10 and a GTX 750 Ti**, both under `nvidia_rs`
with 128 KiB big pages, at the same measured SM clock. The two boards also have the same performance boundaries, in
the same cells.

![Tesla M10 relative to GTX 750 Ti, per span and stride pair, under nvidia_rs with big pages](assets/gm107-m10-vs-750ti-stride-sweep-difference.png)

This report compares two data sets made with the same tool, `tools/cuda_stride_sweep.c` (#1350):

| Board | Measured by | Configurations | Tool revision |
|---|---|---|---|
| Tesla M10, die 3 (`10de:13bd`), Linux 7.0.0-44 | **SAFry76** ([#1337](https://github.com/nvdriver/nvdriver/issues/1337#issuecomment-7637119880), [raw files](https://gist.github.com/SAFry76/088103bde20680bfa82bf2b88e27c465)) | stock 580.178.04; `nvidia_rs` from `5540d3c3` | `4d8ef9ff` |
| EVGA GTX 750 Ti (`10de:1380`), Linux 6.12 | h4rm0n1c ([stride-sweep report](FIELD-REPORT-gm107-750ti-stride-sweep.md)) | stock 580.178.04; `nvidia_rs` `5540d3c3` with big pages; the same with the big-page commit `44b9f43b` reverted | `fdf2f99a` |

- All M10 measurements in this report are SAFry76's. The author of this report did not run anything on an M10.
- The two tool revisions run the same default workload: the same kernels, access order, launch geometry and timing.
- Each configuration is one run. Every repetition in every run passed its checksum.
- The 128 KiB big-page implementation is SAFry76's.
- The two M10 CSV files are included with SAFry76's permission (see Data and method).

## Big-page geometry and stock preparation

Both boards were prepared by stock 580.178.04 earlier in the same boot, then `nvidia_rs` was loaded. Neither run
starts from a card that stock had not initialised, and nothing here says anything about cold start.

- **GTX 750 Ti.** The sweep with big pages linked its big page tables under directory entries `0xa0` to `0xa8` for
  the allocation at `0x501ce0000`, which is the 128 KiB geometry (128 MiB per directory entry). In separate
  captures of the same card, `0x100c80` read `0x00208001` before stock's first write and `0x00208000` after it
  (#1370).
- **Tesla M10.** After stock's initialisation, `0x100c80` read `0x00208000` on dies 2 and 3 (SAFry76, 6 December).
  The sweep's logs do not record the bit, so the 128 KiB geometry **during the M10 sweep is an inference** from the
  same preparation, not an observation.
- **No stock-free comparison exists.** On a 7 December M10 cold boot with stock kept off, the dies were un-POSTed
  (`0x100c80` read `0xbadf1201`) and `nvidia_rs` stopped at `cuCtxCreate` 999, because it needs devinit (#693). A
  sweep cannot run in such a boot.

## What this report does not show

- **The collapse without big pages was measured on the 750 Ti only.** The M10 was not run with the big-page commit
  reverted. The M10 data shows the map with big pages; it does not reproduce the 64× to 232× contrast.
- **It is not a comparison with stock at equal clocks.** Stock's SM clock moved during its run on both boards.
- No mechanism was tested for any difference reported here.

## How the rates are scaled

Where a rate is given in "aggregate reads per SM-clock tick", it is the throughput of the whole GPU in million
reads/s, divided by the SM clock in MHz that the tool measured in the same run. It is an aggregate over all the
multiprocessors and all 8,192 threads of a launch. It is not the rate of one multiprocessor, and it is not divided by
the number of multiprocessors. The CUDA `CLOCK_RATE` attribute is not used: on this `nvidia_rs` base it is a default
(1215000 kHz on both boards), not a measurement.

| | Tesla M10 | GTX 750 Ti |
|---|---|---|
| Measured SM clock, `nvidia_rs`, before → after | 404.68 → 404.81 MHz | 404.47 → 404.62 MHz |
| Measured SM clock, stock, before → after | 999.5 → 1162.3 MHz | 1028.7 → 1151.1 MHz |
| Largest spread of three repetitions, `nvidia_rs` / stock | 0.85 % / 6.3 % | 1.03 % / 26.5 % |

## Result 1: with big pages, the two boards give the same map

Tesla M10 divided by GTX 750 Ti, per pair, `nvidia_rs` with big pages. The clocks differ by 0.05 %; the ratios are
not scaled.

| | Pairs, of 139 |
|---|---|
| within 1 % | **118** |
| within 2 % | 128 |
| within 5 % | 133 |
| within 10 % | 135 |
| median | +0.40 % (M10 higher) |
| range | −1.1 % to +29.9 % |

**The same boundaries.**
- The lower plateau is the same 36 pairs on both boards: exactly the pairs with 32,768 or more distinct addresses
  (outlined in the figure). In those pairs each board does about 0.69 to 0.70 aggregate reads per SM-clock tick at large spans.
- The upper plateau, 31 pairs with fewer addresses over large spans, is 0.998 aggregate reads per SM-clock tick on both boards.
  The M10 is +0.05 % to +0.15 % there; the clock ratio alone is +0.05 %.
- The 55 pairs that collapse to 1.7 to 4.4 million reads/s without big pages on the 750 Ti read at 280 to 412 on
  the M10 and at 279 to 412 on the 750 Ti with big pages. No pair on the M10 is below 280.

| Regime (from the 750 Ti map) | Pairs | Aggregate reads per SM-clock tick, 750 Ti / M10 | M10 relative to 750 Ti |
|---|---|---|---|
| Plateau | 31 | 0.998 / 0.998 | +0.05 % to +0.15 % |
| Many addresses (32,768 or more) | 35 | 0.693 / 0.698 | +0.4 % to +10.9 % |
| Small and fast (more than 1.5 aggregate reads per tick) | 34 | 4.83 / 4.86 | median +0.65 %; one pair +29.9 % |
| Transitions | 39 | | 37 of 39 within 1 % |

**The small, fast pairs are 0.65 % faster on the M10.** A likely reason is the host, not the GPU: the fixed cost of
one launch is lower on the M10 host. The point with 512 reads per launch gives 7.8 µs per launch there and 12.9 µs on
the 750 Ti host. If that fixed cost is subtracted from each launch on both boards, the median ratio in these pairs
becomes 0.998. This is a model that fits the numbers. It was not tested by changing the host.

## Result 2: where the two boards differ

1. **The dense end of the many-address regime.** With 32,768 or more addresses in a small span, the M10 is faster,
   and the difference falls as the span grows:

   | Span | 8 MiB | 16 MiB | 32 MiB | 64 MiB | 128 MiB | 256 MiB and more |
   |---|---|---|---|---|---|---|
   | M10 relative to 750 Ti | +14.6 % | +10.2 to +10.9 % | +3.8 to +5.5 % | +0.5 to +3.3 % | +0.4 to +2.2 % | +0.4 to +0.9 % |

   The spread of the three repetitions in these pairs is under 1 % on both boards. It is one run on each board.
2. **One pair: 2 MiB at 32 KiB stride (64 addresses).** 1,822 million reads/s on the M10 and 1,403 on the 750 Ti
   (+29.9 %). Both boards dip at this pair relative to its neighbours (about 1,950 to 1,970); the dip is deeper on
   the 750 Ti.
3. The cause of neither is known.

## Result 3: stock, and the limits of scaling by clock

The tool reads the SM clock twice: before the run and after it. Under stock the two readings differ on both boards.
The clock at the time of a given pair is not known. The two readings are not a minimum and a maximum for the run: the
clock may have been outside them at times. So each stock rate below is given at both readings, as two conditional
values: "if the clock was the first reading" and "if the clock was the second reading".

![Aggregate reads per SM-clock tick in the two flat regimes, four configurations; stock shown at both clock readings](assets/gm107-m10-vs-750ti-reads-per-cycle.png)

| Regime | 750 Ti stock, at the reading after / before | M10 stock, at the reading after / before | `nvidia_rs`, 750 Ti / M10 |
|---|---|---|---|
| Plateau, aggregate reads per SM-clock tick | 0.99 / 1.11 | 1.00 / 1.16 | 0.998 / 0.998 |
| Many addresses, aggregate reads per SM-clock tick | 0.72 / 0.80 | 0.63 / 0.73 | 0.693 / 0.698 |

- **Plateau.** If stock ran these pairs at the clock of its second reading, all four configurations do about one
  aggregate read per SM-clock tick (0.994 to 0.998). The data is consistent with that. It does not show it, because
  the clock at the time of these pairs was not measured.
- **Raw `nvidia_rs` / stock** is 0.32 to 0.46 on the M10 (median 0.351) and 0.27 to 0.48 on the 750 Ti (median
  0.353). The ratio of the measured clocks, with stock at its second reading, is 0.348 and 0.351.
- **One observation needs no scaling.** In the 36 pairs with 32,768 or more addresses, M10 stock is 0.881 to 0.888
  of 750 Ti stock. In the plateau it is 1.013 of it. Under `nvidia_rs` the two boards are equal in both regimes. So
  stock's rate with many addresses, relative to its own plateau, is about 13 % lower on the M10 than on the 750 Ti.
  These are two stock runs at clocks that moved. This is an observation, not a controlled result.
- SAFry76's earlier figure of 62 % against stock for 128 KiB-stride reads (#1337) was measured at raised clocks.
  These runs are at boot clocks and do not test it.

## What follows from it

- The sparse-read map with big pages is not a property of one card, host, kernel or operator. A second GM107 board,
  on another host and kernel, measured by another person, gives the same regimes in the same cells, and the same
  rates within 1 % in 118 of 139 pairs.
- The plateau rate follows the measured SM clock to 0.1 % between the boards.
- The open items are the two differences in Result 2 and the stock difference in Result 3.

## Data and method

- Per-pair medians and ratios: [`reports/gm107-m10-750ti-stride-sweep/cells.csv`](../reports/gm107-m10-750ti-stride-sweep/cells.csv),
  with the hashes of the M10 files as retrieved.
- The two M10 sweep files, measured by SAFry76 and included with his permission:
  [`reports/gm107-m10-750ti-stride-sweep/m10/`](../reports/gm107-m10-750ti-stride-sweep/m10/) (`sweep-rs.csv`,
  `sweep-stock.csv`; SHA-256 as listed in the data README).
- To reproduce the comparison: `python3 tools/compare_stride_sweeps.py` (#1363) on an M10 file and the matching
  750 Ti file, or the per-pair table directly.
- 750 Ti raw files: [`reports/gm107-750ti-stride-sweep/`](../reports/gm107-750ti-stride-sweep/).
- Each cell is the median of three repetitions. A ratio is the ratio of two medians.
- Regimes are defined on the 750 Ti map with big pages, in aggregate reads per SM-clock tick: plateau 0.99 to 1.01, many addresses
  0.68 to 0.71, small and fast above 1.5, transition otherwise. One of the 36 pairs with 32,768 or more addresses
  (8 MiB at 256 B) is 0.72 on the 750 Ti and is counted as a transition; it is the +14.6 % pair.
- Figures: SVG versions are beside the PNG files in `docs/assets/`.
