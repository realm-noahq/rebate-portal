from datetime import date

from django import forms
from django.contrib import admin, messages
from django.contrib.admin.actions import delete_selected as django_delete_selected
from django.contrib.auth.models import Group, User
from django.db import models
from django.db.models import Count, Q
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils.html import format_html, format_html_join
from simple_history.admin import SimpleHistoryAdmin

from .models import (CodeMapping, DirectClient, Fund, Platform, RateCardEntry,
                     RebateGroup, RebateLine)
from .rates import RateBook, bps
from .templatetags.rebate import safe_next

admin.site.site_header = "Rebate Portal"
admin.site.site_title = "Rebate Portal"
admin.site.index_title = "Reference data"
admin.site.site_url = "/"
admin.site.enable_nav_sidebar = False  # the top bar and Back button do this job

# Sign-in will come from the company platform, so the built-in user screens are hidden.
admin.site.unregister(Group)
admin.site.unregister(User)


# ---- list pages: Add (link) + Delete (works on ticked rows) -----------------------------------
# Editing one row is done by clicking its name or from the right-click menu (static/master/row-menu.js).
# Lists with multi_select = False have no tick boxes: the right-click menu deletes one row at a time.
@admin.action(description="Delete", permissions=["delete"])
def delete_selected(modeladmin, request, queryset):
    # Same as Django's built-in delete (with its confirmation page), just labelled "Delete".
    if not getattr(modeladmin, "multi_select", True) and queryset.count() > 1:
        modeladmin.message_user(request, "Delete one row at a time here: right-click it and choose Delete.",
                                messages.ERROR)
        return None
    return django_delete_selected(modeladmin, request, queryset)


admin.site.disable_action("delete_selected")
admin.site.add_action(delete_selected, "delete_selected")


class BaseAdmin(SimpleHistoryAdmin):
    """After Save, go back to the page you came from (?next=...) instead of the admin list.
    Text boxes start three lines tall (Django's default is ten) and grow as you type."""

    formfield_overrides = {models.TextField: {"widget": forms.Textarea(attrs={"rows": 3, "cols": 60})}}
    multi_select = True      # tick boxes on the list, to delete several rows at once

    def changelist_view(self, request, extra_context=None):
        return super().changelist_view(request, {"rh_multi_select": self.multi_select, **(extra_context or {})})

    def render_change_form(self, request, context, *args, **kwargs):
        # one Save button: no "Save and add another" / "Save and continue editing"
        context.update(show_save_and_add_another=False, show_save_and_continue=False)
        return super().render_change_form(request, context, *args, **kwargs)

    def _next_redirect(self, request, obj, verb):
        nxt = safe_next(request)
        if nxt and not any(k in request.POST for k in ("_continue", "_addanother", "_popup", "_saveasnew")):
            self.message_user(request, f"“{obj}” was {verb}.", messages.SUCCESS)
            return HttpResponseRedirect(nxt)
        return None

    def response_add(self, request, obj, post_url_continue=None):
        return self._next_redirect(request, obj, "added") or super().response_add(request, obj, post_url_continue)

    def response_change(self, request, obj):
        return self._next_redirect(request, obj, "changed") or super().response_change(request, obj)


class StatusFilter(admin.SimpleListFilter):
    title = "status today"
    parameter_name = "status"

    def lookups(self, request, model_admin):
        return [("active", "Active"), ("removed", "Removed"), ("not_started", "Not started"), ("planned", "Planned")]

    def queryset(self, request, qs):
        t = date.today()
        if self.value() == "planned":
            return qs.filter(planned=True)
        if self.value():
            qs = qs.filter(planned=False)
        if self.value() == "active":
            return qs.filter(Q(end_date__isnull=True) | Q(end_date__gt=t)).filter(
                Q(start_date__isnull=True) | Q(start_date__lte=t))
        if self.value() == "removed":
            return qs.filter(end_date__lte=t)
        if self.value() == "not_started":
            return qs.filter(start_date__gt=t)
        return qs


class ReachedFromTabsMixin:
    """Not listed on the Reference data home – these are added and edited from their own tabs
    (Portfolio coverage, Rates), which open these forms directly. The forms themselves still work."""

    def has_module_permission(self, request):
        return False


class CodeMappingInline(admin.TabularInline):
    model = CodeMapping
    extra = 0
    fields = ["platform", "code", "group", "description"]
    fk_name = "line"


