"""Conservative, independently testable rules for startup enrichment (GPL-3.0)."""
import re


def isbn13(value):
    value = re.sub(r"[\s-]", "", str(value or "")).upper()
    if len(value) == 10 and value[:9].isdigit() and (value[-1].isdigit() or value[-1] == "X"):
        digits = [int(c) if c != "X" else 10 for c in value]
        if sum((10 - i) * n for i, n in enumerate(digits)) % 11:
            return ""
        value = "978" + value[:9]
        value += str((-sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(value))) % 10)
    if len(value) != 13 or not value.isdigit() or not value.startswith(("978", "979")):
        return ""
    return value if sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(value)) % 10 == 0 else ""


def exact_match(isbn, records):
    wanted = isbn13(isbn)
    matches = {str(r.id): r for r in records if wanted and isbn13(r.identifiers.get("isbn")) == wanted}
    return next(iter(matches.values())) if len(matches) == 1 else None


def daily_due(last_attempt, today):
    return last_attempt != today
