"""Rebate master data.

The model mirrors the v6 master workbook:
  Lists        -> Fund, Platform, RebateGroup
  Rebate_Master-> RebateLine
  Rate_Card    -> RateCardEntry   (effective-dated, never overwritten)
  Overrides    -> RateOverride    (effective-dated, per line)
and adds what the workbook could not hold well:
  CodeMapping  -> platform codes (Hub24 MP codes, Netwealth dealer codes, ...) -> group
  RateChange   -> rate changes from proposal to loaded (adds the rate card entry when loaded)

Rates are stored as decimals (0.0004 = 4 bps = 0.04% p.a.).
"""
from django.core.exceptions import ValidationError
from django.core.validators import FileExtensionValidator
from django.db import models
from django.db.models.functions import Lower
from django.utils.text import slugify
from simple_history.models import HistoricalRecords

RATE = dict(max_digits=10, decimal_places=7)


class Fund(models.Model):
    code = models.CharField("APIR code", max_length=12, unique=True)
    name = models.CharField(max_length=200)
    short_name = models.CharField(max_length=40, blank=True, help_text="Name used on the quarterly tracker, e.g. STIF, SIF, GHIF AUD.")
    standard_fee = models.DecimalField("Standard fee (ex GST)", null=True, blank=True, **RATE)
    note = models.TextField(blank=True)
    history = HistoricalRecords()

    class Meta:
        ordering = ["code"]

    def __str__(self):
        return f"{self.short_name or self.name} ({self.code})"


class Platform(models.Model):
    name = models.CharField(max_length=60, unique=True, help_text="Short key, e.g. Hub, Netwealth, BT_Panorama.")
    display_name = models.CharField(max_length=120, blank=True)
    contact_emails = models.TextField("Platform contact", blank=True,
                                      help_text="Who to email at the platform about rebate data, e.g. admin@hub24.com.au.")
    notes = models.TextField(blank=True)
    history = HistoricalRecords()

    class Meta:
        ordering = [Lower("name")]

    def __str__(self):
        return self.display_name or self.name


class RebateGroup(models.Model):
    name = models.CharField(max_length=150, unique=True)
    notes = models.TextField(blank=True)
    history = HistoricalRecords()

    class Meta:
        ordering = [Lower("name")]
        constraints = [models.UniqueConstraint(Lower("name"), name="uniq_group_name_ci")]

    def __str__(self):
        return self.name


class DirectClient(models.Model):
    """A client paid directly (registry holding, not through a platform), with their current details.

    The rebate group comes first: a group can have more than one direct client (e.g. Evidentia has Apex,
    Generation Life and Tanglewood). Master lines that are paid directly point here, so bank details and
    contacts are kept once, not on every line."""

    group = models.ForeignKey(RebateGroup, on_delete=models.PROTECT, related_name="direct_clients",
                              verbose_name="Rebate group")
    investor_name = models.CharField(max_length=200, blank=True, help_text="The account name on the registry.")
    investor_number = models.CharField(max_length=60, help_text="Boardroom Unitholder ID, e.g. U0013707570.")
    bank_details = models.TextField("Bank details for payment", blank=True,
                                    help_text="BSB, account number, account name and any payment reference.")
    contact_emails = models.TextField(blank=True, help_text="Who receives the rebate statement.")
    notes = models.TextField(blank=True)
    history = HistoricalRecords()

    class Meta:
        ordering = [Lower("group__name"), "investor_name", "investor_number"]

    def __str__(self):
        who = self.investor_name or self.investor_number
        return f"{self.group} · {who}" if who else str(self.group)


