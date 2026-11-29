"""Weather and spatial Silver: GFS (native GRIB2) and ERA5 (Open-Meteo JSON) grids, boundaries,
grid-to-district weights, district/state hourly summaries and a coordinate lookup.

Outputs (data/silver/weather/):
  gfs_grid_hourly.parquet        (model, init_utc, step_h, cell_id): original + standardised values
  gfs_message.parquet            one row per decoded GRIB2 message: GRIB keys, units, Bronze provenance
  gfs_static.parquet             (init_utc, cell_id): land-sea mask, orography
  era5_grid_hourly.parquet       (valid_utc, cell_id): original + standardised values, provenance
  district_boundary.parquet      (district_id): ADM2 districts of the selected states, WKB geometry
  state_boundary.parquet         (state, method): adm1_independent vs district_union
  state_boundary_comparison.parquet, district_state_assignment.parquet
  grid_district_weight.parquet   (cell_id, district_id)
  grid_state_weight.parquet      (state, cell_id)
  district_coverage.parquet      (district_id)
  district_hourly.parquet        (dataset, init_utc, valid_utc, district_id, weighting)
  state_hourly.parquet           (dataset, init_utc, valid_utc, state, weighting)
  lookup_kochi.json, weather_dq_report.json
"""

from __future__ import annotations

import json
from pathlib import Path

import eccodes as ec
import numpy as np
import pandas as pd

from . import config, spatial
from .bronze import BronzeStore
from .sources.era5 import data_sha256 as era5_data_sha256

TZ_IST = "Asia/Kolkata"
GFS_GRID = {"gridType": "regular_ll", "Ni": 1440, "Nj": 721, "latitudeOfFirstGridPointInDegrees": 90.0,
            "longitudeOfFirstGridPointInDegrees": 0.0, "iDirectionIncrementInDegrees": 0.25,
            "jDirectionIncrementInDegrees": 0.25, "jScansPositively": 0, "iScansNegatively": 0}
# idx (variable, level) -> (column, expected GRIB shortName, expected GRIB level in m, expected units)
GFS_VARS = {
    ("TMP", "2 m above ground"): ("tmp2m_k", "2t", 2, "K"),
    ("DPT", "2 m above ground"): ("dpt2m_k", "2d", 2, "K"),
    ("RH", "2 m above ground"): ("rh2m_pct", "2r", 2, "%"),
    ("UGRD", "10 m above ground"): ("ugrd10m_ms", "10u", 10, "m s**-1"),
    ("VGRD", "10 m above ground"): ("vgrd10m_ms", "10v", 10, "m s**-1"),
    # ecCodes names NCEP's 100 m winds generically (u/v at heightAboveGround=100), unlike 10u/10v.
    ("UGRD", "100 m above ground"): ("ugrd100m_ms", "u", 100, "m s**-1"),
    ("VGRD", "100 m above ground"): ("vgrd100m_ms", "v", 100, "m s**-1"),
}
GFS_STATIC = {("LAND", "surface"): ("lsm", "lsm", 0, "(0 - 1)"), ("HGT", "surface"): ("orog_m", "orog", 0, "m")}
ERA5_ORIG = {"temperature_2m": "°C", "dew_point_2m": "°C", "relative_humidity_2m": "%",
             "wind_speed_10m": "km/h", "wind_speed_100m": "km/h"}
# Standardised units: temperature degC, relative humidity %, wind m/s.
STD_COLS = ["t2m_c", "d2m_c", "rh2m_pct", "wind10m_speed_ms", "wind100m_speed_ms"]
GFS_EXTRA_COLS = ["u10m_ms", "v10m_ms", "u100m_ms", "v100m_ms"]
KOCHI = {"name": "Kochi", "lat": 9.9312, "lon": 76.2673}  # city coordinates (approx.), used only as a lookup example
LOOKUP_VALID_UTC = "2026-09-06T06:00:00Z"  # covered by two GFS runs (00z 09-05 f030, 18z 09-04 f036)


# ------------------------------------------------------------------ helpers
def latest_by_key(manifest: list[dict], prefix: str) -> dict[str, dict]:
    out = {}
    for r in manifest:
        if r["logical_key"].startswith(prefix):
            out[r["logical_key"]] = r  # append order: last retrieval wins
    return out


