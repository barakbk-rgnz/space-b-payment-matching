"""Pull ERP and CRM data through their APIs into Postgres. Safe to run again at any time."""
from __future__ import annotations

from psycopg import Connection, sql

from . import db
from .book import link_accounts

KEYS = {"erp_kna1": ["kunnr"], "erp_knb1": ["kunnr", "bukrs"], "erp_knbk": ["kunnr", "iban"], "erp_mara": ["matnr"], "erp_vbrk": ["vbeln"],
        "erp_vbrp": ["vbeln", "posnr"], "erp_bsid": ["bukrs", "belnr", "gjahr", "buzei"], "crm_account": ["id"], "crm_contact": ["id"],
        "crm_product": ["id"], "crm_order": ["id"], "crm_order_item": ["order_id", "line"]}


class SyncError(RuntimeError):
    pass


def upsert(con: Connection, table: str, cols: list[str], rows: list[tuple]) -> dict[str, int]:
    """Load into a temp table, then insert new rows and update only rows that really changed."""
    key, tmp = KEYS[table], f"tmp_{table}"
    rest = [c for c in cols if c not in key]
    I = sql.Identifier
    names = sql.SQL(",").join(map(I, cols))
    con.execute(sql.SQL("CREATE TEMP TABLE {} (LIKE {} INCLUDING DEFAULTS) ON COMMIT DROP").format(I(tmp), I(table)))
    db.insert(con, tmp, cols, rows)
    if table == "erp_bsid":
        # An invoice we already cleared must not change underneath us.
        bad = con.execute("""SELECT t.xblnr FROM tmp_erp_bsid t JOIN erp_bsid b USING (bukrs, belnr, gjahr, buzei)
                             WHERE (t.wrbtr, t.waers, t.kunnr, t.shkzg) IS DISTINCT FROM (b.wrbtr, b.waers, b.kunnr, b.shkzg)
                             AND EXISTS (SELECT 1 FROM application a WHERE (a.bukrs, a.belnr, a.gjahr, a.buzei) = (b.bukrs, b.belnr, b.gjahr, b.buzei))""").fetchall()
        if bad:
            raise SyncError("the ERP changed invoices that already have payments: " + ", ".join(r["xblnr"] for r in bad[:10]))
    q = sql.SQL("INSERT INTO {t} ({c}) SELECT {c} FROM {tmp} ON CONFLICT ({k}) DO UPDATE SET {s} WHERE ({old}) IS DISTINCT FROM ({new}) RETURNING (xmax = 0) AS is_new").format(
        t=I(table), c=names, tmp=I(tmp), k=sql.SQL(",").join(map(I, key)),
        s=sql.SQL(",").join(sql.SQL("{0} = excluded.{0}").format(I(c)) for c in rest),
        old=sql.SQL(",").join(sql.SQL("{}.{}").format(I(table), I(c)) for c in rest),
        new=sql.SQL(",").join(sql.SQL("excluded.{}").format(I(c)) for c in rest))
    done = con.execute(q).fetchall()
    new = sum(r["is_new"] for r in done)
    return {"read": len(rows), "new": new, "changed": len(done) - new}


def run(con: Connection, *sources) -> dict:
    """Read everything first, then write in one transaction: a failed API call never leaves half a sync."""
    data = {}
    for s in sources:
        data.update(s.extract())
    report = {}
    with con.transaction():
        con.execute("SELECT pg_advisory_xact_lock(hashtext('cashapp.sync'))")
        con.execute("SET CONSTRAINTS ALL DEFERRED")
        for table in KEYS:
            if table in data:
                report[table] = upsert(con, table, *data[table])
        report["links"] = link_accounts(con)
    return report
