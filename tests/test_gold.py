"""Gold on small synthetic Silver frames (shapes copied from the real Silver tables), plus the real data if built."""

import hashlib
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from iex_lake import gold as g

START, END = date(2026, 9, 1), date(2026, 9, 8)  # 8 delivery days
U = "UTC"


def ts(s):
    return pd.Timestamp(s, tz=U)


# ------------------------------------------------------------------ synthetic Silver
def national(start=START, end=END):
    sp = g.spine(start, end)
    day = np.array([(d - start).days for d in sp.delivery_date])
    mcp = 1000.0 * (day + 1) + sp.interval_no.to_numpy()  # encodes (day, block): 1000*(day+1) + block
    n = pd.DataFrame({"delivery_date": sp.delivery_date, "interval_no": sp.interval_no.astype("Int16"),
                      "interval_start_utc": sp.interval_start_utc, "mcp_rs_per_mwh": mcp, "mcv_mw": mcp / 10,
                      "mcv_mwh": mcp / 40, "purchase_bid_mw": 9e3, "sell_bid_mw": 8e3, "final_scheduled_volume_mw": mcp / 10,
                      "congestion": False, "source_file_id": "iex_dam/x@abc", "bronze_sha256": "abc", "bronze_version": 1,
                      "source_record_index": np.arange(len(sp)), "first_retrieved_utc": ts("2026-11-28T00:00"),
                      "invalid_timestamp": False, "is_duplicate": False, "has_conflict": False})
    return n.sample(frac=1, random_state=0).reset_index(drop=True)  # row order must not matter


def area(nat):
    return pd.DataFrame({"delivery_date": nat.delivery_date, "interval_no": nat.interval_no,
                         "area_price_rs_per_mwh": nat.mcp_rs_per_mwh, "uncongested_price_mismatch": False})


def issues():
    return pd.DataFrame({"check": pd.Series([], dtype=str), "delivery_date": pd.Series([], dtype=object),
                         "interval_no": pd.Series([], dtype="int16")})


def run(init, steps, avail, drop=()):
    """GRIB2 message rows and state_hourly rows for one GFS run. t2m = valid hour of day + init hour / 100."""
    init = ts(init)
    msg, sh = [], []
    for st in steps:
        v = init + pd.Timedelta(hours=st)
        for c in g.REQUIRED_GFS_RECORDS:
            if (st, c) in drop:
                continue
            msg.append({"model": "GFS", "init_utc": init, "step_h": st, "valid_utc": v, "column": c, "n_missing": 0,
                        "check_grid_matches": True, "check_valid_matches": True,
                        "availability_ts_utc": ts(avail) if avail else pd.NaT,
                        "availability_ts_source": "aws_s3_last_modified_upper_bound", "publication_ts_status": "unknown",
                        "source_file_id": f"gfs/{init:%Y%m%d%H}/f{st:03d}/{c}", "bronze_sha256": f"h{st}{c}",
                        "s3_object_key": "k", "byte_start": 0, "byte_end": 1})
        for s in g.STATES:
            sh.append({"model": "GFS", "weighting": "area", "init_utc": init, "step_h": st, "valid_utc": v, "state": s,
                       "t2m_c": v.hour + init.hour / 100, "d2m_c": 20.0, "rh2m_pct": 80.0,
                       "wind10m_speed_mean_ms": 3.0, "wind100m_speed_mean_ms": 5.0})
            sh.append({**sh[-1], "weighting": "area_landmask", "t2m_c": -99.0})  # must never be used
    return pd.DataFrame(msg), pd.DataFrame(sh)


def era5(first="2026-09-04T00:00", hours=72):
    rows = []
    for v in pd.date_range(ts(first), periods=hours, freq="h"):
        for s in g.STATES:
            rows.append({"model": "ERA5", "weighting": "area", "init_utc": pd.NaT, "step_h": np.nan, "valid_utc": v,
                         "state": s, "t2m_c": 500.0 + v.hour, "d2m_c": 1.0, "rh2m_pct": 1.0,
                         "wind10m_speed_mean_ms": 1.0, "wind100m_speed_mean_ms": 1.0})
    return pd.DataFrame(rows)