def grid_index(lat: float, lon: float) -> int:
    """Flat index into the GFS 0.25 global grid (north-to-south rows, 0..359.75 E columns)."""
    j = round((90.0 - lat) / 0.25)
    i = round((lon % 360) / 0.25)
    return j * 1440 + i


def verify_grid_index(path: Path, cells: list[tuple[float, float]]) -> int:
    """Count cells where our flat index differs from ecCodes' own nearest-point search."""
    h = ec.codes_new_from_message(path.read_bytes())
    try:
        bad = 0
        for lat, lon in cells:
            near = ec.codes_grib_find_nearest(h, lat, lon)[0]
            if near.index != grid_index(lat, lon) or abs(near.lat - lat) > 1e-6 or abs(near.lon - lon) > 1e-6:
                bad += 1
        return bad
    finally:
        ec.codes_release(h)


def decode(path: Path, keys: tuple[str, ...]) -> tuple[dict, np.ndarray]:
    h = ec.codes_new_from_message(path.read_bytes())
    try:
        meta = {k: ec.codes_get(h, k) for k in keys}
        vals = ec.codes_get_values(h)
        meta["missingValue"] = ec.codes_get(h, "missingValue")
    finally:
        ec.codes_release(h)
    return meta, vals


GRIB_KEYS = ("shortName", "name", "units", "typeOfLevel", "level", "dataDate", "dataTime", "forecastTime",
             "validityDate", "validityTime", "centre", "bitmapPresent", "packingType", *GFS_GRID)


def standardise_gfs(df: pd.DataFrame) -> pd.DataFrame:
    df["t2m_c"] = df["tmp2m_k"] - 273.15
    df["d2m_c"] = df["dpt2m_k"] - 273.15
    df["u10m_ms"], df["v10m_ms"] = df["ugrd10m_ms"], df["vgrd10m_ms"]
    df["u100m_ms"], df["v100m_ms"] = df["ugrd100m_ms"], df["vgrd100m_ms"]
    df["wind10m_speed_ms"] = np.hypot(df["u10m_ms"], df["v10m_ms"])
    df["wind100m_speed_ms"] = np.hypot(df["u100m_ms"], df["v100m_ms"])
    return df


