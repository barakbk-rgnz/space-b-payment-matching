"""Minimal ISO 20022 camt.053 reader (the parts cash application needs)."""
from __future__ import annotations

import hashlib
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date


class StatementError(ValueError):
    pass


@dataclass(frozen=True)
class Line:
    id: str
    direction: str
    booked: int
    amount: int
    currency: str
    name: str
    account: str | None
    text: str


@dataclass(frozen=True)
class Statement:
    id: str
    iban: str
    day: date
    currency: str
    opening: int
    closing: int
    lines: list[Line]
    sha256: str


def minor(text: str) -> int:
    """'1234.5' -> 123450, without ever touching a float."""
    m = re.fullmatch(r"(\d+)(?:\.(\d{1,2}))?", text.strip())
    if not m:
        raise StatementError(f"unreadable amount {text!r}")
    return int(m[1]) * 100 + int((m[2] or "0").ljust(2, "0"))


def parse(raw: bytes, name: str = "statement") -> Statement:
    if b"<!DOCTYPE" in raw or b"<!ENTITY" in raw:
        raise StatementError(f"{name}: DTDs are not allowed in bank files")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as e:
        raise StatementError(f"{name}: not valid XML ({e})") from e
    for el in root.iter():                                # one namespace per file: drop it
        el.tag = el.tag.rsplit("}", 1)[-1]
    stmts = root.findall(".//Stmt")
    if len(stmts) != 1:
        raise StatementError(f"{name}: expected one statement, found {len(stmts)}")
    st = stmts[0]

    def need(node, path_: str) -> str:
        v = node.findtext(path_)
        if not v or not v.strip():
            raise StatementError(f"{name}: missing {path_}")
        return v.strip()

    bal, day = {}, ""
    for b in st.findall("Bal"):
        sign = 1 if need(b, "CdtDbtInd") == "CRDT" else -1
        code = need(b, "Tp/CdOrPrtry/Cd")
        bal[code] = sign * minor(need(b, "Amt"))
        if code == "CLBD":
            day = need(b, "Dt/Dt")
    if not {"OPBD", "CLBD"} <= bal.keys():
        raise StatementError(f"{name}: opening or closing balance missing")

    currency, lines = need(st, "Acct/Ccy"), []
    for n in st.findall("Ntry"):
        if need(n, "Sts") != "BOOK":
            continue
        tx = n.findall("NtryDtls/TxDtls")
        if len(tx) != 1:
            raise StatementError(f"{name}: batch-booked entries are not supported, got {len(tx)} transactions in one entry")
        t, booked = tx[0], minor(need(n, "Amt"))
        if n.find("Amt").get("Ccy") != currency:
            raise StatementError(f"{name}: entry currency differs from account currency")
        direction = need(n, "CdtDbtInd")
        party = "Dbtr" if direction == "CRDT" else "Cdtr"
        instructed = t.find("AmtDtls/InstdAmt/Amt")
        amount, cur = booked, currency
        if instructed is not None and instructed.get("Ccy") != currency:
            amount, cur = minor(instructed.text or ""), instructed.get("Ccy")
        acct = t.findtext(f"RltdPties/{party}Acct/Id/IBAN") or t.findtext(f"RltdPties/{party}Acct/Id/Othr/Id")
        lines.append(Line(need(n, "AcctSvcrRef"), direction, booked, amount, cur,
                          (t.findtext(f"RltdPties/{party}/Nm") or "").strip(), acct.replace(" ", "") if acct else None,
                          " ".join((u.text or "") for u in t.findall("RmtInf/Ustrd")).strip()))
    moved = sum(l.booked if l.direction == "CRDT" else -l.booked for l in lines)
    if bal["OPBD"] + moved != bal["CLBD"]:
        raise StatementError(f"{name}: opening + movements != closing (off by {bal['CLBD'] - bal['OPBD'] - moved})")
    return Statement(need(st, "Id"), need(st, "Acct/Id/IBAN"), date.fromisoformat(day), currency, bal["OPBD"], bal["CLBD"], lines, hashlib.sha256(raw).hexdigest())
