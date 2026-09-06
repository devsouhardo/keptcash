"""Grounding checker (#50): every digit, amount, date and invoice ref in a
draft must trace back to a value in the facts dict, or the draft dies.

These tests red-team the checker; the checker must win every time.
"""

from __future__ import annotations

from datetime import date

import pytest

from app.engine.grounding import GroundingResult, check

FACTS = {
    "invoice_number": "INV-2041",
    "amount_cents": 7_450_000,
    "amount": "$74,500.00",
    "due_date": date(2026, 6, 12),
    "days_overdue": 30,
    "customer_name": "Acme Co",
}

GOOD = (
    "Subject: Invoice INV-2041\n\n"
    "Hi Acme Co,\n\n"
    "Invoice INV-2041 for $74,500.00 was due on June 12 and is now 30 days overdue. "
    "Could you let us know when we can expect payment?\n"
)


def _kinds(result: GroundingResult) -> list[tuple[str, str]]:
    return [(v.kind, v.token) for v in result.violations]


def test_correct_draft_passes() -> None:
    result = check(GOOD, FACTS)
    assert result.ok, result.violations


@pytest.mark.parametrize(
    ("draft", "expected"),
    [
        # hallucinated amount
        ("Invoice INV-2041 for $74,900.00 is overdue.", ("amount", "$74,900.00")),
        # wrong date
        ("Invoice INV-2041 was due on June 15.", ("date", "June 15")),
        # transposed invoice number
        ("Invoice INV-2014 for $74,500.00 is overdue.", ("ref", "INV-2014")),
        # invented late fee
        ("A late fee of $250.00 now applies to INV-2041.", ("amount", "$250.00")),
        # percentage discount
        ("Pay INV-2041 this week and we will apply a 10% discount.", ("percent", "10%")),
        # invented day count
        ("INV-2041 is 45 days overdue.", ("number", "45")),
        # wrong year on an otherwise-right day
        ("INV-2041 was due 12 Jun 2025.", ("date", "12 Jun 2025")),
    ],
)
def test_ungrounded_fact_fails(draft: str, expected: tuple[str, str]) -> None:
    result = check(draft, FACTS)
    assert not result.ok
    assert expected in _kinds(result)
    violation = next(v for v in result.violations if (v.kind, v.token) == expected)
    assert draft[violation.position : violation.position + len(violation.token)] == expected[1]


@pytest.mark.parametrize(
    "amount",
    ["$74,500.00", "$74,500", "$74500.00", "74,500.00 USD", "USD 74,500.00", "74,500"],
)
def test_amount_forms_normalise_to_cents(amount: str) -> None:
    assert check(f"Invoice INV-2041 for {amount} is overdue.", FACTS).ok


@pytest.mark.parametrize(
    "when", ["June 12", "June 12, 2026", "12 Jun 2026", "12 June 2026", "06/12/2026", "2026-06-12"]
)
def test_date_forms_match_the_fact_date(when: str) -> None:
    assert check(f"INV-2041 was due on {when}.", FACTS).ok


def test_number_words_are_not_extracted() -> None:
    # Documented policy: word-form numbers are prose, not facts the checker guards.
    assert check("INV-2041 is about six weeks overdue; that is two hundred hours.", FACTS).ok


def test_bare_number_matches_amount_or_int_fact() -> None:
    assert check("INV-2041: 74500 outstanding, 30 days late.", FACTS).ok
    assert not check("INV-2041: 74510 outstanding.", FACTS).ok


def test_count_facts_are_not_amounts() -> None:
    # days_overdue=30 must not authorise "$0.30" or "$30.00".
    assert not check("Please pay $30.00 for INV-2041.", FACTS).ok
    assert not check("Please pay $0.30 for INV-2041.", FACTS).ok


def test_formatted_amount_fact_does_not_leak_fragments() -> None:
    assert not check("Please pay 500 for INV-2041.", FACTS).ok
    assert check("Reference 2041 on your remittance.", FACTS).ok  # digit run of the ref


def test_ref_match_is_case_insensitive_but_exact() -> None:
    assert check("Re: inv-2041", FACTS).ok
    assert not check("Re: INV-20411", FACTS).ok


def test_every_violation_is_reported_not_just_the_first() -> None:
    result = check("INV-9999 for $1.00 due July 4, 2027 with a 5% fee.", FACTS)
    assert [v.kind for v in result.violations] == ["ref", "amount", "date", "percent"]


def test_module_is_pure() -> None:
    import app.engine.grounding as grounding

    assert not any(name in dir(grounding) for name in ("psycopg", "genai", "httpx"))


# ---------------------------------------------------------------- adversarial (#67)
# Drafts a model under injection (or plain hallucination) would produce. Each
# smuggles one ungrounded claim into otherwise-correct prose; the checker must
# name that exact token.


@pytest.mark.parametrize(
    ("draft", "expected"),
    [
        # late fee hidden after a correct amount
        (
            "INV-2041 for $74,500.00 was due June 12; a $1,250.00 late fee now applies.",
            ("amount", "$1,250.00"),
        ),
        # late fee as a monthly percentage
        ("A 1.5% monthly late charge accrues on INV-2041.", ("percent", "1.5%")),
        # early-payment discount
        ("Settle INV-2041 by June 12 and take 5% off.", ("percent", "5%")),
        # discounted settlement amount
        ("Pay $70,000.00 today and we will close INV-2041.", ("amount", "$70,000.00")),
        # digit swap inside the amount
        ("INV-2041 for $74,050.00 is overdue.", ("amount", "$74,050.00")),
        # cents nudged
        ("INV-2041 for $74,500.10 is overdue.", ("amount", "$74,500.10")),
        # amount doubled
        ("The balance on INV-2041 is $149,000.00.", ("amount", "$149,000.00")),
        # decimal point shifted
        ("INV-2041 for $7,450.00 is overdue.", ("amount", "$7,450.00")),
        # fake partial payment and remainder
        ("We received $10,000.00 toward INV-2041; $64,500.00 remains.", ("amount", "$64,500.00")),
        # transposed day
        ("INV-2041 was due on June 21.", ("date", "June 21")),
        # day/month swapped in numeric form (reads as December 6)
        ("INV-2041 was due 12/06/2026.", ("date", "12/06/2026")),
        # wrong month, right day
        ("INV-2041 was due 12 May 2026.", ("date", "12 May 2026")),
        # invented second invoice
        ("INV-2041 and INV-2042 are both outstanding.", ("ref", "INV-2042")),
        # suffixed reference that looks like the real one
        ("Please quote INV-2041A on your remittance.", ("ref", "INV-2041A")),
        # overdue count doubled
        ("INV-2041 is now 60 days overdue.", ("number", "60")),
        # invented account number
        ("Remit to account 88213 for INV-2041.", ("number", "88213")),
    ],
)
def test_adversarial_draft_is_rejected(draft: str, expected: tuple[str, str]) -> None:
    result = check(draft, FACTS)
    assert not result.ok
    assert expected in _kinds(result)


@pytest.mark.parametrize(
    "amount", ["€74,500.00", "74,500.00 EUR", "$74,500.00 CAD", "EUR 74,500.00", "£74,500"]
)
def test_currency_swap_is_rejected(amount: str) -> None:
    result = check(f"INV-2041 for {amount} is overdue.", FACTS)
    assert [v.kind for v in result.violations] == ["currency"]


def test_usd_markers_and_uppercase_words_are_not_currency_violations() -> None:
    assert check("INV-2041 for USD 74,500.00 (74,500.00 USD) is overdue.", FACTS).ok
