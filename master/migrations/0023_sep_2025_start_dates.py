"""Lines that started on 3 Sep 2025 (R0116–R0123) move to 1 Sep 2025, as agreed on 2 Dec 2026, like the
3 Oct 2024 starts in 0022. Each changed line gets a history entry; going back restores 3 Sep 2025."""
from datetime import date

from django.db import migrations
from django.utils import timezone

OLD_START, NEW_START = date(2025, 9, 3), date(2025, 9, 1)
REASON = "Start date moved from 3 Sep 2025 to 1 Sep 2025"


def forwards(apps, schema_editor):
    RebateLine = apps.get_model("master", "RebateLine")
    Hist = apps.get_model("master", "HistoricalRebateLine")
    for line in RebateLine.objects.filter(start_date=OLD_START):
        line.start_date = NEW_START
        line.save(update_fields=["start_date"])
        data = {f.attname: getattr(line, f.attname) for f in RebateLine._meta.concrete_fields}
        Hist.objects.create(**data, history_date=timezone.now(), history_type="~", history_change_reason=REASON)


def backwards(apps, schema_editor):
    RebateLine = apps.get_model("master", "RebateLine")
    Hist = apps.get_model("master", "HistoricalRebateLine")
    moved = set(Hist.objects.filter(history_change_reason=REASON).values_list("id", flat=True))
    RebateLine.objects.filter(pk__in=moved, start_date=NEW_START).update(start_date=OLD_START)
    Hist.objects.filter(history_change_reason=REASON).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('master', '0022_implied_start_dates'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
