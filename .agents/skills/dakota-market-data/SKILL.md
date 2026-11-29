---
name: dakota-market-data
description: Implements and maintains Indian and global market data ingestion, NSE/BSE providers, price history, fundamentals and data provenance.
---

# dakota-market-data

## Engineering rules
- Preserve provider abstraction and existing architecture.
- Record source, timestamp, fetched time and data quality.
- Validate OHLCV data, trading sessions and duplicate records.
- Handle provider rate limits, retries and outages.
- Missing data must never silently become zero.
- Never generate fake market prices in production.
- Keep synthetic fixtures strictly inside tests.
- Validate corporate actions and historical adjustments.
