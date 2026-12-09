"""Reports: a read-only summary of the rebate amounts for the sales team.

Everything comes from the Tracker (the amount entered for each platform × fund × rebate group in a quarter) and the
rate card. Nothing here changes data. Amounts entered on rows that aren't Completed yet are counted but called out,
so a quarter still being worked on reads as provisional."""
from collections import defaultdict
import math
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth.decorators import login_required
from django.db.models import Sum
from django.shortcuts import render
from django.urls import reverse
from django.utils.http import urlencode

from .models import RateCardEntry, RateChange, TrackerRow
from .period import period as period_for
from .rates import RateBook, bps, quarter_bounds

TREND_QUARTERS = 8        # quarters on the trend chart, ending with the one picked
TREND_GROUPS = 5          # groups drawn on their own; the rest are "Other"
TOP_GROUPS = 10           # groups listed before "Show all"
PIE_R = 90                # pie radius in its 200 x 200 viewBox
NO_GROUP = "No group"


def prev_quarter(year, q):
    return (year, q - 1) if q > 1 else (year - 1, 4)


def next_quarter(year, q):
    return (year, q + 1) if q < 4 else (year + 1, 1)


def _label(yq):
    return f"{yq[0]} Q{yq[1]}"


def _pct(part, whole):
    return float(part / whole * 100) if whole else 0.0


def _group_name(row):
    return row.group.name if row.group_id else NO_GROUP


def quarter_rows(year, q):
    return list(TrackerRow.objects.filter(year=year, quarter=q).select_related("platform", "fund", "group")
                .order_by("platform__name", "fund__code"))


def by_group(rows, prev_rows):
    """One entry per rebate group with an amount this quarter or last, largest first: amount, share, last
    quarter's amount, the change, and the platform × fund rows behind it."""
    now, before, detail = defaultdict(Decimal), defaultdict(Decimal), defaultdict(list)
    for r in rows:
        if r.amount is not None:
            now[_group_name(r)] += r.amount
            detail[_group_name(r)].append(r)
    for r in prev_rows:
        if r.amount is not None:
            before[_group_name(r)] += r.amount
    now, before = dict(now), dict(before)     # plain dicts: looking a group up mustn't add it
    total = sum(now.values(), Decimal(0))
    top = max(now.values(), default=Decimal(0))
    names = set(now) | set(before)
    biggest_move = max((abs(now.get(g, 0) - before.get(g, 0)) for g in names), default=Decimal(0))
    out = []
    for g in names:
        amount, last = now.get(g, Decimal(0)), before.get(g, Decimal(0))
        change = amount - last
        pending = [r for r in detail[g] if r.status != TrackerRow.COMPLETE]
        for r in detail[g]:
            r.group_share = _pct(r.amount, amount)
        out.append({
            "name": g, "amount": amount, "share": _pct(amount, total), "bar": _pct(amount, top),
            "last": last if g in before else None, "change": change if before else None,
            "change_pct": _pct(change, last) if last else None,
            "move_bar": _pct(abs(change), biggest_move) if before else 0,
            "new": g not in before and bool(before), "gone": g not in now,
            "rows": sorted(detail[g], key=lambda r: -r.amount), "pending": len(pending),
        })
    out.sort(key=lambda x: (-x["amount"], -(x["last"] or 0), x["name"].lower()))
    return out


