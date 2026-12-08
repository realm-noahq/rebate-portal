from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from io import BytesIO
from urllib.parse import quote, urlencode

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import Count
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter

from .forms import (AdhocChangeForm, CompletedChangeForm, LineRowFormSet, RateChangeForm, rate_change_rows,
                    tracker_impact)
from .models import (AdhocChange, CodeMapping, Fund, Platform, ProgressNote, RateCardItem, RateCardEntry, RateChange, RateOverride,
                     RebateGroup, RebateLine, TrackerRow)
from . import workings
from .period import parse_quarter, period as period_for, picked, remember
from .rates import ACTIVE, NOT_STARTED, PLANNED, REMOVED, RateBook, bps, current_quarter, quarter_bounds
from .templatetags.rebate import money


# ---------------------------------------------------------------- helpers
def _period(request):
    """The quarter picked in the header (remembered across pages). Figures are as at the quarter's first day."""
    return period_for(request)


def _quarter(request, src=None):
    return parse_quarter(request.GET if src is None else src, picked(request) if src is None else None)


@require_POST
def set_quarter(request):
    """The header's quarter picker: remember the quarter, then go back to the page it was picked on."""
    if request.POST.get("current"):
        y, q = current_quarter()
    else:
        y, q = parse_quarter(request.POST)
    remember(request, y, q)
    nxt = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        nxt = reverse("master:overview")
    return redirect(nxt)


def _lines():
    return RebateLine.objects.select_related("fund", "platform", "group").order_by("row_id")


def _label(line):
    return line.managed_portfolio or line.dealer_group


def _evaluate(as_at):
    book = RateBook()
    all_lines = list(_lines())
    results = book.evaluate_all(all_lines, as_at)
    dup = {rid for rid, n in Counter(r.line.row_id for r in results).items() if n > 1}
    if dup:
        results = [book.evaluate(r.line, as_at, dup) for r in results]
    return book, all_lines, results


def _platform_summary(results, funds):
    """Line counts per platform, plus active lines per fund."""
    rows = {p.id: {"platform": p, "total": 0, "active": 0, "removed": 0, "not_started": 0, "planned": 0, "overrides": 0,
                   "attention": 0, "by_fund": Counter()} for p in Platform.objects.all()}
    for r in results:
        row = rows[r.line.platform_id]
        row["total"] += 1
        row[{ACTIVE: "active", REMOVED: "removed", NOT_STARTED: "not_started", PLANNED: "planned"}[r.status]] += 1
        row["overrides"] += r.source == "Override"
        row["attention"] += r.check != "OK"
        if r.status == ACTIVE:
            row["by_fund"][r.line.fund_id] += 1
    rows = list(rows.values())
    for row in rows:
        row["fund_counts"] = [row["by_fund"][f.id] for f in funds]
    totals = {k: sum(r[k] for r in rows) for k in ("total", "active", "removed", "not_started", "planned", "overrides",
                                             "attention")}
    totals["fund_counts"] = [sum(r["by_fund"][f.id] for r in rows) for f in funds]
    return rows, totals


# ---------------------------------------------------------------- overview
@login_required
def overview(request):
    """Home: the work for the quarter picked in the header – Tracker progress, rate changes, agreements to watch and
    data health. Everything is worked out as at the first day of that quarter."""
    period = _period(request)
    as_at = period["as_at"]

    if request.method == "POST" and request.POST.get("action") == "add_mapping":
        ids = [int(x) for x in request.POST.getlist("line_id") if x.isdigit()]
        lines = list(_lines().filter(id__in=ids))
        added, skipped = add_mappings_for(lines)
        if added:
            messages.success(request, f"Added {len(added)} code mapping{'s' if len(added) != 1 else ''}: "
                                      + "; ".join(added) + ".")
        if skipped:
            messages.warning(request, "Not added: " + "; ".join(skipped) + ".")
        if not added and not skipped:
            messages.info(request, "Nothing to add – those codes are already mapped.")
        return redirect(reverse("master:overview") + f"?{period['period_qs']}#checks")

    year, q = period["year"], period["q"]
    q_start, q_end = quarter_bounds(year, q)
    book, all_lines, results = _evaluate(as_at)
    qs = period["period_qs"]

    # 1. Quarter progress: how much of the Tracker is done, and the rows waiting for an eye check
    #    (the detail and the review itself are on the Tracker tab)
    _, _, t_rows = _quarter_rows(year, q)
    _with_tracking(year, q, t_rows)
    tracker_url = reverse("master:quarter")
    t_counts = Counter(r["status"] for r in t_rows)
    t_todo = len(t_rows) - t_counts[TrackerRow.NA]
    t_amount = sum((r["amount"] for r in t_rows if r["amount"] is not None), Decimal("0"))
    eye_check = [{"row": r, "url": f"{tracker_url}?" + urlencode(
                    {"platform": r["platform"].id, "fund": r["fund"].id, "group": r["group"].id if r["group"] else "",
                     **dict(year=year, q=q)})}
                 for r in t_rows if r["status"] == TrackerRow.EYE_CHECK]

    # 2. Rates: changes still to act on, and what changes in the quarter
    open_changes = list(RateChange.objects.exclude(status=RateChange.LOADED)
                        .select_related("fund", "group", "platform").order_by("effective_from"))
    for c in open_changes:
        c.due = c.effective_from <= q_end      # in force by the end of the quarter, so the Tracker needs it
    in_quarter = []
    for e in (RateCardEntry.objects.filter(effective_from__range=(q_start, q_end))
              .select_related("fund", "group", "platform").order_by("effective_from")):
        old = book.card_rate(e.fund_id, e.platform_id, e.group_id, e.effective_from - timedelta(days=1))
        in_quarter.append({"kind": "Rate card", "date": e.effective_from, "fund": e.fund, "group": e.group,
                           "platform": e.platform, "old": old, "new": e.rate, "move": _rate_move(old, e.rate),
                           "lines": None})
    adhoc = list(AdhocChange.objects.filter(year=year, quarter=q).select_related("fund", "group", "platform")
                 .annotate(n=Count("overrides")))
    for a in adhoc:
        old = book.card_rate(a.fund_id, a.platform_id, a.group_id, q_start)
        in_quarter.append({"kind": "Ad hoc", "date": q_start, "fund": a.fund, "group": a.group, "platform": a.platform,
                           "old": old, "new": a.rate, "move": _rate_move(old, a.rate), "lines": a.n})
    moves = Counter(r["move"][0] for r in in_quarter if r["kind"] == "Rate card")

    # 3. Agreements to watch: rate cards with no lines yet, planned lines, lines starting or ending in the quarter
    no_lines = []
    for item in (RateCardItem.objects.annotate(n=Count("lines")).filter(n=0)
                 .select_related("fund", "group").order_by("group__name", "fund__code")):
        rate = book.card_rate(item.fund_id, None, item.group_id, as_at)
        here = reverse("master:overview") + f"?{qs}#watch"
        no_lines.append({"item": item, "rate": rate,
                         "url": reverse("master:rate_card_item", args=[item.pk]) + "?" + urlencode({"next": here}),
                         "pending": sum(1 for c in open_changes if (c.group_id, c.fund_id) == (item.group_id, item.fund_id)),
                         "add_url": reverse("master:add_lines") + "?" + urlencode(
                             {"fund": item.fund_id, "group": item.group_id, "next": here})})
    items = {(i.group_id, i.fund_id) for i in RateCardItem.objects.all()}
    planned = [{"line": l, "ready": (l.group_id, l.fund_id) in items} for l in all_lines if l.planned]
    movers = sorted(
        [("Starts", l.start_date, l) for l in all_lines
         if not l.planned and l.start_date and q_start <= l.start_date <= q_end] +
        [("Ends", l.end_date, l) for l in all_lines
         if not l.planned and l.end_date and q_start <= l.end_date <= q_end],
        key=lambda m: (m[1], m[2].row_id))
    new_lines = sum(1 for m in movers if m[0] == "Starts")

    def line_url(l):
        return f"{reverse('master:lines')}?{urlencode({'search': l.row_id, 'status': ''})}&{qs}#line-{quote(l.row_id)}"
    for p in planned:
        p["url"] = line_url(p["line"])
    movers = [{"change": c, "date": d, "line": l, "url": line_url(l)} for c, d, l in movers]

    # 4. Data health: the checks, as a safety net
    sections = _check_sections(results, all_lines, period)
    issues = sum(len(s["rows"]) for s in sections if s["level"] in ("error", "warn"))

    return render(request, "master/overview.html", {
        **period, "countdown": _next_quarter_countdown(),
        # N/A rows (nothing to pay this quarter) are left out of the count of rows to complete
        "t_total": t_todo, "t_amount": t_amount, "eye_check": eye_check, "t_na": t_counts[TrackerRow.NA],
        "t_complete": t_counts[TrackerRow.COMPLETE], "t_eye": t_counts[TrackerRow.EYE_CHECK],
        "t_pct": round(100 * t_counts[TrackerRow.COMPLETE] / t_todo) if t_todo else 0,
        "t_status": [(code, label, t_counts[code]) for code, label in TrackerRow.STATUSES],
        "open_changes": open_changes, "n_due": sum(c.due for c in open_changes),
        "in_quarter": in_quarter, "increases": moves["ok"], "decreases": moves["warn"],
        "adhoc_count": len(adhoc), "adhoc_lines": sum(a.n for a in adhoc),
        "no_lines": no_lines, "planned": planned, "movers": movers, "new_lines": new_lines,
        "n_ends": len(movers) - new_lines, "n_watch": len(no_lines) + len(planned),
        "sections": sections, "issues": issues,
        "failing": [s for s in sections if s["rows"]], "passing": [s for s in sections if not s["rows"]],
    })


