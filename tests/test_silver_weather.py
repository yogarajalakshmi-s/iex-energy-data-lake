"""Weather/spatial Silver on synthetic fixtures: GRIB2 messages built with ecCodes, small polygons."""

import json
import math

import eccodes as ec
import numpy as np
import pandas as pd
import pytest
import shapely
from shapely.geometry import box, mapping

from iex_lake import silver_weather as sw
from iex_lake import spatial
from iex_lake.bronze import BronzeStore, Retrieval

# (idx variable, idx level) -> GRIB2 (discipline, category, number, surface type, level)
PARAMS = {("TMP", "2 m above ground"): (0, 0, 0, 103, 2), ("DPT", "2 m above ground"): (0, 0, 6, 103, 2),
          ("RH", "2 m above ground"): (0, 1, 1, 103, 2), ("UGRD", "10 m above ground"): (0, 2, 2, 103, 10),
          ("VGRD", "10 m above ground"): (0, 2, 3, 103, 10), ("UGRD", "100 m above ground"): (0, 2, 2, 103, 100),
          ("VGRD", "100 m above ground"): (0, 2, 3, 103, 100), ("LAND", "surface"): (2, 0, 0, 1, 0),
          ("HGT", "surface"): (0, 3, 5, 1, 0)}
GRID = {"centre": "kwbc", "Ni": 1440, "Nj": 721, "latitudeOfFirstGridPointInDegrees": 90.0,
        "longitudeOfFirstGridPointInDegrees": 0.0, "latitudeOfLastGridPointInDegrees": -90.0,
        "longitudeOfLastGridPointInDegrees": 359.75, "iDirectionIncrementInDegrees": 0.25,
        "jDirectionIncrementInDegrees": 0.25, "jScansPositively": 0, "iScansNegatively": 0}


def grib(var, init, step, values, bits=0):
    h = ec.codes_grib_new_from_samples("regular_ll_sfc_grib2")
    try:
        for k, v in GRID.items():
            ec.codes_set(h, k, v)
        d, c, n, t, lv = PARAMS[var]
        for k, v in (("discipline", d), ("parameterCategory", c), ("parameterNumber", n), ("typeOfFirstFixedSurface", t),
                     ("scaleFactorOfFirstFixedSurface", 0), ("scaledValueOfFirstFixedSurface", lv),
                     ("dataDate", int(init.strftime("%Y%m%d"))), ("dataTime", init.hour * 100), ("forecastTime", step)):
            ec.codes_set(h, k, v)
        if bits:
            ec.codes_set(h, "bitsPerValue", bits)
        ec.codes_set_values(h, values)
        return ec.codes_get_message(h)
    finally:
        ec.codes_release(h)


def put_gfs(store, var, init, step, values, uploaded="2026-09-05T03:00:00Z"):
    valid = init + pd.Timedelta(hours=step)
    tag = f"{var[0]}_{var[1].replace(' ', '_')}"
    store.store(grib(var, init, step, values), Retrieval(
        logical_key=f"noaa_gfs_0p25/{init:%Y%m%d%H}/f{step:03d}/{tag}", source_organization="NOAA",
        source_url="https://x.test", original_filename="gfs", ext="grib2", availability_ts_utc=uploaded,
        availability_ts_source="aws_s3_last_modified_upper_bound", http={"etag": "e"},
        extra={"init_utc": init.isoformat(), "valid_utc": valid.isoformat(), "step_h": step, "variable": var[0],
               "level": var[1], "object_key": f"gfs.{init:%Y%m%d}/{init:%H}/atmos/gfs.t{init:%H}z.pgrb2.0p25.f{step:03d}",
               "byte_start": 0, "byte_end": 9, "idx_line": "1:0:...", "idx_source_file_id": "idx@x"}))


N = 1038240
CELLS = [(10.0, 76.25), (10.25, 76.25)]
U10, V10 = 3.0, -4.0


def gfs_store(tmp_path):
    st = BronzeStore(tmp_path / "b")
    runs = {pd.Timestamp("2026-09-05T00:00Z"): (18, 19), pd.Timestamp("2026-09-04T18:00Z"): (24, 25)}  # same valid hours
    for init, steps in runs.items():
        for i, step in enumerate(steps):
            for var in list(PARAMS)[:7]:
                val = {"TMP": 300.0, "DPT": 295.0, "RH": 80.0, "UGRD": U10, "VGRD": V10}[var[0]]
                put_gfs(st, var, init, step, np.full(N, val), uploaded=f"2026-09-05T0{i + 1}:00:00Z")
        put_gfs(st, ("LAND", "surface"), init, steps[0], np.full(N, 1.0))
        put_gfs(st, ("HGT", "surface"), init, steps[0], np.full(N, 12.0))
    return st