# Cutoffs: D 09-05 -> 09-04 04:30Z; 09-06 -> 09-05 04:30Z; 09-07 -> 09-06 04:30Z; 09-08 -> 09-07 04:30Z
RUNS = [
    ("2026-09-03T18:00", range(24, 49), "2026-09-03T22:00"),  # R1: covers 09-05, eligible (older)
    ("2026-09-04T00:00", range(18, 43), "2026-09-04T04:00"),  # R2: covers 09-05, eligible, latest -> selected
    ("2026-09-04T18:00", range(24, 49), "2026-09-04T22:00"),  # R4: covers 09-06, eligible fallback
    ("2026-09-05T00:00", range(18, 43), "2026-09-05T05:00"),  # R3: covers 09-06 but uploaded after cutoff
    ("2026-09-06T00:00", range(18, 43), "2026-09-06T04:00"),  # R5: covers 09-07 but one record missing
    ("2026-09-07T06:00", range(12, 37), "2026-09-07T09:00"),  # R6: covers 09-08, initialised after cutoff
]


def weather(runs=RUNS, drop_r5=True):
    ms, ss = [], []
    for init, steps, avail in runs:
        drop = {(30, "rh2m_pct")} if (drop_r5 and init == "2026-09-06T00:00") else ()
        m, s = run(init, steps, avail, drop)
        ms.append(m)
        ss.append(s)
    return pd.concat(ms, ignore_index=True), pd.concat(ss + [era5()], ignore_index=True)


def assemble(nat=None, msg=None, sh=None, offset=g.ASSUMED_RESULTS_OFFSET):
    nat = national() if nat is None else nat
    if msg is None:
        msg, sh = weather()
    return g.assemble(nat, area(nat), issues(), msg, sh, START, END, offset)


def day(df, d):
    return df[df.delivery_date == date.fromisoformat(d)]


@pytest.fixture(scope="module")
def built():
    return assemble()


# ------------------------------------------------------------------ spine and cutoff
def test_spine_full_window_8640_unique():
    sp = g.spine()
    assert len(sp) == 8640 and not sp.duplicated(["delivery_date", "interval_no"]).any()
    assert sp.delivery_date.nunique() == 90 and (sp.groupby("delivery_date").size() == 96).all()
    assert sp.delivery_date.min() == date(2026, 8, 27) and sp.delivery_date.max() == date(2026, 11, 24)
    assert sp.interval_start_utc.iloc[0] == ts("2026-08-26T18:30") and sp.interval_end_utc.iloc[-1] == ts("2026-11-24T18:30")
    assert (sp.interval_start_utc.diff().dropna() == pd.Timedelta(minutes=15)).all()  # contiguous, no gaps


def test_spine_independent_of_observed_records(built):
    nat = national().iloc[:-500]  # drop 500 source rows
    df, *_ = assemble(nat=nat)
    assert len(df) == 8 * 96 and int(df.target_is_missing.sum()) == 500
    assert set(df.loc[df.target_is_missing, "target_missing_reason"]) == {"no_source_record"}


def test_cutoff_is_d_minus_1_1000_ist_shared_by_all_blocks():
    sp = g.spine()
    assert (sp.cutoff_ist.dt.date == sp.delivery_date - timedelta(days=1)).all()
    assert ((sp.cutoff_ist.dt.hour == 10) & (sp.cutoff_ist.dt.minute == 0)).all()
    assert (sp.groupby("delivery_date").cutoff_utc.nunique() == 1).all()
    assert sp.loc[sp.delivery_date == date(2026, 9, 6), "cutoff_utc"].iloc[0] == ts("2026-09-05T04:30")
    assert sp.cutoff_is_assumption.all()


