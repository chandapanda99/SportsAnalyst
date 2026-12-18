"""Check that the figures a report states can be traced to the evidence it cites.

The check is deliberately tolerant: a stated figure matches when it equals a cited
value, that value as a percentage, or the change, absolute change or relative change
between the cited baseline and comparison values, after rounding to the precision
the sentence uses. Years and small whole numbers (counts, ordinals) are not checked.
"""
from __future__ import annotations

import math
import re
from collections.abc import Iterable
from typing import Any

# A figure starts after a space or bracket, never inside an identifier, date, range or citation key (E12).
_NUMBER = re.compile(r"(?<![A-Za-z0-9_.\-–/:])[-+−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?%?")


def stated_numbers(text: str) -> list[tuple[str, float, int]]:
    """Figures in ``text`` worth checking: (as written, value, decimal places)."""
    found = []
    for match in _NUMBER.finditer(text or ""):
        written = match.group(0)
        plain = written.replace(",", "").replace("−", "-").rstrip("%")
        try:
            value = float(plain)
        except ValueError:
            continue
        decimals = len(plain.split(".", 1)[1]) if "." in plain else 0
        whole = decimals == 0 and not written.endswith("%")
        if whole and "," not in written and (abs(value) <= 10 or 1900 <= abs(value) <= 2100):
            continue
        found.append((written, value, decimals))
    return found


def _numbers_in(value: Any, into: set[float], depth: int = 0) -> None:
    if depth > 6:
        return
    if isinstance(value, bool) or value is None:
        return
    if isinstance(value, (int, float)):
        if math.isfinite(value):
            into.add(float(value))
    elif isinstance(value, str):
        into.update(number for _, number, _ in stated_numbers(value))
    elif isinstance(value, dict):
        for item in value.values():
            _numbers_in(item, into, depth + 1)
    elif isinstance(value, (list, tuple, set)):
        for item in list(value)[:500]:
            _numbers_in(item, into, depth + 1)


def reference_numbers(items: Iterable[dict[str, Any]], extra: Iterable[Any] = ()) -> set[float]:
    """Every figure a sentence citing ``items`` may legitimately state, before rounding."""
    numbers: set[float] = set()
    for item in items:
        _numbers_in(item, numbers)
        baseline, comparison = item.get("baseline_value"), item.get("comparison_value")
        if isinstance(baseline, (int, float)) and isinstance(comparison, (int, float)):
            numbers.update({comparison - baseline, baseline - comparison})
            if baseline:
                numbers.update({(comparison - baseline) / abs(baseline) * 100, comparison / baseline})
    for value in extra:
        _numbers_in(value, numbers)
    derived = set()
    for number in numbers:
        derived.update({abs(number), number * 100, abs(number) * 100, number / 100})
    return numbers | derived


def supported(value: float, decimals: int, references: set[float]) -> bool:
    tolerance = 0.5 * 10 ** -decimals + 1e-9
    return any(abs(abs(value) - abs(reference)) <= max(tolerance, abs(reference) * 0.005) for reference in references)


def unsupported_numbers(text: str, references: set[float]) -> list[str]:
    return [written for written, value, decimals in stated_numbers(text) if not supported(value, decimals, references)]
