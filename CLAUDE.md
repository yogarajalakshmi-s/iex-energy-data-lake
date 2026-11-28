# IEX Energy Data Lake — Arborum Labs Take-Home

## 1. Objective

Build a reproducible, point-in-time correct data lake for forecasting the national market clearing price (MCP) in the Indian Energy Exchange (IEX) Day-Ahead Market (DAM).

This is an Applied ML Engineer take-home assignment for Arborum Labs.

- Deadline: November 29, 2026, end of day IST.
- Expected effort: 6–8 hours.
- Scope: Parts A and B only.
- Model training is outside the take-home scope.

## 2. Working Instructions

- Work milestone by milestone.
- Explain the proposed approach before implementing each milestone.
- Do not proceed to the next milestone without my approval.
- Prioritize correctness, reproducibility and simplicity.
- Do not overengineer.
- Never fabricate data, source URLs, publication timestamps or validation results.
- Clearly document uncertainties, assumptions and limitations.
- Use actual public source data, not synthetic substitutes for required datasets.
- Synthetic fixtures are permitted for automated tests.
- Ask before making significant architectural changes.
- Do not commit or push changes without my approval.
- Ensure I can explain every major implementation decision during the technical interview.

## 3. Assignment Requirements

### Part A — IEX Market Data

Collect 90 consecutive delivery days of national IEX Day-Ahead Market data.

Requirements:

- Market clearing price (MCP).
- Market clearing volume (MCV).
- Original 15-minute granularity.
- 96 intervals per delivery day.
- 8,640 expected national delivery intervals.
- Collect area-level data for the same dates if available and identify each area.
- Flag missing values, missing intervals and duplicate intervals.
- Preserve original units and verify their meaning.
- Distinguish national DAM from other market products.

### Part B — Weather (Option 2)

Decision: Part B uses Option 2 (weather). Option 1 (state-level demand and supply) was dropped after the M1 investigation. The primary Grid-India daily PSP source could not be reached, and the only accessible daily copy was a third-party re-publication with no energy requirement and no publication timestamps. See `docs/m1_source_feasibility.md`.

Collect seven consecutive days within the approved 90-day IEX delivery window.

- Proposed dates: 2026-09-06 to 2026-09-12.
- Proposed states: Kerala, Sikkim and Goa, subject to source and grid feasibility.

Collect two hourly gridded weather datasets:

1. Historical reanalysis.
2. Archived forecasts from distinct model runs.

Both datasets must include:

- Air temperature at 2 metres.
- Dew point or humidity at 2 metres.
- Wind speed at 10 metres.
- Wind speed at 100 metres.

Retain at least two distinct forecast runs predicting overlapping valid hours.

Preserve:

- Model name.
- Model initialization timestamp.
- Publication or availability timestamp, where verifiable.
- Forecast valid timestamp.
- Forecast lead time.
- Grid coordinates.
- Spatial resolution.
- Original values and units.
- Source file references.

### Spatial Processing

- Obtain versioned state and district boundaries.
- Record boundary source, release date and coordinate reference system.
- Produce hourly summaries for every district and selected state.
- Explain grid-to-district assignment.
- Explicitly handle coastal cells covering land and water.
- Handle districts with few or no grid-cell centres.
- Demonstrate weather lookup at a specific latitude and longitude.
- Document aggregation methods, spatial coverage and limitations.
- Explain extensibility to additional variables and forecast runs.

Do not misrepresent interpolated point samples as native grid cells.

### Approved M1 Decisions — Part A (IEX)

- 90-day delivery window: 2026-08-27 to 2026-11-24 (Asia/Kolkata delivery dates).
- Source: the IEX website's backing JSON API (`https://www.iexindia.com/api/v1/dam/market-snapshot` and `/dam/area-price`, `interval=ONE_FOURTH_HOUR`). Document it as undocumented and not an official bulk-download product.
- Store original IEX API responses as immutable Bronze files. Preserve both the national response and all 13 bid-area responses (A1, A2, E1, E2, N1, N2, N3, S1, S2, S3, W1, W2, W3).
- 15-minute MCV is average MW per block (verified against the daily MWh total). Retain MCV in MW as published and derive a separate MWh column (MW × 0.25).
- MCP and MCV are IEX's "Unconstrained" values. Area prices are post-congestion.
- Preserve and flag the unexplained national-versus-area price differences in uncongested blocks. Never "correct" them.
- Do not assume that the latest API snapshot represents the original historical publication.
- Final Scheduled Volume is back-filled at T+2. Never treat it as a pre-auction feature.
- DAM timeline is still only secondary evidence (bids D-1 10:00–12:00 IST, results around 13:00–15:00 IST). Proposed forecast cutoff is D-1 10:00 IST, pending primary verification.
- Market coupling was not live during the window according to secondary evidence (IEX Q2 FY27 call summaries). The primary transcript has not been obtained.