# ------------------------------------------------------------------ GFS
def build_gfs(store: BronzeStore, cells: list[tuple[float, float]]):
    man = latest_by_key(store.read_manifest(), "noaa_gfs_0p25/")
    idx = np.array([grid_index(la, lo) for la, lo in cells])
    ids = [spatial.cell_id(la, lo) for la, lo in cells]
    msg_rows, values, static, issues = [], {}, {}, []
    first = next(r for _, r in sorted(man.items()) if r["local_path"].endswith(".grib2"))
    index_mismatches = verify_grid_index(store.root / first["local_path"], cells)
    if index_mismatches:
        issues.append({"check": "gfs_grid_index_mismatch", "severity": "error", "detail": f"{index_mismatches} cells"})
    for key, r in sorted(man.items()):
        if not r["local_path"].endswith(".grib2"):
            continue
        x = r["extra"]
        vk = (x["variable"], x["level"])
        spec = GFS_VARS.get(vk) or GFS_STATIC.get(vk)
        meta, vals = decode(store.root / r["local_path"], GRIB_KEYS)
        init = pd.Timestamp(x["init_utc"])
        valid = pd.Timestamp(x["valid_utc"])
        grib_init = pd.Timestamp(f"{meta['dataDate']}T{meta['dataTime']:04d}", tz="UTC")
        grib_valid = pd.Timestamp(f"{meta['validityDate']}T{meta['validityTime']:04d}", tz="UTC")
        checks = {
            "grid_matches": all(meta[k] == v for k, v in GFS_GRID.items()),
            "shortName_matches": meta["shortName"] == spec[1],
            "level_matches": int(meta["level"]) == spec[2],
            "typeOfLevel_matches": meta["typeOfLevel"] == ("surface" if vk in GFS_STATIC else "heightAboveGround"),
            "units_match": meta["units"] == spec[3],
            "init_matches": grib_init == init,
            "step_matches": int(meta["forecastTime"]) == x["step_h"] or vk in GFS_STATIC,
            "valid_matches": grib_valid == valid,
            "lead_consistent": valid - init == pd.Timedelta(hours=x["step_h"]),
        }
        for c, ok in checks.items():
            if not ok:
                issues.append({"check": f"gfs_{c}", "severity": "error", "detail": key})
        sub = vals[idx].astype(float)
        if meta["bitmapPresent"]:
            sub[sub == meta["missingValue"]] = np.nan
        msg_rows.append({
            "model": "GFS", "product": "pgrb2.0p25", "init_utc": init, "step_h": x["step_h"], "valid_utc": valid,
            "idx_variable": x["variable"], "idx_level": x["level"], "column": spec[0],
            "grib_shortName": meta["shortName"], "grib_name": meta["name"], "grib_units": meta["units"],
            "grib_typeOfLevel": meta["typeOfLevel"], "grib_level": int(meta["level"]), "grib_packing": meta["packingType"],
            "grib_centre": meta["centre"], **{f"check_{c}": ok for c, ok in checks.items()},
            "n_cells_extracted": len(idx), "n_missing": int(np.isnan(sub).sum()),
            "availability_ts_utc": pd.Timestamp(r["availability_ts_utc"]) if r["availability_ts_utc"] else pd.NaT,
            "availability_ts_source": r["availability_ts_source"], "publication_ts_status": r["publication_ts_status"],
            "source_file_id": r["source_file_id"], "bronze_sha256": r["sha256"], "s3_object_key": x["object_key"],
            "byte_start": x["byte_start"], "byte_end": x["byte_end"], "idx_line": x["idx_line"],
            "idx_source_file_id": x["idx_source_file_id"], "etag": r["http"].get("etag"),
            "retrieval_ts_utc": pd.Timestamp(r["retrieval_ts_utc"])})
        if vk in GFS_STATIC:
            static.setdefault(init, {})[spec[0]] = sub
        else:
            values.setdefault((init, x["step_h"], valid), {})[spec[0]] = sub
    msg = pd.DataFrame(msg_rows).sort_values(["init_utc", "step_h", "column"]).reset_index(drop=True)

    # Step availability = latest upload among its messages (upper bound on AWS availability).
    avail = msg[msg["column"].isin([v[0] for v in GFS_VARS.values()])].groupby(["init_utc", "step_h"]).agg(
        availability_ts_utc=("availability_ts_utc", "max"), n_messages=("column", "nunique"))
    frames = []
    for (init, step, valid), cols in sorted(values.items()):
        f = pd.DataFrame({"cell_id": ids, "lat": [c[0] for c in cells], "lon": [c[1] for c in cells]})
        for col, _, _, _ in GFS_VARS.values():
            f[col] = cols.get(col, np.full(len(cells), np.nan))
        f.insert(0, "valid_utc", valid)
        f.insert(0, "step_h", step)
        f.insert(0, "init_utc", init)
        frames.append(f)
    g = pd.concat(frames, ignore_index=True)
    g.insert(0, "model", "GFS")
    g["valid_ist"] = g["valid_utc"].dt.tz_convert(TZ_IST)
    g = g.join(avail, on=["init_utc", "step_h"])
    g["availability_ts_source"] = "aws_s3_last_modified_upper_bound"
    g["dataset_kind"] = "forecast_native_grib2"
    g["grid_resolution_deg"] = 0.25
    g = standardise_gfs(g)
    g = g.sort_values(["init_utc", "step_h", "cell_id"]).reset_index(drop=True)

    st_frames = [pd.DataFrame({"init_utc": init, "cell_id": ids, "lat": [c[0] for c in cells],
                               "lon": [c[1] for c in cells], **cols}) for init, cols in sorted(static.items())]
    st = pd.concat(st_frames) if st_frames else pd.DataFrame(columns=["init_utc", "cell_id", "lat", "lon", "lsm", "orog_m"])
    g.attrs["grid_index_mismatches"] = index_mismatches
    return g, msg, st.reset_index(drop=True), issues


