"""REST API. The Fiori app, the SAP launchpad tiles and any other client use the same endpoints."""
from __future__ import annotations

import hmac
import os
from collections import Counter
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

import psycopg
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Query, Request
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from psycopg import Connection
from pydantic import BaseModel, Field

from . import camt, db, engine, ledger, settings, sync
from .integrations import ai, sap_clearing
from .integrations.http import IntegrationError
from .match import Row

WEBAPP = Path(__file__).resolve().parents[2] / "app" / "webapp"
WHY_SQL = """CASE d.rule WHEN 'BLOCKED' THEN d.reasons->>0 WHEN 'COMPETING' THEN d.reasons->>0 WHEN 'REVERSED' THEN 'Reversed' ELSE d.reasons->>0 END"""


def _keys() -> dict[str, str]:
    """API_KEYS='key:Full Name,key2:Other Name'. The name is what lands in the audit trail."""
    out = {}
    for part in filter(None, os.environ.get("API_KEYS", "").split(",")):
        key, _, name = part.partition(":")
        if len(key.strip()) >= 4 and name.strip():
            out[key.strip()] = name.strip()
    if len(os.environ.get("GUEST_KEY", "")) >= 4:         # one generated key for demo visitors
        out[os.environ["GUEST_KEY"].strip()] = os.environ.get("GUEST_NAME", "Guest reviewer")
    return out


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not _keys():
        raise SystemExit("No access key is set. See .env.example")
    yield


app = FastAPI(title="Space B Payment Matching", version="1.0", lifespan=lifespan,
              description="Matches incoming bank payments to open SAP invoices, learns from the accountant, and pushes clearings back to SAP.")
if os.environ.get("WITH_SIMULATOR") == "1":               # demo hosting: SAP and Salesforce live in the same process
    from .mock.app import from_env
    app.mount("/sim", from_env())


bearer = HTTPBearer(auto_error=False, description="The access key you were given")


def user(given: Annotated[HTTPAuthorizationCredentials | None, Depends(bearer)]) -> str:
    key_given = given.credentials.encode() if given else b""
    name = None
    for key, who in _keys().items():                      # look at every key, so timing says nothing
        if hmac.compare_digest(key.encode(), key_given):
            name = who
    if not name:
        raise HTTPException(401, "Access key missing or wrong", headers={"WWW-Authenticate": "Bearer"})
    return name


def con(_: Annotated[str, Depends(user)]):
    """Depends on `user`, so strangers never open a database connection."""
    c = db.connect()
    try:
        yield c
    finally:
        c.close()


Con = Annotated[Connection, Depends(con)]
User = Annotated[str, Depends(user)]
Month = Annotated[str | None, Query(pattern=r"^\d{4}-(0[1-9]|1[0-2])$")]


@app.exception_handler(ledger.LedgerError)
@app.exception_handler(db.LoadError)
@app.exception_handler(camt.StatementError)
@app.exception_handler(sync.SyncError)
def _conflict(_: Request, e: Exception):
    return JSONResponse({"detail": str(e)}, 409)


@app.exception_handler(IntegrationError)
def _upstream(_: Request, e: Exception):
    return JSONResponse({"detail": str(e)}, 502)


@app.exception_handler(psycopg.OperationalError)
def _db_down(_: Request, e: Exception):
    return JSONResponse({"detail": "Database is not reachable right now"}, 503)


@app.exception_handler(psycopg.errors.UndefinedTable)
def _not_ready(_: Request, e: Exception):
    return JSONResponse({"detail": "The demo data is still being prepared. Please try again in a few minutes"}, 503)


@app.middleware("http")
async def _headers(request: Request, call_next):
    r = await call_next(request)
    r.headers["X-Content-Type-Options"] = "nosniff"
    r.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api"):
        r.headers["Cache-Control"] = "no-store"
    return r


# ---------------------------------------------------------------- home page
@app.get("/healthz", tags=["service"])
def health():
    """Only says the server is up. It must not touch the database: Render asks every few seconds, which would keep Neon awake all day."""
    return {"ok": True}


