"""Move the rebate amounts that the Q3 Dashboard import wrote into Tracker notes ("Q3 tracker: rebate amount $1,406.95")
into the new Amount column, and take them out of the note. Anything else on that line (rate mismatches, status on
the tracker) stays in the note. Each changed row gets a history entry; going back puts the amounts into the notes again.
"""
import re
from decimal import Decimal

from django.db import migrations
from django.utils import timezone

REASON = "Rebate amount moved from the note into the Amount column"
LINE = re.compile(r"^(Q\d tracker: )(.*)$")
AMOUNT = re.compile(r"^rebate amount \$(-?[\d,]+(?:\.\d+)?)$")


def _history(apps, row, reason):
    TrackerRow = apps.get_model("master", "TrackerRow")
    Hist = apps.get_model("master", "HistoricalTrackerRow")
    data = {f.attname: getattr(row, f.attname) for f in TrackerRow._meta.concrete_fields}
    Hist.objects.create(**data, history_date=timezone.now(), history_type="~", history_change_reason=reason)


def split_note(note):
    """(note without the amount, amount or None)."""
    lines, amount = [], None
    for text in note.split("\n"):
        m = LINE.match(text)
        if m and amount is None:
            parts = m.group(2).split("; ")
            for i, part in enumerate(parts):
                a = AMOUNT.match(part)
                if a:
                    amount = Decimal(a.group(1).replace(",", ""))
                    del parts[i]
                    break
            if parts != m.group(2).split("; "):
                if parts:
                    lines.append(m.group(1) + "; ".join(parts))
                continue
        lines.append(text)
    return "\n".join(lines).strip(), amount


def forwards(apps, schema_editor):
    TrackerRow = apps.get_model("master", "TrackerRow")
    for row in TrackerRow.objects.filter(note__contains="rebate amount $", amount__isnull=True):
        note, amount = split_note(row.note)
        if amount is None:
            continue
        row.note, row.amount = note, amount
        row.save(update_fields=["note", "amount"])
        _history(apps, row, REASON)


def backwards(apps, schema_editor):
    TrackerRow = apps.get_model("master", "TrackerRow")
    Hist = apps.get_model("master", "HistoricalTrackerRow")
    moved = set(Hist.objects.filter(history_change_reason=REASON).values_list("id", flat=True))
    for row in TrackerRow.objects.filter(pk__in=moved, amount__isnull=False):
        piece = f"rebate amount ${row.amount:,.2f}"
        lines = row.note.split("\n") if row.note else []
        for i, text in enumerate(lines):
            m = LINE.match(text)
            if m:
                lines[i] = m.group(1) + piece + "; " + m.group(2)
                break
        else:
            lines.append(f"Q{row.quarter} tracker: {piece}")
        row.note, row.amount = "\n".join(lines), None
        row.save(update_fields=["note", "amount"])
    Hist.objects.filter(history_change_reason=REASON).delete()


class Migration(migrations.Migration):

    dependencies = [
        ("master", "0024_trackerrow_amount"),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