# ------------------------------------------------------------------ ERA5
def build_era5(store: BronzeStore):
    manifest = store.read_manifest()
    latest = latest_by_key(manifest, "era5_open_meteo/")
    issues, frames = [], []
    for key, r in sorted(latest.items()):
        versions = {e["sha256"]: e for e in manifest if e["logical_key"] == key}
        # recomputed from every stored version (early versions predate the recorded data hash)
        data_hashes = {era5_data_sha256((store.root / e["local_path"]).read_bytes()) for e in versions.values()}
        if len(data_hashes) > 1:
            issues.append({"check": "era5_data_revised_between_versions", "severity": "warning", "detail": key})
        docs = json.loads((store.root / r["local_path"]).read_bytes())
        for (rlat, rlon), d in zip(r["extra"]["lattice_points"], docs):
            if d["hourly_units"] != {"time": "iso8601", **ERA5_ORIG}:
                issues.append({"check": "era5_units_unexpected", "severity": "error", "detail": f"{key} {d['hourly_units']}"})
            h = d["hourly"]
            f = pd.DataFrame({k: h[k] for k in ERA5_ORIG})
            f.columns = [f"{k}_orig" for k in ERA5_ORIG]
            f.insert(0, "valid_utc", pd.to_datetime(h["time"]).tz_localize("UTC"))  # timezone=GMT requested
            f["cell_id"] = spatial.cell_id(rlat, rlon)
            f["lat"], f["lon"] = rlat, rlon
            f["returned_lat"], f["returned_lon"] = d["latitude"], d["longitude"]
            f["returned_elevation_m"] = d.get("elevation")
            f["source_file_id"] = r["source_file_id"]
            f["bronze_version"] = r["version"]
            f["n_bronze_versions"] = len(versions)
            f["data_identical_across_versions"] = len(data_hashes) <= 1
            f["retrieval_ts_utc"] = pd.Timestamp(r["retrieval_ts_utc"])
            frames.append(f)
    e = pd.concat(frames, ignore_index=True)
    e.insert(0, "model", "ERA5")
    e["valid_ist"] = e["valid_utc"].dt.tz_convert(TZ_IST)
    e["t2m_c"] = e["temperature_2m_orig"]
    e["d2m_c"] = e["dew_point_2m_orig"]
    e["rh2m_pct"] = e["relative_humidity_2m_orig"]
    e["wind10m_speed_ms"] = e["wind_speed_10m_orig"] / 3.6
    e["wind100m_speed_ms"] = e["wind_speed_100m_orig"] / 3.6
    e["dataset_kind"] = "reanalysis_via_open_meteo_api"
    e["role"] = "retrospective_observation_not_a_feature"
    e["grid_resolution_deg"] = 0.25
    e["request_cell_selection"] = "nearest"
    e["request_elevation"] = "nan"
    dup = e.duplicated(["valid_utc", "cell_id"], keep=False)
    if dup.any():  # same lattice point requested for two states: keep one, flag conflicts
        conflict = e[dup].groupby(["valid_utc", "cell_id"])[STD_COLS].nunique().max(axis=1).gt(1).sum()
        issues.append({"check": "era5_duplicate_cell_rows", "severity": "warning" if not conflict else "error",
                       "detail": f"{int(dup.sum())} rows, {int(conflict)} conflicting"})
        e = e.sort_values(["valid_utc", "cell_id", "source_file_id"]).drop_duplicates(["valid_utc", "cell_id"])
    return e.sort_values(["valid_utc", "cell_id"]).reset_index(drop=True), issues


