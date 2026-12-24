"""Run the matcher over bank lines."""
from __future__ import annotations

from collections import Counter, defaultdict

from psycopg import Connection

from . import ledger
from .book import Book
from .config import Policy
from .match import Line, decide, propose


def lines(con: Connection, where: str, args: tuple = ()) -> list[Line]:
    q = f"""SELECT l.*, s.bukrs, s.booking_date FROM bank_line l JOIN bank_statement s USING (statement_id)
            LEFT JOIN line_decision d USING (line_id) WHERE l.direction = 'CRDT' AND {where} ORDER BY s.booking_date, l.line_id"""
    return [Line(r["line_id"], r["bukrs"], r["booking_date"], r["amount"], r["currency"], r["booked_amount"], r["booked_currency"],
                 r["payer_name"], r["payer_iban"], r["remittance"]) for r in con.execute(q, args)]


def run(con: Connection, policy: Policy = Policy(), book: Book | None = None, only: list[Line] | None = None) -> Counter:
    """Decide every undecided incoming payment, or just the lines in `only`."""
    book = book or Book(con, policy)
    book.refresh()
    todo = lines(con, "d.line_id IS NULL") if only is None else only
    drafts, claims = {}, defaultdict(set)
    for ln in todo:
        props, _, flags = propose(book, ln)
        d = decide(book, ln, props, flags)
        drafts[ln.id] = (props, d)
        if d.auto:
            for i in props[0].items:
                claims[i].add(ln.id)
    # Two payments claiming the same invoice on the same day: a person picks, not the sort order.
    fought = {x for ids in claims.values() if len(ids) > 1 for x in ids}
    stats: Counter = Counter()
    for ln in todo:
        props, d = drafts[ln.id]
        if d.auto and ln.id not in fought:
            ledger.post_auto(con, ln.id, props, d.rule, d.reasons)
            stats["AUTO_MATCHED"] += 1
            stats[d.rule] += 1
    book.refresh()
    for ln in todo:
        props, d = drafts[ln.id]
        if d.auto and ln.id not in fought:
            continue
        # Refresh suggestions now that the clear cases are gone. Elimination helps a
        # person choose, but it is not evidence, so nothing is auto-posted here.
        props, _, _ = propose(book, ln)
        reasons = ["Another payment claims the same invoice"] if ln.id in fought else d.reasons
        ledger.queue(con, ln.id, props, "COMPETING" if ln.id in fought else d.rule, reasons)
        stats["NEEDS_REVIEW"] += 1
    return stats


def recheck_payer(con: Connection, line_id: str, policy: Policy = Policy()) -> Counter:
    """After a person confirms a payer, re-run the waiting payments from the same bank account."""
    iban = con.execute("SELECT payer_iban FROM bank_line WHERE line_id = %s", (line_id,)).fetchone()["payer_iban"]
    if not iban:
        return Counter()
    return run(con, policy, only=lines(con, "d.status = 'NEEDS_REVIEW' AND d.rule <> 'REVERSED' AND l.payer_iban = %s", (iban,)))
