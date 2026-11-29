# M6 — Final validation and reproducibility

Status: **approved.** Audit performed 2026-11-29 on the real collected data.
No new downloads, no model, no new infrastructure.

```bash
PYTHONPATH=src uv run python -m iex_lake.cli validate   # -> docs/m6_validation_report.json (31 checks)
uv run pytest -q                                        # 87 tests (1 needs the real Silver tables, see §4)
```

`src/iex_lake/validate.py` re-derives key results from the layer below instead of trusting each layer's own
report:
- **Bronze:** all 1,714 objects are re-hashed.
- **Gold:** run availability and selection, weather values, and market lag 1 are recomputed from Silver.
- **Silver weather:** one state mean is recomputed from grid values × weights, and the Kochi lookup is re-run.

## 1. Requirement-to-evidence matrix

Requirements come from CLAUDE.md §3 and §5–§11, which restate the assignment. The **original assignment brief is
not in the repository** (row R1).

Status: **S** = satisfied, **P** = partially satisfied, **U** = unresolved. "V:" = check in
`docs/m6_validation_report.json`; "T:" = test.

### Setup and Part A — IEX

| # | Requirement | Implementation | Output | Evidence | Status | Limitation |
|---|---|---|---|---|---|---|
| R1 | Preserve the original assignment brief (M0) | — | — | Brief supplied 2026-11-29 and audited in §1a; not committed, at the submitter's instruction | W | Waived by the submitter; the supplied text was truncated mid-sentence in the Interview 1 section |
| R2 | 90 consecutive delivery days, national DAM | `sources/iex.py`, `silver_iex.build` | `national_interval` | V: national_90_days_8640_unique; T: test_silver_iex | S | — |
| R3 | MCP and MCV at 15-min, 96 per day, 8,640 | `silver_iex.national_rows`, `expected_calendar` | `national_interval` | V: national_90_days_8640_unique, mcp_mcv_present | S | — |
| R4 | Area-level data, areas identified | `silver_iex.area_rows` | `area_interval` (13 areas) | V: all_13_bid_areas_complete | S | — |
| R5 | Flag missing values, missing and duplicate intervals | `silver_iex.select`, `key_issues` | `dq_issues`, flags | T: duplicate/conflict/missing tests; real data: 0 found | S | — |
| R6 | Original units preserved, meaning verified | `silver_iex` (MW kept, MWh derived) | `mcv_mw`, `mcv_mwh` | V: daily_volume_and_price_reconciliation (540/540), mcv_mwh_is_mw_x_0_25 | S | — |
| R7 | Distinguish national DAM from other products | `sources/iex.py` (DAM endpoints only) | manifest `extra.product = DAM` | M1 doc | S | "Unconstrained" MCP semantics are secondary evidence |
| R8 | Unexplained national vs area price differences flagged, not corrected | `silver_iex.add_national_comparison` | `uncongested_price_mismatch` | 6,396 rows flagged (M3) | S | Cause unexplained |

### Part B — weather and spatial

| # | Requirement | Implementation | Output | Evidence | Status | Limitation |
|---|---|---|---|---|---|---|
| R9 | 7 consecutive days, 3 states | `config.WEATHER_*`, `STATES` | Silver weather | V: hourly_coverage_7_days | S | — |
| R10 | Hourly reanalysis | `sources/era5.py`, `silver_weather.build_era5` | `era5_grid_hourly` | V: era5_variables_present, no_missing_grid_values | S | Via Open-Meteo, so processing can't be fully verified; wind speed only (no u/v) |
| R11 | Archived forecasts from ≥ 2 distinct runs with overlapping valid hours | `sources/gfs.py`, `silver_weather.build_gfs` | `gfs_grid_hourly` (8 runs) | V: two_runs_overlap (26 shared hours) | S | — |
| R12 | 2 m temperature, dew point/RH, 10 m and 100 m wind | `GFS_VARS`, `ERA5_ORIG` | both grids | V: gfs_variables_heights_units | S | — |
| R13 | Model, init, availability, valid, lead, coordinates, resolution, original values and units, source refs | `build_gfs` | `gfs_message`, `gfs_grid_hourly` | T: test_silver_weather; V: run_selection_recomputed_independently | S | Availability is the AWS S3 Last-Modified time (upper bound), not NCEP publication |
| R14 | Versioned boundaries with source, release, CRS | `sources/boundaries.py`, `spatial.build_boundaries` | `district_boundary`, `state_boundary` | M4 §2; snapshot hash in the logical key | S | ADM1 labelled 2011 but contains post-2019 units; ADM2 735 vs 736 features; Sikkim district list may be outdated (not verified, M1) |
| R15 | District and state hourly summaries | `silver_weather.summaries` | `district_hourly`, `state_hourly` | V: summaries_complete_and_recomputable (20 districts, 3 states) | S | — |
| R16 | Explain grid-to-district assignment | `spatial.grid_weights` | `grid_district_weight` | M4 §3; V: weights_normalised | S | — |
| R17 | Coastal land/water cells | `cell_class`, `w_area_landmask` | weights | M4 §3; weather report warning | S | Binary land mask; sea influence not removed |
| R18 | Districts with few or no cell centres | `district_coverage` | `low_spatial_support` flag | V: geographic_coverage (South District) | S | — |
| R19 | Lat/lon lookup demo | `silver_weather.lookup` | `lookup_kochi.json` | V: kochi_lookup_reproducible | S | — |
| R20 | Document aggregation, coverage, limitations, extensibility | docs | m4 §4, §7, §8; m5 §12 | — | S | — |
| R21 | No interpolated point samples presented as grid cells | ERA5 lattice equals the GFS 0.25° grid | `era5_grid_hourly.dataset_kind` | 0 coordinate mismatches (M2) | P | Open-Meteo's internal sampling can't be verified |

