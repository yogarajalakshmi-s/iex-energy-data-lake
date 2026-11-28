"""IEX DAM national and bid-area 15-minute responses (site's backing JSON API, undocumented)."""

from __future__ import annotations

import json
from urllib.parse import urlencode

from .. import config
from ..bronze import BronzeStore, Retrieval
from ..http import FetchError, fetch

ORG = "Indian Energy Exchange (IEX) - website backing API"


def requests() -> list[tuple[str, str, dict]]:
    """(logical_key, endpoint, params) for the approved window."""
    window = {"fromDate": f"{config.IEX_START:%d-%m-%Y}", "toDate": f"{config.IEX_END:%d-%m-%Y}"}
    tag = f"{config.IEX_START:%Y%m%d}_{config.IEX_END:%Y%m%d}"
    out = [
        (f"iex_dam/market_snapshot/ONE_FOURTH_HOUR/{tag}", "dam/market-snapshot", {"interval": "ONE_FOURTH_HOUR", **window}),
        # Daily totals (MWh) kept only to verify the MW-per-block unit interpretation.
        (f"iex_dam/market_snapshot/DAILY/{tag}", "dam/market-snapshot", {"interval": "DAILY", **window}),
    ]
    for area in config.IEX_BID_AREAS:
        out.append((f"iex_dam/area_price/{area}/{tag}", "dam/area-price",
                    {"interval": "ONE_FOURTH_HOUR", **window, "bidArea": area}))
    return out


def validate(body: bytes) -> None:
    doc = json.loads(body)
    if doc.get("statusCode") != 200 or not isinstance(doc.get("data"), list):
        raise ValueError(f"unexpected IEX response: statusCode={doc.get('statusCode')} message={doc.get('message')}")


def ingest(store: BronzeStore, refresh: bool = False) -> list[dict]:
    results = []
    for key, endpoint, params in requests():
        if not refresh and store.has(key):
            results.append({"key": key, "status": "skipped"})
            continue
        url = f"{config.IEX_API}{endpoint}?{urlencode(params)}"
        try:
            r = fetch(url, headers={"User-Agent": "Mozilla/5.0"})
            validate(r.body)
        except (FetchError, ValueError) as exc:
            store.record_failure(key, url, str(exc), getattr(exc, "attempts", 1))
            results.append({"key": key, "status": "failed", "error": str(exc)})
            continue
        rec = store.store(r.body, Retrieval(
            logical_key=key, source_organization=ORG, source_url=url,
            original_filename=f"{endpoint.replace('/', '_')}.json", ext="json",
            request={"method": "GET", "endpoint": endpoint, "params": params},
            http={"status": r.status, "date": r.headers.get("date"), "etag": r.headers.get("etag"),
                  "last_modified": r.headers.get("last-modified")},
            observation_start=config.IEX_START.isoformat(), observation_end=config.IEX_END.isoformat(),
            extra={"product": "DAM", "note": "values are the API state at retrieval time, not the original publication"}))
        results.append({"key": key, "status": rec["event"], "version": rec["version"], "bytes": rec["size_bytes"]})
    return results
