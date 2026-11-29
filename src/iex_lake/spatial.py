"""Boundaries, grid-cell footprints and area-weighted grid-to-district mappings.

Areas are computed in an Albers equal-area conic projection for India
(WGS84 ellipsoid, standard parallels 12N/28N, central meridian 80E), after densifying
the cell edges so that the projected cell outlines follow the parallels/meridians.
"""

from __future__ import annotations

import json

import numpy as np
import pandas as pd
import shapely
from pyproj import Geod, Transformer
from shapely.geometry import box, shape

EQUAL_AREA_CRS = "+proj=aea +lat_0=20 +lon_0=80 +lat_1=12 +lat_2=28 +datum=WGS84 +units=m +no_defs"
_TO_EA = Transformer.from_crs("OGC:CRS84", EQUAL_AREA_CRS, always_xy=True)
GEOD = Geod(ellps="WGS84")
GRID_RES = 0.25
STATE_ASSIGN_MIN_FRACTION = 0.5     # district belongs to the ADM1 state holding > 50% of its area
DISTRICT_LOW_CELLS = 4              # fewer contributing cells -> low_spatial_support
MIN_INTERSECTION_KM2 = 1e-6
COASTAL_STATES = ("Kerala", "Goa")  # only for labelling partial cells: coast vs international border


def to_equal_area(geom):
    return shapely.transform(geom, lambda c: np.column_stack(_TO_EA.transform(c[:, 0], c[:, 1])))


def km2(geom_ea) -> float:
    return geom_ea.area / 1e6


def cell_id(lat: float, lon: float) -> str:
    return f"{lat:.2f}_{lon:.2f}"


def cell_footprint(lat: float, lon: float, res: float = GRID_RES):
    """Lat-lon cell centred on the grid point (both GFS 0.25 and ERA5 0.25 points are cell centres)."""
    h = res / 2
    return shapely.segmentize(box(lon - h, lat - h, lon + h, lat + h), res / 25)


def geodesic_km2(geom_lonlat) -> float:
    return abs(GEOD.geometry_area_perimeter(geom_lonlat)[0]) / 1e6


# ------------------------------------------------------------------ boundaries
def load_features(geojson_bytes: bytes) -> tuple[dict, list[dict]]:
    doc = json.loads(geojson_bytes)
    return doc.get("crs", {}), doc["features"]


def validated(geom):
    """(geometry, was_valid, reason). Invalid geometries are repaired with make_valid and flagged."""
    if shapely.is_valid(geom):
        return geom, True, "Valid Geometry"
    reason = shapely.is_valid_reason(geom)
    fixed = shapely.make_valid(geom)
    fixed = shapely.union_all([g for g in shapely.get_parts(fixed) if g.geom_type in ("Polygon", "MultiPolygon")])
    return fixed, False, reason