def _next_quarter_countdown(today=None):
    """Days from today until the next quarter starts (always from today, whichever quarter is picked)."""
    today = today or date.today()
    y, q = current_quarter(today)
    start = quarter_bounds(y, q)[1] + timedelta(days=1)
    ny, nq = current_quarter(start)
    return {"days": (start - today).days, "start": start, "label": f"{ny} Q{nq}"}


# ---------------------------------------------------------------- lines
@login_required
def lines(request):
    period = _period(request)
    as_at = period["as_at"]
    f = {k: request.GET.get(k, "") for k in ("platform", "fund", "group", "status", "check", "search")}
    if "status" not in request.GET:
        f["status"] = ACTIVE
    qs = _lines()
    if f["platform"]:
        qs = qs.filter(platform_id=f["platform"])
    if f["fund"]:
        qs = qs.filter(fund_id=f["fund"])
    if f["group"]:
        qs = qs.filter(group_id=f["group"])
    if f["search"]:
        from django.db.models import Q
        t = f["search"]
        qs = qs.filter(Q(row_id__icontains=t) | Q(managed_portfolio__icontains=t) | Q(dealer_group__icontains=t)
                       | Q(portfolio_code__icontains=t) | Q(group__name__icontains=t) | Q(note__icontains=t))
    book = RateBook()
    results = book.evaluate_all(qs, as_at)
    if f["status"]:
        results = [r for r in results if r.status == f["status"]]
    if f["check"] == "issues":
        results = [r for r in results if r.check != "OK"]
    if f["check"] == "new":
        q_start, q_end = quarter_bounds(period["year"], period["q"])
        results = [r for r in results if r.line.start_date and q_start <= r.line.start_date <= q_end]
    if f["check"] == "override":
        results = [r for r in results if r.source == "Override"]

    if request.GET.get("format") == "xlsx":
        return _xlsx_response(f"Rebate master {period['quarter']} (as at {as_at:%Y-%m-%d}).xlsx", [("Master", *_master_sheet(results))])

    filtered = any(f[k] for k in ("platform", "fund", "group", "check", "search")) or f["status"] != ACTIVE
    # one foldable section per platform, its lines by fund then group
    by_platform = {}
    for r in results:
        by_platform.setdefault(r.line.platform_id, []).append(r)
    sections = []
    for rows in by_platform.values():
        rows.sort(key=lambda r: (r.line.fund.code, (r.line.group.name.lower() if r.line.group else ""), r.line.row_id))
        sections.append({"platform": rows[0].line.platform, "rows": rows,
                         "funds": len({r.line.fund_id for r in rows}),
                         "groups": len({r.line.group_id for r in rows if r.line.group_id}),
                         "attention": sum(r.check != "OK" for r in rows)})
    sections.sort(key=lambda s: s["platform"].name.lower())
    narrowed = any(f[k] for k in ("platform", "fund", "group", "check", "search"))
    return render(request, "master/lines.html", {
        "filtered": filtered, "sections": sections, "open_all": narrowed or len(sections) == 1,
        **period, "results": results, "f": f, "platforms": Platform.objects.all(), "funds": Fund.objects.all(),
        "groups": RebateGroup.objects.all(), "statuses": [ACTIVE, REMOVED, NOT_STARTED, PLANNED],
        "querystring": request.GET.urlencode(),
    })


ADD_ROWS = 1   # the page opens with one row; + Add row (or pasting from Excel) adds more


