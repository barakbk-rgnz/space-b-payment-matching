"""Money safety. Most of these are enforced by Postgres itself, so they hold whatever the Python does."""
import threading

import psycopg
import pytest
from conftest import ME, THEM

from cashapp import db, engine, ledger
from cashapp.match import Row


def queued(world, line):
    ledger.queue(world.con, line.id, [], "TEST", ["test"])
    return line.id


def test_cannot_pay_an_invoice_twice(small):
    i = small.invoice(ME, "90000001", 100_00)
    a, b = queued(small, small.pay(100_00)), queued(small, small.pay(100_00))
    ledger.confirm(small.con, a, [Row(ME, i, 100_00)], "Dana")
    with pytest.raises(ledger.LedgerError, match="already settled"):
        ledger.confirm(small.con, b, [Row(ME, i, 100_00)], "Dana")
    assert small.con.execute("SELECT status FROM line_decision WHERE line_id = %s", (b,)).fetchone()["status"] == "NEEDS_REVIEW"


def test_two_accountants_at_the_same_moment(small):
    i = small.invoice(ME, "90000001", 100_00)
    lines = [queued(small, small.pay(100_00)) for _ in range(6)]
    gate, results = threading.Barrier(6), []

    def work(line):
        c = db.connect()
        gate.wait()
        try:
            ledger.confirm(c, line, [Row(ME, i, 100_00)], "Dana")
            results.append("ok")
        except ledger.LedgerError:
            results.append("refused")
        finally:
            c.close()
    ts = [threading.Thread(target=work, args=(x,)) for x in lines]
    [t.start() for t in ts], [t.join() for t in ts]
    assert sorted(results) == ["ok"] + ["refused"] * 5


@pytest.mark.parametrize("rows, message", [
    (lambda i: [Row(THEM, i, 100_00)], "mismatch"),
    (lambda i: [Row(ME, i, 60_00)], "left over"),
    (lambda i: [Row(ME, i, 100_00), Row(ME, None, 50_00)], "over-spent"),
    (lambda i: [Row(ME, i, 50_00), Row(ME, i, 50_00)], "repeated"),
    (lambda i: [], "nothing to post"),
    (lambda i: [Row(ME, "1000/nope/2026/1", 100_00)], "unknown item"),
])
def test_bad_postings_are_refused_and_leave_no_trace(small, rows, message):
    i = small.invoice(ME, "90000001", 100_00)
    line = queued(small, small.pay(100_00))
    with pytest.raises(ledger.LedgerError, match=message):
        ledger.confirm(small.con, line, rows(i), "Dana")
    assert small.con.execute("SELECT COUNT(*) AS n FROM application").fetchone()["n"] == 0


@pytest.mark.parametrize("sql", ["DELETE FROM application", "UPDATE audit_log SET actor = 'x'", "TRUNCATE audit_log", "UPDATE application SET cash = 1"])
def test_history_cannot_be_rewritten(small, sql):
    with pytest.raises(psycopg.errors.IntegrityError, match="append-only"):
        small.con.execute(sql)


def test_reversal_reopens_the_invoice_and_forgets_the_payer(small):
    i = small.invoice(ME, "90000001", 100_00)
    line = queued(small, small.pay(100_00, name="NEW PAYER", iban="XX1"))
    assert ledger.confirm(small.con, line, [Row(ME, i, 100_00)], "Dana") == [ME]
    ledger.reverse(small.con, line, "Dana", "wrong one")
    assert small.con.execute("SELECT open_amount FROM v_item WHERE item_id = %s", (i,)).fetchone()["open_amount"] == 100_00
    assert not small.con.execute("SELECT 1 FROM payer_alias WHERE active").fetchall()
    assert small.con.execute("SELECT status FROM sap_outbox").fetchone()["status"] == "CANCELLED"       # SAP never heard of it


def test_memory_turns_the_next_payment_green(small):
    first, second = small.invoice(ME, "90000001", 100_00), small.invoice(ME, "90000002", 222_00)
    one, two = small.pay(100_00, "", "ACME TREASURY", "XX1"), small.pay(222_00, "", "ACME TREASURY", "XX1")
    engine.run(small.con)
    status = lambda x: small.con.execute("SELECT status, matched_by FROM line_decision WHERE line_id = %s", (x.id,)).fetchone()
    assert status(one)["status"] == status(two)["status"] == "NEEDS_REVIEW"
    ledger.confirm(small.con, one.id, [Row(ME, first, 100_00)], "Dana")
    assert engine.recheck_payer(small.con, one.id)["AUTO_MATCHED"] == 1
    assert status(two) == {"status": "AUTO_MATCHED", "matched_by": "MEMORY"}
    assert small.con.execute("SELECT paid_by_bank_lines FROM v_invoice_status WHERE item_id = %s", (second,)).fetchone()["paid_by_bank_lines"] == [two.id]


def test_two_payments_claiming_one_invoice_go_to_a_person(small):
    small.invoice(ME, "90000001", 100_00)
    small.pay(100_00, "90000001", "VELMORA ORBITAL", "DE11ME"), small.pay(100_00, "90000001", "VELMORA ORBITAL", "DE11ME")
    assert engine.run(small.con) == {"NEEDS_REVIEW": 2}


def test_the_engine_cannot_pose_as_a_person(small):
    line = queued(small, small.pay(1_00))
    with pytest.raises(ledger.LedgerError, match="named person"):
        ledger.confirm(small.con, line, [Row(ME, None, 1_00)], "engine")
