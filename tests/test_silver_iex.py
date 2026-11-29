"""IEX Silver on synthetic Bronze fixtures (shapes copied from the real API responses)."""

import json
from datetime import date

import pandas as pd
import pytest

from iex_lake import silver_iex as s
from iex_lake.bronze import BronzeStore, Retrieval

D1, D2 = date(2026, 8, 27), date(2026, 8, 28)
TAG = "20260827_20261124"


def period(i):
    a, b = i * 15, i * 15 + 15
    return f"{a // 60:02d}:{a % 60:02d} - {b // 60:02d}:{b % 60:02d}"


def nat_rec(d, i, mcp=4000.0, mcv=3000.0, cong="NO", fsv=None):
    return {"date": f"{d:%d-%m-%Y}", "period": period(i), "purchase_bid": "9000.00", "sell_bid": "5000.00",
            "mcv": f"{mcv:.2f}", "final_scheduled_volume": f"{(fsv or mcv):.2f}", "mcp": f"{mcp:.2f}", "congestion": cong}


def daily_rec(d, recs):
    mcv = [float(r["mcv"]) for r in recs]
    mcp = [float(r["mcp"]) for r in recs]
    return {"date": f"{d:%d-%m-%Y}", "mcv": f"{sum(mcv) * 0.25:.2f}", "final_scheduled_volume": f"{sum(mcv) * 0.25:.2f}",
            "purchase_bid": f"{9000 * 0.25 * len(recs):.2f}", "sell_bid": f"{5000 * 0.25 * len(recs):.2f}",
            "mcp": f"{sum(mcp) / len(mcp):.2f}", "total_weighted_mcp": f"{sum(a * b for a, b in zip(mcp, mcv)) / sum(mcv):.2f}"}


def put(store, key, data, params=None):
    body = json.dumps({"statusCode": 200, "message": "ok", "data": data}).encode()
    return store.store(body, Retrieval(logical_key=key, source_organization="IEX", source_url="https://x.test",
                                       original_filename="x.json", ext="json", request={"params": params or {}}))


def make_store(tmp_path, national, daily, areas):
    st = BronzeStore(tmp_path / "bronze")
    put(st, f"iex_dam/market_snapshot/ONE_FOURTH_HOUR/{TAG}", national)
    put(st, f"iex_dam/market_snapshot/DAILY/{TAG}", daily)
    for a, recs in areas.items():
        put(st, f"iex_dam/area_price/{a}/{TAG}", recs, {"bidArea": a})
    return st


def area_recs(national, area, override=None):
    override = override or {}
    out = []
    for r in national:
        i = int(r["period"][:2]) * 4 + int(r["period"][3:5]) // 15
        out.append({"date": r["date"], "timeperiod": r["period"][:5],
                    area.lower(): override.get((r["date"], i), float(r["mcp"]))})
    return out


def clean_two_days():
    return [nat_rec(d, i, mcp=3000 + i) for d in (D1, D2) for i in range(96)]


def build(tmp_path, store):
    rep = s.build(store, tmp_path / "silver", D1, D2)
    t = {n: pd.read_parquet(tmp_path / "silver" / f"{n}.parquet") for n in rep["row_counts"]}
    return rep, t


# ------------------------------------------------------------------ parsing / time
def test_period_parsing_including_midnight_end():
    assert s.parse_period("00:00 - 00:15") == (0, 15)
    assert s.parse_period("23:45 - 24:00") == (1425, 1440)
    for bad in ("00:00 - 00:30", "24:00 - 24:15", "25:00 - 25:15", "00:07 - 00:22", "garbage", None):
        assert s.parse_period(bad) is None


def test_ist_utc_bounds_at_midnight():
    b1 = s.interval_bounds(D1, 0)
    assert b1["interval_start_utc"] == pd.Timestamp("2026-08-26T18:30Z")  # block 1 starts previous UTC day
    b96 = s.interval_bounds(D1, 1425)
    assert b96["interval_end_ist"] == pd.Timestamp("2026-08-28T00:00", tz="Asia/Kolkata")  # '24:00' = next day 00:00
    assert b96["interval_end_utc"] == pd.Timestamp("2026-08-27T18:30Z")


