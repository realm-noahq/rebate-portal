from django import template
from django.contrib.admin.templatetags.admin_urls import add_preserved_filters
from django.urls import reverse
from django.utils.html import format_html
from django.utils.http import url_has_allowed_host_and_scheme

from master.rates import bps as _bps

register = template.Library()


@register.filter
def bps(rate):
    """0.0004 -> '4'; None -> ''."""
    return _bps(rate)


@register.filter
def money(amount):
    """1406.95 -> '1,406.95'; None -> ''."""
    return "" if amount is None else f"{amount:,.2f}"


@register.filter
def money_k(amount):
    """A short amount for chart labels: 850088.38 -> '850k', 1234567 -> '1.23m', 950 -> '950'."""
    if amount is None:
        return ""
    a = float(amount)
    if abs(a) >= 1_000_000:
        return f"{a / 1_000_000:.2f}m"
    if abs(a) >= 1_000:
        return f"{a / 1_000:.0f}k"
    return f"{a:.0f}"


@register.filter
def absval(v):
    return None if v is None else abs(v)


@register.filter
def signed_pct(v):
    """6.86 -> '+6.9%', -3 -> '−3.0%'."""
    if v is None:
        return ""
    return f"+{v:.1f}%" if v > 0 else (f"−{abs(v):.1f}%" if v < 0 else "0.0%")


@register.filter
def money_str(amount):
    """'1406.95' (an amount kept as text, e.g. in the session) -> '1,406.95'; None or '' -> ''."""
    from decimal import Decimal
    return "" if amount in (None, "") else f"{Decimal(amount):,.2f}"


@register.filter
def index(seq, i):
    """seq|index:n -> seq[n]"""
    try:
        return seq[i]
    except (IndexError, TypeError, KeyError):
        return None


def safe_next(request):
    """The ?next= page to return to, only if it is a page on this site."""
    if request is None:
        return None
    nxt = request.POST.get("next") or request.GET.get("next")
    if nxt and nxt.startswith("/") and url_has_allowed_host_and_scheme(nxt, allowed_hosts={request.get_host()}):
        return nxt
    return None


BACK = '<a class="rh-back" href="{}">&larr; {}</a>'


@register.simple_tag(takes_context=True)
def back_link(context):
    """Back button for the edit screens.

    1. If the page was opened from somewhere with ?next=..., go back there.
    2. On an add / edit / delete / history page, go back to that list (keeping its filters);
       on a past version, go back to the record's history.
    3. On a list page or section page, go back to the Reference data home.
    """
    request = context.get("request")
    nxt = safe_next(request)
    if nxt:
        return format_html(BACK, nxt, "Back")
    opts = context.get("opts")
    original_opts = context.get("original_opts")
    if original_opts is not None and context.get("object_id"):
        # a past version (History → click a date): back to that record's history
        url = reverse(f"admin:{original_opts.app_label}_{original_opts.model_name}_history", args=[context["object_id"]])
        return format_html(BACK, url, "Back to History")
    if context.get("cl") is not None or (opts is None and context.get("app_label")):
        return format_html(BACK, reverse("admin:index"), "Back to Reference data")
    if opts is not None:
        url = reverse(f"admin:{opts.app_label}_{opts.model_name}_changelist")
        url = add_preserved_filters({"preserved_filters": context.get("preserved_filters"), "opts": opts}, url)
        return format_html(BACK, url, f"Back to {str(opts.verbose_name_plural).capitalize()}")
    return ""


@register.simple_tag
def vstatic(path):
    """{% static %} plus ?v=<last changed> so browsers fetch a stylesheet/script again after it changes."""
    import os
    from django.contrib.staticfiles import finders
    from django.templatetags.static import static
    found = finders.find(path)
    return f"{static(path)}?v={int(os.path.getmtime(found))}" if found else static(path)


