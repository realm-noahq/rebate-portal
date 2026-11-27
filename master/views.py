from collections import Counter, defaultdict
from datetime import date, datetime
from io import BytesIO

from django.contrib.auth.decorators import login_required
from django.db.models import Count
from django.http import HttpResponse
from django.shortcuts import render
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from .models import CodeMapping, Fund, Platform, RateCardEntry, RateChange, RateOverride, RebateGroup, RebateLine
from .rates import ACTIVE, NOT_STARTED, REMOVED, RateBook, bps, current_quarter, quarter_bounds


# ---------------------------------------------------------------- helpers
def _as_at(request):
    raw = request.GET.get("as_at")
    if raw:
        try:
            return datetime.strptime(raw, "%Y-%m-%d").date()
        except ValueError:
            pass
    return date.today()


def _quarter(request):
    y, q = current_quarter()
    try:
        y = int(request.GET.get("year", y))
        q = int(request.GET.get("q", q))
        if q not in (1, 2, 3, 4):
            raise ValueError
    except ValueError:
        y, q = current_quarter()
    return y, q


def _lines():
    return RebateLine.objects.select_related("fund", "platform", "group").order_by("row_id")


def _label(line):
    return line.managed_portfolio or line.dealer_group


# ---------------------------------------------------------------- overview
@login_required
def overview(request):
    as_at = _as_at(request)
    book = RateBook()
    results = book.evaluate_all(_lines(), as_at)
    dup = {rid for rid, n in Counter(r.line.row_id for r in results).items() if n > 1}
    if dup:
        results = [book.evaluate(r.line, as_at, dup) for r in results]

    by_platform = {p.id: {"platform": p, "total": 0, "active": 0, "removed": 0, "not_started": 0, "overrides": 0,
                          "attention": 0} for p in Platform.objects.all()}
    for r in results:
        row = by_platform[r.line.platform_id]
        row["total"] += 1
        row[{ACTIVE: "active", REMOVED: "removed", NOT_STARTED: "not_started"}[r.status]] += 1
        row["overrides"] += r.source == "Override"
        row["attention"] += r.check != "OK"
    rows = list(by_platform.values())
    totals = {k: sum(r[k] for r in rows) for k in ("total", "active", "removed", "not_started", "overrides", "attention")}

    y, q = current_quarter(as_at)
    qs, qe = quarter_bounds(y, q)
    upcoming = (RateCardEntry.objects.select_related("fund", "platform", "group")
                .filter(effective_from__gte=qs).order_by("effective_from"))
    open_changes = RateChange.objects.exclude(status=RateChange.CLOSED).select_related("fund", "group", "platform")

    return render(request, "master/overview.html", {
        "as_at": as_at, "rows": rows, "totals": totals, "upcoming": upcoming, "open_changes": open_changes,
        "quarter": f"{y} Q{q}", "n_groups": RebateGroup.objects.count(), "n_funds": Fund.objects.count(),
        "n_mappings": CodeMapping.objects.count(), "next_row_id": RebateLine.next_row_id(),
    })


# ---------------------------------------------------------------- lines
@login_required
def lines(request):
    as_at = _as_at(request)
    f = {k: request.GET.get(k, "") for k in ("platform", "fund", "group", "status", "check", "q")}
    if "status" not in request.GET:
        f["status"] = ACTIVE
    qs = _lines()
    if f["platform"]:
        qs = qs.filter(platform_id=f["platform"])
    if f["fund"]:
        qs = qs.filter(fund_id=f["fund"])
    if f["group"]:
        qs = qs.filter(group_id=f["group"])
    if f["q"]:
        from django.db.models import Q
        t = f["q"]
        qs = qs.filter(Q(row_id__icontains=t) | Q(managed_portfolio__icontains=t) | Q(dealer_group__icontains=t)
                       | Q(portfolio_code__icontains=t) | Q(group__name__icontains=t) | Q(note__icontains=t))
    book = RateBook()
    results = book.evaluate_all(qs, as_at)
    if f["status"]:
        results = [r for r in results if r.status == f["status"]]
    if f["check"] == "issues":
        results = [r for r in results if r.check != "OK"]
    if f["check"] == "override":
        results = [r for r in results if r.source == "Override"]

    if request.GET.get("format") == "xlsx":
        return _xlsx_response(f"Rebate master as at {as_at:%Y-%m-%d}.xlsx", [("Master", *_master_sheet(results))])

    return render(request, "master/lines.html", {
        "as_at": as_at, "results": results, "f": f, "platforms": Platform.objects.all(), "funds": Fund.objects.all(),
        "groups": RebateGroup.objects.all(), "statuses": [ACTIVE, REMOVED, NOT_STARTED],
        "querystring": request.GET.urlencode(),
    })