@app.get("/api/summary", tags=["home"])
def summary(c: Con, _: User, month: Month = None):
    """Everything the accountant's home page shows."""
    rows = c.execute(f"""
        SELECT flag, d.matched_by, {WHY_SQL} AS why, v.currency, COUNT(*) AS n, SUM(v.amount)::bigint AS amount
        FROM v_bank_line_status v LEFT JOIN line_decision d USING (line_id)
        WHERE %(m)s::text IS NULL OR to_char(v.booking_date, 'YYYY-MM') = %(m)s GROUP BY 1, 2, 3, 4""", {"m": month}).fetchall()
    flags = {f: {"count": 0, "amounts": Counter()} for f in ("green", "red", "closed")}
    how, why = Counter(), Counter()
    for r in rows:
        flags[r["flag"]]["count"] += r["n"]
        flags[r["flag"]]["amounts"][r["currency"]] += r["amount"]
        if r["flag"] == "green":
            how[r["matched_by"]] += r["n"]
        elif r["flag"] == "red":
            why[_reason(r["why"])] += r["n"]
    sap = {r["status"]: r["n"] for r in c.execute("""SELECT o.status, COUNT(*) AS n FROM sap_outbox o JOIN bank_line l USING (line_id) JOIN bank_statement s USING (statement_id)
        WHERE %(m)s::text IS NULL OR to_char(s.booking_date, 'YYYY-MM') = %(m)s GROUP BY 1""", {"m": month})}
    months = c.execute("""SELECT to_char(booking_date, 'YYYY-MM') AS month, COUNT(*) AS payments, COUNT(*) FILTER (WHERE status = 'AUTO_MATCHED') AS automatic,
        COUNT(*) FILTER (WHERE flag = 'red') AS red FROM v_bank_line_status GROUP BY 1 ORDER BY 1""").fetchall()
    memory = c.execute("SELECT COUNT(*) AS n FROM payer_alias WHERE active").fetchone()["n"]
    return {"flags": flags, "green_by": how, "red_by": [{"reason": k, "count": n} for k, n in why.most_common()], "sap": sap, "months": months,
            "memory": memory, "ai": bool(os.environ.get("ANTHROPIC_API_KEY"))}


def _reason(text: str | None) -> str:
    """Group detailed reasons into the handful a person thinks in."""
    t = text or "Not processed yet"
    for start, short in (("Quotes an invoice of another", "Invoice belongs to another customer"), ("Took the cash", "Discount taken too late"), ("Paid in", "Foreign currency"),
                         ("Amount is at", "Large amount"), ("Payer is not proven", "Unknown payer"), ("More than one", "Several invoices fit"), ("Paid less", "Paid too little"),
                         ("Paid more", "Paid too much"), ("No open item", "No invoice explains it"), ("Nothing in", "No invoice explains it"), ("Reversed", "Reversed by a person"),
                         ("Another payment", "Two payments, one invoice"), ("Evidence", "Good suggestion, needs a click"), ("Part of the reference", "Unreadable reference")):
        if t.startswith(start):
            return short
    return "Possible duplicate payment" if "already paid" in t else "Odd reference" if t.startswith("Quotes") else t


@app.get("/api/tile/{flag}", tags=["home"])
def tile(flag: Literal["green", "red"], c: Con, _: User):
    """Dynamic tile for the SAP Fiori launchpad, in the JSON shape the launchpad expects."""
    n = {r["flag"]: r["n"] for r in c.execute("SELECT flag, COUNT(*) AS n FROM v_bank_line_status GROUP BY 1")}
    good = flag == "green"
    return {"d": {"icon": "sap-icon://accept" if good else "sap-icon://alert", "title": "Payments matched" if good else "Payments to check",
                  "number": str(n.get(flag, 0)), "numberUnit": "payments", "numberState": "Positive" if good else "Negative" if n.get("red") else "Neutral",
                  "info": f"{n.get('red', 0)} waiting for you" if good else "Open the list", "infoState": "Neutral" if good else "Negative"}}