### Architecture (Bronze and Silver)

| # | Requirement | Implementation | Output | Evidence | Status | Limitation |
|---|---|---|---|---|---|---|
| R22 | Immutable Bronze with full manifest fields | `bronze.BronzeStore` | `manifests/bronze_manifest.jsonl` | V: provenance_fields_complete, object_sha256_and_size_recomputed | S | — |
| R23 | Never overwrite; keep revisions; separate identical re-downloads | `BronzeStore.store`, `_write_immutable` | events new/unchanged/revised | V: revisions_preserved_and_classified (15 unchanged, 10 revised, all volatile-only); T: test_bronze | S | — |
| R24 | Retrieval ≠ publication time | manifest `publication_ts_status` | all records | IEX `unknown`; GFS availability kept separate | S | — |
| R25 | Silver: grain, keys, units, time zones, original values, provenance, flags, versions, deterministic selection | `silver_iex`, `silver_weather` | Silver tables, dq reports | m3 and m4 docs; byte-identical rebuilds (§4) | S | — |
| R26 | Keep reanalysis and forecasts distinguishable | separate tables, `dataset_kind` | — | ERA5 only appears as `retro_era5_*` in Gold | S | — |

### Gold, point-in-time correctness and leakage

| # | Requirement | Implementation | Output | Evidence | Status | Limitation |
|---|---|---|---|---|---|---|
| R27 | Gold: exactly 8,640 intervals from an independent calendar; nulls kept, never dropped | `gold.spine`, `attach_target` | `dam_interval_gold` | V: 8640_unique_intervals_equal_independent_calendar; T: test_spine_* | S | — |
| R28 | Distinguish target, features, retrospective, metadata | `gold.registry_entries` | `feature_registry.json` | V: allowlists_explicit_and_clean | S | — |
| R29 | Verify the DAM schedule from authoritative sources before setting the cutoff | — | — | Secondary evidence only (M1) | **U** | Cutoff 10:00 IST D−1 is a design assumption |
| R30 | Only information available before the cutoff | `evaluate_runs`, `market_features` | Gold | V: selected_runs_available_by_cutoff, market_lag1_recomputed_and_cutoff_eligible; T: leakage mutations | P | Strict features are conditional on the assumed cutoff; market history on assumption A1 |
| R31 | Forecast runs chosen by cutoff and availability, not latest download | `gold.evaluate_runs` | `gfs_run_selection` | V: run_selection_recomputed_independently; T: 9 selection tests | S | — |
| R32 | Unknown vs verified availability; assumed delays separated | `availability_basis`, `wx_gfs_availability_basis` | Gold | T: test_unknown_availability_is_not_eligible | S | — |
| R33 | Weather null outside the 7 days | `attach_weather` | Gold | V: weather_coverage_672_and_null_outside | S | — |
| R34 | Hourly-to-15-min alignment | `spine.weather_hour_utc` | Gold | V: weather_values_match_silver_at_floor_hour; T: midnight/day-end | S | — |
| R35 | No target MCP/MCV, no reanalysis as features | registry roles | allowlists | V: target_derived_flags_and_era5_excluded; T: test_allowlists_* | S | — |
| R36 | Unverifiable historical market data excluded from strict features | `feature_assumption` role | strict allowlist | V: allowlists_explicit_and_clean (no `mkt_` in strict) | S | — |
| R37 | Historical availability vs latest corrected data | `target_publication_ts_status`, docs | — | m3 §4, m5 §7 | P | IEX snapshot of 2026-11-28; original publications can't be reconstructed |
| R38 | Traceability of Gold weather to files and runs | `weather_lineage` | `gold_weather_lineage` | V: gold report check lineage_7_records_per_selected_hour; T: test_source_traceability | S | — |

### Data quality, tests and pipeline

| # | Requirement | Implementation | Output | Evidence | Status | Limitation |
|---|---|---|---|---|---|---|
| R39 | Required automated checks (CLAUDE.md §7 list) | tests + 3 dq reports + validator | — | 87 tests; 31 E2E checks | S | — |
| R40 | Idempotent ingestion | `has()` resume, content addressing | — | T: test_bronze; §4 re-run: 0 network calls, manifest unchanged | S | — |
| R41 | Revised-file detection | `store()` revised event | — | T: test_bronze; real ERA5 revisions | S | — |
| R42 | Safe retries after failures | `http.fetch`, `failures.jsonl` | — | T: test_http; 5 logged ERA5 400s (M2) | S | No lock across processes (§5) |
| R43 | Rebuild affected Gold records | full deterministic rebuild | — | §4 | P | Rebuilds everything (seconds), not only affected rows |
| R44 | Reproduce earlier dataset versions | Bronze versions, `_history` tables, tracked manifest | — | — | P | Silver and Gold always select the latest Bronze version; there is no option to build "as of" an earlier version |
| R45 | No anomalies silently removed | flags throughout | dq reports | m3 §3, m4 §6, m5 §10 | S | — |

### Definition of done and licensing

| # | Requirement | Implementation | Output | Evidence | Status | Limitation |
|---|---|---|---|---|---|---|
| R46 | Reproducible execution instructions | `README.md` (M7), docs m2 §8, m3–m6 | — | §4 fresh-copy run; README commands checked against the CLI (M7) | S | — |
| R47 | Known limitations stated | docs, dq reports `documented_limitations` | — | — | S | — |
| R48 | Licence and attribution of collected data | M1 §6 | — | — | **U** | IEX API terms unreviewed; Open-Meteo free tier is non-commercial (your call); ODbL share-alike for ADM2 |

**Totals (48 requirements): 40 satisfied, 5 partially satisfied, 2 unresolved, 1 waived** (W = R1, after the final audit; R46 satisfied since M7).
- Unresolved: R29 (no authoritative DAM timeline), R48 (licensing decisions).
- Partially satisfied: R21, R30, R37, R43, R44.
- "Satisfied" rows may still carry a documented limitation (e.g. R10, R13, R14).

## 1a. Compliance with the original assignment brief (final audit, 2026-11-29)

The brief was supplied by the submitter and is not committed. The supplied text ends mid-sentence in the
"What we'll discuss in Interview 1" section, so any later instructions (for example on submission format or
repository access) could not be checked.

Class: **M** = mandatory deliverable in the brief, **O** = optional or conditional in the brief, **I** = interview
preparation (no artifact required). Internal engineering requirements from CLAUDE.md, such as the strict and
assumption allowlists, cutoff policy, determinism and the E2E validator, are covered in §1 and go beyond the
brief.

