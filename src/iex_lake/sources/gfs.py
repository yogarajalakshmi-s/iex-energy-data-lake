"""NOAA GFS 0.25 deg GRIB2 from the AWS Open Data bucket.

Each forecast step is one large GRIB2 object (~500 MB) with a text `.idx` listing
the byte offset of every message. We download only the required messages with
HTTP Range requests and keep those exact bytes as Bronze, plus the `.idx` file.

Availability evidence: S3 `Last-Modified` = time the object was last written to
the AWS mirror. The object therefore existed on AWS by then (an upper bound on
first availability there). It is *not* NCEP's original publication time.
"""

from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from .. import config
from ..bronze import BronzeStore, Retrieval, utc_now
from ..http import FetchError, fetch

ORG = "NOAA NCEP (via AWS Open Data: noaa-gfs-bdp-pds)"


# ------------------------------------------------------------------ idx parsing
@dataclass(frozen=True)
class IdxEntry:
    msg: int
    start: int
    end: int | None  # inclusive; None = to end of object
    var: str
    level: str
    line: str


def parse_idx(text: str) -> list[IdxEntry]:
    """Parse a wgrib2-style inventory: `msg:offset:d=YYYYMMDDHH:VAR:LEVEL:FCST:`."""
    rows = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = line.split(":")
        rows.append((int(parts[0]), int(parts[1]), parts[3], parts[4], line))
    out = []
    for i, (msg, start, var, level, line) in enumerate(rows):
        end = rows[i + 1][1] - 1 if i + 1 < len(rows) else None
        out.append(IdxEntry(msg, start, end, var, level, line))
    return out


def find_field(entries: list[IdxEntry], var: str, level: str) -> IdxEntry:
    hits = [e for e in entries if e.var == var and e.level == level]
    if len(hits) != 1:
        raise ValueError(f"expected exactly one {var}:{level} message, found {len(hits)}")
    return hits[0]


def validate_grib_message(data: bytes) -> None:
    if not (data[:4] == b"GRIB" and data[-4:] == b"7777"):
        raise ValueError("not a complete GRIB message (missing GRIB/7777 markers)")
    if data[7] != 2:
        raise ValueError(f"expected GRIB edition 2, got {data[7]}")
    declared = int.from_bytes(data[8:16], "big")
    if declared != len(data):
        raise ValueError(f"GRIB2 declared length {declared} != received {len(data)}")


# ---------------------------------------------------------------- run planning
def object_key(init: datetime, step: int) -> str:
    return f"gfs.{init:%Y%m%d}/{init:%H}/atmos/gfs.t{init:%H}z.pgrb2.0p25.f{step:03d}"


def steps_for(init: datetime, delivery_date: date) -> list[int]:
    """Hourly steps whose valid times bracket the whole IST delivery day."""
    start, end = config.delivery_window_utc(delivery_date)
    first = start.replace(minute=0)  # 18:30Z -> 18:00Z
    last = end.replace(minute=0) + timedelta(hours=1) if end.minute else end  # 18:30Z -> 19:00Z
    return [int((first - init).total_seconds() // 3600) + h for h in range(int((last - first).total_seconds() // 3600) + 1)]


def candidate_runs(delivery_date: date) -> list[datetime]:
    """Latest-first runs considered for a delivery day: 00z D-1, then 18z/12z/06z/00z D-2."""
    d1 = delivery_date - timedelta(days=1)
    base = datetime(d1.year, d1.month, d1.day, tzinfo=timezone.utc)
    return [base - timedelta(hours=6 * k) for k in range(5)]


def head_last_modified(key: str) -> tuple[str | None, str | None]:
    try:
        r = fetch(f"{config.GFS_BUCKET}/{key}", method="HEAD", retries=3)
    except FetchError as exc:
        return None, str(exc)
    lm = r.headers.get("last-modified")
    return (parsedate_to_datetime(lm).astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if lm else None), None


def plan(out_path: Path | None = None) -> dict:
    """Survey upload times and select one primary run per delivery day + one extra overlapping run.

    Primary rule: the latest candidate run whose every required step object has
    Last-Modified <= forecast cutoff. If no candidate qualifies the day is flagged.
    """
    days = []
    surveyed: dict[tuple[str, int], dict] = {}

    def survey(init: datetime, steps: list[int]) -> list[dict]:
        rows = []
        for s in steps:
            k = (init.isoformat(), s)
            if k not in surveyed:
                lm, err = head_last_modified(object_key(init, s))
                surveyed[k] = {"step": s, "key": object_key(init, s), "last_modified_utc": lm, "error": err}
            rows.append(surveyed[k])
        return rows

    for d in config.weather_dates():
        cutoff = config.forecast_cutoff_utc(d)
        considered = []
        primary = None
        for init in candidate_runs(d):
            steps = steps_for(init, d)
            rows = survey(init, steps)
            lms = [r["last_modified_utc"] for r in rows]
            ok = all(lms) and max(lms) <= cutoff.isoformat().replace("+00:00", "Z")
            considered.append({"init_utc": init.isoformat(), "steps": [steps[0], steps[-1]],
                               "latest_upload_utc": max(lms) if all(lms) else None, "eligible": ok,
                               "missing": [r["key"] for r in rows if not r["last_modified_utc"]]})
            if ok:
                primary = {"init_utc": init.isoformat(), "steps": steps}
                break
        days.append({"delivery_date": d.isoformat(), "cutoff_utc": cutoff.isoformat(),
                     "primary": primary, "considered": considered})

    # Extra overlapping run: the next-earlier run after the first day's primary, same valid hours.
    first = days[0]
    extra = None
    if first["primary"]:
        p_init = datetime.fromisoformat(first["primary"]["init_utc"])
        e_init = p_init - timedelta(hours=6)
        d0 = date.fromisoformat(first["delivery_date"])
        e_steps = steps_for(e_init, d0)
        rows = survey(e_init, e_steps)
        extra = {"init_utc": e_init.isoformat(), "steps": e_steps, "covers_delivery_date": first["delivery_date"],
                 "latest_upload_utc": max(r["last_modified_utc"] for r in rows) if all(r["last_modified_utc"] for r in rows) else None}

    downloads: dict[str, set[int]] = {}
    for day in days:
        if day["primary"]:
            downloads.setdefault(day["primary"]["init_utc"], set()).update(day["primary"]["steps"])
    if extra:
        downloads.setdefault(extra["init_utc"], set()).update(extra["steps"])
    n_steps = sum(len(v) for v in downloads.values())
    per_step = len(config.GFS_FIELDS) + 1  # messages + idx
    result = {
        "created_utc": utc_now(),
        "rule": "primary = latest of [00z D-1, 18z D-2, 12z D-2, 06z D-2, 00z D-2] with all required step objects "
                "Last-Modified <= cutoff (D-1 10:00 IST); extra = run 6 h before first day's primary",
        "days": days,
        "extra_run": extra,
        "downloads": {k: sorted(v) for k, v in sorted(downloads.items())},
        "estimate": {"runs": len(downloads), "steps": n_steps,
                     "get_requests": n_steps * per_step + len(downloads) * len(config.GFS_STATIC_FIELDS),
                     "head_requests_survey": len(surveyed)},
    }
    if out_path:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, indent=2))
    return result


