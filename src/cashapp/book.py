"""In-memory snapshot of everything the matcher is allowed to know."""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date

from psycopg import Connection

from .config import Policy
from .text import NameMatcher, name_tokens


@dataclass(frozen=True)
class Item:
    id: str
    company: str
    customer: str
    number: str
    currency: str
    kind: str
    amount: int
    open: int
    posted: date
    discount_until: date
    discount_bp: int
    due: date
    po: str | None

    def discount(self, day: date) -> int:
        """Cash discount still allowed on this day, only on untouched invoices."""
        if self.kind != "INVOICE" or not self.discount_bp or day > self.discount_until or self.open != self.amount:
            return 0
        return (self.amount * self.discount_bp + 5000) // 10000


def link_accounts(con: Connection) -> dict[str, int]:
    """Decide which CRM account is which ERP customer: explicit link, then VAT id, then exact name + country.

    Anything ambiguous stays unlinked. A wrong link would poison the group structure.
    """
    erp = con.execute("SELECT customer, name, country, vat_id FROM v_customer").fetchall()
    known = {r["customer"] for r in erp}
    by_vat, by_name = defaultdict(set), defaultdict(set)
    for r in erp:
        if r["vat_id"]:
            by_vat[r["vat_id"]].add(r["customer"])
        by_name[(name_tokens(r["name"]), r["country"])].add(r["customer"])
    rows = []
    for a in con.execute("SELECT * FROM crm_account ORDER BY id"):
        vat = by_vat.get(a["vat_id"], set()) if a["vat_id"] else set()
        name = by_name.get((name_tokens(a["name"]), a["billing_country"]), set())
        if a["erp_customer_number"] in known:
            rows.append((a["id"], a["erp_customer_number"], "LINK"))
        elif len(vat) == 1:
            rows.append((a["id"], next(iter(vat)), "VAT"))
        elif len(name) == 1:
            rows.append((a["id"], next(iter(name)), "NAME"))
    con.execute("DELETE FROM account_xref")
    con.cursor().executemany("INSERT INTO account_xref VALUES (%s,%s,%s)", rows)
    counts = {"LINK": 0, "VAT": 0, "NAME": 0}
    for r in rows:
        counts[r[2]] += 1
    counts["UNLINKED"] = con.execute("SELECT COUNT(*) AS n FROM crm_account").fetchone()["n"] - len(rows)
    return counts


class Book:
    def __init__(self, con: Connection, policy: Policy):
        self.con, self.policy = con, policy
        self.names = {r["customer"]: r["name"] for r in con.execute("SELECT customer, name FROM v_customer")}
        search = {c: {n} for c, n in self.names.items()}
        self.root = {c: c for c in self.names}              # customer -> top of its group
        self.alt_payers: dict[str, set[str]] = defaultdict(set)
        for r in con.execute("SELECT customer, payer FROM v_alternative_payer"):
            self.alt_payers[r["customer"]].add(r["payer"])
        if policy.use_crm:
            parent = {r["id"]: r["parent_id"] for r in con.execute("SELECT id, parent_id FROM crm_account")}
            for r in con.execute("SELECT x.kunnr, a.id, a.name, a.tradestyle FROM account_xref x JOIN crm_account a ON a.id = x.account_id"):
                search[r["kunnr"]] |= {n for n in (r["name"], r["tradestyle"]) if n}
                top, hops = r["id"], 0
                while parent.get(top) and hops < 20:        # hop limit guards against cycles in CRM data
                    top, hops = parent[top], hops + 1
                self.root[r["kunnr"]] = top
        self.matcher = NameMatcher(search)
        self.family: dict[str, set[str]] = defaultdict(set)
        for c, top in self.root.items():
            self.family[top].add(c)
        self.product_names = defaultdict(set)
        for r in con.execute("SELECT DISTINCT invoice_no, erp_name, crm_name FROM v_invoice_product"):
            self.product_names[r["invoice_no"]] |= {n.upper() for n in (r["erp_name"], r["crm_name"]) if n}
        self.fx = {(r["day"], r["base"], r["quote"]): float(r["rate"]) for r in con.execute("SELECT * FROM fx_rate")}
        self.refresh()

    def refresh(self) -> None:
        """Re-read what changes while we work: open amounts and learned payer accounts."""
        self.items: dict[str, Item] = {}
        self.numbers: dict[str, set[str]] = defaultdict(set)
        self.by_po: dict[tuple[str, str], list[Item]] = defaultdict(list)
        self.by_customer: dict[str, list[Item]] = defaultdict(list)
        for r in self.con.execute("SELECT * FROM v_item ORDER BY due_on, invoice_no"):
            i = Item(r["item_id"], r["company"], r["customer"], r["invoice_no"], r["currency"], r["kind"], r["amount"],
                     r["open_amount"], r["posted_on"], r["discount_until"], r["discount_bp"], r["due_on"], r["po_number"])
            self.items[i.id] = i
            self.numbers[i.company].add(i.number)
            if i.po:
                self.by_po[(i.company, i.po)].append(i)
            self.by_customer[i.customer].append(i)
        self.accounts: dict[str, set[str]] = defaultdict(set)
        for r in self.con.execute("SELECT customer, iban FROM v_customer_bank"):
            self.accounts[r["iban"]].add(r["customer"])
        self.memory: dict[tuple[str, str], tuple[str, date]] = {}    # (account, customer) -> who confirmed it, when
        if self.policy.use_aliases:
            for r in self.con.execute("SELECT iban, kunnr, confirmed_by, confirmed_on FROM payer_alias WHERE active"):
                if r["kunnr"] not in self.accounts[r["iban"]]:
                    self.memory[(r["iban"], r["kunnr"])] = (r["confirmed_by"], r["confirmed_on"])
                    self.accounts[r["iban"]].add(r["kunnr"])

    def group_of(self, customer: str) -> set[str]:
        """Customers this payer plausibly pays for: same CRM group, or it is their alternative payer in the ERP."""
        out = set(self.family[self.root[customer]])
        out |= {c for c, payers in self.alt_payers.items() if customer in payers}
        return out - {customer}
