"""Simulated SAP (OData and SOAP) and Salesforce, serving the sample data.

They misbehave on purpose, because the real ones do: pages are short, tokens
expire, every few calls get a 429 or 503, and one clearing in ten is booked but
the answer is lost. If the connectors survive this, the happy path is easy.
"""
from __future__ import annotations

import base64
import csv
import itertools
import os
import re
import secrets
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from fastapi import FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from .. import camt

SAP_USER, SAP_PASSWORD, SF_ID, SF_SECRET = "SPACEB_API", "mock-only", "mock-client", "mock-secret"


def _csv(path: Path) -> list[dict]:
    with path.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def _money(v: str) -> str:
    return str(Decimal(v) / 100)


def _date(v: str) -> str:
    return f"/Date({int(datetime.fromisoformat(v).replace(tzinfo=timezone.utc).timestamp() * 1000)})/"


def create_app(data: Path, chaos: bool = True, sap_page: int = 200, sf_page: int = 250) -> FastAPI:
    app = FastAPI(title="Simulated SAP and Salesforce for Space B")
    erp = {p.stem: _csv(p) for p in (data / "erp").glob("*.csv")}
    crm = {p.stem: _csv(p) for p in (data / "crm").glob("*.csv")}
    calls, tokens, cursors = itertools.count(1), {}, {}
    app.state.booked, app.state.aif = {}, []
    ledger = {(r["bukrs"], r["belnr"], r["gjahr"], r["buzei"]): {"kunnr": r["kunnr"], "waers": r["waers"], "cleared": None,
              "amount": int(r["wrbtr"]) * (1 if r["shkzg"] == "S" else -1)} for r in erp["bsid"]}
    # SAP's own bank statement run has posted every receipt to the G/L clearing account.
    receipts, house = {}, {r["iban"]: r["bukrs"] for r in erp["t012k"]}
    for f in sorted((data / "bank").glob("*.xml")):
        st = camt.parse(f.read_bytes(), f.name)
        for l in st.lines:
            if l.direction == "CRDT":
                belnr = f"{2000000001 + len(receipts)}"
                receipts[belnr] = {"CompanyCode": house[st.iban], "AccountingDocument": belnr, "FiscalYear": str(st.day.year), "AccountingDocumentItem": "001", "GLAccount": "0011001080",
                                   "AssignmentReference": l.id, "ClearingAccountingDocument": "", "ccy": l.currency, "amount": l.amount}
    app.state.stats = {"throttled": 0, "expired": 0, "lost": 0}

    def trouble() -> None:
        n = next(calls)
        if chaos and n % 7 == 0:
            app.state.stats["throttled"] += 1
            raise HTTPException(429 if n % 2 else 503, "busy", headers={"Retry-After": "0"})

    # ------------------------------------------------------------ SAP OData V2
    entities = {
        "A_Customer": [{"Customer": r["kunnr"], "CustomerName": r["name1"], "VATRegistration": r["stceg"]} for r in erp["kna1"]],
        "A_BusinessPartnerAddress": [{"BusinessPartner": r["kunnr"], "CityName": r["ort01"], "Country": r["land1"]} for r in erp["kna1"]],
        "A_CustomerCompany": [{"Customer": r["kunnr"], "CompanyCode": r["bukrs"], "AlternativePayerAccount": r["knrzb"]} for r in erp["knb1"]],
        "A_BusinessPartnerBank": [{"BusinessPartner": r["kunnr"], "BankIdentification": "0001", "IBAN": r["iban"] if r["iban"][:2].isalpha() else "",
                                   "BankAccount": r["iban"][-18:], "BankAccountHolderName": r["koinh"]} for r in erp["knbk"]],
        "A_ProductDescription": [{"Product": r["matnr"], "Language": "EN", "ProductDescription": r["maktx"]} for r in erp["mara"]],
        "A_BillingDocument": [{"BillingDocument": r["vbeln"].zfill(10), "CompanyCode": r["bukrs"], "BillingDocumentDate": _date(r["fkdat"]), "PayerParty": r["kunrg"],
                               "TransactionCurrency": r["waerk"], "TotalNetAmount": _money(r["netwr"]), "TaxAmount": _money(r["mwsbk"]), "AssignmentReference": r["zuonr"]} for r in erp["vbrk"]],
        "A_BillingDocumentItem": [{"BillingDocument": r["vbeln"].zfill(10), "BillingDocumentItem": r["posnr"].zfill(6), "Material": r["matnr"], "BillingQuantity": r["fkimg"] + ".000", "NetAmount": _money(r["netwr"])} for r in erp["vbrp"]],
        "A_OperationalAcctgDocItemCube": [{
            "CompanyCode": r["bukrs"], "AccountingDocument": r["belnr"], "FiscalYear": r["gjahr"], "AccountingDocumentItem": r["buzei"].zfill(3), "Customer": r["kunnr"],
            "AccountingDocumentType": r["blart"], "DebitCreditCode": r["shkzg"], "DocumentDate": _date(r["bldat"]), "PostingDate": _date(r["budat"]), "TransactionCurrency": r["waers"],
            "AmountInTransactionCurrency": ("-" if r["shkzg"] == "H" else "") + _money(r["wrbtr"]), "DocumentReferenceID": r["xblnr"].zfill(10), "DueCalculationBaseDate": _date(r["zfbdt"]),
            "CashDiscount1Days": r["zbd1t"], "CashDiscount1Percent": _money(r["zbd1p"]), "NetPaymentDays": r["zbd3t"]} for r in erp["bsid"]],
    }
    basic = "Basic " + base64.b64encode(f"{SAP_USER}:{SAP_PASSWORD}".encode()).decode()

    @app.get("/sap/opu/odata/sap/{service}/{entity}")
    def odata(service: str, entity: str, request: Request, authorization: str = Header("")):
        if not secrets.compare_digest(authorization, basic):
            raise HTTPException(401, "Logon failed")
        trouble()
        if entity not in entities:
            raise HTTPException(404, f"Resource not found for segment '{entity}'")
        q = request.query_params
        fields = q["$select"].split(",")
        order = q.get("$orderby", fields[0]).split(",")
        source = entities[entity]
        if "AssignmentReference eq" in q.get("$filter", ""):      # receipts live on the G/L side of the same service
            want = dict(re.findall(r"(\w+) eq '([^']*)'", q["$filter"]))
            source = [r for r in receipts.values() if all(r[k] == v for k, v in want.items())]
        rows = sorted(source, key=lambda r: tuple(r[o] for o in order))
        skip, top, done = int(q.get("$skip", 0)), int(q.get("$top", 10**9)), int(q.get("$skiptoken", 0))
        window = rows[skip:skip + top]
        page = window[done:done + sap_page]                       # server-driven paging: fewer rows than you asked for
        d: dict = {"results": [{k: r[k] for k in fields} for r in page]}
        if done + sap_page < len(window):
            d["__next"] = str(request.url.include_query_params(**{"$skiptoken": done + sap_page}))
        return {"d": d}

    # ---------------------------------------------------------- Salesforce REST
    contact_fields = lambda r: {"Id": r["id"], "AccountId": r["account_id"], "Name": r["name"], "Email": r["email"], "Role__c": r["role"]}
    objects = {
        "Account": [{"Id": r["id"], "Name": r["name"], "Tradestyle": r["tradestyle"], "ParentId": r["parent_id"], "BillingCountryCode": r["billing_country"],
                     "VAT_ID__c": r["vat_id"], "ERP_Customer_Number__c": r["erp_customer_number"]} for r in crm["account"]],
        "Contact": [contact_fields(r) for r in crm["contact"]],
        "Product2": [{"Id": r["id"], "ProductCode": r["product_code"], "Name": r["name"], "SAP_Material__c": r["sap_material"]} for r in crm["product"]],
        "Order": [{"Id": r["id"], "OrderNumber": r["order_number"], "AccountId": r["account_id"], "PoNumber": r["po_number"], "EffectiveDate": r["effective_date"],
                   "TotalAmount": float(_money(r["total_amount"])), "CurrencyIsoCode": r["currency"]} for r in crm["order"]],
        "OrderItem": [{"OrderId": r["order_id"], "OrderItemNumber": r["line"].zfill(10), "Product2Id": r["product_id"], "Quantity": float(r["quantity"]), "TotalPrice": float(_money(r["amount"]))} for r in crm["order_item"]],
    }

    @app.post("/services/oauth2/token")
    def token(grant_type: str = Form(), client_id: str = Form(), client_secret: str = Form()):
        if grant_type != "client_credentials" or (client_id, client_secret) != (SF_ID, SF_SECRET):
            return JSONResponse({"error": "invalid_client"}, 400)
        t = secrets.token_hex(8)
        tokens[t] = 9 if chaos else 10**9                         # dies after a few calls
        return {"access_token": t, "token_type": "Bearer"}

    def sf_auth(authorization: str) -> None:
        t = authorization.removeprefix("Bearer ")
        if tokens.get(t, 0) <= 0:
            app.state.stats["expired"] += 1
            raise HTTPException(401, "INVALID_SESSION_ID")
        tokens[t] -= 1
        trouble()

    def sf_page_of(rows: list[dict], start: int, version: str) -> dict:
        chunk = [{k: (v if v != "" else None) for k, v in r.items()} for r in rows[start:start + sf_page]]
        out = {"totalSize": len(rows), "done": start + sf_page >= len(rows), "records": chunk}
        if not out["done"]:
            cid = f"01g{secrets.token_hex(6)}-{start + sf_page}"
            cursors[cid] = (rows, start + sf_page)
            out["nextRecordsUrl"] = f"/services/data/{version}/query/{cid}"
        return out

    @app.get("/services/data/{version}/query")
    def soql(version: str, q: str, authorization: str = Header("")):
        sf_auth(authorization)
        m = re.fullmatch(r"SELECT (.+) FROM (\w+) ORDER BY .+", q)
        if not m or m[2] not in objects:
            raise HTTPException(400, "MALFORMED_QUERY")
        want = [f.strip() for f in m[1].split(",")]
        try:
            return sf_page_of([{f: r[f] for f in want} for r in objects[m[2]]], 0, version)
        except KeyError as e:
            raise HTTPException(400, f"INVALID_FIELD: {e}") from e

    @app.get("/services/data/{version}/query/{cursor}")
    def more(version: str, cursor: str, authorization: str = Header("")):
        sf_auth(authorization)
        if cursor not in cursors:
            raise HTTPException(400, "INVALID_QUERY_LOCATOR")
        return sf_page_of(*cursors[cursor], version)

    # ---------------------------------- SAP Journal Entry - Clearing (async SOAP)
    @app.post("/sap/bc/srt/scs_ext/sap/journalentrybulkclearingrequest_in", status_code=202)
    async def clearing(request: Request, authorization: str = Header("")):
        if not secrets.compare_digest(authorization, basic):
            raise HTTPException(401, "Logon failed")
        trouble()
        root = ET.fromstring(await request.body())
        je = root.find(".//JournalEntry")
        if je is None:
            raise HTTPException(500, "soap fault: no JournalEntry")
        app.state.aif.append((root.findtext(".//MessageHeader/ID"), book(je) or "OK"))
        if chaos and len(app.state.aif) % 10 == 0:                # processed, but the caller never hears about it
            app.state.stats["lost"] += 1
            raise HTTPException(504, "gateway timeout")
        return Response(status_code=202)

    def book(je: ET.Element) -> str | None:
        """Post the clearing or return the message SAP would log. Nothing is told to the caller: that is what asynchronous means."""
        gl, ccy = je.find("GLItems"), je.findtext("CurrencyCode")
        receipt = receipts.get(gl.findtext("AccountingDocument"))
        if not receipt or receipt["ClearingAccountingDocument"] or receipt["ccy"] != ccy:
            return "Receipt does not exist, is already cleared, or has another currency"
        total, touched = 0, []
        for it in je.findall("APARItems"):
            key = (it.findtext("CompanyCode"), it.findtext("AccountingDocument"), it.findtext("FiscalYear"), it.findtext("AccountingDocumentItem"))
            inv = ledger.get(key)
            if not inv or inv["cleared"] or inv["kunnr"] != it.findtext("APARAccount") or inv["waers"] != ccy:
                return f"Item {'/'.join(map(str, key))} is not open for this customer"
            cents = lambda tag, it=it: int(Decimal(it.findtext(tag) or "0") * 100)
            part, cut = cents("PartialPaymentAmtInDspCrcy"), cents("CashDiscountAmountInDspCrcy") + cents("OtherDeductionAmountInDspCrcy")
            if part and cut:
                return "Cash discount not supported with partial payment (FDC_POSTING_001 002)"
            total += part or inv["amount"] - cut
            touched.append((inv, not part))
        if total != receipt["amount"]:
            return f"Balance in transaction currency {ccy} {(receipt['amount'] - total) / 100:.2f} is too large for automatic correction (FDC_POSTING_001 004)"
        doc = "14" + receipt["AccountingDocument"][2:]       # one number per receipt, also after a restart
        receipt["ClearingAccountingDocument"] = doc
        for inv, full in touched:
            inv["cleared"] = doc if full else None
        app.state.booked[doc] = receipt["AssignmentReference"]
        return None

    return app


def from_env() -> FastAPI:
    return create_app(Path(os.environ.get("SAMPLE_DATA", "data/sample")), chaos=os.environ.get("CHAOS", "1") == "1")