## 4. Proposed Technology Stack

- Python
- Pandas
- DuckDB
- Parquet
- pytest
- uv
- Git

Proposed additional technologies for Part B:

- GeoPandas
- Shapely
- NumPy
- xarray, if required

Use only dependencies necessary for the verified data formats. Use PDF extraction libraries only if required.

Local files and tables are sufficient. Do not introduce unnecessary cloud infrastructure, orchestration frameworks, distributed processing or frontend applications.

## 5. Data Lake Architecture

### Bronze — Immutable Source Files

Preserve original source files exactly as received.

Maintain a manifest containing:

- Source file identifier.
- Source organization.
- Source URL.
- Original filename.
- Local storage path.
- Retrieval timestamp.
- Publication timestamp, if verifiable.
- SHA-256 content hash.
- File size.
- Relevant observation or delivery dates.
- Version information.

Never overwrite a source file with different content.

Retain revisions and distinguish identical repeated downloads from changed files.

Do not equate retrieval time with publication time.

Weather-specific Bronze requirements:

- Preserve original weather API responses or gridded source files, forecast runs and boundary datasets.
- Record complete request parameters, model identifiers, retrieval timestamps, source URLs and hashes.
- Never overwrite distinct forecast runs or revised source files.

### Silver — Cleaned and Versioned Tables

Proposed logical tables:

- IEX market intervals.
- Weather reanalysis grid observations.
- Archived forecast grid observations.
- Geographic boundaries.
- Grid-to-district spatial mappings.
- District hourly weather summaries.
- State hourly weather summaries.
- Source file manifest.
- Data quality issues.

Keep reanalysis and forecast data distinguishable.

For weather and spatial tables, document row grain, unique keys, units, spatial resolution, aggregation methods and provenance.

Finalize physical schemas after inspecting actual source files.

Requirements:

- Explicit row grain.
- Documented primary or composite keys.
- Standardized units.
- Consistent timezone handling.
- Original values preserved where necessary.
- Source file and source record references.
- Missing-value flags.
- Duplicate and conflict detection.
- Version history.
- Deterministic source selection rules.

Preserve sufficient information to reconstruct historical data versions.

Use Asia/Kolkata for delivery-day semantics and UTC for absolute timestamps where appropriate.

### Gold — Forecast-Ready Dataset

Build one table containing exactly 8,640 expected national delivery intervals.

Generate the expected interval calendar independently of observed source records.

Potential columns:

- Delivery interval start and end.
- Delivery date.
- Interval number.
- Forecast cutoff timestamp.
- Calendar features.
- Historical MCP features.
- Historical MCV features.
- Point-in-time eligible weather forecast features.
- Feature availability indicators.
- Data quality indicators.
- Target MCP.

Finalize feature definitions after verifying market mechanics and source availability.

Keep missing observations null rather than silently dropping intervals or substituting zeros.

Retain all 90 days, including dates outside the seven-day supplementary data window.

Clearly distinguish target columns, model input features, retrospective observations and metadata.

Weather-specific Gold requirements:

- Maintain exactly 8,640 national IEX delivery intervals.
- Align eligible hourly weather forecasts with 15-minute delivery intervals.
- Select forecast runs using the forecast cutoff and defensible availability rules, not simply the most recently downloaded run.
- Do not use future forecast runs or retrospective reanalysis as pre-auction model features.
- Keep unknown availability timestamps distinct from verified timestamps.
- If using an assumed model publication delay, document the assumption and distinguish assumed eligibility from verified eligibility.
- Leave unavailable weather features null outside the supplementary data window.

## 6. Point-in-Time Correctness

This is a central requirement.

Distinguish:

- Observation time.
- Delivery time.
- Source publication time.
- Retrieval time.
- Revision time.
- Forecast cutoff time.

Verify the IEX DAM bidding, clearing and publication schedule using authoritative sources before defining the forecast cutoff.

Only use information that was available before the relevant forecast cutoff.

Do not use the target interval's realized MCV or MCP as model inputs.

Historical market features must also satisfy availability constraints.

A previous delivery day's market results may already be available before that day's physical delivery finishes. Eligibility depends on publication time, not merely delivery time.

Do not assume that a forecast run was available at its initialization time, or that reanalysis was available at its valid time.

If historical publication times cannot be verified:

- Preserve the records.
- Explicitly mark publication time as unknown.
- Exclude unverifiable records from strictly point-in-time model features unless a defensible availability policy is established.
- Document the resulting limitations.

Distinguish historical availability from the latest corrected dataset.

Do not claim exact historical reconstruction where the source evidence does not support it.

## 7. Data Quality and Testing

Implement meaningful automated checks for:

- Expected delivery interval count.
- Missing delivery intervals.
- Duplicate delivery intervals.
- Conflicting records.
- Missing MCP and MCV.
- Invalid timestamps.
- Unit conversions.
- Required weather variable coverage.
- Source provenance completeness.
- Revision preservation.
- Idempotent ingestion.
- Point-in-time feature eligibility.
- Future information leakage.
- Gold table uniqueness.
- Gold table row count.

### Additional Weather Validation

#### Data completeness and integrity

- Required weather variable coverage.
- Correct measurement heights: 2m, 10m and 100m.
- Original and standardized units.
- Hourly timestamp completeness.
- Missing values and duplicate observations.
- Grid coordinate uniqueness within each dataset, model, run and valid time.
- Geographic coverage of all three selected states.

#### Forecast validation

- Unique model, initialization time, valid time and grid coordinate combinations.
- At least two distinct forecast runs with overlapping valid hours.
- Forecast lead-time consistency.
- Distinction between initialization time and publication time.
- Explicit flags for unknown or assumed availability.
- No forecast runs selected after the Gold forecast cutoff.
- No retrospective reanalysis used as pre-auction features.

#### Spatial validation

- Valid state and district geometries.
- Boundary source, version, date and CRS recorded.
- Grid-to-district assignment coverage.
- Explicit coastal land-water handling.
- Identification of districts with few or no grid-cell centres.
- Documented fallback for districts without grid-cell centres.
- Correct spatial aggregation and weighting.
- State and district hourly summary completeness.
- Reproducible latitude-longitude lookup.

#### Gold validation

- Exactly 8,640 unique national delivery intervals.
- Correct hourly-to-15-minute alignment.
- No future information leakage.
- Weather features null outside the seven-day coverage window.
- Clear distinction between targets, features, retrospective observations and metadata.
- Traceability of weather features to source files and forecast runs.

Do not silently remove anomalous values.

Report observed issues and explain their treatment.

## 8. Incremental Pipeline Design

The pipeline should support or clearly document:

- Discovery of new source files.
- Content-hash-based duplicate detection.
- Immutable ingestion.
- Detection of revised files.
- Identification of missing delivery intervals.
- Safe retries after failures.
- Deterministic transformations.
- Rebuilding affected Gold records.
- Reproduction of earlier dataset versions.

Prefer simple, testable local implementations.

## 9. Implementation Milestones

### M0 — Repository Setup

- Initialize repository.
- Establish project instructions.
- Preserve the original assignment brief.

### M1 — Source Investigation

- Verify official IEX historical data sources.
- Verify national MCP and MCV availability.
- Investigate area-level availability.
- Inspect actual downloadable files.
- Verify state energy report sources (completed; Option 1 dropped).
- Verify weather reanalysis and archived forecast sources, variables, units, model run metadata and availability timing.
- Verify versioned state and district boundary sources.
- Verify units and publication metadata.
- Investigate official DAM market timelines.
- Recommend a 90-day delivery window (approved).
- Confirm three states and a seven-day window for weather.
- Produce a source feasibility report.

Do not implement the full pipeline during this milestone.

### M2 — Bronze

Implement immutable source ingestion, manifest generation and revision handling.

### M3 — IEX Silver

Parse, standardize and validate market records.

### M4 — Weather and Spatial Silver

Parse reanalysis and forecast grids, load boundaries, build grid-to-district mappings, and produce district and state hourly summaries.

### M5 — Gold

Generate the complete interval calendar and construct point-in-time eligible forecasting features.

### M6 — Validation

Run automated tests, generate quality reports and verify reproducibility.

### M7 — Documentation

Prepare the README, data dictionary, source comparison, design decisions, limitations and execution instructions.

## 10. Interview Preparation

The submission must support discussion of:

- How the IEX Day-Ahead Market works.
- Bidding, clearing, publication and delivery.
- MCP and MCV definitions.
- Information available before clearing.
- Source selection and reconciliation.
- Bronze, Silver and Gold table design.
- Table grain and unique keys.
- Temporal alignment.
- Data leakage prevention.
- Incremental updates.
- Missing interval recovery.
- Failed-run recovery.
- Historical corrections and reproducibility.
- Weather reanalysis versus archived forecasts.
- Forecast run selection and availability assumptions.
- Grid-to-district assignment and spatial aggregation.

## 11. Definition of Done

- Actual public source files collected.
- All source files traceable.
- 90 consecutive IEX delivery days represented.
- Seven consecutive days of hourly reanalysis and at least two archived forecast runs collected for three states, with district and state summaries, subject to explicitly documented source limitations.
- Bronze, Silver and Gold layers generated.
- Gold contains 8,640 unique delivery intervals.
- Missing and duplicate observations explicitly reported.
- Revision handling demonstrated.
- Point-in-time assumptions documented.
- Automated tests executed.
- Reproducible execution instructions provided.
- Known limitations clearly stated.
