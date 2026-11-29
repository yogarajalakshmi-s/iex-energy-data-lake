# M3 — IEX Silver

Status: **complete, awaiting approval before M4.** Built 2026-11-28 from the Bronze objects in
`manifests/bronze_manifest.jsonl` (one version of each IEX logical key).

```bash
PYTHONPATH=src uv run python -m iex_lake.cli silver iex   # -> data/silver/iex/*.parquet + dq_report.json
```

Code: `src/iex_lake/silver_iex.py`. Tests: `tests/test_silver_iex.py`. Nothing is fetched; Silver is a pure
function of Bronze. Two consecutive builds produced byte-identical Parquet files (SHA-256 checked).

## 1. Tables

| Table | Grain / unique key | Rows |
|---|---|---|
| `national_interval_history` | (bronze_logical_key, bronze_version, source_record_index): every parsed row of every Bronze version | 8,640 |
| `national_interval` | (delivery_date, interval_no), selected version | 8,640 |
| `area_interval_history` | (bronze_logical_key, bronze_version, source_record_index) | 112,320 |
| `area_interval` | (delivery_date, interval_no, bid_area), selected version | 112,320 (13 × 8,640) |
| `daily_summary` | (delivery_date): IEX DAILY response | 90 |
| `daily_reconciliation` | (delivery_date, metric) | 540 (90 × 6) |
| `dq_issues` | one row per detected issue | 6,397 |

`dq_report.json` holds counts, check results, the input Bronze versions, and column schemas.

### `national_interval` columns

| Column | Type | Meaning |
|---|---|---|
| `delivery_date` | date | IST delivery date (from `date`, DD-MM-YYYY) |
| `interval_no` | Int16 | 1–96, = start minute / 15 + 1 |
| `period_label` | str | original `period`, e.g. `23:45 - 24:00` |
| `interval_start_ist`, `interval_end_ist` | timestamp[Asia/Kolkata] | block bounds; `24:00` = 00:00 IST next day |
| `interval_start_utc`, `interval_end_utc` | timestamp[UTC] | IST − 5:30; block 1 of D starts 18:30Z on D−1 |
| `invalid_timestamp` | bool | unparseable date, or period not an aligned 15-min block |
| `mcp_rs_per_mwh` | float | MCP, Rs/MWh (unconstrained, as published) |
| `mcv_mw` | float | MCV, average MW over the block, as published |
| `mcv_mwh` | float | derived: `mcv_mw × 0.25` |
| `purchase_bid_mw`, `sell_bid_mw` | float | bid volumes, MW (verified by the daily MWh totals below) |
| `final_scheduled_volume_mw` | float | **back-filled at T+2: retrospective, never a feature** |
| `congestion`, `congestion_raw` | bool, str | from `YES`/`NO` |
| `is_missing_mcp`, `is_missing_mcv` | bool | value absent or non-numeric |
| `is_duplicate`, `has_conflict` | bool | key repeated in the selected version / repeats differ |
| `source_file_id`, `bronze_logical_key`, `bronze_sha256`, `bronze_version` | | Bronze object the row came from |
| `first_retrieved_utc` | timestamp[UTC] | first retrieval of that Bronze version (**not** a publication time) |
| `is_selected_version` | bool | always true here; false rows exist only in `_history` |
| `source_record_index` | int | position in the response's `data` array |
| `source_record_json` | str | the original record, verbatim values (strings as published) |

### `area_interval` columns

The same key, time and provenance columns, plus `bid_area` (A1…W3), `timeperiod_label` (original `HH:MM`
start) and `area_price_rs_per_mwh` (post-congestion area price, as published). For comparison it also has
`national_mcp_rs_per_mwh`, `national_congestion`, `price_diff_rs_per_mwh` (area − national),
`price_differs_from_national` (|diff| > 0.005) and `uncongested_price_mismatch` (differs while national
`congestion = NO`). Area values are never changed.

### Other tables

- `daily_summary`: `mcp_simple_mean_rs_per_mwh`, `mcp_volume_weighted_rs_per_mwh` (IEX `total_weighted_mcp`),
  `mcv_mwh`, `purchase_bid_mwh`, `sell_bid_mwh`, `final_scheduled_volume_mwh`, plus provenance.
- `daily_reconciliation`: `computed_from_intervals`, `reported_daily`, `diff`, `tolerance`,
  `within_tolerance`, `status` (`ok` / `mismatch` / `not_comparable`).
- `dq_issues`: `check, severity, table, delivery_date, interval_no, bid_area, source_file_id, detail`.

## 2. Rules

