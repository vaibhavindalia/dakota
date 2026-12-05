# BSE market-forecast development run

This run predicts five-session log return, realized log volatility, and log-transformed mean shares traded from 60-session histories. Its labels come from subsequent market bars. The Jev campaign study still requires adjudicated manipulation outcomes. [Binding study protocol](../../docs/JEV_MANIPULATION_STUDY_PROTOCOL.md)

The frozen manifest covers 128 BSE sessions from September 1, 2021 through March 7, 2022. It includes URLs and hashes for every archive. The loader verifies those hashes, selects equity series and keeps windows with complete raw price and volume data. This leaves 174,144 of 262,336 possible windows before purging. The study's adjusted panel and missing-data evaluation remain future work. The chronological split has 30 train, 11 validation and 13 test decision dates. A five-session purge keeps labels from crossing split boundaries. These dates and the complete-window selection limit the conclusions about generalization. [Archive manifest](bse_forecast_dev_manifest.json)

Run from the repository root with Python, NumPy, pandas and scikit-learn installed.

```powershell
py -B -m scripts.research.benchmark_market_forecasts --manifest data/research/bse_forecast_dev_manifest.json --output data/research/bse_forecast_dev_results.json --model-out data/raw/bse_forecast_dev.joblib
```

The validation selection equally weights the three MAEs relative to persistence. Boosted trees won on that criterion. The same-run test results are in the JSON report. The CPU latency measurement times a single warm prediction from a prepared nine-feature row with one BLAS thread. It excludes feature creation and I/O. The fused ridge artifact stores weights and offsets in feature order: log return, realized log volatility and log-transformed mean shares over each of 5, 20 and 59 prior return intervals. Apply the weights with `features @ weights + offset`. The benchmark checks parity on every test row. [Metrics and timings](bse_forecast_dev_results.json) · [Benchmark implementation](../../scripts/research/benchmark_market_forecasts.py)

## Informer encoder pilot

The pilot uses the Hugging Face ProbSparse Informer encoder and a direct regression head for the three aggregate targets. It sees 59 daily return and log-volume pairs from each 60-session history. It uses up to 16,384 training windows and 4,096 validation windows sampled with a fixed seed, then evaluates the same full test set as the classical models. The classical models use the full training split. The current encoder serves as a small architecture and runtime experiment. [Informer paper](https://arxiv.org/abs/2012.07436) · [Transformers Informer](https://huggingface.co/docs/transformers/model_doc/informer)

With Torch and Transformers installed alongside the baseline dependencies, run the pilot as follows. A GPU runtime with CUDA-enabled PyTorch uses `--device cuda`. Copy the archive CSVs into the runtime only if training there, and use the same manifest to verify their fingerprints.

```powershell
py -B -m scripts.research.train_informer_pilot --manifest data/research/bse_forecast_dev_manifest.json --output data/research/bse_informer_dev_results.json --checkpoint data/raw/bse_informer_dev.pt
```

The four-epoch CPU run took 22.24 seconds including validation. Informer scored the 36,501 test windows at **4.46 ms p95** per prepared history. Its test MAEs were 0.08609 for log return, 0.03191 for realized log volatility, and 0.65832 for log-volume. Ridge's corresponding errors were 0.08591, 0.03172 and 0.52744. The fused ridge achieved **11.8 µs p95** and differed from its fitted pipeline by at most 0.00000233 across all test predictions. Boosted trees had the lowest volatility and volume errors among these runs. These comparisons use a small set of overlapping test dates. The Informer and classical models used different training budgets, so their ranking describes the specific development runs. [Informer metrics](bse_informer_dev_results.json) · [Classical metrics](bse_forecast_dev_results.json)
