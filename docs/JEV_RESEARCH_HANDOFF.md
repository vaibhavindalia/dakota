# Jev research handoff

**Status on December 5, 2026.** The market-forecast pipeline has produced reproducible development and forward benchmarks. The Jev manipulation study is still experimental. The active handoff branch is `research/jev-handoff`, pushed to `origin`; it includes the full history from `research/jev-manipulation`. A merge to main requires the project owner's explicit instruction. [Research memory](../MEMORY.md) · [Binding study protocol](JEV_MANIPULATION_STUDY_PROTOCOL.md)

## What the study tests

The primary question is whether hosted TypeSafe Jev can rank eligible NSE/BSE equities by the risk of a subsequently confirmed manipulation episode starting within five trading sessions. Each day's decision uses the information available by 18:00 IST. The four arms give Jev market data alone, market data with an evidence provider, market data with an Informer forecast, or all three. Comparable ML and public-rule baselines receive matched inputs. The primary result is campaign recall at one new alert per 100 eligible equities per session, with paired comparisons at that workload. [Experiment design and primary endpoints](JEV_MANIPULATION_STUDY_PROTOCOL.md)

Earlier Dakota results concern different tasks. Phase 2C recorded 7 correct out of 9 financial-stance predictions for local Qwen/Simple-JEV at about 22 seconds per prediction. The saved QN random forest caught 3 of 8 positive holdout windows and raised 10 false alerts at its 1.2% operating threshold. Its positives pool confirmed and suspicious cases. The new trial measures future campaign onset with independently reviewed labels. [Stance results](../research/results/benchmark_summary_phase2c.md) · [QN operating metrics](../data/models/qn_manipulation_v1.meta.json)

## Data and cutoff verification

