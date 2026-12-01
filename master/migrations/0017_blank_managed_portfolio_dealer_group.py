"""Blank the Dealer group where it only says "Managed Portfolio" (373 Hub lines).

That is the line type, not a dealer; the portfolio itself is in Managed portfolio. Each changed line gets a history
entry. Going back puts "Managed Portfolio" back on the lines this changed.
"""
from django.db import migrations
from django.utils import timezone

REASON = 'Dealer group: removed "Managed Portfolio" (the line type, not a dealer)'


def forwards(apps, schema_editor):
    RebateLine = apps.get_model("master", "RebateLine")
    Hist = apps.get_model("master", "HistoricalRebateLine")
    fields = [f.attname for f in RebateLine._meta.concrete_fields]
    now = timezone.now()
    for line in RebateLine.objects.filter(dealer_group__iexact="Managed Portfolio"):
        line.dealer_group = ""
        line.save(update_fields=["dealer_group"])
        Hist.objects.create(**{f: getattr(line, f) for f in fields}, history_date=now, history_type="~",
                            history_change_reason=REASON)


def backwards(apps, schema_editor):
    RebateLine = apps.get_model("master", "RebateLine")
    Hist = apps.get_model("master", "HistoricalRebateLine")
    ids = Hist.objects.filter(history_change_reason=REASON).values_list("id", flat=True)
    RebateLine.objects.filter(id__in=list(ids), dealer_group="").update(dealer_group="Managed Portfolio")
    Hist.objects.filter(history_change_reason=REASON).delete()


class Migration(migrations.Migration):
    dependencies = [("master", "0016_remove_quarter_rate_records")]
    operations = [migrations.RunPython(forwards, backwards)]
