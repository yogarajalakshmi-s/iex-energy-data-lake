"""geoBoundaries gbOpen India ADM1 (states) and ADM2 (districts): metadata JSON + GeoJSON."""

from __future__ import annotations

import json

from .. import config
from ..bronze import BronzeStore, Retrieval
from ..http import FetchError, fetch

ORG = "geoBoundaries (William & Mary geoLab), gbOpen"
META_FIELDS = ("boundaryID", "boundaryYearRepresented", "boundarySource", "boundaryLicense",
               "licenseDetail", "licenseSource", "sourceDataUpdateDate", "buildDate", "admUnitCount", "boundaryCanonical")


def ingest(store: BronzeStore, refresh: bool = False) -> list[dict]:
    results = []
    for level, meta_url in config.GEOBOUNDARIES_META.items():
        meta_key = f"geoboundaries/IND/{level}/metadata"
        try:
            m = fetch(meta_url)
            meta = json.loads(m.body)
            gj_url = meta["gjDownloadURL"]
        except (FetchError, ValueError, KeyError) as exc:
            store.record_failure(meta_key, meta_url, str(exc), getattr(exc, "attempts", 1))
            results.append({"key": meta_key, "status": "failed", "error": str(exc)})
            continue
        summary = {k: meta.get(k) for k in META_FIELDS}
        # The "current" metadata can change over time, so it is re-fetched on every run (unchanged/revised event).
        rec = store.store(m.body, Retrieval(
            logical_key=meta_key, source_organization=ORG, source_url=meta_url,
            original_filename=f"geoBoundaries-IND-{level}-metadata.json", ext="json",
            http={"status": m.status, "date": m.headers.get("date")}, extra=summary))
        results.append({"key": meta_key, "status": rec["event"]})

        # The GeoJSON URL embeds a snapshot commit hash, so it identifies an immutable version.
        snapshot = gj_url.split("/snapshots/")[1].split("/")[0] if "/snapshots/" in gj_url else "unknown"
        gj_key = f"geoboundaries/IND/{level}/{meta.get('boundaryID')}_{snapshot[:12]}"
        if not refresh and store.has(gj_key):
            results.append({"key": gj_key, "status": "skipped"})
            continue
        try:
            g = fetch(gj_url, timeout_s=300)
            json.loads(g.body)  # must parse
        except (FetchError, ValueError) as exc:
            store.record_failure(gj_key, gj_url, str(exc), getattr(exc, "attempts", 1))
            results.append({"key": gj_key, "status": "failed", "error": str(exc)})
            continue
        rec = store.store(g.body, Retrieval(
            logical_key=gj_key, source_organization=ORG, source_url=gj_url,
            original_filename=gj_url.rsplit("/", 1)[1], ext="geojson",
            http={"status": g.status, "last_modified": g.headers.get("last-modified"), "etag": g.headers.get("etag")},
            extra={**summary, "level": level, "snapshot": snapshot, "metadata_source_file_id": rec["source_file_id"],
                   "crs_declared": "see GeoJSON 'crs' member (OGC CRS84 observed in M1)",
                   "caveat": "historical boundary vintage; not a statement of current administrative divisions"}))
        results.append({"key": gj_key, "status": rec["event"], "bytes": rec["size_bytes"]})
    return results


def state_bounds(geojson_bytes: bytes, names: tuple[str, ...]) -> dict[str, tuple[float, float, float, float]]:
    """(min_lon, min_lat, max_lon, max_lat) per state from ADM1 GeoJSON, stdlib only."""
    doc = json.loads(geojson_bytes)
    out = {}
    for f in doc["features"]:
        name = f["properties"].get("shapeName")
        if name not in names:
            continue
        xs, ys = [], []

        def walk(c):
            if isinstance(c[0], (int, float)):
                xs.append(c[0]); ys.append(c[1])
            else:
                for cc in c:
                    walk(cc)
        walk(f["geometry"]["coordinates"])
        out[name] = (min(xs), min(ys), max(xs), max(ys))
    missing = set(names) - set(out)
    if missing:
        raise ValueError(f"states not found in ADM1: {sorted(missing)}")
    return out