def _master_sheet(results):
    head = ["Row ID", "Fund Code", "Fund Name", "Platform", "Rebate Group", "Dealer Group / Investment Manager",
            "Managed Account Series", "Managed Portfolio", "Portfolio Code", "Registered Scheme", "Start Date",
            "End Date", "Status", "Rate Lookup Date", "Card Rate", "Rate Override", "Applied Rate", "Rate Source",
            "Data Check", "Note"]
    rows = []
    for r in results:
        l = r.line
        rows.append([l.row_id, l.fund.code, l.fund.name, l.platform.name, l.group.name if l.group else "",
                     l.dealer_group, l.managed_account_series, l.managed_portfolio, l.portfolio_code,
                     l.registered_scheme, l.start_date, l.end_date, r.status, r.lookup_date,
                     _f(r.card_rate), _f(r.override_rate), _f(r.applied_rate), r.source, r.check, l.note])
    return head, rows


def _f(d):
    return None if d is None else float(d)


# ---------------------------------------------------------------- rates matrix
@login_required
def rates(request):
    as_at = _as_at(request)
    book = RateBook()
    funds = list(Fund.objects.all())
    platforms = {p.id: p for p in Platform.objects.all()}
    entries = RateCardEntry.objects.select_related("group").order_by("effective_from")
    keys = defaultdict(set)  # group -> {(fund_id, platform_id)}
    hist = Counter()
    for e in entries:
        keys[e.group].add((e.fund_id, e.platform_id))
        hist[(e.group_id, e.fund_id)] += 1
    active_lines = Counter()
    for r in book.evaluate_all(_lines(), as_at):
        if r.status == ACTIVE and r.line.group_id:
            active_lines[(r.line.group_id, r.line.fund_id)] += 1

    rows = []
    for g in sorted(keys, key=lambda g: g.name.lower()):
        cells = []
        for fund in funds:
            if (fund.id, None) not in keys[g] and not any(k[0] == fund.id for k in keys[g]):
                cells.append(None)
                continue
            base = book.card_rate(fund.id, None, g.id, as_at)
            exceptions = []
            for (fid, pid) in sorted(k for k in keys[g] if k[0] == fund.id and k[1] is not None):
                v = book.card_rate(fund.id, pid, g.id, as_at)
                if v is not None:
                    exceptions.append((platforms[pid].name, bps(v)))
            cells.append({"rate": bps(base) if base is not None else "", "exceptions": exceptions,
                          "history": hist[(g.id, fund.id)], "lines": active_lines[(g.id, fund.id)],
                          "fund": fund, "group": g})
        rows.append({"group": g, "cells": cells})

    recent = (RateCardEntry.objects.select_related("fund", "platform", "group")
              .exclude(reference="Opening rate").order_by("-effective_from")[:30])
    overrides = RateOverride.objects.select_related("line", "line__platform", "line__fund").order_by("-effective_from")
    return render(request, "master/rates.html", {"as_at": as_at, "funds": funds, "rows": rows, "recent": recent,
                                                 "overrides": overrides})