# ------------------------------------------------------------------ aggregation
def aggregate(grid: pd.DataFrame, weights: pd.DataFrame, unit: str, group: list[str], vector: bool) -> pd.DataFrame:
    """Weighted means per (group, unit, weighting). Missing cell values are excluded and the remaining
    weights renormalised; `weight_coverage` < 1 reports that. All-missing -> null (nothing invented)."""
    out = []
    cols = STD_COLS + (GFS_EXTRA_COLS if vector else [])
    for wname in ("w_area", "w_area_landmask"):
        w = weights[[unit, "cell_id", wname]].rename(columns={wname: "w"})
        m = grid[[*group, "cell_id", *cols]].merge(w, on="cell_id", how="inner")
        res = m[[*group, unit]].drop_duplicates().set_index([*group, unit])
        g = m.groupby([*group, unit])
        for c in cols:
            present = m[c].notna()
            num = (m[c].fillna(0) * m["w"]).groupby([m[k] for k in [*group, unit]]).sum()
            den = (m["w"] * present).groupby([m[k] for k in [*group, unit]]).sum()
            res[c] = (num / den).where(den > 0)
            if c == cols[0]:
                res["weight_coverage"] = den
        res["n_cells"] = g["cell_id"].nunique()
        res["weighting"] = wname.removeprefix("w_")
        out.append(res.reset_index())
    df = pd.concat(out, ignore_index=True)
    df = df.rename(columns={"wind10m_speed_ms": "wind10m_speed_mean_ms", "wind100m_speed_ms": "wind100m_speed_mean_ms"})
    if vector:
        # Magnitude of the averaged components (<= mean of speeds; equal only if all directions agree).
        df["wind10m_vector_mean_speed_ms"] = np.hypot(df["u10m_ms"], df["v10m_ms"])
        df["wind100m_vector_mean_speed_ms"] = np.hypot(df["u100m_ms"], df["v100m_ms"])
        df = df.rename(columns={c: c.replace("_ms", "_mean_ms") for c in GFS_EXTRA_COLS})
    return df


def summaries(gfs, era5, wd, ws, districts):
    gk = ["model", "init_utc", "step_h", "valid_utc", "availability_ts_utc"]
    ek = ["model", "valid_utc"]
    dist_meta = districts[["district_id", "district_name", "state"]]
    d_g = aggregate(gfs, wd, "district_id", gk, vector=True).merge(dist_meta, on="district_id")
    d_e = aggregate(era5, wd, "district_id", ek, vector=False).merge(dist_meta, on="district_id")
    s_g = aggregate(gfs, ws, "state", gk, vector=True)
    s_e = aggregate(era5, ws, "state", ek, vector=False)
    def finish(df, unit):
        df["valid_ist"] = df["valid_utc"].dt.tz_convert(TZ_IST)
        df["valid_date_ist"] = df["valid_ist"].dt.date
        df["dataset_kind"] = np.where(df["model"] == "GFS", "forecast_native_grib2", "reanalysis_via_open_meteo_api")
        keys = ["model", "init_utc", "valid_utc", unit, "weighting"]
        for k in keys:
            if k not in df:
                df[k] = pd.NaT
        return df.sort_values(keys, na_position="first").reset_index(drop=True)
    return finish(pd.concat([d_g, d_e], ignore_index=True), "district_id"), finish(pd.concat([s_g, s_e], ignore_index=True), "state")


# ------------------------------------------------------------------ lookup
def lookup(lat, lon, valid_utc, gfs, era5, msg, static) -> dict:
    clat, clon = spatial.nearest_cell(lat, lon)
    cid = spatial.cell_id(clat, clon)
    v = pd.Timestamp(valid_utc)
    out = {"query": {"lat": lat, "lon": lon, "valid_utc": v.isoformat(), "valid_ist": v.tz_convert(TZ_IST).isoformat()},
           "selected_cell": {"cell_id": cid, "lat": clat, "lon": clon, "resolution_deg": 0.25,
                             "footprint": [clat - 0.125, clon - 0.125, clat + 0.125, clon + 0.125],
                             "distance_to_centre_km": round(spatial.haversine_km(lat, lon, clat, clon), 3),
                             "rule": "cell whose 0.25 deg footprint contains the point (nearest grid centre)",
                             "gfs_lsm": None, "gfs_orog_m": None},
           "gfs": [], "era5": None}
    srow = static[static.cell_id == cid]
    if len(srow):
        out["selected_cell"]["gfs_lsm"] = float(srow["lsm"].iloc[0])
        out["selected_cell"]["gfs_orog_m"] = round(float(srow["orog_m"].iloc[0]), 1)
    for r in gfs[(gfs.cell_id == cid) & (gfs.valid_utc == v)].sort_values("init_utc").itertuples():
        m = msg[(msg.init_utc == r.init_utc) & (msg.step_h == r.step_h) & msg.column.isin([c for c, *_ in GFS_VARS.values()])]
        out["gfs"].append({
            "model": "GFS 0.25 (pgrb2.0p25)", "init_utc": r.init_utc.isoformat(), "lead_h": int(r.step_h),
            "availability_upper_bound_utc": r.availability_ts_utc.isoformat(),
            "original": {"TMP_2m_K": r.tmp2m_k, "DPT_2m_K": r.dpt2m_k, "RH_2m_pct": r.rh2m_pct, "UGRD_10m_ms": r.ugrd10m_ms,
                         "VGRD_10m_ms": r.vgrd10m_ms, "UGRD_100m_ms": r.ugrd100m_ms, "VGRD_100m_ms": r.vgrd100m_ms},
            "standardised": {c: round(float(getattr(r, c)), 3) for c in STD_COLS},
            "provenance": m[["column", "source_file_id", "s3_object_key", "byte_start", "byte_end"]].to_dict("records")})
    e = era5[(era5.cell_id == cid) & (era5.valid_utc == v)]
    if len(e):
        r = e.iloc[0]
        out["era5"] = {"model": "ERA5 via Open-Meteo archive API (retrospective; not a forecast feature)",
                       "returned_lat": r.returned_lat, "returned_lon": r.returned_lon,
                       "original": {k: r[f"{k}_orig"] for k in ERA5_ORIG}, "original_units": ERA5_ORIG,
                       "standardised": {c: round(float(r[c]), 3) for c in STD_COLS},
                       "provenance": {"source_file_id": r.source_file_id, "bronze_version": int(r.bronze_version)}}
    return json.loads(json.dumps(out, default=lambda o: o.item() if hasattr(o, "item") else str(o)))


