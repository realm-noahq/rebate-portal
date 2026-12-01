"""Start dates for master lines that had none, implied from the lines around them (Row IDs run roughly in date
order), as agreed on 2 Dec 2026:

* where the dated lines either side agree, that date (R0456–R0461, R0516–R0521, R0909);
* R0419–R0453, between R0418 (3 Oct 2024) and R0454 (1 Apr 2025): 1 Oct 2024;
* R0496, R0499, R0916, whose neighbours are out of order: the earlier neighbour's date.

Lines that started on 3 Oct 2024 move to 1 Oct 2024 (the quarter start), to match.
Each changed line gets a history entry; going back restores the previous dates.
"""
from datetime import date

from django.db import migrations
from django.utils import timezone

IMPLIED = {
    **{f"R{n:04d}": date(2025, 7, 1) for n in range(456, 462)},
    **{f"R{n:04d}": date(2025, 1, 1) for n in range(516, 522)},
    "R0909": date(2026, 7, 1),
    **{f"R{n:04d}": date(2024, 10, 1) for n in range(419, 454)},
    "R0496": date(2024, 4, 1),
    "R0499": date(2021, 7, 1),
    "R0916": date(2024, 1, 1),
}
OLD_START, NEW_START = date(2024, 10, 3), date(2024, 10, 1)
REASON_IMPLIED = "Start date implied from neighbouring Row IDs (was blank)"
REASON_MOVED = "Start date moved from 3 Oct 2024 to the quarter start, 1 Oct 2024"


def _history(apps, line, reason):
    RebateLine = apps.get_model("master", "RebateLine")
    Hist = apps.get_model("master", "HistoricalRebateLine")
    data = {f.attname: getattr(line, f.attname) for f in RebateLine._meta.concrete_fields}
    Hist.objects.create(**data, history_date=timezone.now(), history_type="~", history_change_reason=reason)


def forwards(apps, schema_editor):
    RebateLine = apps.get_model("master", "RebateLine")
    for line in RebateLine.objects.filter(row_id__in=IMPLIED, start_date__isnull=True):
        line.start_date = IMPLIED[line.row_id]
        line.save(update_fields=["start_date"])
        _history(apps, line, REASON_IMPLIED)
    for line in RebateLine.objects.filter(start_date=OLD_START):
        line.start_date = NEW_START
        line.save(update_fields=["start_date"])
        _history(apps, line, REASON_MOVED)


def backwards(apps, schema_editor):
    RebateLine = apps.get_model("master", "RebateLine")
    Hist = apps.get_model("master", "HistoricalRebateLine")
    moved = set(Hist.objects.filter(history_change_reason=REASON_MOVED).values_list("id", flat=True))
    RebateLine.objects.filter(pk__in=moved, start_date=NEW_START).update(start_date=OLD_START)
    implied = set(Hist.objects.filter(history_change_reason=REASON_IMPLIED).values_list("id", flat=True))
    for line in RebateLine.objects.filter(pk__in=implied, row_id__in=IMPLIED):
        if line.start_date == IMPLIED[line.row_id]:
            line.start_date = None
            line.save(update_fields=["start_date"])
    Hist.objects.filter(history_change_reason__in=[REASON_IMPLIED, REASON_MOVED]).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('master', '0021_remove_platform_data_source'),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
