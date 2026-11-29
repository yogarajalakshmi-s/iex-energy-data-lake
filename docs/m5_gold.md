# M5 — Gold forecasting table

Status: **approved.** Built 2026-11-29 from the Silver tables (no new downloads,
no model training).

```bash
PYTHONPATH=src uv run python -m iex_lake.cli silver iex
PYTHONPATH=src uv run python -m iex_lake.cli silver weather
PYTHONPATH=src uv run python -m iex_lake.cli gold    # -> data/gold/ and docs/gold_feature_registry.json
```

Code: `src/iex_lake/gold.py`. Tests: `tests/test_gold.py` (23). Gold is a pure function of Silver; two
consecutive builds produced byte-identical files (SHA-256 checked).

## 1. Outputs (`data/gold/`)

| File | Grain / key | Rows |
|---|---|---|
| `dam_interval_gold.parquet` | **the Gold table**: (delivery_date, interval_no) | 8,640 × 87 columns |
| `gfs_run_selection.parquet` | (delivery_date, init_utc): every collected GFS run that covers ≥ 1 needed hour of a day, with its status | 24 |
| `gold_weather_lineage.parquet` | (delivery_date, init_utc, valid_utc, column): GRIB2 records behind each selected hour | 1,225 (7 days × 25 h × 7) |
| `feature_registry.json` | one entry per Gold column + the allowlists | 87 entries |
| `gold_dq_report.json` | counts, null counts, selections, checks, warnings, limitations, schema | — |

`docs/gold_feature_registry.json` is a tracked copy of the registry (the `data/` folder is git-ignored).

## 2. Delivery interval spine

- Generated from the approved window only (`config.IEX_START`–`IEX_END`): 90 days × 96 = **8,640** intervals,
  never from observed rows. National MCP is **left-joined** as the target, so a missing source row would leave
  a row with `target_is_missing = true` and `target_missing_reason = no_source_record` (tested).
- Timestamps: `interval_start/end_ist` (Asia/Kolkata) and `_utc`. First block 2026-08-27 00:00 IST =
  2026-08-26 18:30Z; last block 2026-11-24 23:45 IST = 18:15Z, ending 18:30Z.
- The spine's UTC starts match the Silver `interval_start_utc` for all 8,640 rows.
- Target provenance: `target_source_file_id`, `target_bronze_sha256`, `target_bronze_version`,
  `target_source_record_index`, `target_first_retrieved_utc` (retrieval, **not** publication) and
  `target_publication_ts_status = unknown`.

## 3. Prediction cutoff

`cutoff_utc` = **10:00 IST on D−1** (04:30Z), shared by all 96 blocks of delivery day D.
`cutoff_is_assumption = true` on every row: this is a **design assumption**, not a verified market rule. The
DAM timeline (bids D−1 10:00–12:00 IST, results ~13:00–15:00 IST) is secondary evidence only (M1). Choosing
the bid-window opening is conservative: anything available by 10:00 is available for any bid.

## 4. GFS run selection

For each delivery day, every **collected** GFS run is evaluated (`gfs_run_selection`):

1. **Needed hours:** the 25 UTC hours `floor(interval_start_utc)` of the day's 96 blocks (18Z D−1 … 18Z D).
2. **Completeness:** for every needed hour, all 7 GRIB2 records (TMP, DPT, RH at 2 m; UGRD/VGRD at 10 m and
   100 m) are present, pass every Silver message check, have 0 missing cells, **and** the primary
   (`area`) state summary has non-null values for all 3 states and 5 variables.
3. **Availability:** the run's availability = **max S3 Last-Modified over all required records** (25 h × 7 = 175).
4. **Status**, checked in this order: `initialised_after_cutoff` → `availability_unknown` →
   `available_after_cutoff` → `incomplete_coverage` → eligible.
5. The eligible run with the **latest initialisation** is `selected`; others are `eligible_not_selected` (fallback
   candidates). No eligible run → all weather features null, `wx_missing_reason = no_eligible_complete_run`.
6. **One run per delivery day**: all 96 blocks of a day use the same run; runs are never mixed within a day.

### Real-data result

| Delivery day | Selected run | Run availability (UTC) | Margin to cutoff | Lead hours |
|---|---|---|---|---|
| 09-06 | 00Z 09-05 | 09-05 04:00:51 | 29.2 min | 18–42 |
| 09-07 | 00Z 09-06 | 09-06 03:47:12 | 42.8 min | 18–42 |
| 09-08 | 00Z 09-07 | 09-07 04:01:16 | 28.7 min | 18–42 |
| 09-09 | 00Z 09-08 | 09-08 03:59:26 | 30.6 min | 18–42 |
| 09-10 | 00Z 09-09 | 09-09 04:00:35 | 29.4 min | 18–42 |
| 09-11 | 00Z 09-10 | 09-10 03:57:51 | 32.1 min | 18–42 |
| 09-12 | 00Z 09-11 | 09-11 04:02:06 | 27.9 min | 18–42 |

(Run availability for 09-07 is 03:47:12, not the run's overall max 03:48:34, because step 43 is not needed.)

**September 6, overlapping runs.** Two collected runs cover all 25 needed hours: 18Z 09-04 (available 22:00:15Z
09-04, margin 389.8 min) and 00Z 09-05 (available 04:00:51Z, margin 29.2 min). Both are eligible; **00Z 09-05 is
selected** as the latest initialisation, and 18Z 09-04 is recorded as `eligible_not_selected`. Over their 26 shared
valid hours, the two runs differ by at most 0.28 °C (Kerala), 0.51 °C (Sikkim) and 0.24 °C (Goa) in 2 m
temperature, and by up to 5.4 points in Sikkim RH.

Other candidates: 8 `initialised_after_cutoff` (e.g. 00Z D covering 18Z D−1 of day D) and 8 `incomplete_coverage`
(a run covering only 1–2 hours of a neighbouring day, e.g. 09-05 and 09-13). No real run was late or had
unknown availability; those paths are tested on synthetic runs.

## 5. Temporal alignment

- `weather_hour_utc = floor(interval_start_utc, 1 h)`. Because IST is UTC+5:30, IST blocks `:00/:15` fall in
  UTC hour H at `:30/:45`, and blocks `:30/:45` fall in hour H+1 at `:00/:15`. Example for D = 09-06:
  block 1 (00:00 IST = 18:30Z 09-05) → 18Z 09-05 (lead 18 h); block 3 (00:30 IST = 19:00Z) → 19Z; block 96
  (23:45 IST = 18:15Z 09-06) → 18Z 09-06 (lead 42 h). So 25 distinct hours per day, each used by ≤ 4 blocks.
- `wx_gfs_valid_utc` keeps the original forecast valid time used; `wx_gfs_lead_h` = valid − init.
- GFS 2 m / 10 m / 100 m fields are instantaneous at the valid time. Floor-to-hour assigns the value at the
  start of the UTC hour to the blocks within it. There is no interpolation and no forward-fill: hours without a
  selected run stay null.

## 6. Weather features

From the primary **area-weighted** state summaries (`state_hourly`, `weighting = area`, GFS), 3 states × 5:

| Suffix | Variable | Unit |
|---|---|---|
| `t2m_c` | 2 m temperature | °C |
| `d2m_c` | 2 m dew point | °C |
| `rh2m_pct` | 2 m relative humidity | % |
| `wind10m_ms` | 10 m wind speed: area-weighted mean of cell speeds | m/s |
| `wind100m_ms` | 100 m wind speed: area-weighted mean of cell speeds | m/s |

Column names follow `wx_gfs_{kerala|sikkim|goa}_{suffix}`. District summaries, the `area_landmask` weighting and
vector-mean wind stay in Silver.
**Kerala, Sikkim and Goa are a small, partial sample of India.** Their weather is **not** representative of national weather or of the main demand centres, and it
cannot be read as a national weather signal.

## 7. Historical market features (assumption-based)

IEX publication timestamps and original historical versions are **not available**: Silver holds the 2026-11-28
API snapshot. Market history can therefore only be used under an explicit assumption:

> **A1:** results for delivery day X are public by **X−1 15:00 IST** (upper end of the 13:00–15:00 window in
> secondary sources).

A source day X is eligible for target day D only if `X 00:00 IST + offset ≤ cutoff(D)` (offset −9 h).
With A1 the latest eligible day is D−1: its results (assumed D−2 15:00 IST) precede the cutoff (D−1 10:00 IST).
D itself is never eligible. Eligibility is evaluated against the **cutoff**, not the delivery time.
`mkt_assumed_latest_available_delivery_date` stores the result per row. Under a different policy, e.g. results
usable only after delivery (`offset = +24 h`), D−1 becomes ineligible and the lag-1 and D−1 features become null
(tested): **a previous-day same-block value is not automatically eligible.**

| Feature | Definition |
|---|---|
| `mkt_mcp_lag1d_same_block_rs_per_mwh`, `mkt_mcp_lag7d_…` | MCP at `interval_start − 1 d` / `− 7 d` |
| `mkt_mcv_lag1d_same_block_mw`, `mkt_mcv_lag7d_…` | MCV (MW) at the same lags |
| `mkt_mcp_mean_7d_same_block_rs_per_mwh` | mean of same-block MCP at lags 1…7 d; **null unless all 7 exist and are eligible** |
| `mkt_mcp_prev_day_{mean,min,max}_rs_per_mwh` | over the 96 MCPs of D−1; null unless D−1 is eligible and complete |
| `mkt_mcv_prev_day_mean_mw` | mean of the 96 MCVs of D−1 |

Lags are looked up by delivery **timestamp** (start − L days; IST has no DST, so 1 d = 24 h), never by row
position; the test shuffles source rows. Nulls: lag-1 and D−1 features for the first day (96 intervals); lag-7
and the 7-day mean for the first 7 days (672), `mkt_missing_reason = before_collected_history`.

## 8. Roles and allowlists

| Role | Columns | In allowlists |
|---|---|---|
| `key` | 2 (`delivery_date`, `interval_no`) | no |
| `target` | 1 (`target_mcp_rs_per_mwh`) | no |
| `feature_strict` | 22: 5 calendar, 15 GFS, `wx_gfs_lead_h`, `wx_gfs_available` | strict and assumption-based |
| `feature_assumption` | 9 market-history features (§7) | assumption-based only |
| `retrospective_diagnostic` | 25: target-interval MCV/MWh, purchase and sell bids, FSV, congestion, area-price min/max/count, uncongested mismatch, 15 ERA5 | **never** |
| `target_quality_flag` | 5: invalid timestamp, duplicate, conflict, at price ceiling, MCV > bids | **never** (derived from the target record) |
| `metadata` | 23: timestamps, cutoff, target provenance, run init/availability/valid, missingness reasons | no |

- **Strict allowlist (22):** calendar features, the GFS features and their availability indicators. Each is
  either deterministic or backed by a recorded source timestamp ≤ cutoff. "Strict" is **conditional on the
  provisional cutoff** (10:00 IST D−1, itself an assumption): a different cutoff would change which runs are
  eligible. It contains **no market history**,
  because IEX publication times cannot be verified.
- **Assumption-based allowlist (31):** the strict list plus the 9 market features, valid only under A1.
- Calendar features are `cal_interval_of_day`, `cal_hour_ist`, `cal_day_of_week_ist`, `cal_is_weekend_ist` and
  `cal_month_ist`. There are no holiday features, because no verified holiday calendar was collected.
- Each registry entry has `name, role, dtype, unit, derivation, source_lineage, availability_policy`.

**Excluded from all model inputs:**
- target-interval MCP, MCV, bids, FSV, congestion and area prices (`target_*` / `retro_*`);
- ERA5 (`retro_era5_*`: reanalysis, kept as a diagnostic, e.g. for forecast-error analysis);
- unselected or late runs, since only the selected run's values reach Gold;
- target-derived quality flags.

## 9. Coverage

| | Intervals |
|---|---|
| Total | **8,640** |
| With GFS weather features (09-06 … 09-12) | **672** |
| Without (`wx_missing_reason`) | **7,968**: 7,776 `outside_supplementary_window`, 192 `no_eligible_complete_run` (09-05 and 09-13, where collected runs cover only 1–2 hours) |
| With ERA5 diagnostics | 768: ERA5 also covers the late hours of 09-05 and the early hours of 09-13 (it is not limited to the 7 days) |

**Seven days are not enough for weather-based model evaluation.**
- 672 intervals correspond to 7 daily cutoffs and 7 forecast runs: **7 daily forecast cases**, all in one week
  of the monsoon season. They are not necessarily statistically independent (consecutive days share weather
  regimes and market conditions), so the effective sample is smaller still.
- Within that week, 469 of the 672 targets (69.8%) sit at the Rs 10,000 ceiling, compared with 42.6%
  (3,680 of 8,640) across all 90 days. Little price variation is left to explain.
- Any weather effect estimated from them would be dominated by noise and by season and day effects.
- The weather columns show how point-in-time features are built and checked. They are not evidence of
  predictive value.

## 10. Validation (real data, `gold_dq_report.json`)

**21 checks, 0 failed:**
- **Calendar:** row count = calendar; unique (date, block); 96 per day; spine = Silver timestamps.
- **Cutoff:** cutoff = D−1 10:00 IST, constant within each day.
- **Alignment:** weather hour = UTC floor; `wx_gfs_valid_utc` = weather hour; lead = valid − init.
- **Run selection:**
  - the run was available by the cutoff and initialised before it;
  - one run per day, and it is the latest eligible run;
  - weather features are null when unavailable, with a missing reason if and only if they are;
  - 7 lineage records per selected hour, each with a Bronze ID and hash.
- **Market history:** market lag sources fall within the assumed availability.
- **Allowlists:**
  - they exclude non-features;
  - the strict list excludes market history;
  - ERA5 is in no allowlist;
  - the registry covers every column.

**3 warnings, kept and flagged, not failures:**
- 672 intervals have null market-history features (`before_collected_history`);
- 1 target interval has MCV above a bid side (2026-10-19, block 33; M3);
- 492 intervals have the uncongested area-vs-national price mismatch (M3).

**Null counts:**
- 0 for keys, target, calendar and target provenance;
- 7,968 for each GFS feature and its run metadata;
- 7,872 for each ERA5 diagnostic;
- 96 for the lag-1 and D−1 market features;
- 672 for the lag-7 and 7-day-mean features.

**Tests** (`tests/test_gold.py`, 23), on synthetic Silver frames with 6 runs designed to hit every status:
- **Calendar and cutoff:** 8,640 unique intervals; a complete contiguous spine; the spine is independent of
  source rows; cutoff correctness.
- **Alignment:** midnight and end-of-day alignment; no forward-fill.
- **Run selection:**
  - the latest eligible of two overlapping runs, never mixed within a day;
  - fallback when the newer run is late;
  - incomplete records, and missing state values;
  - initialised after the cutoff, and unknown availability;
  - availability = max over required records (one late record makes the run late).
- **Coverage:** weather coverage boundaries.
- **Market history:**
  - lags found by timestamp from shuffled rows;
  - an alternative policy where D−1 is not eligible;
  - rolling and daily statistics never use missing observations.
- **Leakage:**
  - changing target-day and future MCP, MCV, bids, FSV, congestion and ERA5 leaves every allowlisted feature
    unchanged;
  - changing a late run's values leaves strict features unchanged.
- **Allowlists and registry:** allowlist correctness, and registry completeness.
- **Lineage:** source traceability.
- **Determinism:** two builds byte-identical.
- **Real data:** a build on the real Silver tables, when present.

Full suite at M5: **82 passed** (87 at M6).

## 11. Limitations

- **Cutoff:** 10:00 IST D−1 is an assumption. If the true gate closure or result times differ, eligibility
  changes. The cutoff is a single constant (`config.forecast_cutoff_utc`), and the build can be re-run with a
  different value.
- **Market history:** it depends on assumption A1 and on today's snapshot. Silent IEX revisions before
  2026-11-28 cannot be detected (M3). That is why it is outside the strict allowlist.
- **GFS availability:** S3 Last-Modified is when the stored object was written to AWS. It is an upper bound for
  availability on AWS, not NCEP publication time. NOMADS may have been earlier, and a later re-upload would only
  make the estimate more conservative. Margins to the cutoff are 28–43 min, so a cutoff ~30 min earlier would
  reject most selected runs (the 18Z D−2 runs were not collected except for 09-06).
- **Weather scope:** 7 days and 3 small, coastal or mountainous states. It is not national weather. Spatial
  caveats from M4 (water cells, South District, boundary vintage) carry over.
- **Calendar:** no holiday or festival features, because there is no verified source.
- **No model or feature evaluation** was done, by design.

## 12. Extending

- **New forecast runs:** add them to Bronze and rebuild Silver and Gold. Selection reads every run present, so a
  newer eligible run is chosen automatically and older ones become `eligible_not_selected`. Rebuilding is
  deterministic, so only affected days change.
- **New variables or states:** add them to Silver, then to `WX_VARS` / `STATES`. Completeness checks, the
  registry and the allowlists follow automatically.
- **Market availability policy:** change `ASSUMED_RESULTS_OFFSET`, or pass `offset`, to re-evaluate eligibility.