class RateCardItem(models.Model):
    """A rebate agreement: one rebate group × one fund on the rate card.

    Its rates (RateCardEntry, effective-dated, with platform exceptions) and the master lines it covers hang off it.
    The app creates it with the first rate for the group and fund; lines are linked to it when they are saved."""

    fund = models.ForeignKey(Fund, on_delete=models.PROTECT, related_name="rate_card_items")
    group = models.ForeignKey(RebateGroup, on_delete=models.PROTECT, related_name="rate_card_items")
    note = models.TextField(blank=True)
    history = HistoricalRecords()

    class Meta:
        ordering = [Lower("group__name"), "fund__code"]
        verbose_name = "rate card item"
        constraints = [models.UniqueConstraint(fields=["fund", "group"], name="uniq_rate_card_item")]

    def __str__(self):
        return f"{self.group} – {self.fund.short_name or self.fund.code}"

    @classmethod
    def for_pair(cls, fund_id, group_id):
        return cls.objects.filter(fund_id=fund_id, group_id=group_id).first() if fund_id and group_id else None


class RebateLine(models.Model):
    """One row of the master list: a fund held via a platform for a rebate group/portfolio.

    Every line belongs to a rate card item (its group × fund), which gives it its rate. Fund and group are kept on
    the line too, always the same as the rate card item's, so lists, exports and reports read them directly.
    A planned line (e.g. a launch not yet agreed) has no rate card item yet and is left out of rates and the Tracker."""

    row_id = models.CharField("Row ID", max_length=12, unique=True, editable=False,
                              help_text="Assigned by the system when the line is first saved.")
    fund = models.ForeignKey(Fund, on_delete=models.PROTECT, related_name="lines")
    platform = models.ForeignKey(Platform, on_delete=models.PROTECT, related_name="lines")
    group = models.ForeignKey(RebateGroup, on_delete=models.PROTECT, related_name="lines", null=True, blank=True)
    dealer_group = models.CharField("Dealer group / investment manager", max_length=300, blank=True,
                                    help_text="Company name only. Put ABN / ACN / AFSL numbers in the Note.")
    managed_account_series = models.CharField(max_length=200, blank=True)
    managed_portfolio = models.CharField(max_length=200, blank=True)
    portfolio_code = models.CharField(max_length=60, blank=True, db_index=True)
    registered_scheme = models.CharField(max_length=120, blank=True)
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True, help_text="Set this to remove the line. Never delete a line.")
    note = models.TextField(blank=True)
    direct_client = models.ForeignKey(DirectClient, on_delete=models.SET_NULL, null=True, blank=True,
                                      related_name="lines",
                                      help_text="Only for lines paid directly: who is paid, and how.")
    planned = models.BooleanField(default=False, help_text="Not live yet and no rate agreed (e.g. a launch being "
                                  "set up). Left out of rates, checks and the Tracker until it's unticked.")
    rate_card = models.ForeignKey(RateCardItem, on_delete=models.PROTECT, null=True, blank=True, editable=False,
                                  related_name="lines", help_text="Set by the app from the fund and rebate group.")
    history = HistoricalRecords()

    class Meta:
        ordering = ["row_id"]

    def __str__(self):
        label = self.managed_portfolio or self.dealer_group or (self.group.name if self.group else "")
        return f"{self.row_id} · {self.platform.name} · {self.fund.code} · {label}"

    def clean(self):
        if self.start_date and self.end_date and self.end_date < self.start_date:
            raise ValidationError({"end_date": "End date is before start date."})
        if self.planned or not self.fund_id:
            return
        if not self.group_id:
            raise ValidationError({"group": "Pick the rebate group, or tick Planned if there's no agreement yet."})
        if not RateCardItem.for_pair(self.fund_id, self.group_id):
            raise ValidationError({"group": f"There's no rate card for {self.group} – "
                                            f"{self.fund.short_name or self.fund.code} yet. Add its rate on the Rates "
                                            "tab first (+ Rate card change → New rebate), or tick Planned."})
        if self.direct_client_id and self.direct_client.group_id != self.group_id:
            raise ValidationError({"direct_client": f"That direct client is in {self.direct_client.group}, "
                                                    f"not {self.group}."})

    def save(self, *args, **kwargs):
        if not self.row_id:   # Row IDs are assigned by the system, in order
            self.row_id = RebateLine.next_row_id()
        # the rate card item always follows the line's fund and group (planned lines may have none yet)
        self.rate_card = RateCardItem.for_pair(self.fund_id, self.group_id)
        super().save(*args, **kwargs)

    @staticmethod
    def next_row_id():
        nums = []
        for rid in RebateLine.objects.values_list("row_id", flat=True):
            try:
                nums.append(int(rid[1:]))
            except ValueError:
                pass
        return f"R{(max(nums) if nums else 0) + 1:04d}"


