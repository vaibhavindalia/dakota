# Informer GPU forecast study

**Registered 11 December 2026, before any GPU run.** This study resolves two open items from the [forward audit](BSE_FORECAST_AUDIT.md#decision): the Informer pilot trained on 16,384 windows while the classical models used 80,095, and every forecast so far was tested on dates inside a single six-month archive. The targets remain five-session log return, realized log volatility and log mean shares from 60-session raw BSE histories. Manipulation outcomes are outside its scope. [Binding study protocol](../../docs/JEV_MANIPULATION_STUDY_PROTOCOL.md) · [Colab notebook](../../notebooks/informer_gpu_colab.ipynb)

## Design

| Experiment | Data and splits | Question |
|---|---|---|
| **A. Matched budget** | The frozen 128-session [development manifest](bse_forecast_dev_manifest.json) and its fractional split: 30 training, 11 validation and 13 test origin dates. Every model receives all 80,095 training windows. Scored on the 13 original test dates and on the 74 later dates of the [forward manifest](bse_forecast_forward_manifest.json). | Does Informer's ranking change when its training budget matches the classical models? |
| **B. Scaled history** | The [2018–2021 history](bse_forecast_history_manifest.json), development, forward and [2022–2023 fresh](bse_forecast_fresh_manifest.json) manifests concatenated. Training origins end before 1 July 2022, validation origins run from July to December 2022, and test origins cover calendar 2023. Targets crossing either boundary are purged. No Dakota model had been scored on the 2023 block before registration. | Does a multi-year panel let a Transformer beat the retained references on an unseen year? |

Both experiments train five presets with seeds 0, 1 and 2. The **compact** preset is the pilot's Informer architecture. **Small** (d=64, two layers), **medium** (d=128, three layers) and **large** (d=256, four layers with self-attention distilling, the full Informer design) scale it up. A two-layer **GRU** is the protocol's recurrent neural comparator. All use ProbSparse attention where applicable, a mean-pooled linear head, Huber loss on standardized targets, AdamW, bf16 autocast, plateau learning-rate halving and early stopping. Experiment A allows 100 epochs with patience 8; B allows 40 with patience 5. Ridge, boosted trees and (in A only) the scikit-learn MLP refit on the same training windows. [Trainer](../../scripts/research/train_informer_gpu.py) · [Classical benchmark](../../scripts/research/benchmark_market_forecasts.py)

**Selection and scoring.** A preset's validation score is the mean over targets of its MAE divided by the MAE of zero return with five-session volatility and volume persistence, averaged across seeds. The `evaluate` step fixes the lowest-scoring preset from the training reports before reading any evaluation row. It then reports every seed, each preset's three-seed ensemble, fused ridge and the validation-selected classical model with the audit's metrics: pooled and equal-date MAE, MAE relative to the reference, dates on which each model beats the reference, staggered non-overlapping origins, and balanced direction accuracy. The selected preset's single-row latency and batched throughput are timed on the GPU and on two CPU threads. [Audit metrics](../../scripts/research/audit_market_forecasts.py)

## Data

All four manifests list each session's BSE URL with archive and CSV SHA-256 fingerprints. Restoring the 207 development and forward archives on 11 December 2026 reproduced every frozen CSV fingerprint, so the panel can be rebuilt from the manifests alone. The new manifests follow the same weekday convention, including weekday Muhurat sessions. The history manifest holds 904 sessions from 1 January 2018 through 31 August 2021 and the fresh manifest 370 sessions from 1 July 2022 through 29 December 2023. Their 53 and 21 weekdays without an archive all match BSE's holiday and election-closure calendars.

| Experiment B split | Complete windows | Origin dates | First and last origin |
|---|---:|---:|---|
| Train | 1,986,383 | 1,047 | 28 Mar 2018 – 23 Jun 2022 |
| Validation | 333,871 | 120 | 1 Jul 2022 – 23 Dec 2022 |
| Sealed test | 694,752 | 240 | 2 Jan 2023 – 21 Dec 2023 |

The combined panel spans 1,481 sessions and 5,084 BSE equity codes and yields 3,043,157 complete windows, 25 times Experiment A's training set. Prices are raw. Every PREVCLOSE in the development archives equals the previous CLOSE, so the legacy bhavcopy carries no corporate-action adjustment. 78,930 windows (2.6%) have an absolute five-session log return above log 1.25, the contamination diagnostic each report records.

```bash
python -B -m scripts.research.fetch_bse_archive sync data/research/bse_forecast_{history,dev,forward,fresh}_manifest.json
```

## Run

Open the notebook in Colab on a GPU runtime. It clones the pinned commit, restores and verifies the archives, runs both experiments and writes every report to Google Drive as each preset finishes. The equivalent commands are:

```bash
# Experiment A
python -B -m scripts.research.benchmark_market_forecasts --manifest data/research/bse_forecast_dev_manifest.json --output $A/classical.json --model-out $A/classical.joblib
python -B -m scripts.research.train_informer_gpu train --manifest data/research/bse_forecast_dev_manifest.json --preset medium --epochs 100 --patience 8 --output-dir $A
python -B -m scripts.research.train_informer_gpu evaluate --manifest data/research/bse_forecast_{dev,forward}_manifest.json --runs $A/{compact,small,medium,large,gru}.json --benchmark $A/classical.json --eval-start 2022-03-08 --output $A/eval_forward.json

# Experiment B
SPLIT="--validation-start 2022-07-01 --test-start 2023-01-02"
python -B -m scripts.research.benchmark_market_forecasts --manifest data/research/bse_forecast_{history,dev,forward,fresh}_manifest.json $SPLIT --candidates ridge_1 ridge_100 boosted_trees --output $B/classical.json --model-out $B/classical.joblib
python -B -m scripts.research.train_informer_gpu train --manifest data/research/bse_forecast_{history,dev,forward,fresh}_manifest.json $SPLIT --preset medium --epochs 40 --patience 5 --output-dir $B
python -B -m scripts.research.train_informer_gpu evaluate --manifest data/research/bse_forecast_{history,dev,forward,fresh}_manifest.json --runs $B/{compact,small,medium,large,gru}.json --benchmark $B/classical.json --eval-start 2023-01-02 --output $B/eval_test.json
```

## Results

Pending the Colab run. Commit the report JSONs under `data/research/informer_gpu/` and record the GPU, compute time and outcome here and in the [research memory](../../MEMORY.md).
