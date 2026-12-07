# Frozen BSE market-forecast audit

The development benchmark observed 36,501 labeled windows on 13 origin dates, with five-session outcomes overlapping. This audit applies the saved ridge, tree and Informer checkpoints to the original dates and a second, later period. The later archive adds 79 sessions from March 8 through June 30, 2022. All models receive the same eligible origins and targets. No weights or settings were selected using the later-period results. [Development benchmark](BSE_FORECAST_DEV.md) · [Later archive manifest](bse_forecast_forward_manifest.json)

The stronger reference forecasts zero return and carries forward the last five sessions' realized volatility and mean volume. Report direction hit rate on non-flat outcomes, both-direction balanced hit rate, and the proportion for which a model issued a direction. A sign-only comparator takes the most frequent non-flat direction in the development training split. MAE is reported both pooled and with equal weight per date. The five staggered series of non-overlapping origins test sensitivity to the five-session lookahead. Treat them as sensitivity checks since they share dates and issuers across offsets.

On the 13 original test dates, 36,724 windows had complete history at the cutoff and 36,501 had complete future targets. The later period has 210,025 windows with complete history and 208,350 with complete future targets across 74 origin dates. Loss of future evaluation data is retrospective. A prospective replay must register forecasts before observing whether the target is later available. The daily bars are raw and carry a session date without verified historical publication timestamps. Corporate-action adjustments and timestamp validation are required for the binding study.

## Reproduce

```powershell
py -B -m scripts.research.audit_market_forecasts --development data/research/bse_forecast_dev_manifest.json --forward data/research/bse_forecast_forward_manifest.json --output data/research/bse_forecast_audit_results.json
```

The audit checks archive fingerprints as it reads them and records checkpoint and manifest hashes. The latency probe uses the fused ridge on 1,000 different prepared rows. Feature assembly, archive I/O and any Jev round trip sit outside this timing. [Audit implementation](../../scripts/research/audit_market_forecasts.py)

## What held up on the later period

| Forecaster | Return MAE | Volatility MAE | Log-volume MAE | Balanced direction accuracy |
|---|---:|---:|---:|---:|
| Zero return with volatility and volume persistence | 0.06230 | 0.03035 | 0.59790 | Abstains on direction |
| Fused ridge | 0.07177 | 0.02760 | 0.58023 | 49.96% |
| Boosted trees | 0.07373 | 0.02554 | 0.57959 | 50.16% |
| Compact Informer encoder | 0.06952 | 0.02682 | 0.64453 | 49.99% |

- **Return forecasts should remain research inputs.** Zero return had the lowest pooled return MAE in both periods. Even the best trained model on the later period had 11.6% higher error than zero. Direction hit rates for trained models were roughly 27–28% on the original split and 43–44% on the later period, while balanced accuracy was about 50%. The train-majority direction alone had 26.92% and 43.08% hit rates respectively. The change in class balance explains why the raw hit rate moved while balanced accuracy stayed near chance.
- **Volatility is the best-supported forecast target.** Trees improved pooled volatility MAE by 15.8% against persistence and beat it on all 74 later dates. Ridge improved pooled volatility MAE by 9.1% and won on 61 dates. Among the three models, trees also had the lowest pooled log-volume MAE, about 3.1% below persistence. Informer's volume error was about 7.8% above persistence. Its smaller training budget and direct regression head describe this run.
- **The optimized scoring operation is reproducible.** Across 1,000 prepared rows, fused ridge took 5.6 µs p95 and 6.5 µs p99 on the local CPU. The saved trees and Informer reproduced their original test MAEs. Fused ridge matched its original pipeline to within floating-point tolerance. [Audit results](bse_forecast_audit_results.json) · [Original results](bse_forecast_dev_results.json)

## Decision

**Keep the branch experimental.** Include the zero-return, last-five-session persistence and training-majority references in the next registered forecast comparison. Before using forecasts as evidence in the main trial, build a point-in-time, corporate-action-adjusted panel, verify feature availability, and evaluate coverage on the full daily universe. Compare Informer and classical competitors with equal information and documented training budgets across fresh date blocks. Measure latency from input arrival through forecast publication. The manipulation trial still needs adjudicated case data and the protocol's matched, workload-limited campaign evaluation. Those results determine whether the forecast component adds value to Jev. [Binding protocol](../../docs/JEV_MANIPULATION_STUDY_PROTOCOL.md)