def trend(year, q):
    """The amounts by quarter for the last TREND_QUARTERS quarters up to (year, q) that have any amount: the top
    groups over the whole window drawn on their own, the rest added up as Other."""
    quarters, yq = [], (year, q)
    for _ in range(TREND_QUARTERS):
        quarters.insert(0, yq)
        yq = prev_quarter(*yq)
    sums = defaultdict(Decimal)          # (year, q, group) -> amount
    for r in (TrackerRow.objects.filter(amount__isnull=False, year__gte=quarters[0][0])
              .values("year", "quarter", "group__name").annotate(a=Sum("amount"))):
        if (r["year"], r["quarter"]) in quarters:
            sums[(r["year"], r["quarter"], r["group__name"] or NO_GROUP)] += r["a"]
    quarters = [x for x in quarters if any(k[:2] == x for k in sums)]
    by_g = defaultdict(Decimal)
    for (_, _, g), a in sums.items():
        by_g[g] += a
    top = [g for g, _ in sorted(by_g.items(), key=lambda kv: -kv[1])[:TREND_GROUPS]]
    has_other = len(by_g) > len(top)
    series = [{"name": g, "slot": i + 1} for i, g in enumerate(top)]
    if has_other:
        series.append({"name": "Other", "slot": "other"})
    cols = []
    for yq in quarters:
        vals = {g: sums.get((*yq, g), Decimal(0)) for g in top}
        if has_other:
            vals["Other"] = sum((a for (y, qq, g), a in sums.items() if (y, qq) == yq and g not in top), Decimal(0))
        cols.append({"label": _label(yq), "year": yq[0], "q": yq[1], "total": sum(vals.values(), Decimal(0)),
                     "parts": [{"name": s["name"], "slot": s["slot"], "amount": vals[s["name"]]} for s in series],
                     "picked": yq == (year, q)})
    peak = max((c["total"] for c in cols), default=Decimal(0))
    for c in cols:
        c["height"] = _pct(c["total"], peak)
        for p in c["parts"]:
            p["height"] = _pct(p["amount"], c["total"]) if c["total"] else 0
            p["share"] = _pct(p["amount"], c["total"])
        c["parts"] = [p for p in c["parts"] if p["amount"]]
        c["slices"] = pie(c["parts"], c["total"])
    return {"cols": cols, "series": series, "top": len(top), "has_other": has_other,
            "chart": line_chart(cols, [x for x in series if x["slot"] != "other"]),
            "total_chart": total_chart(cols)}


# the line chart's drawing area, in its viewBox
LC_W, LC_H, LC_LEFT, LC_RIGHT, LC_TOP, LC_BOTTOM = 560, 240, 52, 12, 12, 28


def _nice_max(v):
    """A round top for the y axis above v: 1, 2, 2.5 or 5 times a power of ten, so the 4 gridlines land on round
    amounts."""
    if v <= 0:
        return 1
    mag = 10 ** math.floor(math.log10(v))
    for m in (1, 2, 2.5, 5, 10):
        if v <= m * mag:
            return m * mag
    return 10 * mag


def line_chart(cols, series):
    """The top groups' amounts by quarter as SVG lines. Other isn't drawn: it adds up many groups and would flatten
    the lines of the single ones."""
    lines = [{**sr, "values": [next((p["amount"] for p in c["parts"] if p["name"] == sr["name"]), Decimal(0))
                               for c in cols]} for sr in series]
    return _lines(cols, lines)


TC_W, TC_H = 600, 200        # the total line next to the pie: smaller, with each point's amount on it


def total_chart(cols):
    """The quarter's total rebate by quarter as one SVG line, each point labelled with its amount."""
    return _lines(cols, [{"name": "Total rebate", "slot": "total", "values": [c["total"] for c in cols]}],
                  w=TC_W, h=TC_H, point_labels=True)


def _lines(cols, series, w=LC_W, h=LC_H, point_labels=False):
    """Series of amounts by quarter as SVG (one y axis from $0): gridlines with their labels, the quarter labels
    and, per series, its points and polyline."""
    if not cols:
        return None
    n = len(cols)
    plot_w = w - LC_LEFT - LC_RIGHT
    plot_h = h - LC_TOP - LC_BOTTOM - (14 if point_labels else 0)
    top_y = LC_TOP + (14 if point_labels else 0)
    peak = max((v for sr in series for v in sr["values"]), default=Decimal(0))
    top = _nice_max(float(peak))

    def x(i):
        return LC_LEFT + (i + 0.5) * plot_w / n

    def y(v):
        return top_y + plot_h - float(v) / top * plot_h

    ticks = [{"y": f"{y(top * k / 4):.1f}", "label": money_short(top * k / 4)} for k in range(5)]
    labels = [{"x": f"{x(i):.1f}", "label": c["label"], "picked": c["picked"]} for i, c in enumerate(cols)]
    lines = []
    for sr in series:
        pts = [{"x": f"{x(i):.1f}", "y": f"{y(a):.1f}", "label_y": f"{y(a) - 10:.1f}", "amount": a,
                "label": c["label"], "picked": c["picked"], "short": money_short(a)}
               for i, (c, a) in enumerate(zip(cols, sr["values"]))]
        lines.append({**{k: v for k, v in sr.items() if k != "values"}, "points": pts,
                      "path": " ".join(f"{p['x']},{p['y']}" for p in pts)})
    return {"w": w, "h": h, "left": LC_LEFT, "right": w - LC_RIGHT, "base": f"{y(0):.1f}",
            "label_y": h - 8, "tick_x": LC_LEFT - 8, "ticks": ticks, "labels": labels, "lines": lines,
            "point_labels": point_labels}


