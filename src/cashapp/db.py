"""Postgres connection, schema creation and loading."""
from __future__ import annotations

import csv
import os
import re
from pathlib import Path

import psycopg
from psycopg import Connection, sql
from psycopg.rows import dict_row

from . import camt

SQL_DIR = Path(__file__).resolve().parents[2] / "sql"
ERP = ["t001", "t012k", "kna1", "knb1", "knbk", "mara", "vbrk", "vbrp", "bsid"]
CRM = ["account", "contact", "product", "order", "order_item"]
TABLES = [f"erp_{t}" for t in ERP] + [f"crm_{t}" for t in CRM]


class LoadError(ValueError):
    pass


def url() -> str:
    u = os.environ.get("DATABASE_URL")
    if not u:
        raise SystemExit("DATABASE_URL is not set. See .env.example")
    # We set search_path per session, which Neon's transaction pooler does not keep. Use its direct host.
    return re.sub(r"-pooler(?=\.[\w.-]*neon\.tech)", "", u.strip())


def schema_name() -> str:
    return os.environ.get("DB_SCHEMA", "space_b")


def connect(schema: str | None = None) -> Connection:
    con = psycopg.connect(url(), autocommit=True, row_factory=dict_row, connect_timeout=15)
    con.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema or schema_name())))
    return con


def create(schema: str | None = None) -> Connection:
    """Drop and rebuild one schema. Everything else in the database is left alone."""
    schema = schema or schema_name()
    if not re.fullmatch(r"[a-z_][a-z0-9_]{0,50}", schema) or schema in ("public", "information_schema") or schema.startswith("pg_"):
        raise SystemExit(f"refusing to rebuild schema {schema!r}")
    con = connect(schema)
    with con.transaction():
        con.execute(sql.SQL("DROP SCHEMA IF EXISTS {} CASCADE").format(sql.Identifier(schema)))
        con.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        for f in sorted(SQL_DIR.glob("*.sql")):
            con.execute(f.read_text(encoding="utf-8"))
    return con


def insert(con: Connection, table: str, cols: list[str], rows: list[tuple]) -> int:
    if rows:
        q = sql.SQL("COPY {} ({}) FROM STDIN").format(sql.Identifier(table), sql.SQL(",").join(map(sql.Identifier, cols)))
        with con.cursor() as cur, cur.copy(q) as copy:
            for r in rows:
                copy.write_row(r)
    return len(rows)


def read_csv(path: Path) -> tuple[list[str], list[tuple]]:
    with path.open(encoding="utf-8", newline="") as f:
        rd = csv.reader(f)
        cols = next(rd)
        return cols, [tuple(v or None for v in r) for r in rd]


def load_masters(con: Connection, data: Path) -> dict[str, int]:
    """Load the ERP and CRM extracts straight from CSV (the API route is sync.py)."""
    counts = {}
    with con.transaction():
        con.execute("SET CONSTRAINTS ALL DEFERRED")
        for t in TABLES:
            system, name = t.split("_", 1)
            counts[t] = insert(con, t, *read_csv(data / system / f"{name}.csv"))
        insert(con, "fx_rate", *read_csv(data / "fx" / "ecb.csv"))
    con.execute("ANALYZE")
    return counts


def load_statement(con: Connection, raw: bytes, name: str = "statement") -> str | None:
    """Load one camt.053 file. Returns its id, or None if this exact file was already loaded."""
    st = camt.parse(raw, name)
    try:
        with con.transaction():
            # One bank account at a time, so the balance chain check cannot race.
            owner = con.execute("SELECT bukrs, waers FROM erp_t012k WHERE iban = %s FOR UPDATE", (st.iban,)).fetchone()
            if not owner:
                raise LoadError(f"{name}: {st.iban} is not one of our bank accounts")
            if con.execute("SELECT 1 FROM bank_statement WHERE file_sha256 = %s", (st.sha256,)).fetchone():
                return None
            if owner["waers"] != st.currency:
                raise LoadError(f"{name}: account currency is {owner['waers']}, statement says {st.currency}")
            last = con.execute("SELECT closing, booking_date FROM bank_statement WHERE iban = %s ORDER BY booking_date DESC LIMIT 1", (st.iban,)).fetchone()
            if last and (last["closing"] != st.opening or last["booking_date"] >= st.day):
                raise LoadError(f"{name}: opening balance does not continue from the statement of {last['booking_date']}. A statement is missing or out of order")
            con.execute("INSERT INTO bank_statement VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                        (st.id, owner["bukrs"], st.iban, st.day, st.currency, st.opening, st.closing, st.sha256))
            insert(con, "bank_line", ["line_id", "statement_id", "direction", "booked_amount", "booked_currency", "amount", "currency", "payer_name", "payer_iban", "remittance"],
                   [(l.id, st.id, l.direction, l.booked, st.currency, l.amount, l.currency, l.name, l.account, l.text) for l in st.lines])
    except psycopg.errors.IntegrityError as e:
        raise LoadError(f"{name}: {e.diag.message_primary}") from e
    return st.id


def statement_files(data: Path) -> list[Path]:
    return sorted((data / "bank").glob("*.xml"), key=lambda p: (p.stem[-8:], p.stem))
