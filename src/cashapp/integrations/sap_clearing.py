"""Push the accountant's matches to SAP: 'Journal Entry - Clearing (Asynchronous)'.

Service JournalEntryBulkClearingRequest_In, communication scenario SAP_COM_0002.
It is SOAP and asynchronous: HTTP success only means "received". So the flow is

    PENDING --send--> SENT --read the receipt back--> BOOKED (with SAP's document number)

Reading back is also what makes a retry safe. Before every send we ask SAP whether
the receipt is already cleared, so a lost answer can never clear anything twice.
"""
from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from datetime import datetime, timezone

from psycopg import Connection

from .http import IntegrationError
from .sap import Sap

SOAP, SFIN = "http://schemas.xmlsoap.org/soap/envelope/", "http://sap.com/xi/SAPSCORE/SFIN"
PATH = os.environ.get("SAP_CLEARING_PATH", "/sap/bc/srt/scs_ext/sap/journalentrybulkclearingrequest_in")
RECEIPT_GL = os.environ.get("SAP_RECEIPT_GL", "0011001080")       # "incoming receipts" clearing account
FEE_REASON = os.environ.get("SAP_FEE_REASON", "BFE")              # payment difference reason for bank charges
MAX_SENDS, MAX_POLLS = 5, 10


class CannotExpress(ValueError):
    """The interface has no way to say this, so a person has to do it in SAP."""


def money(v: int) -> str:
    return f"{'-' if v < 0 else ''}{abs(v) // 100}.{abs(v) % 100:02d}"


def build(message_id: str, m: dict, receipt: dict, now: datetime | None = None) -> bytes:
    """One clearing: the receipt on the G/L side, the invoices and credit memos on the customer side."""
    ET.register_namespace("soapenv", SOAP)
    ET.register_namespace("sfin", SFIN)
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y-%m-%dT%H:%M:%SZ")
    env = ET.Element(f"{{{SOAP}}}Envelope")
    ET.SubElement(env, f"{{{SOAP}}}Header")
    bulk = ET.SubElement(ET.SubElement(env, f"{{{SOAP}}}Body"), f"{{{SFIN}}}JournalEntryBulkClearingRequest")

    def add(parent, tag, text=None, **attrs):
        el = ET.SubElement(parent, tag, attrs)
        if text is not None:
            el.text = str(text)
        return el

    def header(parent, mid):
        h = add(parent, "MessageHeader")
        add(h, "ID", mid)
        add(h, "CreationDateTime", stamp)
        add(h, "TestDataIndicator", "false")

    header(bulk, message_id)
    req = add(bulk, "JournalEntryClearingRequest")
    header(req, message_id + "-1")
    je = add(req, "JournalEntry")
    for tag, v in (("CompanyCode", m["company"]), ("AccountingDocumentType", "DZ"), ("DocumentDate", m["date"]), ("PostingDate", m["date"]),
                   ("CurrencyCode", m["currency"]), ("DocumentHeaderText", m["rows"][0]["item"].split("/")[1] if len(m["rows"]) == 1 else "CASH APPLICATION"),
                   ("ReferenceDocument", receipt["AssignmentReference"][:16])):
        add(je, tag, v)
    gl = add(je, "GLItems")
    for tag, v in (("ReferenceDocumentItem", 1), ("CompanyCode", m["company"]), ("GLAccount", receipt["GLAccount"]), ("FiscalYear", receipt["FiscalYear"]),
                   ("AccountingDocument", receipt["AccountingDocument"]), ("AccountingDocumentItem", receipt["AccountingDocumentItem"])):
        add(gl, tag, v)
    for n, r in enumerate(m["rows"], 2):
        company, belnr, year, line = r["item"].split("/")
        ap = add(je, "APARItems")
        for tag, v in (("ReferenceDocumentItem", n), ("CompanyCode", company), ("AccountType", "D"), ("APARAccount", r["customer"]), ("FiscalYear", year),
                       ("AccountingDocument", belnr), ("AccountingDocumentItem", line)):
            add(ap, tag, v)
        if r.get("partial"):
            if r["writeoff"]:
                raise CannotExpress("SAP does not support cash discount or deductions together with a partial payment")
            add(ap, "PartialPaymentAmtInDspCrcy", money(r["cash"]), currencyCode=m["currency"])
        elif r["reason"] == "CASH_DISCOUNT":
            add(ap, "CashDiscountAmountInDspCrcy", money(r["writeoff"]), currencyCode=m["currency"])
        elif r["reason"] == "BANK_FEE":
            add(ap, "OtherDeductionAmountInDspCrcy", money(r["writeoff"]), currencyCode=m["currency"])
            add(ap, "PaymentDifferenceReason", FEE_REASON)
    return ET.tostring(env, encoding="utf-8", xml_declaration=True)