def money_short(v):
    """An axis label: 0 -> '$0', 50000 -> '$50k', 1250000 -> '$1.25m'."""
    v = float(v)
    if v >= 1_000_000:
        return f"${v / 1_000_000:.2f}".rstrip("0").rstrip(".") + "m"
    if v >= 1_000:
        return f"${v / 1_000:.1f}".rstrip("0").rstrip(".") + "k"
    return f"${v:.0f}"


def pie(parts, total, r=PIE_R, cx=100, cy=100):
    """SVG paths for a pie of the parts (each with "amount"), clockwise from 12 o'clock: one dict per part with
    its path "d" (a whole circle when it's the only slice)."""
    out, a0 = [], -math.pi / 2
    for p in parts:
        frac = float(p["amount"] / total) if total else 0
        a1 = a0 + frac * 2 * math.pi
        if frac >= 0.9999:
            d = f"M {cx} {cy - r} A {r} {r} 0 1 1 {cx - 0.01} {cy - r} Z"
        else:
            x0, y0 = cx + r * math.cos(a0), cy + r * math.sin(a0)
            x1, y1 = cx + r * math.cos(a1), cy + r * math.sin(a1)
            d = (f"M {cx} {cy} L {x0:.2f} {y0:.2f} A {r} {r} 0 {1 if a1 - a0 > math.pi else 0} 1 "
                 f"{x1:.2f} {y1:.2f} Z")
        out.append({**p, "d": d})
        a0 = a1
    return out


def rate_changes(year, q):
    """Rate card changes taking effect in the quarter picked and the next one: each with the rate before it, plus
    rate changes not loaded yet (proposed or agreement executed) due in that time."""
    start, _ = quarter_bounds(year, q)
    _, end = quarter_bounds(*next_quarter(year, q))
    _, picked_end = quarter_bounds(year, q)
    book = RateBook()
    out = []
    for e in (RateCardEntry.objects.filter(effective_from__range=(start, end))
              .select_related("fund", "group", "platform", "item")):
        old = book.card_rate(e.fund_id, e.platform_id, e.group_id, e.effective_from - timedelta(days=1))
        out.append({"date": e.effective_from, "group": e.group.name, "fund": e.fund.short_name or e.fund.code,
                    "platform": e.platform.display_name or e.platform.name if e.platform_id else "All platforms",
                    "old": old, "new": e.rate, "status": "On the rate card", "loaded": True, "item": e.item_id})
    for c in (RateChange.objects.filter(effective_from__range=(start, end)).exclude(status=RateChange.LOADED)
              .select_related("fund", "group", "platform")):
        old = book.card_rate(c.fund_id, c.platform_id, c.group_id, c.effective_from - timedelta(days=1))
        item = c.group.rate_card_items.filter(fund_id=c.fund_id).values_list("pk", flat=True).first()
        out.append({"date": c.effective_from, "group": c.group.name, "fund": c.fund.short_name or c.fund.code,
                    "platform": c.platform.display_name or c.platform.name if c.platform_id else "All platforms",
                    "old": old, "new": c.new_rate, "status": c.get_status_display(), "loaded": False, "item": item})
    for x in out:
        x["old_bps"], x["new_bps"] = bps(x["old"]), bps(x["new"])
        x["move"] = "new" if x["old"] is None else ("up" if x["new"] > x["old"] else "down" if x["new"] < x["old"]
                                                    else "same")
        x["diff_bps"] = bps(abs(x["new"] - x["old"])) if x["old"] is not None else ""
        x["next_quarter"] = x["date"] > picked_end
    out.sort(key=lambda x: (x["date"], x["group"].lower(), x["fund"], x["platform"]))
    return out