DIRECT_CLIENTS_PLATFORM = "Direct_clients"


class RateCardEntry(models.Model):
    """Rate for fund + rebate group, optionally for one platform only, from a date.

    Add a new entry to change a rate; never edit the old one (it is the history).
    A platform-specific entry beats an 'All platforms' entry.
    """

    fund = models.ForeignKey(Fund, on_delete=models.PROTECT, related_name="rate_cards")
    platform = models.ForeignKey(Platform, on_delete=models.PROTECT, null=True, blank=True,
                                 related_name="rate_cards", help_text="Leave blank for all platforms.")
    group = models.ForeignKey(RebateGroup, on_delete=models.PROTECT, related_name="rate_cards")
    effective_from = models.DateField()
    rate = models.DecimalField(**RATE, help_text="Decimal, e.g. 0.0004 for 4 bps.")
    reference = models.CharField("Reference / approval", max_length=255, blank=True)
    note = models.TextField(blank=True)
    item = models.ForeignKey(RateCardItem, on_delete=models.PROTECT, related_name="entries", editable=False,
                             help_text="The rebate group × fund this rate is for (set by the app).")
    history = HistoricalRecords()

    class Meta:
        ordering = ["fund__code", Lower("group__name"), "platform__name", "effective_from"]
        verbose_name = "rate card entry"
        verbose_name_plural = "rate card"

    def __str__(self):
        return f"{self.fund.code} · {self.group} · {self.platform or 'All'} · from {self.effective_from}: {self.rate_bps} bps"

    @property
    def rate_bps(self):
        return round(float(self.rate) * 10000, 2)

    def clean(self):
        if not (self.fund_id and self.group_id and self.effective_from):
            return
        dup = RateCardEntry.objects.filter(
            fund_id=self.fund_id, group_id=self.group_id, platform_id=self.platform_id,
            effective_from=self.effective_from).exclude(pk=self.pk)
        if dup.exists():
            raise ValidationError("There is already a rate for this fund, group and platform from that date. "
                                  "Use a different effective date.")

    def save(self, *args, **kwargs):
        # the first rate for a group × fund creates its rate card item; fund and group always match the item
        self.item, made = RateCardItem.objects.get_or_create(fund_id=self.fund_id, group_id=self.group_id)
        super().save(*args, **kwargs)
        if made:   # lines already saved for this pair (planned ones too) now have their rate card
            RebateLine.objects.filter(fund_id=self.fund_id, group_id=self.group_id, rate_card__isnull=True).update(
                rate_card=self.item)

    def removal_problem(self):
        """Why this rate can't be taken off the rate card, or "" if it can: the last rate of a rate card item
        can't go while lines that aren't planned still use it."""
        if self.item.entries.exclude(pk=self.pk).exists():
            return ""
        live = self.item.lines.filter(planned=False).count()
        if live:
            return (f"It's the only rate for {self.item}, and {live} line{'s' if live != 1 else ''} use it. "
                    "End or move those lines first, or correct the rate instead.")
        return ""

    def delete(self, *args, **kwargs):
        item = self.item
        result = super().delete(*args, **kwargs)
        if not item.entries.exists() and not item.lines.exists():
            item._change_reason = "Its last rate was taken off the rate card"
            item.delete()
        return result