# ------------------------------------------------------------------ GRIB decoding
def test_grid_index_matches_eccodes_nearest(tmp_path):
    vals = np.arange(N, dtype=float)
    p = tmp_path / "m.grib2"
    p.write_bytes(grib(("TMP", "2 m above ground"), pd.Timestamp("2026-09-05T00:00Z"), 18, vals, bits=24))
    pts = [(10.0, 76.25), (27.5, 88.5), (15.25, 74.0), (-0.25, 359.75)]
    assert sw.verify_grid_index(p, pts) == 0
    _, v = sw.decode(p, ("shortName",))
    for lat, lon in pts:
        assert v[sw.grid_index(lat, lon)] == pytest.approx(sw.grid_index(lat, lon), abs=0.5)


def test_gfs_variables_units_leads_overlap_and_provenance(tmp_path):
    st = gfs_store(tmp_path)
    g, msg, static, issues = sw.build_gfs(st, CELLS)
    assert issues == [] and msg.filter(like="check_").all().all()
    assert set(msg["grib_level"]) == {0, 2, 10, 100}
    assert set(msg.loc[msg.column == "ugrd100m_ms", "grib_shortName"]) == {"u"}
    assert len(g) == 2 * 2 * len(CELLS)                                       # 2 runs x 2 steps x cells, not collapsed
    assert not g.duplicated(["model", "init_utc", "valid_utc", "cell_id"]).any()
    assert g.groupby("valid_utc")["init_utc"].nunique().eq(2).all()           # both runs kept for shared hours
    assert ((g.valid_utc - g.init_utc) == pd.to_timedelta(g.step_h, unit="h")).all()
    assert g["t2m_c"].iloc[0] == pytest.approx(300.0 - 273.15, abs=1e-6) and g["tmp2m_k"].iloc[0] == pytest.approx(300.0)
    assert g["wind10m_speed_ms"].iloc[0] == pytest.approx(5.0)               # sqrt(3^2 + 4^2)
    assert g["u10m_ms"].iloc[0] == pytest.approx(U10)                         # components kept
    assert str(g["valid_ist"].iloc[0]) == "2026-09-05 23:30:00+05:30"          # 18Z = 23:30 IST
    # step availability = latest upload of its 7 messages; source fields recorded per message
    assert set(g["availability_ts_utc"].astype(str)) == {"2026-09-05 01:00:00+00:00", "2026-09-05 02:00:00+00:00"}
    assert msg["source_file_id"].notna().all() and msg["s3_object_key"].str.contains("pgrb2.0p25").all()
    assert set(static.columns) >= {"lsm", "orog_m"} and len(static) == 2 * len(CELLS)


def test_gfs_wrong_level_is_flagged(tmp_path):
    st = BronzeStore(tmp_path / "b")
    init = pd.Timestamp("2026-09-05T00:00Z")
    # bytes say 10 m but the manifest claims 100 m
    st.store(grib(("UGRD", "10 m above ground"), init, 18, np.full(N, 1.0)), Retrieval(
        logical_key="noaa_gfs_0p25/2026090500/f018/UGRD_100_m_above_ground", source_organization="NOAA",
        source_url="x", original_filename="x", ext="grib2", extra={
            "init_utc": init.isoformat(), "valid_utc": (init + pd.Timedelta(hours=18)).isoformat(), "step_h": 18,
            "variable": "UGRD", "level": "100 m above ground", "object_key": "k", "byte_start": 0, "byte_end": 1,
            "idx_line": "", "idx_source_file_id": ""}))
    _, _, _, issues = sw.build_gfs(st, CELLS)
    assert {"gfs_level_matches", "gfs_shortName_matches"} <= {i["check"] for i in issues}


# ------------------------------------------------------------------ ERA5
def era5_store(tmp_path, temp=None):
    st = BronzeStore(tmp_path / "b")
    times = [f"2026-09-05T{h:02d}:00" for h in range(24)]
    docs = []
    for lat, lon in CELLS:
        docs.append({"latitude": lat, "longitude": lon, "generationtime_ms": 0.1, "elevation": 5.0,
                     "hourly_units": {"time": "iso8601", **sw.ERA5_ORIG},
                     "hourly": {"time": times, "temperature_2m": temp or [27.0] * 24, "dew_point_2m": [23.0] * 24,
                                "relative_humidity_2m": [80] * 24, "wind_speed_10m": [18.0] * 24,
                                "wind_speed_100m": [36.0] * 24}})
    st.store(json.dumps(docs).encode(), Retrieval(
        logical_key="era5_open_meteo/kerala/x/chunk00", source_organization="Open-Meteo", source_url="x",
        original_filename="x", ext="json", extra={"lattice_points": CELLS, "data_sha256_excl_volatile": "d"}))
    return st


