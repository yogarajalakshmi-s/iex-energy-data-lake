"""IEX DAM Silver: parse Bronze JSON into validated, provenance-carrying Parquet tables.

Inputs: every distinct Bronze object (version) under `iex_dam/`. Nothing is fetched.

Outputs (data/silver/iex/):
  national_interval_history.parquet  every parsed national row, every Bronze version
  national_interval.parquet          selected version; grain (delivery_date, interval_no)
  area_interval_history.parquet      every parsed area row, every Bronze version
  area_interval.parquet              selected version; grain (delivery_date, interval_no, bid_area)
  daily_summary.parquet              IEX DAILY response; grain (delivery_date)
  daily_reconciliation.parquet       interval totals vs DAILY; grain (delivery_date, metric)
  dq_issues.parquet                  one row per detected issue
  dq_report.json                     counts, checks, schemas, inputs

Selection rule (deterministic): for each Bronze logical key, use the content of its
*latest retrieval event*. Within that content, if a key occurs more than once, keep the
first occurrence (lowest source_record_index), mark all occurrences `is_duplicate`, and
mark `has_conflict` if their values differ. Nothing is dropped from the history tables.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pandas as pd

from . import config
from .bronze import BronzeStore

TZ_IST = "Asia/Kolkata"
BLOCK_H = 0.25  # 15-minute block, hours
PRICE_TOL = 0.005  # values are published with 2 decimals
NATIONAL_NUM = {"mcp": "mcp_rs_per_mwh", "mcv": "mcv_mw", "purchase_bid": "purchase_bid_mw",
                "sell_bid": "sell_bid_mw", "final_scheduled_volume": "final_scheduled_volume_mw"}
DAILY_NUM = {"mcp": "mcp_simple_mean_rs_per_mwh", "total_weighted_mcp": "mcp_volume_weighted_rs_per_mwh",
             "mcv": "mcv_mwh", "purchase_bid": "purchase_bid_mwh", "sell_bid": "sell_bid_mwh",
             "final_scheduled_volume": "final_scheduled_volume_mwh"}
# Rounding bounds: 96 blocks x 0.005 MW x 0.25 h + 0.005 on the daily figure.
RECON_TOL = {"mcv_mwh": 0.125, "final_scheduled_volume_mwh": 0.125, "purchase_bid_mwh": 0.125,
             "sell_bid_mwh": 0.125, "mcp_simple_mean_rs_per_mwh": 0.01, "mcp_volume_weighted_rs_per_mwh": 0.01}


# ------------------------------------------------------------------ parsing helpers
def parse_date(s) -> date | None:
    """IEX dates are DD-MM-YYYY. Returns None if unparseable."""
    try:
        d, m, y = str(s).split("-")
        return date(int(y), int(m), int(d))
    except (ValueError, TypeError):
        return None


def parse_hhmm(s) -> int | None:
    """'HH:MM' -> minutes after midnight; '24:00' is allowed (end of the last block)."""
    try:
        h, m = str(s).strip().split(":")
        h, m = int(h), int(m)
    except (ValueError, TypeError):
        return None
    if not (0 <= m < 60) or not (0 <= h <= 24) or (h == 24 and m != 0):
        return None
    return h * 60 + m


def parse_period(s) -> tuple[int, int] | None:
    """'HH:MM - HH:MM' -> (start_min, end_min) for a valid 15-minute block, else None."""
    parts = str(s).split("-")
    if len(parts) != 2:
        return None
    a, b = parse_hhmm(parts[0]), parse_hhmm(parts[1])
    if a is None or b is None or a % 15 or b - a != 15:
        return None
    return a, b


def to_float(v) -> float | None:
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x else None  # NaN -> None


def interval_bounds(d: date, start_min: int) -> dict:
    """IST and UTC bounds of a block. Block 96 ends at 24:00 IST = 00:00 IST next day."""
    start = pd.Timestamp(d).tz_localize(TZ_IST) + pd.Timedelta(minutes=start_min)
    end = start + pd.Timedelta(minutes=15)
    return {"interval_start_ist": start, "interval_end_ist": end,
            "interval_start_utc": start.tz_convert("UTC"), "interval_end_utc": end.tz_convert("UTC")}


def expected_calendar(start: date = config.IEX_START, end: date = config.IEX_END) -> pd.DataFrame:
    """Delivery calendar built from the approved window, independent of source records."""
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    rows = [{"delivery_date": d, "interval_no": i + 1, **interval_bounds(d, i * 15)} for d in days for i in range(96)]
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ Bronze inputs
def bronze_versions(store: BronzeStore, prefix: str = "iex_dam/") -> list[dict]:
    """One entry per distinct (logical_key, sha256), with retrieval history and selection flag."""
    events = [r for r in store.read_manifest() if r["logical_key"].startswith(prefix)]
    latest_sha = {}
    for r in events:  # manifest is append-ordered, so the last event wins
        latest_sha[r["logical_key"]] = r["sha256"]
    out: dict[tuple, dict] = {}
    for r in events:
        k = (r["logical_key"], r["sha256"])
        v = out.setdefault(k, {"logical_key": r["logical_key"], "sha256": r["sha256"], "source_file_id": r["source_file_id"],
                               "bronze_version": r["version"], "local_path": r["local_path"], "request": r.get("request", {}),
                               "first_retrieved_utc": r["retrieval_ts_utc"], "retrieval_events": 0,
                               "is_selected": latest_sha[r["logical_key"]] == r["sha256"]})
        v["last_retrieved_utc"] = r["retrieval_ts_utc"]
        v["retrieval_events"] += 1
    return sorted(out.values(), key=lambda v: (v["logical_key"], v["bronze_version"]))


def _prov(v: dict) -> dict:
    return {"source_file_id": v["source_file_id"], "bronze_logical_key": v["logical_key"], "bronze_sha256": v["sha256"],
            "bronze_version": v["bronze_version"], "first_retrieved_utc": pd.Timestamp(v["first_retrieved_utc"]),
            "is_selected_version": v["is_selected"]}


def _payload(store: BronzeStore, v: dict) -> list:
    doc = json.loads((store.root / v["local_path"]).read_bytes())
    if doc.get("statusCode") != 200 or not isinstance(doc.get("data"), list):
        raise ValueError(f"unexpected IEX payload in {v['source_file_id']}")
    return doc["data"]


# ------------------------------------------------------------------ row builders
_NO_TIMES = dict.fromkeys(("interval_start_ist", "interval_end_ist", "interval_start_utc", "interval_end_utc"))


def national_rows(records: list[dict], prov: dict) -> list[dict]:
    rows = []
    for i, r in enumerate(records):
        d, per = parse_date(r.get("date")), parse_period(r.get("period"))
        valid_ts = d is not None and per is not None
        row = {"delivery_date": d, "interval_no": per[0] // 15 + 1 if per else None,
               "period_label": r.get("period"), **(interval_bounds(d, per[0]) if valid_ts else _NO_TIMES),
               "invalid_timestamp": not valid_ts}
        for src, col in NATIONAL_NUM.items():
            row[col] = to_float(r.get(src))
        row["mcv_mwh"] = None if row["mcv_mw"] is None else row["mcv_mw"] * BLOCK_H
        cong = r.get("congestion")
        row["congestion"] = {"YES": True, "NO": False}.get(str(cong).strip().upper()) if cong is not None else None
        row["congestion_raw"] = cong
        row["is_missing_mcp"] = row["mcp_rs_per_mwh"] is None
        row["is_missing_mcv"] = row["mcv_mw"] is None
        row.update(prov)
        row["source_record_index"] = i
        row["source_record_json"] = json.dumps(r, sort_keys=True)
        rows.append(row)
    return rows


def area_rows(records: list[dict], area: str, prov: dict) -> list[dict]:
    rows = []
    for i, r in enumerate(records):
        d, start = parse_date(r.get("date")), parse_hhmm(r.get("timeperiod"))
        valid_ts = d is not None and start is not None and start % 15 == 0 and start < 24 * 60
        value_key = next((k for k in r if k.lower() == area.lower()), None)
        price = to_float(r.get(value_key)) if value_key else None
        rows.append({"delivery_date": d, "interval_no": start // 15 + 1 if valid_ts else None, "bid_area": area,
                     "timeperiod_label": r.get("timeperiod"), **(interval_bounds(d, start) if valid_ts else _NO_TIMES),
                     "invalid_timestamp": not valid_ts, "area_price_rs_per_mwh": price, "is_missing_price": price is None,
                     **prov, "source_record_index": i, "source_record_json": json.dumps(r, sort_keys=True)})
    return rows


def daily_rows(records: list[dict], prov: dict) -> list[dict]:
    rows = []
    for i, r in enumerate(records):
        row = {"delivery_date": parse_date(r.get("date"))}
        row.update({col: to_float(r.get(src)) for src, col in DAILY_NUM.items()})
        row.update(prov, source_record_index=i, source_record_json=json.dumps(r, sort_keys=True))
        rows.append(row)
    return rows


# ------------------------------------------------------------------ selection + checks
def select(history: pd.DataFrame, key: list[str], value_cols: list[str]) -> pd.DataFrame:
    """Selected-version rows, one per key; duplicates/conflicts flagged, first occurrence kept."""
    sel = history[history["is_selected_version"]].copy()
    valid = sel.dropna(subset=key)
    grp = valid.groupby(key)
    counts = grp.size().rename("_n")
    distinct = grp[value_cols].nunique(dropna=False).max(axis=1).rename("_distinct")
    flags = valid[key].join(pd.concat([counts, distinct], axis=1), on=key)
    sel["is_duplicate"] = False
    sel["has_conflict"] = False
    sel.loc[valid.index, "is_duplicate"] = flags["_n"] > 1
    sel.loc[valid.index, "has_conflict"] = flags["_distinct"] > 1
    sel = sel.sort_values([*key, "bronze_logical_key", "source_record_index"])
    keep = valid.sort_values("source_record_index").drop_duplicates(key, keep="first").index
    return sel.loc[sel.index.isin(keep)].sort_values(key).reset_index(drop=True), sel


def issue(check, severity, table, detail, delivery_date=None, interval_no=None, bid_area=None, source_file_id=None):
    return {"check": check, "severity": severity, "table": table, "delivery_date": delivery_date,
            "interval_no": interval_no, "bid_area": bid_area, "source_file_id": source_file_id, "detail": detail}


def key_issues(sel_all: pd.DataFrame, selected: pd.DataFrame, cal: pd.DataFrame, table: str, extra_key=()) -> list[dict]:
    """Invalid timestamps, missing/unexpected intervals, duplicates, conflicts."""
    out = []
    for r in sel_all[sel_all["invalid_timestamp"]].itertuples():
        out.append(issue("invalid_timestamp", "error", table, r.source_record_json, source_file_id=r.source_file_id))
    groups = [((), selected)] if not extra_key else list(selected.groupby(list(extra_key)))
    for g, df in groups:
        area = g[0] if extra_key else None
        have = set(zip(df["delivery_date"], df["interval_no"]))
        want = set(zip(cal["delivery_date"], cal["interval_no"]))
        for d, n in sorted(want - have):
            out.append(issue("missing_interval", "error", table, "expected interval absent from source", d, n, area))
        for d, n in sorted(have - want):
            out.append(issue("unexpected_interval", "warning", table, "interval outside approved window", d, n, area))
    k = ["delivery_date", "interval_no", *extra_key]
    for r in sel_all[sel_all["is_duplicate"]].drop_duplicates(k).itertuples():
        check, sev = ("conflicting_duplicate", "error") if r.has_conflict else ("duplicate_interval", "warning")
        out.append(issue(check, sev, table, "first occurrence kept", r.delivery_date, r.interval_no,
                         getattr(r, "bid_area", None), r.source_file_id))
    return out


def revision_issues(history: pd.DataFrame, key: list[str], value_cols: list[str], table: str) -> list[dict]:
    """Values that changed between Bronze versions of the same logical key."""
    out = []
    h = history.dropna(subset=key)
    multi = h.groupby("bronze_logical_key")["bronze_version"].nunique()
    for lk in multi[multi > 1].index:
        sub = h[h["bronze_logical_key"] == lk]
        for kv, g in sub.groupby(key):
            for c in value_cols:
                vals = g.sort_values("bronze_version")[["bronze_version", c]].drop_duplicates(c)
                if len(vals) > 1:
                    kd = dict(zip(key, kv if isinstance(kv, tuple) else (kv,)))
                    out.append(issue("value_revised", "info", table,
                                     f"{c}: " + ", ".join(f"v{v}={x}" for v, x in vals.itertuples(index=False)),
                                     kd.get("delivery_date"), kd.get("interval_no"), kd.get("bid_area"), lk))
    return out


def reconcile(national: pd.DataFrame, daily: pd.DataFrame) -> pd.DataFrame:
    n = national.dropna(subset=["delivery_date"])
    agg = n.groupby("delivery_date").apply(lambda g: pd.Series({
        "n_intervals": len(g),
        "mcv_mwh": (g["mcv_mw"] * BLOCK_H).sum(min_count=1),
        "final_scheduled_volume_mwh": (g["final_scheduled_volume_mw"] * BLOCK_H).sum(min_count=1),
        "purchase_bid_mwh": (g["purchase_bid_mw"] * BLOCK_H).sum(min_count=1),
        "sell_bid_mwh": (g["sell_bid_mw"] * BLOCK_H).sum(min_count=1),
        "mcp_simple_mean_rs_per_mwh": g["mcp_rs_per_mwh"].mean(),
        "mcp_volume_weighted_rs_per_mwh": (g["mcp_rs_per_mwh"] * g["mcv_mw"]).sum() / g["mcv_mw"].sum(),
    }), include_groups=False)
    rows = []
    d = daily.set_index("delivery_date")
    for day in sorted(set(agg.index) | set(d.index)):
        for metric, tol in RECON_TOL.items():
            comp = agg[metric].get(day) if day in agg.index else None
            rep = d[metric].get(day) if day in d.index else None
            ok = comp is not None and rep is not None and pd.notna(comp) and pd.notna(rep)
            diff = float(comp - rep) if ok else None
            rows.append({"delivery_date": day, "metric": metric, "n_intervals": int(agg["n_intervals"].get(day, 0)),
                         "computed_from_intervals": None if comp is None else float(comp),
                         "reported_daily": None if rep is None else float(rep), "diff": diff, "tolerance": tol,
                         "within_tolerance": bool(ok and abs(diff) <= tol),
                         "status": "not_comparable" if not ok else ("ok" if abs(diff) <= tol else "mismatch")})
    cols = ["delivery_date", "metric", "n_intervals", "computed_from_intervals", "reported_daily", "diff", "tolerance",
            "within_tolerance", "status"]
    return pd.DataFrame(rows, columns=cols).astype({"computed_from_intervals": float, "reported_daily": float,
                                                    "diff": float, "within_tolerance": bool})


def value_issues(nat: pd.DataFrame, area: pd.DataFrame) -> list[dict]:
    out = []
    for r in nat.itertuples():
        for col, flag in (("mcp_rs_per_mwh", r.is_missing_mcp), ("mcv_mw", r.is_missing_mcv)):
            if flag:
                out.append(issue("missing_value", "error", "national_interval", col, r.delivery_date, r.interval_no,
                                 source_file_id=r.source_file_id))
        for col in NATIONAL_NUM.values():
            v = getattr(r, col)
            if v is not None and pd.notna(v) and v < 0:
                out.append(issue("negative_value", "error", "national_interval", f"{col}={v}", r.delivery_date, r.interval_no))
        bids = [x for x in (r.purchase_bid_mw, r.sell_bid_mw) if pd.notna(x)]
        if pd.notna(r.mcv_mw) and bids and r.mcv_mw > min(bids) + PRICE_TOL:
            out.append(issue("mcv_exceeds_bids", "error", "national_interval",
                             f"mcv={r.mcv_mw} buy={r.purchase_bid_mw} sell={r.sell_bid_mw}", r.delivery_date, r.interval_no))
        if r.congestion is None or pd.isna(r.congestion):
            out.append(issue("missing_value", "warning", "national_interval", f"congestion={r.congestion_raw!r}",
                             r.delivery_date, r.interval_no))
    for r in area[area["is_missing_price"]].itertuples():
        out.append(issue("missing_value", "error", "area_interval", "area_price_rs_per_mwh", r.delivery_date,
                         r.interval_no, r.bid_area, r.source_file_id))
    for r in area[area["uncongested_price_mismatch"]].itertuples():
        out.append(issue("uncongested_area_price_mismatch", "warning", "area_interval",
                         f"area={r.area_price_rs_per_mwh} national={r.national_mcp_rs_per_mwh} diff={r.price_diff_rs_per_mwh:.2f}",
                         r.delivery_date, r.interval_no, r.bid_area, r.source_file_id))
    return out


def add_national_comparison(area: pd.DataFrame, nat: pd.DataFrame) -> pd.DataFrame:
    """Join national MCP/congestion onto area rows; flag differences. Values are never altered."""
    m = area.merge(nat[["delivery_date", "interval_no", "mcp_rs_per_mwh", "congestion"]]
                   .rename(columns={"mcp_rs_per_mwh": "national_mcp_rs_per_mwh", "congestion": "national_congestion"}),
                   on=["delivery_date", "interval_no"], how="left")
    m["price_diff_rs_per_mwh"] = m["area_price_rs_per_mwh"] - m["national_mcp_rs_per_mwh"]
    m["price_differs_from_national"] = (m["price_diff_rs_per_mwh"].abs() > PRICE_TOL).fillna(False)
    m["uncongested_price_mismatch"] = m["price_differs_from_national"] & m["national_congestion"].eq(False)
    return m


def schema(df: pd.DataFrame) -> list[dict]:
    return [{"column": c, "dtype": str(t)} for c, t in df.dtypes.items()]


# ------------------------------------------------------------------ build
def build(store: BronzeStore, out_dir: Path, start: date = config.IEX_START, end: date = config.IEX_END) -> dict:
    versions = bronze_versions(store)
    nat_v = [v for v in versions if "/market_snapshot/ONE_FOURTH_HOUR/" in v["logical_key"]]
    day_v = [v for v in versions if "/market_snapshot/DAILY/" in v["logical_key"]]
    area_v = [v for v in versions if "/area_price/" in v["logical_key"]]
    if not nat_v or not day_v or not area_v:
        raise SystemExit("IEX Bronze objects missing: run `bronze iex` first")

    nat_h = pd.DataFrame([row for v in nat_v for row in national_rows(_payload(store, v), _prov(v))])
    area_h = pd.DataFrame([row for v in area_v for row in
                           area_rows(_payload(store, v), v["request"]["params"]["bidArea"], _prov(v))])
    day_h = pd.DataFrame([row for v in day_v for row in daily_rows(_payload(store, v), _prov(v))])
    for df in (nat_h, area_h):
        df["interval_no"] = df["interval_no"].astype("Int16")

    nat_vals = list(NATIONAL_NUM.values()) + ["congestion_raw"]
    nat, nat_sel_all = select(nat_h, ["delivery_date", "interval_no"], nat_vals)
    area, area_sel_all = select(area_h, ["delivery_date", "interval_no", "bid_area"], ["area_price_rs_per_mwh"])
    if day_h.empty:  # an empty DAILY response still yields a typed (empty) table
        day_h = pd.DataFrame(columns=["delivery_date", *DAILY_NUM.values(), *_prov(day_v[0]), "source_record_index",
                                      "source_record_json"]).astype({"is_selected_version": bool})
    daily = day_h[day_h["is_selected_version"]].sort_values("delivery_date").reset_index(drop=True)
    area = add_national_comparison(area, nat)
    recon = reconcile(nat, daily)

    cal = expected_calendar(start, end)
    issues = []
    issues += key_issues(nat_sel_all, nat, cal, "national_interval")
    issues += key_issues(area_sel_all, area, cal, "area_interval", extra_key=("bid_area",))
    issues += value_issues(nat, area)
    issues += revision_issues(nat_h, ["delivery_date", "interval_no"], list(NATIONAL_NUM.values()), "national_interval")
    issues += revision_issues(area_h, ["delivery_date", "interval_no", "bid_area"], ["area_price_rs_per_mwh"], "area_interval")
    for r in recon[recon["status"] == "mismatch"].itertuples():  # not_comparable days are reported separately
        issues.append(issue("daily_reconciliation_mismatch", "warning", "daily_reconciliation",
                            f"{r.metric}: computed={r.computed_from_intervals} reported={r.reported_daily} diff={r.diff}",
                            r.delivery_date))
    missing_days = sorted(set(cal["delivery_date"]) - set(daily["delivery_date"]))
    issues += [issue("missing_daily_summary", "warning", "daily_summary", "no DAILY row", d) for d in missing_days]
    dq = pd.DataFrame(issues, columns=list(issue("", "", "", "").keys()))
    dq = dq.sort_values(["table", "check", "delivery_date", "interval_no", "bid_area"], na_position="first").reset_index(drop=True)

    # Interval-level congestion vs area-price picture (reported, not corrected).
    per_int = area.groupby(["delivery_date", "interval_no"]).agg(
        congestion=("national_congestion", "first"), n_differ=("price_differs_from_national", "sum"))
    tables = {"national_interval_history": nat_h.sort_values(["bronze_version", "delivery_date", "interval_no"]),
              "national_interval": nat, "area_interval_history": area_h.sort_values(["bid_area", "bronze_version", "delivery_date", "interval_no"]),
              "area_interval": area.sort_values(["delivery_date", "interval_no", "bid_area"]), "daily_summary": daily,
              "daily_reconciliation": recon, "dq_issues": dq}
    out_dir.mkdir(parents=True, exist_ok=True)
    for name, df in tables.items():
        df.reset_index(drop=True).to_parquet(out_dir / f"{name}.parquet", index=False)

    report = {
        "inputs": [{k: v[k] for k in ("source_file_id", "bronze_version", "sha256", "is_selected", "retrieval_events",
                                      "first_retrieved_utc", "last_retrieved_utc")} for v in versions],
        "row_counts": {k: len(v) for k, v in tables.items()},
        "expected_intervals": len(cal),
        "checks": {
            "national_unique_keys": int(nat[["delivery_date", "interval_no"]].drop_duplicates().shape[0]),
            "national_days": int(nat["delivery_date"].nunique()),
            "national_days_not_96": [str(d) for d, n in nat.groupby("delivery_date").size().items() if n != 96],
            "area_unique_keys": int(area[["delivery_date", "interval_no", "bid_area"]].drop_duplicates().shape[0]),
            "bid_areas": sorted(area["bid_area"].unique().tolist()),
            "congested_intervals": int(nat["congestion"].sum()),
            "intervals_mcp_at_10000": int((nat["mcp_rs_per_mwh"] == 10000).sum()),
            "area_rows_differing_from_national": int(area["price_differs_from_national"].sum()),
            "area_rows_uncongested_mismatch": int(area["uncongested_price_mismatch"].sum()),
            "intervals_uncongested_with_area_mismatch": int(((per_int["congestion"] == False) & (per_int["n_differ"] > 0)).sum()),  # noqa: E712
            "intervals_congested_with_no_area_difference": int(((per_int["congestion"] == True) & (per_int["n_differ"] == 0)).sum()),  # noqa: E712
            "area_prices_distinct_in_uncongested_mismatch_intervals": sorted(
                area[area["uncongested_price_mismatch"]].groupby(["delivery_date", "interval_no"])["area_price_rs_per_mwh"]
                .nunique().unique().tolist()),
            "days_with_uncongested_mismatch": int(per_int[(per_int["congestion"] == False) & (per_int["n_differ"] > 0)]  # noqa: E712
                                                  .index.get_level_values(0).nunique()),
            "days_with_uncongested_mismatch_but_no_congested_block": sorted(str(d) for d in
                set(per_int[(per_int["congestion"] == False) & (per_int["n_differ"] > 0)].index.get_level_values(0))  # noqa: E712
                - set(per_int[per_int["congestion"] == True].index.get_level_values(0))),  # noqa: E712
            "first_day_with_congestion": str(min(nat.loc[nat["congestion"] == True, "delivery_date"], default=None)),  # noqa: E712
            "max_abs_uncongested_diff_rs_per_mwh": float(area.loc[area["uncongested_price_mismatch"], "price_diff_rs_per_mwh"].abs().max())
            if area["uncongested_price_mismatch"].any() else 0.0,
            "reconciliation_rows": len(recon), "reconciliation_status": recon["status"].value_counts().to_dict(),
            "reconciliation_max_abs_diff": {m: (None if g["diff"].isna().all() else float(g["diff"].abs().max()))
                                            for m, g in recon.groupby("metric")},
            "days_fsv_differs_from_mcv_daily": int((daily["final_scheduled_volume_mwh"] - daily["mcv_mwh"]).abs().gt(0.005).sum()),
        },
        "dq_issue_counts": {f"{t}/{c}/{s}": int(n) for (t, c, s), n in dq.groupby(["table", "check", "severity"]).size().items()},
        "schemas": {k: schema(v) for k, v in tables.items() if not k.endswith("_history")},
    }
    (out_dir / "dq_report.json").write_text(json.dumps(report, indent=1, default=str) + "\n")
    return report
