# M1 — Source Feasibility Report

| | |
|---|---|
| Investigation dates | 2026-11-27 / 28 (round 1 and round 2), IST |
| Status | **Approved (2026-11-28).** Ingestion is now M2, see `docs/m2_bronze.md`. Market-coupling and DAM-timeline investigation **paused by instruction**; both remain secondary-evidence only and the 10:00 IST cutoff stays provisional. |
| Approved so far | IEX window **2026-08-27 → 2026-11-24**; original IEX API responses stored as immutable Bronze files; **Part B = Option 2 (weather)**. |

Legend: **[V]** verified by downloading and inspecting the actual data in this session ·
**[S]** secondary evidence only (web search summaries, news, third-party pages) ·
**[U]** unknown / unverified.

---

## 1. Part A — IEX Day-Ahead Market (DAM)

### 1.1 Source

The IEX website (`https://www.iexindia.com/market-data/day-ahead-market/market-snapshot`) is a Next.js
app. Its tables are filled from a public, unauthenticated JSON API whose base URL
(`https://www.iexindia.com/api/`) is hard-coded in the site's JS bundle. **[V]**

| Purpose | Endpoint | Status |
|---|---|---|
| National DAM, 15-min | `GET /api/v1/dam/market-snapshot?interval=ONE_FOURTH_HOUR&fromDate=DD-MM-YYYY&toDate=DD-MM-YYYY` | **[V]** 200 |
| National DAM, daily totals (unit cross-check) | same with `interval=DAILY` | **[V]** 200 |
| Area (bid-area) prices, 15-min | `GET /api/v1/dam/area-price?interval=ONE_FOURTH_HOUR&fromDate=…&toDate=…&bidArea=<code>` | **[V]** 200 |

- Allowed `interval` values, quoted from the API's own validation error: `ONE_FOURTH_HOUR, ONE_HOUR, DAILY, WEEKLY, MONTHLY, YEARLY`. **[V]**
- Bid areas: `A1 A2 E1 E2 N1 N2 N3 S1 S2 S3 W1 W2 W3`. `MKT` is also accepted. `ALL` → `400 INVALID BID AREA`. **[V]**
- A single request covering 118 days returned 118 × 96 rows, so there is no pagination. **[V]**
- This is the site's **undocumented backing API**, not an official bulk-download product. It may change without notice.

### 1.2 National 15-min schema **[V]**

```json
{"date":"01-11-2026","period":"00:00 - 00:15","purchase_bid":"13213.30","sell_bid":"8986.00",
 "mcv":"5972.70","final_scheduled_volume":"5972.70","mcp":"4288.88","congestion":"NO"}
```

- Numbers are strings. `date` is `DD-MM-YYYY` (delivery date, IST). The last block is `"23:45 - 24:00"`.
- Column labels from the page config, 15-min view: `Purchase Bid (MW)`, `Sell Bid (MW)`, `MCV (MW)`,
  `Final Scheduled Volume (MW)`, `MCP (Rs/MWh)`. In the hourly and daily views the same keys are labelled `MWh`.
- **Unit check [V]:** for 01-11-2026, Σ(15-min MCV)/4 = 148,576.8 MWh. The DAILY endpoint gives `mcv = 148576.84` MWh.
  So the 15-min MCV is **average MW over the block**. Silver will keep `mcv_mw` as published and add a
  separate derived `mcv_mwh = mcv_mw × 0.25`.
- Definitions printed on the IEX page **[V]**: *"MCV: Market Cleared Volume (Unconstrained)"*,
  *"MCP: Market Clearing Price (Unconstrained)"*, *"Cleared Volume: Volume Cleared Post Congestion"*,
  *"Final Scheduled Volume: Volume adjusted for real time curtailment"*,
  *"Real time curtailment if any, will be uploaded on the second day from trading (T+2)."*

### 1.3 Area price schema **[V]**

```json
{"date":"01-11-2026","timeperiod":"00:00","n1":4288.88}
```

Area endpoints return price only, with no area volume. The value key is the lower-cased area code and
values are numbers. That means 13 requests per window, and **all 13 area responses plus the national
response are kept as separate Bronze files.**

### 1.4 Profile of the approved window (2026-08-27 → 2026-11-24) **[V]**

