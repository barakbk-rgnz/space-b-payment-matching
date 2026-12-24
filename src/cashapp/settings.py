"""Where the outside systems live. Point these at real tenants and nothing else changes."""
from __future__ import annotations

import os

from .integrations.salesforce import Salesforce
from .integrations.sap import Sap


def _env(name: str) -> str:
    v = os.environ.get(name)
    if not v:
        raise SystemExit(f"{name} is not set. See .env.example")
    return v


def sap() -> Sap:
    return Sap(_env("SAP_URL"), _env("SAP_USER"), _env("SAP_PASSWORD"))


def salesforce() -> Salesforce:
    return Salesforce(_env("SALESFORCE_URL"), _env("SALESFORCE_CLIENT_ID"), _env("SALESFORCE_CLIENT_SECRET"))