@admin.register(RebateLine)
class RebateLineAdmin(ReachedFromTabsMixin, BaseAdmin):
    list_display = ["row_id", "platform", "fund_short", "group", "label", "portfolio_code", "start_date", "end_date",
                    "rate_today"]
    # only values that have lines (as on Portfolio coverage)
    list_filter = [StatusFilter, ("platform", admin.RelatedOnlyFieldListFilter),
                   ("fund", admin.RelatedOnlyFieldListFilter), ("group", admin.RelatedOnlyFieldListFilter)]
    search_fields = ["row_id", "dealer_group", "managed_portfolio", "portfolio_code", "group__name", "note"]
    list_select_related = ["fund", "platform", "group"]
    autocomplete_fields = ["group", "direct_client"]
    # Rates for a line come from the rate card; one-quarter exceptions are Ad hoc changes on the Rates tab.
    inlines = [CodeMappingInline]
    list_per_page = 100
    fieldsets = [
        (None, {"fields": ["row_id_display", "fund", "platform", "group", "rate_card_display", "planned"]}),
        ("Portfolio / client", {"fields": ["dealer_group", "managed_account_series", "managed_portfolio",
                                           "portfolio_code", "registered_scheme"]}),
        ("Dates", {"fields": ["start_date", "end_date"]}),
        ("Other", {"fields": ["note", "direct_client"]}),
    ]

    readonly_fields = ["row_id_display", "rate_card_display"]

    @admin.display(description="Rate card")
    def rate_card_display(self, obj):
        # follows the fund and rebate group; the link opens the rate card with its rates and lines
        if obj and obj.rate_card_id:
            return format_html('<a href="{}">{}</a>', reverse("master:rate_card_item", args=[obj.rate_card_id]),
                               obj.rate_card)
        return format_html('<span class="assigned-hint">{}</span>', "set from the fund and rebate group when saved"
                           if not (obj and obj.planned) else "none yet – planned")

    @admin.display(description="Row ID")
    def row_id_display(self, obj):
        # set by the system: the next number when the line is first saved, never edited
        if obj and obj.pk:
            return obj.row_id
        return format_html('{} <span class="assigned-hint">assigned when saved</span>', RebateLine.next_row_id())

    def changelist_view(self, request, extra_context=None):
        self._book = RateBook()
        return super().changelist_view(request, extra_context)

    @admin.display(description="Fund", ordering="fund__code")
    def fund_short(self, obj):
        return obj.fund.short_name or obj.fund.code

    @admin.display(description="Portfolio / client")
    def label(self, obj):
        return obj.managed_portfolio or obj.dealer_group

    @admin.display(description="Rate today (bps)")
    def rate_today(self, obj):
        book = getattr(self, "_book", None) or RateBook()
        r = book.evaluate(obj, date.today())
        if r.applied_rate is None:
            return format_html('<span style="color:#b42318">{}</span>', "missing")
        txt = bps(r.applied_rate)
        return format_html("<b>{}</b> (override)", txt) if r.source == "Override" else txt

    def has_delete_permission(self, request, obj=None):
        # Lines are never deleted – set an End Date instead (keeps history and overrides intact).
        return request.user.is_superuser


# Rate card entries live on the Rates tab (rate card, history, Rate card change); no admin pages.
class RateCardEntryAdmin(ReachedFromTabsMixin, BaseAdmin):
    list_display = ["fund", "group", "platform_label", "effective_from", "rate_bps_col", "reference"]
    list_filter = ["fund", "platform", "group"]
    search_fields = ["group__name", "reference", "note", "fund__code"]
    autocomplete_fields = ["group"]
    list_select_related = ["fund", "platform", "group"]
    date_hierarchy = "effective_from"
    list_per_page = 200

    @admin.display(description="Platform", ordering="platform__name")
    def platform_label(self, obj):
        return obj.platform or "All"

    @admin.display(description="Rate (bps)", ordering="rate")
    def rate_bps_col(self, obj):
        return bps(obj.rate)


# Overrides are managed as Ad hoc changes on the Rates tab, not here.


@admin.register(Fund)
class FundAdmin(BaseAdmin):
    multi_select = False
    list_display = ["code", "short_name", "name", "standard_fee", "line_count"]
    search_fields = ["code", "name", "short_name"]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(n=Count("lines"))

    @admin.display(description="Lines", ordering="n")
    def line_count(self, obj):
        return obj.n


@admin.register(Platform)
class PlatformAdmin(BaseAdmin):
    multi_select = False
    list_display = ["name", "display_name", "contact", "line_count"]
    search_fields = ["name", "display_name"]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(n=Count("lines"))

    @admin.display(description="Lines", ordering="n")
    def line_count(self, obj):
        return obj.n

    @admin.display(description="Platform contact")
    def contact(self, obj):
        return obj.contact_emails or "–"


