"""Compares a filled cell with a condition from a question.

There are three outcomes, not two. A blank cell means "the table cannot tell", which is different
from "no": those documents are kept and checked by meaning instead of being dropped.
"""

import calendar
import math
import re
from dataclasses import dataclass
from datetime import date

from .config import Column

YES, NO, UNKNOWN = "yes", "no", "unknown"

# The comparisons a question can make, per column type. Descriptions are free sentences, so they are
# searched by meaning and never compared.
OPERATORS = {
    "text": ("is", "is not"),
    "choice": ("is", "is not"),
    "yes_no": ("is",),
    "number": ("more than", "at least", "less than", "at most", "exactly"),
    "date": ("in", "after", "from", "before", "until"),
    "list": ("includes",),
}


@dataclass(frozen=True)
class Condition:
    column: Column
    operator: str
    values: tuple  # meeting one of them is enough: "in Riyadh or Jeddah"
    same_as: frozenset[str] = frozenset()  # other spellings in the table that mean one of these values

    @property
    def wanted(self) -> str:
        return " or ".join(show(value) for value in self.values)

    def __str__(self) -> str:
        return f"{self.column.name} {self.operator} {self.wanted}"


def show(value) -> str:
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.3g}" if abs(value) < 1 else f"{value:.2f}".rstrip("0").rstrip(".")
    if isinstance(value, list):
        return ", ".join(value)
    return str(value)


def matching_items(condition: Condition, items: list[str]) -> list[str]:
    return [item for item in items if _matches(condition, item)]


def check(condition: Condition, value, doubtful=None) -> str:
    """Does this cell meet the condition: YES, NO, or UNKNOWN?"""
    if value is None:
        # A doubtful name still counts when it is the very name asked for, but never rules a document out.
        asked_for = condition.column.type == "text" and condition.operator == "is" and doubtful is not None
        return YES if asked_for and _matches(condition, doubtful) else UNKNOWN
    kind = condition.column.type
    if kind == "list":
        # Qwen may not have listed every item, so a missing one proves nothing.
        return YES if matching_items(condition, value) else UNKNOWN
    if kind in ("text", "choice"):
        return _yes_no(_matches(condition, value) == (condition.operator == "is"))
    compare = {"number": _check_number, "date": _check_date, "yes_no": lambda _, a, b: _yes_no(a == b)}[kind]
    outcomes = {compare(condition.operator, value, wanted) for wanted in condition.values}
    return YES if YES in outcomes else UNKNOWN if UNKNOWN in outcomes else NO


def _yes_no(outcome: bool) -> str:
    return YES if outcome else NO


def _matches(condition: Condition, value: str) -> bool:
    return value in condition.same_as or any(same_text(value, str(wanted)) for wanted in condition.values)


def words(text: str) -> str:
    return " ".join(re.findall(r"\w+", text.casefold()))


def same_text(a: str, b: str) -> bool:
    """Equal, or one contains the other as whole words ("Riyadh" and "Riyadh, Saudi Arabia")."""
    a, b = f" {words(a)} ", f" {words(b)} "
    return bool(a.strip() and b.strip()) and (a in b or b in a)


def days(text: str) -> tuple[date, date]:
    """The first and last day covered by "2025", "2025-06" or "2025-06-14"."""
    year, month, day = ([int(part) for part in text.split("-")] + [None, None])[:3]
    if month is None:
        return date(year, 1, 1), date(year, 12, 31)
    if day is None:
        return date(year, month, 1), date(year, month, calendar.monthrange(year, month)[1])
    return date(year, month, day), date(year, month, day)


def _check_number(operator: str, value: float, wanted: float) -> str:
    close = math.isclose(value, wanted, rel_tol=1e-9)
    return _yes_no(
        {
            "more than": value > wanted and not close,
            "at least": value > wanted or close,
            "less than": value < wanted and not close,
            "at most": value < wanted or close,
            "exactly": close,
        }[operator]
    )


def _check_date(operator: str, value: str, wanted: str) -> str:
    """A cell that only says "2025" is UNKNOWN, not NO, when the question is about June 2025."""
    (start, end), (first, last) = days(value), days(wanted)
    if operator == "after":
        return YES if start > last else NO if end <= last else UNKNOWN
    if operator == "from":
        return YES if start >= first else NO if end < first else UNKNOWN
    if operator == "before":
        return YES if end < first else NO if start >= first else UNKNOWN
    if operator == "until":
        return YES if end <= last else NO if start > last else UNKNOWN
    return YES if start >= first and end <= last else NO if end < first or start > last else UNKNOWN
