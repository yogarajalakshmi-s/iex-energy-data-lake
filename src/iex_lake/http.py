"""Minimal HTTP client (stdlib only) with bounded retries and exponential backoff."""

from __future__ import annotations

import time
import urllib.error
import urllib.request
from dataclasses import dataclass

USER_AGENT = "iex-lake-bronze/0.1 (research take-home)"
RETRY_STATUS = {429, 500, 502, 503, 504}


@dataclass
class Response:
    url: str
    status: int
    headers: dict[str, str]
    body: bytes


class FetchError(RuntimeError):
    def __init__(self, message: str, attempts: int):
        super().__init__(message)
        self.attempts = attempts


def fetch(
    url: str,
    *,
    method: str = "GET",
    headers: dict[str, str] | None = None,
    retries: int = 4,
    backoff_s: float = 1.0,
    timeout_s: float = 60.0,
    opener=urllib.request.urlopen,
    sleep=time.sleep,
) -> Response:
    """Fetch a URL. Retries transient failures; raises FetchError after the last attempt."""
    hdrs = {"User-Agent": USER_AGENT, **(headers or {})}
    last_error = ""
    for attempt in range(1, retries + 2):
        try:
            req = urllib.request.Request(url, method=method, headers=hdrs)
            with opener(req, timeout=timeout_s) as resp:
                body = resp.read()
                status = getattr(resp, "status", 200)
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
            expected = resp_headers.get("content-length")
            if method == "GET" and expected is not None and int(expected) != len(body):
                raise IOError(f"truncated body: {len(body)} of {expected} bytes")
            return Response(url=url, status=status, headers=resp_headers, body=body)
        except urllib.error.HTTPError as exc:
            last_error = f"HTTP {exc.code}"
            if exc.code not in RETRY_STATUS:
                raise FetchError(f"{last_error} for {url}", attempt) from exc
        except (urllib.error.URLError, TimeoutError, IOError, ConnectionError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
        if attempt <= retries:
            sleep(backoff_s * 2 ** (attempt - 1))
    raise FetchError(f"gave up after {retries + 1} attempts: {last_error} for {url}", retries + 1)