def receipt_of(sap: Sap, company: str, line_id: str) -> dict | None:
    """The journal entry SAP's own bank statement run created for this payment."""
    found = list(sap.rows("API_OPLACCTGDOCITEMCUBE_SRV", "A_OperationalAcctgDocItemCube",
                          "CompanyCode,AccountingDocument,FiscalYear,AccountingDocumentItem,GLAccount,AssignmentReference,ClearingAccountingDocument",
                          **{"$filter": f"CompanyCode eq '{company}' and GLAccount eq '{RECEIPT_GL}' and AssignmentReference eq '{line_id}'"}))
    if len(found) > 1:
        raise IntegrationError(f"SAP has {len(found)} receipts with reference {line_id}")
    return found[0] if found else None


def push(con: Connection, sap: Sap, only: str | None = None, limit: int = 5000) -> dict[str, int]:
    """Send what is waiting, then read results back. Safe to run from several workers and at any time."""
    out = {"sent": 0, "booked": 0, "retry_later": 0, "rejected": 0, "held": 0}
    for status, step in (("PENDING", _send), ("SENT", _verify)):
        after = 0
        for _ in range(limit):
            with con.transaction():
                m = con.execute("""SELECT * FROM sap_outbox WHERE status = %s AND id > %s AND (%s::text IS NULL OR line_id = %s)
                                   ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED""", (status, after, only, only)).fetchone()
                if not m:
                    break
                after = m["id"]
                try:
                    new, doc, note = step(sap, m)
                except IntegrationError as e:
                    new, doc, note = ("REJECTED" if m["attempts"] + 1 >= MAX_SENDS and status == "PENDING" else status), None, str(e)[:400]
                    out["retry_later"] += new == status
                else:
                    out["retry_later"] += new == status and bool(note)
                con.execute("UPDATE sap_outbox SET status = %s, sap_document = %s, last_error = %s, attempts = attempts + 1 WHERE id = %s", (new, doc, note, m["id"]))
                if new != status:
                    out[new.lower()] += 1
    return out


def _send(sap: Sap, m: dict) -> tuple[str, str | None, str | None]:
    p = m["payload"]
    receipt = receipt_of(sap, p["company"], m["line_id"])
    if not receipt:
        return "PENDING", None, "SAP has not posted this bank statement yet"
    if doc := receipt["ClearingAccountingDocument"]:
        if m["attempts"]:                                 # an earlier try got through and only the answer was lost
            return "BOOKED", doc, None
        return "REJECTED", doc, f"Somebody already cleared this receipt in SAP, document {doc}"
    try:
        body = build(m["message_id"], p, receipt)
    except CannotExpress as e:
        return "HELD", None, str(e)
    sap.api.send("POST", PATH, content=body, headers={"Content-Type": "text/xml; charset=utf-8", "Accept": "text/xml"})
    return "SENT", None, None


def _verify(sap: Sap, m: dict) -> tuple[str, str | None, str | None]:
    receipt = receipt_of(sap, m["payload"]["company"], m["line_id"])
    if receipt and receipt["ClearingAccountingDocument"]:
        return "BOOKED", receipt["ClearingAccountingDocument"], None
    if m["attempts"] >= MAX_POLLS:
        return "REJECTED", None, f"SAP received message {m['message_id']} but did not book it. Look it up in the AIF monitor"
    return "SENT", None, "Waiting for SAP to book it"
