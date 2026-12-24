"""Scoring against the answer key. The only module that opens it."""
from __future__ import annotations

import csv
import json
import os
import re
import tempfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from . import db, engine, ledger
from .book import Book, link_accounts
from .config import Policy
from .match import Row

HUMAN = "simulated.reviewer"


def load_key(data: Path) -> dict[str, dict]:
    key: dict[str, dict] = {}
    with (data / "answer_key" / "answers.csv").open(encoding="utf-8", newline="") as f:
        for r in csv.DictReader(f):
            k = key.setdefault(r["line_id"], {"scenario": r["scenario"], "outcome": r["outcome"], "rows": []})
            if r["kunnr"]:
                k["rows"].append(Row(r["kunnr"], r["item_id"] or None, int(r["cash"]), int(r["writeoff"]), r["reason"] or None))
    return key


def same(a: list[Row], b: list[Row]) -> bool:
    """Same customers, same items, same money, same write-offs. Nothing less counts as correct."""
    f = lambda rows: Counter((r.customer, r.item, r.cash, r.writeoff, r.reason if r.writeoff else None) for r in rows)
    return f(a) == f(b)


def _baselines(book: Book, ln) -> dict[str, list[Row] | None]:
    """What a simple script would post, on the same day with the same open items."""
    live = [i for i in book.items.values() if i.company == ln.company and i.currency == ln.currency and i.posted <= ln.day and i.open]
    same_amount = [i for i in live if i.open == ln.amount]
    num = {i.number: i for i in live}
    quoted = [num[n] for n in dict.fromkeys(re.findall(r"\d{8}", ln.text)) if n in num]
    rows = lambda items: [Row(i.customer, i.id, i.open) for i in items]
    return {"amount_only": rows(same_amount) if len(same_amount) == 1 else None,
            "quoted_number_and_amount": rows(quoted) if quoted and sum(i.open for i in quoted) == ln.amount else None}


def replay(data: Path, policy: Policy = Policy(), learn: bool = True, con=None, reviewer: str = HUMAN, leave_open: int = 0, load: bool = True) -> dict:
    """Feed statements day by day. After each day a simulated reviewer clears the queue using the key.

    leave_open: do not review the last N days, so a demo starts with a real queue."""
    con = con or db.create()
    if load:
        db.load_masters(con, data)
        link_accounts(con)
    key, book = load_key(data), Book(con, policy)
    per = defaultdict(Counter)
    base = {b: Counter() for b in ("amount_only", "quoted_number_and_amount")}
    days: dict[str, Counter] = {}
    wrong, stuck = [], 0
    files = defaultdict(list)
    for f in db.statement_files(data):
        files[f.stem[-8:]].append(f)
    for day, fs in sorted(files.items()):
        reviewed = day <= sorted(files)[-1 - leave_open]
        for f in fs:
            db.load_statement(con, f.read_bytes(), f.name)
        book.refresh()
        todo = engine.lines(con, "d.line_id IS NULL")
        for ln in todo:
            for b, rows in _baselines(book, ln).items():
                if rows:
                    base[b]["posted"] += 1
                    base[b]["wrong"] += not same(rows, key[ln.id]["rows"])
        engine.run(con, policy, book)
        today = days.setdefault(day, Counter())
        for ln in todo:
            k = key[ln.id]
            c = per[k["scenario"]]
            c["n"] += 1
            today["n"] += 1
            status = con.execute("SELECT status FROM line_decision WHERE line_id = %s", (ln.id,)).fetchone()["status"]
            props = [[Row(**r) for r in p["body"]["rows"]] for p in con.execute("SELECT body FROM proposal WHERE line_id = %s ORDER BY rank", (ln.id,))]
            if status == "AUTO_MATCHED":
                c["auto"] += 1
                today["auto"] += 1
                by = con.execute("SELECT matched_by FROM line_decision WHERE line_id = %s", (ln.id,)).fetchone()["matched_by"]
                today["by_" + by] += 1
                c["by_" + by] += 1
                if not same(props[0], k["rows"]):
                    c["wrong"] += 1
                    wrong.append({"line": ln.id, "scenario": k["scenario"], "amount": ln.amount, "payer": ln.name, "text": ln.text})
                continue
            hit = next((n for n, p in enumerate(props) if same(p, k["rows"])), None) if k["rows"] else None
            c["review"] += 1
            c["top1"] += hit == 0
            c["top5"] += hit is not None
            if not reviewed:
                continue
            try:
                if k["outcome"] == "NOT_CUSTOMER":
                    c["not_customer"] += 1
                    ledger.not_customer(con, ln.id, reviewer)
                else:
                    ledger.confirm(con, ln.id, k["rows"], reviewer, learn=learn)
            except ledger.LedgerError:                    # an earlier wrong posting is in the way
                stuck += 1
    total = sum(per.values(), Counter())
    control = [dict(r) for r in con.execute("SELECT * FROM v_control_total")]
    return {"scenarios": {k: dict(v) for k, v in sorted(per.items())}, "total": dict(total), "months": _months(days),
            "baselines": {k: dict(v) for k, v in base.items()}, "wrong": wrong, "stuck": stuck, "control": control}


