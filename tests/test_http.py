import io
import urllib.error

import pytest

from iex_lake.http import FetchError, fetch


class FakeResp(io.BytesIO):
    def __init__(self, body, status=200, headers=None):
        super().__init__(body)
        self.status = status
        self.headers = headers or {"Content-Length": str(len(body))}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener_from(outcomes):
    calls = []

    def opener(req, timeout):
        calls.append(req)
        o = outcomes[len(calls) - 1]
        if isinstance(o, Exception):
            raise o
        return o
    return opener, calls


def http_error(code):
    return urllib.error.HTTPError("u", code, "x", {}, None)


def test_retries_transient_then_succeeds():
    opener, calls = opener_from([http_error(503), urllib.error.URLError("reset"), FakeResp(b"ok")])
    r = fetch("https://x", opener=opener, sleep=lambda s: None)
    assert r.body == b"ok" and len(calls) == 3


def test_non_retryable_status_fails_immediately():
    opener, calls = opener_from([http_error(404)])
    with pytest.raises(FetchError):
        fetch("https://x", opener=opener, sleep=lambda s: None)
    assert len(calls) == 1


def test_truncated_body_is_retried():
    short = FakeResp(b"abc", headers={"Content-Length": "10"})
    opener, calls = opener_from([short, FakeResp(b"0123456789")])
    assert fetch("https://x", opener=opener, sleep=lambda s: None).body == b"0123456789"


def test_gives_up_after_bounded_attempts():
    opener, calls = opener_from([http_error(429)] * 3)
    with pytest.raises(FetchError) as e:
        fetch("https://x", retries=2, opener=opener, sleep=lambda s: None)
    assert e.value.attempts == 3 and len(calls) == 3
