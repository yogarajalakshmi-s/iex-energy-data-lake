"""Portable, version-controlled copy of the Bronze manifest.

`data/` is git-ignored (raw data is reconstructed, not committed). The tracked copy in
`manifests/` records exactly which bytes Bronze held: every retrieval event with its
SHA-256, size, URL and request parameters, plus failures and the executed GFS plan.
Paths are relative to the Bronze root with forward slashes, so the files are valid on
any machine. `compare` checks a (re)built Bronze store against the tracked copy.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path, PurePosixPath

from .bronze import BronzeStore


def check_portable(records: list[dict]) -> list[str]:
    """Return problems that would make the manifest machine-specific."""
    problems = []
    for r in records:
        p = r.get("local_path", "")
        if "\\" in p or PurePosixPath(p).is_absolute() or ".." in PurePosixPath(p).parts or not p.startswith("objects/"):
            problems.append(f"non-portable local_path: {p!r}")
        text = json.dumps(r)
        for marker in ("/Users/", "/home/", "/private/", "C:\\\\"):
            if marker in text:
                problems.append(f"absolute path marker {marker!r} in {r.get('logical_key')}")
    return problems


def export(store: BronzeStore, out_dir: Path, plan_path: Path | None = None) -> dict:
    recs = store.read_manifest()
    problems = check_portable(recs)
    if problems:
        raise ValueError("manifest is not portable:\n" + "\n".join(problems[:20]))
    out_dir.mkdir(parents=True, exist_ok=True)
    # Byte-for-byte copies (same append order) so the tracked file diffs cleanly when events are added.
    shutil.copyfile(store.manifest_path, out_dir / "bronze_manifest.jsonl")
    if store.failures_path.exists():
        shutil.copyfile(store.failures_path, out_dir / "bronze_failures.jsonl")
    if plan_path and plan_path.exists():
        shutil.copyfile(plan_path, out_dir / "gfs_plan.json")
    return {"events": len(recs), "objects": len({r["local_path"] for r in recs}), "out_dir": out_dir.as_posix()}


def compare(store: BronzeStore, reference: Path) -> dict:
    """Which reference objects does the local store hold byte-identically (or data-identically)?

    ERA5 responses differ in `generationtime_ms` on every fetch, so they also match on
    `extra.data_sha256_excl_volatile` when present.
    """
    with reference.open(encoding="utf-8") as fh:
        ref = [json.loads(line) for line in fh if line.strip()]
    local = store.read_manifest()
    local_hashes = {(r["logical_key"], r["sha256"]) for r in local}
    local_data = {(r["logical_key"], r["extra"].get("data_sha256_excl_volatile")) for r in local
                  if r.get("extra", {}).get("data_sha256_excl_volatile")}
    by_obj = {(r["logical_key"], r["sha256"]): r for r in ref}
    exact, data_only, missing = 0, 0, []
    for (key, sha), r in sorted(by_obj.items()):
        if (key, sha) in local_hashes and (store.root / r["local_path"]).exists():
            exact += 1
            continue
        dh = r.get("extra", {}).get("data_sha256_excl_volatile")
        if dh and (key, dh) in local_data:
            data_only += 1
        else:
            missing.append(f"{key}@{sha[:16]}")
    return {"reference_objects": exact + data_only + len(missing), "byte_identical": exact,
            "data_identical_only": data_only, "missing_or_different": len(missing), "examples": missing[:20]}