def test_expected_calendar_is_contiguous_8640():
    cal = s.expected_calendar()
    assert len(cal) == 8640 and not cal.duplicated(["delivery_date", "interval_no"]).any()
    assert (cal["interval_end_utc"].iloc[:-1].to_numpy() == cal["interval_start_utc"].iloc[1:].to_numpy()).all()
    assert cal["interval_start_ist"].iloc[0] == pd.Timestamp("2026-08-27T00:00", tz="Asia/Kolkata")


def test_dates_and_numbers():
    assert s.parse_date("05-09-2026") == date(2026, 9, 5) and s.parse_date("2026-09-05") is None
    assert s.to_float("10000.00") == 10000.0 and s.to_float("") is None and s.to_float("NA") is None


# ------------------------------------------------------------------ build
def test_clean_build_counts_units_and_provenance(tmp_path):
    nat = clean_two_days()
    st = make_store(tmp_path, nat, [daily_rec(d, [r for r in nat if r["date"] == f"{d:%d-%m-%Y}"]) for d in (D1, D2)],
                    {"A1": area_recs(nat, "A1"), "S1": area_recs(nat, "S1")})
    rep, t = build(tmp_path, st)
    n = t["national_interval"]
    assert len(n) == 192 and rep["checks"]["national_unique_keys"] == 192
    assert (n["mcv_mwh"] == n["mcv_mw"] * 0.25).all()
    assert n["interval_no"].min() == 1 and n["interval_no"].max() == 96
    for c in ("source_file_id", "bronze_sha256", "bronze_version", "source_record_index", "source_record_json"):
        assert n[c].notna().all()
    assert json.loads(n["source_record_json"].iloc[0])["mcp"] == "3000.00"  # original value preserved
    assert len(t["area_interval"]) == 384
    assert t["daily_reconciliation"]["within_tolerance"].all()
    assert len(t["dq_issues"]) == 0


def test_missing_duplicate_conflict_invalid_and_missing_values_flagged(tmp_path):
    nat = clean_two_days()
    del nat[10]                                     # D1 interval 11 missing
    nat.append(dict(nat[0]))                        # identical duplicate of D1 #1
    nat.append({**nat[1], "mcp": "9999.00"})        # conflicting duplicate of D1 #2
    nat.append({**nat[2], "period": "00:30 - 01:00"})  # invalid 30-min period
    nat[3] = {**nat[3], "mcp": ""}                  # missing MCP
    st = make_store(tmp_path, nat, [], {"A1": area_recs(clean_two_days(), "A1")})
    rep, t = build(tmp_path, st)
    q = t["dq_issues"]
    got = set(zip(q["check"], q["table"]))
    assert ("missing_interval", "national_interval") in got
    assert ("duplicate_interval", "national_interval") in got
    assert ("conflicting_duplicate", "national_interval") in got
    assert ("invalid_timestamp", "national_interval") in got
    assert ("missing_value", "national_interval") in got
    assert ("missing_daily_summary", "daily_summary") in got
    n = t["national_interval"]
    assert not n.duplicated(["delivery_date", "interval_no"]).any()  # selected table stays unique
    kept = n[(n.delivery_date == D1) & (n.interval_no == 2)].iloc[0]
    assert kept["mcp_rs_per_mwh"] == 3001 and kept["has_conflict"]   # first occurrence kept, conflict flagged
    assert n[(n.delivery_date == D1) & (n.interval_no == 4)]["is_missing_mcp"].iloc[0]
    assert len(t["national_interval_history"]) == len(nat)            # nothing dropped from history


def test_area_discrepancy_flags_only_uncongested(tmp_path):
    nat = clean_two_days()
    nat[5] = nat_rec(D1, 5, mcp=3005, cong="YES")
    over = {(f"{D1:%d-%m-%Y}", 5): 4000.0,   # congested: difference expected, not a mismatch
            (f"{D1:%d-%m-%Y}", 7): 3007.5}   # uncongested: flagged
    st = make_store(tmp_path, nat, [], {"A1": area_recs(nat, "A1", over)})
    rep, t = build(tmp_path, st)
    a = t["area_interval"].set_index(["delivery_date", "interval_no"])
    assert a.loc[(D1, 6), "price_differs_from_national"] and not a.loc[(D1, 6), "uncongested_price_mismatch"]
    assert a.loc[(D1, 8), "uncongested_price_mismatch"]
    assert a.loc[(D1, 8), "area_price_rs_per_mwh"] == 3007.5                    # never corrected
    assert rep["checks"]["area_rows_uncongested_mismatch"] == 1


