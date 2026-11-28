import json
from datetime import date, datetime, timedelta, timezone

import pytest

from iex_lake import config
from iex_lake.bronze import BronzeStore
from iex_lake.http import Response
from iex_lake.sources import boundaries, era5, gfs, iex

UTC = timezone.utc


def grib2(payload=b"\x00" * 8):
    n = 16 + len(payload) + 4
    return b"GRIB" + b"\x00\x00" + b"\x00" + b"\x02" + n.to_bytes(8, "big") + payload + b"7777"


IDX = (
    "1:0:d=2026090500:TMP:2 m above ground:18 hour fcst:\n"
    "2:100:d=2026090500:DPT:2 m above ground:18 hour fcst:\n"
    "3:250:d=2026090500:UGRD:100 m above ground:18 hour fcst:\n"
)


# ------------------------------------------------------------------- GFS
def test_parse_idx_byte_ranges_inclusive_and_open_ended_last():
    e = gfs.parse_idx(IDX)
    assert [(x.start, x.end) for x in e] == [(0, 99), (100, 249), (250, None)]
    assert gfs.find_field(e, "UGRD", "100 m above ground").msg == 3


def test_find_field_requires_exactly_one_match():
    with pytest.raises(ValueError):
        gfs.find_field(gfs.parse_idx(IDX), "VGRD", "10 m above ground")


def test_validate_grib_message():
    gfs.validate_grib_message(grib2())
    with pytest.raises(ValueError):
        gfs.validate_grib_message(grib2()[:-1])          # truncated
    bad = bytearray(grib2()); bad[7] = 1
    with pytest.raises(ValueError):
        gfs.validate_grib_message(bytes(bad))            # GRIB1


def test_steps_cover_whole_ist_delivery_day():
    init = datetime(2026, 9, 5, 0, tzinfo=UTC)
    steps = gfs.steps_for(init, date(2026, 9, 6))
    start, end = config.delivery_window_utc(date(2026, 9, 6))
    valid = [init + timedelta(hours=s) for s in steps]
    assert steps == list(range(18, 44))
    assert valid[0] <= start and valid[-1] >= end and len(steps) == 26


def test_cutoff_is_10_ist_day_before():
    assert config.forecast_cutoff_utc(date(2026, 9, 6)) == datetime(2026, 9, 5, 4, 30, tzinfo=UTC)


def _fake_head(late_runs):
    def head(key):
        run = key.split("/")[0][4:] + key.split("/")[1]  # YYYYMMDDHH
        init = datetime.strptime(run, "%Y%m%d%H").replace(tzinfo=UTC)
        lm = init + timedelta(hours=10 if run in late_runs else 4)
        return lm.isoformat().replace("+00:00", "Z"), None
    return head


def test_plan_selects_latest_eligible_run_and_falls_back(monkeypatch):
    monkeypatch.setattr(gfs, "head_last_modified", _fake_head(late_runs={"2026090700"}))
    p = gfs.plan()
    by_day = {d["delivery_date"]: d for d in p["days"]}
    assert by_day["2026-09-06"]["primary"]["init_utc"].startswith("2026-09-05T00")
    # 00z D-1 uploaded after cutoff -> 18z D-2 chosen
    assert by_day["2026-09-08"]["primary"]["init_utc"].startswith("2026-09-06T18")
    assert by_day["2026-09-08"]["considered"][0]["eligible"] is False
    assert p["extra_run"]["init_utc"].startswith("2026-09-04T18")
    for d in p["days"]:  # never selects a run uploaded after the cutoff
        assert d["considered"][-1]["latest_upload_utc"] <= d["cutoff_utc"].replace("+00:00", "Z")


def test_plan_flags_day_with_no_eligible_run(monkeypatch):
    monkeypatch.setattr(gfs, "head_last_modified", lambda k: (None, "HTTP 404"))
    p = gfs.plan()
    assert all(d["primary"] is None for d in p["days"]) and p["downloads"] == {}


def test_ingest_step_stores_messages_with_provenance_and_resumes(tmp_path, monkeypatch):
    body = grib2()
    calls = []

    def fake_fetch(url, headers=None, **kw):
        calls.append((url, headers))
        if url.endswith(".idx"):
            return Response(url, 200, {"last-modified": "Sat, 05 Sep 2026 03:40:00 GMT"}, IDX.encode())
        return Response(url, 206, {"last-modified": "Sat, 05 Sep 2026 04:00:00 GMT",
                                   "content-range": headers["Range"]}, body)
    monkeypatch.setattr(gfs, "fetch", fake_fetch)
    store = BronzeStore(tmp_path)
    init = datetime(2026, 9, 5, tzinfo=UTC)
    fields = [("TMP", "2 m above ground"), ("UGRD", "100 m above ground")]
    st = gfs.ingest_step(store, init, 18, fields)
    assert st["stored"] == 2 and st["failed"] == 0
    recs = [r for r in store.read_manifest() if r["original_filename"].endswith("]")]
    tmp = next(r for r in recs if r["extra"]["variable"] == "TMP")
    assert tmp["request"]["range"] == "bytes=0-99" and tmp["extra"]["object_key"].endswith("f018")
    assert tmp["availability_ts_utc"] == "2026-09-05T04:00:00Z"
    assert tmp["availability_ts_source"].startswith("aws_s3_last_modified")
    assert tmp["publication_ts_utc"] is None and tmp["extra"]["valid_utc"].startswith("2026-09-05T18")
    n = len(calls)
    assert gfs.ingest_step(store, init, 18, fields)["skipped"] == 2 and len(calls) == n  # resume: no requests


