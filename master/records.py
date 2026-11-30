"""Quarter rate records: save every line's rate for a quarter, and compare a saved record with today's figures.

A record is the rate each master line had over the quarter, split where the rate changed mid-quarter (the same
split the Quarter set-up uses). Records are never edited; saving again adds a new record next to the old one.
"""
from .models import QuarterRate, QuarterSnapshot, RebateLine
from .rates import SRC_CARD, SRC_MISSING, SRC_OVERRIDE, RateBook, quarter_bounds


def _segments(year, q, book=None):
    """[(line, from, to, rate, source)] for every line live in the quarter, as the app works it out now."""
    start, end = quarter_bounds(year, q)
    book = book or RateBook()
    out = []
    for line in RebateLine.objects.select_related("fund", "platform", "group").order_by("row_id"):
        for a, b, rate in book.segments(line, start, end):
            if book.override_rate(line.id, a) is not None:
                source = SRC_OVERRIDE
            else:
                source = SRC_CARD if rate is not None else SRC_MISSING
            out.append((line, a, b, rate, source))
    return out


def save_record(year, q, user="", note=""):
    snap = QuarterSnapshot.objects.create(year=year, quarter=q, taken_by=user, note=note)
    QuarterRate.objects.bulk_create([
        QuarterRate(snapshot=snap, line=line, row_id=line.row_id, fund=line.fund.code,
                    fund_name=line.fund.short_name or line.fund.name, platform=line.platform.name,
                    rebate_group=line.group.name if line.group else "", dealer_group=line.dealer_group,
                    managed_portfolio=line.managed_portfolio, portfolio_code=line.portfolio_code,
                    from_date=a, to_date=b, days=(b - a).days + 1, rate=rate, source=source)
        for line, a, b, rate, source in _segments(year, q)])
    return snap


def changes_since(snap):
    """Row IDs whose quarter rates are no longer what the record says (rate changed, line added or removed)."""
    def by_line(items):
        out = {}
        for row_id, a, b, rate in items:
            out.setdefault(row_id, set()).add((a, b, rate))
        return out

    saved = by_line(snap.rates.values_list("row_id", "from_date", "to_date", "rate"))
    now = by_line((line.row_id, a, b, rate) for line, a, b, rate, _ in _segments(snap.year, snap.quarter))
    return sorted(rid for rid in saved.keys() | now.keys() if saved.get(rid) != now.get(rid))
