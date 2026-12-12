# Data for the Tesla M10 / GTX 750 Ti sparse-read comparison

`cells.csv`: one row for each of the 139 span and stride pairs. The median of three repetitions, in million reads/s,
for each configuration, and the two board ratios.

| Column | Source |
|---|---|
| `m10_nvidia_rs_mreads`, `m10_stock_mreads` | **Measured by SAFry76** on a Tesla M10. Raw files: <https://gist.github.com/SAFry76/088103bde20680bfa82bf2b88e27c465> (gist version `9ae7d9831a…`) |
| `ti750_bigpage_mreads`, `ti750_no_bigpage_mreads`, `ti750_stock_mreads` | `reports/gm107-750ti-stride-sweep/` in this repository |
| `regime_750ti_bigpage` | The regime of the pair on the 750 Ti map with big pages, from aggregate reads per SM-clock tick: `plateau` 0.99 to 1.01, `many_addresses` 0.68 to 0.71, `fast_small` above 1.5, `transition` otherwise |

SHA-256 of the M10 files as retrieved on 12 December 2026:

```
5c4ed66af4da834163a37245c5dfde170dbeef6127aa52b89e92ae711fa30955  sweep-rs.csv
d760dbd7b468d58e07824c59fee1f7d6208ceda0bb82d981053f819539545aaf  sweep-stock.csv
eae5af1e7e000252b189d249bfb35928e17ed5b34e2e34547b311a0a37212a69  sweep-rs.txt
4b2cf690d8703f9a3ce772a45398328e69faabed34ab7264acfb56e930340b35  sweep-stock.txt
2e9bce6647237de424910db234ae443145024eabed100bd309bd890ed47e6342  run.log
```

`m10/sweep-rs.csv` and `m10/sweep-stock.csv` are copies of the two M10 CSV files above (same SHA-256), included with
SAFry76's permission (#1337). They remain his measurements. The text logs and `run.log` are in the gist only.
