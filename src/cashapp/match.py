"""Turn one bank line into ranked proposals, then decide if the best one is safe to post.

Two separate jobs on purpose:
  * `propose` ranks. It uses a score, and a score may be wrong.
  * `decide` gates. It uses explicit rules an auditor can read, and never looks at the score.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from .book import Book, Item
from .text import References, read_references

REGISTERED, GROUP, NAME, UNKNOWN, CONFLICT = "REGISTERED", "GROUP", "NAME", "UNKNOWN", "CONFLICT"
_RANK = [REGISTERED, GROUP, NAME, UNKNOWN, CONFLICT]


@dataclass(frozen=True)
class Line:
    id: str
    company: str
    day: date
    amount: int
    currency: str
    booked: int
    booked_currency: str
    name: str
    account: str | None
    text: str


@dataclass(frozen=True)
class Row:
    """One posting. item None means cash on account."""
    customer: str
    item: str | None
    cash: int
    writeoff: int = 0
    reason: str | None = None


@dataclass
class Proposal:
    rows: list[Row]
    refs: str            # ALL, PLUS (quoted items plus a unique remainder), TYPO, NONE
    fit: str             # EXACT, DISCOUNT, FEE, PARTIAL, OVER, ON_ACCOUNT
    identity: str
    unique: bool = True
    why: list[str] = field(default_factory=list)
    score: int = 0
    matched_by: str = "ACCOUNT"      # ID, ACCOUNT or MEMORY

    @property
    def items(self) -> list[str]:
        return [r.item for r in self.rows if r.item]

    def as_dict(self) -> dict:
        return {"rows": [vars(r) for r in self.rows], "refs": self.refs, "fit": self.fit, "identity": self.identity,
                "unique": self.unique, "why": self.why, "score": self.score, "matched_by": self.matched_by}


# ---------------------------------------------------------------- who paid?
class Identity:
    """What we know about the payer, before looking at any amount."""

    def __init__(self, book: Book, line: Line):
        self.book, self.account = book, line.account
        self.registered = set(book.accounts.get(line.account, ())) if line.account else set()
        scores = book.matcher.scores(line.name)
        good = {c: s for c, s in scores.items() if s >= book.policy.name_threshold}
        best = max(good.values(), default=0.0)
        self.named = {c for c, s in good.items() if s >= best - 0.05}
        self.scores = scores
        self.payers = self.registered or self.named
        self.group = {g for p in self.payers for g in book.group_of(p)} - self.payers

    def of(self, customer: str) -> str:
        if customer in self.registered:
            return REGISTERED
        if customer in self.group:
            return GROUP
        if self.payers and customer not in self.payers:
            return CONFLICT                       # we know who this is, and it is somebody else
        return NAME if customer in self.named else UNKNOWN

    def remembered(self, customers: set[str]) -> list[str]:
        """Would we have known this payer without last month's decisions?"""
        memory = {c: m for (iban, c), m in self.book.memory.items() if iban == self.account}
        if not memory or (self.registered - set(memory)):
            return []
        return [f"{who} confirmed on {on} that this bank account pays for {self.book.names[c]}" for c, (who, on) in sorted(memory.items()) if c in customers or not customers & set(memory)][:2]

    def weakest(self, customers: set[str]) -> str:
        return max((self.of(c) for c in customers), key=_RANK.index)


