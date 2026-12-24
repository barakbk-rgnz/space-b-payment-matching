import pytest

from cashapp import camt, db


@pytest.fixture
def files(con, data):
    db.load_masters(con, data)
    return [f for f in db.statement_files(data) if "_1000_" in f.name]


def test_same_file_twice_changes_nothing(con, files):
    raw = files[0].read_bytes()
    assert db.load_statement(con, raw)
    n = con.execute("SELECT COUNT(*) AS n FROM bank_line").fetchone()["n"]
    assert db.load_statement(con, raw) is None
    assert con.execute("SELECT COUNT(*) AS n FROM bank_line").fetchone()["n"] == n


def test_missing_day_is_noticed(con, files):
    db.load_statement(con, files[0].read_bytes())
    with pytest.raises(db.LoadError, match="missing or out of order"):
        db.load_statement(con, files[2].read_bytes())


def test_somebody_elses_account(con, files):
    import re
    raw = re.sub(rb"(<Acct><Id><IBAN>)[^<]+", rb"\1DE00OTHER", files[0].read_bytes())
    with pytest.raises(db.LoadError, match="not one of our"):
        db.load_statement(con, raw)


@pytest.mark.parametrize("change, message", [
    (lambda b: b.replace(b"<Ntry>", b"<!-- <Ntry>", 1).replace(b"</Ntry>", b"</Ntry> -->", 1), "opening \\+ movements"),
    (lambda b: b.replace(b"<Document", b"<!DOCTYPE x [<!ENTITY a 'b'>]><Document", 1), "DTD"),
    (lambda b: b[:500], "not valid XML"),
])
def test_damaged_files(files, change, message):
    with pytest.raises(camt.StatementError, match=message):
        camt.parse(change(files[0].read_bytes()))


def test_amounts_never_touch_floats():
    assert camt.minor("0.29") == 29 and camt.minor("1234567890.1") == 123456789010
    with pytest.raises(camt.StatementError):
        camt.minor("1.999")
