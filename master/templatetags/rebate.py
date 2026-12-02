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
    2. On an add / edit / delete / history page, go back to that list (keeping its filters).
    3. On a list page or section page, go back to the Edit data home.
    """
    request = context.get("request")
    nxt = safe_next(request)
    if nxt:
        return format_html(BACK, nxt, "Back")
    opts = context.get("opts")
    if context.get("cl") is not None or (opts is None and context.get("app_label")):
        return format_html(BACK, reverse("admin:index"), "Back to Edit data")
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
    """Edit data lists: the filters as a bar of dropdowns above the list (like Master data and Tracker) instead of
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