# ----------------------------------------------------------------- payments
@app.get("/api/payments", tags=["payments"])
def payments(c: Con, _: User, flag: Literal["green", "red", "closed"] | None = None, month: Month = None,
             matched_by: Literal["ID", "ACCOUNT", "MEMORY", "PERSON"] | None = None, reason: str | None = None,
             sap: Literal["PENDING", "SENT", "BOOKED", "REJECTED", "HELD", "CANCELLED"] | None = None, q: Annotated[str | None, Query(max_length=80)] = None,
             limit: Annotated[int, Query(ge=1, le=2000)] = 200):
    rows = c.execute(f"""
        SELECT v.line_id, v.company, v.booking_date, v.amount, v.currency, v.payer_name, v.remittance, flag, v.status, v.invoices, d.matched_by, {WHY_SQL} AS why,
               p.body->'rows' AS suggestion, o.status AS sap_status, o.sap_document,
               (SELECT string_agg(DISTINCT k.name1, ', ') FROM application a JOIN erp_kna1 k USING (kunnr) WHERE a.line_id = v.line_id) AS customer
        FROM v_bank_line_status v LEFT JOIN line_decision d USING (line_id) LEFT JOIN proposal p ON p.line_id = v.line_id AND p.rank = 1
        LEFT JOIN LATERAL (SELECT status, sap_document FROM sap_outbox o WHERE o.line_id = v.line_id ORDER BY id DESC LIMIT 1) o ON TRUE
        WHERE (%(m)s::text IS NULL OR to_char(v.booking_date, 'YYYY-MM') = %(m)s) AND (%(f)s::text IS NULL OR flag = %(f)s)
          AND (%(by)s::text IS NULL OR d.matched_by = %(by)s) AND (%(sap)s::text IS NULL OR o.status = %(sap)s)
          AND (%(q)s::text IS NULL OR position(lower(%(q)s) in lower(concat_ws(' ', v.line_id, v.payer_name, v.remittance, array_to_string(v.invoices, ' '), v.amount::text))) > 0)
        ORDER BY v.booking_date DESC, v.amount DESC""", {"m": month, "f": flag, "by": matched_by, "sap": sap, "q": q or None}).fetchall()
    names = {r["kunnr"]: r["name1"] for r in c.execute("SELECT kunnr, name1 FROM erp_kna1")}
    out = []
    for r in rows:
        s = r.pop("suggestion")
        if r["flag"] == "red":
            r["reason"] = _reason(r["why"])
            if reason and r["reason"] != reason:
                continue
            r["customer"] = ", ".join(dict.fromkeys(names[x["customer"]] for x in s)) if s else None
        elif reason:
            continue
        out.append(r)
    return {"total": len(out), "payments": out[:limit]}


def _payment(c: Connection, line_id: str) -> dict:
    r = c.execute("""SELECT v.*, d.matched_by, d.reasons FROM v_bank_line_status v LEFT JOIN line_decision d USING (line_id) WHERE line_id = %s""", (line_id,)).fetchone()
    if not r:
        raise HTTPException(404, "No such payment")
    return r


def _explain(c: Connection, line_id: str) -> list[dict]:
    """Proposals with names and invoice details a person can read."""
    out = []
    for p in c.execute("SELECT rank, body FROM proposal WHERE line_id = %s ORDER BY rank", (line_id,)).fetchall():
        b = p["body"]
        ids = [r["item"] for r in b["rows"] if r["item"]]
        info = {i["item_id"]: i for i in c.execute("""
            SELECT i.item_id, i.invoice_no, i.kind, i.amount, i.open_amount, i.due_on, i.po_number,
                   (SELECT string_agg(COALESCE(crm_name, erp_name), ', ') FROM v_invoice_product x WHERE x.invoice_no = i.invoice_no) AS products
            FROM v_item i WHERE i.item_id = ANY(%s)""", (ids,))}
        for r in b["rows"]:
            r["customer_name"] = c.execute("SELECT name1 FROM erp_kna1 WHERE kunnr = %s", (r["customer"],)).fetchone()["name1"]
            r.update({k: v for k, v in (info.get(r["item"]) or {"invoice_no": "On account", "kind": "ON_ACCOUNT"}).items() if k != "item_id"})
        out.append({"rank": p["rank"], **b, "customer_names": ", ".join(dict.fromkeys(r["customer_name"] for r in b["rows"])), "invoices": [r["invoice_no"] for r in b["rows"]],
                    "customer_id": b["rows"][0]["customer"]})
    return out