# ------------------------------------------------------------------ checks
DOCUMENTED_LIMITATIONS = [
    "GFS availability is the AWS S3 Last-Modified time (upper bound for the stored object), not NCEP publication time",
    "ERA5 is received through Open-Meteo; processing beyond coordinate checks is unverified; wind speed only (no u/v)",
    "GFS land-sea mask is binary 0/1, not a land fraction",
    "coastal and border cells retain sea / foreign-territory influence under both weightings",
    "geoBoundaries ADM1 is labelled 2011 but contains post-2019 units (Ladakh, DNH&DD); ADM2 has 735 features vs metadata 736",
    "Mahe (Puducherry) overlaps the Kerala ADM1 polygon by 12%; not assigned to Kerala",
]


def coverage_checks(gfs, era5, msg, plan, dh, sh, wd, ws, cov, issues) -> dict:
    rep = {}
    # Required variables and heights
    rep["gfs_variables"] = sorted(msg.loc[msg.column.isin([v[0] for v in GFS_VARS.values()]),
                                          ["grib_shortName", "grib_level", "grib_units"]].drop_duplicates().astype(str).agg(" ".join, axis=1))
    rep["gfs_all_message_checks_pass"] = bool(msg.filter(like="check_").all().all())
    rep["gfs_missing_values"] = int(gfs[list(v[0] for v in GFS_VARS.values())].isna().sum().sum())
    rep["era5_missing_values"] = int(era5[[f"{k}_orig" for k in ERA5_ORIG]].isna().sum().sum())
    rep["gfs_unique_keys"] = not gfs.duplicated(["model", "init_utc", "valid_utc", "cell_id"]).any()
    rep["era5_unique_keys"] = not era5.duplicated(["valid_utc", "cell_id"]).any()
    rep["gfs_runs"] = sorted(str(t) for t in gfs.init_utc.unique())
    rep["gfs_lead_consistent"] = bool(((gfs.valid_utc - gfs.init_utc) == pd.to_timedelta(gfs.step_h, unit="h")).all())
    # Overlapping runs: valid hours shared by >= 2 runs
    runs_per_valid = gfs.groupby("valid_utc")["init_utc"].nunique()
    rep["valid_hours_with_2plus_runs"] = int((runs_per_valid >= 2).sum())
    pairs = []
    inits = sorted(gfs.init_utc.unique())
    for a in inits:
        for b in inits:
            if a < b:
                n = len(set(gfs.loc[gfs.init_utc == a, "valid_utc"]) & set(gfs.loc[gfs.init_utc == b, "valid_utc"]))
                if n:
                    pairs.append({"run_a": str(a), "run_b": str(b), "shared_valid_hours": n})
    rep["overlapping_run_pairs"] = pairs
    # Hourly coverage of each IST delivery day: every UTC hour instant inside [00:00 IST, 24:00 IST)
    day_cov = []
    era5_hours = set(era5.valid_utc)
    for d in config.weather_dates():
        start, end = config.delivery_window_utc(d)
        hours = pd.date_range(pd.Timestamp(start).ceil("h"), pd.Timestamp(end) - pd.Timedelta(seconds=1), freq="h")
        prim = next((x["primary"] for x in plan["days"] if x["delivery_date"] == d.isoformat()), None)
        pinit = pd.Timestamp(prim["init_utc"]) if prim else None
        g_hours = set(gfs.loc[gfs.init_utc == pinit, "valid_utc"]) if pinit is not None else set()
        bracket = {pd.Timestamp(start).floor("h"), pd.Timestamp(end).ceil("h")}
        day_cov.append({"delivery_date": d.isoformat(), "ist_window_utc": [str(start), str(end)], "hours_in_window": len(hours),
                        "primary_run": str(pinit), "gfs_primary_hours_present": len(set(hours) & g_hours),
                        "gfs_bracketing_hours_present": bracket <= g_hours,
                        "era5_hours_present": len(set(hours) & era5_hours)})
    rep["delivery_day_coverage"] = day_cov
    rep["era5_hours"] = {"first": str(era5.valid_utc.min()), "last": str(era5.valid_utc.max()),
                         "n_hours": int(era5.valid_utc.nunique()),
                         "contiguous": bool((era5.valid_utc.drop_duplicates().sort_values().diff().dropna() == pd.Timedelta(hours=1)).all())}
    rep["ist_conversion_example"] = {"utc": "2026-09-05T18:30:00Z",
                                     "ist": str(pd.Timestamp("2026-09-05T18:30Z").tz_convert(TZ_IST))}
    # Spatial
    rep["district_weight_sums"] = {w: [float(wd.groupby("district_id")[w].sum().min()), float(wd.groupby("district_id")[w].sum().max())]
                                   for w in ("w_area", "w_area_landmask")}
    rep["state_weight_sums"] = {w: [float(ws.groupby("state")[w].sum().min()), float(ws.groupby("state")[w].sum().max())]
                                for w in ("w_area", "w_area_landmask")}
    rep["district_coverage_fraction_min"] = float(cov.coverage_fraction.min())
    rep["districts_without_cell_centre"] = cov.loc[cov.no_cell_centre, "district_name"].tolist()
    rep["districts_low_spatial_support"] = cov.loc[cov.low_spatial_support, "district_name"].tolist()
    rep["districts_landmask_fallback"] = cov.loc[cov.landmask_fallback, "district_name"].tolist()
    rep["cell_classes"] = wd.drop_duplicates("cell_id").cell_class.value_counts().to_dict()
    rep["mapped_cells"] = int(wd.cell_id.nunique())
    rep["mapped_cells_gfs_water"] = int((wd.drop_duplicates("cell_id").gfs_lsm < 0.5).sum())
    rep["summary_rows"] = {"district_hourly": len(dh), "state_hourly": len(sh)}
    rep["summary_null_values"] = {"district_hourly": int(dh[["t2m_c", "wind10m_speed_mean_ms"]].isna().sum().sum()),
                                  "state_hourly": int(sh[["t2m_c", "wind10m_speed_mean_ms"]].isna().sum().sum())}
    rep["summary_min_weight_coverage"] = float(min(dh.weight_coverage.min(), sh.weight_coverage.min()))
    # Terminology: a *failed check* is a violated validation rule (severity error); a *warning* is a
    # detected or documented property of the data that is kept and flagged; *limitations* are known
    # scope/evidence gaps. "0 failed checks" does not mean "no warnings".
    failed = [i for i in issues if i["severity"] == "error"]
    warnings = [i for i in issues if i["severity"] != "error"]
    if rep["mapped_cells_gfs_water"]:
        warnings.append({"check": "mapped_cells_gfs_water", "severity": "warning",
                         "detail": f"{rep['mapped_cells_gfs_water']} mapped cells are water in the GFS land mask; kept in w_area"})
    for name in rep["districts_without_cell_centre"]:
        warnings.append({"check": "district_without_cell_centre", "severity": "warning",
                         "detail": f"{name}: area-weighted from intersecting cells, flagged low_spatial_support"})
    rep["validation"] = {"n_failed_checks": len(failed), "failed_checks": failed,
                         "n_warnings": len(warnings), "warnings": warnings,
                         "documented_limitations": DOCUMENTED_LIMITATIONS}
    return rep