# ------------------------------------------------------------------ alignment
def test_hourly_to_quarter_hour_alignment_at_midnight_and_day_end(built):
    df = day(built[0], "2026-09-05").set_index("interval_no")
    # 00:00 IST = 18:30Z on D-1 -> 18Z; 00:30 IST = 19:00Z -> 19Z; 23:45 IST = 18:15Z -> 18Z of D
    assert df.loc[1, "weather_hour_utc"] == ts("2026-09-04T18:00")
    assert df.loc[2, "weather_hour_utc"] == ts("2026-09-04T18:00")
    assert df.loc[3, "weather_hour_utc"] == ts("2026-09-04T19:00")
    assert df.loc[96, "weather_hour_utc"] == ts("2026-09-05T18:00")
    assert (df.wx_gfs_valid_utc == df.weather_hour_utc).all()
    # values come from that valid hour (t2m encodes it), no interpolation; landmask weighting never used
    assert (df.wx_gfs_kerala_t2m_c == df.weather_hour_utc.dt.hour + 0.0).all()
    assert df.loc[1, "wx_gfs_lead_h"] == 18 and df.loc[96, "wx_gfs_lead_h"] == 42
    # each hourly value is used by at most 4 consecutive blocks; 25 distinct hours per IST day
    assert df.weather_hour_utc.nunique() == 25 and df.groupby("weather_hour_utc").size().max() == 4


def test_no_forward_fill_beyond_coverage(built):
    df = built[0]
    after = day(df, "2026-09-07")  # its only run is incomplete
    assert after[g.wx_feature_columns()].isna().all().all() and not after.wx_gfs_available.any()


# ------------------------------------------------------------------ run selection
def status(cand, d, init):
    r = cand[(cand.delivery_date == date.fromisoformat(d)) & (cand.init_utc == ts(init))]
    assert len(r) == 1
    return r.iloc[0]


def test_latest_eligible_run_selected_between_overlapping_runs(built):
    df, cand, *_ = built
    assert status(cand, "2026-09-05", "2026-09-04T00:00").status == "selected"
    assert status(cand, "2026-09-05", "2026-09-03T18:00").status == "eligible_not_selected"
    d = day(df, "2026-09-05")
    assert d.wx_gfs_init_utc.nunique() == 1 and d.wx_gfs_init_utc.iloc[0] == ts("2026-09-04T00:00")
    assert (d.wx_gfs_run_availability_utc == ts("2026-09-04T04:00")).all()
    assert (d.wx_gfs_kerala_t2m_c % 1 == 0).all()  # init 00Z -> no 0.18 offset: never mixed with the 18Z run


def test_late_run_falls_back_to_earlier_eligible(built):
    df, cand, *_ = built
    assert status(cand, "2026-09-06", "2026-09-05T00:00").status == "available_after_cutoff"
    assert status(cand, "2026-09-06", "2026-09-04T18:00").status == "selected"
    d = day(df, "2026-09-06")
    assert (d.wx_gfs_init_utc == ts("2026-09-04T18:00")).all()
    assert (d.wx_gfs_lead_h.min(), d.wx_gfs_lead_h.max()) == (24, 48)


def test_incomplete_run_not_used_and_features_null(built):
    df, cand, *_ = built
    r = status(cand, "2026-09-07", "2026-09-06T00:00")
    assert r.status == "incomplete_coverage" and r.valid_hours_missing_records == 1 and not r.selected
    d = day(df, "2026-09-07")
    assert d.wx_gfs_init_utc.isna().all() and set(d.wx_missing_reason) == {"no_eligible_complete_run"}


def test_run_initialised_after_cutoff_rejected(built):
    df, cand, *_ = built
    assert status(cand, "2026-09-08", "2026-09-07T06:00").status == "initialised_after_cutoff"
    assert day(df, "2026-09-08").wx_gfs_init_utc.isna().all()


def test_unknown_availability_is_not_eligible():
    runs = [r if r[0] != "2026-09-04T00:00" else (r[0], r[1], None) for r in RUNS]
    df, cand, *_ = assemble(None, *weather(runs))
    assert status(cand, "2026-09-05", "2026-09-04T00:00").status == "availability_unknown"
    assert status(cand, "2026-09-05", "2026-09-03T18:00").status == "selected"


