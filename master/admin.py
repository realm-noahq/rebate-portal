from datetime import date

from django.contrib import admin
from django.db.models import Count, Q
from django.urls import reverse
from django.utils.html import format_html
from simple_history.admin import SimpleHistoryAdmin

from .models import (CodeMapping, Fund, Platform, RateCardEntry, RateChange, RateChangeNotice, RateOverride,
                     RebateGroup, RebateLine)
from .rates import RateBook, bps

admin.site.site_header = "Rebate Hub"
admin.site.site_title = "Rebate Hub"
admin.site.index_title = "Master data"
admin.site.site_url = "/"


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
class RebateLineAdmin(SimpleHistoryAdmin):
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
class RateCardEntryAdmin(SimpleHistoryAdmin):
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
class RateOverrideAdmin(SimpleHistoryAdmin):
    list_display = ["line", "effective_from", "rate", "reference"]
    search_fields = ["line__row_id", "line__managed_portfolio", "line__dealer_group", "reference"]
    autocomplete_fields = ["line"]


@admin.register(Fund)
class FundAdmin(SimpleHistoryAdmin):
    list_display = ["code", "short_name", "name", "standard_fee", "line_count"]
    search_fields = ["code", "name", "short_name"]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(n=Count("lines"))

    @admin.display(description="Lines", ordering="n")
    def line_count(self, obj):
        return obj.n


@admin.register(Platform)
class PlatformAdmin(SimpleHistoryAdmin):
    list_display = ["name", "display_name", "data_source", "calc_method", "data_expected", "line_count", "sort_order"]
    list_editable = ["sort_order"]
    search_fields = ["name", "display_name"]

    def get_queryset(self, request):
        return super().get_queryset(request).annotate(n=Count("lines"))

    @admin.display(description="Lines", ordering="n")
    def line_count(self, obj):
        return obj.n


@admin.register(RebateGroup)
class RebateGroupAdmin(SimpleHistoryAdmin):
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
class CodeMappingAdmin(SimpleHistoryAdmin):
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
class RateChangeAdmin(SimpleHistoryAdmin):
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
