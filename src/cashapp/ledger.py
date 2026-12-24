"""All writes. Each function is one transaction, leaves an audit trail and queues a message to SAP."""
from __future__ import annotations

from contextlib import contextmanager

import psycopg
from psycopg import Connection
from psycopg.types.json import Jsonb

from .match import Proposal, Row


class LedgerError(ValueError):
    pass


@contextmanager
def tx(con: Connection):
    try:
        with con.transaction():
            yield
    except (psycopg.errors.IntegrityError, psycopg.errors.DataError) as e:
        raise LedgerError(e.diag.message_primary or str(e)) from e
    except (psycopg.errors.DeadlockDetected, psycopg.errors.LockNotAvailable) as e:
        raise LedgerError("somebody else is working on the same items, try again") from e


def audit(con, actor: str, action: str, line_id: str | None, detail) -> None:
    con.execute("INSERT INTO audit_log (actor, action, line_id, detail) VALUES (%s,%s,%s,%s)", (actor, action, line_id, Jsonb(detail)))


def _claim(con, line_id: str, allowed: tuple) -> None:
    """Lock the payment and check it is in a state we may change."""
    if not con.execute("SELECT 1 FROM bank_line WHERE line_id = %s FOR UPDATE", (line_id,)).fetchone():
        raise LedgerError("no such payment")
    r = con.execute("SELECT status FROM line_decision WHERE line_id = %s", (line_id,)).fetchone()
    status = r["status"] if r else None
    if status not in allowed:
        raise LedgerError(f"this payment is {(status or 'not processed').replace('_', ' ').lower()}, so that is not possible")


def _set(con, line_id, status, rule, reasons, actor, matched_by=None) -> None:
    con.execute("""INSERT INTO line_decision (line_id, status, matched_by, rule, reasons, decided_by) VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (line_id) DO UPDATE
                   SET status = excluded.status, matched_by = excluded.matched_by, rule = excluded.rule, reasons = excluded.reasons, decided_by = excluded.decided_by""",
                (line_id, status, matched_by, rule, Jsonb(reasons), actor))


def _key(item: str | None) -> tuple:
    if item is None:
        return (None,) * 4
    parts = item.split("/")
    if len(parts) != 4 or not parts[2].isdigit() or not parts[3].isdigit():
        raise LedgerError(f"unknown item {item}")
    return parts[0], parts[1], int(parts[2]), int(parts[3])