def test_missing_state_values_make_run_incomplete():
    msg, sh = weather()
    hit = (sh.model == "GFS") & (sh.init_utc == ts("2026-09-04T00:00")) & (sh.state == "Sikkim") & (sh.step_h == 20)
    sh.loc[hit & (sh.weighting == "area"), "t2m_c"] = np.nan
    df, cand, *_ = assemble(None, msg, sh)
    assert status(cand, "2026-09-05", "2026-09-04T00:00").status == "incomplete_coverage"
    assert (day(df, "2026-09-05").wx_gfs_init_utc == ts("2026-09-03T18:00")).all()  # whole day from one run


def test_run_availability_is_max_over_required_records():
    msg, sh = weather()
    late = (msg.init_utc == ts("2026-09-04T00:00")) & (msg.step_h == 40) & (msg.column == "ugrd100m_ms")
    msg.loc[late, "availability_ts_utc"] = ts("2026-09-04T05:00")  # one record uploaded after the cutoff
    df, cand, *_ = assemble(None, msg, sh)
    assert status(cand, "2026-09-05", "2026-09-04T00:00").status == "available_after_cutoff"
    assert (day(df, "2026-09-05").wx_gfs_init_utc == ts("2026-09-03T18:00")).all()


def test_failed_grib_check_makes_run_ineligible():
    msg, sh = weather()
    bad = (msg.init_utc == ts("2026-09-04T00:00")) & (msg.step_h == 25) & (msg.column == "dpt2m_k")
    msg.loc[bad, "check_grid_matches"] = False
    df, cand, *_ = assemble(None, msg, sh)
    assert status(cand, "2026-09-05", "2026-09-04T00:00").status == "incomplete_coverage"
    assert (day(df, "2026-09-05").wx_gfs_init_utc == ts("2026-09-03T18:00")).all()


@pytest.mark.parametrize("upload, expected", [("2026-09-04T04:30:00", "selected"),          # == cutoff: eligible
                                               ("2026-09-04T04:30:01", "available_after_cutoff")])
def test_availability_boundary_at_cutoff(upload, expected):
    runs = [r if r[0] != "2026-09-04T00:00" else (r[0], r[1], upload) for r in RUNS]
    _, cand, *_ = assemble(None, *weather(runs))
    assert status(cand, "2026-09-05", "2026-09-04T00:00").status == expected


def test_allowlists_contain_no_timestamp_or_lineage_columns(built):
    df, _, _, reg, _ = built
    for c in reg["allowlists"]["assumption_based"]:
        assert not str(df[c].dtype).startswith("datetime"), c
        assert not c.endswith(("_utc", "_id", "_sha256", "_version", "_index", "_reason", "_basis")), c
        assert c.startswith("cal_") or not c.endswith("_ist"), c  # cal_*_ist are IST calendar parts, not timestamps
        assert df[c].dtype != object, c  # no string/lineage columns


def test_weather_coverage_boundaries(built):
    df = built[0]
    covered = sorted({str(d) for d in df.loc[df.wx_gfs_available, "delivery_date"]})
    assert covered == ["2026-09-05", "2026-09-06"] and int(df.wx_gfs_available.sum()) == 192
    assert set(day(df, "2026-09-02").wx_missing_reason) == {"outside_supplementary_window"}
    assert (df.wx_missing_reason.isna() == df.wx_gfs_available).all()


# ------------------------------------------------------------------ market history
def test_lags_by_timestamp_not_row_position(built):
    df = built[0].set_index(["delivery_date", "interval_no"])
    r = df.loc[(date(2026, 9, 8), 37)]
    assert r.mkt_mcp_lag1d_same_block_rs_per_mwh == 7000 + 37  # D-1 = day index 6
    assert r.mkt_mcp_lag7d_same_block_rs_per_mwh == 1000 + 37  # D-7 = day index 0
    assert r.mkt_mcp_mean_7d_same_block_rs_per_mwh == np.mean([1000 * k + 37 for k in range(1, 8)])
    assert r.mkt_mcp_prev_day_mean_rs_per_mwh == 7000 + 48.5 and r.mkt_mcp_prev_day_max_rs_per_mwh == 7096
    assert r.mkt_mcv_lag1d_same_block_mw == (7000 + 37) / 10
    first = df.loc[date(2026, 9, 1)]
    assert first.mkt_mcp_lag1d_same_block_rs_per_mwh.isna().all()
    assert set(first.mkt_missing_reason) == {"before_collected_history"}
    assert df.loc[date(2026, 9, 7)].mkt_mcp_lag7d_same_block_rs_per_mwh.isna().all()  # D-7 not collected