def test_era5_units_times_and_intermediary_flag(tmp_path):
    e, issues = sw.build_era5(era5_store(tmp_path))
    assert issues == [] and len(e) == 48 and not e.duplicated(["valid_utc", "cell_id"]).any()
    assert e["wind10m_speed_ms"].iloc[0] == pytest.approx(5.0) and e["wind_speed_10m_orig"].iloc[0] == 18.0  # km/h kept
    assert str(e["valid_utc"].iloc[0]) == "2026-09-05 00:00:00+00:00"
    assert str(e["valid_ist"].iloc[0]) == "2026-09-05 05:30:00+05:30"
    assert (e["dataset_kind"] == "reanalysis_via_open_meteo_api").all()
    assert (e["role"] == "retrospective_observation_not_a_feature").all()


def test_era5_revision_classified_from_stored_bytes(tmp_path):
    """Early versions carry no recorded data hash: the check must recompute it from each stored object."""
    st = BronzeStore(tmp_path / "b")
    times = [f"2026-09-05T{h:02d}:00" for h in range(24)]

    def put(gen, temp, extra):
        docs = [{"latitude": lat, "longitude": lon, "generationtime_ms": gen, "hourly_units": {"time": "iso8601", **sw.ERA5_ORIG},
                 "hourly": {"time": times, "temperature_2m": [temp] * 24, "dew_point_2m": [23.0] * 24,
                            "relative_humidity_2m": [80] * 24, "wind_speed_10m": [18.0] * 24, "wind_speed_100m": [36.0] * 24}}
                for lat, lon in CELLS]
        st.store(json.dumps(docs).encode(), Retrieval(
            logical_key="era5_open_meteo/kerala/x/chunk00", source_organization="Open-Meteo", source_url="x",
            original_filename="x", ext="json", extra={"lattice_points": CELLS, **extra}))

    put(0.1, 27.0, {})                                   # v1: no recorded data hash
    put(0.2, 27.0, {})                                   # v2: only generationtime_ms differs
    _, issues = sw.build_era5(st)
    assert not [i for i in issues if i["check"] == "era5_data_revised_between_versions"]
    put(0.3, 28.0, {"data_sha256_excl_volatile": "x"})  # v3: real data change
    _, issues = sw.build_era5(st)
    assert [i for i in issues if i["check"] == "era5_data_revised_between_versions"]


def test_era5_missing_values_kept_null(tmp_path):
    e, _ = sw.build_era5(era5_store(tmp_path, temp=[None] + [27.0] * 23))
    assert e["t2m_c"].isna().sum() == len(CELLS)  # not filled


# ------------------------------------------------------------------ spatial
def fc(features):
    return json.dumps({"type": "FeatureCollection", "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:OGC:1.3:CRS84"}},
                       "features": features}).encode()


def feat(name, geom, sid, iso=""):
    return {"type": "Feature", "properties": {"shapeName": name, "shapeID": sid, "shapeISO": iso, "shapeType": "x"},
            "geometry": mapping(geom)}


META1 = {"boundaryID": "ADM1-X", "boundaryYearRepresented": "2011", "boundarySource": "s1", "boundaryLicense": "l1"}
META2 = {"boundaryID": "ADM2-X", "boundaryYearRepresented": "2021", "boundarySource": "s2", "boundaryLicense": "l2"}


def boundaries():
    # Two districts side by side in "Kerala"; ADM1 polygon slightly larger than their union.
    d1, d2 = box(76.0, 10.0, 76.3, 10.3), box(76.3, 10.0, 76.6, 10.3)
    bow = shapely.Polygon([(76.6, 10.0), (76.7, 10.1), (76.7, 10.0), (76.6, 10.1)])  # self-intersecting
    adm1 = fc([feat("Kerala", box(75.99, 10.0, 76.71, 10.3), "S1", "IN-KL")])
    adm2 = fc([feat("D1", d1, "A"), feat("D2", d2, "B"), feat("Bow", bow, "C")])
    return spatial.build_boundaries(adm1, adm2, ("Kerala",), META1, META2)


