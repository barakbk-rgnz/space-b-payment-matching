"""Reading what humans and banks type: company names and payment references."""
from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from functools import lru_cache

_FOLD = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss", "ø": "o", "Ä": "AE", "Ö": "OE", "Ü": "UE", "Ø": "O"})
_LEGAL = {"GMBH", "AG", "KG", "SE", "LTD", "LIMITED", "PLC", "LLC", "INC", "CORP", "SAS", "SA", "SARL", "BV", "NV", "SRL", "SPA", "CO"}


def fold(s: str) -> str:
    return unicodedata.normalize("NFKD", s.translate(_FOLD)).encode("ascii", "ignore").decode().upper()


def name_tokens(s: str) -> tuple[str, ...]:
    s = re.sub(r"\b([A-Z])\.(?=[A-Z])", r"\1", fold(s))              # S.R.L. -> SRL.
    return tuple(t for t in re.findall(r"[A-Z0-9]+", s) if len(t) > 2 and t not in _LEGAL)


@lru_cache(maxsize=200_000)
def _token_similarity(a: str, b: str) -> float:
    if a == b:
        return 1.0
    if min(len(a), len(b)) >= 4 and (a.startswith(b) or b.startswith(a)):
        return 0.9                                                    # truncated by the bank
    r = SequenceMatcher(None, a, b).ratio()
    return r if r >= 0.84 and min(len(a), len(b)) >= 4 else 0.0


class NameMatcher:
    """Token overlap where rare words count more than common ones.

    'VELMORA ORBITAL' and 'VELMORA LUNAR' share a word but are different
    companies, so plain string distance is not good enough.
    """

    def __init__(self, names: dict[str, set[str]]):
        self.names = {c: [t for t in (name_tokens(n) for n in ns) if t] for c, ns in names.items()}
        df = Counter(tok for ts in self.names.values() for tok in {x for t in ts for x in t})
        self.n, self.df = max(len(self.names), 1), df
        self._cache: dict[str, dict[str, float]] = {}

    def _w(self, tok: str) -> float:
        return math.log(1 + self.n / self.df.get(tok, 1))

    def scores(self, name: str, floor: float = 0.6) -> dict[str, float]:
        if name not in self._cache:
            q = name_tokens(name)
            out = {}
            for c, variants in self.names.items():
                s = max((self._sim(q, v) for v in variants), default=0.0) if q else 0.0
                if s >= floor:
                    out[c] = round(s, 3)
            self._cache[name] = out
        return self._cache[name]

    def related(self, name: str, customer: str) -> bool:
        """Shares a distinctive word, like 'ZANUMO HOLDING' and 'Zanumo Orbital France'. A hint, not proof."""
        rare = {t for t in name_tokens(name) if 0 < self.df.get(t, 0) <= 6}
        return any(rare & set(v) for v in self.names[customer])

    def _sim(self, q: tuple[str, ...], v: tuple[str, ...]) -> float:
        total = sum(map(self._w, v)) + sum(self._w(t) for t in q)
        left, hit = list(v), 0.0
        for t in q:
            best = max(left, key=lambda x: _token_similarity(t, x), default=None)
            if best and (s := _token_similarity(t, best)):
                hit += s * (self._w(t) + self._w(best))
                left.remove(best)
        return hit / total


@dataclass
class References:
    exact: list[str] = field(default_factory=list)      # invoice numbers we know
    po: list[str] = field(default_factory=list)
    near: set[str] = field(default_factory=set)         # one typo away from a known number
    unresolved: list[str] = field(default_factory=list)  # shorthand pointing nowhere

    def __bool__(self) -> bool:
        return bool(self.exact or self.po)


def one_typo(a: str, b: str) -> bool:
    """One digit wrong, two neighbours swapped, one missing or one too many."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        d = [i for i in range(len(a)) if a[i] != b[i]]
        return len(d) == 1 or (len(d) == 2 and d[1] == d[0] + 1 and a[d[0]] == b[d[1]] and a[d[1]] == b[d[0]])
    if len(a) > len(b):
        a, b = b, a
    return any(b[:i] + b[i + 1:] == a for i in range(len(b)))


def read_references(text: str, numbers: set[str], pos: set[str]) -> References:
    """Find invoice and PO numbers. A number only counts if it exists in the ledger."""
    out, up = References(), fold(text)
    # Bank line breaks split numbers: '9000 1234'. Rejoin only if the result is real.
    up = re.sub(r"(?<!\d)(\d{4}) (\d{4})(?!\d)", lambda m: m[1] + m[2] if m[1] + m[2] in numbers else m[0], up)
    seen: set[str] = set()

    def add(n: str) -> None:
        if n not in seen:
            seen.add(n)
            out.exact.append(n)

    for m in re.finditer(r"(?<!\d)\d{7,10}(?!\d)", up):
        n = m[0].lstrip("0")
        if n in numbers:
            add(n)
            tail = re.match(r"((?:\s*[/,+&-]\s*\d{3}(?!\d))+)", up[m.end():])
            for s in re.findall(r"\d{3}", tail[1]) if tail else []:   # 90001234/240/251
                full = n[:-3] + s
                add(full) if full in numbers else out.unresolved.append(s)
        else:
            out.near |= {k for k in numbers if one_typo(n, k)}
    out.near -= seen
    out.po = [p for p in dict.fromkeys(re.findall(r"PO-?\d{5}(?!\d)", up)) if p in pos]
    return out
