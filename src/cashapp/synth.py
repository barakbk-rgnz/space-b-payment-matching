"""Sample data generator.

Writes files that look like what a client would hand over: ERP and CRM table
extracts as CSV and bank statements as camt.053 XML. The answer key goes to a
separate folder that only `evaluate.py` opens. The matching engine never sees it.

Every company, person and account here is invented.
"""
from __future__ import annotations

import csv
import random
import shutil
import unicodedata
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from xml.sax.saxutils import escape

START = date(2026, 9, 1)      # first bank statement
COMPANIES = [("1000", "Space B Europe GmbH", "EUR"), ("2000", "Space B UK Ltd", "GBP")]

PRODUCTS = [  # material, ERP text, CRM name, list price in cents
    ("M-1001", "VLV CRYO DN40", "Cryogenic Valve", 249_000),
    ("M-1002", "THR RCS COLDGAS", "RCS Thruster Kit", 480_000),
    ("M-1003", "SNS STARTRK 2AX", "Star Tracker", 175_000),
    ("M-1004", "SEAL HATCH KIT", "Hatch Seal Kit", 90_000),
    ("M-2001", "DRV SOLAR ARRAY", "Solar Array Drive", 1_250_000),
    ("M-2002", "HRN AVIONICS STD", "Avionics Harness", 140_000),
    ("M-2003", "TPS TILE SET", "Heat Shield Tile Set", 320_000),
    ("M-3001", "FREIGHT EXPEDITED", "Expedited Freight", 0),
]

# Real ECB reference rates (USD to EUR), fetched from api.frankfurter.dev.
ECB_USD_EUR = {date(2026, m, d): v for m, days in {
    9: {1: 0.86281, 2: 0.86371, 3: 0.86096, 4: 0.86044, 7: 0.86044, 8: 0.86103, 9: 0.85822, 10: 0.86088, 11: 0.86266, 14: 0.86573, 15: 0.86663,
        16: 0.86678, 17: 0.871, 18: 0.8726, 21: 0.87032, 22: 0.87237, 23: 0.87635, 24: 0.87974, 25: 0.87696, 28: 0.87889, 29: 0.88067, 30: 0.88067},
    10: {1: 0.88511, 2: 0.89087, 5: 0.89254, 6: 0.88739, 7: 0.89469, 8: 0.89397, 9: 0.89238, 12: 0.89437, 13: 0.89381, 14: 0.89326, 15: 0.89222,
         16: 0.88865, 19: 0.89087, 20: 0.89166, 21: 0.89015, 22: 0.89246, 23: 0.89342, 26: 0.89381, 27: 0.89686, 28: 0.89823, 29: 0.89847, 30: 0.89509},
}.items() for d, v in days.items()}

# Share of incoming payments per situation. HARD triples the difficult ones.
MIX = {
    "clean_reference": 24, "known_account_no_reference": 12, "batch_with_references": 10,
    "batch_no_reference": 5, "po_number_only": 4, "typo_in_reference": 5,
    "group_company_pays_with_reference": 6, "group_company_pays_no_reference": 4,
    "new_account_with_reference": 5, "new_account_no_reference": 4,
    "bank_fee_deducted": 4, "cash_discount": 5, "partial_payment": 3, "overpayment": 2,
    "credit_memo_netted": 4, "duplicate_payment": 1.5, "same_amount_many_customers": 3,
    "wrong_reference": 2, "collector_pays_for_many": 1.5, "prepayment": 2,
    "foreign_currency": 2, "product_name_only": 2, "not_a_customer": 4,
}
EASY = {"clean_reference", "known_account_no_reference", "batch_with_references", "not_a_customer"}
HARD_MIX = {k: (v if k in EASY else 3 * v) for k, v in MIX.items()}

_A = "Vel Bran Osk Tor Mer Quin Hal Sar Dov Lun Kes Fjor Wex Pel Rud Nor Zan Gri Alt Cor Bel Tam".split()
_B = "mora wick arra denn ovia stead berg ando lin quist efa holt aris umo vane etta".split()
_C = ("Aerospace Orbital Launch Satellites Propulsion Avionics Robotics Habitats Telemetry Lunar "
      "Composites Dynamics Astronautics Shipyards Instruments Payloads").split()