# ------------------------------------------------------- what was paid?
def fit(items: list[Item], line: Line, fee_tolerance: int) -> tuple[str, list[Row]] | None:
    """Explain the paid amount with this set of items, or return None."""
    diff = sum(i.open for i in items) - line.amount
    if diff == 0:
        return "EXACT", [Row(i.customer, i.id, i.open) for i in items]
    cuts = {i.id: i.discount(line.day) for i in items}
    if diff > 0 and sum(cuts.values()) == diff:
        return "DISCOUNT", [Row(i.customer, i.id, i.open - cuts[i.id], cuts[i.id], "CASH_DISCOUNT" if cuts[i.id] else None) for i in items]
    biggest = max(items, key=lambda i: i.open)
    late = sum((i.amount * i.discount_bp + 5000) // 10000 for i in items if i.kind == "INVOICE") == diff
    if not late and 0 < diff <= fee_tolerance and biggest.open > diff:
        return "FEE", [Row(i.customer, i.id, i.open - (diff if i is biggest else 0), diff if i is biggest else 0,
                           "BANK_FEE" if i is biggest else None) for i in items]
    if diff < 0:
        rows = [Row(i.customer, i.id, i.open) for i in items]
        return "OVER", rows + [Row(biggest.customer, None, -diff)]
    rows, left = [], line.amount                  # short: credits first, then oldest due
    for i in sorted(items, key=lambda i: (i.open > 0, i.due, i.number)):
        take = min(i.open, left)
        if take:
            rows.append(Row(i.customer, i.id, take))
            left -= take
    return ("PARTIAL", rows) if left == 0 else None


def exact_sets(items: list[Item], target: int, day: date, limit: int = 6, max_size: int = 6, budget: int = 400_000) -> tuple[list[tuple[Item, ...]], bool]:
    """All sets of items whose open amounts (net of allowed discount) add up to target.

    Returns (sets, complete). complete is False if we stopped early, in which case
    nobody may claim a set is the only one. Meet in the middle, so 25 items stay fast.
    """
    opts = [[(i, i.open)] + ([(i, i.open - d)] if (d := i.discount(day)) else []) for i in items]
    half = len(opts) // 2
    work = 0

    def sums(part):
        nonlocal work
        acc: list[tuple[int, tuple[Item, ...]]] = [(0, ())]
        for choices in part:
            new = [(s + v, t + (i,)) for s, t in acc if len(t) < max_size for i, v in choices]
            work += len(new)
            acc += new
            if work > budget:
                return acc, False
        return acc, True

    left, ok1 = sums(opts[:half])
    right, ok2 = sums(opts[half:])
    index: dict[int, list[tuple[Item, ...]]] = {}
    for s, t in left:
        index.setdefault(s, []).append(t)
    found: dict[frozenset[str], tuple[Item, ...]] = {}
    for s, t in right:
        for u in index.get(target - s, ()):
            c = u + t
            if c and len(c) <= max_size:
                found.setdefault(frozenset(i.id for i in c), c)
                if len(found) > 200:
                    ok2 = False
                    break
        if len(found) > 200:
            break
    best = sorted(found.values(), key=lambda c: (len(c), sorted((i.due, i.number) for i in c)))
    return best[:limit], ok1 and ok2 and len(found) <= limit


# ------------------------------------------------------------- proposals
def propose(book: Book, line: Line) -> tuple[list[Proposal], References, list[str]]:
    p = book.policy
    who = Identity(book, line)
    live = {i.number: i for i in book.items.values() if i.company == line.company and i.currency == line.currency and i.posted <= line.day}
    refs = read_references(line.text, set(live), {i.po for i in live.values() if i.po})
    quoted = [live[n] for n in refs.exact] + [i for po in refs.po for i in book.by_po[(line.company, po)] if i.number in live]
    quoted = list({i.id: i for i in quoted}.values())
    paid_already = [i for i in quoted if i.open == 0]
    quoted = [i for i in quoted if i.open]
    flags: list[str] = []
    out: list[Proposal] = []

    def pool(customers: set[str]) -> list[Item]:
        return [i for c in sorted(customers) for i in book.by_customer[c] if i.open and i.number in live]

    if paid_already:
        flags.append("Quotes " + ", ".join(i.number for i in paid_already) + ", which is already paid. Possible duplicate payment.")
    elsewhere = [n for n in read_references(line.text, book.numbers[line.company] - set(live), set()).exact]
    if elsewhere:
        flags.append("Quotes " + ", ".join(elsewhere) + ", which is not an open invoice in this currency and period")
    if refs.unresolved:
        flags.append("Part of the reference could not be read: " + ", ".join(refs.unresolved))

    strangers = {i.customer for i in quoted} - who.payers - who.group
    if quoted and strangers and who.payers:
        flags.append("Quotes an invoice of another customer: " + ", ".join(sorted(book.names[c] for c in strangers)[:3]))
    elif quoted and quoted[0].discount_bp and len(quoted) == 1 and quoted[0].open - line.amount == (quoted[0].amount * quoted[0].discount_bp + 5000) // 10000 and line.day > quoted[0].discount_until:
        flags.append(f"Took the cash discount after it expired on {quoted[0].discount_until}")
    if line.currency != line.booked_currency:
        flags.append(_fx_note(book, line))

    # 1. The payer told us what they are paying.
    if quoted:
        owners = {i.customer for i in quoted}
        ident = who.weakest(owners)
        res = fit(quoted, line, p.fee_tolerance)
        if res:
            out.append(Proposal(res[1], "ALL", res[0], ident, not refs.unresolved, ["Quotes " + ", ".join(i.number for i in quoted)]))
        if not res or res[0] in ("PARTIAL", "OVER", "FEE"):    # do other open items of the same customer close the gap?
            rest = [i for i in pool(owners) if i not in quoted]
            gap = line.amount - sum(i.open for i in quoted)
            sets, complete = exact_sets(rest, gap, line.day, max_size=3)
            for s in sets[:3]:
                rows = _rows(quoted + list(s), line)
                if rows:
                    out.append(Proposal(rows, "PLUS", "EXACT", ident, complete and len(sets) == 1,
                                        ["Quotes " + ", ".join(i.number for i in quoted), "Closes exactly together with " + ", ".join(i.number for i in s)]))

    # 2. No usable reference: the payer and the amount have to speak.
    linked = who.payers | who.group
    if not quoted and refs.near:
        near = [live[n] for n in sorted(refs.near) if live[n].open and live[n].customer in linked]
        hits = [(i, r) for i in near if (r := fit([i], line, 0)) and r[0] in ("EXACT", "DISCOUNT")]
        for i, r in hits:
            out.append(Proposal(r[1], "TYPO", r[0], who.of(i.customer), len(hits) == 1, [f"Reference is one typo away from {i.number}"]))
    if linked:
        sets, complete = [], True
        for c in sorted(who.payers) + sorted(who.group):       # a bundle never mixes customers without a reference
            s, ok = exact_sets(pool({c}), line.amount, line.day)
            sets += s
            complete &= ok
        for s in sets[:12]:
            rows = _rows(list(s), line)
            if rows and not any(set(q.items) == {i.id for i in s} for q in out):
                f = "DISCOUNT" if any(r.writeoff for r in rows) else "EXACT"
                out.append(Proposal(rows, "NONE", f, who.of(s[0].customer), complete and len(sets) == 1, ["Amount equals open items to the cent"]))
        # Without an ID, make sure no sister company owes the same amount. CRM group links are
        # often missing, so a shared family name is enough to ask a person.
        for q in out:
            if q.refs == "NONE":
                owner = q.rows[0].customer
                rivals = sorted({i.customer for i in live.values() if i.open == line.amount and i.customer != owner and book.matcher.related(line.name, i.customer)})
                if rivals:
                    q.unique = False
                    q.why.append("Same amount is also open at " + ", ".join(book.names[c] for c in rivals[:2]))
        # Identified customer, nothing fits: offer to park the cash on their account.
        if len(who.payers) == 1:
            c = next(iter(who.payers))
            out.append(Proposal([Row(c, None, line.amount)], "NONE", "ON_ACCOUNT", who.of(c), True, ["Known payer, but no open item explains the amount"]))

    # 3. Last resort: anybody with exactly this amount open. Only ever a hint for a person.
    if not out:
        same = [i for i in live.values() if i.open == line.amount]
        for i in sorted(same, key=lambda i: (i.due, i.number))[:5]:
            out.append(Proposal([Row(i.customer, i.id, i.open)], "NONE", "EXACT", UNKNOWN, len(same) == 1, [f"{len(same)} customer invoice(s) have exactly this amount open"]))

    text = line.text.upper()
    for q in out:
        named = [n for i in q.items for n in book.product_names[book.items[i].number] if n in text]
        if named:
            q.why.append("Payment text names the product: " + named[0].title())
        q.why += _identity_reason(book, who, line, q)
        q.score = _score(q, bool(named), flags)
        q.matched_by = "ID" if q.refs != "NONE" else "MEMORY" if who.remembered({r.customer for r in q.rows}) else "ACCOUNT"
    out.sort(key=lambda q: (-q.score, len(q.items), [book.items[i].due for i in q.items], q.items))
    return out[:5], refs, flags


def _rows(items: list[Item], line: Line) -> list[Row] | None:
    """Rows for a set found by exact_sets: some items may be net of discount. None if two readings are possible."""
    need = sum(i.open for i in items) - line.amount
    if need == 0:
        return [Row(i.customer, i.id, i.open) for i in items]
    disc = [(i.id, i.discount(line.day)) for i in items if i.discount(line.day)]
    ways = [w for m in range(1, 1 << len(disc)) if sum(d for k, (_, d) in enumerate(disc) if m >> k & 1) == need
            for w in [{disc[k][0]: disc[k][1] for k in range(len(disc)) if m >> k & 1}]]
    if len(ways) != 1:
        return None
    return [Row(i.customer, i.id, i.open - ways[0].get(i.id, 0), ways[0].get(i.id, 0), "CASH_DISCOUNT" if i.id in ways[0] else None) for i in items]


def _identity_reason(book: Book, who: Identity, line: Line, q: Proposal) -> list[str]:
    owners = sorted({r.customer for r in q.rows})
    names = ", ".join(book.names[c] for c in owners[:3])
    payer = ", ".join(book.names[c] for c in sorted(who.payers)[:2])
    memory = ["Remembered: " + m for m in who.remembered(set(owners))] if q.identity in (REGISTERED, GROUP) else []
    if memory and q.identity == REGISTERED:
        return memory
    return memory + [{REGISTERED: f"Bank account is on file for {names}",
             GROUP: f"Payer is {payer}, which pays for {names} (group or alternative payer)",
             NAME: f"Payer name matches {names}, but this bank account is new",
             UNKNOWN: "Payer is not known to us",
             CONFLICT: f"Payer looks like {payer}, but the invoice belongs to {names}"}[q.identity]]


def _fx_note(book: Book, line: Line) -> str:
    note = f"Paid in {line.currency}, booked in {line.booked_currency}: exchange difference needs a person"
    rate, ecb = line.booked / line.amount, book.fx.get((line.day, line.currency, line.booked_currency))
    return note + (f". Bank rate {rate:.4f} against ECB {ecb:.4f} ({(rate / ecb - 1) * 100:+.1f}%)" if ecb else "")


def _score(q: Proposal, product: bool, flags: list[str]) -> int:
    s = {"ALL": 50, "PLUS": 40, "TYPO": 35, "NONE": 0}[q.refs]
    s += {REGISTERED: 30, GROUP: 25, NAME: 20, UNKNOWN: 5, CONFLICT: -30}[q.identity]
    s += {"EXACT": 20, "DISCOUNT": 18, "FEE": 14, "OVER": 6, "PARTIAL": 5, "ON_ACCOUNT": -10}[q.fit]
    if flags and q.fit == "ON_ACCOUNT" and any("already paid" in f for f in flags):
        s += 35
    return s + (8 if product else 0) - 2 * max(len(q.items) - 1, 0) - (0 if q.unique else 5)


# -------------------------------------------------------------- the gates
@dataclass
class Decision:
    auto: bool
    rule: str
    reasons: list[str]


def decide(book: Book, line: Line, proposals: list[Proposal], flags: list[str]) -> Decision:
    p = book.policy
    if not proposals:
        return Decision(False, "NO_CANDIDATE", ["Nothing in the ledger explains this payment"])
    q = proposals[0]
    stop = list(flags)
    if line.amount >= p.ceiling:
        stop.append(f"Amount is at or above the {p.ceiling // 100:,} limit for automatic posting")
    known = q.identity in (REGISTERED, GROUP, NAME)
    if p.require_identity and not known:
        stop.append("Payer is not proven to pay for this customer")
    if p.require_unique and not q.unique:
        stop.append("More than one combination of invoices explains this amount")
    if stop:
        return Decision(False, "BLOCKED", stop)

    exact = q.fit in ("EXACT", "DISCOUNT")
    if q.refs == "ALL" and (exact or q.fit == "FEE"):
        return Decision(True, "A1_REFERENCE", ["Quoted invoices, proven payer and amount all agree"])
    if q.refs == "TYPO" and exact:
        return Decision(True, "A2_TYPO", ["One typo in the reference, payer and amount settle it"])
    if q.refs == "PLUS" and exact:
        return Decision(True, "A3_REFERENCE_PLUS", ["Quoted items plus exactly one possible remainder"])
    if q.refs == "NONE" and exact and len(q.items) <= p.max_items_no_reference and \
            (q.identity == REGISTERED or (q.identity == GROUP and len(q.items) == 1) or not p.require_identity):
        return Decision(True, "A4_ACCOUNT_AND_AMOUNT", ["Known bank account and only one way to reach this amount"])
    if p.green_on_name_only and q.refs == "NONE" and exact and q.identity == NAME and len(q.items) == 1 and p.require_unique:
        return Decision(True, "A5_NAME_AND_AMOUNT", ["Payer name and exact amount point to one invoice"])
    why = {"PARTIAL": "Paid less than the quoted invoices", "OVER": "Paid more than the quoted invoices",
           "ON_ACCOUNT": "No open item explains the amount"}.get(q.fit, "Evidence is good but not enough to post without a person")
    return Decision(False, "JUDGEMENT", [why])