def build_boundaries(adm1_bytes: bytes, adm2_bytes: bytes, states: tuple[str, ...], adm1_meta: dict, adm2_meta: dict):
    """Districts of the selected states (assigned by area overlap), district-union states, ADM1 comparison."""
    crs1, f1 = load_features(adm1_bytes)
    crs2, f2 = load_features(adm2_bytes)
    adm1 = {f["properties"]["shapeName"]: f for f in f1 if f["properties"]["shapeName"] in states}
    if set(adm1) != set(states):
        raise ValueError(f"states missing from ADM1: {set(states) - set(adm1)}")

    state_rows, district_rows, candidates = [], [], []
    st_geom = {}
    for name, f in adm1.items():
        g, ok, why = validated(shape(f["geometry"]))
        st_geom[name] = (g, to_equal_area(g))
        state_rows.append({"state": name, "method": "adm1_independent", "boundary_id": adm1_meta.get("boundaryID"),
                           "shape_id": f["properties"]["shapeID"], "shape_iso": f["properties"].get("shapeISO"),
                           "was_valid": ok, "validity_reason": why, "geometry_wkb": shapely.to_wkb(g)})

    tree_geoms = [shape(f["geometry"]) for f in f2]
    # All Indian districts near the selected states: used to tell coast/international border from
    # an internal state border when a cell is only partly inside the selected districts.
    near = shapely.union_all([g.envelope for g, _ in st_geom.values()]).buffer(1.0).envelope
    india_near = shapely.union_all([validated(g)[0] for g in tree_geoms if g.envelope.intersects(near)])
    for f, g0 in zip(f2, tree_geoms):
        hits = [s for s, (g1, _) in st_geom.items() if g0.envelope.intersects(g1.envelope)]
        if not hits:
            continue
        g, ok, why = validated(g0)
        g_ea = to_equal_area(g)
        area = km2(g_ea)
        fr = {s: km2(g_ea.intersection(st_geom[s][1])) / area for s in hits}
        best = max(fr, key=fr.get)
        if fr[best] > 0.001:
            candidates.append({"district_id": f["properties"]["shapeID"], "district_name": f["properties"]["shapeName"],
                               "state": best, "fraction_in_adm1_state": fr[best]})
        if fr[best] <= STATE_ASSIGN_MIN_FRACTION:
            continue
        district_rows.append({
            "district_id": f["properties"]["shapeID"], "district_name": f["properties"]["shapeName"], "state": best,
            "boundary_id": adm2_meta.get("boundaryID"), "boundary_year_represented": adm2_meta.get("boundaryYearRepresented"),
            "boundary_source": adm2_meta.get("boundarySource"), "boundary_license": adm2_meta.get("boundaryLicense"),
            "crs": crs2.get("properties", {}).get("name"), "was_valid": ok, "validity_reason": why,
            "area_km2": area, "geodesic_area_km2": geodesic_km2(g), "fraction_in_adm1_state": fr[best],
            "geometry_wkb": shapely.to_wkb(g)})
    districts = pd.DataFrame(district_rows).sort_values(["state", "district_name"]).reset_index(drop=True)

    cmp_rows = []
    for name in states:
        parts = [shapely.from_wkb(w) for w in districts.loc[districts.state == name, "geometry_wkb"]]
        union = shapely.union_all(parts)
        u_ea, a_ea = to_equal_area(union), st_geom[name][1]
        overlap = sum(km2(to_equal_area(p)) for p in parts) - km2(u_ea)  # >0 if districts overlap each other
        state_rows.append({"state": name, "method": "district_union", "boundary_id": adm2_meta.get("boundaryID"),
                           "shape_id": None, "shape_iso": None, "was_valid": bool(shapely.is_valid(union)),
                           "validity_reason": shapely.is_valid_reason(union), "geometry_wkb": shapely.to_wkb(union)})
        inter = km2(u_ea.intersection(a_ea))
        cmp_rows.append({"state": name, "n_districts": len(parts), "district_union_km2": km2(u_ea),
                         "adm1_km2": km2(a_ea), "intersection_km2": inter,
                         "union_only_km2": km2(u_ea.difference(a_ea)), "adm1_only_km2": km2(a_ea.difference(u_ea)),
                         "iou": inter / km2(u_ea.union(a_ea)), "area_diff_pct": 100 * (km2(u_ea) - km2(a_ea)) / km2(a_ea),
                         "district_self_overlap_km2": overlap})
    states_df = pd.DataFrame(state_rows)
    for col, k1, k2 in (("boundary_year_represented", "boundaryYearRepresented", None),
                        ("boundary_source", "boundarySource", None), ("boundary_license", "boundaryLicense", None)):
        states_df[col] = [adm1_meta.get(k1) if m == "adm1_independent" else adm2_meta.get(k1) for m in states_df["method"]]
    states_df["crs"] = [crs1.get("properties", {}).get("name") if m == "adm1_independent"
                        else crs2.get("properties", {}).get("name") for m in states_df["method"]]
    states_df["area_km2"] = [km2(to_equal_area(shapely.from_wkb(w))) for w in states_df["geometry_wkb"]]
    cand = pd.DataFrame(candidates)
    borderline = cand[(cand.fraction_in_adm1_state < 0.999)].sort_values(["state", "district_name"]).reset_index(drop=True)
    return {"districts": districts, "states": states_df.sort_values(["state", "method"]).reset_index(drop=True),
            "comparison": pd.DataFrame(cmp_rows), "borderline": borderline, "india_near": india_near}