def test_cell_area_equal_area_matches_geodesic():
    fp = spatial.cell_footprint(10.0, 76.25)
    ea, geo = spatial.km2(spatial.to_equal_area(fp)), spatial.geodesic_km2(fp)
    assert ea == pytest.approx(geo, rel=1e-4)
    assert ea == pytest.approx(27.8 * 27.4, rel=0.02)  # ~0.25 deg x 0.25 deg near 10N, not 0.0625 "sq deg"


def test_boundaries_validity_union_and_comparison():
    b = boundaries()
    d = b["districts"]
    assert set(d.district_id) == {"A", "B", "C"}
    assert not d.set_index("district_id").loc["C", "was_valid"]            # repaired and flagged
    assert d.set_index("district_id").loc["A", "was_valid"]
    assert {"adm1_independent", "district_union"} == set(b["states"].method)
    c = b["comparison"].iloc[0]
    assert 0.8 < c.iou < 1 and c.adm1_only_km2 > 0 and c.n_districts == 3
    assert (d.boundary_id == "ADM2-X").all() and (d.crs == "urn:ogc:def:crs:OGC:1.3:CRS84").all()


def test_weights_normalised_and_no_centre_district_handled():
    b = boundaries()
    d = b["districts"][b["districts"].district_id.isin(["A", "B"])].reset_index(drop=True)
    small = pd.DataFrame([{**d.iloc[0].to_dict(), "district_id": "S", "district_name": "Small", "area_km2":
                           spatial.km2(spatial.to_equal_area(box(76.02, 10.02, 76.08, 10.08))),
                           "geometry_wkb": shapely.to_wkb(box(76.02, 10.02, 76.08, 10.08))}])
    d = pd.concat([d, small], ignore_index=True)
    lattice = [(la, lo) for la in (9.75, 10.0, 10.25, 10.5) for lo in (75.75, 76.0, 76.25, 76.5, 76.75)]
    w, cov = spatial.grid_weights(d, lattice, {spatial.cell_id(*p): 1.0 for p in lattice}, b["india_near"])
    sums = w.groupby("district_id")[["w_area", "w_area_landmask"]].sum()
    assert np.allclose(sums.to_numpy(), 1.0)
    s = cov.set_index("district_id").loc["S"]
    assert s.no_cell_centre and s.low_spatial_support and s.n_cells >= 1 and s.coverage_fraction == pytest.approx(1)
    assert cov.coverage_fraction.min() == pytest.approx(1.0)


def test_coastal_cells_and_landmask_weights():
    b = boundaries()
    d = b["districts"][b["districts"].district_id == "A"].reset_index(drop=True)
    lattice = [(10.0, 76.0), (10.0, 76.25), (10.25, 76.0), (10.25, 76.25)]
    # Cells at lon 76.0 straddle the district's west edge (76.0): outside is "sea" (not Indian land).
    lsm = {"10.00_76.00": 0.0, "10.25_76.00": 0.0, "10.00_76.25": 1.0, "10.25_76.25": 1.0}
    w, cov = spatial.grid_weights(d, lattice, lsm, b["india_near"])
    w = w.set_index("cell_id")
    assert w.loc["10.00_76.00", "cell_class"] == "coastal_mixed" and w.loc["10.00_76.00", "partial_cell"]
    assert w.loc["10.00_76.00", "w_area"] > 0 and w.loc["10.00_76.00", "w_area_landmask"] == 0
    assert w["w_area_landmask"].sum() == pytest.approx(1.0)
    # all cells water -> explicit fallback to area weights, flagged
    w2, cov2 = spatial.grid_weights(d, lattice, dict.fromkeys(lsm, 0.0), b["india_near"])
    assert w2["landmask_fallback"].all() and np.allclose(w2["w_area_landmask"], w2["w_area"])
    assert cov2.landmask_fallback.all()


# ------------------------------------------------------------------ aggregation
def toy_grid():
    rows = []
    for h in range(2):
        for cid, t, u, v in (("c1", 20.0, 1.0, 0.0), ("c2", 30.0, -1.0, 0.0), ("c3", 25.0, 0.0, 2.0)):
            rows.append({"model": "GFS", "init_utc": pd.Timestamp("2026-09-05T00:00Z"), "step_h": 18 + h,
                         "valid_utc": pd.Timestamp("2026-09-05T18:00Z") + pd.Timedelta(hours=h),
                         "availability_ts_utc": pd.Timestamp("2026-09-05T04:00Z"), "cell_id": cid, "t2m_c": t, "d2m_c": t - 5,
                         "rh2m_pct": 80.0, "u10m_ms": u, "v10m_ms": v, "u100m_ms": u, "v100m_ms": v,
                         "wind10m_speed_ms": math.hypot(u, v), "wind100m_speed_ms": math.hypot(u, v)})
    return pd.DataFrame(rows)