- **Selection (deterministic):** per Bronze logical key, use the content of its latest retrieval event.
  All versions stay in the `_history` tables. Within a version, a repeated key keeps the first occurrence;
  every occurrence is flagged `is_duplicate`, and `has_conflict` if values differ.
- **Revisions:** values that differ between Bronze versions of the same key give `value_revised` issues
  (e.g. `mcp_rs_per_mwh: v1=3000.0, v2=3500.0`). With today's single IEX version, there are none.
- **Expected calendar:** 90 × 96 intervals generated from the approved window, independent of the data.
  Missing and unexpected intervals come from comparing it with each table (per area for areas).
- **Nothing is dropped or corrected.** Invalid or anomalous rows stay, with flags and `dq_issues` rows.

## 3. Results on the real data

| Check | Result |
|---|---|
| National intervals | 8,640 unique, 90 days × 96, 0 missing, 0 unexpected, 0 duplicates, 0 conflicts |
| Timestamps | 0 invalid; first block 2026-08-27 00:00 IST = 2026-08-26 18:30Z; last ends 2026-11-25 00:00 IST = 2026-11-24 18:30Z |
| MCP / MCV missing | 0 / 0 |
| Area intervals | 112,320 unique, 13 areas × 8,640, 0 missing prices, 0 missing intervals |
| Daily reconciliation | **540 / 540 within tolerance** (tolerance from 2-decimal rounding) |
| Revisions | 0 `value_revised` (one Bronze version per IEX key) |

Daily reconciliation: maximum absolute differences, interval-derived vs IEX DAILY.

| Metric | Derivation | Max abs diff | Tolerance |
|---|---|---|---|
| `mcv_mwh` | Σ MCV MW × 0.25 | 0.0675 MWh | 0.125 |
| `purchase_bid_mwh`, `sell_bid_mwh` | Σ MW × 0.25 | 0.085 MWh | 0.125 |
| `final_scheduled_volume_mwh` | Σ MW × 0.25 | 0.0675 MWh | 0.125 |
| `mcp_simple_mean_rs_per_mwh` | mean of 96 MCPs | 0.0069 | 0.01 |
| `mcp_volume_weighted_rs_per_mwh` | Σ(MCP × MCV) / Σ MCV | 0.0050 | 0.01 |

This confirms MW-per-block for all four volume fields, and identifies DAILY `mcp` as the simple mean and
`total_weighted_mcp` as the MCV-weighted mean.

### Discrepancies (flagged, not corrected)

1. **National vs area prices in uncongested blocks: 492 intervals (6,396 area rows) on 28 days.**
   - In every one of these intervals, all 13 areas share **one** price, and it differs from the national MCP.
     Differences range from cents to Rs 1,521.26/MWh: 149 intervals are > Rs 1, and 90 are > Rs 10.
   - They occur only from 2026-09-28, the first day with any congested block. Every affected day also has
     congested blocks (0 days without).
   - The national MCP is IEX's "Unconstrained" price. An unconstrained clearing price that differs from the
     post-congestion uniform price on congestion days would be consistent with this, but IEX does not
     document it, so it remains **unexplained**. Severity: `warning`.
2. **Congested intervals: 371.** Each has exactly 2 distinct area prices, and in each at least one area
   differs from national, as expected. These are not flagged.
3. **MCV above a bid side: 1 interval.** On 2026-10-19, block 33: MCV 11,771.00 MW > sell bid 11,083.50 MW
   (buy 22,443.90). A cleared volume above total sell bids should be impossible, so this is flagged `error`
   and kept as published.
4. **Final Scheduled Volume ≠ MCV: 1,506 intervals on 30 days** (also visible in DAILY totals). This is
   consistent with the T+2 back-fill. FSV is kept as a retrospective column only.
5. **MCP at Rs 10,000/MWh: 3,680 of 8,640 intervals (42.6%).** This is the observed maximum, consistent with
   the DAM price ceiling (secondary evidence, not verified from a primary source). It is reported as a
   statistic, not an issue; it matters for M5 target and feature analysis.

`dq_issues` contents: 6,396 `uncongested_area_price_mismatch` (warning) + 1 `mcv_exceeds_bids` (error).

## 4. Limitations

- Values are the IEX API state at retrieval (2026-11-28), not the original D−1 publications.
  `first_retrieved_utc` is retrieval time; publication time stays unknown.
- Revision detection only covers versions we have retrieved; earlier silent revisions by IEX cannot be seen.
- The DAM ceiling, the meaning of "Unconstrained" MCP, and the timeline are secondary evidence (M1).
- Tolerances rely on the published 2-decimal precision; differences under the tolerance cannot be
  attributed.
