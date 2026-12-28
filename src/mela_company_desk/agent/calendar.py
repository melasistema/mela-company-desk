"""The periods people ask about, as dates, so that the model never works one out."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from ..config.company import Company


def today(company: Company) -> date:
    """The company's day, wherever the server is."""
    return datetime.now(ZoneInfo(company.timezone)).date()


def periods(day: date, fiscal_year_start: str = "01-01") -> list[tuple[str, date, date]]:
    """Name, first and last day. Those that are not over end today."""
    month = day.replace(day=1)
    quarter = month.replace(month=(day.month - 1) // 3 * 3 + 1)
    year = date(day.year, 1, 1)
    found = [
        ("this month", month, day),
        ("last month", _back(month, 1), _eve(month)),
        ("this quarter", quarter, day),
        ("last quarter", _back(quarter, 3), _eve(quarter)),
        ("this year", year, day),
        ("last year", _back(year, 12), _eve(year)),
    ]
    if fiscal_year_start != "01-01":
        start = date.fromisoformat(f"{day.year}-{fiscal_year_start}")
        if start > day:
            start = _back(start, 12)
        found += [("this fiscal year", start, day),
                  ("last fiscal year", _back(start, 12), _eve(start))]
    return found


def _back(day: date, months: int) -> date:
    """Only for a day that every month has, or the same day a year earlier."""
    total = day.year * 12 + day.month - 1 - months
    return day.replace(year=total // 12, month=total % 12 + 1)


def _eve(day: date) -> date:
    return day - timedelta(days=1)