def toy_weights():
    w = pd.DataFrame({"district_id": ["A", "A", "B"], "state": "S", "cell_id": ["c1", "c2", "c3"],
                      "lat": [0, 0, 0], "lon": [0, 1, 2], "intersection_km2": [30.0, 10.0, 60.0],
                      "gfs_lsm": [1.0, 1.0, 1.0], "partial_cell": False})
    w["w_area"] = w.intersection_km2 / w.groupby("district_id").intersection_km2.transform("sum")
    w["w_area_landmask"] = w["w_area"]
    return w


GK = ["model", "init_utc", "step_h", "valid_utc", "availability_ts_utc"]


def test_district_and_state_weighted_means_and_vector_wind():
    g, w = toy_grid(), toy_weights()
    d = sw.aggregate(g, w, "district_id", GK, vector=True)
    a = d[(d.district_id == "A") & (d.weighting == "area")].iloc[0]
    assert a.t2m_c == pytest.approx(0.75 * 20 + 0.25 * 30)
    assert a.wind10m_speed_mean_ms == pytest.approx(1.0)              # mean of speeds
    assert a.wind10m_vector_mean_speed_ms == pytest.approx(0.5)       # |0.75*(1,0) + 0.25*(-1,0)|
    s = sw.aggregate(g, spatial.state_weights(w), "state", GK, vector=True)
    st = s[s.weighting == "area"].iloc[0]
    # state = area-weighted district means (areas 40 and 60), not the plain mean of district means
    b = d[(d.district_id == "B") & (d.weighting == "area")].iloc[0]
    assert st.t2m_c == pytest.approx(0.4 * a.t2m_c + 0.6 * b.t2m_c)
    assert st.t2m_c != pytest.approx((a.t2m_c + b.t2m_c) / 2)
    assert len(d) == 2 * 2 * 2   # 2 hours x 2 districts x 2 weightings


def test_missing_cell_values_renormalised_and_reported():
    g, w = toy_grid(), toy_weights()
    g.loc[(g.cell_id == "c2") & (g.step_h == 18), "t2m_c"] = np.nan
    g.loc[g.cell_id == "c3", "t2m_c"] = np.nan
    d = sw.aggregate(g, w, "district_id", GK, vector=False).set_index(["district_id", "step_h", "weighting"])
    assert d.loc[("A", 18, "area"), "t2m_c"] == pytest.approx(20.0)
    assert d.loc[("A", 18, "area"), "weight_coverage"] == pytest.approx(0.75)
    assert pd.isna(d.loc[("B", 18, "area"), "t2m_c"])                  # nothing invented


def test_aggregation_deterministic():
    g, w = toy_grid(), toy_weights()
    pd.testing.assert_frame_equal(sw.aggregate(g, w, "district_id", GK, True), sw.aggregate(g, w, "district_id", GK, True))


# ------------------------------------------------------------------ lookup
def test_lookup_reports_cell_distance_runs_and_provenance(tmp_path):
    st = gfs_store(tmp_path)
    g, msg, static, _ = sw.build_gfs(st, CELLS)
    e, _ = sw.build_era5(era5_store(tmp_path / "e"))
    out = sw.lookup(9.9312, 76.2673, "2026-09-05T18:00:00Z", g, e, msg, static)
    c = out["selected_cell"]
    assert c["cell_id"] == "10.00_76.25" and 7 < c["distance_to_centre_km"] < 9
    assert [r["init_utc"] for r in out["gfs"]] == ["2026-09-04T18:00:00+00:00", "2026-09-05T00:00:00+00:00"]
    assert {r["lead_h"] for r in out["gfs"]} == {18, 24}
    assert len(out["gfs"][0]["provenance"]) == 7
    assert out["era5"]["standardised"]["wind10m_speed_ms"] == pytest.approx(5.0)
    assert out["query"]["valid_ist"] == "2026-09-05T23:30:00+05:30"


def test_nearest_cell():
    assert spatial.nearest_cell(9.9312, 76.2673) == (10.0, 76.25)
    assert spatial.nearest_cell(27.33, 88.61) == (27.25, 88.5)