| Check | Result |
|---|---|
| Rows / days | 8,640 / 90, every day has 96 blocks |
| Duplicate (date, period) | 0 |
| Blank MCP / MCV | 0 |
| MCP range | 99.24 – 10,000.00 Rs/MWh |
| `congestion = YES` | 371 blocks |
| `mcv ≠ final_scheduled_volume` | 1,506 blocks |
| Blocks where area prices differ from each other | 371, **exactly** the congested blocks |
| **Uncongested blocks with area price ≠ national MCP** | **492**. All 13 areas share the same value; median abs diff 0.14 Rs/MWh, max 1,521 Rs/MWh. **Unexplained.** These will be preserved and flagged in the data-quality table, never "corrected". |

### 1.5 Point-in-time rules for IEX fields (as instructed)

- The API returns only the **current** values. A snapshot fetched now is **not** evidence of what was
  originally published at D-1. Bronze will record retrieval time only. We will not claim the values
  are the original publication.
- `final_scheduled_volume` is back-filled at T+2. It is **never** a pre-auction feature: it is
  metadata or a post-hoc quality field only.
- The API already showed delivery date 28-11-2026 on 27-11-2026, which confirms that D-1 results are
  published. **[V]**

### 1.6 DAM timeline

| Event | Time (IST) | Evidence |
|---|---|---|
| Order entry / revision / cancellation on D-1 | 10:00–12:00 | **[S]** IEX FAQ quoted in search results; CERC orders 146/MP/2021, 359/MP/2022, 14/MP/2023, 122/MP/2023 (all consistent) |
| Provisional result file from exchanges to NLDC | 13:00 | **[S]** CERC orders |
| NLDC confirms corridor | by 14:00 | **[S]** |
| DAM results announced to participants | 14:00–15:00 | **[S]** one CERC order, via search summary |

Not verified first-hand. `cercind.gov.in` resets connections from this machine. The IEX FAQ and
product-timeline content is rendered client-side, and the timeline image returns 403. The current
(2026) public results-publication time is **[U]**.
**Proposed forecast cutoff: D-1 10:00 IST (gate opening)**, which is conservative. At that time the
latest published DAM results are for delivery day D-1 (cleared on D-2, published around D-2 15:00).
Results for D itself and T+2 FSV revisions are excluded.

### 1.7 Market coupling

| Evidence | Statement | Grade |
|---|---|---|
| CERC order, July 2025 | Phased DAM coupling from Jan 2026 | **[S]** |
| Court record, Feb 2026 | Jan 2026 deadline not met | **[S]** |
| CERC draft Power Market (Second Amendment) Regulations, Apr 2026 | Grid-India proposed as Market Coupling Operator | **[S]** |
| IEX Q2 FY27 earnings call, 30 Oct 2026 (GuruFocus / Yahoo / Investywise summaries) | Coupling only possible through regulations, which were still in draft. Management expects **≥1.5–2 years** after the regulations are notified. | **[S]** |
| NDTV Profit, 31 Oct 2026 (link provided by you) | Same conclusion | Not fetched: **403** from here |

**Primary transcript not obtained.** The IEX investor page loads its documents client-side, a
filter-restricted search of bseindia.com and nseindia.com did not surface the IEX filing, and NDTV
returns 403. All secondary sources agree that **DAM coupling was not live during the window**. If
you can download the BSE/NSE transcript PDF, I will add it to Bronze as evidence.

---

## 2. Part B — State-level daily energy (Option 1): superseded, kept for the record

### 2.1 Sources investigated (round 2)

| Source | Daily state data? | Access | Verdict |
|---|---|---|---|
| **Grid-India daily PSP** (primary publisher) | Yes | **Blocked**: `grid-india.in` connection reset; `report.grid-india.in` does not resolve in DNS. Same from an independent fetch tool. | Primary, unreachable |
| **India Energy Atlas** `/api/intelligence/posoco-psp` ("Power system position — daily", "since 1 Jan 2020", latest 26 Nov 2026, lag 2d, method "direct scrape") | Yes, but… | Catalogue quota table **[V]**: *"State-level data is available to Institutional, Growth and Enterprise keys."* Free tiers (Sandbox / Student / Pro) have state-level = **No**, and Sandbox history is 7 days. The unauthenticated call returns 404. Requires an account and API key. | **Not usable on the free tier** |
| **FactIQ** `catalog/mospi/mospi_gridindia` | **Yes [V]** | Public series pages embed the full daily history in the HTML. No key needed to read the pages; the REST/MCP API needs a key. | **Usable: secondary re-publication** |
| **MoSPI eSankhyiki** (portal, `api.mospi.gov.in`, `llms.txt`, `ai-catalog.json`, MCP card) | **No evidence** | Reachable. The product list covers NAS, CPI, IIP, PLFS, ASI, **ESI (annual energy statistics)**… There is no Grid-India / PSP / daily-power product in `llms.txt`, the AI catalogue or the portal JS. | **Does not appear to host the daily dataset** **[V]** (negative finding) |
| CEA monthly PSP | Monthly only | Reachable | **Excluded**: monthly data will not be used or divided down |
| IEEE DataPort compilation (CEA + Grid-India PSP, 13 Oct 2025 – 12 Oct 2026) | Yes | **[S]** only; account likely needed; not tested | Possible second source, unverified |

