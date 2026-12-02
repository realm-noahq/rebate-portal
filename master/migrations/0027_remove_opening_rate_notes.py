"""Drop the "Opening rate" note from the rate card (agreed 2 Dec 2026): it came from the Excel import and only marked
the rates in place when the app started. The app now tells a rate change from a starting rate by itself: a rate
card entry is a change if it replaces an earlier rate or came in through the rate change register.

* The 43 entries whose note is exactly "Opening rate" lose the note.
* A first rate that isn't a starting rate (a new rebate imported with its own note, e.g. the Pitcher Partners
  agreement from 1 Jul 2026) gets a "Closed and loaded" record in the rate change register, linked to its entry,
  so it stays in the Rate changes list.

Every changed record gets a history entry; going back undoes both.
"""
from datetime import timedelta

from django.db import migrations
from django.utils import timezone

NOTE = "Opening rate"
REASON_NOTE = "Removed the \"Opening rate\" note (left over from the Excel import)"
REASON_REGISTER = "Added to the register: a new rebate loaded before the register existed"


def _history(apps, model_name, obj, reason, kind="~"):
    Model = apps.get_model("master", model_name)
    Hist = apps.get_model("master", "Historical" + model_name)
    data = {f.attname: getattr(obj, f.attname) for f in Model._meta.concrete_fields}
    Hist.objects.create(**data, history_date=timezone.now(), history_type=kind, history_change_reason=reason)


def _rate_before(entries, e):
    """The rate on the card for the same fund and group the day before e starts (platform entry beats all-platforms),
    using the entries as they are – the same rule as master/rates.py."""
    day = e.effective_from - timedelta(days=1)
    live = [x for x in entries if x.fund_id == e.fund_id and x.group_id == e.group_id and x.effective_from <= day]
    for plat in ((e.platform_id, None) if e.platform_id else (None,)):
        same = [x for x in live if x.platform_id == plat]
        if same:
            return max(same, key=lambda x: x.effective_from).rate
    return None


def forwards(apps, schema_editor):
    Entry = apps.get_model("master", "RateCardEntry")
    RateChange = apps.get_model("master", "RateChange")
    entries = list(Entry.objects.all())
    in_register = set(RateChange.objects.filter(rate_card_entry__isnull=False).values_list("rate_card_entry_id", flat=True))
    for e in entries:
        if e.pk in in_register or e.reference.startswith(NOTE) or _rate_before(entries, e) is not None:
            continue
        rc = RateChange.objects.create(fund_id=e.fund_id, group_id=e.group_id, platform_id=e.platform_id, old_rate=None,
                                       new_rate=e.rate, effective_from=e.effective_from, status="loaded",
                                       rate_card_entry_id=e.pk, notes=e.reference)
        _history(apps, "RateChange", rc, REASON_REGISTER, kind="+")
    for e in Entry.objects.filter(reference=NOTE):
        e.reference = ""
        e.save(update_fields=["reference"])
        _history(apps, "RateCardEntry", e, REASON_NOTE)


def backwards(apps, schema_editor):
    Entry = apps.get_model("master", "RateCardEntry")
    RateChange = apps.get_model("master", "RateChange")
    HistEntry = apps.get_model("master", "HistoricalRateCardEntry")
    HistChange = apps.get_model("master", "HistoricalRateChange")
    noted = set(HistEntry.objects.filter(history_change_reason=REASON_NOTE).values_list("id", flat=True))
    Entry.objects.filter(pk__in=noted, reference="").update(reference=NOTE)
    added = set(HistChange.objects.filter(history_change_reason=REASON_REGISTER).values_list("id", flat=True))
    RateChange.objects.filter(pk__in=added).delete()
    HistEntry.objects.filter(history_change_reason=REASON_NOTE).delete()
    HistChange.objects.filter(id__in=added).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("master", "0026_directclient_investor_number_required"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