# ------------------------------------------------------------------ grid mapping
def grid_weights(districts: pd.DataFrame, lattice: list[tuple[float, float]], lsm: dict[str, float],
                 india_near) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Cell x district intersections with area and land-mask weights; plus per-district coverage.

    `india_near`: union of all Indian ADM2 polygons around the states (lon/lat). The part of a cell
    outside it is sea (Kerala, Goa) or another country (Sikkim).
    """
    d_geom = [shapely.from_wkb(w) for w in districts["geometry_wkb"]]
    d_ea = [to_equal_area(g) for g in d_geom]
    india = to_equal_area(india_near)
    tree = shapely.STRtree(d_geom)
    rows = []
    for lat, lon in lattice:
        fp = cell_footprint(lat, lon)
        fp_ea = to_equal_area(fp)
        cell_km2 = km2(fp_ea)
        centre = shapely.Point(lon, lat)
        in_india = km2(fp_ea.intersection(india)) / cell_km2
        for i in tree.query(fp, predicate="intersects"):
            inter = km2(fp_ea.intersection(d_ea[i]))
            if inter < MIN_INTERSECTION_KM2:
                continue
            d = districts.iloc[i]
            rows.append({"cell_id": cell_id(lat, lon), "lat": lat, "lon": lon, "district_id": d.district_id,
                         "district_name": d.district_name, "state": d.state, "cell_area_km2": cell_km2,
                         "intersection_km2": inter, "cell_fraction_in_district": inter / cell_km2,
                         "cell_fraction_in_india_districts": in_india,
                         "centre_in_district": bool(d_geom[i].covers(centre)), "gfs_lsm": lsm.get(cell_id(lat, lon))})
    w = pd.DataFrame(rows)
    w["partial_cell"] = w["cell_fraction_in_india_districts"] < 0.999
    w["cell_class"] = np.where(~w["partial_cell"], "interior",
                               np.where(w["state"].isin(COASTAL_STATES), "coastal_mixed", "border_mixed"))
    # Area weights: share of the district's area that falls in each cell (sums to 1 per district).
    w["w_area"] = w["intersection_km2"] / w.groupby("district_id")["intersection_km2"].transform("sum")
    # Land-mask weights: drop cells GFS classes as water (lsm = 0); fall back to area weights if none remain.
    land = w["intersection_km2"] * (w["gfs_lsm"].fillna(0) >= 0.5)
    land_sum = land.groupby(w["district_id"]).transform("sum")
    w["landmask_fallback"] = land_sum == 0
    w["w_area_landmask"] = np.where(w["landmask_fallback"], w["w_area"], land / land_sum.where(land_sum > 0, 1))

    cov = []
    for d in districts.itertuples():
        g = w[w.district_id == d.district_id]
        n_centres = int(g["centre_in_district"].sum())
        eff = 1 / (g["w_area"] ** 2).sum() if len(g) else 0.0
        cov.append({"district_id": d.district_id, "district_name": d.district_name, "state": d.state,
                    "district_area_km2": d.area_km2, "covered_km2": g["intersection_km2"].sum(),
                    "coverage_fraction": g["intersection_km2"].sum() / d.area_km2, "n_cells": len(g),
                    "n_cell_centres_inside": n_centres, "n_gfs_land_cells": int((g["gfs_lsm"] >= 0.5).sum()),
                    "n_partial_cells": int(g["partial_cell"].sum()), "effective_n_cells": eff,
                    "max_cell_weight": g["w_area"].max(), "landmask_fallback": bool(g["landmask_fallback"].any()),
                    "no_cell_centre": n_centres == 0,
                    "low_spatial_support": len(g) < DISTRICT_LOW_CELLS or n_centres == 0 or eff < 2})
    return w.sort_values(["state", "district_id", "cell_id"]).reset_index(drop=True), pd.DataFrame(cov)


def state_weights(w: pd.DataFrame) -> pd.DataFrame:
    """Cell weights for the district-union state: district intersections summed per cell, normalised per state."""
    s = w.groupby(["state", "cell_id", "lat", "lon"], as_index=False).agg(
        intersection_km2=("intersection_km2", "sum"), gfs_lsm=("gfs_lsm", "first"), partial_cell=("partial_cell", "any"))
    s["w_area"] = s["intersection_km2"] / s.groupby("state")["intersection_km2"].transform("sum")
    land = s["intersection_km2"] * (s["gfs_lsm"].fillna(0) >= 0.5)
    tot = land.groupby(s["state"]).transform("sum")
    s["landmask_fallback"] = tot == 0
    s["w_area_landmask"] = np.where(s["landmask_fallback"], s["w_area"], land / tot.where(tot > 0, 1))
    return s.sort_values(["state", "cell_id"]).reset_index(drop=True)


def haversine_km(lat1, lon1, lat2, lon2) -> float:
    _, _, dist = GEOD.inv(lon1, lat1, lon2, lat2)
    return dist / 1000


def nearest_cell(lat: float, lon: float, res: float = GRID_RES) -> tuple[float, float]:
    """Grid point whose cell contains (lat, lon) on a regular grid with points at multiples of res."""
    return round(round(lat / res) * res, 4), round(round(lon / res) * res, 4)
