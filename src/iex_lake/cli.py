"""Bronze commands.

    uv run python -m iex_lake.cli gfs-plan            # survey upload times, write plan, print estimate
    uv run python -m iex_lake.cli bronze iex|boundaries|era5|gfs|all [--refresh]
    uv run python -m iex_lake.cli summary             # counts and sizes from the manifest
    uv run python -m iex_lake.cli verify              # recompute hashes, check coverage
    uv run python -m iex_lake.cli manifest export     # tracked, portable copy -> manifests/
    uv run python -m iex_lake.cli manifest compare    # local Bronze vs manifests/bronze_manifest.jsonl
    uv run python -m iex_lake.cli silver iex          # Bronze IEX JSON -> data/silver/iex/*.parquet
    uv run python -m iex_lake.cli silver weather      # GRIB2/ERA5/boundaries -> data/silver/weather/*.parquet
    uv run python -m iex_lake.cli gold                # Silver -> data/gold/ (+ docs/gold_feature_registry.json)
    uv run python -m iex_lake.cli validate            # end-to-end checks of real Bronze/Silver/Gold -> docs/m6_validation_report.json

On macOS, if `No module named iex_lake` appears (the venv's .pth file gets the
`hidden` flag and Python skips it), prefix commands with PYTHONPATH=src.

Re-running any command is safe: completed logical keys are skipped (resume);
--refresh re-downloads and records 'unchanged' or 'revised' events.
"""

from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path

from . import gold, manifest, silver_iex, silver_weather, validate
from .bronze import BronzeStore
from .sources import boundaries, era5, gfs, iex

ROOT = Path("data/bronze")
PLAN = ROOT / "plans" / "gfs_plan.json"
TRACKED = Path("manifests")
SILVER_IEX = Path("data/silver/iex")
SILVER_WEATHER = Path("data/silver/weather")
GOLD = Path("data/gold")
REGISTRY_COPY = Path("docs/gold_feature_registry.json")  # tracked copy of the machine-readable registry


def _latest_adm1(store: BronzeStore) -> dict:
    recs = [r for r in store.read_manifest() if r["logical_key"].startswith("geoboundaries/IND/ADM1/IND-ADM1")]
    if not recs:
        raise SystemExit("ADM1 boundaries not in Bronze yet: run `bronze boundaries` first")
    return recs[-1]


def run_bronze(source: str, refresh: bool, plan_path: Path = PLAN) -> None:
    store = BronzeStore(ROOT)
    if source in ("iex", "all"):
        print(json.dumps(iex.ingest(store, refresh), indent=1))
    if source in ("boundaries", "all"):
        print(json.dumps(boundaries.ingest(store, refresh), indent=1))
    if source in ("era5", "all"):
        adm1 = _latest_adm1(store)
        bounds = boundaries.state_bounds((ROOT / adm1["local_path"]).read_bytes(), era5.config.STATES)
        print(json.dumps(era5.ingest(store, bounds, adm1["source_file_id"], refresh), indent=1))
    if source in ("gfs", "all"):
        if not plan_path.exists():
            raise SystemExit(f"no GFS plan at {plan_path}: run `gfs-plan` or pass --plan manifests/gfs_plan.json")
        res = gfs.ingest(store, json.loads(plan_path.read_text()), refresh=refresh)
        tot = collections.Counter()
        for r in res:
            tot.update({k: r[k] for k in ("stored", "skipped", "failed")})
        print(json.dumps(dict(tot)))


def summary() -> None:
    store = BronzeStore(ROOT)
    recs = store.read_manifest()
    by_src = collections.defaultdict(lambda: {"events": 0, "logical_keys": set(), "objects": set(), "bytes": 0,
                                              "event_types": collections.Counter()})
    for r in recs:
        s = by_src[r["logical_key"].split("/")[0]]
        s["events"] += 1
        s["logical_keys"].add(r["logical_key"])
        s["event_types"][r["event"]] += 1
        if r["local_path"] not in s["objects"]:
            s["objects"].add(r["local_path"])
            s["bytes"] += r["size_bytes"]
    fails = store.failures_path.read_text().splitlines() if store.failures_path.exists() else []
    out = {k: {"events": v["events"], "logical_keys": len(v["logical_keys"]), "objects": len(v["objects"]),
               "MB": round(v["bytes"] / 1e6, 2), "event_types": dict(v["event_types"])} for k, v in sorted(by_src.items())}
    out["_failures_logged"] = len(fails)
    print(json.dumps(out, indent=1))