@register.inclusion_tag("admin/rh_filter_bar.html")
def admin_filter_bar(cl):
    """Reference data lists: the filters as a bar of dropdowns above the list (like Portfolio coverage and Tracker) instead of
    Django's side panel. Each option is the query string Django's own filter would link to."""
    from django.contrib.admin.views.main import IGNORED_PARAMS, SEARCH_VAR
    filters = []
    for spec in cl.filter_specs:
        options = []
        for c in spec.choices(cl):
            label = str(c["display"])
            if label in ("-", "–", "", "None"):
                label = "(none)"
            options.append({"label": label, "qs": c["query_string"], "selected": c["selected"]})
        title = str(spec.title)
        filters.append({"title": title[:1].upper() + title[1:], "options": options,
                        "active": any(o["selected"] for o in options[1:])})
    keep = {k: v for k, v in cl.params.items() if k in IGNORED_PARAMS and k != SEARCH_VAR}   # pop-up flags etc.
    return {
        "cl": cl, "filters": filters, "search_var": SEARCH_VAR,
        "hidden": [(k, v) for k, v in cl.params.items() if k != SEARCH_VAR],
        "filtered": bool(cl.query) or any(f["active"] for f in filters),
        "clear_qs": "?" + "&".join(f"{k}={v}" for k, v in keep.items()),
    }


# ---- Reference data home (templates/admin/index.html) -----------------------------------------------------------
# One card per list, grouped into sections, in this order, with a line on what each is for. Anything else
# registered later still shows, in an Other section at the end, with no description. The File section (the
# Workings template) isn't a list: the page draws its card itself.
REFERENCE_SECTIONS = [
    ("base", "Base data", "Who and what rebates are about. Set up once and changed now and then.", [
        ("rebategroup", "users", "Who rebates are paid for. Rates are set per group × fund on the Rates tab."),
        ("platform", "layers", "Where the funds are held, with names and contacts."),
        ("fund", "pie", "Our funds, with APIR codes and short names."),
        ("directclient", "user", "Investors paid directly, with registry, bank and contact details."),
    ]),
    ("work", "Work data", "Kept up to date as platform statements come in.", [
        ("codemapping", "link", "Platform portfolio codes matched to a rebate group (and line)."),
    ]),
]


@register.simple_tag
def reference_cards(app_list):
    """The Reference data lists as sections of cards: [{"key", "title", "text", "cards"}], each card with its name,
    icon, what it's for, how many records, list and add links. Sections with nothing you can open are left out."""
    found = {m["object_name"].lower(): m for app in app_list for m in app["models"]}

    def card(key, icon, text):
        m = found[key]
        return {"name": m["name"], "icon": icon, "text": text, "count": m["model"]._default_manager.count(),
                "list_url": m.get("admin_url"), "add_url": m.get("add_url")}

    sections, placed = [], set()
    for key, title, text, items in REFERENCE_SECTIONS:
        placed.update(k for k, _, _ in items)
        cards = [card(k, icon, t) for k, icon, t in items if k in found]
        if cards:
            sections.append({"key": key, "title": title, "text": text, "cards": cards})
    other = [card(k, "list", "") for k in sorted(found) if k not in placed]
    if other:
        sections.append({"key": "other", "title": "Other", "text": "", "cards": other})
    return sections


@register.simple_tag
def workings_template():
    """The workbook kept as the Tracker's Download template ({"file", "saved_at", ...}), or None."""
    from ..workings import template_info
    return template_info()


@register.simple_tag(takes_context=True)
def recent_changes(context, limit=10):
    """The signed-in person's latest changes on these pages (Django's admin log), newest first."""
    from django.contrib.admin.models import ADDITION, DELETION, LogEntry
    user = context["request"].user
    entries = LogEntry.objects.filter(user_id=user.pk).select_related("content_type")[:limit]
    out = []
    for e in entries:
        kind = {ADDITION: "add", DELETION: "delete"}.get(e.action_flag, "change")
        out.append({"kind": kind, "verb": {"add": "Added", "delete": "Deleted", "change": "Changed"}[kind],
                    "what": e.object_repr, "url": None if kind == "delete" else e.get_admin_url() or None,
                    "type": str(e.content_type.model_class()._meta.verbose_name).capitalize()
                    if e.content_type and e.content_type.model_class() else "",
                    "when": e.action_time, "ago": _ago(e.action_time)})
    return out


def _ago(when):
    """'just now', '5 minutes ago', '2 hours ago', '3 days ago' – the largest unit only."""
    from django.utils import timezone
    from django.utils.timesince import timesince
    if (timezone.now() - when).total_seconds() < 60:
        return "just now"
    return timesince(when, depth=1) + " ago"