def test_ingest_step_records_failure_for_invalid_message(tmp_path, monkeypatch):
    def fake_fetch(url, headers=None, **kw):
        if url.endswith(".idx"):
            return Response(url, 200, {}, IDX.encode())
        return Response(url, 206, {}, b"<html>not grib</html>")
    monkeypatch.setattr(gfs, "fetch", fake_fetch)
    store = BronzeStore(tmp_path)
    st = gfs.ingest_step(store, datetime(2026, 9, 5, tzinfo=UTC), 18, [("TMP", "2 m above ground")])
    assert st["failed"] == 1 and not store.has(gfs.message_key(datetime(2026, 9, 5, tzinfo=UTC), 18, "TMP", "2 m above ground"))
    assert store.failures_path.exists()


# ------------------------------------------------------------------ ERA5
def test_lattice_cells_intersect_bbox_and_are_on_grid():
    # 14.75 cell spans 14.625-14.875 and misses the bbox (min 14.9); 15.0 is the first intersecting row
    pts = era5.lattice((73.68, 14.9, 74.34, 15.8))
    lats = sorted({p[0] for p in pts}); lons = sorted({p[1] for p in pts})
    assert lats[0] == 15.0 and lats[-1] == 15.75 and lons[0] == 73.75 and lons[-1] == 74.25
    assert all((p[0] * 4).is_integer() and (p[1] * 4).is_integer() for p in pts)


def test_request_params_disable_downscaling_and_span_ist_window():
    p = era5.request_params([(15.5, 74.0), (15.75, 74.0)])
    assert p["cell_selection"] == "nearest" and p["elevation"] == "nan,nan" and p["models"] == "era5"
    assert p["start_date"] == "2026-09-05" and p["end_date"] == "2026-09-12" and p["timezone"] == "GMT"
    assert set(p["hourly"].split(",")) >= {"temperature_2m", "dew_point_2m", "wind_speed_10m", "wind_speed_100m"}


def test_coordinate_check_detects_off_grid_response():
    pts = [(15.5, 74.0), (15.75, 74.0)]
    body = json.dumps([{"latitude": 15.5, "longitude": 74.0}, {"latitude": 15.7, "longitude": 74.05}]).encode()
    assert era5.check_coordinates(body, pts) == [{"requested": [15.75, 74.0], "returned": [15.7, 74.05]}]
    with pytest.raises(ValueError):
        era5.check_coordinates(body, pts[:1])


def test_data_hash_ignores_generation_time_but_not_values():
    a = json.dumps([{"latitude": 15.5, "generationtime_ms": 0.1, "hourly": {"t": [1.0]}}]).encode()
    b = json.dumps([{"latitude": 15.5, "generationtime_ms": 0.9, "hourly": {"t": [1.0]}}]).encode()
    c = json.dumps([{"latitude": 15.5, "generationtime_ms": 0.1, "hourly": {"t": [1.1]}}]).encode()
    assert era5.data_sha256(a) == era5.data_sha256(b) != era5.data_sha256(c)


# ------------------------------------------------------------ IEX / bounds
def test_iex_requests_cover_national_and_all_13_areas():
    keys = [k for k, _, _ in iex.requests()]
    assert sum("area_price" in k for k in keys) == 13
    assert any("market_snapshot/ONE_FOURTH_HOUR" in k for k in keys)
    _, _, params = iex.requests()[0]
    assert params == {"interval": "ONE_FOURTH_HOUR", "fromDate": "27-08-2026", "toDate": "24-11-2026"}


def test_iex_validate_rejects_error_payload():
    with pytest.raises(ValueError):
        iex.validate(b'{"statusCode":400,"message":"Data validation error"}')


def test_state_bounds_from_geojson():
    gj = {"features": [{"properties": {"shapeName": "Goa"},
                        "geometry": {"type": "MultiPolygon", "coordinates": [[[[73.7, 14.9], [74.3, 15.0], [74.0, 15.8], [73.7, 14.9]]]]}}]}
    assert boundaries.state_bounds(json.dumps(gj).encode(), ("Goa",)) == {"Goa": (73.7, 14.9, 74.3, 15.8)}
    with pytest.raises(ValueError):
        boundaries.state_bounds(json.dumps(gj).encode(), ("Goa", "Sikkim"))
