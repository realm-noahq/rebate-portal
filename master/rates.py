"""Rate engine – the same rules as the v6 master workbook.

Status          Planned if the line is planned (no rate card yet); Removed if End Date <= as-at; Not started if Start Date > as-at; else Active.
Lookup date     the earlier of End Date and the as-at date.
Card rate       latest Rate Card entry (fund + group + platform) effective on/before the lookup date;
                if there is none for that platform, the latest 'All platforms' entry.
Override        latest Override for the line effective on/before the lookup date (blank rate = ended).
Applied rate    override if there is one, else card rate.

RateBook loads every rate once, so a whole list of lines can be priced without extra queries.
"""
from bisect import bisect_right
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from .models import RateCardEntry, RateOverride, RebateLine

ACTIVE, REMOVED, NOT_STARTED, PLANNED = "Active", "Removed", "Not started", "Planned"
SRC_CARD, SRC_OVERRIDE, SRC_MISSING = "Rate Card", "Override", "Missing"


@dataclass
class LineRate:
    line: RebateLine
    status: str
    lookup_date: date
    card_rate: Decimal | None
    override_rate: Decimal | None
    applied_rate: Decimal | None
    source: str
    check: str

    @property
    def applied_bps(self):
        return None if self.applied_rate is None else float(self.applied_rate) * 10000


class _Timeline:
    """Effective-dated values for one key, sorted by date."""

    def __init__(self):
        self.dates, self.values = [], []

    def add(self, d, v):
        i = bisect_right(self.dates, d)
        self.dates.insert(i, d)
        self.values.insert(i, v)

    def at(self, d):
        """(found, value) for the latest entry on/before d."""
        i = bisect_right(self.dates, d)
        return (False, None) if i == 0 else (True, self.values[i - 1])

    def changes_between(self, start, end):
        return [(d, v) for d, v in zip(self.dates, self.values) if start < d <= end]


class _OverrideTimeline:
    """Overrides for one line. Each runs from its start date to its end date (inclusive) if it has one,
    otherwise until a later override replaces it. The latest-starting override in force wins."""

    def __init__(self):
        self.items = []  # (start, end|None, rate|None), sorted by start

    def add(self, start, end, rate):
        self.items.append((start, end, rate))
        self.items.sort(key=lambda x: x[0])

    def at(self, d):
        rate = None
        for start, end, r in self.items:
            if start > d:
                break
            if end is None or d <= end:
                rate = r
        return rate

    def cuts(self, start, end):
        """Dates within (start, end] where the override picture can change."""
        out = set()
        for s, e, _ in self.items:
            if start < s <= end:
                out.add(s)
            if e is not None and start < e + timedelta(days=1) <= end:
                out.add(e + timedelta(days=1))
        return out


class RateBook:
    def __init__(self):
        self.card = defaultdict(_Timeline)       # (fund_id, platform_id|None, group_id) -> timeline
        self.override = defaultdict(_OverrideTimeline)   # line_id -> overrides
        for e in RateCardEntry.objects.all().only("fund_id", "platform_id", "group_id", "effective_from", "rate"):
            self.card[(e.fund_id, e.platform_id, e.group_id)].add(e.effective_from, e.rate)
        for o in RateOverride.objects.all().only("line_id", "effective_from", "end_date", "rate"):
            self.override[o.line_id].add(o.effective_from, o.end_date, o.rate)

    # -- single-date lookups ------------------------------------------------
    def card_rate(self, fund_id, platform_id, group_id, on):
        if group_id is None:
            return None
        specific = self.card.get((fund_id, platform_id, group_id))
        if specific:
            found, v = specific.at(on)
            if found:
                return v
        general = self.card.get((fund_id, None, group_id))
        if general:
            found, v = general.at(on)
            if found:
                return v
        return None

    def override_rate(self, line_id, on):
        tl = self.override.get(line_id)
        return tl.at(on) if tl else None

    def rate_on(self, line, on):
        ov = self.override_rate(line.id, on)
        return ov if ov is not None else self.card_rate(line.fund_id, line.platform_id, line.group_id, on)

    # -- full v6-style evaluation ----------------------------------------------
    def evaluate(self, line, as_at, duplicate_row_ids=frozenset()):
        if line.planned:           # not live yet: no rate agreed, so nothing to check
            status = PLANNED
        elif line.end_date and line.end_date <= as_at:
            status = REMOVED
        elif line.start_date and line.start_date > as_at:
            status = NOT_STARTED
        else:
            status = ACTIVE
        lookup = line.end_date if (line.end_date and line.end_date < as_at) else as_at
        card = self.card_rate(line.fund_id, line.platform_id, line.group_id, lookup)
        ov = self.override_rate(line.id, lookup)
        applied = ov if ov is not None else card
        source = SRC_OVERRIDE if ov is not None else (SRC_CARD if card is not None else SRC_MISSING)

        if line.planned:
            check = "OK"
        elif not line.row_id:
            check = "Missing Row ID"
        elif line.row_id in duplicate_row_ids:
            check = "Duplicate Row ID"
        elif line.group_id is None:
            check = "Missing rebate group"
        elif applied is None:
            check = "Missing rate"
        elif ov is not None and card is not None and abs(ov - card) < Decimal("0.0000001"):
            check = "Override = card (clear it)"
        else:
            check = "OK"
        return LineRate(line, status, lookup, card, ov, applied, source, check)

    def evaluate_all(self, lines, as_at):
        return [self.evaluate(l, as_at) for l in lines]

    # -- period helpers (for quarters with mid-period rate changes) ------------
    def segments(self, line, start, end):
        """[(from, to, rate)] covering the part of [start, end] the line is live, split at rate changes.
        A planned line isn't live, so it has none."""
        if line.planned:
            return []
        live_from = max(start, line.start_date) if line.start_date else start
        live_to = min(end, line.end_date - timedelta(days=1)) if line.end_date else end
        if live_from > live_to:
            return []
        cuts = set()
        for key in ((line.fund_id, line.platform_id, line.group_id), (line.fund_id, None, line.group_id)):
            tl = self.card.get(key)
            if tl:
                cuts.update(d for d, _ in tl.changes_between(live_from, live_to))
        tl = self.override.get(line.id)
        if tl:
            cuts.update(tl.cuts(live_from, live_to))
        points = [live_from] + sorted(cuts)
        segs = []
        for i, p in enumerate(points):
            seg_end = points[i + 1] - timedelta(days=1) if i + 1 < len(points) else live_to
            rate = self.rate_on(line, p)
            if segs and segs[-1][2] == rate:
                segs[-1] = (segs[-1][0], seg_end, rate)
            else:
                segs.append((p, seg_end, rate))
        return segs


def quarter_bounds(year, q):
    start = date(year, 3 * (q - 1) + 1, 1)
    end = (date(year + (q == 4), (3 * q) % 12 + 1, 1)) - timedelta(days=1)
    return start, end


def current_quarter(today=None):
    today = today or date.today()
    return today.year, (today.month - 1) // 3 + 1


def bps(rate):
    if rate is None:
        return ""
    v = float(rate) * 10000
    return f"{v:.2f}".rstrip("0").rstrip(".")
