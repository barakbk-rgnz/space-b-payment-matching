import os
import uuid
from datetime import date

import pytest

from cashapp import db, synth
from cashapp.match import Line

SEED = 7


@pytest.fixture(scope="session", autouse=True)
def _database():
    if not os.environ.get("DATABASE_URL"):
        pytest.exit("Tests need Postgres. Run `docker compose up -d db` and set DATABASE_URL, see README", 1)


@pytest.fixture(scope="session")
def data(tmp_path_factory):
    d = tmp_path_factory.mktemp("data")
    synth.generate(d, seed=SEED, days=12, per_day=30)
    return d


@pytest.fixture
def con():
    """An empty Space B: own schema, dropped afterwards."""
    schema = "test_" + uuid.uuid4().hex[:12]
    old = os.environ.get("DB_SCHEMA")
    os.environ["DB_SCHEMA"] = schema
    c = db.create(schema)
    yield c
    c.execute(f"DROP SCHEMA {schema} CASCADE")
    c.close()
    os.environ.pop("DB_SCHEMA")
    if old:
        os.environ["DB_SCHEMA"] = old


ME, THEM, PARENT, CHILD = "0000000001", "0000000002", "0000000003", "0000000004"
DAY = date(2026, 10, 15)


@pytest.fixture
def small(con):
    """Four customers and a helper to add invoices and payments. Amounts in cents."""
    db.insert(con, "erp_t001", ["bukrs", "butxt", "waers"], [("1000", "Space B Europe GmbH", "EUR")])
    db.insert(con, "erp_t012k", ["bukrs", "hbkid", "iban", "waers"], [("1000", "MAIN", "DE00HOUSE", "EUR")])
    db.insert(con, "erp_kna1", ["kunnr", "name1", "land1"], [(ME, "Velmora Orbital GmbH", "DE"), (THEM, "Brantwick Launch GmbH", "DE"),
                                                              (PARENT, "Ostarra Holding GmbH", "DE"), (CHILD, "Quinlin Avionics GmbH", "DE")])
    db.insert(con, "erp_knbk", ["kunnr", "iban"], [(ME, "DE11ME"), (THEM, "DE22THEM"), (PARENT, "DE33PARENT")])
    db.insert(con, "crm_account", ["id", "name", "parent_id", "billing_country", "erp_customer_number"], [("P", "Ostarra Holding", None, "DE", PARENT), ("C", "Quinlin Avionics", "P", "DE", CHILD)])
    con.execute("INSERT INTO account_xref VALUES ('P', %s, 'LINK'), ('C', %s, 'LINK')", (PARENT, CHILD))
    con.execute("INSERT INTO bank_statement VALUES ('S1', '1000', 'DE00HOUSE', %s, 'EUR', 0, 0, 'x')", (DAY,))
    return World(con)


class World:
    def __init__(self, con):
        self.con, self.n = con, 0

    def invoice(self, customer, number, amount, posted=date(2026, 10, 1), discount=(0, 0), net=30, currency="EUR"):
        self.n += 1
        belnr = f"{self.n:010d}"
        self.con.execute("INSERT INTO erp_bsid VALUES ('1000',%s,2026,1,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                         (belnr, customer, "RV" if amount > 0 else "DG", "S" if amount > 0 else "H", posted, posted, currency, abs(amount), number, posted, *discount, net))
        return f"1000/{belnr}/2026/1"

    def pay(self, amount, text="", name="Somebody", iban=None, currency="EUR"):
        self.n += 1
        lid = f"L{self.n}"
        self.con.execute("INSERT INTO bank_line VALUES (%s,'S1','CRDT',%s,'EUR',%s,%s,%s,%s,%s)", (lid, amount, amount, currency, name, iban, text))
        return Line(lid, "1000", DAY, amount, currency, amount, "EUR", name, iban, text)
