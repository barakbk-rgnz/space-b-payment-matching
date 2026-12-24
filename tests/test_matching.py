"""The rules that decide green or red, one situation per test."""
import pytest
from conftest import CHILD, ME, PARENT, THEM

from cashapp.book import Book
from cashapp.config import Policy
from cashapp.match import decide, propose


def judge(world, line, **policy):
    p = Policy(**policy)
    book = Book(world.con, p)
    props, _, flags = propose(book, line)
    return decide(book, line, props, flags), props


def test_id_amount_and_payer_agree_is_green(small):
    i = small.invoice(ME, "90000001", 100_00)
    d, p = judge(small, small.pay(100_00, "INV 90000001", "VELMORA ORBITAL", "DE11ME"))
    assert d.auto and d.rule == "A1_REFERENCE" and p[0].items == [i] and p[0].matched_by == "ID"


def test_id_alone_is_not_enough(small):
    """Right number, right amount, but we know the payer and it is somebody else."""
    small.invoice(THEM, "90000001", 100_00)
    mine = small.invoice(ME, "90000002", 100_00)
    d, p = judge(small, small.pay(100_00, "INV 90000001", "VELMORA ORBITAL", "DE11ME"))
    assert not d.auto and "another customer" in d.reasons[0]
    assert mine in [x for q in p for x in q.items]


def test_no_id_found_by_bank_account(small):
    i = small.invoice(ME, "90000001", 123_45)
    d, p = judge(small, small.pay(123_45, "MONTHLY PAYMENT", "???", "DE11ME"))
    assert d.auto and p[0].items == [i] and p[0].matched_by == "ACCOUNT"


def test_no_id_found_by_account_name(small):
    small.invoice(ME, "90000001", 123_45)
    d, _ = judge(small, small.pay(123_45, "", "VELMORA ORBITAL GMBH", "XX99NEW"))
    assert d.auto and d.rule == "A5_NAME_AND_AMOUNT"


def test_parent_pays_for_subsidiary(small):
    i = small.invoice(CHILD, "90000001", 777_00)
    line = small.pay(777_00, "", "OSTARRA HOLDING", "DE33PARENT")
    d, p = judge(small, line)
    assert d.auto and p[0].items == [i] and p[0].identity == "GROUP"
    assert not judge(small, line, use_crm=False)[0].auto            # this knowledge exists only in the CRM


def test_two_invoices_with_the_same_amount_need_a_person(small):
    small.invoice(ME, "90000001", 100_00)
    small.invoice(ME, "90000002", 100_00)
    d, p = judge(small, small.pay(100_00, "", "VELMORA ORBITAL", "DE11ME"))
    assert not d.auto and len([q for q in p if q.items]) == 2


def test_sister_company_with_same_amount_needs_a_person(small):
    small.con.execute("INSERT INTO erp_kna1 (kunnr, name1, land1) VALUES ('0000000009', 'Velmora Lunar GmbH', 'DE')")
    small.invoice(ME, "90000001", 100_00)
    small.invoice("0000000009", "90000002", 100_00)
    d, p = judge(small, small.pay(100_00, "", "VELMORA ORBITAL", "DE11ME"))
    assert not d.auto and any("Velmora Lunar" in w for w in p[0].why)


def test_unknown_payer_is_only_a_hint(small):
    small.invoice(ME, "90000001", 55_00)
    d, p = judge(small, small.pay(55_00, "", "TREASURY CENTER", "XX99"))
    assert not d.auto and p[0].identity == "UNKNOWN"


def test_credit_memo_is_netted(small):
    a, c = small.invoice(ME, "90000001", 500_00), small.invoice(ME, "95000001", -80_00)
    d, p = judge(small, small.pay(420_00, "INV 90000001", "VELMORA ORBITAL", "DE11ME"))
    assert d.auto and d.rule == "A3_REFERENCE_PLUS" and set(p[0].items) == {a, c}


def test_typo_in_id(small):
    i = small.invoice(ME, "90000012", 500_00)
    d, p = judge(small, small.pay(500_00, "INV 90000021", "VELMORA ORBITAL", "DE11ME"))
    assert d.auto and d.rule == "A2_TYPO" and p[0].items == [i]


def test_discount_in_time_and_too_late(small):
    small.invoice(ME, "90000001", 1000_00, discount=(20, 200))
    d, p = judge(small, small.pay(980_00, "90000001", "VELMORA ORBITAL", "DE11ME"))
    assert d.auto and p[0].rows[0].writeoff == 20_00 and p[0].rows[0].reason == "CASH_DISCOUNT"
    # 20.00 is also under the bank fee tolerance. An expired discount must not slip through as a fee.
    small.invoice(ME, "90000002", 1000_00, discount=(5, 200))
    d, p = judge(small, small.pay(980_00, "90000002", "VELMORA ORBITAL", "DE11ME"))
    assert not d.auto and p[0].fit == "PARTIAL" and "after it expired" in d.reasons[0]


def test_bank_fee(small):
    small.invoice(ME, "90000001", 1000_00)
    d, p = judge(small, small.pay(990_00, "90000001", "VELMORA ORBITAL", "DE11ME"))
    assert d.auto and p[0].rows[0].reason == "BANK_FEE"
    assert not judge(small, small.pay(960_00, "90000001", "VELMORA ORBITAL", "DE11ME"))[0].auto


def test_large_amounts_always_need_a_person(small):
    small.invoice(ME, "90000001", 100_000_00)
    assert not judge(small, small.pay(100_000_00, "90000001", "VELMORA ORBITAL", "DE11ME"))[0].auto


def test_many_open_items_never_claims_unique_after_giving_up(small):
    for n in range(45):
        small.invoice(ME, str(90000100 + n), 1000_00 + n * 37)
    d, p = judge(small, small.pay(4000_00 + 37 * 60, "", "VELMORA ORBITAL", "DE11ME"))
    assert not d.auto


@pytest.mark.parametrize("payer", [PARENT])
def test_shared_amount_across_group(small, payer):
    small.invoice(CHILD, "90000001", 300_00)
    small.invoice(PARENT, "90000002", 300_00)
    assert not judge(small, small.pay(300_00, "", "OSTARRA HOLDING", "DE33PARENT"))[0].auto
