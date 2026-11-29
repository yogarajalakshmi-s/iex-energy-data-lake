"""Immutable, content-addressed Bronze store with an append-only manifest.

Layout
------
data/bronze/
  objects/<logical_key>/<sha256>.<ext>   original bytes, never modified
  manifest.jsonl                          one line per *retrieval event*
  failures.jsonl                          one line per failed retrieval attempt

Rules
-----
* A file is addressed by its SHA-256, so two different contents can never share a
  path, and an existing object is never rewritten.
* Every retrieval appends a manifest event, including repeated downloads of
  identical content (event = "unchanged"). Changed content under the same
  logical key becomes a new version (event = "revised"); older versions stay.
* Retrieval time is recorded separately from publication/availability time.
  Publication time is NULL unless the caller has verified evidence for it.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REQUIRED_FIELDS = (
    "retrieval_id",
    "source_file_id",
    "logical_key",
    "source_organization",
    "source_url",
    "original_filename",
    "local_path",
    "retrieval_ts_utc",
    "sha256",
    "size_bytes",
    "version",
    "event",
)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass
class Retrieval:
    """Everything known about one successful retrieval, besides the bytes."""

    logical_key: str
    source_organization: str
    source_url: str
    original_filename: str
    ext: str
    request: dict[str, Any] = field(default_factory=dict)
    http: dict[str, Any] = field(default_factory=dict)
    observation_start: str | None = None
    observation_end: str | None = None
    publication_ts_utc: str | None = None
    publication_ts_status: str = "unknown"  # unknown | verified | assumed
    availability_ts_utc: str | None = None
    availability_ts_source: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    retrieval_ts_utc: str | None = None  # defaults to now


class BronzeStore:
    def __init__(self, root: str | Path):
        self.root = Path(root)
        self.objects = self.root / "objects"
        self.manifest_path = self.root / "manifest.jsonl"
        self.failures_path = self.root / "failures.jsonl"
        self._lock = threading.Lock()
        self.objects.mkdir(parents=True, exist_ok=True)
        self._hashes: dict[str, list[str]] = {}  # logical_key -> distinct hashes in order
        for ev in self.read_manifest():
            seen = self._hashes.setdefault(ev["logical_key"], [])
            if ev["sha256"] not in seen:
                seen.append(ev["sha256"])

    # ------------------------------------------------------------------ reads
    def read_manifest(self) -> list[dict[str, Any]]:
        if not self.manifest_path.exists():
            return []
        with self.manifest_path.open(encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def has(self, logical_key: str) -> bool:
        """True if at least one successful retrieval exists (used for resume)."""
        return logical_key in self._hashes

    def versions(self, logical_key: str) -> list[str]:
        return list(self._hashes.get(logical_key, []))

    # ----------------------------------------------------------------- writes
    def object_path(self, logical_key: str, digest: str, ext: str) -> Path:
        safe = logical_key.strip("/")
        if ".." in Path(safe).parts:
            raise ValueError(f"unsafe logical key: {logical_key}")
        return self.objects / safe / f"{digest}.{ext.lstrip('.')}"

    def store(self, content: bytes, meta: Retrieval) -> dict[str, Any]:
        digest = sha256_bytes(content)
        path = self.object_path(meta.logical_key, digest, meta.ext)
        with self._lock:
            self._write_immutable(path, content, digest)
            seen = self._hashes.setdefault(meta.logical_key, [])
            if digest in seen:
                event = "unchanged"
            else:
                event = "new" if not seen else "revised"
                seen.append(digest)
            version = seen.index(digest) + 1
            record = {
                "retrieval_id": str(uuid.uuid4()),
                "source_file_id": f"{meta.logical_key}@{digest[:16]}",
                "logical_key": meta.logical_key,
                "version": version,
                "event": event,
                "source_organization": meta.source_organization,
                "source_url": meta.source_url,
                "request": meta.request,
                "original_filename": meta.original_filename,
                "local_path": path.relative_to(self.root).as_posix(),  # portable: relative, forward slashes
                "retrieval_ts_utc": meta.retrieval_ts_utc or utc_now(),
                "publication_ts_utc": meta.publication_ts_utc,
                "publication_ts_status": meta.publication_ts_status,
                "availability_ts_utc": meta.availability_ts_utc,
                "availability_ts_source": meta.availability_ts_source,
                "sha256": digest,
                "size_bytes": len(content),
                "observation_start": meta.observation_start,
                "observation_end": meta.observation_end,
                "http": meta.http,
                "extra": meta.extra,
            }
            self._append(self.manifest_path, record)
        return record

    def record_failure(self, logical_key: str, url: str, error: str, attempts: int) -> None:
        with self._lock:
            self._append(
                self.failures_path,
                {"ts_utc": utc_now(), "logical_key": logical_key, "url": url, "error": error, "attempts": attempts},
            )

    # -------------------------------------------------------------- internals
    @staticmethod
    def _write_immutable(path: Path, content: bytes, digest: str) -> None:
        if path.exists():
            # Content-addressed: an existing file must already hold these bytes.
            if sha256_bytes(path.read_bytes()) != digest:
                raise RuntimeError(f"immutable object corrupted or tampered: {path}")
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".tmp-{uuid.uuid4().hex}-{path.name}")
        with tmp.open("wb") as fh:
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)  # atomic: readers never see a partial object
        os.chmod(path, 0o444)

    @staticmethod
    def _append(path: Path, record: dict[str, Any]) -> None:
        line = json.dumps(record, sort_keys=True, ensure_ascii=False) + "\n"
        with path.open("a", encoding="utf-8") as fh:
            fh.write(line)
            fh.flush()
            os.fsync(fh.fileno())
