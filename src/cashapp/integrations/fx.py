"""ECB reference rates from the Frankfurter API. Public, free, no key. A live integration out of the box."""
from __future__ import annotations

import json
from datetime import date

import httpx

from .http import Api


def rates(start: date, end: date, base: str, quote: str, client: httpx.Client | None = None, **kw) -> list[tuple]:
    api = Api("Frankfurter", "https://api.frankfurter.dev", client, **kw)
    # Parsed as text so a rate never passes through a float.
    r = api.send("GET", f"/v1/{start}..{end}", params={"base": base, "symbols": quote})
    return [(d, base, quote, v[quote]) for d, v in sorted(json.loads(r.text, parse_float=str)["rates"].items())]