_LEGAL = {"DE": "GmbH", "AT": "GmbH", "FR": "SAS", "NL": "B.V.", "IT": "S.r.l.", "GB": "Ltd", "IE": "Ltd", "US": "Inc."}
_CITY = {"DE": "Köln", "AT": "Linz", "FR": "Lyon", "NL": "Utrecht", "IT": "Torino", "GB": "Leeds", "IE": "Cork", "US": "Austin"}
_LAND = {"DE": "Deutschland", "AT": "Austria", "FR": "France", "NL": "Nederland", "IT": "Italia", "GB": "UK", "IE": "Ireland", "US": "USA"}
_BBAN = {"DE": (0, 18), "AT": (0, 16), "FR": (0, 23), "NL": (4, 10), "IT": (1, 22), "GB": (4, 14), "IE": (4, 14)}


@dataclass
class Customer:
    kunnr: str
    name: str
    country: str
    company: str
    account: str
    trade: str | None = None
    group: int | None = None
    is_parent: bool = False
    registered: bool = True
    other_payer: tuple[str, str | None] | None = None
    items: list["Item"] = field(default_factory=list)


@dataclass
class Item:
    company: str
    belnr: str
    year: int
    customer: Customer
    number: str
    currency: str
    amount: int            # signed, credit memos are negative
    posted: date
    disc_days: int
    disc_bp: int
    net_days: int
    products: list[str]
    po: str | None
    free: bool = True      # not yet used by any generated payment

    @property
    def id(self) -> str:
        return f"{self.company}/{self.belnr}/{self.year}/1"

    @property
    def due(self) -> date:
        return self.posted + timedelta(days=self.net_days)


def ascii_bank(s: str) -> str:
    """Banks fold accents and shout."""
    for a, b in {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "ø": "o"}.items():
        s = s.replace(a, b).replace(a.upper(), b.upper())
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().upper()


def make_iban(rng: random.Random, country: str) -> str:
    if country == "US":
        return f"{rng.randrange(10**9, 10**10)}"          # no IBAN in the US
    letters, digits = _BBAN[country]
    bban = "".join(rng.choice("QXZ") for _ in range(letters)) + "".join(rng.choice("0123456789") for _ in range(digits))
    num = "".join(str(int(c, 36)) for c in bban + country + "00")
    return f"{country}{98 - int(num) % 97:02d}{bban}"


