import json
import os

import pytest

from iex_lake.bronze import REQUIRED_FIELDS, BronzeStore, Retrieval, sha256_bytes


def meta(key="src/doc", **kw):
    return Retrieval(logical_key=key, source_organization="Org", source_url="https://example.test/x",
                     original_filename="x.json", ext="json", **kw)


def test_new_object_written_with_hash_and_manifest(tmp_path):
    s = BronzeStore(tmp_path)
    rec = s.store(b'{"a":1}', meta())
    assert rec["event"] == "new" and rec["version"] == 1
    assert rec["sha256"] == sha256_bytes(b'{"a":1}')
    assert (tmp_path / rec["local_path"]).read_bytes() == b'{"a":1}'
    assert all(rec[f] is not None for f in REQUIRED_FIELDS)


def test_identical_redownload_is_unchanged_event_not_new_file(tmp_path):
    s = BronzeStore(tmp_path)
    r1 = s.store(b"same", meta())
    r2 = s.store(b"same", meta())
    assert r2["event"] == "unchanged" and r2["version"] == 1 and r2["local_path"] == r1["local_path"]
    assert len(list((tmp_path / "objects").rglob("*.json"))) == 1
    assert len(s.read_manifest()) == 2  # both retrievals are recorded


def test_revision_preserves_previous_version(tmp_path):
    s = BronzeStore(tmp_path)
    r1 = s.store(b"v1", meta())
    r2 = s.store(b"v2", meta())
    assert r2["event"] == "revised" and r2["version"] == 2
    assert (tmp_path / r1["local_path"]).read_bytes() == b"v1"
    assert (tmp_path / r2["local_path"]).read_bytes() == b"v2"
    # going back to v1 content is recognised as the existing version 1
    assert s.store(b"v1", meta())["version"] == 1


def test_versions_survive_reopen(tmp_path):
    BronzeStore(tmp_path).store(b"v1", meta())
    s = BronzeStore(tmp_path)
    assert s.has("src/doc") and s.versions("src/doc") == [sha256_bytes(b"v1")]
    assert s.store(b"v2", meta())["version"] == 2


def test_tampered_object_is_detected(tmp_path):
    s = BronzeStore(tmp_path)
    rec = s.store(b"orig", meta())
    p = tmp_path / rec["local_path"]
    os.chmod(p, 0o644)
    p.write_bytes(b"tampered")
    with pytest.raises(RuntimeError):
        s.store(b"orig", meta())


def test_objects_are_read_only_and_no_temp_files_left(tmp_path):
    s = BronzeStore(tmp_path)
    rec = s.store(b"x", meta())
    assert not os.access(tmp_path / rec["local_path"], os.W_OK)
    assert not list(tmp_path.rglob(".tmp-*"))


def test_orphan_object_after_crash_is_recovered_on_retry(tmp_path):
    """Crash between object write and manifest append: retry re-registers without rewriting."""
    s = BronzeStore(tmp_path)
    digest = sha256_bytes(b"data")
    path = s.object_path("src/doc", digest, "json")
    path.parent.mkdir(parents=True)
    path.write_bytes(b"data")
    rec = BronzeStore(tmp_path).store(b"data", meta())
    assert rec["event"] == "new" and rec["local_path"].endswith(f"{digest}.json")


def test_retrieval_time_is_not_publication_time(tmp_path):
    rec = BronzeStore(tmp_path).store(b"x", meta())
    assert rec["retrieval_ts_utc"] and rec["publication_ts_utc"] is None
    assert rec["publication_ts_status"] == "unknown"


def test_unsafe_logical_key_rejected(tmp_path):
    with pytest.raises(ValueError):
        BronzeStore(tmp_path).store(b"x", meta(key="../escape"))


def test_failures_logged_separately(tmp_path):
    s = BronzeStore(tmp_path)
    s.record_failure("src/doc", "https://example.test", "HTTP 503", 5)
    assert not s.has("src/doc")
    assert json.loads(s.failures_path.read_text())["attempts"] == 5