# ------------------------------------------------------------------ build
def build(store: BronzeStore, out_dir: Path, plan: dict) -> dict:
    man = store.read_manifest()
    def latest(prefix):
        rs = [r for r in man if r["logical_key"].startswith(prefix)]
        if not rs:
            raise SystemExit(f"missing Bronze objects: {prefix}")
        return rs[-1]
    a1, a2 = latest("geoboundaries/IND/ADM1/IND-"), latest("geoboundaries/IND/ADM2/IND-")
    b = spatial.build_boundaries((store.root / a1["local_path"]).read_bytes(), (store.root / a2["local_path"]).read_bytes(),
                                 config.STATES, a1["extra"], a2["extra"])
    for df, rec in ((b["districts"], a2), (b["states"], None)):
        if rec:
            df["boundary_source_file_id"] = rec["source_file_id"]
    b["states"]["boundary_source_file_id"] = np.where(b["states"]["method"] == "adm1_independent",
                                                      a1["source_file_id"], a2["source_file_id"])

    lattice = sorted({tuple(p) for r in latest_by_key(man, "era5_open_meteo/").values() for p in r["extra"]["lattice_points"]})
    gfs, msg, static, issues = build_gfs(store, lattice)
    era5, e_issues = build_era5(store)
    issues += e_issues

    # Land-sea mask: must be identical across runs to be used as a static weight.
    lsm_by_run = static.pivot(index="cell_id", columns="init_utc", values="lsm")
    lsm_constant = bool((lsm_by_run.nunique(axis=1) == 1).all())
    if not lsm_constant:
        issues.append({"check": "gfs_lsm_varies_between_runs", "severity": "warning", "detail": "first run used"})
    lsm = lsm_by_run.iloc[:, 0].to_dict()

    wd, cov = spatial.grid_weights(b["districts"], lattice, lsm, b["india_near"])
    ws = spatial.state_weights(wd)
    missing_cells = set(wd.cell_id) - set(gfs.cell_id) | set(wd.cell_id) - set(era5.cell_id)
    if missing_cells:
        issues.append({"check": "mapped_cells_missing_from_grid", "severity": "error", "detail": sorted(missing_cells)})
    dh, sh = summaries(gfs, era5, wd, ws, b["districts"])
    look = lookup(KOCHI["lat"], KOCHI["lon"], LOOKUP_VALID_UTC, gfs, era5, msg, static)
    look["query"]["place"] = KOCHI["name"]

    tables = {"gfs_grid_hourly": gfs, "gfs_message": msg, "gfs_static": static, "era5_grid_hourly": era5,
              "district_boundary": b["districts"], "state_boundary": b["states"],
              "state_boundary_comparison": b["comparison"], "district_state_assignment": b["borderline"],
              "grid_district_weight": wd, "grid_state_weight": ws, "district_coverage": cov,
              "district_hourly": dh, "state_hourly": sh}
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, df in tables.items():
        df.reset_index(drop=True).to_parquet(out_dir / f"{name}.parquet", index=False)
    (out_dir / "lookup_kochi.json").write_text(json.dumps(look, indent=1) + "\n")
    rep = coverage_checks(gfs, era5, msg, plan, dh, sh, wd, ws, cov, issues)
    rep["lsm_constant_across_runs"] = lsm_constant
    rep["gfs_grid_index_mismatches_vs_eccodes_nearest"] = gfs.attrs.get("grid_index_mismatches")
    rep["row_counts"] = {k: len(v) for k, v in tables.items()}
    rep["boundary_comparison"] = b["comparison"].round(4).to_dict("records")
    rep["schemas"] = {k: [f"{c}: {t}" for c, t in v.dtypes.items()] for k, v in tables.items()}
    (out_dir / "weather_dq_report.json").write_text(json.dumps(rep, indent=1, default=str) + "\n")
    return rep