**Provenance note on FactIQ.** FactIQ files the dataset under "India — Ministry of Statistics", but
each series page says: *"from the Daily Power Supply Position report of the National Load Despatch
Centre, Grid Controller of India … Table: C. Power supply position in states … Source:
https://grid-india.in/en/reports/daily-psp-report"*. I found no MoSPI-hosted copy. The record should
show the chain as **Grid-India PSP → (possibly MoSPI) → FactIQ**, with FactIQ as the retrieval source.

### 2.2 FactIQ dataset, verified details **[V]**

- Dataset description: daily from 1 Jan 2023; *"for each state … maximum demand met, shortage,
  energy met, drawal schedule and over/under-drawal"*; 513 series; *"Units MW or MU (million units = GWh)"*.
- Series used: `mospi-gridindia:state_energy_met_<state>` (MU) and
  `mospi-gridindia:state_energy_shortage_<state>` (MU). Peak MW series also exist and will **not**
  be converted to energy.
- Embedded record:
  `{"id":"mospi-gridindia:state_energy_met_maharashtra_1313","value":576.6,"label":"India Energy met - Maharashtra","date":"2026-08-11T00:00:00","unit":"MU"}`
- Page metadata includes only `lastUpdated: 2026-11-26T00:00:00`, which equals the latest observation
  date. There is **no per-record publication or revision timestamp**.
- Date semantics: *"Each value is for the day before the report date."* The latest point is
  2026-11-26, fetched on 2026-11-27, which suggests `date` = **observation date** and the report date
  is date + 1. **Not independently confirmed** against a PSP PDF.
- Coverage: 1,421 points from 2023-01-01 to 2026-11-26 per series (about 5 calendar days missing
  over the full history). **All 90 days of the IEX window are present** for the six states sampled, and
  no date has conflicting values.

**What it does *not* contain.** There is no directly reported "energy requirement" and no separate
"shortfall" beyond `energy_shortage`. Consequences:

- **Reported:** energy met (= supplied) and energy shortage, both MU.
- **Derived:** `energy_requirement_derived_mu = met + shortage`, labelled as derived and never as reported.
- The "calculated vs reported shortfall" check becomes circular if requirement is derived from shortage.
  It is only meaningful against an **independent** requirement figure, which we do not have. This will
  be stated as a limitation, not hidden.

### 2.3 Shortage activity, used for state and window choice **[V]**

Days with non-zero reported energy shortage in the 7-day windows, from FactIQ:

| Window | Maharashtra (WR) | Karnataka (SR) | Rajasthan (NR) | UP (NR) | Gujarat (WR) | Tamil Nadu (SR) |
|---|---|---|---|---|---|---|
| **2026-09-06 → 09-12** | **7** | **6** | **4** | 3 | 2 | 2 |
| 2026-09-09 → 09-15 | 5 | 4 | 5 | 4 | 2 | 2 |
| 2026-11-10 → 11-16 (round-1 proposal) | 0 | 0 | 0 | 0 | 0 | 0 |

The round-1 November proposal would have given all-zero shortages, which is useless for the
shortfall checks. It is replaced.

### 2.4 Point-in-time position for state data

- There is no verifiable publication timestamp in FactIQ. Grid-India's own publication time is
  **[U]** because the site is unreachable.
- Per the project rules: keep the records, set `publication_ts = NULL` with `publication_ts_status =
  'unverified'`, and **exclude them from strict point-in-time model features** by default.