| # | Brief requirement | Class | Evidence | Status | Note |
|---|---|---|---|---|---|
| B1 | MCP and MCV, 90 consecutive delivery days, national DAM | M | R2, R3; `national_interval` 8,640 rows | S | — |
| B2 | Area-level data for the same dates, each area identified | O (if available) | R4; 13 bid areas × 8,640 | S | — |
| B3 | Original 15-min intervals, 96/day, 8,640; each with MCP and MCV | M | R3; 0 missing MCP/MCV | S | — |
| B4 | Flag missing values and missing or duplicate intervals **in each series** | M | R5; national and per-area flags plus `dq_issues` | S | None found in the real data |
| B5 | Option 2: 7 consecutive days in the window; 3 states, one with a major coastal city and one small or hilly | M | R9; Kerala (Kochi), Sikkim (small, hilly), Goa (small) | S | — |
| B6 | Hourly gridded reanalysis and archived forecasts | M | R10, R11 | S | Reanalysis comes through Open-Meteo |
| B7 | ≥ 2 runs predicting some of the same hours; when each was issued, when available (if verifiable), valid hour | M | R11, R13; 8 runs, 18Z 09-04 and 00Z 09-05 share 26 hours | S | Availability is the AWS upload time (upper bound) |
| B8 | 2 m temperature, 2 m dew point/humidity, wind at 10 m and 100 m, for both datasets | M | R12 | S | ERA5 via Open-Meteo gives wind speed only; GFS gives u/v |
| B9 | Hourly summaries for each district and state | M | R15; 20 districts, 3 states | S | — |
| B10 | Example lookup at a latitude/longitude | M | R19; Kochi | S | — |
| B11 | Explain cell-to-district assignment and how summaries are calculated | M | M4 §3–4; README | S | — |
| B12 | Coastal land/water cells; districts with few or no centres | M | R17, R18 | S | Sea influence is not removed |
| B13 | Source and date of the district and state boundaries | M | R14; M4 §2; README | S | Vintage inconsistencies disclosed |
| B14 | Describe extension to more variables and runs | M | M4 §8, M5 §12; README | S | — |
| B15 | One data lake with Bronze, Silver and Gold (local files are enough) | M | README Architecture | S | — |
| B16 | Bronze: files as received, origin, retrieval time, keep both versions of revised files | M | R22, R23 | S | — |
| B17 | Silver: row meaning and unique keys; units and time zones; missing and overlapping records; trace to source file | M | R25; M3 §1–2, M4 §1 | S | — |
| B18 | Silver: reconstruct which version of the data was available at a given time | M | R44, R37; `_history` tables, manifest retrieval times, GFS availability times | P | Information is kept, but there is no "as-of" build. For IEX, only our retrieval times are known, not publication. |
| B19 | Gold: single table, one row per 15-min interval, 8,640 rows, for predicting national MCP | M | R27; `dam_interval_gold` 8,640 × 87 | S | Generated locally, not committed (licensing) |
| B20 | Gold: choose the columns and explain each one | M | `docs/gold_feature_registry.json` (87 entries), M5 §6–8 | S | — |
| B21 | Gold: align hourly data to 15-min rows and handle the remaining dates; explain both | M | M5 §5, §9; README | S | Floor to the UTC hour; nulls with reasons outside the 7 days |
| B22 | Review and understand the code; explain the design choices | I | Milestone docs, README | — | Submitter's responsibility |
| B23 | Interview 1 topics: DAM mechanics, MCP/MCV, publication timing, pre-auction information; sources and table design; daily updates, missing intervals, recovery | I | M1 §1.5–1.7, README, `docs/operations.md` | — | The DAM timeline is secondary evidence (R29) |

**Brief totals:** of the 21 deliverables (B1–B21), 20 are satisfied and 1 is partially satisfied (B18). No
mandatory deliverable is missing.

**Datasets not in Git:** the visible brief asks for a data lake built with "local files and tables" and a Gold
table. It does not require committing datasets. The Gold table exists locally (`data/gold/`) and can be rebuilt
from the tracked manifest. Whether to share it with reviewers separately is a licensing decision for the
submitter (R48).

## 2. End-to-end validation (real data)

`docs/m6_validation_report.json`: **31 / 31 checks passed.**

| Layer | Result |
|---|---|
| Bronze | 1,714 / 1,714 objects byte-identical to the tracked manifest; all re-hashed (1.27 GB) with size checked; manifest portable; provenance fields complete in all 1,729 events; events: 1,704 new, 15 unchanged (IEX refresh), 10 revised (ERA5). All 5 revised ERA5 keys are data-identical (only `generationtime_ms` differs). |
| Silver IEX | 8,640 unique national intervals over 90 days; 13 areas × 8,640; 0 missing MCP/MCV; 540/540 reconciliations OK (max diff 0.085 MWh, Rs 0.007); MWh = MW × 0.25 |
| Silver weather | 0 failed checks, 2 warnings, 6 limitations. 7 GFS records with the right heights and units (2 m K/%, 10 m and 100 m m/s); 24/24 hours per day for GFS and ERA5; 26 shared hours between 18Z 09-04 and 00Z 09-05; weights sum to 1 (2×10⁻¹⁶); 20 districts, 3 states; Kerala t2m recomputed from grid × weights matches to 10⁻¹⁴; Kochi lookup reproduced exactly |
| Gold | 8,640 × 87, matches the independent calendar; target = Silver MCP; 672 intervals with weather and nulls elsewhere; run selection recomputed independently matches all 7 days; minimum margin 27.9 min; weather = Silver at the floor hour; lag 1 recomputed by timestamp; D−1 assumed public 19 h before cutoff; allowlists 22 / 31 with no target, retrospective, metadata or ERA5 columns; tracked registry copy current |