# ---------------------------------------------------------------- data checks
@login_required
def checks(request):
    as_at = _as_at(request)
    book = RateBook()
    all_lines = list(_lines())
    results = book.evaluate_all(all_lines, as_at)
    sections = []

    bad = [r for r in results if r.check != "OK" and r.status == ACTIVE]
    sections.append(("Active lines that need attention", "Same checks as v6's Data Check column.",
                     ["Row ID", "Platform", "Fund", "Group", "Portfolio / client", "Problem"],
                     [[r.line.row_id, r.line.platform.name, r.line.fund.code, r.line.group or "–", _label(r.line),
                       r.check] for r in bad], "error"))

    dups = (RateCardEntry.objects.values("fund__code", "group__name", "platform__name", "effective_from")
            .annotate(n=Count("id")).filter(n__gt=1))
    sections.append(("Duplicate rate card entries", "Two rates for the same fund, group, platform and date.",
                     ["Fund", "Group", "Platform", "Effective from", "Count"],
                     [[d["fund__code"], d["group__name"], d["platform__name"] or "All", d["effective_from"], d["n"]]
                      for d in dups], "error"))

    no_start = [l for l in all_lines if not l.start_date]
    sections.append(("Lines with no start date", "v6 treats these as active from the beginning of time.",
                     ["Row ID", "Platform", "Fund", "Group", "Portfolio / client"],
                     [[l.row_id, l.platform.name, l.fund.code, l.group or "–", _label(l)] for l in no_start], "info"))

    # Hub24 / Netwealth codes: master lines vs the code tables imported from the tracker
    mapped = defaultdict(dict)
    for m in CodeMapping.objects.select_related("platform", "group"):
        mapped[m.platform_id][m.code] = m
    missing_map, wrong_group = [], []
    for r in results:
        l = r.line
        if r.status != ACTIVE or not l.portfolio_code or l.platform_id not in mapped:
            continue
        # Netwealth codes are "DEALER-APIR"; the tracker looks up the dealer part (before the dash).
        m = mapped[l.platform_id].get(l.portfolio_code) or mapped[l.platform_id].get(l.portfolio_code.split("-")[0])
        if m is None:
            missing_map.append([l.row_id, l.platform.name, l.portfolio_code, _label(l), l.group or "–"])
        elif m.group_id != l.group_id:
            wrong_group.append([l.row_id, l.platform.name, l.portfolio_code, _label(l), l.group or "–", m.group])
    sections.append(("Portfolio codes with no code mapping",
                     "Active master lines whose portfolio code is not in that platform's code table, so platform "
                     "data for them would not be matched to a group.",
                     ["Row ID", "Platform", "Code", "Portfolio", "Master group"], missing_map, "warn"))
    sections.append(("Code mapping disagrees with master group", "",
                     ["Row ID", "Platform", "Code", "Portfolio", "Master group", "Mapping group"], wrong_group, "error"))

    used = {(l.group_id, l.fund_id) for l in all_lines}
    unused = [e for e in RateCardEntry.objects.select_related("fund", "group", "platform")
              if (e.group_id, e.fund_id) not in used]
    sections.append(("Rate card entries with no lines", "Rates set up for a fund and group that has no master line "
                     "(e.g. a rebate on the tracker that is missing from the master).",
                     ["Fund", "Group", "Platform", "Effective from", "Rate (bps)", "Reference"],
                     [[e.fund.code, e.group, e.platform or "All", e.effective_from, bps(e.rate), e.reference]
                      for e in unused], "warn"))

    return render(request, "master/checks.html", {"as_at": as_at, "sections": sections})