| Work | Result and role |
|---|---|
| Exchange acquisition pilot | Ten official NSE/BSE files produced 26,434 normalized rows with zero duplicate exchange–ticker–date keys. This established that Dakota could ingest both legacy formats. [Pilot provenance](../data/research/nse_archive_pilot.md) |
| Sadhna pre-onset packet | Historical BSE code `540821` and ISIN `INE994R01010`. The 60-session window through March 7, 2022 yielded 55 market observations and five missing rows. Adding the March 8 bar and later order metadata left the packet byte-for-byte identical. March 8 remains a candidate onset pending independent adjudication. [Case sources, command and packet fingerprint](../data/research/CASE_INTAKE.md#pre-onset-packet-verification) |
| Forecast development panel | 128 BSE sessions supplied 174,144 complete windows before purging. Features use 60 sessions and targets use the following five. The chronological split had 30 training, 11 validation and 13 test origin dates, with five-session target overlap purged across split boundaries. [Development manifest](../data/research/bse_forecast_dev_manifest.json) · [Training run](../data/research/BSE_FORECAST_DEV.md) |
| Frozen forward audit | A further 79 BSE sessions supplied **208,350 scored windows across 74 later origin dates**. Of 210,025 windows with complete history, 1,675 lacked a complete future target. The audit reused the saved checkpoints and kept this loss visible. [Forward manifest](../data/research/bse_forecast_forward_manifest.json) · [Audit method](../data/research/BSE_FORECAST_AUDIT.md) |

## What the benchmarks show

The development run compared persistence, ridge, boosted trees, an MLP, and a compact Informer encoder. The four-epoch Informer CPU fit took **22.2 seconds**, including validation. It used 16,384 training windows. The classical models used 80,095, so this run did not isolate the effect of architecture at an equal training budget. The later benchmark compared the frozen ridge, trees and Informer with a zero-return forecast and five-session volatility and volume persistence. [Development results](../data/research/BSE_FORECAST_DEV.md) · [Forward results](../data/research/BSE_FORECAST_AUDIT.md#what-held-up-on-the-later-period)

| Finding | Evidence on the later period |
|---|---|
| Return magnitude | Zero return achieved **0.06230 MAE**. Informer was the best trained model at **0.06952**, an error about **11.6% higher** than zero. |
| Return direction | Balanced accuracy was **49.96% ridge**, **50.16% trees**, and **49.99% Informer** on non-flat returns. Balanced accuracy weights up and down moves equally. |
| Volatility | Boosted trees reduced MAE **15.8%** and beat persistence on **74 of 74 dates**. Ridge reduced MAE **9.1%** and won on **61 dates**. |
| Volume | Trees reduced log-volume MAE **3.1%**. Informer's error was **7.8% higher** than persistence. |
| Scoring speed | Fused ridge took **5.6 µs p95** and **6.5 µs p99** across 1,000 distinct prepared rows on the local CPU. The original fusion check found a maximum difference of **0.00000233** from the fitted scikit-learn pipeline. These timings cover scoring after features are ready. |

Volatility has the strongest development evidence. Retain zero return as the reference for return error, the training-majority sign as a direction comparator, and persistence for volatility and volume. The five-session targets overlap within each split. The audit therefore reports equal-date MAE and staggered runs on non-overlapping origins alongside pooled metrics. These results describe future market variables. Manipulation prediction accuracy requires the campaign study. [Frozen audit metrics](../data/research/bse_forecast_audit_results.json) · [Original fit and fusion metrics](../data/research/bse_forecast_dev_results.json)

## Evidence required before approval

1. Build a corporate-action-adjusted, point-in-time market panel with the historical universe and verified availability at the decision cutoff. Record missing predictors and register predictions before checking future target availability. The current archive supports a raw daily-close development experiment. [Data requirements](JEV_MANIPULATION_STUDY_PROTOCOL.md#2-forecast-and-ground-truth)
2. Compare fresh date blocks with the stronger references, matched model budgets, and complete reporting of forecast coverage. Measure end-to-end latency from input arrival through feature assembly and forecast publication. Use Colab if the larger Informer runs need GPU time. A Gemini key is relevant to a separate evidence-provider arm and can stay in the runtime's secret store. [Methods and compute](../data/research/BSE_FORECAST_DEV.md)
3. Independently adjudicate qualifying manipulation campaigns, validate the event manifest, and seal a mature holdout before opening results. Run the paired Jev comparisons at the protocol's alert budget, including the evidence and Informer ablations. Record the outcomes and obtain the owner's merge instruction. [Evaluation and release decisions](JEV_MANIPULATION_STUDY_PROTOCOL.md#7-execution-and-release-decisions)

## Reproduction and branch history

The linked case, training and audit documents contain the commands, checked input fingerprints, model settings, and output paths. Archive CSVs and fitted artifacts live locally under `data/raw/`. The repository tracks the source manifests and benchmark reports. The latest implementation audit passed ten focused tests covering archive ingestion, cutoff isolation, chronological splitting, fused-ridge parity and direction metrics. [Archive and artifact audit](../data/research/BSE_FORECAST_AUDIT.md#reproduce)

| Commits | Work |
|---|---|
| `6aa8f51`, `0aafd96`, `ae8d4a5`, `48ef1d1`, `7ab98cf`, `8023aa3` | Frozen protocol, pre-onset validation, archive intake, case leads and two-exchange parser pilot |
| `cace0a5`, `d612c5d` | Sadhna archive backfill and cutoff-safe packet |
| `fea238c`, `664b3c9`, `0f516b5` | Forecast development panel, classical runs, latency optimization and Informer pilot |
| `f785a7a`, `dfc39bf` | Supplemental archive and frozen forward audit |
| `837c8d4` | Consolidated handoff and documentation index, pushed on `research/jev-handoff` |

The branch is pushed and tracks `origin/research/jev-handoff`. It has not been merged to `main`. Raw exchange archives and fitted model artifacts under `data/raw/` are intentionally ignored by Git; the tracked manifests, hashes, run reports, and reproduction commands document the inputs and results. The handoff summarizes the completed pipeline work, not a completed manipulation-prediction validation. Campaign adjudication, point-in-time adjusted data, and a sealed holdout are still prerequisites for any accuracy claim about manipulation onset.
