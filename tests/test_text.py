import pytest

from cashapp.text import NameMatcher, name_tokens, one_typo, read_references

NUMBERS = {"90001234", "90001240", "90001251", "90005555"}


@pytest.mark.parametrize("text, expected", [
    ("RE-NR 90001234 VOM 12.10.2026", ["90001234"]),
    ("INV 90001234/240/251", ["90001234", "90001240", "90001251"]),
    ("INV 90001234 + 90005555", ["90001234", "90005555"]),
    ("9000 1234", ["90001234"]),
    ("0090001234", ["90001234"]),
    ("EREF 190001234999", []),
    ("KD-NR 37835819", []),
])
def test_invoice_numbers(text, expected):
    assert read_references(text, NUMBERS, set()).exact == expected


def test_unreadable_shorthand_is_reported_not_ignored():
    assert read_references("90001234/999", NUMBERS, set()).unresolved == ["999"]


def test_po_number_counts_only_if_it_exists():
    assert read_references("PO-12345 PO-99999", set(), {"PO-12345"}).po == ["PO-12345"]


@pytest.mark.parametrize("a, b, ok", [("90001234", "90001243", True), ("9001234", "90001234", True), ("90001239", "90001234", True), ("90001234", "90001234", False), ("90001299", "90001234", False)])
def test_one_typo(a, b, ok):
    assert one_typo(a, b) is ok


def test_names():
    m = NameMatcher({"1": {"Velmora Orbital GmbH"}, "2": {"Velmora Lunar GmbH"}, "3": {"Müller & Söhne S.r.l."}, "4": {"Torwick Orbital Ltd"}})
    assert name_tokens("Müller & Söhne S.r.l.") == ("MUELLER", "SOEHNE")
    assert m.scores("MUELLER SOEHNE")["3"] == 1
    s = m.scores("VELMORA ORBITAL")
    assert s["1"] >= 0.8 > s.get("2", 0) and s.get("4", 0) < 0.8      # shares a word, still another company