- An optional, explicitly labelled policy, *"assume available at report_date 23:59 IST, i.e.
  observation date + 1 day"*, can be documented as an **assumption**, not a fact. Under that policy, a
  state-day observed on D-2 would be eligible for the D-1 10:00 cutoff. I recommend **not** enabling it
  by default.

---

## 3. Part B — Weather (Option 2), round 3: **selected**

Decision (user, 2026-11-28): Part B switches to Option 2. Section 2 is kept as the record of why
Option 1 was dropped. The investigation was time-boxed to 15 minutes. Only single-sample downloads were made; there were no
bulk downloads.

### 3.1 Requirement status

| # | Requirement | Status | Evidence (all from this session unless marked) |
|---|---|---|---|
| 1 | All four variables in **both** datasets | **VERIFIED** | **ERA5** (`archive-api.open-meteo.com`, `models=era5`): Goa cell, 2026-09-06…12, 168 hourly rows, 0 nulls for `temperature_2m` (°C), `dew_point_2m` (°C), `relative_humidity_2m` (%), `wind_speed_10m`, `wind_speed_100m` (km/h by default). **GFS** 12z 2026-09-04 f036 `.idx` lists `TMP:2 m`, `DPT:2 m`, `RH:2 m`, `UGRD/VGRD:10 m`, `UGRD/VGRD:100 m above ground`. GFS gives wind as **u/v components**, so wind speed is *derived* as √(u²+v²) and the original u/v are kept. |
| 2 | Distinct forecast runs with overlapping valid hours | **VERIFIED** | GFS runs 18z 2026-09-04 and 00z 2026-09-05 both exist on AWS, at hourly steps f000–f054+ (both cover delivery day 2026-09-06 IST). The Open-Meteo Single-Runs API also returned explicit `run=2026-09-05T00:00` data for `gfs_global` and `ecmwf_ifs025`. |
| 3 | Native grid coordinates / genuine gridded files | **VERIFIED (forecast) · PARTIAL (reanalysis)** | **GFS**: byte-range download of one GRIB2 message (`TMP:2 m`, 508,654 bytes, magic `GRIB`), decoded with cfgrib to a 721×1440 `regular_ll` grid at 0.25°, units K; Goa cell 15.5 N 74.0 E = 22.86 °C. **ERA5**: no genuine file for Sep 2026 is accessible without an account. The NSF-NCAR ERA5 S3 mirror (`nsf-ncar-era5`, `e5.oper.an.sfc/`) ends at **202608**, and Copernicus CDS needs a registered account. Open-Meteo returns **native 0.25° cell values as JSON** only when called with `cell_selection=nearest&elevation=nan` (see 3.3). |
| 4 | Versioned state and district boundaries | **PARTIAL** | geoBoundaries gbOpen API. **ADM2**: `IND-ADM2-76128533`, year represented 2021, source "Pathways Data Pvt. Ltd., lgdirectory.gov.in", ODbL 1.0, source updated 2023-01-19, build 2026-11-02, 735 features, CRS84 (= WGS84 lon/lat). **ADM1**: `IND-ADM1-93758946`, year **2011**, source DataMeet, CC BY 2.5 IN, 36 units. Geometries are valid for the three states. Caveats: ADM1 and ADM2 have **different vintages and producers**, and ADM2 has no parent-state attribute, so districts are assigned to states by spatial join. Sikkim shows **4** districts (East/North/South/West). Whether it has since been reorganised is **unverified** and must be checked against an authoritative LGD listing before claiming currency. |
| 5 | Kerala, Sikkim, Goa suitable at 0.25° | **VERIFIED** | Counts below (3.2). The mix is useful: Kerala has many cells and a long coastline, Goa is tiny and coastal, Sikkim is small and mountainous with a district that has **zero** cell centres, so the fallback logic gets exercised. |
| 6 | API limits and licensing | **PARTIAL** | **GFS on AWS (NODD)**: *"open to the public and can be used as desired … NOAA requests attribution"*; no key. Heavy S3 listing triggered a `SlowDown` once on the ECMWF bucket, so retries and backoff are needed. **Open-Meteo free API**: *"Less than 10'000 API calls per day, 5'000 per hour and 600 per minute. You may only use the free API services for non-commercial purposes … CC-BY 4.0."* Whether a hiring take-home counts as non-commercial is **your call**. **geoBoundaries**: ODbL (share-alike) and CC BY 2.5 IN, attribution required. |
| 7 | Request count, storage, effort | **ESTIMATED** | See 3.5. |