# ------------------------------------------------------------------- ingestion
def _slug(level: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", level.lower()).strip("_")


def message_key(init: datetime, step: int, var: str, level: str) -> str:
    return f"noaa_gfs_0p25/{init:%Y%m%d%H}/f{step:03d}/{var}_{_slug(level)}"


def ingest_step(store: BronzeStore, init: datetime, step: int, fields, refresh: bool = False) -> dict:
    keys = {(v, lvl): message_key(init, step, v, lvl) for v, lvl in fields}
    if not refresh and all(store.has(k) for k in keys.values()):
        return {"step": step, "skipped": len(keys), "stored": 0, "failed": 0}
    okey = object_key(init, step)
    url = f"{config.GFS_BUCKET}/{okey}"
    idx_key = f"noaa_gfs_0p25/{init:%Y%m%d%H}/f{step:03d}/idx"
    try:
        r = fetch(url + ".idx")
    except FetchError as exc:
        store.record_failure(idx_key, url + ".idx", str(exc), exc.attempts)
        return {"step": step, "skipped": 0, "stored": 0, "failed": len(keys)}
    idx_rec = store.store(r.body, Retrieval(
        logical_key=idx_key, source_organization=ORG, source_url=url + ".idx",
        original_filename=okey.rsplit("/", 1)[1] + ".idx", ext="idx",
        http={"status": r.status, "last_modified": r.headers.get("last-modified"), "etag": r.headers.get("etag")},
        extra={"model": "GFS", "resolution_deg": 0.25, "init_utc": init.isoformat(), "step_h": step}))
    entries = parse_idx(r.body.decode("ascii"))
    stats = {"step": step, "skipped": 0, "stored": 0, "failed": 0}
    for (var, level), key in keys.items():
        if not refresh and store.has(key):
            stats["skipped"] += 1
            continue
        try:
            e = find_field(entries, var, level)
            rng = f"bytes={e.start}-{'' if e.end is None else e.end}"
            m = fetch(url, headers={"Range": rng})
            if m.status != 206:
                raise ValueError(f"expected 206 Partial Content, got {m.status}")
            validate_grib_message(m.body)
        except (FetchError, ValueError) as exc:
            store.record_failure(key, url, str(exc), getattr(exc, "attempts", 1))
            stats["failed"] += 1
            continue
        lm = m.headers.get("last-modified")
        lm_utc = parsedate_to_datetime(lm).astimezone(timezone.utc).isoformat().replace("+00:00", "Z") if lm else None
        valid = init + timedelta(hours=step)
        store.store(m.body, Retrieval(
            logical_key=key, source_organization=ORG, source_url=url,
            original_filename=f"{okey.rsplit('/', 1)[1]}[{e.start}:{'' if e.end is None else e.end}]", ext="grib2",
            request={"method": "GET", "range": rng},
            http={"status": m.status, "content_range": m.headers.get("content-range"),
                  "last_modified": lm, "etag": m.headers.get("etag")},
            observation_start=valid.isoformat(), observation_end=valid.isoformat(),
            availability_ts_utc=lm_utc, availability_ts_source="aws_s3_last_modified_upper_bound",
            extra={"model": "GFS", "resolution_deg": 0.25, "init_utc": init.isoformat(), "step_h": step,
                   "valid_utc": valid.isoformat(), "variable": var, "level": level, "object_key": okey,
                   "byte_start": e.start, "byte_end": e.end, "idx_line": e.line, "idx_msg": e.msg,
                   "idx_source_file_id": idx_rec["source_file_id"]}))
        stats["stored"] += 1
    return stats


def ingest(store: BronzeStore, plan_result: dict, workers: int = 8, refresh: bool = False) -> list[dict]:
    jobs = []
    for init_s, steps in plan_result["downloads"].items():
        init = datetime.fromisoformat(init_s)
        for i, s in enumerate(steps):
            fields = list(config.GFS_FIELDS) + (list(config.GFS_STATIC_FIELDS) if i == 0 else [])
            jobs.append((init, s, fields))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda j: ingest_step(store, *j, refresh=refresh), jobs))