def verify() -> None:
    """Integrity + coverage of Bronze: recompute hashes, check planned GFS coverage, basic payload completeness."""
    from .bronze import sha256_bytes
    store = BronzeStore(ROOT)
    recs = store.read_manifest()
    latest = {r["logical_key"]: r for r in recs}  # last event per logical key
    bad_hash = [r["local_path"] for r in {r["local_path"]: r for r in recs}.values()
                if sha256_bytes((ROOT / r["local_path"]).read_bytes()) != r["sha256"]]
    out = {"objects_checked": len({r["local_path"] for r in recs}), "hash_mismatches": bad_hash}

    # GFS: every planned (run, step, field) present
    if PLAN.exists():
        plan = json.loads(PLAN.read_text())
        missing = []
        for init_s, steps in plan["downloads"].items():
            init = gfs.datetime.fromisoformat(init_s)
            for i, st in enumerate(steps):
                flds = list(gfs.config.GFS_FIELDS) + (list(gfs.config.GFS_STATIC_FIELDS) if i == 0 else [])
                missing += [gfs.message_key(init, st, v, l) for v, l in flds if gfs.message_key(init, st, v, l) not in latest]
        gr = [r for r in latest.values() if r["logical_key"].startswith("noaa_gfs") and r["local_path"].endswith(".grib2")]
        late = [r["logical_key"] for r in gr if r["extra"]["init_utc"] in [d["primary"]["init_utc"] for d in plan["days"] if d["primary"]]
                and r["availability_ts_utc"] is None]
        out["gfs"] = {"runs": len(plan["downloads"]), "messages": len(gr), "missing": missing[:20], "n_missing": len(missing),
                      "messages_without_upload_ts": len(late)}

    # IEX: 96 x 90 national rows, 13 areas
    iexr = {k: v for k, v in latest.items() if k.startswith("iex_dam/")}
    nat = next((v for k, v in iexr.items() if "ONE_FOURTH_HOUR" in k), None)
    if nat:
        rows = json.loads((ROOT / nat["local_path"]).read_bytes())["data"]
        days = collections.Counter(r["date"] for r in rows)
        out["iex"] = {"national_rows": len(rows), "days": len(days), "days_not_96": [d for d, n in days.items() if n != 96],
                      "area_files": sum("area_price" in k for k in iexr)}

    # ERA5: per location 192 hours (8 UTC days), nulls per variable
    e5 = [v for k, v in latest.items() if k.startswith("era5_open_meteo/")]
    if e5:
        locs, nulls, hours = 0, collections.Counter(), collections.Counter()
        for r in e5:
            for d in json.loads((ROOT / r["local_path"]).read_bytes()):
                locs += 1
                hours[len(d["hourly"]["time"])] += 1
                for var in era5.config.ERA5_VARIABLES:
                    nulls[var] += sum(x is None for x in d["hourly"][var])
        out["era5"] = {"locations": locs, "hours_per_location": dict(hours), "null_values": dict(nulls),
                       "units": json.loads((ROOT / e5[0]["local_path"]).read_bytes())[0]["hourly_units"]}
    print(json.dumps(out, indent=1))


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="iex_lake")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("gfs-plan")
    b = sub.add_parser("bronze")
    b.add_argument("source", choices=["iex", "boundaries", "era5", "gfs", "all"])
    b.add_argument("--refresh", action="store_true")
    b.add_argument("--plan", type=Path, default=PLAN, help="GFS plan to execute (e.g. the tracked manifests/gfs_plan.json)")
    m = sub.add_parser("manifest")
    m.add_argument("action", choices=["export", "compare"])
    s = sub.add_parser("silver")
    s.add_argument("source", choices=["iex", "weather"])
    sub.add_parser("gold")
    sub.add_parser("validate")
    sub.add_parser("summary")
    sub.add_parser("verify")
    a = p.parse_args(argv)
    if a.cmd == "gfs-plan":
        res = gfs.plan(PLAN)
        for d in res["days"]:
            pr = d["primary"]
            print(d["delivery_date"], "cutoff", d["cutoff_utc"], "->",
                  (pr["init_utc"] + f" steps f{pr['steps'][0]:03d}-f{pr['steps'][-1]:03d}") if pr else "NO ELIGIBLE RUN",
                  "| considered:", [(c["init_utc"][5:13], c["latest_upload_utc"], c["eligible"]) for c in d["considered"]])
        print("extra:", res["extra_run"] and {k: res["extra_run"][k] for k in ("init_utc", "covers_delivery_date", "latest_upload_utc")})
        print("estimate:", res["estimate"], "| plan written to", PLAN)
    elif a.cmd == "bronze":
        run_bronze(a.source, a.refresh, a.plan)
    elif a.cmd == "manifest":
        store = BronzeStore(ROOT)
        res = (manifest.export(store, TRACKED, PLAN) if a.action == "export"
               else manifest.compare(store, TRACKED / "bronze_manifest.jsonl"))
        print(json.dumps(res, indent=1))
    elif a.cmd == "silver" and a.source == "weather":
        plan_path = PLAN if PLAN.exists() else TRACKED / "gfs_plan.json"
        rep = silver_weather.build(BronzeStore(ROOT), SILVER_WEATHER, json.loads(plan_path.read_text()))
        print(json.dumps({k: v for k, v in rep.items() if k != "schemas"}, indent=1, default=str))
    elif a.cmd == "silver":
        rep = silver_iex.build(BronzeStore(ROOT), SILVER_IEX)
        print(json.dumps({"row_counts": rep["row_counts"], "checks": rep["checks"],
                          "dq_issue_counts": rep["dq_issue_counts"]}, indent=1, default=str))
    elif a.cmd == "gold":
        rep = gold.build(SILVER_IEX, SILVER_WEATHER, GOLD, REGISTRY_COPY)
        print(json.dumps({k: rep[k] for k in ("rows", "columns", "columns_by_role", "allowlist_sizes", "weather_coverage",
                                              "selected_runs", "market_history")}
                         | {"validation": {k: rep["validation"][k] for k in ("n_failed_checks", "failed_checks", "n_warnings")}},
                         indent=1, default=str))
    elif a.cmd == "validate":
        res = validate.run(ROOT, TRACKED, SILVER_IEX, SILVER_WEATHER, GOLD, REGISTRY_COPY, Path("docs/m6_validation_report.json"))
        print(json.dumps(res["summary"], indent=1))
    elif a.cmd == "verify":
        verify()
    else:
        summary()


if __name__ == "__main__":
    main()