ECMWF open data on AWS (`ecmwf-forecasts`, IFS 0.25°) was also checked. It has real GRIB2 files, `2t`, `2d`,
`10u/10v`, `100u/100v`, and a land-sea mask `lsm`, but forecast steps are **3-hourly** (0, 3, 6 … 144 h; 85
files per run). It **fails the hourly requirement**, so it is not used. Open-Meteo's hourly ECMWF series
would therefore be interpolated in time and must not be presented as native.

### 3.2 Grid coverage at 0.25° (geoBoundaries ADM1/ADM2, Shapely) **[V]**

| State | Districts (ADM2) | Cell centres inside state | Cells intersecting state | Districts with ≤1 centre |
|---|---|---|---|---|
| Kerala | 14 | 50 | 84 | none |
| Sikkim | 4 | 11 | 24 | **South District: 0 centres, 6 intersecting cells** |
| Goa | 2 | 5 | 11 | none |

So 119 cells intersect at least one state. ERA5 and GFS 0.25° share the **same lattice** (multiples of 0.25°), which
makes cell-level comparison straightforward.

### 3.3 Open-Meteo is not a native grid by default **[V]**

Same ERA5 cell (10.0 N, 77.0 E), 2026-09-06 00–03 UTC:

| Call | Returned elevation | `temperature_2m` |
|---|---|---|
| default | 640 m (90 m DEM at the point) | 22.7, 22.5, 23.8, 24.3 |
| `elevation=nan` | 878 m (model cell) | 21.2, 21.0, 22.3, 22.8 |

By default Open-Meteo applies **statistical elevation downscaling** (≈1.5 °C here). Any Open-Meteo pull
must use `cell_selection=nearest&elevation=nan` and verify that the returned lat/lon fall on the 0.25°
lattice. Otherwise the values are *adjusted point samples*, not grid cells.

### 3.4 Point-in-time evidence for GFS runs **[V]**

The AWS object `Last-Modified` times are the **upload to the AWS mirror**, not NCEP's original publication.
Because S3 records the *last* write, an object last modified at time t existed by t, so it is a
**conservative upper bound** on availability on AWS.

| Run | f000 | f024 | f048 | f054 |
|---|---|---|---|---|
| 18z 2026-09-04 | 21:36:02Z | 21:42:48Z | 21:49:01Z | 21:52:02Z |
| 00z 2026-09-05 | 03:35:14Z | 03:56:26Z | 04:02:56Z | 03:49:49Z |

With the proposed cutoff **D-1 10:00 IST = D-1 04:30Z**, for delivery day 2026-09-06:

- The 00z 2026-09-05 run had all needed steps on AWS by 04:03Z, which is eligible with only **about 27 minutes of
  margin**.
- The 18z 2026-09-04 run is eligible by a wide margin.
- Proposed rule: *latest run whose every required step has `Last-Modified` ≤ cutoff*. Record
  `availability_ts_source = 'aws_s3_last_modified'` and `availability_status = 'verified_upper_bound'`.
  Initialisation time is never treated as availability time.

**ERA5** is retrospective: about 5-day latency for preliminary data, then later finalisation (**[S]**, not checked
here). It is a *retrospective observation* column only and is **never** a pre-auction feature.

### 3.5 Proposed collection, estimates

**Archived forecasts: NOAA GFS 0.25° GRIB2 from AWS (recommended).**
- Runs: for each delivery day D (2026-09-06 … 12), the two candidate runs **00z D-1** and **18z D-2**,
  giving **14 distinct runs**. Consecutive days' runs overlap in valid time by construction.
- Steps: those covering D 00:00–24:00 IST (18:30Z D-1 → 18:30Z D), i.e. f018–f043 for 00z and
  f024–f049 for 18z, so about **27 steps per run**.
- Fields per step: TMP 2m, DPT 2m, RH 2m, UGRD/VGRD 10m, UGRD/VGRD 100m = **7**, plus `LAND:surface` and
  `HGT:surface` once per run.