@login_required
def add_lines(request):
    """Add master lines: one row to start with, more added as needed (Excel rows can be pasted in). Blank rows are
    ignored; Row IDs are given in order when the lines are saved. Nothing is saved unless every filled row is valid.
    ?fund= / ?platform= / ?group= fill in the first row (used by the Overview checks)."""
    from django.db import transaction
    from .templatetags.rebate import safe_next
    back = safe_next(request) or reverse("master:lines")
    if request.method == "POST":
        formset = LineRowFormSet(request.POST, queryset=RebateLine.objects.none())
        filled = [f for f in formset.forms if f.has_changed()]
        if formset.is_valid() and filled:
            with transaction.atomic():
                lines = []
                for form in filled:
                    line = form.save(commit=False)
                    line._change_reason = "Added on Portfolio coverage (Add lines)"
                    line.save()
                    lines.append(line)
            ids = lines[0].row_id if len(lines) == 1 else f"{lines[0].row_id} to {lines[-1].row_id}"
            messages.success(request, f"Added {len(lines)} line{'s' if len(lines) != 1 else ''}: {ids}.")
            return redirect(back)
        if formset.is_valid():
            messages.error(request, "Every row is blank – nothing to add.")
    else:
        start = {k: request.GET[k] for k in ("fund", "platform", "group") if request.GET.get(k, "").isdigit()}
        formset = LineRowFormSet(queryset=RebateLine.objects.none(), initial=[start] if start else None)
        formset.extra = ADD_ROWS
    return render(request, "master/add_lines.html", {
        "formset": formset, "back": back, "next_id": RebateLine.next_row_id(),
        # other names a pasted cell may use for each choice (fund code or short name, platform display name…)
        "aliases": {"fund": {f.pk: [f.code, f.short_name, f.name] for f in Fund.objects.all()},
                    "platform": {p.pk: [p.name, p.display_name] for p in Platform.objects.all()},
                    "group": {g.pk: [g.name] for g in RebateGroup.objects.all()}},
        "has_errors": request.method == "POST" and any(f.errors for f in formset.forms),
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


def _rate_move(old, new):
    """What a rate change does, for its label: (css class, text)."""
    if new is None:
        return ("muted", "Rate removed")
    if old is None:
        return ("info", "New rebate")      # a first rate for this fund / group / platform
    if new > old:
        return ("ok", "↑ Increase")
    if new < old:
        return ("warn", "↓ Decrease")
    return ("muted", "No change")


# ---------------------------------------------------------------- rates
@login_required
def rates(request):
    """Records by platform and fund, rate card changes (with the Add rate change pop-up), overrides,
    and current rates by rebate group."""
    period = _period(request)
    as_at = period["as_at"]
    rates_url = reverse("master:rates") + f"?{period['period_qs']}"
    # Open on a rate card comes back here, to the same view (rates.html puts the filter and scroll back)
    card_back = "?" + urlencode({"next": request.get_full_path().split("#")[0] + "#rate-card-return"})
    rc_rows, dialog_open, editing = [RateChangeForm(auto_id=False)], False, None
    adhoc_initial = {"year": period["year"], "quarter": period["q"]}
    adhoc_form, adhoc_open = AdhocChangeForm(initial=adhoc_initial), False
    done_form, done_entry = None, None   # the Completed rate change window (correct it / move it back)

    if request.method == "POST" and request.POST.get("form_kind") == "done":
        done_entry = get_object_or_404(RateCardEntry.objects.select_related("fund", "group", "platform"),
                                       pk=request.POST.get("entry_id"))
        done_form = CompletedChangeForm(request.POST, request.FILES, entry=done_entry, auto_id="done-%s")
        if done_form.is_valid():
            e, action = done_entry, done_form.cleaned_data["action"]
            label = f"{e.group} {e.fund.short_name or e.fund.code}{f' on {e.platform.name}' if e.platform else ''}"
            rc = done_form.save()
            if action == CompletedChangeForm.CORRECT:
                messages.success(request, f"Corrected {label}: {bps(e.rate)} bps from {e.effective_from:%d/%m/%Y}. "
                                          "The rate card is updated; the reason is in History.")
            else:
                messages.success(request, f"Moved {label} back to {rc.get_status_display()} and took its rate off the "
                                          "rate card. Complete it again when it's ready.")
            return redirect(rates_url + "#changes")
    if request.method == "POST" and request.POST.get("form_kind") == "card":
        # take a wrong entry off the rate card (e.g. a rate set up for a group that has no lines); history keeps it
        e = get_object_or_404(RateCardEntry, pk=request.POST.get("entry_id"))
        problem = e.removal_problem()
        if problem:
            messages.error(request, f"Not removed. {problem}")
            return redirect(rates_url + "#rate-card")
        label = (f"{e.group} {e.fund.short_name or e.fund.code}{f' on {e.platform.name}' if e.platform else ''} "
                 f"{bps(e.rate) if e.rate is not None else '–'} bps from {e.effective_from:%d/%m/%Y}")
        e._change_reason = "Removed from the rate card on the Rates tab"
        e.delete()
        messages.success(request, f"Removed from the rate card: {label}.")
        return redirect(rates_url + "#rate-card")
    if request.method == "POST" and request.POST.get("form_kind") == "adhoc":
        if request.POST.get("action") == "delete_adhoc":
            ac = get_object_or_404(AdhocChange, pk=request.POST.get("adhoc_id"))
            label, n = str(ac), ac.overrides.count()
            ac.delete()
            messages.success(request, f"Removed ad hoc change {label} ({n} line{'s' if n != 1 else ''}).")
            return redirect(rates_url + "#changes")
        if request.POST.get("action") == "delete_override":
            o = get_object_or_404(RateOverride, pk=request.POST.get("override_id"), adhoc__isnull=True)
            label = str(o)
            o.delete()
            messages.success(request, f"Removed override {label}.")
            return redirect(rates_url + "#changes")
        adhoc_form = AdhocChangeForm(request.POST)
        if adhoc_form.is_valid():
            ac = adhoc_form.save()
            n = ac.overrides.count()
            messages.success(request, f"Saved ad hoc change: {ac.group} {ac.fund.short_name or ac.fund.code} at "
                                      f"{bps(ac.rate)} bps for {ac.period} on {n} line{'s' if n != 1 else ''}. "
                                      f"The rate card is unchanged.")
            return redirect(rates_url + "#changes")
        adhoc_open = True
    elif request.method == "POST" and request.POST.get("form_kind") != "done":
        pk = request.POST.get("change_id") or None
        editing = get_object_or_404(RateChange, pk=pk) if pk else None
        if editing and editing.is_loaded:
            messages.error(request, "That rate change is already loaded into the rate card, so it can't be changed. "
                                    "Add a new rate change instead.")
            return redirect(rates_url + "#changes")
        if request.POST.get("action") == "delete" and editing:
            label = str(editing)
            editing.delete()
            messages.success(request, f"Deleted rate change {label}.")
            return redirect(rates_url + "#changes")
        # one form per row; status, agreement file and notes are shared by every row. All rows save or none do.
        rc_rows = rate_change_rows(request.POST, request.FILES, editing)
        valid = [f.is_valid() for f in rc_rows]
        unique = _no_duplicate_rows([(n, f) for n, (f, ok) in enumerate(zip(rc_rows, valid), 1) if ok])
        if all(valid) and unique:
            with transaction.atomic():
                saved = []
                for i, f in enumerate(rc_rows):
                    if i and saved[0].agreement_file:   # one agreement covers every row: they share the one file
                        f.instance.agreement_file = saved[0].agreement_file.name
                    saved.append(f.save())
            rc = saved[0]

            def what(x):
                return (f"{x.group} {x.fund.short_name or x.fund.code}{f' on {x.platform}' if x.platform else ''} "
                        f"→ {bps(x.new_rate)} bps from {x.effective_from:%d/%m/%Y}")
            if len(saved) == 1:
                msg = f"Saved rate change: {what(rc)} ({rc.get_status_display()})."
            else:
                msg = f"Saved {len(saved)} rate changes ({rc.get_status_display()}): " + "; ".join(map(what, saved)) + "."
            if rc.is_loaded:
                msg += " Added to the rate card."
            messages.success(request, msg)
            return redirect(rates_url + "#changes")
        dialog_open = True
    elif request.GET.get("change"):
        dialog_open = True
        if request.GET["change"] != "new":
            editing = RateChange.objects.filter(pk=request.GET["change"]).exclude(status=RateChange.LOADED).first()
            if editing:
                rc_rows = [RateChangeForm(instance=editing, auto_id=False)]

    book, _, results = _evaluate(as_at)
    funds = list(Fund.objects.all())
    platform_rows, platform_totals = _platform_summary(results, funds)
    platforms = {p.id: p for p in Platform.objects.all()}

    entries = list(RateCardEntry.objects.select_related("fund", "group", "platform").order_by("effective_from"))
    line_counts = defaultdict(Counter)   # (group, fund) -> {status: lines}
    for r in results:
        if r.line.group_id:
            line_counts[(r.line.group_id, r.line.fund_id)][r.status] += 1

    # every rate for a group × fund, newest first, for the pop-up on the rate card
    card_history = defaultdict(list)
    for e in reversed(entries):
        card_history[f"{e.group_id}-{e.fund_id}"].append({
            "id": e.pk, "from": f"{e.effective_from:%d/%m/%Y}" if e.effective_from else "–",
            "platform": e.platform.name if e.platform else "All platforms",
            "rate": bps(e.rate) if e.rate is not None else "–", "reference": e.reference, "note": e.note,
            "future": bool(e.effective_from and e.effective_from > as_at)})


    # Rate changes – one list of both kinds:
    #   rate card changes still in progress first, then loaded rate card entries and ad hoc changes (one quarter
    #   only), newest first. A rate card entry is a change if it came through the register or replaced an earlier
    #   rate; a first rate with neither was the starting rate and is shown on the Rate card only.
    pending = list(RateChange.objects.exclude(status=RateChange.LOADED).select_related("fund", "group", "platform"))
    changes_by_entry = {rc.rate_card_entry_id: rc for rc in RateChange.objects.filter(rate_card_entry__isnull=False)}
    change_rows = [{"kind": "pending", "type": "card", "date": rc.effective_from, "fund": rc.fund, "group": rc.group,
                    "platform": rc.platform, "old": rc.old_rate, "new": rc.new_rate, "status": rc.get_status_display(),
                    "status_code": rc.status, "change": rc, "file": rc.agreement_file, "reference": rc.notes}
                   for rc in pending]
    done = []
    loaded = [e for e in entries if e.id in changes_by_entry or
              book.card_rate(e.fund_id, e.platform_id, e.group_id, e.effective_from - timedelta(days=1)) is not None]
    for e in sorted(loaded, key=lambda e: e.effective_from, reverse=True)[:40]:
        rc = changes_by_entry.get(e.id)
        done.append({
            "kind": "loaded", "type": "card", "date": e.effective_from, "fund": e.fund, "group": e.group,
            "platform": e.platform,
            "old": book.card_rate(e.fund_id, e.platform_id, e.group_id, e.effective_from - timedelta(days=1)),
            "new": e.rate, "status": "Completed", "status_code": RateChange.LOADED, "change": rc, "entry": e,
            "file": rc.agreement_file if rc else None, "reference": e.reference})
    for a in (AdhocChange.objects.select_related("fund", "group", "platform").annotate(n_lines=Count("overrides"))):
        start, end = quarter_bounds(a.year, a.quarter)
        done.append({
            "kind": "adhoc", "type": "adhoc", "date": start, "fund": a.fund, "group": a.group, "platform": a.platform,
            "old": book.card_rate(a.fund_id, a.platform_id, a.group_id, start), "new": a.rate,
            "status": f"{a.period} only",
            "status_code": "current" if start <= as_at <= end else ("ended" if end < as_at else "upcoming"),
            "adhoc": a, "reference": a.reason})
    change_rows += sorted(done, key=lambda r: r["date"], reverse=True)
    for r in change_rows:
        r["move"] = _rate_move(r["old"], r["new"])
    n_card = sum(r["type"] == "card" for r in change_rows)

    # the rate card: one row per agreement (rebate group × fund), grouped by rebate group
    fund_order = {f.id: n for n, f in enumerate(funds)}
    by_item = defaultdict(list)
    for e in entries:
        by_item[(e.group_id, e.fund_id)].append(e)
    pending_by = Counter((rc.group_id, rc.fund_id) for rc in pending)
    card_rows = []
    for item in sorted(RateCardItem.objects.select_related("fund", "group"),
                       key=lambda i: (i.group.name.lower(), fund_order.get(i.fund_id, 0))):
        key = (item.group_id, item.fund_id)
        mine = by_item[key]
        base = [e for e in mine if e.platform_id is None]
        current = [e for e in base if e.effective_from <= as_at]
        upcoming = [e for e in base if e.effective_from > as_at]
        exceptions = []
        for pid in sorted({e.platform_id for e in mine if e.platform_id}, key=lambda p: platforms[p].name):
            v = book.card_rate(item.fund_id, pid, item.group_id, as_at)
            if v is not None:
                exceptions.append((platforms[pid].name, bps(v)))
        n = line_counts[key]
        rate = book.card_rate(item.fund_id, None, item.group_id, as_at)
        card_rows.append({
            "item": item, "group": item.group, "fund": item.fund, "key": f"{item.group_id}-{item.fund_id}",
            "rate": bps(rate) if rate is not None else "", "since": current[-1].effective_from if current else None,
            "next": upcoming[0] if upcoming else None, "exceptions": exceptions,
            "lines": n[ACTIVE], "not_started": n[NOT_STARTED], "all_lines": sum(n.values()),
            "pending": pending_by[key], "url": reverse("master:rate_card_item", args=[item.pk]) + card_back})
    for r in card_rows:   # agreements whose lines have all ended are hidden (kept for their history)
        r["idle"] = r["all_lines"] > 0 and not (r["lines"] or r["not_started"])
    for prev, r in zip([None] + card_rows, card_rows):
        r["first_of_group"] = prev is None or prev["group"] != r["group"]
    overrides = (RateOverride.objects.filter(adhoc__isnull=True)
                 .select_related("line", "line__platform", "line__fund").order_by("-effective_from"))
    return render(request, "master/rates.html", {
        "adhoc_form": adhoc_form, "adhoc_open": adhoc_open,
        "n_card": n_card, "n_adhoc": len(change_rows) - n_card,
        "adhoc_selected": [int(x) for x in request.POST.getlist("lines") if x.isdigit()] if adhoc_open else [],
        **period, "funds": funds, "platform_rows": platform_rows, "platform_totals": platform_totals,
        "card_rows": card_rows, "change_rows": change_rows, "overrides": overrides,
        "card_history": dict(card_history),
        "n_live_cards": sum(1 for r in card_rows if r["lines"]),
        "n_idle_cards": sum(1 for r in card_rows if r["idle"]),
        "card_names": {r["key"]: {"group": r["group"].name, "fund": str(r["fund"]),
                                  "group_id": r["group"].pk, "fund_id": r["fund"].pk,
                                  "rate": r["rate"], "lines": r["lines"], "url": r["url"]}
                       for r in card_rows},
        "rc_rows": rc_rows, "form": rc_rows[0], "dialog_open": dialog_open, "editing": editing,
        "rc_failed": len(rc_rows) > 1 and any(f.is_bound and f.errors for f in rc_rows),
        "rc_options": _rate_change_options(),
        "done_form": done_form or CompletedChangeForm(entry=RateCardEntry(rate=Decimal(0)), auto_id="done-%s"),
        "done_entry": done_entry,
        "rc_done": {r["entry"].pk: {
            "summary": (f"{r['fund'].short_name or r['fund'].code} · {r['group']} · {r['platform'] or 'All platforms'}"
                        f" – {bps(r['old']) if r['old'] is not None else 'none'} → {bps(r['new'])} bps"
                        f" from {r['date']:%d/%m/%Y}"),
            "effective_from": r["date"].isoformat(), "new_rate_bps": bps(r["new"]),
            "notes": r["change"].notes if r["change"] else r["entry"].note,
            "file": r["change"].agreement_name if r["change"] else "", "in_register": bool(r["change"])}
            for r in change_rows if r["kind"] == "loaded"},
        "rc_pending": {rc.pk: {"fund": rc.fund_id, "group": rc.group_id, "platform": rc.platform_id or "",
                               "effective_from": rc.effective_from.isoformat(), "new_rate_bps": bps(rc.new_rate),
                               "status": rc.status, "notes": rc.notes, "file": rc.agreement_name}
                       for rc in pending},
    })


@login_required
def rate_change_impact(request):
    """JSON for the Completed rate change window: Tracker quarters with progress that correcting the entry to the
    given date (or moving it back, with no date) would affect."""
    e = get_object_or_404(RateCardEntry, pk=request.GET.get("entry"))
    dates = [e.effective_from]
    if request.GET.get("date"):
        try:
            dates.append(datetime.strptime(request.GET["date"], "%Y-%m-%d").date())
        except ValueError:
            pass
    return JsonResponse({"impact": tracker_impact(e, dates)})


def _no_duplicate_rows(rows):
    """Two rows for the same fund, group, platform and date can't both be saved: mark the later one.
    rows: (row number, valid form) pairs."""
    seen, ok = {}, True
    for i, f in rows:
        d = f.cleaned_data
        key = (d["fund"].pk, d["group"].pk, d["platform"].pk if d.get("platform") else None, d["effective_from"])
        if key in seen:
            f.add_error("effective_from", f"Same fund, group, platform and date as row {seen[key]}.")
            ok = False
        seen.setdefault(key, i)
    return ok


def _rate_change_options():
    """For the pop-up: which groups go with each fund, and which platforms with each fund + group."""
    tree = defaultdict(lambda: defaultdict(set))
    for fund_id, group_id, platform_id in (RebateLine.objects.exclude(group__isnull=True)
                                           .values_list("fund_id", "group_id", "platform_id")):
        tree[fund_id][group_id].add(platform_id)
    for fund_id, group_id, platform_id in RateCardEntry.objects.values_list("fund_id", "group_id", "platform_id"):
        platforms_for_group = tree[fund_id][group_id]  # lists the group even when it has no lines
        if platform_id:
            platforms_for_group.add(platform_id)
    return {f: {g: sorted(p) for g, p in groups.items()} for f, groups in tree.items()}


@login_required
def adhoc_lines(request):
    """JSON for the ad hoc pop-up: lines for the fund + group (+ platform) that are live in the chosen quarter."""
    try:
        fund_id, group_id = int(request.GET["fund"]), int(request.GET["group"])
        platform_id = int(request.GET["platform"]) if request.GET.get("platform") else None
        year, q = int(request.GET["year"]), int(request.GET["quarter"])
        start, end = quarter_bounds(year, q)
    except (KeyError, ValueError):
        return JsonResponse({"lines": []})
    qs = _lines().filter(fund_id=fund_id, group_id=group_id)
    if platform_id:
        qs = qs.filter(platform_id=platform_id)
    book = RateBook()
    taken = set(RateOverride.objects.filter(line__in=qs, effective_from=start).values_list("line_id", flat=True))
    out = []
    for line in qs:
        if not book.segments(line, start, end):
            continue
        out.append({"id": line.id, "row_id": line.row_id, "platform": line.platform.name, "label": _label(line),
                    "rate_bps": bps(book.rate_on(line, start)), "taken": line.id in taken})
    return JsonResponse({"lines": out, "period": f"{start:%d/%m/%Y} – {end:%d/%m/%Y}"})


@login_required
def current_rate(request):
    """JSON for the pop-up: the rate in force the day before the change date (today if no date)."""
    try:
        fund_id = int(request.GET["fund"])
        group_id = int(request.GET["group"])
        platform_id = int(request.GET["platform"]) if request.GET.get("platform") else None
        eff = datetime.strptime(request.GET["date"], "%Y-%m-%d").date() if request.GET.get("date") else None
    except (KeyError, ValueError):
        return JsonResponse({"rate_bps": None, "label": ""})
    on = eff - timedelta(days=1) if eff else date.today()
    book = RateBook()
    specific = book.card.get((fund_id, platform_id, group_id)) if platform_id else None
    rate = book.card_rate(fund_id, platform_id, group_id, on)
    if rate is None:
        return JsonResponse({"rate_bps": None, "label": "No current rate"})
    which = "platform rate" if (specific and specific.at(on)[0]) else "all-platforms rate"
    return JsonResponse({"rate_bps": bps(rate), "label": f"{bps(rate)} bps ({which} on {on:%d/%m/%Y})"})


# ---------------------------------------------------------------- data checks (shown on the overview)
def mapping_code(line):
    """The code a platform's data file uses for this line.

    Netwealth lines carry "DEALER-APIR" (e.g. ALLINV-OMF3725AU) but the data is matched on the dealer code before
    the dash, as the tracker does. Other platforms (HUB24) use the portfolio code as it is."""
    if line.platform.name == "Netwealth" and "-" in line.portfolio_code:
        return line.portfolio_code.split("-")[0]
    return line.portfolio_code


def add_mappings_for(lines):
    """Create the missing code-table entries for these lines. Returns (added, skipped messages)."""
    added, skipped = [], []
    for line in lines:
        if not (line.group_id and line.portfolio_code):
            skipped.append(f"{line.row_id} has no group or portfolio code")
            continue
        code = mapping_code(line)
        existing = CodeMapping.objects.filter(platform=line.platform, code=code).select_related("group").first()
        if existing:
            if existing.group_id != line.group_id:
                skipped.append(f"{line.platform.name} {code} is already mapped to {existing.group}")
            continue
        same_code = RebateLine.objects.filter(platform=line.platform, portfolio_code=line.portfolio_code).count()
        m = CodeMapping(platform=line.platform, code=code, group=line.group,
                        line=line if (code == line.portfolio_code and same_code == 1) else None,
                        description=_label(line)[:255], note=f"Added from data checks (line {line.row_id})")
        m._change_reason = "Added from Home data checks"
        m.save()
        added.append(f"{line.platform.name} {code} → {line.group}")
    return added, skipped


def _check_sections(results, all_lines, period):
    """The data checks on Home (Data health). Every row gets buttons ("links") that jump to where it is fixed."""
    sections = []
    back = urlencode({"next": reverse("master:overview") + f"?{period['period_qs']}#checks"})

    def go_to_line(row_id):
        # Portfolio coverage, filtered to this line (any status) in the chosen quarter, with the row highlighted
        q = urlencode({"search": row_id, "status": ""})
        return ("Go to line", f"{reverse('master:lines')}?{q}&{period['period_qs']}#line-{quote(row_id)}")

    def card_link(group_id, fund_id):
        # the rate card on the Rates tab, with this group × fund's rates open
        return f"{reverse('master:rates')}?{period['period_qs']}#rate-card-{group_id}-{fund_id}"

    def admin(name, *args, query=None):
        # forms get ?next= so Save / Back return here; list pages treat unknown parameters as an error, so not those
        parts = [urlencode(query or {}), "" if name.endswith("_changelist") else back]
        return reverse(f"admin:master_{name}", args=args) + "?" + "&".join(p for p in parts if p)

    def add(title, help_text, head, rows, level, action=None, links=None):
        # links: one list of (label, url) buttons per row
        sections.append({"title": title, "help": help_text, "head": head, "rows": rows, "level": level,
                         "action": action, "links": links if rows else None})

    bad = [r for r in results if r.check != "OK" and r.status == ACTIVE]
    add("Active lines that need attention", "Live lines with something missing or inconsistent: no rate, no "
        "rebate group, or a fund / platform / code problem.",
        ["Row ID", "Platform", "Fund", "Group", "Portfolio / client", "Problem"],
        [[r.line.row_id, r.line.platform.name, r.line.fund.code, r.line.group or "–", _label(r.line), r.check]
         for r in bad], "error",
        links=[[go_to_line(r.line.row_id), ("Edit line", admin("rebateline_change", r.line.pk))] for r in bad])

    dups = list(RateCardEntry.objects.values("fund_id", "group_id", "platform_id", "fund__code", "group__name",
                                             "platform__name", "effective_from").annotate(n=Count("id")).filter(n__gt=1))
    add("Duplicate rate card entries", "Two rates for the same fund, group, platform and date.",
        ["Fund", "Group", "Platform", "Effective from", "Count"],
        [[d["fund__code"], d["group__name"], d["platform__name"] or "All", d["effective_from"], d["n"]]
         for d in dups], "error",
        links=[[("Show rates", card_link(d["group_id"], d["fund_id"]))] for d in dups])

    # Hub24 / Netwealth codes: master lines vs the code tables imported from the tracker
    mapped = defaultdict(dict)
    for m in CodeMapping.objects.select_related("platform", "group"):
        mapped[m.platform_id][m.code] = m
    missing_map, missing_ids, wrong_group, wrong_links = [], [], [], []
    for r in results:
        l = r.line
        if r.status != ACTIVE or not l.portfolio_code or l.platform_id not in mapped:
            continue
        m = mapped[l.platform_id].get(l.portfolio_code) or mapped[l.platform_id].get(mapping_code(l))
        if m is None:
            will_add = f"{mapping_code(l)} → {l.group}" if l.group_id else "– (line has no group)"
            missing_map.append([l.row_id, l.platform.name, l.portfolio_code, _label(l), l.group or "–", will_add])
            missing_ids.append(l.id if l.group_id else None)
        elif m.group_id != l.group_id:
            wrong_group.append([l.row_id, l.platform.name, l.portfolio_code, _label(l), l.group or "–", m.group])
            wrong_links.append([go_to_line(l.row_id), ("Edit mapping", admin("codemapping_change", m.pk))])
    add("Code mapping disagrees with master group", "",
        ["Row ID", "Platform", "Code", "Portfolio", "Master group", "Mapping group"], wrong_group, "error",
        links=wrong_links)
    add("Portfolio codes with no code mapping",
        "Active master lines whose portfolio code is not in that platform's code table, so platform data for them "
        "would not be matched to a group. Add mapping creates the code-table entry from the line's own group.",
        ["Row ID", "Platform", "Code", "Portfolio", "Master group", "Will add"], missing_map, "warn",
        action={"kind": "add_mapping", "label": "Add mapping", "all_label": "Add all", "ids": missing_ids},
        links=[[go_to_line(row[0])] for row in missing_map])

    # (rate cards with no lines are listed under "Agreements to watch" on Home, not here)
    no_start = [l for l in all_lines if not l.start_date and not l.planned]
    add("Lines with no start date", "For information: a line with no start date counts as active from the beginning.",
        ["Row ID", "Platform", "Fund", "Group", "Portfolio / client"],
        [[l.row_id, l.platform.name, l.fund.code, l.group or "–", _label(l)] for l in no_start], "info",
        links=[[go_to_line(l.row_id), ("Edit line", admin("rebateline_change", l.pk))] for l in no_start])
    return sections


@login_required
def checks(request):
    """Data checks now live on the overview; keep the old address working."""
    return redirect(reverse("master:overview") + f"?{_period(request)['period_qs']}#checks")


# ---------------------------------------------------------------- tracker (was Quarter set-up) / export
def _quarter_rows(year, q):
    start, end = quarter_bounds(year, q)
    book = RateBook()
    combos = defaultdict(list)
    for line in _lines():
        segs = book.segments(line, start, end)
        if segs:
            combos[(line.platform, line.fund, line.group)].append((line, segs))
    rows = []
    for (plat, fund, grp), items in sorted(combos.items(), key=lambda kv: (kv[0][0].name.lower(), kv[0][1].code,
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
                     "note": "; ".join(notes), "flags": notes, "items": items,
                     "key": f"{plat.id}-{fund.id}-{grp.id if grp else 0}"})
    return start, end, rows


STATUS_LABEL = dict(TrackerRow.STATUSES)


def _with_tracking(year, q, rows):
    """Add each row's status and whether it has a note or progress entries."""
    tracked = {(t.platform_id, t.fund_id, t.group_id): t for t in
               TrackerRow.objects.filter(year=year, quarter=q).annotate(n_progress=Count("progress"))}
    for r in rows:
        t = tracked.get((r["platform"].id, r["fund"].id, r["group"].id if r["group"] else None))
        r["tracker"] = t
        r["status"] = t.status if t else TrackerRow.NOT_STARTED
        r["status_label"] = STATUS_LABEL[r["status"]]
        r["amount"] = t.amount if t else None
        r["n_progress"] = t.n_progress if t else 0
        r["has_note"] = bool(t and (t.note.strip() or t.n_progress))
    return rows


@login_required
def quarter(request):
    period = _period(request)
    year, q = period["year"], period["q"]
    start, end, rows = _quarter_rows(year, q)
    _with_tracking(year, q, rows)
    back = f"{reverse('master:quarter')}?year={year}&q={q}"
    kept = workings.template_info()
    if request.GET.get("format") == "workings":
        # the last workbook imported, with this quarter's Tracker rows on its Dashboard and the portal's rates
        if not kept:
            messages.error(request, "There's no template yet: import one on Reference data (Import template).")
            return redirect(back)
        try:
            data = workings.build(workings.template_path().read_bytes(), year, q, rows, workings.rate_rows())
        except workings.WorkingsError as e:
            messages.error(request, f"Couldn't write the workings template: {e}")
            return redirect(back)
        resp = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        resp["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(workings.filename(year, q))}"
        return resp
    w_problems, w_info = workings.notes_for(rows, kept["facts"]) if kept else ([], [])
    # filters, as on Master data. The status boxes count the rows the other filters leave.
    f = {k: request.GET.get(k, "").strip() for k in ("platform", "fund", "group", "status", "search")}
    total = len(rows)
    for key in ("platform", "fund", "group"):
        if f[key]:
            rows = [r for r in rows if r[key] and str(r[key].id) == f[key]]
    if f["search"]:
        t = f["search"].lower()

        def hit(r):
            text = [r["platform"].name, r["platform"].display_name, r["fund"].code, r["fund"].name,
                    r["fund"].short_name, r["group"].name if r["group"] else "", r["note"],
                    r["tracker"].note if r["tracker"] else ""]
            for line, _ in r["items"]:
                text += [line.row_id, line.managed_portfolio, line.dealer_group, line.portfolio_code]
            return any(t in (x or "").lower() for x in text)
        rows = [r for r in rows if hit(r)]
    counts = Counter(r["status"] for r in rows)
    if f["status"] in STATUS_LABEL:
        rows = [r for r in rows if r["status"] == f["status"]]
    keep = {k: v for k, v in f.items() if v and k != "status"}
    amounts = [r["amount"] for r in rows if r["amount"] is not None]
    for prev, r in zip([None] + rows, rows):   # as on the rate card: the platform's name on its first row only
        r["first_of_platform"] = prev is None or prev["platform"] != r["platform"]
    return render(request, "master/quarter.html", {
        "amount_total": sum(amounts, Decimal("0")), "n_amount": len(amounts),
        **period, "start": start, "end": end, "rows": rows, "statuses": TrackerRow.STATUSES, "f": f,
        "total": total,
        "filtered": any(f.values()),
        "status_qs": urlencode({**keep, "year": year, "q": q}),
        "platforms": Platform.objects.all(), "funds": Fund.objects.all(), "groups": RebateGroup.objects.all(),
        "status_counts": [(code, label, counts.get(code, 0)) for code, label in TrackerRow.STATUSES],
        "workings": kept, "workings_problems": w_problems, "workings_info": w_info})


def _tracker_row(request):
    """The Tracker row named by year, q, platform, fund and group (0 = none), with its tracking."""
    src = request.POST if request.method == "POST" else request.GET
    year, q = _quarter(request, src)
    try:
        key = f"{int(src.get('platform'))}-{int(src.get('fund'))}-{int(src.get('group') or 0)}"
    except (TypeError, ValueError):
        return year, q, None
    start, end, rows = _quarter_rows(year, q)
    row = next((r for r in rows if r["key"] == key), None)
    if row:
        _with_tracking(year, q, [row])
        row["start"], row["end"] = start, end
    return year, q, row


def _tracker_html(request, year, q, row):
    lines = []
    for line, segs in row["items"]:
        lines.append({"line": line, "rates": " → ".join(
            f"{bps(r) or 'no rate'} bps" + (f" from {a:%d/%m}" if i else "") for i, (a, b, r) in enumerate(segs))})
    t = row["tracker"]
    return render(request, "master/_tracker_row.html", {
        "year": year, "q": q, "r": row, "lines": lines, "statuses": TrackerRow.STATUSES,
        "progress": list(t.progress.all()) if t else [], "note": t.note if t else ""}).content.decode()


@login_required
def quarter_row(request):
    """GET: the pop-up for one row. POST action=status | amount | note | progress: save, then send back the new state."""
    year, q, row = _tracker_row(request)
    if row is None:
        return JsonResponse({"error": "That row isn't in this quarter."}, status=404)
    if request.method == "POST":
        t, _ = TrackerRow.objects.get_or_create(year=year, quarter=q, platform=row["platform"], fund=row["fund"],
                                                group=row["group"])
        action = request.POST.get("action")
        if action == "status":
            status = request.POST.get("status")
            if status not in STATUS_LABEL:
                return JsonResponse({"error": "Unknown status."}, status=400)
            if t.status != status:
                t.status = status
                t._change_reason = f"Status: {STATUS_LABEL[status]}"
                t.save()
        elif action == "amount":
            raw = request.POST.get("amount", "").replace("$", "").replace(",", "").strip()
            try:
                amount = Decimal(raw).quantize(Decimal("0.01")) if raw else None
                if amount is not None and not amount.is_finite():
                    raise InvalidOperation
            except InvalidOperation:
                return JsonResponse({"error": f"\"{request.POST.get('amount', '')}\" isn't an amount. "
                                              "Type a number, e.g. 1406.95 or 1,406.95."}, status=400)
            if t.amount != amount:
                t.amount = amount
                t._change_reason = f"Amount: ${amount:,.2f}" if amount is not None else "Amount cleared"
                t.save()
        elif action == "note":
            t.note = request.POST.get("note", "").strip()
            t._change_reason = "Note updated"
            t.save()
        elif action == "progress":
            text = request.POST.get("text", "").strip()
            if text:
                ProgressNote.objects.create(row=t, text=text, created_by=request.user.get_username())
        elif action in ("progress_edit", "progress_delete"):
            p = get_object_or_404(ProgressNote, pk=request.POST.get("id"), row=t)
            text = request.POST.get("text", "").strip()
            if action == "progress_delete":
                p.delete()
            elif text and text != p.text:
                p.text, p.edited_at = text, timezone.now()
                p.save()
        else:
            return JsonResponse({"error": "Unknown action."}, status=400)
        _with_tracking(year, q, [row])
        return JsonResponse({"status": row["status"], "label": row["status_label"], "has_note": row["has_note"],
                             "amount": money(row["amount"]),
                             "html": _tracker_html(request, year, q, row)})
    return HttpResponse(_tracker_html(request, year, q, row))


IMPORT_KEY = "dashboard_import"     # the checked Dashboard waiting for the user to confirm, in the session


def _row_label(r):
    return {"platform": r["platform"].name, "fund": r["fund"].short_name or r["fund"].code, "apir": r["fund"].code,
            "group": r["group"].name if r["group"] else "–"}


def _problem_link(x, year, q):
    """A Dashboard row that couldn't be imported, with a link to where it's fixed when there is one."""
    if x.get("fix") == "add":
        pid, fid, gid = x["ids"]
        x["url"] = reverse("master:add_lines") + "?" + urlencode(
            {"platform": pid, "fund": fid, "group": gid or "", "next": reverse("master:quarter")})
        x["url_label"] = "Add the line"
    elif x.get("fix") == "lines":
        pid, fid, gid = x["ids"]
        x["url"] = reverse("master:lines") + "?" + urlencode(
            {"platform": pid, "fund": fid, "group": gid or "", "status": "", "year": year, "q": q})
        x["url_label"] = "Open its lines"
    return x


def _import_report(res, filename, year, q):
    """What read_dashboard found, as plain values the session can keep until the user confirms."""
    return {
        "file": filename, "year": year, "q": q, "read": res["read"], "unchanged": res["unchanged"],
        "changes": [{**_row_label(c["r"]), "key": c["key"],
                     "ids": [c["r"]["platform"].id, c["r"]["fund"].id, c["r"]["group"].id if c["r"]["group"] else None],
                     "old_status": c["old_status"], "new_status": c["new_status"],
                     "old_label": c["old_label"], "new_label": c["new_label"], "status_raw": c["status_raw"],
                     "old_amount": None if c["old_amount"] is None else str(c["old_amount"]),
                     "new_amount": None if c["new_amount"] is None else str(c["new_amount"]),
                     "amount_kept": c["amount_kept"], "note": c["note"], "warn": c["warn"],
                     "not_on_dashboard": c.get("not_on_dashboard", False)} for c in res["changes"]],
        "n_not_on": sum(1 for c in res["changes"] if c.get("not_on_dashboard")),
        "problems": [_problem_link(x, year, q) for x in res["problems"]], "warnings": res["warnings"],
        "flagged": [{**_row_label(x["r"]), "warn": x["warn"]} for x in res["flagged"]],
        "missing": [_row_label(r) for r in res["missing"]],
    }


@login_required
def import_dashboard(request):
    """Import a quarter workbook's Dashboard into the Tracker: upload (POST file) -> checks and the changes it would
    make (GET) -> the user writes a Progress note for each change -> apply (POST action=apply) or cancel.
    The whole Dashboard is imported every time: every change listed is taken (rows that can't be imported are
    listed apart and left out), each with its status, amount and a Progress entry saying what changed."""
    from .dashboard_import import DashboardError, progress_text, read_dashboard
    period = _period(request)
    year, q = period["year"], period["q"]
    tracker = reverse("master:quarter")
    if request.method == "POST" and "file" in request.FILES:
        up = request.FILES["file"]
        if not up.name.lower().endswith((".xlsx", ".xlsm")):
            messages.error(request, f"{up.name} isn't an Excel workbook (.xlsx or .xlsm).")
            return redirect(tracker)
        _, _, rows = _quarter_rows(year, q)
        _with_tracking(year, q, rows)
        data = up.read()
        try:
            res = read_dashboard(data, year, q, rows, Platform.objects.all(), Fund.objects.all(),
                                 RebateGroup.objects.all())
        except DashboardError as e:
            messages.error(request, f"{up.name}: {e}")
            return redirect(tracker)
        request.session[IMPORT_KEY] = _import_report(res, up.name, year, q)
        return redirect("master:import_dashboard")

    rep = request.session.get(IMPORT_KEY)
    if not rep:
        return redirect(tracker)
    back = f"{tracker}?year={rep['year']}&q={rep['q']}"
    if request.method == "POST":
        if request.POST.get("action") != "apply":
            request.session.pop(IMPORT_KEY, None)
            messages.info(request, "Import cancelled – nothing was changed.")
            return redirect(back)
        # the whole Dashboard goes in: every change listed, each with the user's Progress note
        notes = {c["key"]: request.POST.get("note-" + c["key"], "").strip() for c in rep["changes"]}
        blank = sum(1 for n in notes.values() if not n)
        if blank:
            for c in rep["changes"]:
                c["note"], c["note_missing"] = notes[c["key"]], not notes[c["key"]]
            request.session[IMPORT_KEY] = rep
            messages.error(request, f"Write a Progress note for every row – {blank} row{'s' if blank != 1 else ''} "
                                    f"{'have' if blank != 1 else 'has'} none. Nothing was imported yet.")
            return redirect("master:import_dashboard")
        done = 0
        with transaction.atomic():
            for c in rep["changes"]:
                pid, fid, gid = c["ids"]
                t, _ = TrackerRow.objects.get_or_create(year=rep["year"], quarter=rep["q"], platform_id=pid,
                                                        fund_id=fid, group_id=gid)
                new_amount = None if c["new_amount"] is None else Decimal(c["new_amount"])
                if t.status == c["new_status"] and t.amount == new_amount:
                    continue          # already like this (changed on the Tracker since the file was checked)
                old_status, old_amount = t.status, t.amount
                t.status, t.amount = c["new_status"], new_amount
                t._change_reason = f"Imported data ({rep['file']})"
                t.save()
                ProgressNote.objects.create(
                    row=t, created_by=request.user.get_username(),
                    text=progress_text(old_status, t.status, old_amount, t.amount, notes[c["key"]]))
                done += 1
        request.session.pop(IMPORT_KEY, None)
        if done:
            messages.success(request, f"Imported {done} row{'s' if done != 1 else ''} from {rep['file']} into "
                                      f"{rep['year']} Q{rep['q']}. Each has a Progress entry saying what changed.")
        else:
            messages.info(request, f"Nothing to import – the Tracker already matches {rep['file']}.")
        return redirect(back)
    return render(request, "master/import_dashboard.html", {**period, "rep": rep})


@login_required
@require_POST
def import_template(request):
    """Import template (Reference data): keep the uploaded quarter workbook as the template that the Tracker's
    Download template writes each quarter's file from. It replaces the one kept. It's checked first: it needs a
    Dashboard table, and a file is written from it for the quarter picked (when that quarter has Tracker rows)."""
    back = reverse("admin:index")
    up = request.FILES.get("file")
    if not up:
        messages.error(request, "Pick the workbook to import as the template.")
        return redirect(back)
    if not up.name.lower().endswith((".xlsx", ".xlsm")):
        messages.error(request, f"{up.name} isn't an Excel workbook (.xlsx or .xlsm).")
        return redirect(back)
    data = up.read()
    period = _period(request)
    year, q = period["year"], period["q"]
    try:
        _, _, rows = _quarter_rows(year, q)
        if rows:
            workings.build(data, year, q, _with_tracking(year, q, rows), workings.rate_rows())
        workings.save_template(data, up.name)
    except workings.WorkingsError as e:
        messages.error(request, f"{up.name} can't be the template: {e} The template kept wasn't changed.")
        return redirect(back)
    messages.success(request, f"{up.name} is now the template. Download template on the Tracker writes each "
                              f"quarter's workbook from it.")
    return redirect(back)


@login_required
def rate_card_download(request):
    """The rate card in the tracker workbook's Rate_Card layout: one row per entry (every effective date, so the
    workbook can pick the rate in force on any day), Platform "All" for all platforms, rates as decimals.
    The data is an Excel table named Rate_Card, like the workbook's."""
    from openpyxl.worksheet.table import Table, TableStyleInfo
    entries = RateCardEntry.objects.select_related("fund", "group", "platform").order_by(
        "fund__code", "group__name", "platform__name", "effective_from")
    wb = Workbook()
    ws = wb.active
    ws.title = "Rate_Card"
    ws.append(["Fund Code", "Fund Name", "Platform", "Rebate Group", "Effective From", "Rate"])
    for e in entries:
        ws.append([e.fund.code, e.fund.name, e.platform.name if e.platform else "All", e.group.name,
                   e.effective_from, float(e.rate)])
    n = ws.max_row
    for (cell,) in ws.iter_rows(min_row=2, min_col=5, max_col=5):
        cell.number_format = "dd/mm/yyyy"
    for (cell,) in ws.iter_rows(min_row=2, min_col=6, max_col=6):
        cell.number_format = "0.0000##"
    for col, width in zip("ABCDEF", (12, 44, 16, 34, 14, 10)):
        ws.column_dimensions[col].width = width
    table = Table(displayName="Rate_Card", ref=f"A1:F{max(n, 2)}")
    table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True)
    ws.add_table(table)
    ws.freeze_panes = "A2"
    buf = BytesIO()
    wb.save(buf)
    resp = HttpResponse(buf.getvalue(),
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="Rate card {date.today():%Y-%m-%d}.xlsx"'
    return resp


def _xlsx_response(filename, sheets, percent_cols=None, rate_cols=None, money_cols=None):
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
        for col in (money_cols or {}).get(title, []):
            for cell in ws.iter_rows(min_row=2, min_col=col, max_col=col):
                cell[0].number_format = "#,##0.00"
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions
    buf = BytesIO()
    wb.save(buf)
    resp = HttpResponse(buf.getvalue(),
                        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    resp["Content-Disposition"] = f'attachment; filename="{filename}"'
    return resp