class AdhocChange(models.Model):
    """A temporary rate for chosen lines for one quarter only.

    It is stored as one RateOverride per line, running from the first to the last day of the quarter.
    The rate card and the lines themselves are not changed; after the quarter the usual rate applies again.
    """

    fund = models.ForeignKey(Fund, on_delete=models.PROTECT, related_name="adhoc_changes")
    group = models.ForeignKey(RebateGroup, on_delete=models.PROTECT, related_name="adhoc_changes")
    platform = models.ForeignKey(Platform, on_delete=models.PROTECT, null=True, blank=True, related_name="adhoc_changes")
    year = models.PositiveIntegerField()
    quarter = models.PositiveSmallIntegerField(choices=[(1, "Q1"), (2, "Q2"), (3, "Q3"), (4, "Q4")])
    rate = models.DecimalField(**RATE)
    reason = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    history = HistoricalRecords()

    class Meta:
        ordering = ["-year", "-quarter", "fund__code"]

    def __str__(self):
        return f"{self.year} Q{self.quarter} · {self.fund.code} · {self.group} · {self.platform or 'All platforms'}"

    @property
    def period(self):
        return f"{self.year} Q{self.quarter}"


class RateOverride(models.Model):
    """A rate for a single line that replaces the rate card rate.

    Runs from effective_from until end_date (inclusive) if one is set, otherwise until a later override replaces it.
    A blank rate ends an earlier open-ended override. Ad hoc changes create these with an end date.
    """

    line = models.ForeignKey(RebateLine, on_delete=models.PROTECT, related_name="overrides")
    effective_from = models.DateField()
    end_date = models.DateField(null=True, blank=True, help_text="Last day the override applies. Blank = until replaced.")
    rate = models.DecimalField(null=True, blank=True, help_text="Leave blank to end the override.", **RATE)
    reference = models.CharField("Reference / approval", max_length=255, blank=True)
    note = models.TextField(blank=True)
    adhoc = models.ForeignKey(AdhocChange, on_delete=models.CASCADE, null=True, blank=True, related_name="overrides")
    history = HistoricalRecords()

    class Meta:
        ordering = ["line__row_id", "effective_from"]
        constraints = [models.UniqueConstraint(fields=["line", "effective_from"], name="uniq_override_line_date")]

    def __str__(self):
        return f"{self.line.row_id} from {self.effective_from}: {self.rate if self.rate is not None else 'ends'}"


class CodeMapping(models.Model):
    """A code as it appears in a platform's data file, mapped to a rebate group (and optionally a line)."""

    platform = models.ForeignKey(Platform, on_delete=models.PROTECT, related_name="code_mappings")
    code = models.CharField(max_length=80)
    group = models.ForeignKey(RebateGroup, on_delete=models.PROTECT, related_name="code_mappings")
    line = models.ForeignKey(RebateLine, on_delete=models.SET_NULL, null=True, blank=True, related_name="code_mappings")
    description = models.CharField(max_length=255, blank=True)
    note = models.TextField(blank=True)
    history = HistoricalRecords()

    class Meta:
        ordering = ["platform__name", "code"]
        constraints = [models.UniqueConstraint(fields=["platform", "code"], name="uniq_mapping_platform_code")]

    def __str__(self):
        return f"{self.platform.name}: {self.code} → {self.group}"

    def clean(self):
        if self.line_id and self.group_id and self.line.group_id and self.line.group_id != self.group_id:
            raise ValidationError({"group": f"Line {self.line.row_id} is in {self.line.group}; "
                                            "the mapping's group has to be the same."})


def agreement_upload_path(instance, filename):
    """data/uploads/agreements/<year>/<fund>_<group>_<original name>"""
    year = instance.effective_from.year if instance.effective_from else "undated"
    return f"agreements/{year}/{instance.fund.code}_{slugify(instance.group.name)}_{filename}"


