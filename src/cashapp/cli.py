"""Command line: python -m cashapp <command>"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from . import db, evaluate, synth

SAMPLE = Path("data/sample")


def _simulator(data: Path):
    """SAP and Salesforce clients wired to the simulator inside this process, no network needed."""
    import warnings

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")                   # a notice for test authors, noise in a demo
        from fastapi.testclient import TestClient

    from .integrations.salesforce import Salesforce
    from .integrations.sap import Sap
    from .mock.app import SAP_PASSWORD, SAP_USER, SF_ID, SF_SECRET, create_app
    client = TestClient(create_app(data))
    quick = {"sleep": lambda s: None}
    return Sap("http://testserver", SAP_USER, SAP_PASSWORD, client, **quick), Salesforce("http://testserver", SF_ID, SF_SECRET, client, **quick)


def generate(a) -> None:
    synth.generate(a.data, seed=a.seed)
    print(f"sample data written to {a.data}")


def seed(a) -> None:
    """Build the demo: two months of history, worked by a simulated accountant, with the last days left open."""
    from . import sync
    from .integrations import sap_clearing
    # Built under a working name and renamed at the end, so a half-finished seed is never served.
    final, work = db.schema_name(), db.schema_name() + "_new"
    con = db.create(work)
    sap, sf = _simulator(a.data)
    with con.transaction():
        for t in ("erp_t001", "erp_t012k"):
            db.insert(con, t, *db.read_csv(a.data / "erp" / f"{t[4:]}.csv"))
        db.insert(con, "fx_rate", *db.read_csv(a.data / "fx" / "ecb.csv"))
    report = sync.run(con, sap, sf)
    print("synced from SAP and Salesforce:", {k: v["read"] for k, v in report.items() if k != "links"}, "account links:", report["links"])
    r = evaluate.replay(a.data, con=con, reviewer=a.accountant, leave_open=a.open_days, load=False)
    print(f"{r['total']['n']} payments, {r['total']['auto']} matched automatically, {len(r['wrong'])} wrong")
    pushed = sap_clearing.push(con, sap)
    again = sap_clearing.push(con, sap)
    print("pushed to SAP:", pushed, "second pass:", again)
    for row in con.execute("SELECT company, currency, received, applied, not_customer, waiting, unexplained FROM v_control_total ORDER BY 1, 2"):
        print("control", row)
    with con.transaction():
        con.execute(f"DROP SCHEMA IF EXISTS {final} CASCADE")
        con.execute(f"ALTER SCHEMA {work} RENAME TO {final}")
    con.close()


def run_sync(a) -> None:
    from . import settings, sync
    print(json.dumps(sync.run(db.connect(), settings.sap(), settings.salesforce()), indent=1))


def push(a) -> None:
    from . import settings
    from .integrations import sap_clearing
    print(sap_clearing.push(db.connect(), settings.sap()))


def fx(a) -> None:
    """Refresh ECB rates for all statement days from the live Frankfurter API."""
    from .integrations.fx import rates
    con = db.connect()
    span = con.execute("SELECT MIN(booking_date) AS a, MAX(booking_date) AS b FROM bank_statement").fetchone()
    rows = rates(span["a"], span["b"], "USD", "EUR")
    con.cursor().executemany("INSERT INTO fx_rate VALUES (%s,%s,%s,%s) ON CONFLICT (day, base, quote) DO UPDATE SET rate = excluded.rate", rows)
    print(f"{len(rows)} live ECB rates loaded, latest {rows[-1]}")


def evaluate_cmd(a) -> None:
    evaluate.report(range(a.first_seed, a.first_seed + a.seeds), Path(a.out))


def _prepare(a) -> None:
    """Fill a brand-new database while the server is already up. The lock stops two instances from doing it twice."""
    con = db.connect()
    try:
        con.execute("SELECT pg_advisory_lock(hashtext('cashapp.seed'))")
        if con.execute("SELECT to_regclass(%s) AS t", (db.schema_name() + ".line_decision",)).fetchone()["t"] is None:
            print("empty database, preparing the demo", flush=True)
            seed(a)
            print("demo ready", flush=True)
    finally:
        con.close()


def serve(a) -> None:
    """Start the API and the Fiori app."""
    import threading

    import uvicorn
    if a.seed_if_empty:
        a.open_days, a.accountant = 3, "Dana Weiss"
        threading.Thread(target=_prepare, args=(a,), daemon=True).start()
    uvicorn.run("cashapp.api:app", host=a.host, port=a.port)


def main() -> None:
    p = argparse.ArgumentParser(prog="cashapp", description=__doc__)
    sub = p.add_subparsers(required=True)

    def cmd(name, fn, **kw):
        s = sub.add_parser(name, help=(fn.__doc__ or "").split("\n")[0] or None, **kw)
        s.set_defaults(fn=fn)
        s.add_argument("--data", type=Path, default=SAMPLE)
        return s

    cmd("generate", generate).add_argument("--seed", type=int, default=7)
    s = cmd("seed", seed)
    s.add_argument("--open-days", type=int, default=3)
    s.add_argument("--accountant", default="Dana Weiss")
    cmd("sync", run_sync)
    cmd("push", push)
    cmd("fx", fx)
    s = cmd("evaluate", evaluate_cmd)
    s.add_argument("--first-seed", type=int, default=201)
    s.add_argument("--seeds", type=int, default=10)
    s.add_argument("--out", default="docs/results.json")
    s = cmd("serve", serve)
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    s.add_argument("--seed-if-empty", action="store_true", help="fill a brand-new database with the demo first")
    a = p.parse_args()
    a.fn(a)