class World:
    def __init__(self, seed: int, days: int, per_day: int, customers: int, hard: bool):
        self.rng = random.Random(seed)
        self.days, self.per_day, self.hard = days, per_day, hard
        self.customers: list[Customer] = []
        self.items: list[Item] = []
        self.answers: list[tuple] = []
        self.lines: dict[tuple[str, date], list[dict]] = {}
        self.orders: list[tuple] = []
        self.sent: list[tuple[dict, Customer]] = []
        self.house = {c[0]: make_iban(self.rng, "DE" if c[0] == "1000" else "GB") for c in COMPANIES}
        self._customers(customers)
        self._invoices()
        self._payments()

    # ---------------------------------------------------------------- masters
    def _customers(self, n: int) -> None:
        r, used, group = self.rng, set(), 0

        def add(stem: str, country: str, company: str, **kw) -> Customer:
            name = f"{stem} {_LEGAL[country]}"
            c = Customer(f"{100000 + len(self.customers) * 7:010d}", name, country, company, make_iban(r, country), **kw)
            c.registered = r.random() < 0.70
            if r.random() < 0.15:
                c.trade = r.choice(_A) + r.choice(_B) + " " + r.choice(["Group", "Direct", "Online", "Services"])
            self.customers.append(c)
            return c

        while len(self.customers) < n:
            word = r.choice(_A) + r.choice(_B)
            stem = f"{word} {r.choice(_C)}"
            if stem in used:
                continue
            used.add(stem)
            company = "1000" if r.random() < 0.7 else "2000"
            pool = ["DE", "DE", "DE", "AT", "FR", "NL", "IT", "US"] if company == "1000" else ["GB", "GB", "GB", "IE"]
            home = r.choice(pool)
            roll = r.random()
            if roll < 0.16:                               # a group with subsidiaries
                group += 1
                add(f"{word} Holding", home, company, group=group, is_parent=True)
                for c in r.sample(sorted(set(pool)), min(len(set(pool)), r.randint(1, 3))):
                    add(f"{stem} {_LAND[c]}" if r.random() < 0.6 else f"{r.choice(_A)}{r.choice(_B)} {r.choice(_C)}", c, company, group=group)
            elif roll < 0.24:                             # look-alikes that are NOT related
                add(stem, home, company)
                add(f"{word} {r.choice(_C)}", home, company)
            else:
                add(stem, home, company)

    def _invoices(self) -> None:
        r = self.rng
        end = START + timedelta(days=self.days * 7 // 5 + 3)
        first = START - timedelta(days=92)
        plan: list[tuple[date, Customer, list[tuple[str, int, int]], bool]] = []
        price = {p[0]: p[3] for p in PRODUCTS}
        for c in self.customers:
            contract = r.sample(["M-1001", "M-1002", "M-1003", "M-1004", "M-2003"], r.choice([1, 1, 1, 2]))
            qty = {m: r.choice([1, 1, 1, 2, 3, 5]) for m in contract}
            off = r.choice([100, 100, 100, 90, 85])
            month = first.replace(day=1) + timedelta(days=32)
            month = month.replace(day=1)
            while month <= end:                           # monthly call-off on a supply contract: same day, same price
                plan.append((month, c, [(m, qty[m], price[m] * qty[m] * off // 100) for m in contract], False))
                month = (month + timedelta(days=32)).replace(day=1)
            for _ in range(r.randint(8, 16)):              # one-off parts and freight
                day = first + timedelta(days=r.randrange((end - first).days))
                m = r.choice(["M-2001", "M-2002", "M-2002", "M-3001", "M-3001"])
                q = r.randint(1, 4)
                net = price[m] * q if price[m] else r.randrange(20_000, 900_000)
                plan.append((day, c, [(m, q, net)], False))
            if r.random() < 0.35:
                plan.append((first + timedelta(days=r.randrange((end - first).days)), c, [("M-2002", 1, r.randrange(15_000, 160_000))], True))
        plan.sort(key=lambda p: (p[0], p[1].kunnr))
        number = {"1000": 90001000, "2000": 91001000}
        credit = {"1000": 95000100, "2000": 96000100}
        terms = {c.kunnr: r.choice([(0, 0, 30), (0, 0, 30), (0, 0, 45), (0, 0, 14), (10, 200, 30), (14, 300, 45)]) for c in self.customers}
        self.vbrk, self.vbrp = [], []
        for day, c, rows, is_credit in plan:
            seq = credit if is_credit else number
            seq[c.company] += 1
            no = str(seq[c.company])
            home = "DE" if c.company == "1000" else "GB"
            net = sum(x[2] for x in rows)
            vat = round(net * (19 if home == "DE" else 20) / 100) if c.country == home else 0
            cur = "USD" if c.country == "US" else dict((x[0], x[2]) for x in COMPANIES)[c.company]
            d, bp, nd = (0, 0, 0) if is_credit else terms[c.kunnr]
            po = f"PO-{r.randrange(10000, 99999)}" if not is_credit and r.random() < 0.6 else None
            order = None
            if not is_credit:
                order = f"SO-{len(self.orders) + 50001}"
                self.orders.append((order, c, po, day, net + vat, cur, rows))
            it = Item(c.company, f"{18_00000000 + len(self.items) + 1:010d}", day.year, c, no, cur,
                      -(net + vat) if is_credit else net + vat, day, d, bp, nd, [x[0] for x in rows], po)
            self.items.append(it)
            c.items.append(it)
            self.vbrk.append((no, c.company, day.isoformat(), c.kunnr, cur, net, vat, order or ""))
            for i, (m, q, amt) in enumerate(rows, 1):
                self.vbrp.append((no, i * 10, m, q, amt))

    # --------------------------------------------------------------- payments
    def open(self, c: Customer, day: date, credit: bool = False) -> list[Item]:
        return [i for i in c.items if i.free and i.posted < day and (i.amount < 0) == credit]

    def _payments(self) -> None:
        r = self.rng
        mix = HARD_MIX if self.hard else MIX
        names, weights = list(mix), list(mix.values())
        day, made = START, 0
        while made < self.days:
            if day.weekday() < 5:
                made += 1
                for co, *_ in COMPANIES:
                    self.lines[(co, day)] = []
                todo = self.per_day
                while todo:
                    scenario = r.choices(names, weights)[0]
                    if getattr(self, "s_" + scenario)(day, scenario):
                        todo -= 1
                for co, *_ in COMPANIES:
                    for _ in range(r.randint(1, 4)):      # outgoing noise
                        self._line(co, day, r.randrange(5_000, 2_000_000), r.choice(["OFFICE RENT", "PAYROLL", "SUPPLIER RUN", "BANK CHARGES"]), None, "OUTGOING", direction="DBIT")
                    r.shuffle(self.lines[(co, day)])
            day += timedelta(days=1)

    def _line(self, company, day, amount, name, account, text, direction="CRDT", currency=None, booked=None) -> dict:
        home = dict((c[0], c[2]) for c in COMPANIES)[company]
        self.n = getattr(self, "n", 0) + 1
        line = dict(id=f"BK{day:%y%m%d}{self.n:06d}", company=company, day=day, amount=amount,
                    currency=currency or home, booked=booked or amount, booked_currency=home,
                    name=name[:70], account=account, text=text[:140], direction=direction)
        self.lines[(company, day)].append(line)
        return line

    def _answer(self, line, scenario, rows, outcome="CUSTOMER") -> bool:
        """rows: (customer, item or None, cash, writeoff, reason)"""
        for c, it, cash, wo, why in rows or [(None, None, 0, 0, "")]:
            self.answers.append((line["id"], scenario, outcome, c.kunnr if c else "", it.id if it else "", cash, wo, why))
        return True

    def _shown_name(self, c: Customer) -> str:
        r, n = self.rng, ascii_bank(c.name)
        roll = r.random()
        if roll < 0.15:
            n = n.rsplit(" ", 1)[0]                       # legal form dropped
        elif roll < 0.25:
            n = n[:18].strip()                            # truncated by the bank
        elif roll < 0.33:
            i = r.randrange(1, len(n) - 1)
            n = n[:i] + n[i + 1:]                         # typing error
        return n

    def _shuffled(self, day, need=1, credit=0, where=lambda c: True):
        cs = [c for c in self.customers if where(c) and len(self.open(c, day)) >= need and len(self.open(c, day, True)) >= credit]
        return self.rng.choice(cs) if cs else None

    def _pick(self, c, day, n) -> list[Item]:
        """Mostly oldest first, sometimes not. Real customers are not FIFO machines."""
        pool = sorted(self.open(c, day), key=lambda i: (i.due, i.number))
        if self.rng.random() < 0.7:
            return pool[:n]
        return self.rng.sample(pool, n)

    def _take(self, items):
        for i in items:
            i.free = False

    def _ref_text(self, items) -> str:
        r, nos = self.rng, [i.number for i in items]
        if len(nos) > 1 and r.random() < 0.3 and len({n[:5] for n in nos}) == 1:
            body = nos[0] + "".join("/" + n[-3:] for n in nos[1:])        # 90001234/240/251
        else:
            body = r.choice([", ", " ", "/", "+", " UND "]).join(nos)
        if r.random() < 0.06:
            body = body.replace(nos[0], nos[0][:4] + " " + nos[0][4:], 1)  # line break inside number
        head = r.choice(["INV ", "RE-NR ", "RECHNUNG ", "Invoice no. ", "FACTURE N ", "Payment for ", "", "RG."])
        tail = r.choice(["", "", "", f" VOM {items[0].posted:%d.%m.%Y}", f" KD-NR {r.randrange(10**7, 9 * 10**7)}", " THANK YOU", f" EREF {r.randrange(10**11, 10**12)}"])
        return head + body + tail

    def _vague(self) -> str:
        return self.rng.choice(["PAYMENT", "", "Rechnung", "MONTHLY PAYMENT", "SAMMELUEBERWEISUNG", f"TRANSFER {self.rng.randrange(10**5, 10**6)}", "as agreed", "NOTPROVIDED"])

    def _pay(self, day, scenario, payer, items, text, *, name=None, account="own", short=0, rows=None, extra=0):
        self._take(items)
        total = sum(i.amount for i in items) - short + extra
        if total <= 0:
            return False
        line = self._line(items[0].company, day, total, name or self._shown_name(payer),
                          payer.account if account == "own" else account, text)
        rows = rows or [(i.customer, i, i.amount, 0, "") for i in items]
        self._answer(line, scenario, rows)
        self.sent.append((line, items[0].customer, scenario))
        return True

    # Each s_ method creates one payment, or returns False if nothing suitable is open.
    not_us = staticmethod(lambda c: c.country != "US")

    def s_clean_reference(self, day, s):
        c = self._shuffled(day, 1, where=self.not_us)
        if not c: return False
        it = self._pick(c, day, 1)
        return self._pay(day, s, c, it, self._ref_text(it))

    def s_known_account_no_reference(self, day, s):
        c = self._shuffled(day, 1, where=lambda c: self.not_us(c) and c.registered)
        if not c: return False
        return self._pay(day, s, c, self._pick(c, day, 1), self._vague())

    def s_batch_with_references(self, day, s):
        n = self.rng.choice([2, 2, 3, 4, 5])
        c = self._shuffled(day, n, where=self.not_us)
        if not c: return False
        it = self._pick(c, day, n)
        return self._pay(day, s, c, it, self._ref_text(it))

    def s_batch_no_reference(self, day, s):
        n = self.rng.choice([2, 2, 3, 4])
        c = self._shuffled(day, n, where=self.not_us)
        if not c: return False
        return self._pay(day, s, c, self._pick(c, day, n), self._vague())

    def s_po_number_only(self, day, s):
        cs = [i for c in self.customers if self.not_us(c) for i in self.open(c, day) if i.po]
        if not cs: return False
        it = self.rng.choice(cs)
        return self._pay(day, s, it.customer, [it], self.rng.choice(["{}", "YOUR ORDER {}", "Bestellung {}"]).format(it.po))

    def s_typo_in_reference(self, day, s):
        r, c = self.rng, self._shuffled(day, 1, where=self.not_us)
        if not c: return False
        it = self._pick(c, day, 1)
        n, i = it[0].number, r.randrange(3, 7)
        bad = r.choice([n[:i] + n[i + 1:], n[:i] + n[i + 1] + n[i] + n[i + 2:], n[:i] + str((int(n[i]) + r.randint(1, 9)) % 10) + n[i + 1:]])
        return self._pay(day, s, c, it, f"INV {bad}")

    def _group_payment(self, day, s, with_ref):
        subs = [c for c in self.customers if c.group and not c.is_parent and self.not_us(c) and self.open(c, day)]
        if not subs: return False
        c = self.rng.choice(subs)
        parent = next(p for p in self.customers if p.group == c.group and p.is_parent)
        it = self._pick(c, day, 1)
        return self._pay(day, s, parent, it, self._ref_text(it) if with_ref else self._vague())

    def s_group_company_pays_with_reference(self, day, s): return self._group_payment(day, s, True)
    def s_group_company_pays_no_reference(self, day, s): return self._group_payment(day, s, False)

    def _new_account(self, day, s, with_ref):
        # Half of the time it is a customer who already did this before.
        r = self.rng
        known = r.random() < 0.5
        c = self._shuffled(day, 1, where=lambda c: self.not_us(c) and bool(c.other_payer) == known)
        if not c: return False
        it = self._pick(c, day, 1)
        if not c.other_payer:                             # a second payer nobody told us about, stable from then on
            name = ascii_bank(c.trade) if c.trade else r.choice([self._shown_name(c), ascii_bank(r.choice(_A) + r.choice(_B) + " SHARED SERVICES")])
            c.other_payer = (name, make_iban(r, c.country) if r.random() < 0.8 else None)
        return self._pay(day, s, c, it, self._ref_text(it) if with_ref else self._vague(), name=c.other_payer[0], account=c.other_payer[1])

    def s_new_account_with_reference(self, day, s): return self._new_account(day, s, True)
    def s_new_account_no_reference(self, day, s): return self._new_account(day, s, False)

    def s_bank_fee_deducted(self, day, s):
        r, c = self.rng, self._shuffled(day, 1, where=self.not_us)
        if not c: return False
        it, fee = self._pick(c, day, 1), r.choice([500, 750, 1000, 1250, 1500, 2000])
        return self._pay(day, s, c, it, self._ref_text(it), short=fee, rows=[(c, it[0], it[0].amount - fee, fee, "BANK_FEE")])

    def s_cash_discount(self, day, s):
        r = self.rng
        pool = [i for c in self.customers if self.not_us(c) for i in self.open(c, day) if i.disc_bp]
        late = r.random() < 0.3                           # takes the discount after the window closed
        pool = [i for i in pool if (day > i.posted + timedelta(days=i.disc_days)) == late]
        if not pool: return False
        it = r.choice(pool)
        cut = (it.amount * it.disc_bp + 5000) // 10000
        rows = [(it.customer, it, it.amount - cut, 0 if late else cut, "" if late else "CASH_DISCOUNT")]
        return self._pay(day, s, it.customer, [it], self._ref_text([it]), short=cut, rows=rows)

    def s_partial_payment(self, day, s):
        r, c = self.rng, self._shuffled(day, 1, where=self.not_us)
        if not c: return False
        it = self._pick(c, day, 1)
        paid = it[0].amount * r.choice([25, 40, 50, 60, 75]) // 100
        return self._pay(day, s, c, it, self._ref_text(it), short=it[0].amount - paid, rows=[(c, it[0], paid, 0, "")])

    def s_overpayment(self, day, s):
        r, c = self.rng, self._shuffled(day, 1, where=self.not_us)
        if not c: return False
        it, more = self._pick(c, day, 1), r.randrange(500, 90_000)
        return self._pay(day, s, c, it, self._ref_text(it), extra=more, rows=[(c, it[0], it[0].amount, 0, ""), (c, None, more, 0, "")])

    def s_credit_memo_netted(self, day, s):
        r = self.rng
        c = self._shuffled(day, 1, 1, where=self.not_us)
        if not c: return False
        cm = r.choice(self.open(c, day, True))
        inv = [i for i in self.open(c, day) if i.amount > -cm.amount]
        if not inv: return False
        items = [r.choice(inv), cm]
        text = r.choice([self._ref_text(items), f"INV {items[0].number} LESS CREDIT {cm.number}", self._ref_text(items[:1])])
        return self._pay(day, s, c, items, text)

    def s_duplicate_payment(self, day, s):
        old = [x for x in self.sent if timedelta(0) < day - x[0]["day"] < timedelta(days=12) and x[2] == "clean_reference"]
        if not old: return False
        src, c, _ = self.rng.choice(old)
        line = self._line(src["company"], day, src["amount"], src["name"], src["account"], src["text"])
        return self._answer(line, s, [(c, None, src["amount"], 0, "")])

    def s_same_amount_many_customers(self, day, s):
        by: dict = {}
        for c in self.customers:
            if self.not_us(c):
                for i in self.open(c, day):
                    by.setdefault((i.company, i.amount), {}).setdefault(c.kunnr, i)
        groups = [list(v.values()) for v in by.values() if len(v) >= 3]
        if not groups: return False
        it = self.rng.choice(self.rng.choice(groups))
        return self._pay(day, s, it.customer, [it], self._vague(), name=self.rng.choice(["ACCOUNTS PAYABLE", "TREASURY CENTER", "PAYMENTS EUROPE"]),
                         account=make_iban(self.rng, it.customer.country))

    def s_wrong_reference(self, day, s):
        """Pays own invoice but quotes somebody else's, for the same amount if possible."""
        r, c = self.rng, self._shuffled(day, 1, where=self.not_us)
        if not c: return False
        it = self._pick(c, day, 1)[0]
        others = [i for i in self.items if i.free and i.customer is not c and i.company == it.company and 0 < i.amount and i.posted < day
                  and not (c.group and i.customer.group == c.group)]
        if not others: return False
        same = [i for i in others if i.amount == it.amount]
        return self._pay(day, s, c, [it], self._ref_text([r.choice(same or others)]))

    def s_collector_pays_for_many(self, day, s):
        r = self.rng
        co = r.choice(COMPANIES)[0]
        cs = [c for c in self.customers if c.company == co and self.not_us(c) and self.open(c, day)]
        if len(cs) < 4: return False
        items = [self._pick(c, day, 1)[0] for c in r.sample(cs, r.randint(3, 4))]
        fake = Customer("", "Finbridge Collect", "NL", co, self.__dict__.setdefault("collector", make_iban(r, "NL")))
        return self._pay(day, s, fake, items, "SETTLEMENT " + " ".join(i.number for i in items), name="FINBRIDGE COLLECT BV")

    def s_prepayment(self, day, s):
        r = self.rng
        c = r.choice([c for c in self.customers if self.not_us(c)])
        amount = r.randrange(100_000, 900_000)
        line = self._line(c.company, day, amount, self._shown_name(c), c.account, r.choice(["ADVANCE PAYMENT", "ANZAHLUNG", "DEPOSIT Q1"]))
        return self._answer(line, s, [(c, None, amount, 0, "")])

    def s_foreign_currency(self, day, s):
        r, c = self.rng, self._shuffled(day, 1, where=lambda c: c.country == "US")
        if not c: return False
        it = self._pick(c, day, 1)[0]
        self._take([it])
        line = self._line(it.company, day, it.amount, self._shown_name(c), c.account, self._ref_text([it]),
                          currency="USD", booked=round(it.amount * ECB_USD_EUR[day] * (1 - r.uniform(0.002, 0.012))))  # the bank's margin
        return self._answer(line, s, [(c, it, it.amount, 0, "")])

    def s_product_name_only(self, day, s):
        names = {p[0]: p[2] for p in PRODUCTS}
        pool = [i for c in self.customers if self.not_us(c) for i in self.open(c, day) if len(i.products) == 1]
        if not pool: return False
        it = self.rng.choice(pool)
        return self._pay(day, s, it.customer, [it], f"{names[it.products[0]]} {it.posted:%B}")

    def s_not_a_customer(self, day, s):
        r = self.rng
        name, text = r.choice([("FINANZAMT KOELN-NORD", "UST-ERSTATTUNG 09/2026"), ("INTEREST SETTLEMENT", "CREDIT INTEREST Q3"),
                               ("NORDLICHT INSURANCE AG", f"CLAIM {r.randrange(10**6, 10**7)}"), ("TOOLWORKS SUPPLY", "REFUND CREDIT NOTE CN-8812"),
                               ("HMRC VAT", "VAT REPAYMENT"), ("CITY OFFICE LETTINGS", "RETURN OF DEPOSIT")])
        co = r.choice(COMPANIES)[0]
        amount = r.choice([r.randrange(1_000, 700_000), 296_310, 249_000])  # sometimes equals a real invoice
        return self._answer(self._line(co, day, amount, name, make_iban(r, "DE"), text), s, [], "NOT_CUSTOMER")


# -------------------------------------------------------------------- writing
def _csv(path: Path, header: str, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(header.split())
        w.writerows(rows)


def _money(v: int) -> str:
    return f"{v // 100}.{v % 100:02d}"


def camt053(company: str, iban: str, currency: str, day: date, opening: int, lines: list[dict]) -> tuple[str, int]:
    closing = opening + sum(l["booked"] if l["direction"] == "CRDT" else -l["booked"] for l in lines)

    def bal(code, v):
        return (f"<Bal><Tp><CdOrPrtry><Cd>{code}</Cd></CdOrPrtry></Tp><Amt Ccy=\"{currency}\">{_money(abs(v))}</Amt>"
                f"<CdtDbtInd>{'CRDT' if v >= 0 else 'DBIT'}</CdtDbtInd><Dt><Dt>{day}</Dt></Dt></Bal>")

    out = ['<?xml version="1.0" encoding="UTF-8"?>',
           '<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02"><BkToCstmrStmt>',
           f"<GrpHdr><MsgId>MSG-{company}-{day:%Y%m%d}</MsgId><CreDtTm>{day}T22:00:00</CreDtTm></GrpHdr>",
           f"<Stmt><Id>ST-{company}-{day:%Y%m%d}</Id><CreDtTm>{day}T22:00:00</CreDtTm>",
           f'<Acct><Id><IBAN>{iban}</IBAN></Id><Ccy>{currency}</Ccy></Acct>', bal("OPBD", opening), bal("CLBD", closing)]
    for l in lines:
        acct = ""
        if l["account"]:
            tag = f"<IBAN>{l['account']}</IBAN>" if l["account"][:2].isalpha() else f"<Othr><Id>{l['account']}</Id></Othr>"
            acct = f"<DbtrAcct><Id>{tag}</Id></DbtrAcct>"
        who = "Dbtr" if l["direction"] == "CRDT" else "Cdtr"
        fx = f'<AmtDtls><InstdAmt><Amt Ccy="{l["currency"]}">{_money(l["amount"])}</Amt></InstdAmt></AmtDtls>' if l["currency"] != currency else ""
        out.append(f'<Ntry><Amt Ccy="{currency}">{_money(l["booked"])}</Amt><CdtDbtInd>{l["direction"]}</CdtDbtInd><Sts>BOOK</Sts>'
                   f'<BookgDt><Dt>{day}</Dt></BookgDt><ValDt><Dt>{day}</Dt></ValDt><AcctSvcrRef>{l["id"]}</AcctSvcrRef>'
                   f'<BkTxCd><Domn><Cd>PMNT</Cd><Fmly><Cd>{"RCDT" if who == "Dbtr" else "ICDT"}</Cd><SubFmlyCd>ESCT</SubFmlyCd></Fmly></Domn></BkTxCd>'
                   f'<NtryDtls><TxDtls>{fx}<RltdPties><{who}><Nm>{escape(l["name"])}</Nm></{who}>{acct}</RltdPties>'
                   f'<RmtInf><Ustrd>{escape(l["text"])}</Ustrd></RmtInf></TxDtls></NtryDtls></Ntry>')
    out.append("</Stmt></BkToCstmrStmt></Document>\n")
    return "\n".join(out), closing


def generate(out: Path, seed: int = 7, days: int = 44, per_day: int = 30, customers: int = 160, hard: bool = False) -> None:
    w = World(seed, days, per_day, customers, hard)
    r = random.Random(seed + 10_000)                      # separate stream for master data gaps
    for sub in ("erp", "crm", "bank", "answer_key"):
        shutil.rmtree(out / sub, ignore_errors=True)
    erp, crm, bank = out / "erp", out / "crm", out / "bank"

    _csv(erp / "t001.csv", "bukrs butxt waers", COMPANIES)
    _csv(erp / "t012k.csv", "bukrs hbkid iban waers", [(c[0], "MAIN", w.house[c[0]], c[2]) for c in COMPANIES])
    vat = {c.kunnr: f"{c.country}{r.randrange(10**8, 10**9)}" for c in w.customers}
    _csv(erp / "kna1.csv", "kunnr name1 ort01 land1 stceg",
         [(c.kunnr, c.name, _CITY[c.country], c.country, vat[c.kunnr] if r.random() < 0.85 else "") for c in w.customers])
    parent = {c.group: c for c in w.customers if c.is_parent}
    _csv(erp / "knb1.csv", "kunnr bukrs knrzb",
         [(c.kunnr, c.company, parent[c.group].kunnr if c.group and not c.is_parent and r.random() < 0.35 else "") for c in w.customers])
    _csv(erp / "knbk.csv", "kunnr iban koinh", [(c.kunnr, c.account, c.name) for c in w.customers if c.registered])
    _csv(erp / "mara.csv", "matnr maktx", [p[:2] for p in PRODUCTS])
    _csv(erp / "vbrk.csv", "vbeln bukrs fkdat kunrg waerk netwr mwsbk zuonr", w.vbrk)
    _csv(erp / "vbrp.csv", "vbeln posnr matnr fkimg netwr", w.vbrp)
    _csv(erp / "bsid.csv", "bukrs belnr gjahr buzei kunnr blart shkzg bldat budat waers wrbtr xblnr zfbdt zbd1t zbd1p zbd3t",
         [(i.company, i.belnr, i.year, 1, i.customer.kunnr, "DG" if i.amount < 0 else "RV", "H" if i.amount < 0 else "S",
           i.posted, i.posted, i.currency, abs(i.amount), i.number, i.posted, i.disc_days, i.disc_bp, i.net_days) for i in w.items])

    sf = {c.kunnr: f"001{n:012d}AAA" for n, c in enumerate(w.customers, 1)}
    accounts = []
    for c in w.customers:
        name = c.name if r.random() < 0.7 else c.name.rsplit(" ", 1)[0]
        boss = sf[parent[c.group].kunnr] if c.group and not c.is_parent and r.random() < 0.88 else ""
        trade = c.trade if c.trade and r.random() < 0.6 else ""
        accounts.append((sf[c.kunnr], name, trade, boss, c.country, vat[c.kunnr] if r.random() < 0.8 else "", c.kunnr if r.random() < 0.8 else ""))
    _csv(crm / "account.csv", "id name tradestyle parent_id billing_country vat_id erp_customer_number", accounts)
    people = ["Alex Marin", "Dana Weiss", "Noa Keller", "Sam Orly", "Kim Hartog", "Lea Brandt"]
    _csv(crm / "contact.csv", "id account_id name email role",
         [(f"003{n:012d}AAA", sf[c.kunnr], r.choice(people), f"ap@{c.name.split()[0].lower()}{n}.example", "Accounts Payable") for n, c in enumerate(w.customers, 1)])
    pid = {p[0]: f"01t{n:012d}AAA" for n, p in enumerate(PRODUCTS, 1)}
    _csv(crm / "product.csv", "id product_code name sap_material", [(pid[p[0]], p[2].upper().replace(" ", "-"), p[2], p[0]) for p in PRODUCTS])
    oid = {o[0]: f"801{n:012d}AAA" for n, o in enumerate(w.orders, 1)}
    _csv(crm / "order.csv", "id order_number account_id po_number effective_date total_amount currency",
         [(oid[o[0]], o[0], sf[o[1].kunnr], o[2] or "", o[3], o[4], o[5]) for o in w.orders])
    _csv(crm / "order_item.csv", "order_id line product_id quantity amount",
         [(oid[o[0]], n, pid[m], q, a) for o in w.orders for n, (m, q, a) in enumerate(o[6], 1)])

    bank.mkdir(parents=True, exist_ok=True)
    balance = {"1000": 184_220_511, "2000": 73_901_277}
    cur = {c[0]: c[2] for c in COMPANIES}
    for (co, day), lines in sorted(w.lines.items(), key=lambda x: (x[0][1], x[0][0])):
        xml, balance[co] = camt053(co, w.house[co], cur[co], day, balance[co], lines)
        (bank / f"camt053_{co}_{day:%Y%m%d}.xml").write_text(xml, encoding="utf-8")
    _csv(out / "fx" / "ecb.csv", "day base quote rate", [(d, "USD", "EUR", v) for d, v in ECB_USD_EUR.items()])
    _csv(out / "answer_key" / "answers.csv", "line_id scenario outcome kunnr item_id cash writeoff reason", w.answers)
