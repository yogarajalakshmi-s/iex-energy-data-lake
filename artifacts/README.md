# Reviewer artifacts

Small outputs you can read without downloading the ~1.27 GB Bronze dataset. They are generated from the local
build by `scripts/export_artifacts.py`, and every value comes from the real run of 2026-11-28/29.

| File | Contents |
|---|---|
| `schemas/silver_iex.json`, `schemas/silver_weather.json`, `schemas/gold.json` | Column names and types of every Silver table and the Gold table |
| `quality/silver_iex_quality.json` | IEX Silver row counts, checks and issue counts (aggregates only) |
| `quality/silver_weather_quality.json` | Weather and spatial checks, coverage, weight sums, boundary comparison statistics, validation summary (failed checks, warnings, limitations) |
| `quality/gold_quality.json` | Gold row and column counts, null counts per column, weather coverage, selected and candidate GFS runs, the 21 Gold checks |
| `gfs_run_selection.csv` | Every (delivery day, collected GFS run) candidate, with its init time, AWS upload-based availability, margin to the cutoff and selection status |

The following are tracked elsewhere:

| File | Contents |
|---|---|
| `../docs/gold_feature_registry.json` | Role, type, unit, derivation, lineage and availability policy of all 87 Gold columns, plus the strict (22) and assumption-based (31) feature allowlists |
| `../docs/m6_validation_report.json` | 31 end-to-end checks with evidence |
| `../docs/m6_validation.md` | Requirement-to-evidence matrix |
| `../manifests/bronze_manifest.jsonl` | Every Bronze retrieval event: URL, request parameters, SHA-256 and size |

**Aggregate vs row-level:** the `quality/` files contain only aggregate statistics: counts, check results,
null counts, and minimum/maximum differences. They hold no row-level market, weather or boundary values; the
only per-row content is GFS run metadata (in `gold_quality.json` and `gfs_run_selection.csv`): run times, AWS
upload times, coverage counts and status, with no weather values.

**Not included:** raw IEX responses or any row-level IEX-derived table (MCP, MCV, area prices), ERA5 values,
boundary geometries and grid-to-district weights. Their redistribution terms are unresolved or carry
conditions (see the README section "Data sources and licensing"). They can be rebuilt with the README
quick start.

**Attribution:**
- The GFS metadata comes from NOAA GFS through the NOAA Open Data Dissemination program on AWS.
- The boundary comparison statistics are derived from geoBoundaries IND ADM1 (DataMeet, CC BY 2.5 IN) and ADM2
  (ODbL 1.0).
