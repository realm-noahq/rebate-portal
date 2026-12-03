from datetime import date, timedelta
from decimal import Decimal

from django import forms

from .models import AdhocChange, Fund, Platform, RateCardEntry, RateChange, RateOverride, RebateGroup, RebateLine
from .rates import RateBook, bps, quarter_bounds

BPS = Decimal(10000)
MAX_UPLOAD_MB = 20


def rate_before(fund_id, platform_id, group_id, effective_from):
    """The rate in force the day before a change takes effect (platform rate if any, else all-platforms rate)."""
    if not (fund_id and group_id and effective_from):
        return None
    return RateBook().card_rate(fund_id, platform_id, group_id, effective_from - timedelta(days=1))


class RateChangeForm(forms.ModelForm):
    """Add / edit a rate change from the pop-up on the Rates tab. The old rate is looked up, not typed."""

    new_rate_bps = forms.DecimalField(label="New rate (bps)", min_value=0, max_digits=9, decimal_places=4,
                                      widget=forms.NumberInput(attrs={"step": "0.01", "placeholder": "e.g. 4",
                                                                    "data-rate-check": ""}))

    class Meta:
        model = RateChange
        fields = ["fund", "group", "platform", "effective_from", "status", "agreement_file", "notes"]
        labels = {"group": "Rebate group", "effective_from": "Effective from", "agreement_file": "Agreement"}
        widgets = {
            "effective_from": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "notes": forms.Textarea(attrs={"rows": 2, "placeholder": "Optional"}),
            "agreement_file": forms.ClearableFileInput(attrs={"accept": ".pdf,.doc,.docx,.msg,.eml,.xls,.xlsx,.png,.jpg,.jpeg"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["platform"].empty_label = "All platforms"
        self.fields["fund"].empty_label = "Choose a fund"
        self.fields["group"].empty_label = "Choose a rebate group"
        if self.instance.pk and self.instance.new_rate is not None:
            self.initial["new_rate_bps"] = (self.instance.new_rate * BPS).normalize()

    def clean_agreement_file(self):
        f = self.cleaned_data.get("agreement_file")
        if f and hasattr(f, "size") and f.size > MAX_UPLOAD_MB * 1024 * 1024:
            raise forms.ValidationError(f"The file is over {MAX_UPLOAD_MB} MB.")
        return f

    def clean(self):
        data = super().clean()
        fund, group, platform = data.get("fund"), data.get("group"), data.get("platform")
        eff, new_bps = data.get("effective_from"), data.get("new_rate_bps")
        if not (fund and group and eff and new_bps is not None):
            return data
        new_rate = (new_bps / BPS).quantize(Decimal("0.0000001"))
        old = rate_before(fund.id, platform.id if platform else None, group.id, eff)
        if old is not None and old == new_rate:
            self.add_error("new_rate_bps", f"That is the current rate ({bps(old)} bps).")
        if data.get("status") == RateChange.LOADED:
            clash = RateCardEntry.objects.filter(fund=fund, group=group, platform=platform, effective_from=eff) \
                .exclude(rate=new_rate).first()
            if clash:
                self.add_error("effective_from", f"The rate card already has {bps(clash.rate)} bps from this date for "
                                                 f"{group} / {platform or 'all platforms'}. Pick another date.")
        data["new_rate"] = new_rate
        data["old_rate"] = old
        return data

    def save(self, commit=True):
        rc = super().save(commit=False)
        rc.new_rate = self.cleaned_data["new_rate"]
        rc.old_rate = self.cleaned_data["old_rate"]
        if commit:
            rc.save()
            if rc.status == RateChange.LOADED:
                load_into_rate_card(rc)
        return rc


RATE_CHANGE_ROW_FIELDS = ["fund", "group", "platform", "effective_from", "new_rate_bps"]


def rate_change_rows(data, files, editing=None):
    """The Add rate card change pop-up posts one set of row fields per rate (fund, group, platform, date and new
    rate, in row order) plus a status, notes and agreement file shared by every row. Returns one RateChangeForm per
    filled-in row (blank rows are skipped; always at least one form). Updating a saved change uses the first row only."""
    cols = {k: data.getlist(k) for k in RATE_CHANGE_ROW_FIELDS}
    shared = {k: data.get(k, "") for k in ("status", "notes")}
    n = max(len(v) for v in cols.values())
    rows = []
    for i in range(n):
        row = {k: (cols[k][i] if i < len(cols[k]) else "") for k in RATE_CHANGE_ROW_FIELDS}
        if any(row[k].strip() for k in RATE_CHANGE_ROW_FIELDS if k != "platform"):
            rows.append(row)
    rows = (rows or [{}])[:1] if editing else (rows or [{}])
    # the file is checked (size, type) on the first row only; the other rows share the file it saves
    return [RateChangeForm({**row, **shared}, files if i == 0 else None, instance=editing if i == 0 else None,
                           auto_id=False) for i, row in enumerate(rows)]


def load_into_rate_card(rc):
    """Add (or link) the rate card entry for a change that is Completed."""
    entry = RateCardEntry.objects.filter(fund=rc.fund, group=rc.group, platform=rc.platform,
                                         effective_from=rc.effective_from).first()
    if entry is None:
        ref = f"Rate change #{rc.pk}" + (f" – {rc.agreement_name}" if rc.agreement_file else "")
        entry = RateCardEntry(fund=rc.fund, group=rc.group, platform=rc.platform, effective_from=rc.effective_from,
                              rate=rc.new_rate, reference=ref[:255], note=rc.notes)
        entry._change_reason = f"Loaded from rate change #{rc.pk}"
        entry.save()
    if rc.rate_card_entry_id != entry.id:
        rc.rate_card_entry = entry
        rc.save(update_fields=["rate_card_entry", "updated_at"])
    return entry


def rate_before_entry(entry, eff):
    """The rate in force the day before eff for the entry's fund, group and platform, leaving the entry itself out
    (it may be moving to another date). A platform rate beats the all-platforms rate, as in master/rates.py."""
    earlier = RateCardEntry.objects.filter(fund_id=entry.fund_id, group_id=entry.group_id, effective_from__lt=eff) \
        .exclude(pk=entry.pk).order_by("-effective_from")
    for plat in ((entry.platform_id, None) if entry.platform_id else (None,)):
        e = earlier.filter(platform_id=plat).first()
        if e:
            return e.rate
    return None


def tracker_impact(entry, dates):
    """Tracker rows with progress (a status, amount, note or progress entry) in the quarters a change to this rate
    card entry would affect: from the earliest of the dates until the next rate for the same fund, group and platform.
    Returns one line of text per quarter, oldest first."""
    from django.db.models import Count
    from .models import TrackerRow

    start = min(dates)
    later = RateCardEntry.objects.filter(fund_id=entry.fund_id, group_id=entry.group_id, platform_id=entry.platform_id,
                                         effective_from__gt=max(dates)).exclude(pk=entry.pk) \
        .order_by("effective_from").first()
    end = later.effective_from if later else None
    rows = TrackerRow.objects.filter(fund_id=entry.fund_id, group_id=entry.group_id).annotate(n_notes=Count("progress"))
    if entry.platform_id:
        rows = rows.filter(platform_id=entry.platform_id)
    by_quarter = {}
    for r in rows.select_related("platform"):
        q_start, q_end = quarter_bounds(r.year, r.quarter)
        if q_end < start or (end and q_start >= end):
            continue
        if r.status != TrackerRow.NOT_STARTED or r.amount is not None or r.note or r.n_notes:
            by_quarter.setdefault((r.year, r.quarter), []).append(r)
    out = []
    for (y, q), rs in sorted(by_quarter.items()):
        done = sum(r.status == TrackerRow.COMPLETE for r in rs)
        amounts = sum(r.amount for r in rs if r.amount is not None)
        out.append(f"{y} Q{q}: {len(rs)} Tracker row{'s' if len(rs) != 1 else ''} with progress"
                   f"{f' ({done} complete)' if done else ''}"
                   f"{f', ${amounts:,.2f} entered' if any(r.amount is not None for r in rs) else ''}"
                   f" – {', '.join(sorted({r.platform.name for r in rs}))}")
    return out


class CompletedChangeForm(forms.Form):
    """A completed rate card change (a rate card entry, with or without a record in the register):
    * correct – fix a wrong rate or date; the register record and the rate card entry change together;
    * revert  – move it back to in progress; the rate comes off the rate card until it is completed again.
    Both need a reason, which goes into History, and a tick when Tracker quarters it affects already have progress."""

    CORRECT, REVERT = "correct", "revert"
    action = forms.ChoiceField(choices=[(CORRECT, "Correct this change"), (REVERT, "Move back to in progress")],
                               widget=forms.RadioSelect, initial=CORRECT)
    effective_from = forms.DateField(required=False, widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"))
    new_rate_bps = forms.DecimalField(label="Rate (bps)", required=False, min_value=0, max_digits=9, decimal_places=4,
                                      widget=forms.NumberInput(attrs={"step": "0.01", "data-rate-check": ""}))
    agreement_file = forms.FileField(required=False, widget=forms.ClearableFileInput(
        attrs={"accept": ".pdf,.doc,.docx,.msg,.eml,.xls,.xlsx,.png,.jpg,.jpeg"}))
    notes = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))
    revert_status = forms.ChoiceField(label="Move back to", initial=RateChange.EXECUTED,
                                      choices=[(RateChange.EXECUTED, "Agreement executed"),
                                               (RateChange.PROPOSED, "Proposed")])
    reason = forms.CharField(widget=forms.Textarea(attrs={"rows": 2, "placeholder": "e.g. Typed 3 bps instead of 4"}),
                             error_messages={"required": "Say why – it goes into History."})
    confirm_tracker = forms.BooleanField(required=False)

    def __init__(self, *args, entry, **kwargs):
        self.entry, self.impact = entry, []
        self.change = entry.rate_changes.order_by("-pk").first() if entry.pk else None
        initial = {"effective_from": entry.effective_from, "new_rate_bps": (entry.rate * BPS).normalize(),
                   "notes": self.change.notes if self.change else entry.note}
        super().__init__(*args, initial={**initial, **kwargs.pop("initial", {})}, **kwargs)

    def clean_agreement_file(self):
        f = self.cleaned_data.get("agreement_file")
        if f and f.size > MAX_UPLOAD_MB * 1024 * 1024:
            raise forms.ValidationError(f"The file is over {MAX_UPLOAD_MB} MB.")
        return f

    def clean(self):
        data = super().clean()
        e, action = self.entry, data.get("action")
        dates = [e.effective_from]
        if action == self.CORRECT:
            eff, new_bps = data.get("effective_from"), data.get("new_rate_bps")
            if not eff:
                self.add_error("effective_from", "Enter the date.")
            if new_bps is None:
                self.add_error("new_rate_bps", "Enter the rate.")
            if not eff or new_bps is None:
                return data
            new_rate = (new_bps / BPS).quantize(Decimal("0.0000001"))
            notes = data.get("notes", "")
            old_notes = self.change.notes if self.change else e.note
            if (eff, new_rate, notes) == (e.effective_from, e.rate, old_notes) and not data.get("agreement_file"):
                raise forms.ValidationError("Nothing has changed.")
            clash = RateCardEntry.objects.filter(fund_id=e.fund_id, group_id=e.group_id, platform_id=e.platform_id,
                                                 effective_from=eff).exclude(pk=e.pk).first()
            if clash:
                self.add_error("effective_from", f"The rate card already has {bps(clash.rate)} bps from this date for "
                                                 f"{e.group} / {e.platform or 'all platforms'}.")
            before = rate_before_entry(e, eff)
            if before is not None and before == new_rate:
                self.add_error("new_rate_bps", f"That is the rate before it ({bps(before)} bps), so it wouldn't be a "
                                               "change. To undo the change, move it back to in progress.")
            data.update(new_rate=new_rate, old_rate=before)
            dates.append(eff)
        elif action == self.REVERT and e.pk:
            problem = e.removal_problem()
            if problem:
                raise forms.ValidationError(f"It can't be moved back. {problem}")
        if action and not self.errors:
            self.impact = tracker_impact(e, dates)
            if self.impact and not data.get("confirm_tracker"):
                self.add_error("confirm_tracker", "Tracker quarters this affects already have progress. Check them, "
                                                  "then tick to confirm.")
        return data

    def save(self):
        """Returns the rate change record (created for an entry that had none when it is moved back)."""
        from django.db import transaction

        d, e, rc = self.cleaned_data, self.entry, self.change
        reason = d["reason"].strip()
        with transaction.atomic():
            if d["action"] == self.CORRECT:
                why = f"Corrected on the Rates tab: {reason}"
                e.effective_from, e.rate, e.note = d["effective_from"], d["new_rate"], d["notes"]
                e._change_reason = why
                e.save()
                if rc:
                    rc.effective_from, rc.new_rate, rc.old_rate, rc.notes = (d["effective_from"], d["new_rate"],
                                                                            d["old_rate"], d["notes"])
                    if d.get("agreement_file"):
                        rc.agreement_file = d["agreement_file"]
                    rc._change_reason = why
                    rc.save()
                return rc
            label = dict(RateChange.STATUS_CHOICES)[d["revert_status"]]
            if rc is None:   # a completed rate from before the register: it gets a register record to carry on in
                rc = RateChange(fund_id=e.fund_id, group_id=e.group_id, platform_id=e.platform_id,
                                effective_from=e.effective_from, new_rate=e.rate,
                                old_rate=rate_before_entry(e, e.effective_from), notes=e.note or e.reference)
            rc.status, rc.rate_card_entry = d["revert_status"], None
            rc._change_reason = f"Moved back to {label}: {reason}"
            rc.save()
            e._change_reason = f"Taken off the rate card – rate change #{rc.pk} moved back to {label}: {reason}"
            e.delete()
            return rc


QUARTER_CHOICES = [(1, "Q1 (Jan)"), (2, "Q2 (Apr)"), (3, "Q3 (Jul)"), (4, "Q4 (Oct)")]


class AdhocChangeForm(forms.Form):
    """A temporary rate for chosen lines, for one quarter only. Doesn't change the rate card or the lines."""

    fund = forms.ModelChoiceField(Fund.objects.all(), empty_label="Choose a fund")
    group = forms.ModelChoiceField(RebateGroup.objects.all(), label="Rebate group", empty_label="Choose a rebate group")
    platform = forms.ModelChoiceField(Platform.objects.all(), required=False, empty_label="All platforms")
    year = forms.TypedChoiceField(coerce=int)
    quarter = forms.TypedChoiceField(coerce=int, choices=QUARTER_CHOICES)
    rate_bps = forms.DecimalField(label="Rate for the quarter (bps)", min_value=0, max_digits=9, decimal_places=4,
                                  widget=forms.NumberInput(attrs={"step": "0.01", "placeholder": "e.g. 3",
                                                                "data-rate-check": ""}))
    lines = forms.ModelMultipleChoiceField(RebateLine.objects.all(), required=True,
                                           error_messages={"required": "Tick at least one line."})
    reason = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2, "placeholder": "Why this quarter differs"}))

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["year"].choices = [(y, y) for y in range(2024, date.today().year + 2)]

    def clean(self):
        data = super().clean()
        fund, group, platform = data.get("fund"), data.get("group"), data.get("platform")
        year, q, lines = data.get("year"), data.get("quarter"), data.get("lines")
        if not (fund and group and year and q and lines):
            return data
        start, end = quarter_bounds(year, q)
        book = RateBook()
        wrong = [l.row_id for l in lines if l.fund_id != fund.id or l.group_id != group.id
                 or (platform and l.platform_id != platform.id)]
        if wrong:
            self.add_error("lines", f"These lines don't match the fund / group / platform: {', '.join(wrong)}")
        not_live = [l.row_id for l in lines if not book.segments(l, start, end)]
        if not_live:
            self.add_error("lines", f"These lines aren't live in {year} Q{q}: {', '.join(not_live)}")
        taken = RateOverride.objects.filter(line__in=lines, effective_from=start).values_list("line__row_id", flat=True)
        if taken:
            self.add_error("lines", f"Already has an ad hoc change for {year} Q{q}: {', '.join(sorted(taken))}")
        data["start"], data["end"] = start, end
        data["rate"] = (data["rate_bps"] / BPS).quantize(Decimal("0.0000001")) if data.get("rate_bps") is not None else None
        return data

    def save(self):
        d = self.cleaned_data
        ac = AdhocChange(fund=d["fund"], group=d["group"], platform=d["platform"], year=d["year"], quarter=d["quarter"],
                         rate=d["rate"], reason=d["reason"])
        ac.save()
        for line in d["lines"]:
            o = RateOverride(line=line, effective_from=d["start"], end_date=d["end"], rate=d["rate"], adhoc=ac,
                             reference=f"Ad hoc change {ac.period}", note=d["reason"])
            o._change_reason = f"Ad hoc change #{ac.pk}"
            o.save()
        return ac