def test_previous_day_not_automatically_eligible():
    # Alternative policy: results only usable after the delivery day ends (X+1 00:00 IST > cutoff for X = D-1).
    df, *_ = assemble(offset=pd.Timedelta(hours=24))
    assert df.mkt_mcp_lag1d_same_block_rs_per_mwh.isna().all()
    assert df.mkt_mcp_prev_day_mean_rs_per_mwh.isna().all()
    assert df.mkt_mcp_mean_7d_same_block_rs_per_mwh.isna().all()  # never averaged over unavailable lags
    d8 = day(df, "2026-09-08")
    assert (d8.mkt_assumed_latest_available_delivery_date == date(2026, 9, 6)).all()
    assert (d8.mkt_mcp_lag7d_same_block_rs_per_mwh == 1000 + d8.interval_no).all()  # D-7 is still eligible
    # default policy: D-1 assumed public at D-2 15:00 IST < cutoff D-1 10:00 IST
    assert g.latest_available_delivery_date(ts("2026-09-07T04:30")) == date(2026, 9, 7)
    assert g.latest_available_delivery_date(ts("2026-09-07T04:30"), pd.Timedelta(hours=24)) == date(2026, 9, 6)


def test_rolling_and_daily_stats_skip_missing_observations():
    nat = national()
    hole = (nat.delivery_date == date(2026, 9, 3)) & (nat.interval_no == 10)
    nat.loc[hole, "mcp_rs_per_mwh"] = np.nan
    df = assemble(nat=nat)[0].set_index(["delivery_date", "interval_no"])
    assert np.isnan(df.loc[(date(2026, 9, 8), 10), "mkt_mcp_mean_7d_same_block_rs_per_mwh"])
    assert not np.isnan(df.loc[(date(2026, 9, 8), 11), "mkt_mcp_mean_7d_same_block_rs_per_mwh"])
    assert df.loc[date(2026, 9, 4)].mkt_mcp_prev_day_mean_rs_per_mwh.isna().all()  # D-1 incomplete
    assert df.loc[date(2026, 9, 5)].mkt_mcp_prev_day_mean_rs_per_mwh.notna().all()


# ------------------------------------------------------------------ leakage
def allowlisted(df, reg, name="assumption_based"):
    return df[reg["allowlists"][name]].reset_index(drop=True)


def test_target_day_and_future_outcomes_do_not_change_features(built):
    df, _, _, reg, _ = built
    nat = national()
    future = nat.delivery_date >= date(2026, 9, 6)
    for c in ("mcp_rs_per_mwh", "mcv_mw", "purchase_bid_mw", "sell_bid_mw", "final_scheduled_volume_mw"):
        nat.loc[future, c] = -1.0
    nat.loc[future, "congestion"] = True
    msg, sh = weather()
    sh.loc[sh.model == "ERA5", "t2m_c"] = -1000.0  # reanalysis perturbed
    df2, _, _, reg2, _ = assemble(nat, msg, sh)
    mask = (df.delivery_date <= date(2026, 9, 6)).to_numpy()
    pd.testing.assert_frame_equal(allowlisted(df, reg)[mask], allowlisted(df2, reg2)[mask])
    assert (day(df2, "2026-09-06").target_mcp_rs_per_mwh == -1).all()  # the target itself did change


def test_forecast_values_after_cutoff_do_not_change_features(built):
    df, _, _, reg, _ = built
    msg, sh = weather()
    late = (sh.init_utc == ts("2026-09-05T00:00"))  # R3, uploaded after the 09-06 cutoff
    sh.loc[late, ["t2m_c", "rh2m_pct"]] = 999.0
    df2, _, _, reg2, _ = assemble(None, msg, sh)
    pd.testing.assert_frame_equal(allowlisted(df, reg, "strict"), allowlisted(df2, reg2, "strict"))