## 3. Leakage audit

- **Allowlisted features each have a policy.**
  - The 22 strict features are deterministic calendar fields, or GFS values whose run availability (max S3
    Last-Modified over all 175 required records) is ≤ cutoff.
  - The 9 assumption-based features rely on A1 (results of day X public at X−1 15:00 IST).
  - **Both are conditional on the provisional cutoff.** The registry's `availability_policy` now states this.
- **Market history respects the cutoff.** Lag 1 was recomputed independently by timestamp and checked against
  the cutoff. The tightest source day (D−1) is assumed public 19 h before the cutoff.
- **Max upload over all required records** is tested: one late record makes the whole run late.
- **Incomplete or unavailable runs can't be selected.** Tested for: a missing record, missing state values, a
  failed GRIB check (new), init after cutoff, unknown availability, upload 1 s after the cutoff (new), and
  upload exactly at the cutoff, which is eligible (new). The independent recomputation agrees on the real data.
- **Target-derived flags and ERA5** are in no allowlist (validator plus tests).
- **Allowlists are explicit lists** in the registry, built from roles, not name prefixes. A new test asserts
  they contain no timestamp, string, lineage, version, index or reason columns.
- **Blind spots found in the mutation tests:**
  1. No test of the availability boundary at exactly the cutoff.
  2. No test that a failed GRIB message check blocks selection.
  3. No guard against numeric or timestamp metadata entering allowlists.
  4. The Silver ERA5 revision check compared only *recorded* data hashes. Versions 1–2 have none, so a
     substantive change could never have been flagged (a defect, see §8).

  All four are now covered: 4 new Gold tests and 1 new weather test (87 total).

## 4. Reproducibility

| Check | Result |
|---|---|
| A fresh copy contains code, `uv.lock`, manifests and docs | 38 tracked/trackable files copied to a temporary directory |
| Install from the lock file | `uv sync --frozen` succeeded; `import iex_lake` works **without** `PYTHONPATH` outside iCloud-synced folders |
| Tests without Bronze data | 86 passed, 1 skipped (`test_real_data_gold`: needs `data/silver/iex` and `data/silver/weather`) |
| Bronze reuse, no network | `bronze iex`, `bronze era5`, `bronze gfs --plan manifests/gfs_plan.json`: all keys skipped (15 / 5 / 1,472), manifest unchanged (1,729 events), no failures added |
| Manifest compare | 1,714 / 1,714 byte-identical |
| Rebuild in order (Silver IEX → Silver weather → Gold) in the fresh copy | Silver IEX (8 files), Silver weather (15) and Gold (5) files, plus the registry, are **byte-identical** to the originals; validator 31/31 |
| CLI commands | `summary`, `verify` (0 hash mismatches, 0 missing GFS records), `manifest compare`, `silver iex|weather`, `gold`, `validate` all ran. `gfs-plan` and `bronze boundaries` were not run because they always make network requests; `manifest export` was not run because it rewrites tracked files |
| Volatile vs substantive revisions | `manifest compare` matches ERA5 on `data_sha256_excl_volatile` when the reference records it (only 3rd versions); the validator recomputes it from every stored object |

**Real-data prerequisites:** the Bronze store under `data/bronze/` (rebuild with docs/m2_bronze.md §8, about
1.2 GB), then `silver iex`, `silver weather`, `gold`, and only then `validate` or the real-data test.

## 5. Operational reliability

