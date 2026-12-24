"""HTTP with the manners enterprise APIs expect: timeouts, bounded retries, Retry-After, clear errors."""
from __future__ import annotations

import random
import time
from collections.abc import Callable
from email.utils import parsedate_to_datetime

import httpx

RETRY = {408, 429, 500, 502, 503, 504}
MAX_WAIT = 30.0


class IntegrationError(RuntimeError):
    pass


class WrongHost(IntegrationError):
    """The server sent us a next-page link that points at a different host."""


def _wait(attempt: int, response: httpx.Response | None) -> float:
    header = response.headers.get("retry-after") if response is not None else None
    if header:
        try:
            return min(float(header), MAX_WAIT) if header.replace(".", "", 1).isdigit() else \
                min(max(parsedate_to_datetime(header).timestamp() - time.time(), 0), MAX_WAIT)
        except (TypeError, ValueError):
            pass
    return min(0.5 * 2 ** attempt, MAX_WAIT) * random.uniform(0.5, 1.0)      # jitter: clients must not retry in step


class Api:
    """`send` retries reads. A write is repeated only when the server clearly refused to take it (429, 503)."""

    def __init__(self, name: str, base_url: str, client: httpx.Client | None = None, attempts: int = 5,
                 sleep: Callable[[float], None] = time.sleep, auth: Callable[[bool], dict] | None = None):
        self.name, self.attempts, self.sleep, self.auth = name, attempts, sleep, auth
        self.base = base_url.rstrip("/")
        self.client = client or httpx.Client(timeout=httpx.Timeout(20, connect=5))

    def send(self, method: str, path: str, *, headers: dict | None = None, **kw) -> httpx.Response:
        safe = method == "GET"
        url = path if path.startswith(("http://", "https://")) else self.base + path
        if not (url == self.base or url.startswith(self.base + "/")):
            raise WrongHost(f"{self.name}: refusing to send credentials to {httpx.URL(url).host}")
        renewed, attempt, last = False, 0, "no attempt made"
        while attempt < self.attempts:
            r = None
            try:
                r = self.client.request(method, url, headers={**(self.auth(False) if self.auth else {}), **(headers or {})}, **kw)
            except httpx.TransportError as e:
                last = type(e).__name__
                if not safe:
                    raise IntegrationError(f"{self.name}: {last}, not retried because the call may have gone through") from e
            else:
                if r.status_code == 401 and self.auth and not renewed:
                    self.auth(True)                       # token expired mid-run: get a new one, once
                    renewed = True
                    continue
                if r.is_success:
                    return r
                last = f"HTTP {r.status_code}"
                if r.status_code not in RETRY or (not safe and r.status_code not in (429, 503)):
                    raise IntegrationError(f"{self.name}: {last} on {method} {httpx.URL(url).path}: {r.text[:200]}")
            attempt += 1
            if attempt < self.attempts:
                self.sleep(_wait(attempt, r))
        raise IntegrationError(f"{self.name}: gave up after {self.attempts} attempts, last problem {last}")