class RateChange(models.Model):
    """A rate change from proposal to being loaded into the rate card.

    Proposed -> Agreement executed -> Completed. When it reaches "Completed" the app adds the
    matching rate card entry, so calculations pick up the new rate from the effective date.
    """

    PROPOSED = "proposed"
    EXECUTED = "executed"
    LOADED = "loaded"
    STATUS_CHOICES = [
        (PROPOSED, "Proposed"),
        (EXECUTED, "Agreement executed"),
        (LOADED, "Completed"),
    ]

    fund = models.ForeignKey(Fund, on_delete=models.PROTECT, related_name="rate_changes")
    group = models.ForeignKey(RebateGroup, on_delete=models.PROTECT, related_name="rate_changes")
    platform = models.ForeignKey(Platform, on_delete=models.PROTECT, null=True, blank=True,
                                 related_name="rate_changes", help_text="Leave blank if it applies on all platforms.")
    old_rate = models.DecimalField(null=True, blank=True, help_text="Filled in by the app: the rate in force the day "
                                   "before the change.", **RATE)
    new_rate = models.DecimalField(**RATE)
    effective_from = models.DateField()
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=PROPOSED)
    agreement_file = models.FileField(upload_to=agreement_upload_path, blank=True, max_length=255,
                                      validators=[FileExtensionValidator(
                                          ["pdf", "doc", "docx", "msg", "eml", "xls", "xlsx", "png", "jpg", "jpeg"])])
    rate_card_entry = models.ForeignKey(RateCardEntry, on_delete=models.SET_NULL, null=True, blank=True,
                                        related_name="rate_changes", editable=False,
                                        help_text="Set by the app when the change is loaded.")
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    history = HistoricalRecords()

    class Meta:
        ordering = ["-effective_from", "fund__code"]

    def __str__(self):
        return f"{self.fund.code} · {self.group} · {self.platform or 'All'} → {self.new_rate} from {self.effective_from}"

    @property
    def is_loaded(self):
        return self.status == self.LOADED

    @property
    def agreement_name(self):
        """The uploaded file's own name (without the folder and the fund/group prefix added when saving)."""
        if not self.agreement_file:
            return ""
        name = self.agreement_file.name.rsplit("/", 1)[-1]
        prefix = f"{self.fund.code}_{slugify(self.group.name)}_"
        return name[len(prefix):] if name.startswith(prefix) else name


class TrackerRow(models.Model):
    """Progress on one Tracker row (platform × fund × rebate group) in one quarter.

    Only rows someone has touched are stored; any other row is "Not yet start"."""

    NOT_STARTED, IN_PROGRESS, EYE_CHECK, COMPLETE, NA = "not_started", "in_progress", "eye_check", "complete", "na"
    STATUSES = [(NOT_STARTED, "Not yet start"), (IN_PROGRESS, "In progress"), (EYE_CHECK, "Pending eye check"),
                (COMPLETE, "Completed"), (NA, "N/A")]   # N/A: nothing to pay this quarter, as on the workbook

    year = models.PositiveSmallIntegerField()
    quarter = models.PositiveSmallIntegerField()
    platform = models.ForeignKey(Platform, on_delete=models.PROTECT, related_name="+")
    fund = models.ForeignKey(Fund, on_delete=models.PROTECT, related_name="+")
    group = models.ForeignKey(RebateGroup, on_delete=models.PROTECT, related_name="+", null=True, blank=True)
    status = models.CharField(max_length=20, choices=STATUSES, default=NOT_STARTED)
    amount = models.DecimalField("rebate amount ($)", max_digits=14, decimal_places=2, null=True, blank=True,
                                 help_text="The rebate for this row in the quarter, typed in on the Tracker.")
    note = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now=True)
    history = HistoricalRecords()

    class Meta:
        ordering = ["-year", "-quarter", "platform__name"]
        verbose_name = "quarter tracker row"
        constraints = [models.UniqueConstraint(fields=["year", "quarter", "platform", "fund", "group"],
                                               name="uniq_tracker_row")]

    def __str__(self):
        return f"{self.year} Q{self.quarter} · {self.platform.name} · {self.fund.code} · {self.group or '–'}"


class ProgressNote(models.Model):
    """One dated entry in a tracker row's progress log."""

    row = models.ForeignKey(TrackerRow, on_delete=models.CASCADE, related_name="progress")
    text = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)
    created_by = models.CharField(max_length=150, blank=True)
    edited_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]