@app.get("/api/payments/{line_id}", tags=["payments"])
def payment(line_id: str, c: Con, _: User):
    """One payment with everything behind its flag: evidence, postings, history and SAP status."""
    p = _payment(c, line_id)
    p["proposals"] = _explain(c, line_id) if p["flag"] == "red" else []
    p["postings"] = c.execute("""SELECT a.kunnr AS customer, k.name1 AS customer_name, COALESCE(b.xblnr, 'On account') AS invoice_no, a.cash, a.writeoff, a.writeoff_reason, a.posted_by, a.reverses IS NOT NULL AS reversal
        FROM application a JOIN erp_kna1 k USING (kunnr) LEFT JOIN erp_bsid b ON (a.bukrs, a.belnr, a.gjahr, a.buzei) = (b.bukrs, b.belnr, b.gjahr, b.buzei) WHERE line_id = %s ORDER BY a.id""", (line_id,)).fetchall()
    p["history"] = c.execute("SELECT at, actor, action, detail FROM audit_log WHERE line_id = %s ORDER BY seq", (line_id,)).fetchall()
    p["sap"] = c.execute("SELECT message_id, status, sap_document, last_error, attempts, payload->>'type' AS type FROM sap_outbox WHERE line_id = %s ORDER BY id", (line_id,)).fetchall()
    customer = p["proposals"][0]["customer_id"] if p["proposals"] else p["postings"][0]["customer"] if p["postings"] else None
    p["contact"] = c.execute("SELECT c.name, c.email FROM crm_contact c JOIN account_xref x USING (account_id) WHERE x.kunnr = %s ORDER BY c.id LIMIT 1", (customer,)).fetchone()
    return p


class PostingRow(BaseModel):
    """Either an invoice (item) or cash on a customer's account (customer)."""
    item: str | None = None
    customer: str | None = None
    cash: int = Field(description="Minor units, signed. Negative for credit memos")
    writeoff: int = Field(0, ge=0)
    reason: Literal["CASH_DISCOUNT", "BANK_FEE"] | None = None


class Confirm(BaseModel):
    rows: list[PostingRow] = Field(min_length=1, max_length=100)
    remember: bool = True


class Reason(BaseModel):
    reason: str = Field(min_length=3, max_length=300)


def _push_later(line_id: str) -> None:
    """After a decision, tell SAP. Failures stay in the outbox and are visible, they never undo the accountant's work."""
    if not os.environ.get("SAP_URL"):
        return
    c = db.connect()
    try:
        for _ in range(2):                                # the second pass settles a lost answer straight away
            sap_clearing.push(c, settings.sap(), only=line_id)
    finally:
        c.close()


@app.post("/api/payments/{line_id}/confirm", tags=["payments"])
def confirm(line_id: str, body: Confirm, c: Con, who: User, bg: BackgroundTasks):
    """The accountant decides. The client sends exactly what the person saw, never "proposal 1", because proposals can change under their hands."""
    _payment(c, line_id)
    rows = []
    for r in body.rows:
        owner = r.customer
        if r.item:                                        # who owns the invoice is the ledger's knowledge, not the client's
            i = c.execute("SELECT customer FROM v_item WHERE item_id = %s", (r.item,)).fetchone()
            if not i:
                raise HTTPException(422, f"Unknown invoice {r.item}")
            owner = i["customer"]
        elif not owner or not c.execute("SELECT 1 FROM erp_kna1 WHERE kunnr = %s", (owner,)).fetchone():
            raise HTTPException(422, "Cash on account needs a valid customer")
        rows.append(Row(owner, r.item, r.cash, r.writeoff, r.reason if r.writeoff else None))
    learned = ledger.confirm(c, line_id, rows, who, learn=body.remember)
    also = engine.recheck_payer(c, line_id) if learned else {}
    bg.add_task(_push_later, line_id)
    return {"flag": "green", "learned_payer_for": learned, "also_matched": also.get("AUTO_MATCHED", 0)}


@app.post("/api/payments/{line_id}/not-customer", tags=["payments"])
def not_customer(line_id: str, c: Con, who: User):
    ledger.not_customer(c, line_id, who)
    return {"flag": "closed"}


@app.post("/api/payments/{line_id}/reverse", tags=["payments"])
def reverse(line_id: str, body: Reason, c: Con, who: User):
    ledger.reverse(c, line_id, who, body.reason)
    return {"flag": "red"}