def test_daily_reconciliation_detects_mismatch(tmp_path):
    nat = clean_two_days()
    d1 = [r for r in nat if r["date"] == f"{D1:%d-%m-%Y}"]
    bad = {**daily_rec(D1, d1), "mcv": "1.00"}
    st = make_store(tmp_path, nat, [bad, daily_rec(D2, [r for r in nat if r not in d1])], {"A1": area_recs(nat, "A1")})
    rep, t = build(tmp_path, st)
    r = t["daily_reconciliation"].set_index(["delivery_date", "metric"])
    assert not r.loc[(D1, "mcv_mwh"), "within_tolerance"] and r.loc[(D2, "mcv_mwh"), "within_tolerance"]
    assert r.loc[(D1, "mcp_volume_weighted_rs_per_mwh"), "within_tolerance"]
    assert (t["dq_issues"]["check"] == "daily_reconciliation_mismatch").sum() == 1


def test_revision_history_and_selection(tmp_path):
    nat = clean_two_days()
    st = make_store(tmp_path, nat, [], {"A1": area_recs(nat, "A1")})
    nat2 = [dict(r) for r in nat]
    nat2[0]["mcp"] = "3500.00"   # source revises one value
    put(st, f"iex_dam/market_snapshot/ONE_FOURTH_HOUR/{TAG}", nat2)
    rep, t = build(tmp_path, st)
    h = t["national_interval_history"]
    assert sorted(h["bronze_version"].unique()) == [1, 2] and len(h) == 384
    n = t["national_interval"]
    assert (n["bronze_version"] == 2).all() and n.iloc[0]["mcp_rs_per_mwh"] == 3500
    rev = t["dq_issues"][t["dq_issues"]["check"] == "value_revised"]
    assert len(rev) == 1 and "v1=3000.0, v2=3500.0" in rev.iloc[0]["detail"]
    # Re-fetching the old content again makes version 1 the latest retrieval -> selected again.
    put(st, f"iex_dam/market_snapshot/ONE_FOURTH_HOUR/{TAG}", nat)
    _, t2 = build(tmp_path, st)
    assert (t2["national_interval"]["bronze_version"] == 1).all()


def test_build_is_deterministic(tmp_path):
    nat = clean_two_days()
    st = make_store(tmp_path, nat, [], {"A1": area_recs(nat, "A1")})
    _, t1 = build(tmp_path, st)
    _, t2 = build(tmp_path, st)
    for k in t1:
        pd.testing.assert_frame_equal(t1[k], t2[k])


def test_mcv_above_bids_flagged_not_removed(tmp_path):
    nat = clean_two_days()
    nat[0] = {**nat[0], "mcv": "6000.00"}  # sell bid is 5000
    st = make_store(tmp_path, nat, [], {"A1": area_recs(nat, "A1")})
    _, t = build(tmp_path, st)
    assert (t["dq_issues"]["check"] == "mcv_exceeds_bids").sum() == 1
    assert t["national_interval"].iloc[0]["mcv_mw"] == 6000


def test_unparseable_payload_rejected(tmp_path):
    st = BronzeStore(tmp_path / "bronze")
    st.store(b'{"statusCode": 500, "data": null}', Retrieval(
        logical_key=f"iex_dam/market_snapshot/ONE_FOURTH_HOUR/{TAG}", source_organization="IEX",
        source_url="https://x.test", original_filename="x.json", ext="json"))
    put(st, f"iex_dam/market_snapshot/DAILY/{TAG}", [])
    put(st, f"iex_dam/area_price/A1/{TAG}", [], {"bidArea": "A1"})
    with pytest.raises(ValueError):
        s.build(st, tmp_path / "silver", D1, D2)
