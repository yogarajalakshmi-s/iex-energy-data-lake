# M4 — Weather and Spatial Silver

Status: **approved.** Built 2026-11-28 from Bronze (no new downloads).

```bash
PYTHONPATH=src uv run python -m iex_lake.cli silver weather   # -> data/silver/weather/*.parquet,
                                                              #    weather_dq_report.json, lookup_kochi.json
```

Code: `src/iex_lake/silver_weather.py` (grids, summaries, lookup, checks), `src/iex_lake/spatial.py`
(boundaries, cell footprints, weights). Tests: `tests/test_silver_weather.py`. New dependencies:
`eccodes` + `eccodeslib` (ECMWF's GRIB decoder with its binary library as a wheel), `shapely`, `pyproj`.
Two consecutive builds produced byte-identical outputs (all 15 files, SHA-256 checked). A build takes about 15 s.

## 1. Weather grid tables

| Table | Grain / unique key | Rows |
|---|---|---|
| `gfs_grid_hourly` | (model, init_utc, valid_utc, cell_id); `step_h` = valid − init | 56,160 = 8 runs × 26 steps × 270 cells |
| `gfs_message` | one decoded GRIB2 message: (init_utc, step_h, column) | 1,472 |
| `gfs_static` | (init_utc, cell_id): `lsm` (0/1), `orog_m` | 2,160 |
| `era5_grid_hourly` | (valid_utc, cell_id) | 51,840 = 192 h × 270 cells |

**Cells.** There are 270 grid points: the union of the ERA5 lattice requested in M2, i.e. every 0.25° cell intersecting
a state's bounding box. The same points are cut from every GFS message, so GFS and ERA5 share identical
cell ids (`"10.00_76.25"` = lat_lon). 118 of them intersect a district and carry weights.

**GFS (native GRIB2).** Each stored message is decoded with ecCodes and checked against what the manifest says
it is. All 1,472 messages pass every check:
- `regular_ll`, 1440×721, first point 90N 0E, increments 0.25°, north→south scan, no bitmap.
- GRIB shortName / typeOfLevel / level / units: `2t` K, `2d` K, `2r` %, `10u`/`10v` m s⁻¹ at 10 m, and
  `u`/`v` m s⁻¹ at 100 m (ecCodes' generic name for NCEP 100 m winds). Static fields: `lsm` (0–1), `orog` m.
- GRIB init/valid/forecastTime equal the manifest's init/valid/step, and valid − init = step.
- The flat-index extraction matches ecCodes' own nearest-point search for all 270 cells.

Original columns keep source units (`tmp2m_k`, `dpt2m_k`, `rh2m_pct`, `ugrd10m_ms`, `vgrd10m_ms`,
`ugrd100m_ms`, `vgrd100m_ms`). Standardised columns: `t2m_c`, `d2m_c` (K − 273.15), `u10m_ms`…`v100m_ms`
(components, unchanged), `wind10m_speed_ms`, `wind100m_speed_ms` (√(u² + v²)).

`availability_ts_utc` is the latest S3 `Last-Modified` of a step's 7 messages
(`aws_s3_last_modified_upper_bound`); publication time stays unknown. `gfs_message` keeps, per message,
`source_file_id`, SHA-256, S3 object key, byte range, idx line, ETag, retrieval time and GRIB keys.

**ERA5 (intermediary JSON).** `dataset_kind = reanalysis_via_open_meteo_api` and
`role = retrospective_observation_not_a_feature`. These distinguish it from GFS (`forecast_native_grib2`).
- Original values and units: `*_orig` in °C, %, km/h. Standardised: °C, %, m/s (km/h ÷ 3.6).
- Requested lattice point, returned coordinates and returned elevation are all kept. The request parameters
  were `cell_selection=nearest` and `elevation=nan`.
- Each chunk has 3 Bronze versions (the original + 2 refreshes). The latest is used; data hashes are
  identical across all versions (`data_identical_across_versions = true`).
- ERA5 here provides wind **speed only** (no components), so ERA5 summaries cannot compute vector means.

**Timestamps.** `valid_utc` is tz-aware UTC and `valid_ist` is Asia/Kolkata. Hourly values sit at :00 UTC,
which is :30 IST; 18:30Z equals 00:00 IST the next day (tested). Hourly-to-15-minute alignment is left for Gold.

**Neither grid is the model's native grid.** GFS 0.25° pgrb2 is NCEP's post-processed lat-lon product, and
ERA5 0.25° is ECMWF's standard regular-grid distribution. Values are treated as cell values on those
distribution grids.

## 2. Boundaries

| Table | Grain | Rows |
|---|---|---|
| `district_boundary` | `district_id` = geoBoundaries `shapeID` (stable within boundaryID `IND-ADM2-76128533`, snapshot `1c423398df24`) | 20 |
| `state_boundary` | (state, method ∈ {`adm1_independent`, `district_union`}) | 6 |
| `state_boundary_comparison` | state | 3 |
| `district_state_assignment` | every ADM2 district touching a selected ADM1 state, with overlap fraction | 29 |

Every table records boundary ID, source, licence, year represented, CRS (`OGC CRS84`), Bronze
`source_file_id` and the WKB geometry. All 20 districts and 3 ADM1 states are valid geometries.
Invalid ones would be repaired with `make_valid` and flagged, as the tests show.

**State membership.** ADM2 has no parent-state field, so each district is assigned to the ADM1 state that holds
more than 50% of its area. All assigned districts sit 97.98–100% inside their state. The rest are below 13%:
- Mahe (Puducherry) is 12.0% inside the ADM1 Kerala polygon.
- Other neighbours are at most 1.6%, and are boundary slivers.

Result: Kerala 14 districts, Sikkim 4 (East, North, South, West), Goa 2.

**District union vs independent ADM1** (equal-area km²):

| State | Union | ADM1 | Union only | ADM1 only | IoU | Area diff |
|---|---|---|---|---|---|---|
| Kerala | 38,910.9 | 38,809.8 | 259.1 | 158.1 | 0.989 | +0.26% |
| Sikkim | 7,145.9 | 7,105.9 | 78.3 | 38.3 | 0.984 | +0.56% |
| Goa | 3,643.3 | 3,621.5 | 45.3 | 23.6 | 0.981 | +0.60% |

The districts do not overlap each other (union area = sum of district areas). State aggregation uses the
**district union**, so state and district summaries come from the same polygons. ADM1 is kept for comparison only.

**Historical divisions.** These are boundary vintages, not current administration.
- ADM2 is labelled 2021 (LGD-derived). It shows Sikkim's four older districts; later reorganisation, if any,
  is not reflected or checked here.
- ADM2 contains 735 features, although its metadata says `admUnitCount` 736.
- ADM1 metadata says 2011 (DataMeet), yet it contains *Ladakh* and *Dadra and Nagar Haveli and Daman and Diu*.
  Those units date from 2019–2020, so the "year represented" label understates the contents.

## 3. Spatial mapping

**Footprints.** Each grid point is the centre of a 0.25° × 0.25° cell. Edges are densified (every 0.01°) and
projected to Albers equal-area for India (WGS84, standard parallels 12°N/28°N, central meridian 80°E).
- Cell and district areas agree with geodesic (ellipsoidal) areas to within 2×10⁻⁷ relative.
- A cell is about 760 km² near 10°N, not "0.0625 square degrees".

**`grid_district_weight`** has one row per (cell_id, district_id) with intersection > 0; there are 193 rows over 118 cells.

| Column | Meaning |
|---|---|
| `intersection_km2`, `cell_fraction_in_district` | equal-area overlap |
| `w_area` | intersection / Σ intersections of the district; sums to 1 per district |
| `w_area_landmask` | the same, but only cells with GFS `lsm = 1`, renormalised. If a district had none, it falls back to `w_area` with `landmask_fallback = true` (no district needed this) |
| `centre_in_district` | grid centre inside the polygon |
| `cell_fraction_in_india_districts` | share of the cell inside any Indian district polygon nearby |
| `partial_cell`, `cell_class` | `interior`; `coastal_mixed` (Kerala/Goa: the rest is sea); `border_mixed` (Sikkim: the rest is Nepal/China/Bhutan) |
| `gfs_lsm` | GFS land-sea mask, identical across all 8 runs (checked) |

**`grid_state_weight`** (118 rows) sums district intersections per cell and normalises per state. That is the
area of cell ∩ district union, normalised.

**Coastal handling.**
- Of the mapped cells, 66 are interior, 35 coastal_mixed and 17 border_mixed.
- 18 of the coastal cells are water (`lsm = 0`) in GFS, yet still overlap land districts. These carry up to
  31% of a district's area weight: Alappuzha 0.31, South Goa 0.19, Kozhikode 0.15, North Goa 0.14, Kollam 0.13.
- `area` weighting keeps them. `area_landmask` weighting drops them.
- This only removes cells the model treats as water. A land cell on the coast still holds a value
  representing the whole cell, sea included. **Neither weighting removes marine influence from mixed cells.**

**Sparse districts** (`district_coverage`):
- Every district is fully covered by intersecting cells (coverage fraction 1.0).
- South District (Sikkim) has **no cell centre** inside it. It gets values from the 6 cells that intersect it,
  with effective n = 3.4 and the largest weight 0.44. It is flagged `no_cell_centre` and `low_spatial_support`.
- The smallest effective cell counts are East District 2.5, West District 3.3, South District 3.4 and
  Alappuzha 3.9 (effective n = 1/Σw²).
- No value is invented. If a cell value were missing, its weight would be dropped, the rest renormalised
  and `weight_coverage < 1` reported. If every cell were missing, the result would be null (tested).

## 4. Hourly summaries

| Table | Grain | Rows |
|---|---|---|
| `district_hourly` | (model, init_utc, valid_utc, district_id, weighting) | 16,000 |
| `state_hourly` | (model, init_utc, valid_utc, state, weighting) | 2,400 |

- **GFS:** 208 run-steps × 20 districts × 2 weightings = 8,320 district rows. Every run keeps its own series,
  with `init_utc`, `step_h` and `availability_ts_utc`; overlapping forecasts are not merged.
- **ERA5:** 192 h × 20 × 2 = 7,680 rows. `init_utc` is null and `valid_utc` is the retrospective observation time.
- **Units:** °C, %, m/s. `valid_ist` and `valid_date_ist` are included.
- **Weights:** state values are computed from cell values with **state weights**. This equals the
  area-weighted mean of district means (tested). It is not the plain mean of district means.
- **Wind:** `wind*_speed_mean_ms` is the weighted mean of per-cell speeds. GFS also has the weighted mean
  components (`u*_mean_ms`, `v*_mean_ms`) and their magnitude, `wind*_vector_mean_speed_ms`.
  - The vector magnitude is ≤ the mean speed, and equal only when all directions agree.
  - On this data, the 10 m mean speed exceeds the vector-mean speed by 0.19 m/s on average for districts
    (max 1.62) and 0.41 m/s for states (max 2.01).
  - Use the mean speed for wind-power-like quantities and the vector mean for net flow. ERA5 has only the mean speed.

Observed GFS (all runs) − ERA5 differences, state level, area weighting. These describe the data and are not
a validation of either source.

| State | Δt2m °C | Δd2m °C | ΔRH % | Δwind10 m/s | Δwind100 m/s |
|---|---|---|---|---|---|
| Kerala | −0.71 | −1.54 | −2.97 | −0.05 | +0.17 |
| Sikkim | −1.25 | −1.43 | −1.27 | +0.74 | +0.01 |
| Goa | −1.02 | −1.80 | −3.62 | −0.01 | +0.29 |

Effect of the land mask on state t2m (area_landmask − area): Goa −0.23 °C mean (range −0.54 to +0.46),
Kerala −0.07 °C, Sikkim 0 (no water cells).

## 5. Coordinate lookup (Kochi)

`data/silver/weather/lookup_kochi.json`, query 9.9312 N, 76.2673 E, valid 2026-09-06 06:00Z (11:30 IST):
- **Selected cell:** `10.00_76.25` (footprint 9.875–10.125 N, 76.125–76.375 E); 7.84 km from the cell
  centre (geodesic); GFS `lsm = 1`, orography 5 m. Rule: the cell whose footprint contains the point.
  Kochi is coastal, so this cell also contains sea.

| Source | Run / lead | t2m °C | d2m °C | RH % | wind10 m/s | wind100 m/s |
|---|---|---|---|---|---|---|
| GFS | 18z 09-04, +36 h (uploaded ≤ 21:46Z 09-04) | 29.11 | 23.41 | 72.4 | 3.87 | 4.68 |
| GFS | 00z 09-05, +30 h | 29.17 | 23.25 | 71.6 | 4.13 | 4.86 |
| ERA5 (retrospective) | — | 28.1 | 23.9 | 78 | 3.42 (12.3 km/h) | 3.83 (13.8 km/h) |

The JSON also contains the original GRIB values (K, m s⁻¹ u/v), the 7 `source_file_id`s, S3 keys and byte
ranges per GFS run, and the ERA5 `source_file_id` and version. Other points:
`silver_weather.lookup(lat, lon, valid_utc, …)`.

## 6. Validation (`weather_dq_report.json`, real data)

| Check | Result |
|---|---|
| Variables and heights | GFS 2t/2d/2r at 2 m, 10u/10v at 10 m, u/v at 100 m; ERA5 t2m, dew point, RH, wind 10 m and 100 m |
| GRIB message checks | 1,472 / 1,472 pass |
| Report summary (`validation`) | **0 failed validation checks** (violated rules, severity `error`). **2 warnings** (data kept and flagged: 18 mapped cells are water in the GFS land mask; South District has no cell centre) and **6 documented limitations** (§7). Zero failed checks does not mean the data has no caveats. (Earlier wording, "0 issues", conflated these; corrected in M5.) |
| Missing values | GFS 0, ERA5 0, summaries 0; minimum weight coverage 1.0 |
| Unique keys | GFS (model, init, valid, cell) and ERA5 (valid, cell): unique |
| Lead time | valid − init = step for all rows |
| Hourly coverage | all 7 IST delivery days: 24/24 in-window hours from the primary run, plus the bracketing hours (18Z, 19Z); ERA5 24/24 per day; 192 contiguous ERA5 hours |
| Overlapping runs | 18z 09-04 and 00z 09-05 share 26 valid hours; consecutive primaries share 2 (18Z, 19Z); 36 valid hours have ≥ 2 runs |
| Weights | per district and per state, `w_area` and `w_area_landmask` sum to 1 (±2×10⁻¹⁶) |
| Spatial | coverage 1.0 for all districts; 1 district without a centre (South District, Sikkim); 0 land-mask fallbacks |

Tests (`tests/test_silver_weather.py`, 14) run on synthetic GRIB2 messages generated with ecCodes and on
small polygons. They cover: variable, height and unit checks; a wrong-level message flagged; flat index vs
ecCodes nearest point; two overlapping runs kept separate; lead consistency; √(u² + v²); K→°C and km/h→m/s;
UTC→IST; availability = latest upload; ERA5 nulls kept; equal-area vs geodesic area; invalid geometry
repaired and flagged; district union vs ADM1; weight normalisation; a district with no centre; coastal
classification; land-mask exclusion and fallback; weighted district and state means (state ≠ plain mean of
districts); vector vs scalar wind; missing-value renormalisation and null; determinism; lookup.
Full suite at M4: **59 passed** (87 at M6).

## 7. Limitations

- GFS availability is an AWS upload upper bound, not NCEP publication; margins to the provisional cutoff are 28–41 min (M2).
- ERA5 comes through Open-Meteo. Coordinates match, but other processing cannot be verified. It has wind
  speed only, and it is retrospective, never a feature.
- The GFS land mask is binary at 0.25°. It does not give the land fraction of a cell, and the area-landmask
  weighting is only as good as that mask.
- Mixed coastal and border cells carry sea or foreign-territory influence in their values. No weighting removes that.
- Boundaries are historical vintages with the label inconsistencies noted above. District identifiers are
  stable only within the pinned geoBoundaries release.
- Hourly values are instants at :00 UTC. Mapping them to 15-minute IST intervals, and choosing runs by cutoff,
  is M5 work.

## 8. Extending

- **More GFS variables:** add the (idx variable, level) to `config.GFS_FIELDS`, then add a row to
  `silver_weather.GFS_VARS` with the column, expected shortName, level and units. Bronze fetches only the new
  messages; Silver re-decodes everything.
- **More runs:** add them to the GFS plan; the grain already carries `init_utc`.
- **More ERA5 variables:** extend `config.ERA5_VARIABLES` and `ERA5_ORIG`. This is a new Bronze request, so
  new versions are recorded.
- **More states:** add them to `config.STATES`. The lattice, district assignment and weights are all derived
  from the boundaries.