def test_allowlists_exclude_targets_retrospective_and_era5(built):
    df, _, _, reg, _ = built
    roles = {e["name"]: e["role"] for e in reg["columns"]}
    strict, assume = reg["allowlists"]["strict"], reg["allowlists"]["assumption_based"]
    assert set(roles) == set(df.columns)
    assert set(strict) < set(assume)
    assert {roles[c] for c in strict} == {"feature_strict"}
    assert {roles[c] for c in assume} == {"feature_strict", "feature_assumption"}
    banned = ["target_mcp_rs_per_mwh", "retro_mcv_mw", "retro_purchase_bid_mw", "retro_sell_bid_mw",
              "retro_final_scheduled_volume_mw", "retro_congestion", "retro_area_price_min_rs_per_mwh",
              "target_at_price_ceiling", "target_mcv_exceeds_bids", "wx_gfs_init_utc", "wx_gfs_run_availability_utc"]
    assert not set(banned) & set(assume)
    assert not [c for c in assume if "era5" in c] and len(g.era5_columns()) == 15
    assert set(g.era5_columns()) <= set(df.columns)  # kept as diagnostics only
    assert not [c for c in strict if c.startswith("mkt_")]
    assert set(g.mkt_feature_columns()) <= set(assume)
    for e in reg["columns"]:
        assert {"name", "role", "dtype", "unit", "derivation", "source_lineage", "availability_policy"} <= set(e)


def test_validation_passes_on_synthetic(built):
    df, cand, lin, reg, extra = built
    v = g.validate(df, cand, lin, reg, extra)
    assert v["n_failed_checks"] == 0, v["failed_checks"]


# ------------------------------------------------------------------ traceability and determinism
def test_source_traceability(built):
    df, cand, lin, _, _ = built
    wx = df[df.wx_gfs_available]
    keys = set(zip(lin.init_utc, lin.valid_utc))
    assert set(zip(wx.wx_gfs_init_utc, wx.wx_gfs_valid_utc)) <= keys
    assert (lin.groupby(["init_utc", "valid_utc"]).size() == 7).all() and lin.source_file_id.notna().all()
    assert df.target_source_file_id.notna().all() and df.target_bronze_sha256.notna().all()


def test_deterministic_rebuild(tmp_path):
    nat = national()
    msg, sh = weather()
    si, sw = tmp_path / "si", tmp_path / "sw"
    si.mkdir()
    sw.mkdir()
    nat.to_parquet(si / "national_interval.parquet")
    area(nat).to_parquet(si / "area_interval.parquet")
    issues().to_parquet(si / "dq_issues.parquet")
    msg.to_parquet(sw / "gfs_message.parquet")
    sh.to_parquet(sw / "state_hourly.parquet")
    digests = []
    for k in (1, 2):
        out = tmp_path / f"gold{k}"
        rep = g.build(si, sw, out, start=START, end=END)
        assert rep["validation"]["n_failed_checks"] == 0
        digests.append({p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(out.iterdir())})
    assert digests[0] == digests[1] and len(digests[0]) == 5


# ------------------------------------------------------------------ real collected data
REAL_IEX, REAL_WX = Path("data/silver/iex"), Path("data/silver/weather")


@pytest.mark.skipif(not (REAL_IEX / "national_interval.parquet").exists() or not (REAL_WX / "state_hourly.parquet").exists(),
                    reason="real Silver not built")
def test_real_data_gold(tmp_path):
    rep = g.build(REAL_IEX, REAL_WX, tmp_path)
    assert rep["rows"] == 8640 and rep["delivery_days"] == 90
    assert rep["validation"]["n_failed_checks"] == 0, rep["validation"]["failed_checks"]
    assert rep["weather_coverage"]["intervals_with_gfs_features"] == 672
    assert rep["weather_coverage"]["intervals_without"] == 7968
    sel = {r["delivery_date"]: r["init_utc"] for r in rep["selected_runs"]}
    assert sel["2026-09-06"] == "2026-09-05 00:00:00+00:00"  # over the overlapping 18Z 09-04 run
    sep6 = [c for c in rep["run_candidates"] if c["delivery_date"] == "2026-09-06"]
    assert {c["init_utc"]: c["status"] for c in sep6}["2026-09-04 18:00:00+00:00"] == "eligible_not_selected"
