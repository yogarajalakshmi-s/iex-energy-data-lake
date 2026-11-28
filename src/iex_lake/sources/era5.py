"""ERA5 hourly reanalysis through the Open-Meteo archive API.

This is an API intermediary, not original ERA5 GRIB/NetCDF. We request native-cell
values with `cell_selection=nearest` and `elevation=nan` (no statistical elevation
downscaling) at 0.25 deg lattice points, and keep the raw JSON responses.
ERA5 is retrospective: never a pre-auction feature.
"""

from __future__ import annotations

import json
import math
import time
from datetime import timedelta
from urllib.parse import urlencode

from .. import config
from ..bronze import BronzeStore, Retrieval
from ..http import FetchError, fetch

ORG = "Open-Meteo archive API (ERA5 by Copernicus C3S / ECMWF)"


def lattice(bounds: tuple[float, float, float, float], res: float = config.ERA5_GRID_DEG) -> list[tuple[float, float]]:
    """Lattice cell centres whose res x res cell intersects the bbox. Returns (lat, lon)."""
    min_lon, min_lat, max_lon, max_lat = bounds
    h = res / 2
    lons = range(math.ceil((min_lon - h) / res), math.floor((max_lon + h) / res) + 1)
    lats = range(math.ceil((min_lat - h) / res), math.floor((max_lat + h) / res) + 1)
    return [(round(j * res, 4), round(i * res, 4)) for j in lats for i in lons]


def request_params(points: list[tuple[float, float]]) -> dict[str, str]:
    start, _ = config.delivery_window_utc(config.WEATHER_START)
    _, end = config.delivery_window_utc(config.WEATHER_END)
    return {
        "latitude": ",".join(f"{p[0]:.2f}" for p in points),
        "longitude": ",".join(f"{p[1]:.2f}" for p in points),
        "start_date": f"{start:%Y-%m-%d}",
        "end_date": f"{(end - timedelta(seconds=1)):%Y-%m-%d}",
        "hourly": ",".join(config.ERA5_VARIABLES),
        "models": "era5",
        "cell_selection": "nearest",
        # one value per location (Open-Meteo rejects a single value for multiple coordinates)
        "elevation": ",".join("nan" for _ in points),
        "timezone": "GMT",
    }


VOLATILE_FIELDS = ("generationtime_ms",)  # changes on every response; not data


def data_sha256(body: bytes) -> str:
    """Hash of the response with volatile fields removed, to separate data revisions from metadata noise."""
    import hashlib
    doc = json.loads(body)
    docs = doc if isinstance(doc, list) else [doc]
    clean = [{k: v for k, v in d.items() if k not in VOLATILE_FIELDS} for d in docs]
    return hashlib.sha256(json.dumps(clean, sort_keys=True).encode()).hexdigest()


def check_coordinates(body: bytes, points: list[tuple[float, float]], tol: float = 1e-3) -> list[dict]:
    """Compare returned coordinates to requested lattice points; returns mismatches."""
    doc = json.loads(body)
    docs = doc if isinstance(doc, list) else [doc]
    if len(docs) != len(points):
        raise ValueError(f"expected {len(points)} locations, got {len(docs)}")
    bad = []
    for (lat, lon), d in zip(points, docs):
        if "error" in d or d.get("reason"):
            raise ValueError(f"Open-Meteo error: {d}")
        if abs(d["latitude"] - lat) > tol or abs(d["longitude"] - lon) > tol:
            bad.append({"requested": [lat, lon], "returned": [d["latitude"], d["longitude"]]})
    return bad


def ingest(store: BronzeStore, bounds: dict[str, tuple], boundary_source_id: str, refresh: bool = False,
           pause_s: float = 2.0) -> list[dict]:
    results = []
    for state in config.STATES:
        pts = lattice(bounds[state])
        n = config.OPEN_METEO_MAX_LOCATIONS_PER_REQUEST
        for c in range(0, len(pts), n):
            chunk = pts[c:c + n]
            key = f"era5_open_meteo/{state.lower()}/{config.WEATHER_START:%Y%m%d}_{config.WEATHER_END:%Y%m%d}/chunk{c // n:02d}"
            if not refresh and store.has(key):
                results.append({"key": key, "status": "skipped"})
                continue
            params = request_params(chunk)
            url = f"{config.OPEN_METEO_ARCHIVE}?{urlencode(params)}"
            try:
                r = fetch(url, timeout_s=120)
                mismatches = check_coordinates(r.body, chunk)
            except (FetchError, ValueError) as exc:
                store.record_failure(key, url, str(exc), getattr(exc, "attempts", 1))
                results.append({"key": key, "status": "failed", "error": str(exc)})
                continue
            rec = store.store(r.body, Retrieval(
                logical_key=key, source_organization=ORG, source_url=config.OPEN_METEO_ARCHIVE,
                original_filename=f"era5_{state.lower()}_chunk{c // n:02d}.json", ext="json",
                request={"method": "GET", "params": params, "full_url": url},
                http={"status": r.status, "date": r.headers.get("date")},
                observation_start=params["start_date"], observation_end=params["end_date"],
                extra={"dataset": "ERA5 reanalysis (retrospective; not a pre-auction feature)", "model": "era5",
                       "resolution_deg": config.ERA5_GRID_DEG, "intermediary": "Open-Meteo",
                       "state": state, "n_locations": len(chunk), "lattice_points": chunk,
                       "coordinate_mismatches": mismatches, "data_sha256_excl_volatile": data_sha256(r.body),
                       "volatile_fields": list(VOLATILE_FIELDS), "bbox_source_file_id": boundary_source_id,
                       "licence": "Open-Meteo API data CC BY 4.0; ERA5 from Copernicus C3S (licence linked by Open-Meteo)"}))
            results.append({"key": key, "status": rec["event"], "locations": len(chunk), "mismatches": len(mismatches)})
            time.sleep(pause_s)  # stay well under 600 weighted calls/minute
    return results