def _months(days: dict[str, Counter]) -> dict[str, dict]:
    out: dict[str, Counter] = defaultdict(Counter)
    for d, c in days.items():
        out[f"{d[:4]}-{d[4:6]}"].update(c)
    return {k: dict(v) for k, v in out.items()}


def merge(results: list[dict]) -> dict:
    out = {"scenarios": defaultdict(Counter), "total": Counter(), "baselines": defaultdict(Counter), "months": defaultdict(Counter), "stuck": 0, "wrong": []}
    for r in results:
        out["total"].update(r["total"])
        out["stuck"] += r["stuck"]
        out["wrong"] += r["wrong"]
        for part in ("scenarios", "baselines", "months"):
            for k, v in r[part].items():
                out[part][k].update(v)
    return out


STUDIES = [  # name, hard mix, policy switches, memory
    ("Normal mix", False, {}, True), ("Hard mix", True, {}, True),
    ("Normal mix, memory off", False, {}, False), ("Hard mix, memory off", True, {}, False),
    ("Hard mix, no CRM", True, {"use_crm": False}, True),
    ("Hard mix, payer check off", True, {"require_identity": False}, True),
    ("Hard mix, uniqueness check off", True, {"require_unique": False}, True),
]


def _job(args) -> dict:
    seed, hard, switches, learn, folder = args
    data = Path(folder) / f"{seed}_{int(hard)}"
    schema = f"eval_{os.getpid()}"
    con = db.create(schema)
    try:
        return replay(data, Policy(**switches), learn=learn, con=con)
    finally:
        con.execute(f"DROP SCHEMA {schema} CASCADE")
        con.close()


def report(seeds, out: Path) -> None:
    """Score unseen data sets and write the numbers the README quotes."""
    from . import synth
    result = {"seeds": [min(seeds), max(seeds)], "studies": {}}
    with tempfile.TemporaryDirectory() as tmp, ProcessPoolExecutor(os.cpu_count()) as pool:
        for s in seeds:
            for hard in (False, True):
                synth.generate(Path(tmp) / f"{s}_{int(hard)}", s, hard=hard)
        for name, hard, switches, learn in STUDIES:
            m = merge(list(pool.map(_job, [(s, hard, switches, learn, tmp) for s in seeds])))
            t = m["total"]
            asked = t["review"] - t["not_customer"]
            row = {"payments": t["n"], "green": t["auto"], "green_rate": round(t["auto"] / t["n"], 4), "wrong_green": t["wrong"],
                   "first_suggestion_right": round(t["top1"] / asked, 4), "in_top_five": round(t["top5"] / asked, 4),
                   "months": {k: round(v["auto"] / v["n"], 4) for k, v in m["months"].items()}, "green_by": {k[3:]: t[k] for k in ("by_ID", "by_ACCOUNT", "by_MEMORY")},
                   "simple_scripts": {k: dict(v) for k, v in m["baselines"].items()},
                   "scenarios": {k: {"payments": v["n"], "green": v["auto"], "wrong": v["wrong"], "first_right": v["top1"], "reviewed": v["review"]} for k, v in sorted(m["scenarios"].items())}}
            result["studies"][name] = row
            print(f"{name:32} n={row['payments']} green={row['green_rate']:.1%} wrong={row['wrong_green']} first={row['first_suggestion_right']:.1%} top5={row['in_top_five']:.1%} {row['months']}", flush=True)
    out.write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