@app.post("/api/payments/{line_id}/suggest", tags=["payments"])
def suggest(line_id: str, c: Con, _: User):
    """Ask Claude for a second opinion and a draft question to the customer. Never posts anything."""
    p = _payment(c, line_id)
    if p["flag"] != "red":
        raise HTTPException(409, "This payment is already decided")
    return ai.suggest(p, _explain(c, line_id))


@app.get("/api/customers", tags=["payments"])
def customers(c: Con, _: User, q: Annotated[str, Query(min_length=2, max_length=60)]):
    return c.execute("SELECT customer, name, country FROM v_customer WHERE position(lower(%s) in lower(name || ' ' || customer)) > 0 ORDER BY name LIMIT 20", (q,)).fetchall()


@app.get("/api/customers/{customer}/open-items", tags=["payments"])
def open_items(customer: str, line_id: str, c: Con, _: User):
    """Invoices this payment could be posted to: same company code, same currency, still open."""
    p = _payment(c, line_id)
    return c.execute("""SELECT item_id, invoice_no, kind, open_amount, due_on, po_number FROM v_item
                        WHERE customer = %s AND company = %s AND currency = %s AND open_amount <> 0 ORDER BY due_on, invoice_no""", (customer, p["company"], p["currency"])).fetchall()


# ------------------------------------------------------------------- memory
@app.get("/api/memory", tags=["memory"])
def memory(c: Con, _: User):
    """What the system learned from the accountant, and how often it has been used since."""
    return c.execute("""SELECT m.iban, m.kunnr AS customer, k.name1 AS customer_name, l.payer_name, m.confirmed_by, m.confirmed_on, m.learned_from,
        (SELECT COUNT(DISTINCT a.line_id) FROM application a JOIN bank_line x USING (line_id) JOIN line_decision d USING (line_id)
         WHERE x.payer_iban = m.iban AND a.kunnr = m.kunnr AND d.status = 'AUTO_MATCHED') AS used
        FROM payer_alias m JOIN erp_kna1 k USING (kunnr) JOIN bank_line l ON l.line_id = m.learned_from WHERE m.active ORDER BY used DESC, confirmed_on DESC, m.iban""").fetchall()


class Forget(BaseModel):
    iban: str
    customer: str


@app.post("/api/memory/forget", tags=["memory"])
def forget(body: Forget, c: Con, who: User):
    with c.transaction():
        if not c.execute("UPDATE payer_alias SET active = FALSE WHERE iban = %s AND kunnr = %s AND active RETURNING 1", (body.iban, body.customer)).fetchone():
            raise HTTPException(404, "Nothing remembered for this account and customer")
        ledger.audit(c, who, "FORGET", None, {"iban": body.iban, "customer": body.customer})
    return {"ok": True}


# ------------------------------------------------------------- integrations
@app.post("/api/statements", tags=["integrations"], openapi_extra={"requestBody": {"required": True, "content": {"application/xml": {"schema": {"type": "string"}}}}})
async def statements(request: Request, c: Con, _: User):
    """Receive a camt.053 bank statement and match it straight away. Sending the same file twice changes nothing."""
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > 5_000_000:
            raise HTTPException(413, "Statement is larger than 5 MB")
    sid = db.load_statement(c, raw)
    return {"statement": sid, "duplicate": sid is None, "result": engine.run(c) if sid else {}}


@app.post("/api/sync", tags=["integrations"])
def run_sync(c: Con, who: User):
    """Pull customers, invoices, products and orders from SAP and Salesforce."""
    report = sync.run(c, settings.sap(), settings.salesforce())
    ledger.audit(c, who, "SYNC", None, report)
    return report


@app.post("/api/sap/push", tags=["integrations"])
def push(c: Con, _: User):
    """Send everything waiting to SAP and read results back. Also meant for a scheduler."""
    return sap_clearing.push(c, settings.sap())


@app.get("/api/control-totals", tags=["integrations"])
def control(c: Con, _: User):
    """Received = applied + not customer + waiting. `unexplained` must be 0."""
    return c.execute("SELECT * FROM v_control_total ORDER BY company, currency").fetchall()


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/app/index.html")


app.mount("/app", StaticFiles(directory=WEBAPP), name="app")
