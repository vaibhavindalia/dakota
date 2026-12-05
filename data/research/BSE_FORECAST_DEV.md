# BSE market-forecast development run

This run predicts five-session log return, realized log volatility, and log-transformed mean shares traded from 60-session histories. Its labels come from subsequent market bars. The Jev campaign study still requires adjudicated manipulation outcomes. [Binding study protocol](../../docs/JEV_MANIPULATION_STUDY_PROTOCOL.md)

The frozen manifest covers 128 BSE sessions from September 1, 2021 through March 7, 2022. It includes URLs and hashes for every archive. The loader verifies those hashes, selects equity series and keeps windows with complete raw price and volume data. This leaves 174,144 of 262,336 possible windows before purging. The study's adjusted panel and missing-data evaluation remain future work. The chronological split has 30 train, 11 validation and 13 test decision dates. A five-session purge keeps labels from crossing split boundaries. These dates and the complete-window selection limit the conclusions about generalization. [Archive manifest](bse_forecast_dev_manifest.json)

Run from the repository root with Python, NumPy, pandas and scikit-learn installed.

```powershell
py -B -m scripts.research.benchmark_market_forecasts --manifest data/research/bse_forecast_dev_manifest.json --output data/research/bse_forecast_dev_results.json --model-out data/raw/bse_forecast_dev.joblib
```

The validation selection equally weights the three MAEs relative to persistence. Boosted trees won on that criterion. The same-run test results are in the JSON report. The CPU latency measurement times a single warm prediction from a prepared nine-feature row with one BLAS thread. It excludes feature creation and I/O. The fused ridge artifact stores weights and offsets in feature order: log return, realized log volatility and log-transformed mean shares over each of 5, 20 and 59 prior return intervals. Apply the weights with `features @ weights + offset`. The benchmark checks parity on every test row. [Metrics and timings](bse_forecast_dev_results.json) · [Benchmark implementation](../../scripts/research/benchmark_market_forecasts.py)
