"""One rate card item (a rebate agreement: rebate group × fund): its rates, rate changes, the lines it covers and
what the Tracker has for it."""
from collections import OrderedDict
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import urlencode

from .models import RateCardItem, RateChange, TrackerRow
from .rates import ACTIVE, NOT_STARTED, PLANNED, RateBook, bps
from .templatetags.rebate import safe_next


# where Back goes, by the page the rate card was opened from
BACK_LABELS = [("/rates/", "Rates"), ("/lines/", "Portfolio coverage"), ("/tracker/", "Tracker"),
               ("/reports/", "Reports"),
               ("/admin/", "Reference data")]


def back_to(request):
    """(url, label) for the Back button: the page the rate card was opened from (?next=, on this site only),
    or the Rates tab's rate card."""
    nxt = safe_next(request)
    if not nxt:
        return reverse("master:rates") + "#rate-card", "Back to Rates"
    path = nxt.split("?")[0].split("#")[0]
    if path == "/":
        return nxt, "Back to Home"
    return nxt, next((f"Back to {name}" for prefix, name in BACK_LABELS if path.startswith(prefix)), "Back")


def _end_all_lines(request, item):
    """End every line of the item that has no end date yet, on the date given (lines starting later are left)."""
    raw, reason = request.POST.get("end_date", ""), request.POST.get("reason", "").strip()
    try:
        end = datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        messages.error(request, "Pick the date the lines end.")
        return
    if not reason:
        messages.error(request, "Say why the lines end – it goes into each line's History.")
        return
    ended, skipped = [], []
    with transaction.atomic():
        for line in item.lines.filter(planned=False, end_date__isnull=True).order_by("row_id"):
            if line.start_date and line.start_date > end:
                skipped.append(line.row_id)
                continue
            line.end_date = end
            line._change_reason = f"Ended with all lines of {item}: {reason}"
            line.save()
            ended.append(line.row_id)
    if ended:
        messages.success(request, f"Ended {len(ended)} line{'s' if len(ended) != 1 else ''} on {end:%d/%m/%Y}.")
    else:
        messages.info(request, "No lines to end – they all have an end date already.")
    if skipped:
        messages.warning(request, "Not ended, as they start after that date: " + ", ".join(skipped) + ".")


@login_required
def rate_card_item(request, pk):
    item = get_object_or_404(RateCardItem.objects.select_related("fund", "group"), pk=pk)
    back, back_label = back_to(request)
    here = reverse("master:rate_card_item", args=[pk])
    if safe_next(request):                         # keep the way back after saving a note or ending lines
        here += "?" + urlencode({"next": back})
    if request.method == "POST":
        if request.POST.get("action") == "end_lines":
            _end_all_lines(request, item)
        elif request.POST.get("action") == "note":
            item.note = request.POST.get("note", "").strip()
            item._change_reason = "Note updated"
            item.save()
            messages.success(request, "Note saved.")
        return redirect(here)

    today = date.today()
    book = RateBook()
    entries = list(item.entries.select_related("platform").order_by("-effective_from", "platform__name"))
    changes = {rc.rate_card_entry_id: rc for rc in RateChange.objects.filter(rate_card_entry__in=entries)}
    rates = [{"e": e, "rc": changes.get(e.pk), "future": e.effective_from > today,
              "before": book.card_rate(item.fund_id, e.platform_id, item.group_id, e.effective_from - timedelta(days=1))}
             for e in entries]
    for r in rates:
        r["move"] = ("first rate" if r["before"] is None else
                     "up" if r["e"].rate > r["before"] else "down" if r["e"].rate < r["before"] else "same")
    now = book.card_rate(item.fund_id, None, item.group_id, today)
    exceptions = sorted({(e.platform.name, e.platform_id) for e in entries if e.platform_id})
    now_exc = [(name, bps(book.card_rate(item.fund_id, pid, item.group_id, today))) for name, pid in exceptions]
    pending = list(RateChange.objects.filter(fund=item.fund, group=item.group).exclude(status=RateChange.LOADED)
                   .select_related("platform").order_by("effective_from"))

    # lines, by platform, with their status and rate today
    by_platform = OrderedDict()
    counts = {ACTIVE: 0, NOT_STARTED: 0, PLANNED: 0, "Removed": 0}
    for line in item.lines.select_related("platform", "direct_client").order_by("platform__name", "row_id"):
        r = book.evaluate(line, today)
        counts[r.status] = counts.get(r.status, 0) + 1
        by_platform.setdefault(line.platform, []).append(r)
    platforms = [{"platform": p, "rows": rows, "live": sum(r.status == ACTIVE for r in rows)}
                 for p, rows in by_platform.items()]
    open_lines = item.lines.filter(planned=False, end_date__isnull=True).count()

    tracker = list(TrackerRow.objects.filter(fund=item.fund, group=item.group).select_related("platform")
                   .order_by("-year", "-quarter", "platform__name"))
    quarters = OrderedDict()
    for t in tracker:
        q = quarters.setdefault((t.year, t.quarter), {"rows": [], "total": Decimal("0"), "n": 0})
        q["rows"].append(t)
        if t.amount is not None:
            q["total"] += t.amount
            q["n"] += 1

    lines_url = reverse("master:lines") + "?" + urlencode({"fund": item.fund_id, "group": item.group_id,
                                                           "status": ""})
    add_url = reverse("master:add_lines") + "?" + urlencode({"fund": item.fund_id, "group": item.group_id,
                                                             "next": here})
    change_url = reverse("master:rates") + f"#change-{item.fund_id}-{item.group_id}"
    return render(request, "master/rate_card_item.html", {
        "item": item, "rates": rates, "now": bps(now), "now_exc": now_exc, "pending": pending,
        "platforms": platforms, "counts": counts, "n_lines": sum(counts.values()), "open_lines": open_lines,
        "quarters": [{"year": y, "q": q, **v} for (y, q), v in quarters.items()],
        "lines_url": lines_url, "add_url": add_url, "change_url": change_url, "today": today,
        "statuses": dict(TrackerRow.STATUSES), "back": back, "back_label": back_label})