- Requests: ≈ 14 × 27 × (7 messages + 1 `.idx`) + 28 ≈ **3,050 HTTP GETs** plus 14 × 27 `HEAD`s for `Last-Modified`.
- Storage: messages are global (~0.5 MB each) ⇒ ≈ 14 × 27 × 7 × 0.5 MB ≈ **1.3 GB** in Bronze. The
  alternative is to crop at ingest, but that would mean Bronze is no longer "original bytes". **Recommendation: keep the
  exact byte-range GRIB messages and the `.idx` files as Bronze, and record the byte range in the manifest.**
  The data directory is git-ignored.

**Reanalysis: ERA5 0.25° via Open-Meteo (`cell_selection=nearest&elevation=nan`).**
- 119 intersecting cells (plus a one-cell buffer ring for the fallback, ≈ 170 cells), 7 days, 5 variables.
  Multi-location requests in chunks of about 50 ⇒ **4 requests**. These count as roughly 170–340 weighted
  calls against the 10k/day limit. Storage < 5 MB of raw JSON.
- Alternative for genuine files: an ERA5 GRIB/NetCDF pull from Copernicus CDS, if you are willing to
  register an account.

**Boundaries:** geoBoundaries IND ADM1 + ADM2 GeoJSON (46.2 MB + 48.6 MB) plus API metadata JSON.

**New dependencies:** `numpy`, `shapely`, `geopandas`, `xarray`, `cfgrib`, `eccodes` (wheel includes the
binary; verified working in an isolated uv-managed Python 3.12).

**Effort:** Bronze weather/boundary ingestion about 1.5 h. Silver parsing, mapping and summaries about 2–2.5 h.
Gold alignment about 1 h. This is tight against the remaining budget and the deadline (2026-11-29 EOD IST).
To save time, the **ERA5 side can be fetched in one pass**, and **the GFS side can be cut to 4 runs**
(2 delivery days × 2 runs ≈ 870 GETs, ~0.4 GB) if needed. That still meets "≥ 2 overlapping runs", but
weather features for the other 5 days would then be null.

### 3.6 Proposed spatial method (for M4, to confirm)

- **Cell polygons**: 0.25° squares centred on lattice points. These are model cells; interpolated points will
  not be passed off as cells.
- **Weights**: area of intersection of cell ∩ district (computed in an equal-area CRS), normalised per
  district. State summary = weighted over all district intersections (equivalently cell ∩ state).
- **Coastal cells**: weight by **land-area overlap** with the boundary polygon, so ocean area gets zero weight. Also
  record the model land fraction (GFS `LAND`) as a flag, so sea-dominated cells are visible.
- **Districts with few or no centres** (Sikkim South): the area-overlap weighting still works, because 6
  cells intersect it. If a district intersects no cells, which is not observed, fall back to the nearest cell to the
  district's representative point, and flag it.
- **Lat/lon lookup**: return the containing 0.25° cell (native value) and, separately and labelled
  as such, an optional bilinear value.

---

## 3a. Option 2 (weather), round-2 quick probe: superseded by section 3

The round-2 probe confirmed that Open-Meteo historical-forecast, previous-runs and ERA5 endpoints respond. Its
earlier note "`previous_day1` = point-in-time proxy" is **withdrawn**. Previous-runs blends runs and
gives no explicit initialisation time. Section 3 uses explicit GFS runs instead.

### 3.7 Approved decisions (2026-11-28)

GFS 0.25° GRIB2 (AWS) for archived forecasts; ERA5 via Open-Meteo with `cell_selection=nearest` and
`elevation=nan` (one per location), documented as **an API intermediary, not original ERA5 files**;
Kerala, Sikkim, Goa; 2026-09-06 → 12; historical geoBoundaries vintages; AWS upload timestamps as
availability evidence. The forecast plan was optimised to **7 primary runs + 1 overlapping run** (see M2).
Licence check: Open-Meteo API data CC BY 4.0 with attribution; ERA5 credited to Copernicus C3S under its
own licence (as linked from Open-Meteo's licence page); NOAA NODD data open, attribution requested; nothing
purchased.

## 4. Recommendations (round 3)

1. **IEX:** unchanged (approved).
2. **Part B weather:** Kerala, Sikkim, Goa; delivery dates **2026-09-06 → 2026-09-12** (unchanged).
   - Archived forecasts: **NOAA GFS 0.25° GRIB2 (AWS)**, runs 00z D-1 and 18z D-2 for each delivery day.
   - Reanalysis: **ERA5 0.25° via Open-Meteo** with `cell_selection=nearest&elevation=nan`, labelled
     "native cell values delivered as JSON, not original files".
   - Boundaries: **geoBoundaries IND ADM1 (2011) + ADM2 (2021)**, with the vintage mismatch documented.
3. Option 1 findings (section 2) are kept for the interview narrative.

## 5. Remaining blockers / asks (round 3)

1. **Open-Meteo licence:** confirm that the take-home counts as non-commercial use. If not, ERA5 genuine
   files need a **Copernicus CDS account**, which you would have to create.
2. **Volume vs time:** full GFS plan (14 runs, ~1.3 GB, ~3k GETs) or reduced plan (4 runs, ~0.4 GB)?
3. **District currency:** geoBoundaries ADM2 shows 4 Sikkim districts. Accept it as a "2021-vintage
   boundary" with a documented limitation, or supply an alternative?
4. Still open from round 2: primary DAM timeline document and IEX Q2 FY27 transcript.

## 6. Open uncertainties

- The 492 uncongested blocks where area price ≠ national MCP (preserved and flagged).
- Whether MCP values are ever revised after publication (only FSV is documented as back-filled).
- Whether 10,000 Rs/MWh is the 2026 DAM price ceiling.
- FactIQ date convention (observation vs report date), revision policy and licence terms. The terms page
  had almost no content, so redistribution terms are **[U]**.

- GFS `Last-Modified` is upload time to the AWS mirror, not NCEP publication. NCEP NOMADS publication times are **[U]**.
- ERA5 latency and revision policy (ERA5T → final) are not checked first-hand.

## Sources

IEX
- https://www.iexindia.com/market-data/day-ahead-market/market-snapshot
- https://www.iexindia.com/products/day-ahead-market
- https://www.iexindia.com/api/v1/dam/market-snapshot · https://www.iexindia.com/api/v1/dam/area-price (observed)

Timeline (secondary)
- https://cercind.gov.in/2021/orders/146-MP-2021.pdf
- https://cercind.gov.in/2023/orders/359-MP-2022.pdf
- https://cercind.gov.in/2023/orders/14-MP-2023.pdf
- https://cercind.gov.in/2023/orders/122-MP-2023.pdf

Market coupling (secondary)
- https://www.gurufocus.com/news/9160224/indian-energy-exchange-ltd-nseiex-q2-2027-earnings-call-highlights-revenue-climbs-107-as-rtm-and-igx-volumes-surge
- https://finance.yahoo.com/energy/articles/indian-energy-exchange-ltd-nse-230652537.html
- https://www.investywise.com/indian-energy-exchange-q2-fy27-earnings-conference-call-transcript
- https://www.ndtvprofit.com/markets/iex-sees-market-coupling-taking-at-least-another-two-years-rules-yet-to-be-notified-12259326 (403 from here)
- https://www.mercomindia.com/cerc-directs-phased-rollout-of-power-market-coupling-from-january-2026
- https://indiankanoon.org/doc/31742567/

State energy
- https://grid-india.in/en/reports/daily-psp-report (unreachable)
- https://www.energymap.in/developer/api-catalogue?dataset=bharat-landed-cost · https://www.energymap.in/developer/pricing
- https://www.factiq.com/catalog/mospi/mospi_gridindia
- https://www.factiq.com/series/mospi%3A%3Amospi-gridindia%3Astate_energy_met_maharashtra
- https://esankhyiki.mospi.gov.in/llms.txt · https://esankhyiki.mospi.gov.in/ai-catalog.json · https://api.mospi.gov.in/

Weather and boundaries
- https://archive-api.open-meteo.com/v1/archive (ERA5) · https://single-runs-api.open-meteo.com/v1/forecast · https://open-meteo.com/en/terms
- https://noaa-gfs-bdp-pds.s3.amazonaws.com/ (e.g. `gfs.20260904/12/atmos/gfs.t12z.pgrb2.0p25.f036` + `.idx`) · https://registry.opendata.aws/noaa-gfs-bdp-pds/
- https://ecmwf-forecasts.s3.amazonaws.com/ (`20260904/12z/ifs/0p25/oper/`)
- https://nsf-ncar-era5.s3.amazonaws.com/ (`e5.oper.an.sfc/`, latest month 202608)
- https://www.geoboundaries.org/api/current/gbOpen/IND/ADM1/ · https://www.geoboundaries.org/api/current/gbOpen/IND/ADM2/
