"""End-to-end validation of the real Bronze, Silver and Gold outputs (M6).

Re-derives key results from lower layers instead of trusting each layer's own report: Bronze hashes are
recomputed, Gold run availability / selection and market lags are recomputed from Silver, the Kochi lookup is
re-run. Writes one machine-readable report. Read-only: nothing is fetched or rebuilt.

    PYTHONPATH=src uv run python -m iex_lake.cli validate
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import timedelta
from pathlib import Path

import numpy as np
import pandas as pd

from . import config, gold, manifest, silver_weather
from .bronze import BronzeStore, sha256_bytes
from .sources.era5 import data_sha256 as era5_data_sha256

REQUIRED_PROVENANCE = ("source_file_id", "source_organization", "source_url", "original_filename", "local_path",
                       "retrieval_ts_utc", "sha256", "size_bytes", "version", "event", "request")


class Report:
    def __init__(self):
        self.checks = []

    def add(self, layer, name, passed, evidence=None):
        self.checks.append({"layer": layer, "check": name, "passed": bool(passed), "evidence": evidence})

    def summary(self):
        failed = [c["check"] for c in self.checks if not c["passed"]]
        return {"n_checks": len(self.checks), "n_passed": len(self.checks) - len(failed), "failed": failed}


def bronze_checks(r: Report, store: BronzeStore, tracked: Path) -> None:
    recs = store.read_manifest()
    ref = [json.loads(x) for x in (tracked / "bronze_manifest.jsonl").read_text().splitlines() if x.strip()]
    cmp = manifest.compare(store, tracked / "bronze_manifest.jsonl")
    r.add("bronze", "local_store_matches_tracked_manifest", cmp["missing_or_different"] == 0,
          {k: cmp[k] for k in ("reference_objects", "byte_identical", "data_identical_only", "missing_or_different")})
    objs = {x["local_path"]: x for x in recs}
    bad = [p for p, x in objs.items() if sha256_bytes((store.root / p).read_bytes()) != x["sha256"]
           or (store.root / p).stat().st_size != x["size_bytes"]]
    r.add("bronze", "object_sha256_and_size_recomputed", not bad,
          {"objects": len(objs), "bytes": int(sum(x["size_bytes"] for x in objs.values())), "mismatches": bad[:10]})
    r.add("bronze", "tracked_manifest_portable", not manifest.check_portable(ref), {"events": len(ref)})
    incomplete = [x["logical_key"] for x in ref if any(x.get(k) in (None, "") for k in REQUIRED_PROVENANCE)
                  or (x.get("publication_ts_utc") is None and not x.get("publication_ts_status"))]
    r.add("bronze", "provenance_fields_complete", not incomplete,
          {"required": list(REQUIRED_PROVENANCE) + ["publication_ts_utc or publication_ts_status"], "incomplete": incomplete[:10]})
    # Revisions: every version's object still on disk; volatile-only vs substantive revisions
    by_key = defaultdict(list)
    for x in ref:
        by_key[x["logical_key"]].append(x)
    revised = {k: v for k, v in by_key.items() if any(e["event"] == "revised" for e in v)}
    versions_kept = all((store.root / e["local_path"]).exists() for v in revised.values() for e in v)
    volatile_only, substantive = [], []
    for k, v in revised.items():
        # recomputed from each stored object: only the last version records data_sha256_excl_volatile
        dh = {era5_data_sha256((store.root / e["local_path"]).read_bytes()) if k.startswith("era5_open_meteo/")
              else e["sha256"] for e in v}
        (volatile_only if len(dh) == 1 else substantive).append(k)
    unchanged_ok = all(e["event"] != "unchanged" or e["sha256"] == by_key[e["logical_key"]][0]["sha256"]
                       or any(p["sha256"] == e["sha256"] for p in by_key[e["logical_key"]] if p["event"] != "unchanged")
                       for e in ref)
    events = pd.Series([e["event"] for e in ref]).value_counts().to_dict()
    r.add("bronze", "revisions_preserved_and_classified", versions_kept and unchanged_ok,
          {"events": events, "revised_keys": len(revised), "volatile_metadata_only": len(volatile_only),
           "substantive": substantive, "note": "ERA5 revisions differ only in generationtime_ms"})


def iex_checks(r: Report, si: Path) -> None:
    nat = pd.read_parquet(si / "national_interval.parquet")
    area = pd.read_parquet(si / "area_interval.parquet")
    rec = pd.read_parquet(si / "daily_reconciliation.parquet")
    days = pd.date_range(config.IEX_START, config.IEX_END).date
    r.add("silver_iex", "national_90_days_8640_unique",
          len(nat) == 8640 and not nat.duplicated(["delivery_date", "interval_no"]).any() and set(nat.delivery_date) == set(days)
          and (nat.groupby("delivery_date").size() == 96).all(), {"rows": len(nat), "days": int(nat.delivery_date.nunique())})
    r.add("silver_iex", "mcp_mcv_present", int(nat.is_missing_mcp.sum() + nat.is_missing_mcv.sum()) == 0,
          {"missing_mcp": int(nat.is_missing_mcp.sum()), "missing_mcv": int(nat.is_missing_mcv.sum())})
    per_area = area.groupby("bid_area").size()
    r.add("silver_iex", "all_13_bid_areas_complete", set(per_area.index) == set(config.IEX_BID_AREAS) and (per_area == 8640).all()
          and not area.duplicated(["delivery_date", "interval_no", "bid_area"]).any(), per_area.to_dict())
    r.add("silver_iex", "daily_volume_and_price_reconciliation", (rec.status == "ok").all() and len(rec) == 540,
          {"rows": len(rec), "status": rec.status.value_counts().to_dict(),
           "max_abs_diff": rec.groupby("metric")["diff"].apply(lambda s: float(s.abs().max())).round(4).to_dict()})
    r.add("silver_iex", "mcv_mwh_is_mw_x_0_25", bool(np.allclose(nat.mcv_mwh, nat.mcv_mw * 0.25)), None)


def weather_checks(r: Report, sw: Path) -> None:
    rep = json.loads((sw / "weather_dq_report.json").read_text())
    msg = pd.read_parquet(sw / "gfs_message.parquet")
    gfs = pd.read_parquet(sw / "gfs_grid_hourly.parquet")
    era5 = pd.read_parquet(sw / "era5_grid_hourly.parquet")
    static = pd.read_parquet(sw / "gfs_static.parquet")
    wd = pd.read_parquet(sw / "grid_district_weight.parquet")
    ws = pd.read_parquet(sw / "grid_state_weight.parquet")
    dh = pd.read_parquet(sw / "district_hourly.parquet")
    sh = pd.read_parquet(sw / "state_hourly.parquet")
    cov = pd.read_parquet(sw / "district_coverage.parquet")
    r.add("silver_weather", "weather_report_zero_failed_checks", rep["validation"]["n_failed_checks"] == 0,
          {"failed": rep["validation"]["n_failed_checks"], "warnings": rep["validation"]["n_warnings"],
           "documented_limitations": len(rep["validation"]["documented_limitations"])})
    w = msg[~msg.column.isin(["lsm", "orog_m"])]
    hu = w.groupby("column").agg(level=("grib_level", "first"), units=("grib_units", "first"), n=("column", "size"))
    exp = {"tmp2m_k": (2, "K"), "dpt2m_k": (2, "K"), "rh2m_pct": (2, "%"), "ugrd10m_ms": (10, "m s**-1"),
           "vgrd10m_ms": (10, "m s**-1"), "ugrd100m_ms": (100, "m s**-1"), "vgrd100m_ms": (100, "m s**-1")}
    ok = all(c in hu.index and int(hu.loc[c, "level"]) == lv and hu.loc[c, "units"] == u for c, (lv, u) in exp.items())
    r.add("silver_weather", "gfs_variables_heights_units", ok and bool(w.filter(like="check_").all().all()),
          {c: f"{int(hu.loc[c, 'level'])} m, {hu.loc[c, 'units']}, {int(hu.loc[c, 'n'])} records" for c in hu.index})
    r.add("silver_weather", "era5_variables_present", all(f"{v}_orig" in era5.columns for v in silver_weather.ERA5_ORIG),
          {"columns": [c for c in era5.columns if c.endswith("_orig")]})
    r.add("silver_weather", "no_missing_grid_values",
          int(gfs[[v[0] for v in silver_weather.GFS_VARS.values()]].isna().sum().sum()) == 0
          and int(era5.filter(like="_orig").isna().sum().sum()) == 0, None)
    dc = rep["delivery_day_coverage"]
    r.add("silver_weather", "hourly_coverage_7_days", len(dc) == 7 and all(
        d["gfs_primary_hours_present"] == 24 and d["era5_hours_present"] == 24 and d["gfs_bracketing_hours_present"] for d in dc),
        {d["delivery_date"]: [d["gfs_primary_hours_present"], d["era5_hours_present"]] for d in dc})
    pairs = rep["overlapping_run_pairs"]
    r.add("silver_weather", "two_runs_overlap", any(p["shared_valid_hours"] >= 24 for p in pairs),
          max(pairs, key=lambda p: p["shared_valid_hours"]))
    sums = [wd.groupby("district_id")[c].sum() for c in ("w_area", "w_area_landmask")] + \
           [ws.groupby("state")[c].sum() for c in ("w_area", "w_area_landmask")]
    r.add("silver_weather", "weights_normalised", all(np.allclose(s, 1.0, atol=1e-9) for s in sums),
          {"max_abs_dev": float(max((s - 1).abs().max() for s in sums))})
    r.add("silver_weather", "geographic_coverage", (cov.coverage_fraction > 0.999).all()
          and sorted(sh.state.unique()) == sorted(config.STATES) and dh.district_id.nunique() == 20,
          {"districts": int(dh.district_id.nunique()), "states": sorted(sh.state.unique()),
           "min_district_coverage_fraction": float(cov.coverage_fraction.min()),
           "no_cell_centre": cov.loc[cov.no_cell_centre, "district_name"].tolist()})
    # summary completeness: every (dataset, run, weighting, valid) has all 20 districts and 3 states
    k = ["model", "init_utc", "weighting", "valid_utc"]
    nd = dh.groupby(k, dropna=False).district_id.nunique()
    ns = sh.groupby(k, dropna=False).state.nunique()
    # recompute one state value from grid x weights (weighted mean, all cells present)
    one = sh[(sh.model == "GFS") & (sh.weighting == "area") & (sh.state == "Kerala")].iloc[0]
    g1 = gfs[(gfs.init_utc == one.init_utc) & (gfs.valid_utc == one.valid_utc)].set_index("cell_id")
    wk = ws[ws.state == "Kerala"].set_index("cell_id").w_area
    recomputed = float((g1.loc[wk.index, "t2m_c"] * wk).sum() / wk.sum())
    r.add("silver_weather", "summaries_complete_and_recomputable",
          (nd == 20).all() and (ns == 3).all() and abs(recomputed - one.t2m_c) < 1e-9
          and int(dh[["t2m_c", "wind100m_speed_mean_ms"]].isna().sum().sum()) == 0,
          {"district_rows": len(dh), "state_rows": len(sh), "kerala_t2m_recomputed": recomputed, "stored": float(one.t2m_c)})
    stored = json.loads((sw / "lookup_kochi.json").read_text())
    again = silver_weather.lookup(silver_weather.KOCHI["lat"], silver_weather.KOCHI["lon"], silver_weather.LOOKUP_VALID_UTC,
                                  gfs, era5, msg, static)
    again["query"]["place"] = silver_weather.KOCHI["name"]
    r.add("silver_weather", "kochi_lookup_reproducible", again == stored,
          {"cell": stored["selected_cell"]["cell_id"], "km": stored["selected_cell"]["distance_to_centre_km"],
           "gfs_t2m_c": [x["standardised"]["t2m_c"] for x in stored["gfs"]]})


def gold_checks(r: Report, si: Path, sw: Path, gd: Path, registry_copy: Path) -> None:
    g = pd.read_parquet(gd / "dam_interval_gold.parquet")
    reg = json.loads((gd / "feature_registry.json").read_text())
    rep = json.loads((gd / "gold_dq_report.json").read_text())
    msg = pd.read_parquet(sw / "gfs_message.parquet")
    sh = pd.read_parquet(sw / "state_hourly.parquet")
    nat = pd.read_parquet(si / "national_interval.parquet")
    r.add("gold", "gold_report_zero_failed_checks", rep["validation"]["n_failed_checks"] == 0,
          {"checks": len(rep["validation"]["checks"]), "warnings": rep["validation"]["n_warnings"]})
    sp = gold.spine()
    r.add("gold", "8640_unique_intervals_equal_independent_calendar",
          len(g) == 8640 and not g.duplicated(["delivery_date", "interval_no"]).any()
          and (g.interval_start_utc.to_numpy() == sp.interval_start_utc.to_numpy()).all(),
          {"rows": len(g), "columns": g.shape[1], "days": int(g.delivery_date.nunique())})
    r.add("gold", "target_equals_silver_mcp", bool(np.allclose(
        g.target_mcp_rs_per_mwh, g.merge(nat, on=["delivery_date", "interval_no"]).mcp_rs_per_mwh)), None)
    feats = gold.wx_feature_columns()
    wx = g[g.wx_gfs_available]
    r.add("gold", "weather_coverage_672_and_null_outside",
          len(wx) == 672 and g.loc[~g.wx_gfs_available, feats].isna().all().all() and wx[feats].notna().all().all()
          and sorted({str(d) for d in wx.delivery_date}) == [str(d) for d in config.weather_dates()],
          {"with": len(wx), "without": int((~g.wx_gfs_available).sum()),
           "reasons": g.wx_missing_reason.value_counts().to_dict()})

    # Independent run selection: completeness over the 25 needed hours x 7 records x 3 states, availability = max
    req = msg[msg.column.isin(gold.REQUIRED_GFS_RECORDS)]
    sha = sh[(sh.model == "GFS") & (sh.weighting == "area")]
    indep, mism = {}, []
    for d, grp in g.groupby("delivery_date"):
        hours = set(grp.weather_hour_utc)
        cut = grp.cutoff_utc.iloc[0]
        elig = []
        for init, m in req.groupby("init_utc"):
            mm = m[m.valid_utc.isin(hours)]
            s = sha[(sha.init_utc == init) & sha.valid_utc.isin(hours)]
            complete = (len(mm) == 7 * len(hours) and mm.n_missing.eq(0).all() and mm.filter(like="check_").all().all()
                        and len(s.dropna(subset=[v[0] for v in gold.WX_VARS.values()])) == 3 * len(hours))
            if complete and init <= cut and mm.availability_ts_utc.notna().all() and mm.availability_ts_utc.max() <= cut:
                elig.append((init, mm.availability_ts_utc.max()))
        best = max(elig) if elig else (pd.NaT, pd.NaT)
        got = (grp.wx_gfs_init_utc.iloc[0], grp.wx_gfs_run_availability_utc.iloc[0])
        if elig:
            indep[str(d)] = {"init": str(best[0]), "availability": str(best[1]), "n_eligible": len(elig)}
        if not ((pd.isna(best[0]) and pd.isna(got[0])) or (best[0] == got[0] and best[1] == got[1])):
            mism.append(str(d))
    r.add("gold", "run_selection_recomputed_independently", not mism, {"mismatched_days": mism, "selected": indep})
    r.add("gold", "selected_runs_available_by_cutoff",
          bool((wx.wx_gfs_run_availability_utc <= wx.cutoff_utc).all() and (wx.wx_gfs_init_utc <= wx.cutoff_utc).all()),
          {"min_margin_min": float(((wx.cutoff_utc - wx.wx_gfs_run_availability_utc).dt.total_seconds() / 60).min())})
    # weather values equal Silver state_hourly at (selected run, floor hour)
    chk = wx.merge(sha[sha.state == "Goa"][["init_utc", "valid_utc", "rh2m_pct"]],
                   left_on=["wx_gfs_init_utc", "weather_hour_utc"], right_on=["init_utc", "valid_utc"])
    r.add("gold", "weather_values_match_silver_at_floor_hour",
          len(chk) == 672 and bool(np.allclose(chk.wx_gfs_goa_rh2m_pct, chk.rh2m_pct))
          and bool((wx.weather_hour_utc == wx.interval_start_utc.dt.floor("h")).all()), None)

    # Market lags recomputed by timestamp + eligibility under A1 against the cutoff
    by_ts = nat.set_index("interval_start_utc").mcp_rs_per_mwh
    exp1 = by_ts.reindex(g.interval_start_utc - pd.Timedelta(days=1)).to_numpy()
    src_pub = pd.to_datetime(g.delivery_date - timedelta(days=1)).dt.tz_localize(gold.TZ_IST) + gold.ASSUMED_RESULTS_OFFSET
    eligible = (src_pub.dt.tz_convert("UTC") <= g.cutoff_utc).to_numpy()
    lag = g.mkt_mcp_lag1d_same_block_rs_per_mwh.to_numpy()
    r.add("gold", "market_lag1_recomputed_and_cutoff_eligible",
          bool(np.array_equal(np.isnan(lag), np.isnan(exp1) | ~eligible)) and bool(np.allclose(lag[~np.isnan(lag)], exp1[~np.isnan(lag)]))
          and eligible.all(),
          {"non_null": int((~np.isnan(lag)).sum()), "assumed_pub_of_D-1_before_cutoff_h": float(
              ((g.cutoff_utc - src_pub.dt.tz_convert("UTC")).dt.total_seconds() / 3600).min())})

    # Allowlists
    roles = {e["name"]: e["role"] for e in reg["columns"]}
    strict, assume = reg["allowlists"]["strict"], reg["allowlists"]["assumption_based"]
    bad_role = [c for c in assume if roles.get(c) not in ("feature_strict", "feature_assumption")]
    bad_name = [c for c in assume if c.startswith(("target_", "retro_")) or "era5" in c]
    num_meta = [c for c, rl in roles.items() if rl in ("metadata", "key", "target_quality_flag", "retrospective_diagnostic", "target")]
    r.add("gold", "allowlists_explicit_and_clean",
          not bad_role and not bad_name and not set(num_meta) & set(assume) and set(strict) <= set(assume)
          and not [c for c in strict if c.startswith("mkt_")] and set(roles) == set(g.columns)
          and len(assume) == len(set(assume)),
          {"strict": len(strict), "assumption_based": len(assume), "bad_role": bad_role, "bad_name": bad_name})
    r.add("gold", "target_derived_flags_and_era5_excluded",
          not [c for c in assume if roles[c] == "target_quality_flag" or c.startswith("retro_era5")]
          and len([c for c in g.columns if c.startswith("retro_era5")]) == 15, None)
    r.add("gold", "tracked_registry_copy_current", registry_copy.exists() and registry_copy.read_text() == (gd / "feature_registry.json").read_text(),
          {"path": registry_copy.as_posix()})


def run(bronze_root: Path, tracked: Path, si: Path, sw: Path, gd: Path, registry_copy: Path, out: Path) -> dict:
    r = Report()
    bronze_checks(r, BronzeStore(bronze_root), tracked)
    iex_checks(r, si)
    weather_checks(r, sw)
    gold_checks(r, si, sw, gd, registry_copy)
    res = {"summary": r.summary(), "checks": r.checks}
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(res, indent=1, default=str) + "\n")
    return res
