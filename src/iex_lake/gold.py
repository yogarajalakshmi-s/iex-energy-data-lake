"""Gold: one row per expected national DAM delivery interval (8,640), with point-in-time features.

Gold is a pure function of the Silver tables (no fetching). Outputs in data/gold/:
  dam_interval_gold.parquet      the Gold table (one row per delivery interval)
  gfs_run_selection.parquet      every (delivery day, collected GFS run) candidate and why it was/was not selected
  gold_weather_lineage.parquet   GRIB2 records behind every selected (run, valid hour)
  feature_registry.json          role, type, unit, derivation, lineage and availability policy of every column,
                                 plus the strict and assumption-based feature allowlists
  gold_dq_report.json            counts, nulls, selections and validation results

Point-in-time rules:
  * cutoff = 10:00 IST on D-1 for every interval of delivery day D (design assumption, not a verified rule);
  * a GFS run is eligible for D only if it covers every needed valid hour, variable and state, and the latest
    AWS upload time (S3 Last-Modified) of all its required GRIB2 records is <= cutoff; the latest eligible
    initialisation is selected, one run per delivery day;
  * hourly values are aligned to a 15-min interval by flooring its UTC start to the hour;
  * historical market features assume delivery day X's results are public at X-1 15:00 IST (secondary
    evidence, unverified) and use only days whose assumed availability is <= cutoff. They are NOT in the
    strict allowlist.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from . import config

TZ_IST = "Asia/Kolkata"
TS = "datetime64[us, UTC]"
TS_IST = "datetime64[us, Asia/Kolkata]"
INTERVALS_PER_DAY = 96
PRICE_CEILING = 10_000.0  # observed max = DAM ceiling (secondary evidence, M3)

STATES = {"Kerala": "kerala", "Sikkim": "sikkim", "Goa": "goa"}
# feature suffix -> (state_hourly column, unit, description)
WX_VARS = {
    "t2m_c": ("t2m_c", "degC", "2 m air temperature"),
    "d2m_c": ("d2m_c", "degC", "2 m dew point temperature"),
    "rh2m_pct": ("rh2m_pct", "%", "2 m relative humidity"),
    "wind10m_ms": ("wind10m_speed_mean_ms", "m/s", "10 m wind speed (area-weighted mean of cell speeds)"),
    "wind100m_ms": ("wind100m_speed_mean_ms", "m/s", "100 m wind speed (area-weighted mean of cell speeds)"),
}
# GRIB2 records every selected (run, valid hour) needs: the five features derive from these seven.
REQUIRED_GFS_RECORDS = ("tmp2m_k", "dpt2m_k", "rh2m_pct", "ugrd10m_ms", "vgrd10m_ms", "ugrd100m_ms", "vgrd100m_ms")
GFS_WEIGHTING = "area"  # primary; area_landmask and district summaries stay in Silver

# Market results of delivery day X assumed public at (X 00:00 IST + offset) = X-1 15:00 IST.
ASSUMED_RESULTS_OFFSET = pd.Timedelta(hours=-9)
MKT_LAGS_DAYS = (1, 7)
MKT_ROLL_DAYS = 7


# ------------------------------------------------------------------ spine
def cutoff_utc(d: date) -> pd.Timestamp:
    return pd.Timestamp(config.forecast_cutoff_utc(d)).tz_convert("UTC")


def spine(start: date = config.IEX_START, end: date = config.IEX_END) -> pd.DataFrame:
    """Expected calendar, built from the approved window only (never from observed records)."""
    days = pd.date_range(start, end, freq="D")
    n = len(days)
    day0 = np.repeat(days.tz_localize(TZ_IST), INTERVALS_PER_DAY)
    k = np.tile(np.arange(INTERVALS_PER_DAY), n)
    s_ist = pd.DatetimeIndex(day0) + pd.to_timedelta(k * 15, unit="min")
    df = pd.DataFrame({
        "delivery_date": [d.date() for d in np.repeat(days, INTERVALS_PER_DAY)],
        "interval_no": (k + 1).astype("int16"),
    })
    df["interval_start_ist"] = s_ist.as_unit("us")
    df["interval_end_ist"] = (s_ist + pd.Timedelta(minutes=15)).as_unit("us")
    df["interval_start_utc"] = df.interval_start_ist.dt.tz_convert("UTC")
    df["interval_end_utc"] = df.interval_end_ist.dt.tz_convert("UTC")
    cut = {d: cutoff_utc(d) for d in df.delivery_date.unique()}
    df["cutoff_utc"] = df.delivery_date.map(cut).astype(TS)
    df["cutoff_ist"] = df.cutoff_utc.dt.tz_convert(TZ_IST)
    df["cutoff_is_assumption"] = True
    # Hourly alignment: floor the UTC start. 00:00 IST = 18:30Z -> 18Z (valid 23:30 IST on D-1).
    df["weather_hour_utc"] = df.interval_start_utc.dt.floor("h")
    return df


# ------------------------------------------------------------------ target + retrospective
def attach_target(sp: pd.DataFrame, national: pd.DataFrame, area: pd.DataFrame, iex_issues: pd.DataFrame) -> tuple[pd.DataFrame, dict]:
    key = ["delivery_date", "interval_no"]
    nat = national.drop_duplicates(key, keep="first").copy()  # Silver already keys uniquely; defensive
    nat["interval_no"] = nat.interval_no.astype("int16")
    cols = {"mcp_rs_per_mwh": "target_mcp_rs_per_mwh", "source_file_id": "target_source_file_id",
            "bronze_sha256": "target_bronze_sha256", "bronze_version": "target_bronze_version",
            "source_record_index": "target_source_record_index", "first_retrieved_utc": "target_first_retrieved_utc",
            "invalid_timestamp": "target_invalid_timestamp", "is_duplicate": "target_is_duplicate",
            "has_conflict": "target_has_conflict",
            "mcv_mw": "retro_mcv_mw", "mcv_mwh": "retro_mcv_mwh", "purchase_bid_mw": "retro_purchase_bid_mw",
            "sell_bid_mw": "retro_sell_bid_mw", "final_scheduled_volume_mw": "retro_final_scheduled_volume_mw",
            "congestion": "retro_congestion", "interval_start_utc": "_silver_start_utc"}
    df = sp.merge(nat[key + list(cols)].rename(columns=cols), on=key, how="left", validate="one_to_one")
    has_row = df["_silver_start_utc"].notna()
    timestamp_mismatch = int((has_row & (df["_silver_start_utc"] != df.interval_start_utc)).sum())
    df = df.drop(columns="_silver_start_utc")
    df["target_is_missing"] = df.target_mcp_rs_per_mwh.isna()
    reason = pd.Series(np.where(~has_row, "no_source_record", "missing_value"), index=df.index)
    df["target_missing_reason"] = reason.where(df.target_is_missing)
    df["target_publication_ts_status"] = "unknown"
    for c in ("target_invalid_timestamp", "target_is_duplicate", "target_has_conflict"):
        df[c] = df[c].astype("boolean")
    df["target_at_price_ceiling"] = (df.target_mcp_rs_per_mwh >= PRICE_CEILING).astype("boolean").where(~df.target_is_missing)
    bad = iex_issues.loc[iex_issues.check == "mcv_exceeds_bids", key].astype({"interval_no": "int16"})
    df["target_mcv_exceeds_bids"] = df.set_index(key).index.isin(bad.set_index(key).index)

    a = area.copy()
    a["interval_no"] = a.interval_no.astype("int16")
    ag = a.groupby(key).agg(retro_area_price_min_rs_per_mwh=("area_price_rs_per_mwh", "min"),
                            retro_area_price_max_rs_per_mwh=("area_price_rs_per_mwh", "max"),
                            retro_n_distinct_area_prices=("area_price_rs_per_mwh", "nunique"),
                            retro_uncongested_area_price_mismatch=("uncongested_price_mismatch", "any")).reset_index()
    df = df.merge(ag, on=key, how="left", validate="one_to_one")
    return df, {"spine_vs_silver_timestamp_mismatches": timestamp_mismatch}


# ------------------------------------------------------------------ GFS run selection
def evaluate_runs(sp: pd.DataFrame, msg: pd.DataFrame, state_hourly: pd.DataFrame) -> pd.DataFrame:
    """One row per (delivery day, collected GFS run) where the run covers >= 1 needed valid hour."""
    req = msg[msg.column.isin(REQUIRED_GFS_RECORDS)]
    checks = [c for c in req.columns if c.startswith("check_")]
    rec_ok = req[checks].all(axis=1) & (req.n_missing == 0)
    sh = state_hourly[(state_hourly.model == "GFS") & (state_hourly.weighting == GFS_WEIGHTING)]
    wx_cols = [v[0] for v in WX_VARS.values()]
    days = sp.groupby("delivery_date").agg(cutoff_utc=("cutoff_utc", "first"),
                                           hours=("weather_hour_utc", lambda s: frozenset(s)))
    rows = []
    for init, m in req.assign(_ok=rec_ok).groupby("init_utc"):
        per_hour = m.groupby("valid_utc").agg(cols=("column", frozenset), ok=("_ok", "all"))
        rec_complete = {v for v, r in per_hour.iterrows() if r.cols >= set(REQUIRED_GFS_RECORDS) and r.ok}
        s = sh[sh.init_utc == init]
        s_ok = s[s.state.isin(STATES) & s[wx_cols].notna().all(axis=1)].groupby("valid_utc").state.nunique()
        state_complete = set(s_ok[s_ok == len(STATES)].index)
        for d, r in days.iterrows():
            need = r.hours
            covered = need & set(per_hour.index)
            if not covered:
                continue
            missing_rec = sorted(need - rec_complete)
            missing_state = sorted(need - state_complete)
            complete = not missing_rec and not missing_state
            used = m[m.valid_utc.isin(need)]
            avail = used.availability_ts_utc
            run_avail = pd.NaT if avail.isna().any() else avail.max()
            # timing first (a run started or uploaded after the cutoff can never be used), then completeness
            if init > r.cutoff_utc:
                status = "initialised_after_cutoff"
            elif pd.isna(run_avail):
                status = "availability_unknown"
            elif run_avail > r.cutoff_utc:
                status = "available_after_cutoff"
            elif not complete:
                status = "incomplete_coverage"
            else:
                status = "eligible"
            rows.append({"delivery_date": d, "cutoff_utc": r.cutoff_utc, "init_utc": init,
                         "required_valid_hours": len(need), "covered_valid_hours": len(covered),
                         "valid_hours_missing_records": len(missing_rec), "valid_hours_missing_state_values": len(missing_state),
                         "complete": complete, "required_records_used": len(used),
                         "run_availability_utc": run_avail,
                         "availability_basis": "aws_s3_last_modified_max_over_required_records",
                         "margin_to_cutoff_min": (r.cutoff_utc - run_avail).total_seconds() / 60 if pd.notna(run_avail) else np.nan,
                         "status": status})
    cand = pd.DataFrame(rows, columns=["delivery_date", "cutoff_utc", "init_utc", "required_valid_hours", "covered_valid_hours",
                                       "valid_hours_missing_records", "valid_hours_missing_state_values", "complete",
                                       "required_records_used", "run_availability_utc", "availability_basis",
                                       "margin_to_cutoff_min", "status"])
    cand["selected"] = False
    elig = cand[cand.status == "eligible"]
    if len(elig):
        best = elig.groupby("delivery_date").init_utc.transform("max") == elig.init_utc
        cand.loc[elig.index[best.values], "selected"] = True
        cand.loc[elig.index[~best.values], "status"] = "eligible_not_selected"
        cand.loc[cand.selected, "status"] = "selected"
    for c in ("cutoff_utc", "init_utc", "run_availability_utc"):
        cand[c] = cand[c].astype(TS)
    return cand.sort_values(["delivery_date", "init_utc"]).reset_index(drop=True)


def attach_weather(df: pd.DataFrame, cand: pd.DataFrame, state_hourly: pd.DataFrame) -> pd.DataFrame:
    sel = cand[cand.selected].set_index("delivery_date")
    assert sel.index.is_unique, "more than one run selected for a delivery day"
    df["wx_gfs_init_utc"] = df.delivery_date.map(sel.init_utc).astype(TS)
    df["wx_gfs_run_availability_utc"] = df.delivery_date.map(sel.run_availability_utc).astype(TS)
    df["wx_gfs_availability_basis"] = np.where(df.wx_gfs_init_utc.notna(), "aws_s3_last_modified_upper_bound", None)

    sh = state_hourly[(state_hourly.model == "GFS") & (state_hourly.weighting == GFS_WEIGHTING)]
    wide = sh.pivot_table(index=["init_utc", "valid_utc"], columns="state",
                          values=[v[0] for v in WX_VARS.values()], aggfunc="first")
    wide.columns = [f"wx_gfs_{STATES[st]}_{next(k for k, v in WX_VARS.items() if v[0] == col)}" for col, st in wide.columns]
    wide = wide.reset_index().rename(columns={"init_utc": "wx_gfs_init_utc", "valid_utc": "weather_hour_utc"})
    steps = sh.drop_duplicates(["init_utc", "valid_utc"]).set_index(["init_utc", "valid_utc"]).step_h
    wide["wx_gfs_lead_h"] = [steps.get((i, v)) for i, v in zip(wide.wx_gfs_init_utc, wide.weather_hour_utc)]
    df = df.merge(wide, on=["wx_gfs_init_utc", "weather_hour_utc"], how="left", validate="many_to_one")
    df["wx_gfs_valid_utc"] = df.weather_hour_utc.where(df.wx_gfs_lead_h.notna()).astype(TS)
    df["wx_gfs_lead_h"] = df.wx_gfs_lead_h.astype("Int16")
    feat = wx_feature_columns()
    df["wx_gfs_available"] = df[feat].notna().all(axis=1)
    covered_days = set(cand.delivery_date)
    reason = pd.Series(np.where(df.delivery_date.isin(covered_days), "no_eligible_complete_run",
                                "outside_supplementary_window"), index=df.index)
    df["wx_missing_reason"] = reason.where(~df.wx_gfs_available)
    return df


def attach_era5(df: pd.DataFrame, state_hourly: pd.DataFrame) -> pd.DataFrame:
    e = state_hourly[(state_hourly.model == "ERA5") & (state_hourly.weighting == GFS_WEIGHTING)]
    wide = e.pivot_table(index="valid_utc", columns="state", values=[v[0] for v in WX_VARS.values()], aggfunc="first")
    wide.columns = [f"retro_era5_{STATES[st]}_{next(k for k, v in WX_VARS.items() if v[0] == col)}" for col, st in wide.columns]
    wide = wide.reset_index().rename(columns={"valid_utc": "weather_hour_utc"})
    return df.merge(wide, on="weather_hour_utc", how="left", validate="many_to_one")


def wx_feature_columns() -> list[str]:
    return [f"wx_gfs_{s}_{v}" for s in STATES.values() for v in WX_VARS]


def era5_columns() -> list[str]:
    return [f"retro_era5_{s}_{v}" for s in STATES.values() for v in WX_VARS]


def weather_lineage(cand: pd.DataFrame, sp: pd.DataFrame, msg: pd.DataFrame) -> pd.DataFrame:
    sel = cand[cand.selected][["delivery_date", "init_utc"]]
    hours = sp[["delivery_date", "weather_hour_utc"]].drop_duplicates()
    need = sel.merge(hours, on="delivery_date").rename(columns={"weather_hour_utc": "valid_utc"})
    keep = ["init_utc", "valid_utc", "step_h", "column", "s3_object_key", "byte_start", "byte_end",
            "source_file_id", "bronze_sha256", "availability_ts_utc", "availability_ts_source", "publication_ts_status"]
    lin = need.merge(msg[msg.column.isin(REQUIRED_GFS_RECORDS)][keep], on=["init_utc", "valid_utc"], how="left")
    return lin.sort_values(["delivery_date", "valid_utc", "column"]).reset_index(drop=True)


# ------------------------------------------------------------------ historical market features
def latest_available_delivery_date(cut_utc: pd.Timestamp, offset: pd.Timedelta = ASSUMED_RESULTS_OFFSET) -> date:
    """Latest delivery date X whose results are assumed public by the cutoff: X 00:00 IST + offset <= cutoff."""
    return (cut_utc.tz_convert(TZ_IST) - offset).floor("D").date()


def market_features(df: pd.DataFrame, offset: pd.Timedelta = ASSUMED_RESULTS_OFFSET) -> pd.DataFrame:
    """Lags by delivery timestamp (start - L days), each source day checked against the cutoff."""
    obs = df.set_index("interval_start_utc")[["target_mcp_rs_per_mwh", "retro_mcv_mw"]]
    latest = df.delivery_date.map({d: latest_available_delivery_date(c, offset)
                                   for d, c in df.groupby("delivery_date").cutoff_utc.first().items()})
    df["mkt_assumed_latest_available_delivery_date"] = latest

    def lag(col, days):
        src_date = df.delivery_date - timedelta(days=days)
        eligible = (src_date <= latest).to_numpy()
        val = obs[col].reindex(df.interval_start_utc - pd.Timedelta(days=days)).to_numpy()
        return np.where(eligible, val, np.nan)

    for L in MKT_LAGS_DAYS:
        df[f"mkt_mcp_lag{L}d_same_block_rs_per_mwh"] = lag("target_mcp_rs_per_mwh", L)
        df[f"mkt_mcv_lag{L}d_same_block_mw"] = lag("retro_mcv_mw", L)
    window = np.column_stack([lag("target_mcp_rs_per_mwh", L) for L in range(1, MKT_ROLL_DAYS + 1)])
    # all 7 observations must exist and be eligible: never a mean over unavailable or missing days
    df[f"mkt_mcp_mean_{MKT_ROLL_DAYS}d_same_block_rs_per_mwh"] = np.where(np.isnan(window).any(axis=1), np.nan, window.mean(axis=1))

    daily = df.groupby("delivery_date").agg(mcp_mean=("target_mcp_rs_per_mwh", "mean"), mcp_min=("target_mcp_rs_per_mwh", "min"),
                                            mcp_max=("target_mcp_rs_per_mwh", "max"), mcv_mean=("retro_mcv_mw", "mean"),
                                            n=("target_mcp_rs_per_mwh", "count"), n_mcv=("retro_mcv_mw", "count"))
    prev = df.delivery_date - timedelta(days=1)
    ok = (prev <= latest).to_numpy()
    d = daily.reindex(prev)
    full = ok & (d.n.to_numpy() == INTERVALS_PER_DAY)
    full_mcv = ok & (d.n_mcv.to_numpy() == INTERVALS_PER_DAY)
    for src, name in (("mcp_mean", "mkt_mcp_prev_day_mean_rs_per_mwh"), ("mcp_min", "mkt_mcp_prev_day_min_rs_per_mwh"),
                      ("mcp_max", "mkt_mcp_prev_day_max_rs_per_mwh")):
        df[name] = np.where(full, d[src].to_numpy(), np.nan)
    df["mkt_mcv_prev_day_mean_mw"] = np.where(full_mcv, d.mcv_mean.to_numpy(), np.nan)

    feats = mkt_feature_columns()
    first = df.delivery_date.min()
    deepest = df.delivery_date - timedelta(days=max(max(MKT_LAGS_DAYS), MKT_ROLL_DAYS))
    any_null = df[feats].isna().any(axis=1)
    reason = pd.Series(np.where(deepest < first, "before_collected_history",
                                "source_missing_or_not_available_at_cutoff"), index=df.index)
    df["mkt_missing_reason"] = reason.where(any_null)
    return df


def mkt_feature_columns() -> list[str]:
    return ([f"mkt_mcp_lag{L}d_same_block_rs_per_mwh" for L in MKT_LAGS_DAYS]
            + [f"mkt_mcv_lag{L}d_same_block_mw" for L in MKT_LAGS_DAYS]
            + [f"mkt_mcp_mean_{MKT_ROLL_DAYS}d_same_block_rs_per_mwh", "mkt_mcp_prev_day_mean_rs_per_mwh",
               "mkt_mcp_prev_day_min_rs_per_mwh", "mkt_mcp_prev_day_max_rs_per_mwh", "mkt_mcv_prev_day_mean_mw"])


# ------------------------------------------------------------------ calendar
def calendar(df: pd.DataFrame) -> pd.DataFrame:
    s = df.interval_start_ist
    df["cal_interval_of_day"] = df.interval_no.astype("int16")
    df["cal_hour_ist"] = s.dt.hour.astype("int16")
    df["cal_day_of_week_ist"] = s.dt.day_of_week.astype("int16")
    df["cal_is_weekend_ist"] = s.dt.day_of_week >= 5
    df["cal_month_ist"] = s.dt.month.astype("int16")
    return df


# ------------------------------------------------------------------ registry
STRICT = ("conditional on the provisional cutoff (10:00 IST D-1, a design assumption): "
          "deterministic, or source availability timestamp recorded and <= cutoff")
ASSUMED = ("assumed: delivery day X results public at X-1 15:00 IST (secondary evidence, unverified); "
           "source day used only if assumed availability <= cutoff; values are the 2026-11-28 API snapshot, not original publications")
NEVER = "not available at cutoff (target-interval outcome or retrospective)"
SILVER_NAT = "silver/iex/national_interval (Bronze IEX market-snapshot JSON)"
SILVER_AREA = "silver/iex/area_interval (Bronze IEX area-price JSON)"
SILVER_SH = "silver/weather/state_hourly (GFS 0.25 GRIB2 via gfs_grid_hourly x grid_state_weight)"


def registry_entries() -> list[dict]:
    E = []

    def add(name, role, unit, derivation, lineage, policy):
        E.append({"name": name, "role": role, "unit": unit, "derivation": derivation,
                  "source_lineage": lineage, "availability_policy": policy})

    add("delivery_date", "key", None, "IST delivery date from the independently generated calendar", "config window", "n/a")
    add("interval_no", "key", None, "1-96, (minutes since 00:00 IST)/15 + 1", "config window", "n/a")
    for c, d in (("interval_start_ist", "block start, Asia/Kolkata"), ("interval_end_ist", "block end; 24:00 = next day 00:00 IST"),
                 ("interval_start_utc", "start - 5:30"), ("interval_end_utc", "end - 5:30")):
        add(c, "metadata", "timestamp", d, "calendar", "n/a")
    add("cutoff_utc", "metadata", "timestamp", "10:00 IST on D-1 in UTC (04:30Z); same for all 96 blocks", "design assumption", "n/a")
    add("cutoff_ist", "metadata", "timestamp", "cutoff_utc in IST", "design assumption", "n/a")
    add("cutoff_is_assumption", "metadata", None, "true: cutoff is not a verified market rule", "M1", "n/a")
    add("weather_hour_utc", "metadata", "timestamp", "floor(interval_start_utc, 1 h): hourly value used for this block", "calendar", "n/a")

    add("target_mcp_rs_per_mwh", "target", "Rs/MWh", "national DAM MCP (Unconstrained) as published", SILVER_NAT, NEVER)
    for c, d in (("target_is_missing", "no Silver row or null MCP"), ("target_missing_reason", "no_source_record / missing_value"),
                 ("target_source_file_id", "Bronze source_file_id of the target"), ("target_bronze_sha256", "Bronze object hash"),
                 ("target_bronze_version", "Bronze version selected in Silver"),
                 ("target_source_record_index", "position in the response's data array"),
                 ("target_first_retrieved_utc", "first retrieval of that Bronze version (not publication)"),
                 ("target_publication_ts_status", "always 'unknown': IEX publication times not available")):
        add(c, "metadata", None, d, SILVER_NAT, "n/a")
    for c, d in (("target_invalid_timestamp", "Silver invalid_timestamp"), ("target_is_duplicate", "Silver is_duplicate"),
                 ("target_has_conflict", "Silver has_conflict"), ("target_at_price_ceiling", f"target MCP >= {PRICE_CEILING:.0f}"),
                 ("target_mcv_exceeds_bids", "Silver dq_issues mcv_exceeds_bids for this interval")):
        add(c, "target_quality_flag", None, d, SILVER_NAT, NEVER + "; derived from the target record")

    for c, u, d in (("retro_mcv_mw", "MW", "target-interval MCV"), ("retro_mcv_mwh", "MWh", "MCV x 0.25"),
                    ("retro_purchase_bid_mw", "MW", "target-interval purchase bids"), ("retro_sell_bid_mw", "MW", "target-interval sell bids"),
                    ("retro_final_scheduled_volume_mw", "MW", "back-filled at T+2"), ("retro_congestion", None, "target-interval congestion")):
        add(c, "retrospective_diagnostic", u, d, SILVER_NAT, NEVER)
    for c, u, d in (("retro_area_price_min_rs_per_mwh", "Rs/MWh", "min of 13 area prices"),
                    ("retro_area_price_max_rs_per_mwh", "Rs/MWh", "max of 13 area prices"),
                    ("retro_n_distinct_area_prices", None, "distinct area prices"),
                    ("retro_uncongested_area_price_mismatch", None, "Silver uncongested_price_mismatch for any area")):
        add(c, "retrospective_diagnostic", u, d, SILVER_AREA, NEVER)

    for c, d in (("cal_interval_of_day", "= interval_no"), ("cal_hour_ist", "IST hour of block start"),
                 ("cal_day_of_week_ist", "0 = Monday"), ("cal_is_weekend_ist", "Saturday or Sunday"),
                 ("cal_month_ist", "IST month")):
        add(c, "feature_strict", None, d, "calendar", STRICT)

    for s in STATES:
        for v, (col, unit, desc) in WX_VARS.items():
            add(f"wx_gfs_{STATES[s]}_{v}", "feature_strict", unit,
                f"{s} {desc}; area-weighted state mean ('{GFS_WEIGHTING}' weights) of the selected GFS run at weather_hour_utc",
                SILVER_SH + f".{col}; records in gold_weather_lineage", STRICT + " (run = max S3 Last-Modified over required records)")
    add("wx_gfs_lead_h", "feature_strict", "h", "valid - init of the selected run", SILVER_SH, STRICT)
    add("wx_gfs_available", "feature_strict", None, "all 15 GFS features non-null", "derived", STRICT)
    add("wx_missing_reason", "metadata", None, "outside_supplementary_window / no_eligible_complete_run", "gfs_run_selection", "n/a")
    for c, d in (("wx_gfs_init_utc", "initialisation of the selected run"),
                 ("wx_gfs_run_availability_utc", "max S3 Last-Modified over the run's required records"),
                 ("wx_gfs_availability_basis", "aws_s3_last_modified_upper_bound (not NCEP publication)"),
                 ("wx_gfs_valid_utc", "original forecast valid time used (= weather_hour_utc)")):
        add(c, "metadata", "timestamp" if c.endswith("utc") else None, d, "gfs_run_selection / gfs_message", "n/a")

    for s in STATES:
        for v, (col, unit, desc) in WX_VARS.items():
            add(f"retro_era5_{STATES[s]}_{v}", "retrospective_diagnostic", unit,
                f"{s} ERA5 {desc}, area-weighted, at weather_hour_utc",
                "silver/weather/state_hourly (ERA5 via Open-Meteo)", NEVER + "; reanalysis, never a feature")

    for L in MKT_LAGS_DAYS:
        add(f"mkt_mcp_lag{L}d_same_block_rs_per_mwh", "feature_assumption", "Rs/MWh",
            f"national MCP at interval_start - {L} day(s), null if that day is not assumed available", SILVER_NAT, ASSUMED)
        add(f"mkt_mcv_lag{L}d_same_block_mw", "feature_assumption", "MW",
            f"national MCV at interval_start - {L} day(s)", SILVER_NAT, ASSUMED)
    add(f"mkt_mcp_mean_{MKT_ROLL_DAYS}d_same_block_rs_per_mwh", "feature_assumption", "Rs/MWh",
        f"mean of same-block MCP at lags 1..{MKT_ROLL_DAYS} days; null unless all {MKT_ROLL_DAYS} exist and are eligible", SILVER_NAT, ASSUMED)
    for c, d in (("mkt_mcp_prev_day_mean_rs_per_mwh", "mean"), ("mkt_mcp_prev_day_min_rs_per_mwh", "min"),
                 ("mkt_mcp_prev_day_max_rs_per_mwh", "max")):
        add(c, "feature_assumption", "Rs/MWh", f"{d} of the 96 MCPs of D-1; null unless eligible and complete", SILVER_NAT, ASSUMED)
    add("mkt_mcv_prev_day_mean_mw", "feature_assumption", "MW", "mean of the 96 MCVs of D-1", SILVER_NAT, ASSUMED)
    add("mkt_assumed_latest_available_delivery_date", "metadata", None, "latest delivery date assumed public by the cutoff", "policy", "n/a")
    add("mkt_missing_reason", "metadata", None, "before_collected_history / source_missing_or_not_available_at_cutoff", "derived", "n/a")
    return E


def registry(df: pd.DataFrame) -> dict:
    entries = registry_entries()
    for e in entries:
        e["dtype"] = str(df[e["name"]].dtype)
    strict = [e["name"] for e in entries if e["role"] == "feature_strict"]
    assumption = strict + [e["name"] for e in entries if e["role"] == "feature_assumption"]
    return {"table": "dam_interval_gold",
            "roles": {"key": "row identity", "target": "prediction target", "feature_strict": "model input, strictly eligible",
                      "feature_assumption": "model input only under the documented market-availability assumption",
                      "retrospective_diagnostic": "never a model input", "target_quality_flag": "derived from the target record; never a model input",
                      "metadata": "lineage, timing and coverage; not a model input"},
            "policies": {"cutoff": "10:00 IST on D-1 (design assumption, not a verified market rule)",
                         "market_results_availability": f"delivery day X assumed public at X 00:00 IST {ASSUMED_RESULTS_OFFSET} = X-1 15:00 IST",
                         "gfs_availability": "max AWS S3 Last-Modified over all required GRIB2 records of the run <= cutoff",
                         "alignment": "hourly value at floor(interval_start_utc, 1 h); no interpolation, no forward-fill"},
            "allowlists": {"strict": strict, "assumption_based": assumption},
            "columns": entries}


# ------------------------------------------------------------------ validation
def validate(df: pd.DataFrame, cand: pd.DataFrame, lineage: pd.DataFrame, reg: dict, extra: dict) -> dict:
    key = ["delivery_date", "interval_no"]
    wx = df[df.wx_gfs_available]
    strict, assume = set(reg["allowlists"]["strict"]), set(reg["allowlists"]["assumption_based"])
    roles = {e["name"]: e["role"] for e in reg["columns"]}
    forbidden = {c for c, r in roles.items() if r in ("target", "retrospective_diagnostic", "target_quality_flag", "metadata", "key")}
    lin_n = lineage.groupby(["init_utc", "valid_utc"]).size()
    lin_ok = lineage.source_file_id.notna() & lineage.bronze_sha256.notna()
    mkt_lag1_src_ok = (df.mkt_mcp_lag1d_same_block_rs_per_mwh.isna()
                       | ((df.delivery_date - timedelta(days=1)) <= df.mkt_assumed_latest_available_delivery_date))
    checks = {
        "row_count_matches_calendar": len(df) == extra["expected_rows"],
        "unique_delivery_intervals": not df.duplicated(key).any(),
        "every_day_has_96_intervals": bool((df.groupby("delivery_date").size() == INTERVALS_PER_DAY).all()),
        "spine_matches_silver_timestamps": extra["spine_vs_silver_timestamp_mismatches"] == 0,
        "cutoff_is_d_minus_1_1000_ist": bool(((df.cutoff_ist.dt.date == (df.delivery_date - timedelta(days=1)))
                                               & (df.cutoff_ist.dt.hour == 10) & (df.cutoff_ist.dt.minute == 0)).all()),
        "cutoff_constant_within_day": bool((df.groupby("delivery_date").cutoff_utc.nunique() == 1).all()),
        "weather_hour_is_utc_floor": bool((df.weather_hour_utc == df.interval_start_utc.dt.floor("h")).all()),
        "wx_valid_equals_weather_hour": bool((wx.wx_gfs_valid_utc == wx.weather_hour_utc).all()),
        "wx_lead_consistent": bool(((wx.wx_gfs_valid_utc - wx.wx_gfs_init_utc) == pd.to_timedelta(wx.wx_gfs_lead_h.astype(int), unit="h")).all()),
        "wx_run_available_by_cutoff": bool((wx.wx_gfs_run_availability_utc <= wx.cutoff_utc).all()),
        "wx_init_before_cutoff": bool((wx.wx_gfs_init_utc <= wx.cutoff_utc).all()),
        "one_gfs_run_per_delivery_day": bool((df.groupby("delivery_date").wx_gfs_init_utc.nunique() <= 1).all()),
        "selected_run_is_latest_eligible": bool(all(
            g.loc[g.selected, "init_utc"].max() == g.loc[g.status.isin(["selected", "eligible_not_selected"]), "init_utc"].max()
            for _, g in cand.groupby("delivery_date") if g.selected.any())),
        "wx_features_null_when_unavailable": bool(df.loc[~df.wx_gfs_available, wx_feature_columns()].isna().all().all()),
        "wx_missing_reason_iff_unavailable": bool((df.wx_missing_reason.isna() == df.wx_gfs_available).all()),
        "lineage_7_records_per_selected_hour": bool((lin_n == len(REQUIRED_GFS_RECORDS)).all() and lin_ok.all()),
        "mkt_lag_sources_assumed_available": bool(mkt_lag1_src_ok.all()),
        "allowlists_exclude_non_features": not (assume & forbidden),
        "strict_allowlist_excludes_market_history": not any(c.startswith("mkt_") for c in strict),
        "era5_not_in_allowlists": not any("era5" in c for c in assume),
        "registry_covers_all_columns": set(roles) == set(df.columns),
    }
    failed = [k for k, v in checks.items() if not v]
    warnings = []
    for reason, n in df.mkt_missing_reason.value_counts().items():
        warnings.append({"check": "mkt_features_null", "detail": f"{n} intervals: {reason}"})
    for c, label in (("target_mcv_exceeds_bids", "target intervals with MCV > a bid side (kept, flagged)"),
                     ("retro_uncongested_area_price_mismatch", "intervals with uncongested area-vs-national price mismatch (kept)")):
        n = int(df[c].fillna(False).sum())
        if n:
            warnings.append({"check": c, "detail": f"{n} {label}"})
    return {"checks": checks, "n_failed_checks": len(failed), "failed_checks": failed,
            "n_warnings": len(warnings), "warnings": warnings,
            "documented_limitations": [
                "cutoff 10:00 IST D-1 is a design assumption (DAM timeline is secondary evidence)",
                "market history features rely on an assumed publication time and on the 2026-11-28 snapshot, not original publications",
                "GFS availability is an S3 Last-Modified upper bound, not NCEP publication time",
                "weather covers 7 of 90 days and 3 states (Kerala, Sikkim, Goa): not representative of national weather",
                "no verified holiday calendar: no holiday features"]}


# ------------------------------------------------------------------ build
COLUMN_ORDER_PREFIXES = ("delivery_date", "interval_no", "interval_", "cutoff", "weather_hour", "target_", "cal_",
                         "wx_gfs_", "wx_", "mkt_", "retro_")


def assemble(national, area, iex_issues, msg, state_hourly, start=config.IEX_START, end=config.IEX_END,
             offset: pd.Timedelta = ASSUMED_RESULTS_OFFSET):
    sp = spine(start, end)
    df, extra = attach_target(sp, national, area, iex_issues)
    df = calendar(df)
    cand = evaluate_runs(sp, msg, state_hourly)
    df = attach_weather(df, cand, state_hourly)
    df = attach_era5(df, state_hourly)
    df = market_features(df, offset)
    lineage = weather_lineage(cand, sp, msg)
    extra["expected_rows"] = ((end - start).days + 1) * INTERVALS_PER_DAY
    order = [e["name"] for e in registry_entries()]
    df = df[order + [c for c in df.columns if c not in order]]
    reg = registry(df)
    return df.reset_index(drop=True), cand, lineage, reg, extra


def build(silver_iex: Path, silver_weather: Path, out_dir: Path, registry_copy: Path | None = None,
          start: date = config.IEX_START, end: date = config.IEX_END) -> dict:
    nat = pd.read_parquet(silver_iex / "national_interval.parquet")
    area = pd.read_parquet(silver_iex / "area_interval.parquet")
    iss = pd.read_parquet(silver_iex / "dq_issues.parquet")
    msg = pd.read_parquet(silver_weather / "gfs_message.parquet")
    sh = pd.read_parquet(silver_weather / "state_hourly.parquet")
    df, cand, lineage, reg, extra = assemble(nat, area, iss, msg, sh, start, end)
    val = validate(df, cand, lineage, reg, extra)

    out_dir.mkdir(parents=True, exist_ok=True)
    df.to_parquet(out_dir / "dam_interval_gold.parquet", index=False)
    cand.to_parquet(out_dir / "gfs_run_selection.parquet", index=False)
    lineage.to_parquet(out_dir / "gold_weather_lineage.parquet", index=False)
    reg_txt = json.dumps(reg, indent=1) + "\n"
    (out_dir / "feature_registry.json").write_text(reg_txt)
    if registry_copy:
        registry_copy.write_text(reg_txt)

    roles = pd.Series({e["name"]: e["role"] for e in reg["columns"]})
    sel = cand[cand.selected]
    rep = {
        "rows": len(df), "columns": df.shape[1], "delivery_days": int(df.delivery_date.nunique()),
        "first_interval": {"ist": str(df.interval_start_ist.iloc[0]), "utc": str(df.interval_start_utc.iloc[0])},
        "last_interval": {"ist": str(df.interval_start_ist.iloc[-1]), "utc": str(df.interval_start_utc.iloc[-1])},
        "columns_by_role": roles.value_counts().to_dict(),
        "allowlist_sizes": {k: len(v) for k, v in reg["allowlists"].items()},
        "target_missing": int(df.target_is_missing.sum()),
        "target_at_price_ceiling": int(df.target_at_price_ceiling.fillna(False).sum()),
        "weather_coverage": {"intervals_with_gfs_features": int(df.wx_gfs_available.sum()),
                             "intervals_without": int((~df.wx_gfs_available).sum()),
                             "missing_reason": df.wx_missing_reason.value_counts().to_dict(),
                             "days_with_gfs_features": sorted(str(d) for d in df.loc[df.wx_gfs_available, "delivery_date"].unique()),
                             "intervals_with_era5_diagnostics": int(df[era5_columns()].notna().all(axis=1).sum())},
        "selected_runs": [{"delivery_date": str(r.delivery_date), "init_utc": str(r.init_utc),
                           "run_availability_utc": str(r.run_availability_utc), "cutoff_utc": str(r.cutoff_utc),
                           "margin_to_cutoff_min": round(r.margin_to_cutoff_min, 1),
                           "lead_h_range": [int(df.loc[df.delivery_date == r.delivery_date, "wx_gfs_lead_h"].min()),
                                            int(df.loc[df.delivery_date == r.delivery_date, "wx_gfs_lead_h"].max())]}
                          for r in sel.itertuples()],
        "run_candidates": cand.assign(delivery_date=cand.delivery_date.astype(str)).astype(
            {c: str for c in ("cutoff_utc", "init_utc", "run_availability_utc")}).to_dict("records"),
        "market_history": {"assumed_latest_available_delivery_date_lag_days": sorted(
            {(d - l).days for d, l in zip(df.delivery_date, df.mkt_assumed_latest_available_delivery_date)}),
            "missing_reason": df.mkt_missing_reason.value_counts().to_dict()},
        "null_counts": {c: int(n) for c, n in df.isna().sum().items()},
        "validation": val,
        "schema": {c: str(t) for c, t in df.dtypes.items()},
    }
    (out_dir / "gold_dq_report.json").write_text(json.dumps(rep, indent=1, default=str) + "\n")
    return rep