# ---------------------------------------------------------------- quarter set-up / export
def _quarter_rows(year, q):
    start, end = quarter_bounds(year, q)
    book = RateBook()
    combos = defaultdict(list)
    for line in _lines():
        segs = book.segments(line, start, end)
        if segs:
            combos[(line.platform, line.fund, line.group)].append((line, segs))
    rows = []
    for (plat, fund, grp), items in sorted(combos.items(), key=lambda kv: (kv[0][0].sort_order, kv[0][1].code,
                                                                         (kv[0][2].name.lower() if kv[0][2] else ""))):
        notes = []
        end_rates = Counter(segs[-1][2] for _, segs in items)
        rate = end_rates.most_common(1)[0][0]
        changed = {tuple((s[0], s[2]) for s in segs) for _, segs in items if len(segs) > 1}
        for pattern in changed:
            parts = []
            for i, (d, r) in enumerate(pattern):
                parts.append(f"{bps(r) or 'no rate'} bps" + (f" from {d:%d/%m}" if i else ""))
            notes.append("Rate change in quarter: " + " → ".join(parts))
        if len(end_rates) > 1:
            notes.append("Lines have different rates (overrides): " +
                         ", ".join(f"{bps(r) or 'none'} bps × {n}" for r, n in end_rates.items()))
        if grp is None:
            notes.append("No rebate group on master line(s)")
        if rate is None:
            notes.append("No rate in master")
        rows.append({"fund": fund, "platform": plat, "group": grp, "rate": rate, "lines": len(items),
                     "note": "; ".join(notes)})
    return start, end, rows


@login_required
def quarter(request):
    year, q = _quarter(request)
    start, end, rows = _quarter_rows(year, q)
    if request.GET.get("format") == "xlsx":
        head = ["Fund", "APIR code", "Rebate Period", "Platform", "Group", "Rebate rate (%)", "Status",
                "Rebate Amount ", "Note"]
        data = [[r["fund"].short_name or r["fund"].code, r["fund"].code, f"Q{q}", r["platform"].name,
                 r["group"].name if r["group"] else "", _f(r["rate"]), "Not yet start", None, r["note"]] for r in rows]
        book = RateBook()
        lines_head, lines_rows = _master_sheet([res for res in book.evaluate_all(_lines(), end)
                                                if book.segments(res.line, start, end)])
        return _xlsx_response(f"Rebate tracker lines {year} Q{q}.xlsx",
                              [("Dashboard", head, data), ("Master lines", lines_head, lines_rows)],
                              percent_cols={"Dashboard": [6]}, rate_cols={"Master lines": [15, 16, 17]})
    return render(request, "master/quarter.html", {"year": year, "q": q, "start": start, "end": end, "rows": rows,
                                                   "years": range(2024, date.today().year + 2),
                                                   "n_notes": sum(1 for r in rows if r["note"])})


def _xlsx_response(filename, sheets, percent_cols=None, rate_cols=None):
    wb = Workbook()
    wb.remove(wb.active)
    head_fill = PatternFill("solid", fgColor="1F3864")
    for title, head, rows in sheets:
        ws = wb.create_sheet(title)
        ws.append(head)
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = head_fill
        for r in rows:
            ws.append([str(v) if isinstance(v, (RebateGroup, Platform, Fund)) else v for v in r])
        for i, h in enumerate(head, 1):
            width = max([len(str(h))] + [len(str(r[i - 1])) for r in rows[:300] if r[i - 1] is not None])
            ws.column_dimensions[get_column_letter(i)].width = min(max(10, width + 2), 60)
            for cell in ws.iter_rows(min_row=2, min_col=i, max_col=i):
                if isinstance(cell[0].value, (date, datetime)):
                    cell[0].number_format = "dd/mm/yyyy"
        for col in (percent_cols or {}).get(title, []):
            for cell in ws.iter_rows(min_row=2, min_col=col, max_col=col):
                cell[0].number_format = "0.00%"
        for col in (rate_cols or {}).get(title, []):
            for cell in ws.iter_rows(min_row=2, min_col=col, max_col=col):
                cell[0].number_format = "0.0000%"
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
    buf = BytesIO()
    wb.save(buf)
    resp = HttpResponse(buf.getvalue(),
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp
