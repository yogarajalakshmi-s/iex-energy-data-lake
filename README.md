# IEX Day-Ahead Market data lake (Arborum Labs take-home)

A reproducible, point-in-time-aware data lake for forecasting the national market clearing price (MCP) of the
Indian Energy Exchange (IEX) Day-Ahead Market (DAM). It has three layers (Bronze, Silver, Gold).
- **Part A:** 90 days of 15-minute national and bid-area market data.
- **Part B:** supplementary weather, **Option 2**:
  - hourly GFS archived forecasts and ERA5 reanalysis;
  - for Kerala, Sikkim and Goa;
  - delivery days 2026-09-06 to 2026-09-12;
  - aggregated to districts and states.

**Model training is outside the scope of this submission.**

| | |
|---|---|
| IEX delivery window | 2026-08-27 → 2026-11-24 (90 IST delivery days) |
| Weather window | 2026-09-06 → 2026-09-12 (7 IST delivery days) |
| Geography | Kerala (14 districts; major coastal city Kochi), Sikkim (4; small and hilly), Goa (2; small, coastal) |
| Build date | 2026-11-28/29 (all source data retrieved 2026-11-28) |

## Contents

1. [Results at a glance](#results-at-a-glance)
2. [Architecture](#architecture)
3. [Quick start](#quick-start)
4. [Data sources and licensing](#data-sources-and-licensing)
5. [Data model](#data-model)
6. [Point-in-time correctness](#point-in-time-correctness)
7. [Spatial methodology](#spatial-methodology)
8. [Data quality findings](#data-quality-findings)
9. [Limitations and trade-offs](#limitations-and-trade-offs)
10. [Repository guide](#repository-guide)

## Results at a glance

Figures are from the real build ([`docs/m6_validation_report.json`](docs/m6_validation_report.json) and
[`artifacts/quality/`](artifacts/quality/)).

| Item | Result |
|---|---|
| IEX delivery days / national intervals | 90 / **8,640** (96 per day; 0 missing, 0 duplicate) |
| Area-level intervals | **112,320** (13 bid areas × 8,640) |
| Daily reconciliation (interval totals vs IEX daily totals, 6 metrics × 90 days) | **540 / 540** within tolerance |
| Weather coverage | 7 days, 24/24 hours per day (GFS and ERA5) |
| GFS forecast runs | **8**, including two runs (18Z 09-04, 00Z 09-05) sharing 26 valid hours |
| Districts / states | 20 / 3, hourly summaries for both datasets |
| Gold table | **8,640 rows × 87 columns**, weather features on 672 intervals |
| Feature allowlists | **22 strict**, plus 9 assumption-based (31 total) |
| Tests | **87 passed** (86 run without any downloaded data) |
| End-to-end checks on real data | **31 / 31 passed** |
| Rebuild determinism | Silver and Gold byte-identical across rebuilds and in a fresh install |

## Architecture

```mermaid
flowchart LR
  subgraph Sources
    IEX[IEX website API<br/>DAM national + 13 areas]
    GFS[NOAA GFS 0.25°<br/>AWS S3 GRIB2]
    OM[ERA5 via<br/>Open-Meteo API]
    GB[geoBoundaries<br/>IND ADM1 / ADM2]
  end
  subgraph Bronze["Bronze (data/bronze)"]
    OBJ[Content-addressed objects<br/>SHA-256, read-only]
    MAN[Append-only manifest<br/>new / unchanged / revised]
  end
  subgraph Silver["Silver (data/silver)"]
    SI[IEX intervals, areas,<br/>daily reconciliation]
    SW[GFS + ERA5 grids,<br/>boundaries, weights,<br/>district/state hourly]
  end
  subgraph Gold["Gold (data/gold)"]
    G[8,640-interval table<br/>cutoff, run selection,<br/>features + allowlists]
  end
  V[Validation:<br/>dq reports + 31 E2E checks]
  A[Tracked outputs:<br/>manifests/, artifacts/,<br/>feature registry]
  IEX & GFS & OM & GB --> OBJ
  OBJ --- MAN
  OBJ --> SI & SW
  SI & SW --> G
  SI & SW & G --> V
  MAN & V & G --> A
```

**Bronze** stores every response or GRIB2 message exactly as received.
- Files are addressed by SHA-256 and written atomically.
- A re-download with identical content records an `unchanged` event. Changed content becomes a new `revised`
  version, and the old one is kept.
- The manifest records the URL, request parameters, retrieval time and hash. It keeps publication time as
  `unknown` (no source exposes one) and stores the GFS AWS upload time separately.

**Silver** parses and checks the data without changing source values.
- IEX tables: national and area intervals, version history, reconciliation, and quality issues.
- Weather tables: GFS and ERA5 grids, kept apart.
- Spatial tables: boundaries, grid-to-district weights, and district and state hourly summaries.

**Gold** has one row per expected national delivery interval.
- The calendar is generated independently of the data, and the target is left-joined onto it.
- Each delivery day gets one cutoff and one GFS forecast run, the latest run eligible at that cutoff.
- A feature registry lists the strict and assumption-based allowlists.

## Quick start

**Prerequisites:**
- Python 3.12 (see `.python-version`) and [uv](https://docs.astral.sh/uv/).
- About 1.3 GB of disk for Bronze (GFS 1,156 MB, geoBoundaries 95 MB, IEX 7.8 MB, ERA5 6.8 MB).
- Building Silver and Gold takes about 30 s, with peak memory of about 0.3 GB per step (measured).
- The original download took about 5 minutes (network-dependent).

```bash
uv sync --frozen        # exact dependency versions from uv.lock
uv run pytest -q        # 87 tests; without data/ the real-data test is skipped (86 passed, 1 skipped)
```

**Rebuild everything from source**, in this order:

```bash
export PYTHONPATH=src   # only needed on macOS iCloud-synced folders (see docs/m2_bronze.md §8)
uv run python -m iex_lake.cli bronze iex
uv run python -m iex_lake.cli bronze boundaries
uv run python -m iex_lake.cli bronze era5                                 # needs ADM1 bounds from the previous step
uv run python -m iex_lake.cli bronze gfs --plan manifests/gfs_plan.json   # same runs/steps as submitted
uv run python -m iex_lake.cli verify             # re-hash objects, check coverage
uv run python -m iex_lake.cli manifest compare   # local Bronze vs the tracked manifests/bronze_manifest.jsonl
uv run python -m iex_lake.cli silver iex         # -> data/silver/iex/
uv run python -m iex_lake.cli silver weather     # -> data/silver/weather/
uv run python -m iex_lake.cli gold               # -> data/gold/ (+ docs/gold_feature_registry.json)
uv run python -m iex_lake.cli validate           # 31 end-to-end checks -> docs/m6_validation_report.json
```

**Notes:**
- **Reusing Bronze:** Bronze commands skip every logical key that is already stored, with no network request.
  `bronze boundaries` always re-fetches its two small metadata files, so any change upstream is visible. Add
  `--refresh` to re-download and record `unchanged` or `revised` events.
- **Comparing a rebuild:** `manifest compare` reports `byte_identical`, `data_identical_only` (ERA5 responses
  that differ only in `generationtime_ms`) and `missing_or_different`. An IEX rebuild today returns the API's
  current state. If IEX has revised values, a new version is recorded, not hidden.
- **Other commands:**
  - `summary` (counts and sizes);
  - `gfs-plan` (re-surveys S3 upload times and writes `data/bronze/plans/gfs_plan.json`; it is not needed to
    reproduce, because the tracked plan is used);
  - `manifest export` (rewrites `manifests/`).
- [`scripts/export_artifacts.py`](scripts/export_artifacts.py) regenerates `artifacts/`.

## Data sources and licensing

| Source | Purpose | Access | Coverage and units | Provenance kept | Known limitations |
|---|---|---|---|---|---|
| **IEX** website backing API: `https://www.iexindia.com/api/v1/dam/market-snapshot`, `/dam/area-price` (`interval=ONE_FOURTH_HOUR`) | Target and market history | HTTP GET, 15 JSON responses | 90 days; MCP in Rs/MWh; MCV, bids and FSV in MW as an average over each 15-min block (verified against the daily MWh totals); 13 bid areas | Raw JSON, URL, parameters, hash, retrieval time | Undocumented, not an official bulk product. Values are the 2026-11-28 state, not the original publications. Publication times are unknown. |
| **NOAA GFS 0.25°** on AWS (`https://noaa-gfs-bdp-pds.s3.amazonaws.com`) | Archived forecasts (features) | `.idx` byte ranges → HTTP range GET of single GRIB2 messages | 8 runs, 26 steps each; 2 m TMP/DPT/RH, 10 m and 100 m U/V; K, %, m s⁻¹ | Exact message bytes, S3 key, byte range, `.idx` line, ETag, S3 `Last-Modified` | Availability = AWS upload time (upper bound), not NCEP publication time |
| **ERA5** via **Open-Meteo** archive API (`https://archive-api.open-meteo.com/v1/archive`, `models=era5`, `cell_selection=nearest`) | Reanalysis (diagnostic only) | HTTP GET, 270 lattice points in 5 chunked requests | 192 h; °C, %, km/h (converted to m/s) | Raw JSON, parameters, coordinate check, data hash excluding volatile fields | Intermediary processing can't be verified; wind speed only (no u/v) |
| **geoBoundaries** gbOpen IND ADM1 (`IND-ADM1-93758946`) and ADM2 (`IND-ADM2-76128533`) | State and district boundaries | API metadata → snapshot GeoJSON (commit hash in the URL) | CRS84 / WGS84 | Metadata JSON, snapshot GeoJSON, IDs | ADM1 labelled 2011 but includes post-2019 units; ADM2 has 735 features vs 736 in its metadata; different producers and vintages |

**Licensing and attribution.** This repository does **not** grant any rights over third-party data, and it has no
blanket licence covering data.

| Source | Terms | Status |
|---|---|---|
| IEX | The API's terms of use were **not reviewed** | Redistribution rights are **unresolved**. No raw or derived IEX data is committed. |
| Open-Meteo | Free API for **non-commercial use only**; data CC BY 4.0. ERA5 is credited to the Copernicus Climate Change Service (C3S) under its own licence | It is **not established** that a hiring take-home qualifies as non-commercial use; that remains an open question for the submitter. ERA5 values are not committed. |
| NOAA GFS | Open data (NOAA Open Data Dissemination); NOAA asks for attribution | GFS metadata is included in `artifacts/`. |
| geoBoundaries | ADM1: CC BY 2.5 IN (source: DataMeet). ADM2: ODbL 1.0 (source: Pathways Data / lgdirectory.gov.in), which is share-alike for derived databases | Geometries and grid-to-district weights are not committed. |

`data/` (Bronze, Silver and Gold) is excluded from Git. Reviewers with legitimate access can rebuild it exactly
using the Quick start. The tracked manifest pins every object by URL, parameters and SHA-256.

## Data model

Full schemas are in [`artifacts/schemas/`](artifacts/schemas/) and in the milestone docs.

| Table | Grain / unique key | Rows |
|---|---|---|
| `silver/iex/national_interval` | (delivery_date, interval_no) | 8,640 |
| `silver/iex/area_interval` | (delivery_date, interval_no, bid_area) | 112,320 |
| `silver/iex/*_history` | (bronze_logical_key, bronze_version, source_record_index) | every parsed row of every Bronze version |
| `silver/iex/daily_reconciliation` | (delivery_date, metric) | 540 |
| `silver/weather/gfs_message` | one row per GRIB2 record (run, step, variable) | 1,472 |
| `silver/weather/gfs_grid_hourly` | (model, init_utc, valid_utc, cell_id) | 56,160 |
| `silver/weather/era5_grid_hourly` | (valid_utc, cell_id) | 51,840 |
| `silver/weather/grid_district_weight` | (district_id, cell_id) | 193 |
| `silver/weather/district_hourly` / `state_hourly` | (model, init, weighting, valid_utc, district or state) | 16,000 / 2,400 |
| `gold/dam_interval_gold` | (delivery_date, interval_no) | 8,640 × 87 |
| `gold/gfs_run_selection` | (delivery_date, init_utc) | 24 |
| `gold/gold_weather_lineage` | (delivery_date, init_utc, valid_utc, record) | 1,225 |

**How the layers relate:**
- Gold `target_*` columns point to the Silver national row and its Bronze object (`target_source_file_id`,
  `target_bronze_sha256`).
- Gold `wx_gfs_init_utc` and `wx_gfs_valid_utc` join to `gold_weather_lineage`, then to `gfs_message`, then to the
  Bronze GRIB2 objects.

All 87 Gold columns are listed in [`docs/gold_feature_registry.json`](docs/gold_feature_registry.json).

## Point-in-time correctness

- **Cutoff:** 10:00 IST on D−1 (04:30Z) for all 96 intervals of delivery day D. This is a **design assumption**.
  The DAM timeline (bids 10:00–12:00 IST, results ~13:00–15:00 IST on D−1) comes from secondary sources and
  could not be verified from an authoritative IEX document. Each row carries `cutoff_is_assumption = true`.
- **GFS run selection:** a run is eligible for day D when all of these hold:
  - it was initialised at or before the cutoff;
  - all 175 required GRIB2 records are present (25 hours × 7 variables) and pass the decoding checks;
  - all 3 state summaries are complete;
  - the **maximum AWS S3 `Last-Modified` over those records** is at or before the cutoff.

  The latest eligible initialisation is selected, and earlier eligible runs remain as fallbacks. With no
  eligible run, the weather features stay null with a reason. One run is used per day, never mixed. On
  2026-09-06 both overlapping runs were eligible: 00Z 09-05 (uploaded 29 min before the cutoff) was selected
  over 18Z 09-04 (see [`artifacts/gfs_run_selection.csv`](artifacts/gfs_run_selection.csv)).
- **Alignment:** each 15-min interval uses the hourly value at `floor(interval_start_utc, 1 h)`. Because IST is
  UTC+5:30, 00:00 IST (18:30Z) uses 18Z of the previous UTC day, and 23:45 IST uses 18Z of the same day, so
  each day needs 25 hourly values. There is no interpolation and no forward-fill.
- **Strict vs assumption-based features:**
  - The strict allowlist (22) holds calendar features, the 15 GFS state features, lead time and an availability
    flag. Each is deterministic or backed by a recorded source timestamp at or before the cutoff. "Strict" is
    still **conditional on the assumed cutoff**.
  - The assumption-based allowlist adds 9 market-history features: same-block MCP/MCV at 1 and 7 days, a 7-day
    mean, and D−1 daily mean/min/max. They are valid only under the assumption that **results for delivery
    day X are public by X−1 15:00 IST**. IEX publication times are unknown and the data is a current
    snapshot, so these features are excluded from the strict list. Lags are looked up by timestamp; a source
    day is used only if its assumed publication time is at or before the cutoff; rolling statistics are null
    unless every observation is eligible.
- **Excluded from all model inputs** (kept only as `retro_*` / `target_*` columns):
  - target-interval MCP, MCV, bids and congestion;
  - area prices;
  - final scheduled volume (back-filled at T+2);
  - ERA5 (reanalysis, available only after the fact);
  - quality flags derived from the target.

  Tests change these values and confirm no allowlisted feature changes. A forecast run uploaded after the
  cutoff cannot change strict features either.

## Spatial methodology

- **Cells:**
  - Each GFS/ERA5 point is treated as the centre of a 0.25° × 0.25° footprint.
  - The ERA5 request lattice is exactly the GFS grid (0 coordinate mismatches).
  - The Kochi lookup uses the cell whose footprint contains the point.
- **Weights:**
  - Cell footprints are intersected with district polygons in an equal-area projection (Albers, standard
    parallels 12° N and 28° N). Areas agree with geodesic areas to about 2×10⁻⁷.
  - District weights are each cell's share of the district's area, and they sum to 1.
  - State weights come from the area of each cell inside the state's districts. A state value is therefore
    **not** a plain mean of district means.
- **Districts:** 20 districts are assigned to states by more than 50% overlap with the ADM1 polygon. Each state
  built from its districts matches the ADM1 polygon with IoU 0.981–0.989.
- **Few or no cell centres:** South District (Sikkim) contains no cell centre. Its value comes from the area
  weights of the 6 cells that intersect it, and it is flagged `low_spatial_support`.
- **Coastal cells:** 18 mapped cells are water in the GFS land mask and carry up to 31% of a district's weight
  (Alappuzha).
  - An alternative `area_landmask` weighting drops them; this sensitivity analysis shifts Goa's state
    temperature by −0.23 °C on average.
  - Neither weighting removes sea influence from cells GFS classifies as land.
  - Gold uses the primary `area` weighting. The alternative stays in Silver.
- **Wind:** summaries keep both the mean of cell speeds and the speed of the mean u/v vector. The first is higher
  by 0.19 m/s on average for districts and 0.41 m/s for states.
- **Extending** to more variables, runs or states: [`docs/m4_weather_silver.md`](docs/m4_weather_silver.md) §8
  and [`docs/m5_gold.md`](docs/m5_gold.md) §12. New GFS runs are picked up automatically by the run selection;
  new variables need a config entry and a column mapping.
- **Kochi lookup** (9.9312 N, 76.2673 E, 2026-09-06 06:00Z): cell 10.00 N 76.25 E, 7.84 km from its centre,
  land. The two GFS runs give 29.11 / 29.17 °C, and ERA5 gives 28.1 °C. Values are traced to source files and
  byte ranges.

## Data quality findings

Anomalous source values are **kept as published and flagged**, never corrected or dropped.

- **National vs area price:** 492 uncongested intervals (6,396 area rows, 28 days, all from 2026-09-28) where all
  13 areas share one price that differs from the national MCP, by up to Rs 1,521.26/MWh. The cause is unexplained.
- **Cleared volume above sell bids:** 2026-10-19, block 33. MCV 11,771.00 MW against sell bids of 11,083.50 MW.
- **Price ceiling:** 3,680 of 8,640 intervals (42.6%) are at Rs 10,000/MWh, and 469 of the 672 weather-week
  intervals are.
- **Final scheduled volume ≠ MCV:** 1,506 intervals on 30 days, consistent with the T+2 back-fill. FSV is
  retrospective only.
- **Coastal weighting sensitivity:** see Spatial methodology.
- **Boundary metadata:** the ADM1 vintage label contradicts its content; ADM2 has 735 vs 736 features; Mahe
  (Puducherry) lies 12% inside the Kerala ADM1 polygon.
- **GFS vs ERA5:** at state level, GFS 2 m temperature is 0.7–1.25 °C lower than ERA5. This is reported as
  a difference, not a judgement of which source is correct.

## Limitations and trade-offs

- **IEX publication times:** historical IEX publication timestamps are unknown. The data is the 2026-11-28 API
  snapshot, not verified original publications. Revisions made before retrieval cannot be detected.
- **Assumed timing:** the market cutoff (10:00 IST D−1) and the publication policy for past-market features
  (X−1 15:00 IST) are assumptions. Strict features also depend on the cutoff.
- **GFS availability:** this is the AWS upload time, an upper bound, not NOAA/NCEP publication time.
  Selected runs cleared the cutoff by only 28–43 minutes.
- **ERA5:** received through Open-Meteo, whose processing can't be fully verified. Used only as a retrospective
  diagnostic.
- **Boundaries:** historical boundary vintages with the inconsistencies above. Sikkim's 4-district layout was not
  checked against a current official listing.
- **Geography:** three states with coastal or mountainous terrain do not represent national weather.
- **Sample size:** the 7 weather days are **7 daily forecast cases**, not necessarily statistically
  independent, and 70% of their prices sit at the ceiling. That is not enough to evaluate weather effects.
- **Calendar:** there are no holiday features (no verified calendar was collected).
- **Rebuilds:** downstream rebuilds are full rather than incremental (seconds at this size), and there is no
  "as-of" build from an earlier Bronze version.
- **Operational recovery:** the Bronze lock works within one process only, and a torn final manifest line after
  a crash needs manual repair (see [`docs/operations.md`](docs/operations.md)).
- **Licensing:** IEX terms were not reviewed; Open-Meteo is non-commercial; ADM2 is under ODbL. See
  [Data sources and licensing](#data-sources-and-licensing).
- **Assignment brief:** the original brief was used for the final compliance audit
  ([`docs/m6_validation.md`](docs/m6_validation.md) §1a). It is deliberately not committed.
- **Datasets not in Git:** Bronze, Silver and Gold, including the 8,640-row Gold table, are not committed (see
  licensing). The visible brief text does not specify a submission format for datasets. Reviewers rebuild with
  the Quick start, or receive the files separately if the submitter decides the terms allow it.

## Repository guide

| Path | Contents |
|---|---|
| [`docs/m1_source_feasibility.md`](docs/m1_source_feasibility.md) | Source investigation, DAM timeline evidence, option choice |
| [`docs/m2_bronze.md`](docs/m2_bronze.md) | Bronze design, GFS plan, idempotency evidence, reproduction (§8) |
| [`docs/m3_iex_silver.md`](docs/m3_iex_silver.md) | IEX Silver tables, rules, reconciliation, discrepancies |
| [`docs/m4_weather_silver.md`](docs/m4_weather_silver.md) | Weather grids, boundaries, spatial mapping, summaries, lookup |
| [`docs/m5_gold.md`](docs/m5_gold.md) | Gold spine, cutoff, run selection, features, allowlists, coverage |
| [`docs/m6_validation.md`](docs/m6_validation.md) | Requirement-to-evidence matrix, end-to-end validation, reproducibility, hygiene |
| [`docs/operations.md`](docs/operations.md) | Daily operation: implemented vs proposed |
| [`docs/gold_feature_registry.json`](docs/gold_feature_registry.json) | Machine-readable registry and allowlists |
| [`docs/m6_validation_report.json`](docs/m6_validation_report.json) | 31 end-to-end checks with evidence |
| [`artifacts/`](artifacts/) | Schemas, aggregate quality reports, GFS run selection |
| [`manifests/`](manifests/) | Tracked Bronze manifest, failures log, executed GFS plan |
| [`src/iex_lake/`](src/iex_lake/) | `bronze.py`, `http.py`, `sources/` (ingestion); `silver_iex.py`, `silver_weather.py`, `spatial.py`; `gold.py`; `validate.py`; `cli.py`; `config.py` (approved windows and cutoff) |
| [`tests/`](tests/) | 87 tests (synthetic fixtures, plus one real-data test) |
| [`CLAUDE.md`](CLAUDE.md) | Project instructions and approved decisions |