class LineRowForm(forms.ModelForm):
    """One row on the Add lines page. Row IDs are given by the system when the rows are saved."""

    class Meta:
        model = RebateLine
        fields = ["fund", "platform", "group", "dealer_group", "managed_account_series", "managed_portfolio",
                  "portfolio_code", "registered_scheme", "start_date", "end_date", "note", "planned"]
        widgets = {
            "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "end_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "note": forms.TextInput(),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["fund"].label_from_instance = lambda f: f"{f.short_name or f.name} ({f.code})"
        self.fields["platform"].label_from_instance = lambda p: p.name
        for name in ("fund", "platform", "group"):
            self.fields[name].empty_label = ""

    def clean_dealer_group(self):
        from .dealer import add_details_to_note, clean_dealer_group, is_placeholder, needs_cleaning
        text = self.cleaned_data.get("dealer_group", "")
        if is_placeholder(text):   # "Managed Portfolio" is the line type, not a dealer
            return ""
        if needs_cleaning(text):   # company name only; the ABN / AFSL text goes to the Note (as on import)
            self._dealer_details = text
            return clean_dealer_group(text)
        return text

    def clean(self):
        data = super().clean()
        details = getattr(self, "_dealer_details", None)
        if details:
            from .dealer import add_details_to_note
            data["note"] = add_details_to_note(data.get("note", ""), details)
        return data


LineRowFormSet = forms.modelformset_factory(RebateLine, form=LineRowForm, extra=0)
