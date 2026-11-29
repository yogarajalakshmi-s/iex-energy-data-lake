import json

from iex_lake import manifest
from iex_lake.bronze import BronzeStore, Retrieval


def meta(key, **extra):
    return Retrieval(logical_key=key, source_organization="Org", source_url="https://x.test", original_filename="x",
                     ext="json", extra=extra)


def test_local_paths_are_relative_posix(tmp_path):
    st = BronzeStore(tmp_path / "b")
    rec = st.store(b"x", meta("a/b/c"))
    assert rec["local_path"].startswith("objects/a/b/c/") and "\\" not in rec["local_path"]
    assert manifest.check_portable(st.read_manifest()) == []


def test_absolute_paths_rejected():
    probs = manifest.check_portable([{"logical_key": "k", "local_path": "/Users/me/data/bronze/objects/k/x.json"}])
    assert probs and "non-portable" in probs[0]


def test_export_then_compare_roundtrip(tmp_path):
    st = BronzeStore(tmp_path / "b")
    st.store(b"one", meta("k1"))
    st.store(b'{"v": 1, "generationtime_ms": 1}', meta("era5", data_sha256_excl_volatile="D"))
    out = manifest.export(st, tmp_path / "manifests")
    assert out["events"] == 2
    assert (tmp_path / "manifests" / "bronze_manifest.jsonl").read_bytes() == st.manifest_path.read_bytes()

    # A fresh rebuild: k1 identical; ERA5 differs only in volatile metadata; nothing else.
    st2 = BronzeStore(tmp_path / "b2")
    st2.store(b"one", meta("k1"))
    st2.store(b'{"v": 1, "generationtime_ms": 2}', meta("era5", data_sha256_excl_volatile="D"))
    res = manifest.compare(st2, tmp_path / "manifests" / "bronze_manifest.jsonl")
    assert res == {"reference_objects": 2, "byte_identical": 1, "data_identical_only": 1,
                   "missing_or_different": 0, "examples": []}

    st3 = BronzeStore(tmp_path / "b3")
    st3.store(b"changed", meta("k1"))
    res = manifest.compare(st3, tmp_path / "manifests" / "bronze_manifest.jsonl")
    assert res["missing_or_different"] == 2 and res["byte_identical"] == 0
    json.dumps(res)