@admin.register(RebateGroup)
class RebateGroupAdmin(BaseAdmin):
    multi_select = False
    list_display = ["name", "line_count", "notes"]
    search_fields = ["name", "notes"]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(n=Count("lines"))

    @admin.display(description="Lines", ordering="n")
    def line_count(self, obj):
        url = reverse("admin:master_rebateline_changelist") + f"?group__id__exact={obj.pk}"
        return format_html('<a href="{}">{}</a>', url, obj.n)



@admin.register(CodeMapping)
class CodeMappingAdmin(BaseAdmin):
    list_display = ["platform", "code", "group", "line", "description"]
    # only platforms and groups that have code mappings
    list_filter = [("platform", admin.RelatedOnlyFieldListFilter), ("group", admin.RelatedOnlyFieldListFilter)]
    search_fields = ["code", "group__name", "description", "line__row_id"]
    autocomplete_fields = ["group", "line"]
    list_select_related = ["platform", "group", "line"]
    list_per_page = 200


# Rate changes are added and edited on the Rates tab (pop-up), not here.


# ---- Direct clients: clients paid directly, with their current details -----------------------------------
@admin.register(DirectClient)
class DirectClientAdmin(BaseAdmin):
    multi_select = False
    list_display = ["group", "investor_name", "investor_number", "line_list", "has_bank", "contact_emails"]
    list_filter = [("group", admin.RelatedOnlyFieldListFilter)]   # only groups that have direct clients
    search_fields = ["group__name", "investor_name", "investor_number", "contact_emails", "bank_details", "notes"]
    list_select_related = ["group"]
    autocomplete_fields = ["group"]
    fieldsets = [
        (None, {"fields": ["group"]}),
        ("Investor", {"fields": ["investor_name", "investor_number"]}),
        ("Payment and contacts", {"fields": ["bank_details", "contact_emails", "notes"]}),
        ("Master lines paid to this client", {"fields": ["paid_lines"]}),
    ]
    readonly_fields = ["paid_lines"]

    @admin.display(description="")
    def paid_lines(self, obj):
        """A compact table of the lines that point here: Row ID (opens the line), platform, fund, portfolio,
        dates and status today. Lines are edited from Portfolio coverage, so this is read only."""
        lines = sorted(obj.lines.select_related("platform", "fund"), key=lambda l: l.row_id) if obj and obj.pk else []
        if not lines:
            return format_html('<p class="rh-mini-note">No master lines point to this client yet. Pick this client '
                               "in a line's <b>Direct client</b> box (Portfolio coverage → open the line).</p>")
        today = date.today()
        back = reverse("admin:master_directclient_change", args=[obj.pk])

        def status(l):
            if l.end_date and l.end_date <= today:
                return "off", "Removed"
            if l.start_date and l.start_date > today:
                return "soon", "Not started"
            return "on", "Active"
        rows = format_html_join("", '<tr><td><a href="{}?next={}">{}</a></td><td>{}</td><td>{}</td><td>{}</td>'
                                '<td>{}</td><td>{}</td><td><span class="rh-st {}">{}</span></td></tr>', (
            (reverse("admin:master_rebateline_change", args=[l.pk]), back, l.row_id, l.platform.name,
             l.fund.short_name or l.fund.code, l.managed_portfolio or l.dealer_group or "–",
             l.start_date.strftime("%d/%m/%Y") if l.start_date else "–",
             l.end_date.strftime("%d/%m/%Y") if l.end_date else "–", *status(l)) for l in lines))
        return format_html('<table class="rh-mini"><thead><tr><th>Row ID</th><th>Platform</th><th>Fund</th>'
                           '<th>Portfolio / client</th><th>Start</th><th>End</th><th>Status</th></tr></thead>'
                           '<tbody>{}</tbody></table><p class="rh-mini-note">Click a Row ID to open the line. '
                           'Lines are added and ended on Portfolio coverage.</p>', rows)

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("lines")

    @admin.display(description="Master lines")
    def line_list(self, obj):
        rows = sorted(obj.lines.all(), key=lambda l: l.row_id)
        if not rows:
            return "–"
        return format_html_join(", ", '<a href="{}">{}</a>',
                                ((reverse("admin:master_rebateline_change", args=[l.pk]), l.row_id) for l in rows))

    @admin.display(description="Bank details", boolean=True)
    def has_bank(self, obj):
        return bool(obj.bank_details.strip())
