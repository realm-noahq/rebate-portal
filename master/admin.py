from datetime import date

from django.contrib import admin, messages
from django.contrib.admin.actions import delete_selected as django_delete_selected
from django.contrib.auth.models import Group, User
from django.db.models import Count, Q
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils.html import format_html
from simple_history.admin import SimpleHistoryAdmin

from .models import (CodeMapping, Fund, Platform, RateCardEntry, RateChange, RateChangeNotice, RateOverride,
                     RebateGroup, RebateLine)
from .rates import RateBook, bps
from .templatetags.rebate import safe_next

admin.site.site_header = "Rebate Hub"
admin.site.site_title = "Rebate Hub"
admin.site.index_title = "Edit data"
admin.site.site_url = "/"

# Sign-in will come from the company platform, so the built-in user screens are hidden.
admin.site.unregister(Group)
admin.site.unregister(User)


# ---- list-page buttons: Add (link) + Edit + Delete (actions) ---------------------------------
@admin.action(description="Edit", permissions=["change"])
def edit_selected(modeladmin, request, queryset):
    if queryset.count() != 1:
        modeladmin.message_user(request, "Tick exactly one row, then click Edit.", messages.WARNING)
        return None
    opts = modeladmin.model._meta
    return HttpResponseRedirect(reverse(f"admin:{opts.app_label}_{opts.model_name}_change",
                                        args=[queryset.first().pk]))


@admin.action(description="Delete", permissions=["delete"])
def delete_selected(modeladmin, request, queryset):
    # Same as Django's built-in delete (with its confirmation page), just labelled "Delete".
    return django_delete_selected(modeladmin, request, queryset)


# Re-register so the buttons appear in the order Edit, Delete.
admin.site.disable_action("delete_selected")
admin.site.add_action(edit_selected, "edit_selected")
admin.site.add_action(delete_selected, "delete_selected")


class BaseAdmin(SimpleHistoryAdmin):
    """After Save, go back to the page you came from (?next=...) instead of the admin list."""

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
        return [("active", "Active"), ("removed", "Removed"), ("not_started", "Not started")]

    def queryset(self, request, qs):
        t = date.today()
        if self.value() == "active":
            return qs.filter(Q(end_date__isnull=True) | Q(end_date__gt=t)).filter(
                Q(start_date__isnull=True) | Q(start_date__lte=t))
        if self.value() == "removed":
            return qs.filter(end_date__lte=t)
        if self.value() == "not_started":
            return qs.filter(start_date__gt=t)
        return qs


class RateOverrideInline(admin.TabularInline):
    model = RateOverride
    extra = 0
    fields = ["effective_from", "rate", "reference", "note"]


class CodeMappingInline(admin.TabularInline):
    model = CodeMapping
    extra = 0
    fields = ["platform", "code", "group", "description"]
    fk_name = "line"


@admin.register(RebateLine)
class RebateLineAdmin(BaseAdmin):
    list_display = ["row_id", "platform", "fund_short", "group", "label", "portfolio_code", "start_date", "end_date",
                    "rate_today"]
    list_filter = [StatusFilter, "platform", "fund", "group"]
    search_fields = ["row_id", "dealer_group", "managed_portfolio", "portfolio_code", "group__name", "note"]
    list_select_related = ["fund", "platform", "group"]
    autocomplete_fields = ["group"]
    inlines = [RateOverrideInline, CodeMappingInline]
    list_per_page = 100
    fieldsets = [
        (None, {"fields": ["row_id", "fund", "platform", "group"]}),
        ("Portfolio / client", {"fields": ["dealer_group", "managed_account_series", "managed_portfolio",
                                           "portfolio_code", "registered_scheme"]}),
        ("Dates", {"fields": ["start_date", "end_date"]}),
        ("Other", {"fields": ["note", "payment_details", "contact_emails"]}),
    ]

    def get_changeform_initial_data(self, request):
        data = super().get_changeform_initial_data(request)
        data.setdefault("row_id", RebateLine.next_row_id())
        return data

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


@admin.register(RateCardEntry)
class RateCardEntryAdmin(BaseAdmin):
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


@admin.register(RateOverride)
class RateOverrideAdmin(BaseAdmin):
    list_display = ["line", "effective_from", "rate", "reference"]
    search_fields = ["line__row_id", "line__managed_portfolio", "line__dealer_group", "reference"]
    autocomplete_fields = ["line"]


@admin.register(Fund)
class FundAdmin(BaseAdmin):
    list_display = ["code", "short_name", "name", "standard_fee", "line_count"]
    search_fields = ["code", "name", "short_name"]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(n=Count("lines"))

    @admin.display(description="Lines", ordering="n")
    def line_count(self, obj):
        return obj.n


@admin.register(Platform)
class PlatformAdmin(BaseAdmin):
    list_display = ["name", "display_name", "data_source", "calc_method", "data_expected", "line_count", "sort_order"]
    search_fields = ["name", "display_name"]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(n=Count("lines"))

    @admin.display(description="Lines", ordering="n")
    def line_count(self, obj):
        return obj.n


@admin.register(RebateGroup)
class RebateGroupAdmin(BaseAdmin):
    list_display = ["name", "line_count", "has_contacts", "has_payment_details"]
    search_fields = ["name", "notes"]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(n=Count("lines"))

    @admin.display(description="Lines", ordering="n")
    def line_count(self, obj):
        url = reverse("admin:master_rebateline_changelist") + f"?group__id__exact={obj.pk}"
        return format_html('<a href="{}">{}</a>', url, obj.n)

    @admin.display(description="Contacts", boolean=True)
    def has_contacts(self, obj):
        return bool(obj.contact_emails.strip())

    @admin.display(description="Payment details", boolean=True)
    def has_payment_details(self, obj):
        return bool(obj.payment_details.strip())


@admin.register(CodeMapping)
class CodeMappingAdmin(BaseAdmin):
    list_display = ["platform", "code", "group", "line", "description"]
    list_filter = ["platform", "group"]
    search_fields = ["code", "group__name", "description", "line__row_id"]
    autocomplete_fields = ["group", "line"]
    list_select_related = ["platform", "group", "line"]
    list_per_page = 200


class RateChangeNoticeInline(admin.TabularInline):
    model = RateChangeNotice
    extra = 1
    fields = ["platform", "status", "notified_on", "confirmed_on", "first_seen_period", "notes"]


@admin.register(RateChange)
class RateChangeAdmin(BaseAdmin):
    list_display = ["fund", "group", "platform_label", "old_bps", "new_bps", "effective_from", "status",
                    "rollout"]
    list_filter = ["status", "fund", "group"]
    search_fields = ["group__name", "agreement_reference", "notes"]
    autocomplete_fields = ["group", "rate_card_entry"]
    inlines = [RateChangeNoticeInline]
    readonly_fields = ["created_at", "updated_at"]

    @admin.display(description="Platform")
    def platform_label(self, obj):
        return obj.platform or "All"

    @admin.display(description="Old (bps)")
    def old_bps(self, obj):
        return bps(obj.old_rate)

    @admin.display(description="New (bps)")
    def new_bps(self, obj):
        return bps(obj.new_rate)

    @admin.display(description="Platforms done")
    def rollout(self, obj):
        notices = list(obj.notices.all())
        if not notices:
            return "–"
        done = sum(n.status in (RateChangeNotice.SEEN, RateChangeNotice.CONFIRMED, RateChangeNotice.NA) for n in notices)
        return f"{done}/{len(notices)}"
