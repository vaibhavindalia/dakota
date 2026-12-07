# Legacy NSE source pilot

Acquired on 4 December 2026. The six official archives produced **13,197 raw rows across six sessions**. The stage command verifies the expected archive member, required columns, and trading date of every row. Raw files live under ignored `data/raw/nse/`. Run `py -B -m scripts.research.stage_legacy_nse_archive <downloaded-zip> --session YYYY-MM-DD` to reproduce staging and emit both archive and CSV fingerprints. [Stage command](../../scripts/research/stage_legacy_nse_archive.py)

| Session | Rows | SHA-256 of the raw CSV |
|---|---:|---|
| [2022-03-02](https://archives.nseindia.com/content/historical/EQUITIES/2022/MAR/cm02MAR2022bhav.csv.zip) | 2,198 | `1e0bf4620529d3cd196f6e0dc93f2a1f5c9e65f1cf30a9814bff4e36e7f04e79` |
| [2022-03-03](https://archives.nseindia.com/content/historical/EQUITIES/2022/MAR/cm03MAR2022bhav.csv.zip) | 2,172 | `812eb6e0f9e7f2605da334b6056fa723bf406693e65df1bdbae82a517d3ff527` |
| [2022-03-04](https://archives.nseindia.com/content/historical/EQUITIES/2022/MAR/cm04MAR2022bhav.csv.zip) | 2,186 | `9f84e6ef20dcc43a9171552bba4d832fd9af2359b7642715248f900f38266fc0` |
| [2022-03-07](https://archives.nseindia.com/content/historical/EQUITIES/2022/MAR/cm07MAR2022bhav.csv.zip) | 2,243 | `4bf854a1a5891f9de2693ce5b24a4d89a8976abc0789c1443e20911489fc3292` |
| [2022-03-08](https://archives.nseindia.com/content/historical/EQUITIES/2022/MAR/cm08MAR2022bhav.csv.zip) | 2,188 | `d77fb6b1a6a53e49f054adc2e42acc6d16ae4dddc25c9c7a67d94dee28a1f33f` |
| [2022-04-26](https://archives.nseindia.com/content/historical/EQUITIES/2022/APR/cm26APR2022bhav.csv.zip) | 2,210 | `7263fd85ccdde0e84c9ac562aaeadee5795655fc757131c274ffd0b9e372e69d` |

Dakota's market store normalized these sources into 11,632 NSE rows across six sessions. With the four BSE files below it produced 26,434 rows with zero duplicate exchange–ticker–date keys. The local panel is `data/raw/jev_market_pilot.csv`. The 2026 NSE UDiFF URL timed out during the initial download attempt. [Case intake](CASE_INTAKE.md)

## BSE case coverage spot check

Read the legacy BSE ZIP members directly and matched the historical security code `540821`. These files use the session in the archive member name and have no row-level date column. The archived March 7 file has no row for that code. This is missing observed trading data for that session, and requires verification across the full lookback before constructing a forecast packet.

To reproduce the mixed pilot, place each matching `EQddmmyy.CSV` member in `data/raw/bse/`, verify its fingerprint below, and run `build_market_history("data/raw", "data/raw/jev_market_pilot.csv")` from `src.market.history_store`. The parser retains the historical BSE security code as the ticker key when the source has no ticker field. Use a point-in-time instrument master for subsequent ISIN mapping and historical universe membership.

| Session | Raw rows | Sadhna row present | SHA-256 of the raw CSV |
|---|---:|---|---|
| [2022-03-07](https://www.bseindia.com/download/BhavCopy/Equity/EQ070322_CSV.ZIP) | 3,921 | No | `a440d411b8af78532252c9787297e152e6d4d57431990e62c71b4b8cb146f39e` |
| [2022-03-08](https://www.bseindia.com/download/BhavCopy/Equity/EQ080322_CSV.ZIP) | 3,745 | Yes | `a7815637df6cd41cd86867fc539b9aac2af0ed9038a660825add8bc7dddc2bfa` |
| [2022-03-09](https://www.bseindia.com/download/BhavCopy/Equity/EQ090322_CSV.ZIP) | 3,723 | Yes | `c39b7faaf9db649d5088e3b3c434a1a8c0390a243ce042ab65f589ea7fe90f46` |
| [2022-04-26](https://www.bseindia.com/download/BhavCopy/Equity/EQ260422_CSV.ZIP) | 3,755 | Yes | `0b8ffcfaf882869ab896472d4098bc6fd2b128bf39b4a2ae41025b5c4e753806` |
