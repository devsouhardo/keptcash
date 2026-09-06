"""Grounding checker (#50; planning pack §12, §14; golden rule 3).

`check(draft, facts)` is a pure function: it extracts every fact-shaped token
from the draft — currency amounts, dates, invoice references, percentages
and bare digit runs — normalises each, and requires it to appear among the
`facts` values. Anything unmatched is a violation. There are no warnings:
one violation and the draft must not reach the approval queue.

Paraphrase policy: word-form numbers ("six weeks", "two hundred") are NOT
extracted. They are too fuzzy to normalise reliably and are prose, not the
kind of precise claim a customer would act on. The checker guards digits,
currency, dates and references only. stdlib only, no I/O.

Normalisation:
- amounts  `$74,500.00` / `$74,500` / `74,500.00 USD` / `USD 74,500.00`  ≡ 7450000 cents
- dates    ISO / `June 12[, 2026]` / `12 Jun[e] 2026` / `06/12/2026` (m/d/y) ≡ a date;
           a month+day with no year matches any fact date on that month and day
- refs     `INV-…` tokens, compared case-insensitively against fact strings
- percents `10%` must appear verbatim in the facts
- numbers  bare digit runs match an int fact, a digit run inside a string fact,
           or (×100) a `*_cents` fact
- currency any amount carrying a non-USD symbol or ISO code (`€`, `EUR`, `CAD`, …)
           is a violation outright: invoices here are USD, so a foreign marker is
           never a fact the draft could have been given
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

_MONTHS = {
    m: i
    for i, names in enumerate(
        (
            ("january", "jan"), ("february", "feb"), ("march", "mar"), ("april", "apr"),
            ("may",), ("june", "jun"), ("july", "jul"), ("august", "aug"),
            ("september", "sep", "sept"), ("october", "oct"), ("november", "nov"),
            ("december", "dec"),
        ),
        start=1,
    )
    for m in names
}
_MONTH_RE = "|".join(sorted(_MONTHS, key=len, reverse=True))
_NUM = r"\d{1,3}(?:,\d{3})+(?:\.\d{2})?|\d+(?:\.\d{2})?"

# Alternation order is priority order: at any position the first branch that
# matches wins, so an amount is never re-read as a bare number.
# ponytail: fixed list of the codes a customer-facing draft could plausibly
# carry; extend the list before reaching for a full ISO 4217 table.
_FOREIGN_CODE = r"(?-i:\b(?:EUR|GBP|CAD|AUD|JPY|CHF|INR|CNY|MXN|NZD|SGD|HKD|SEK|NOK|DKK|ZAR|BRL)\b)"

_TOKEN = re.compile(
    rf"""
    (?P<currency>
        [€£¥₹]\s?(?:{_NUM})
      | {_FOREIGN_CODE}\s?\$?\s?(?:{_NUM})
      | \$?\s?(?:{_NUM})\s?{_FOREIGN_CODE}
    )
  | (?P<amount>\$\s?(?:{_NUM})|(?:USD\s?)(?:{_NUM})|(?:{_NUM})\s?USD)
  | (?P<date>
        \d{{4}}-\d{{2}}-\d{{2}}
      | \d{{1,2}}/\d{{1,2}}/\d{{4}}
      | \b(?:{_MONTH_RE})\.?\s+\d{{1,2}}(?:,?\s+\d{{4}})?\b
      | \b\d{{1,2}}\s+(?:{_MONTH_RE})\.?(?:\s+\d{{4}})?\b
    )
  | (?P<ref>\bINV-\w+)
  | (?P<percent>\d+(?:\.\d+)?%)
  | (?P<number>{_NUM})
    """,
    re.IGNORECASE | re.VERBOSE,
)

_AMOUNT_RE = re.compile(r"^\$?\s*(?:USD\s*)?([\d,]+(?:\.\d{2})?)\s*(?:USD)?$", re.IGNORECASE)


@dataclass(frozen=True)
class Violation:
    kind: str  # currency | amount | date | ref | percent | number
    token: str
    position: int


@dataclass(frozen=True)
class GroundingResult:
    violations: list[Violation] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.violations


def _to_cents(text: str) -> int | None:
    m = _AMOUNT_RE.match(text.strip())
    if not m:
        return None
    try:
        return int(Decimal(m.group(1).replace(",", "")) * 100)
    except InvalidOperation:
        return None


def _to_date(text: str) -> tuple[int | None, int, int] | None:
    """(year|None, month, day) for any supported date form."""
    t = text.strip().rstrip(".").replace(",", "")
    if m := re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", t):
        return int(m[1]), int(m[2]), int(m[3])
    if m := re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{4})", t):
        return int(m[3]), int(m[1]), int(m[2])
    if m := re.fullmatch(rf"({_MONTH_RE})\.?\s+(\d{{1,2}})(?:\s+(\d{{4}}))?", t, re.IGNORECASE):
        return (int(m[3]) if m[3] else None), _MONTHS[m[1].lower()], int(m[2])
    if m := re.fullmatch(rf"(\d{{1,2}})\s+({_MONTH_RE})\.?(?:\s+(\d{{4}}))?", t, re.IGNORECASE):
        return (int(m[3]) if m[3] else None), _MONTHS[m[2].lower()], int(m[1])
    return None


@dataclass
class _Facts:
    cents: set[int] = field(default_factory=set)
    ints: set[int] = field(default_factory=set)
    dates: set[date] = field(default_factory=set)
    strings: set[str] = field(default_factory=set)  # upper-cased

    def add(self, value: Any, key: str = "") -> None:
        if isinstance(value, bool):
            return
        if isinstance(value, dict):
            for k, v in value.items():
                self.add(v, str(k))
        elif isinstance(value, list | tuple):
            for v in value:
                self.add(v, key)
        elif isinstance(value, int):
            # Money facts are integer cents under a `*_cents` key (golden rule 1);
            # any other int is a count (days overdue, ...), never an amount.
            (self.cents if key.endswith("_cents") else self.ints).add(value)
        elif isinstance(value, datetime):
            self.dates.add(value.date())
        elif isinstance(value, date):
            self.dates.add(value)
        elif isinstance(value, str):
            self.strings.add(value.upper())
            if (cents := _to_cents(value)) is not None:
                self.cents.add(cents)
            elif (d := _to_date(value)) and d[0] is not None:
                self.dates.add(date(*d))  # type: ignore[arg-type]
            else:
                # "INV-2041" also grounds a bare "2041"; a formatted amount or
                # date does not leak its fragments ("500" from "$74,500.00").
                for run in re.findall(r"\d+", value):
                    self.ints.add(int(run))

    def date_ok(self, parsed: tuple[int | None, int, int]) -> bool:
        year, month, day = parsed
        return any(
            f.month == month and f.day == day and (year is None or f.year == year)
            for f in self.dates
        )


def check(draft: str, facts: dict[str, Any]) -> GroundingResult:
    known = _Facts()
    known.add(facts)

    violations: list[Violation] = []
    for m in _TOKEN.finditer(draft):
        kind = m.lastgroup
        assert kind is not None
        token = m.group(kind)
        ok: bool
        if kind == "currency":
            ok = False  # wrong currency is wrong regardless of the digits
        elif kind == "amount":
            ok = _to_cents(token) in known.cents
        elif kind == "date":
            parsed = _to_date(token)
            ok = parsed is not None and known.date_ok(parsed)
        elif kind == "ref":
            ok = token.upper() in known.strings
        elif kind == "percent":
            ok = token.upper() in known.strings
        else:
            n = _to_cents(token)  # "74,500" → 7450000; "30" → 3000
            ok = n is not None and (n // 100 in known.ints or n in known.cents)
        if not ok:
            violations.append(Violation(kind, token, m.start()))
    return GroundingResult(violations)