| Concern | Current behaviour | Gap |
|---|---|---|
| Interrupted download / partial file | Body length is checked against Content-Length; objects are written to a temp file, fsynced, then atomically renamed; read-only after writing | Orphan `.tmp-*` files after a crash are not cleaned up (harmless, not in the manifest) |
| Failed requests | Bounded retries with exponential backoff; failures appended to `failures.jsonl`; the run continues | Failures are not retried automatically on the next run unless that key is still missing (it is: `has()` is false) |
| Duplicate ingestion | Content addressing plus `has()` skip; `--refresh` records `unchanged` | — |
| Source revisions | New hash gives a `revised` version; old objects kept; ERA5 volatile fields are separated | IEX revisions are visible only between our own retrievals |
| Restart / recovery | Resume skips completed logical keys; manifest appends are fsynced | A crash between writing an object and appending its manifest line leaves an unreferenced object (re-stored idempotently on resume); a torn last manifest line would need manual repair; the lock is in-process only, so two concurrent CLI runs are unsafe |
| Missing upstream data | GFS plan records ineligible or missing runs; `verify` reports missing records; Silver and Gold flag missing intervals and runs | — |
| Rebuilding downstream | Silver and Gold are pure, deterministic functions of their inputs and rebuild in seconds | No incremental or partial rebuild; no dependency tracking (run order is documented) |

## 6. Repository hygiene

| Item | Finding |
|---|---|
| Credentials / secrets | None in the 38 tracked or trackable files (pattern scan; no `.env` or key files) |
| Machine-specific paths | None. The only matches are the deliberate markers in `manifest.check_portable` and its test |
| Python caches | Not tracked (`__pycache__` removed from the index earlier; `.gitignore` covers it) |
| Raw data / large binaries | None tracked. `data/` is ignored; the largest tracked file is the manifest (2.9 MB) |
| Dependencies | 6 runtime (pandas, pyarrow, eccodes, eccodeslib, shapely, pyproj) plus pytest; all used. No DuckDB or GeoPandas (not needed) |
| Doc references | Every `src/`, `tests/`, `docs/`, `manifests/` path cited in the docs exists. Fixed `summary | verify` in m2 (it read like a shell pipe) |
| Licensing / attribution | See R48. NOAA asks for attribution; Open-Meteo data is CC BY 4.0, with ERA5 credited to Copernicus C3S; geoBoundaries is ODbL (ADM2, share-alike) and CC BY 2.5 IN (ADM1); **IEX terms are unreviewed** |

## 7. What a reviewer sees without the 1.2 GB download

Immediately after cloning, a reviewer has:
- all code and tests (86 run without data);
- `manifests/` (every Bronze object's URL, request, hash and size, the GFS plan and failures);
- docs m1–m6;
- `docs/gold_feature_registry.json`;
- `docs/m6_validation_report.json`.

**Small, redistributable artifacts** (recommended at M6; items 1–3 added in M7 under `artifacts/`; item 4 was not added):
1. The three dq reports as JSON (`dq_report.json`, `weather_dq_report.json`, `gold_dq_report.json`). They hold
   counts, schemas and checks, and only aggregate IEX statistics.
2. Schemas for all Silver and Gold tables (already inside the dq reports).
3. `gfs_run_selection` and `gold_weather_lineage` as CSV. These are GFS metadata only (NOAA, attribution).
4. `lookup_kochi.json` and a GFS-only sample of `state_hourly` (one run, about 78 rows), with NOAA attribution.

**Do not redistribute** the Bronze IEX JSON, or IEX-derived Silver/Gold rows (MCP, MCV, area prices): the IEX
API's terms are unreviewed. ERA5 values (Open-Meteo, non-commercial terms) and the ADM2-derived weights or
geometries (ODbL share-alike) also stay out, unless you decide the terms allow it.

## 8. Defects and limitations

**Blocking defects: none.**

**Defect found and fixed (non-blocking):** the Silver ERA5 revision check (`silver_weather.build_era5`) compared
only manifest-recorded data hashes, which exist for version 3 only. It now recomputes the hash from every stored
version. The real data is unaffected: all 5 revised keys are data-identical. A new test covers it.

**Documentation corrections:**
- **m5 §9:** the 7 days are "7 daily forecast cases, not necessarily statistically independent"; previously
  they were called "independent samples".
- **m5 §8 and the registry:** strict eligibility is conditional on the provisional cutoff.
- **m2:** the `summary | verify` wording; a note that ERA5 v1/v2 can only match byte-for-byte on a fresh rebuild.

**Non-blocking limitations, all documented:**
- The cutoff and the DAM timeline are assumptions.
- The IEX snapshot is not the original publications.
- GFS availability is an upper bound.
- ERA5 comes through Open-Meteo.
- Boundary vintages are inconsistent (ADM1 label; ADM2 735 vs 736 features; Sikkim districts not verified).
- 7 days and 3 states only.
- No holiday calendar.
- Rebuilds are full rather than incremental, and there is no "as-of" build.
- Licensing decisions (R48) and the missing assignment brief (R1) need your input.