def report(year, q):
    rows, prev_rows = quarter_rows(year, q), quarter_rows(*prev_quarter(year, q))
    total = sum((r.amount for r in rows if r.amount is not None), Decimal(0))
    last_total = sum((r.amount for r in prev_rows if r.amount is not None), Decimal(0))
    pending = [r for r in rows if r.status not in (TrackerRow.COMPLETE, TrackerRow.NA)]
    groups = by_group(rows, prev_rows)
    t = trend(year, q)
    picked = next((c for c in t["cols"] if c["picked"]), None)
    slot = {x["name"]: x["slot"] for x in t["series"] if x["slot"] != "other"}
    for g in groups:
        g["slot"] = slot.get(g["name"])
    return {
        "total": total, "last_total": last_total if prev_rows else None,
        "change": total - last_total if prev_rows and last_total else None,
        "change_pct": _pct(total - last_total, last_total) if last_total else None,
        "prev_label": _label(prev_quarter(year, q)), "next_label": _label(next_quarter(year, q)),
        "groups": groups, "groups_paid": sum(1 for g in groups if g["amount"]),
        "rows": rows, "pending": pending,
        "pending_amount": sum((r.amount for r in pending if r.amount is not None), Decimal(0)),
        "trend": t, "pie": picked, "rate_changes": rate_changes(year, q),
        # with nothing in the quarter picked yet, the latest quarter before it that has amounts, to point to
        "latest": t["cols"][-1] if t["cols"] and not picked else None,
    }


@login_required
def reports(request):
    p = period_for(request)
    rep = report(p["year"], p["q"])
    back = urlencode({"next": request.get_full_path().split("#")[0] + "#rate-changes"})
    for x in rep["rate_changes"]:
        x["url"] = reverse("master:rate_card_item", args=[x["item"]]) + "?" + back if x["item"] else ""
    tracker = reverse("master:quarter")
    return render(request, "master/reports.html", {**p, "r": rep, "tracker_url": tracker,
                                                   "top_groups": TOP_GROUPS})


@login_required
def reports_download(request):
    from .views import _xlsx_response
    p = period_for(request)
    rep = report(p["year"], p["q"])
    status = dict(TrackerRow.STATUSES)
    groups = [[g["name"], g["amount"], g["share"] / 100, g["last"], g["change"]] for g in rep["groups"]]
    detail = [[_group_name(r), r.platform.display_name or r.platform.name, r.fund.short_name or r.fund.code,
               r.fund.code, status[r.status], r.amount] for r in rep["rows"] if r.amount is not None]
    detail.sort(key=lambda d: (d[0].lower(), d[1], d[2]))
    trend_rows = [[c["label"], part["name"], part["amount"]] for c in rep["trend"]["cols"] for part in c["parts"]]
    rates = [[x["date"], x["group"], x["fund"], x["platform"], x["old"], x["new"], x["status"]]
             for x in rep["rate_changes"]]
    sheets = [
        ("By group", ["Rebate group", f"{p['quarter']} amount ($)", "Share", f"{rep['prev_label']} amount ($)",
                      "Change ($)"], groups),
        ("Detail", ["Rebate group", "Platform", "Fund", "APIR code", "Status", "Amount ($)"], detail),
        ("Trend", ["Quarter", "Rebate group", "Amount ($)"], trend_rows),
        ("Rate changes", ["Effective from", "Rebate group", "Fund", "Platform", "Old rate", "New rate", "Status"],
         rates),
    ]
    return _xlsx_response(f"Rebate report {p['year']} Q{p['q']}.xlsx", sheets,
                          percent_cols={"By group": [3]}, rate_cols={"Rate changes": [5, 6]},
                          money_cols={"By group": [2, 4, 5], "Detail": [6], "Trend": [3]})