def _insert(con, line_id: str, rows: list[Row], actor: str) -> None:
    if not rows:
        raise LedgerError("nothing to post")
    if any(r.cash == 0 and r.writeoff == 0 for r in rows) or len({r.item for r in rows if r.item}) != sum(1 for r in rows if r.item):
        raise LedgerError("empty or repeated posting row")
    # Lock invoices in one fixed order, so two people can never deadlock each other.
    for k in sorted(_key(r.item) for r in rows if r.item):
        con.execute("SELECT 1 FROM erp_bsid WHERE (bukrs, belnr, gjahr, buzei) = (%s,%s,%s,%s) FOR UPDATE", k)
    for r in sorted(rows, key=lambda r: r.cash):          # credit memos first, so cash never looks over-spent
        con.execute("""INSERT INTO application (line_id, kunnr, bukrs, belnr, gjahr, buzei, cash, writeoff, writeoff_reason, posted_by)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (line_id, r.customer, *_key(r.item), r.cash, r.writeoff, r.reason if r.writeoff else None, actor))
    left = con.execute("SELECT l.amount - (SELECT SUM(cash) FROM application a WHERE a.line_id = l.line_id) AS n FROM bank_line l WHERE line_id = %s", (line_id,)).fetchone()["n"]
    if left != 0:
        raise LedgerError(f"payment not fully explained, {left / 100:.2f} left over. Put the rest on account")


def _tell_sap(con, line_id: str, kind: str, rows: list[dict], actor: str) -> None:
    pay = con.execute("""SELECT s.bukrs, s.booking_date, l.currency, l.booked_currency, l.amount, (SELECT COUNT(*) FROM sap_outbox o WHERE o.line_id = l.line_id) AS n
                         FROM bank_line l JOIN bank_statement s USING (statement_id) WHERE line_id = %s""", (line_id,)).fetchone()
    status, note = "PENDING", None
    if kind == "REVERSE":
        # Not sent yet? Then SAP never needs to know. Otherwise a person resets the clearing in SAP.
        if con.execute("UPDATE sap_outbox SET status = 'CANCELLED' WHERE line_id = %s AND status IN ('PENDING','HELD','REJECTED') RETURNING 1", (line_id,)).fetchone():
            return
        status, note = "HELD", "Reset the clearing document in SAP (transaction FBRA)"
    elif pay["currency"] != pay["booked_currency"]:
        status, note = "HELD", "Foreign currency: clear in SAP so the exchange difference is posted"
    elif any(r["item"] is None for r in rows):
        status, note = "HELD", "Cash on account: post it in SAP first, the clearing interface only clears existing items"
    else:
        for r in rows:
            i = con.execute("SELECT settled, open_amount FROM v_item WHERE item_id = %s", (r["item"],)).fetchone()
            r["partial"] = i["open_amount"] != 0
            if i["settled"] != r["cash"] + r["writeoff"]:
                status, note = "HELD", "This invoice already had a partial payment: clear all of them together in SAP"
    con.execute("INSERT INTO sap_outbox (message_id, line_id, payload, status, last_error) VALUES (%s,%s,%s,%s,%s)", (f"SPB-{line_id}-{pay['n'] + 1}", line_id, Jsonb({
        "type": kind, "company": pay["bukrs"], "date": pay["booking_date"].isoformat(), "currency": pay["currency"], "amount": pay["amount"], "by": actor, "rows": rows}), status, note))


def save_proposals(con, line_id: str, proposals: list[Proposal]) -> None:
    con.execute("DELETE FROM proposal WHERE line_id = %s", (line_id,))
    for n, q in enumerate(proposals, 1):
        con.execute("INSERT INTO proposal VALUES (%s,%s,%s,%s)", (line_id, n, q.score, Jsonb(q.as_dict())))


def post_auto(con, line_id: str, proposals: list[Proposal], rule: str, reasons: list[str]) -> None:
    q = proposals[0]
    with tx(con):
        _claim(con, line_id, (None, "NEEDS_REVIEW"))
        save_proposals(con, line_id, proposals)
        _insert(con, line_id, q.rows, "engine")
        _set(con, line_id, "AUTO_MATCHED", rule, reasons + q.why, "engine", q.matched_by)
        rows = [vars(r) for r in q.rows]
        audit(con, "engine", "AUTO_MATCH", line_id, {"rule": rule, "rows": rows})
        _tell_sap(con, line_id, "CLEAR", rows, "engine")


def queue(con, line_id: str, proposals: list[Proposal], rule: str, reasons: list[str]) -> None:
    with tx(con):
        _claim(con, line_id, (None, "NEEDS_REVIEW"))
        save_proposals(con, line_id, proposals)
        _set(con, line_id, "NEEDS_REVIEW", rule, reasons, "engine")
        audit(con, "engine", "QUEUED", line_id, {"rule": rule, "reasons": reasons})


def confirm(con, line_id: str, rows: list[Row], actor: str, learn: bool = True) -> list[str]:
    """A person decided. Remember the payer's bank account for next time. Returns customers learned."""
    _need_human(actor)
    with tx(con):
        _claim(con, line_id, ("NEEDS_REVIEW",))
        _insert(con, line_id, rows, actor)
        iban = con.execute("SELECT payer_iban FROM bank_line WHERE line_id = %s", (line_id,)).fetchone()["payer_iban"]
        learned = sorted({r.customer for r in rows if r.item}) if iban and learn else []
        for c in learned:
            con.execute("""INSERT INTO payer_alias (iban, kunnr, learned_from, confirmed_by, confirmed_on)
                           SELECT %s, %s, l.line_id, %s, s.booking_date FROM bank_line l JOIN bank_statement s USING (statement_id) WHERE l.line_id = %s
                           ON CONFLICT (iban, kunnr) DO UPDATE
                           SET active = TRUE, learned_from = excluded.learned_from, confirmed_by = excluded.confirmed_by,
                               confirmed_on = excluded.confirmed_on
                           WHERE NOT payer_alias.active""", (iban, c, actor, line_id))
        _set(con, line_id, "CONFIRMED", "HUMAN", ["Confirmed by " + actor], actor, "PERSON")
        out = [vars(r) for r in rows]
        audit(con, actor, "CONFIRM", line_id, {"rows": out, "learned_payer_for": learned})
        _tell_sap(con, line_id, "CLEAR", out, actor)
    return learned


def not_customer(con, line_id: str, actor: str) -> None:
    _need_human(actor)
    with tx(con):
        _claim(con, line_id, ("NEEDS_REVIEW",))
        _set(con, line_id, "NOT_CUSTOMER", "HUMAN", ["Marked as not a customer payment by " + actor], actor)
        audit(con, actor, "NOT_CUSTOMER", line_id, {})


def reverse(con, line_id: str, actor: str, reason: str) -> None:
    """Undo a posting with opposite entries, and forget anything learned from it."""
    _need_human(actor)
    if not reason.strip():
        raise LedgerError("a reversal needs a reason")
    with tx(con):
        _claim(con, line_id, ("AUTO_MATCHED", "CONFIRMED", "NOT_CUSTOMER"))
        live = con.execute("SELECT * FROM application a WHERE line_id = %s AND reverses IS NULL "
                           "AND NOT EXISTS (SELECT 1 FROM application b WHERE b.reverses = a.id) ORDER BY cash DESC", (line_id,)).fetchall()
        out = []
        for a in live:
            con.execute("""INSERT INTO application (line_id, kunnr, bukrs, belnr, gjahr, buzei, cash, writeoff, writeoff_reason, reverses, posted_by)
                           VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (line_id, a["kunnr"], a["bukrs"], a["belnr"], a["gjahr"], a["buzei"], -a["cash"], -a["writeoff"], a["writeoff_reason"], a["id"], actor))
            out.append({"customer": a["kunnr"], "item": "/".join(str(a[k]) for k in ("bukrs", "belnr", "gjahr", "buzei")) if a["belnr"] else None,
                        "cash": -a["cash"], "writeoff": -a["writeoff"], "reason": a["writeoff_reason"]})
        con.execute("UPDATE payer_alias SET active = FALSE WHERE learned_from = %s", (line_id,))
        _set(con, line_id, "NEEDS_REVIEW", "REVERSED", [f"Reversed by {actor}: {reason}"], actor)
        audit(con, actor, "REVERSE", line_id, {"reason": reason, "entries": len(live)})
        if out:
            _tell_sap(con, line_id, "REVERSE", out, actor)


def _need_human(actor: str) -> None:
    if not actor.strip() or actor.strip().lower() == "engine":
        raise LedgerError("a named person must decide")
