# M2 — Bronze ingestion

Status: **complete, awaiting approval before M3.** Run date: 2026-11-28.

## 1. How to run

```bash
uv sync                                            # Python 3.12; Bronze is stdlib-only, Silver adds pandas + pyarrow
uv run pytest -q                                   # all tests, no network
PYTHONPATH=src uv run python -m iex_lake.cli gfs-plan        # HEAD survey -> data/bronze/plans/gfs_plan.json
PYTHONPATH=src uv run python -m iex_lake.cli bronze all      # iex, boundaries, era5, gfs (resumable)
PYTHONPATH=src uv run python -m iex_lake.cli bronze iex --refresh   # re-fetch: records unchanged/revised
PYTHONPATH=src uv run python -m iex_lake.cli summary   # or: verify
```

`PYTHONPATH=src` works around a macOS issue on this machine (see §8). Tests set `pythonpath = ["src"]`.

## 2. Design

| Concern | Implementation (`src/iex_lake/bronze.py`, `http.py`) |
|---|---|
| Immutability | Objects are stored at `data/bronze/objects/<logical_key>/<sha256>.<ext>`. Writes go to a temp file, then fsync, then atomic `os.replace`, and the file is made read-only. An existing path is never rewritten; if its hash no longer matches, ingestion raises an error. |
| Manifest | `data/bronze/manifest.jsonl` is append-only, with one line per **retrieval event**. Fields: `retrieval_id, source_file_id, logical_key, version, event, source_organization, source_url, request, original_filename, local_path, retrieval_ts_utc, publication_ts_utc (+status), availability_ts_utc (+source), sha256, size_bytes, observation_start/end, http, extra`. |
| Revisions | Each logical key keeps an ordered list of distinct hashes. Events are `new` (first content), `unchanged` (identical re-download: event recorded, no new file) and `revised` (new content, new version, old version kept). |
| Publication vs retrieval | `publication_ts_utc` is NULL with status `unknown` for every source; none publishes a verifiable publication time. GFS has a separate `availability_ts_utc` taken from S3 `Last-Modified` (`aws_s3_last_modified_upper_bound`). |
| Retries | Bounded exponential backoff on 429, 5xx, network errors and truncated bodies (checked against Content-Length). Other 4xx responses fail immediately. |
| Failures | `data/bronze/failures.jsonl`. A failed key is never marked done, so the next run retries it. |
| Resume | Keys that already succeeded are skipped (0 requests). A crash between writing an object and appending the manifest is recovered on retry: the hash matches, so only the manifest event is added. |
| Validation at ingest | IEX: `statusCode == 200` and `data` is a list. GFS: HTTP 206, `GRIB` … `7777` markers, edition 2, declared length equals bytes received, exactly one idx match. ERA5: location count and **returned coordinates == requested lattice point** (tolerance 0.001°). GeoJSON must parse. |

## 3. Sources and what is preserved

| Source | Logical key pattern | Preserved |
|---|---|---|
| IEX DAM national 15-min + DAILY (unit check) | `iex_dam/market_snapshot/{interval}/20260827_20261124` | Raw JSON, full URL and params, HTTP headers |
| IEX 13 bid areas | `iex_dam/area_price/{A1…W3}/20260827_20261124` | Raw JSON per area |
| NOAA GFS 0.25° | `noaa_gfs_0p25/{YYYYMMDDHH}/f{step}/{VAR}_{level}` and `…/idx` | Exact GRIB2 message bytes; object key, byte range, idx line, idx file (as its own object), S3 `Last-Modified`, ETag, Content-Range, init/valid/step |
| ERA5 via Open-Meteo | `era5_open_meteo/{state}/20260906_20260912/chunkNN` | Raw JSON array, full request params (`models=era5`, `cell_selection=nearest`, one `elevation=nan` per location), lattice point list, coordinate check result, data hash excluding volatile fields |
| geoBoundaries IND ADM1/ADM2 | `geoboundaries/IND/{level}/metadata` and `…/{boundaryID}_{snapshot}` | API metadata JSON (re-fetched each run, so changes are visible) and snapshot GeoJSON (the URL contains the commit hash) |

## 4. Optimised GFS plan (executed)

Rule: for delivery day D, take the **latest** of [00z D-1, 18z D-2, 12z D-2, 06z D-2, 00z D-2] for which
*every* required step object has S3 `Last-Modified` ≤ cutoff (D-1 10:00 IST = D-1 04:30Z). Steps cover the
whole IST delivery day: valid 18Z D-1 to 19Z D, which is 26 hourly steps. The extra run is the run 6 h before the
first day's primary and covers the same valid hours.

| Delivery day | Primary run | Steps | Latest upload (from the actual downloads) | Cutoff | Eligible |
|---|---|---|---|---|---|
| 2026-09-06 | 00z 09-05 | f018–f043 | 04:00:51Z | 04:30Z | yes (29 min) |
| 2026-09-07 | 00z 09-06 | f018–f043 | 03:48:34Z | 04:30Z | yes (41 min) |
| 2026-09-08 | 00z 09-07 | f018–f043 | 04:01:16Z | 04:30Z | yes (29 min) |
| 2026-09-09 | 00z 09-08 | f018–f043 | 04:00:31Z | 04:30Z | yes (29 min) |
| 2026-09-10 | 00z 09-09 | f018–f043 | 04:00:35Z | 04:30Z | yes (32 min) |
| 2026-09-11 | 00z 09-10 | f018–f043 | 03:57:51Z | 04:30Z | yes (32 min) |
| 2026-09-12 | 00z 09-11 | f018–f043 | 04:02:06Z | 04:30Z | yes (28 min) |
| extra | 18z 09-04 | f024–f049 | 22:00:15Z | — | overlaps 09-06 primary on all 26 valid hours |

Requests: 208 HEAD (survey) + 1,680 GET (208 idx + 1,472 GRIB messages), against an estimate of 1,680.
Each step has 7 messages (TMP/DPT/RH at 2 m, UGRD/VGRD at 10 m and 100 m), plus `LAND` and `HGT` at the surface once per run.
Wind is kept as u/v. Speed = √(u² + v²) will be derived in Silver.

## 5. Results

| Source | Objects | Size | Coverage check (`verify`) |
|---|---|---|---|
| IEX | 15 | 7.75 MB | 8,640 national rows, 90 days × 96, 0 days ≠ 96; 13 area files |
| GFS | 1,680 (1,472 GRIB + 208 idx) | 1,155.75 MB | 8 runs, 0 of 1,472 planned messages missing; every message has an upload timestamp |
| ERA5 | 5 JSON (+10 refresh versions) | 2.26 MB per set | 270 lattice locations, 192 h each (2026-09-05 00Z … 09-12 23Z); 0 nulls in all 5 variables; 0 coordinate mismatches |
| geoBoundaries | 4 | 94.78 MB | ADM1 `IND-ADM1-93758946`, ADM2 `IND-ADM2-76128533`, snapshot `1c423398df24…` |
| Total | — | **≈1.2 GB** | 1,704 distinct objects, 0 hash mismatches on recomputation |

Decode spot check (outside the project, isolated cfgrib env): a stored `UGRD/VGRD 100 m` record of run
18z 09-04 f026 decodes to `u100`/`v100` in m s⁻¹ on a 721×1440 0.25° grid, valid 2026-09-05T20:00.
`LAND` decodes to `lsm` (0–1); the Goa cell 15.5 N 74.0 E = 1.0.

Units as received: IEX MCP Rs/MWh, MCV MW per 15-min block. ERA5 (Open-Meteo) °C, %, km/h. GFS K, %, m s⁻¹
(u/v). All will be standardised explicitly in Silver with the original values kept.

Failures: 5 entries in `failures.jsonl`, all from the first ERA5 attempt (HTTP 400: *"Parameter 'elevation'
must have the same number of elements as coordinates"*). The fix was one `nan` per location; the retry succeeded. GFS,
IEX and boundaries had 0 failures.

## 6. Idempotency and revision evidence (real data)

| Action | Result |
|---|---|
| `bronze gfs` re-run | `stored 0, skipped 1472, failed 0`: no requests sent |
| `bronze iex` re-run | 15/15 skipped |
| `bronze iex --refresh` (2026-11-28) | 15/15 `unchanged`: IEX bytes identical to the first fetch the same day |
| `bronze era5 --refresh` (×2) | 5/5 `revised` each time. **Values identical**; only Open-Meteo's `generationtime_ms` differs. Bronze keeps every byte-level version. A `data_sha256_excl_volatile` field (added from version 3 on) lets Silver tell metadata noise from data revisions. |

## 7. Limitations

- GFS `Last-Modified` is upload time to the AWS mirror, not NCEP publication time. It is an upper bound on
  availability on AWS. Margins to the cutoff are only 28–41 minutes. If the true cutoff were earlier, or if
  the availability evidence were judged insufficient, the 18z D-2 runs would be needed. Only one of them
  (09-04 18z) has been downloaded.
- ERA5 comes through an API intermediary (Open-Meteo), not as original ERA5 GRIB/NetCDF. Coordinates
  match the 0.25° lattice exactly and elevation downscaling is disabled. Whether Open-Meteo applies any other
  processing (e.g. its own regridding or rounding) cannot be verified from the response. ERA5 is
  retrospective only.
- The ERA5 lattice is the bounding-box superset (270 points); polygon intersection is done in Silver.
- Boundaries are historical vintages (ADM1 2011 DataMeet, ADM2 2021 LGD-derived) and do not claim to be
  current administrative divisions.
- IEX values are the API state at retrieval; the original D-1 publications cannot be reconstructed.
- Market coupling status and the official DAM timeline remain secondary-evidence only. Investigation is paused
  by instruction, and the 10:00 IST cutoff stays provisional.
- Storage came to 1.16 GB for GFS against a 0.8 GB estimate: messages average 779 KB, not the assumed ~0.5 MB.

## 8. Reproducing Bronze (added before M3)

`data/` is git-ignored. What is tracked instead is `manifests/`, a portable copy of the Bronze records:

| File | Content |
|---|---|
| `manifests/bronze_manifest.jsonl` | Byte copy of `data/bronze/manifest.jsonl`: every retrieval event with logical key, SHA-256, size, URL, full request parameters, retrieval/availability timestamps. `local_path` is relative to the Bronze root (`objects/...`, forward slashes); no absolute paths (checked by `manifest export`). |
| `manifests/bronze_failures.jsonl` | Failed attempts (the 5 ERA5 HTTP 400s). |
| `manifests/gfs_plan.json` | The executed GFS plan (runs, steps, surveyed upload times). |

Reconstruct on a clean checkout:

```bash
uv sync
export PYTHONPATH=src                       # see "import issue" below
uv run python -m iex_lake.cli bronze iex
uv run python -m iex_lake.cli bronze boundaries
uv run python -m iex_lake.cli bronze era5   # uses ADM1 bounds from the boundaries step
uv run python -m iex_lake.cli bronze gfs --plan manifests/gfs_plan.json   # same runs/steps, no re-survey
uv run python -m iex_lake.cli verify        # hashes + coverage
uv run python -m iex_lake.cli manifest compare   # rebuilt Bronze vs tracked manifest
```

`manifest compare` reports, per reference object, `byte_identical`, `data_identical_only` (ERA5 responses
whose only difference is Open-Meteo's `generationtime_ms`) or `missing_or_different`. On this machine:
1,714 / 1,714 byte-identical (1,704 first versions + 10 ERA5 refresh versions).

Expected differences on a rebuild elsewhere, which are recorded rather than hidden:
- ERA5: different `generationtime_ms` → new byte version, same data hash. Only the third ERA5 version of each
  chunk records `data_sha256_excl_volatile`, so on a fresh rebuild the 10 earlier reference versions can only
  match byte-for-byte; they will show as `missing_or_different` even when the data is unchanged (M6). The
  M6 validator recomputes the data hash from the stored objects: all 5 revised ERA5 keys are data-identical.
- IEX: the API returns its current state; if IEX has revised values, the rebuild records a `revised`
  version and Silver's `value_revised` check lists the changed values.
- GFS: S3 objects are immutable per run; the byte ranges are re-read from the `.idx` files.
- geoBoundaries: the GeoJSON is pinned by snapshot hash; the "current" metadata may move on.

After adding new Bronze events, run `manifest export` to refresh the tracked copy.

### Import issue (time-boxed investigation, 5 min)

`uv run python -c "import iex_lake"` fails with `No module named 'iex_lake'`. `python -v` shows
`Skipping hidden .pth file: .../_editable_impl_iex_lake.pth`: Python 3.12 deliberately skips `.pth` files
carrying the macOS `UF_HIDDEN` flag. The files carry `hidden` (one is also `compressed,dataless`, and a
duplicate `_editable_impl_iex_lake 2.pth` exists), the pattern produced by iCloud "Desktop & Documents"
sync, which is enabled here (`FXICloudDriveDesktop = 1`) and covers `~/Documents/GitHub/...`.
`chflags nohidden` on the `.pth` makes the import work, but sync can set the flag again.

Not a code problem; options: keep `PYTHONPATH=src` (current, documented); clone outside iCloud-synced
folders; or point uv at a venv outside Documents (`UV_PROJECT_ENVIRONMENT=~/.venvs/iex-lake`).
Tests are unaffected (`pythonpath = ["src"]`).
