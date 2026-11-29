"""Copy small, redistributable outputs into artifacts/ for reviewers who do not download Bronze.

    PYTHONPATH=src uv run python scripts/export_artifacts.py      # after `silver iex`, `silver weather`, `gold`

Included: table schemas, aggregate quality reports (counts, checks, summary statistics) and GFS run-selection
metadata (NOAA GFS identifiers and AWS upload times only).
Excluded: any row-level IEX values or IEX-derived tables, ERA5 values, boundary geometries and boundary-derived
weights. Their redistribution terms are unresolved or restrictive (see README, "Data sources and licensing").
"""

import json
from pathlib import Path

import pandas as pd

SI, SW, GD, OUT = Path("data/silver/iex"), Path("data/silver/weather"), Path("data/gold"), Path("artifacts")
MARKERS = ("/Users/", "/home/", "/private/", "C:\\")


def write(name: str, obj) -> None:
    text = json.dumps(obj, indent=1, default=str) + "\n"
    assert not any(m in text for m in MARKERS), f"machine-specific path in {name}"
    (OUT / name).write_text(text)


def main() -> None:
    (OUT / "schemas").mkdir(parents=True, exist_ok=True)
    (OUT / "quality").mkdir(parents=True, exist_ok=True)
    iex = json.loads((SI / "dq_report.json").read_text())
    wx = json.loads((SW / "weather_dq_report.json").read_text())
    gd = json.loads((GD / "gold_dq_report.json").read_text())

    write("schemas/silver_iex.json", iex["schemas"])
    write("schemas/silver_weather.json", wx["schemas"])
    write("schemas/gold.json", {"dam_interval_gold": gd["schema"]})

    write("quality/silver_iex_quality.json", {k: iex[k] for k in ("row_counts", "expected_intervals", "checks", "dq_issue_counts")})
    write("quality/silver_weather_quality.json", {k: v for k, v in wx.items() if k != "schemas"})
    write("quality/gold_quality.json", {k: v for k, v in gd.items() if k != "schema"})

    sel = pd.read_parquet(GD / "gfs_run_selection.parquet")
    sel.to_csv(OUT / "gfs_run_selection.csv", index=False)
    print(sorted(p.relative_to(OUT).as_posix() for p in OUT.rglob("*") if p.is_file()))


if __name__ == "__main__":
    main()
