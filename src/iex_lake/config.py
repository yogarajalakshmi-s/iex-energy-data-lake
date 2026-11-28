"""Approved scope (M1). Changing these values changes what Bronze collects."""

from datetime import date, datetime, timedelta, timezone

IST = timezone(timedelta(hours=5, minutes=30))

# --- Part A: IEX DAM -------------------------------------------------------
IEX_API = "https://www.iexindia.com/api/v1/"
IEX_START = date(2026, 8, 27)
IEX_END = date(2026, 11, 24)  # inclusive, 90 delivery days
IEX_BID_AREAS = ("A1", "A2", "E1", "E2", "N1", "N2", "N3", "S1", "S2", "S3", "W1", "W2", "W3")

# --- Part B: weather -------------------------------------------------------
WEATHER_START = date(2026, 9, 6)
WEATHER_END = date(2026, 9, 12)  # inclusive delivery dates (IST)
STATES = ("Kerala", "Sikkim", "Goa")


def forecast_cutoff_utc(delivery_date: date) -> datetime:
    """Provisional cutoff: 10:00 IST on the day before delivery (unverified timeline, see M1 doc)."""
    d1 = delivery_date - timedelta(days=1)
    return datetime(d1.year, d1.month, d1.day, 10, 0, tzinfo=IST).astimezone(timezone.utc)


def delivery_window_utc(delivery_date: date) -> tuple[datetime, datetime]:
    start = datetime(delivery_date.year, delivery_date.month, delivery_date.day, tzinfo=IST)
    return start.astimezone(timezone.utc), (start + timedelta(days=1)).astimezone(timezone.utc)


def weather_dates() -> list[date]:
    n = (WEATHER_END - WEATHER_START).days + 1
    return [WEATHER_START + timedelta(days=i) for i in range(n)]


# GFS 0.25 deg GRIB2 on AWS (NOAA Open Data Dissemination)
GFS_BUCKET = "https://noaa-gfs-bdp-pds.s3.amazonaws.com"
# (idx variable, idx level) -> short name. Wind is kept as u/v components.
GFS_FIELDS = (
    ("TMP", "2 m above ground"),
    ("DPT", "2 m above ground"),
    ("RH", "2 m above ground"),
    ("UGRD", "10 m above ground"),
    ("VGRD", "10 m above ground"),
    ("UGRD", "100 m above ground"),
    ("VGRD", "100 m above ground"),
)
# Static fields fetched once per run (from its first step) for land/sea and terrain context.
GFS_STATIC_FIELDS = (("LAND", "surface"), ("HGT", "surface"))

# ERA5 through the Open-Meteo archive API (intermediary, not original ERA5 files)
OPEN_METEO_ARCHIVE = "https://archive-api.open-meteo.com/v1/archive"
ERA5_VARIABLES = ("temperature_2m", "dew_point_2m", "relative_humidity_2m", "wind_speed_10m", "wind_speed_100m")
ERA5_GRID_DEG = 0.25
OPEN_METEO_MAX_LOCATIONS_PER_REQUEST = 100

# geoBoundaries (gbOpen) metadata endpoints; download URLs come from the metadata.
GEOBOUNDARIES_META = {
    "ADM1": "https://www.geoboundaries.org/api/current/gbOpen/IND/ADM1/",
    "ADM2": "https://www.geoboundaries.org/api/current/gbOpen/IND/ADM2/",
}
