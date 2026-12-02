"""Load a quarterly tracker workbook's Dashboard sheet into the Tracker (status, amount and note per row).

    manage.py import_tracker_dashboard "data/source/Rebate Tracker Template Q3 2026.xlsx" --dry-run
    manage.py import_tracker_dashboard "data/source/Rebate Tracker Template Q3 2026.xlsx"

Each Dashboard row (Fund, APIR code, Quarter end, Platform, Group, Rebate rate, Rate mismatches, Status,
Rebate Amount, Note) is matched to the Tracker row with the same platform, APIR code and rebate group in that
quarter. The status is mapped to the Tracker's four and the rebate amount goes into the Amount column; the Dashboard
note goes into the row's note with the rate-mismatch count after it (the Tracker has no column for that). The
workbook is only read.
"""
from datetime import date, datetime
from decimal import Decimal

import openpyxl
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from master.models import TrackerRow
from master.views import _quarter_rows

STATUS = {
    "completed": TrackerRow.COMPLETE, "complete": TrackerRow.COMPLETE,
    "n/a": TrackerRow.COMPLETE,                      # nothing to pay this quarter (no holdings) – done
    "in progress": TrackerRow.IN_PROGRESS,
    "pending eye check": TrackerRow.EYE_CHECK, "eye check": TrackerRow.EYE_CHECK,
    "not yet start": TrackerRow.NOT_STARTED, "not started": TrackerRow.NOT_STARTED, "": TrackerRow.NOT_STARTED,
}


def _key(platform, code, group):
    return (str(platform or "").strip().lower(), str(code or "").strip().upper(), str(group or "").strip().lower())


class Command(BaseCommand):
    help = "Import a tracker workbook's Dashboard sheet (status, amount and note) into the Tracker."

    def add_arguments(self, parser):
        parser.add_argument("path")
        parser.add_argument("--sheet", default="Dashboard")
        parser.add_argument("--year", type=int, help="Default: from the Quarter end column")
        parser.add_argument("--quarter", type=int, choices=[1, 2, 3, 4])
        parser.add_argument("--dry-run", action="store_true", help="Show what would change, save nothing")

    def handle(self, path, sheet, year, quarter, dry_run, **opts):
        wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        if sheet not in wb.sheetnames:
            raise CommandError(f"No '{sheet}' sheet in {path}")
        it = wb[sheet].iter_rows(values_only=True)
        head = [str(h or "").strip().lower() for h in next(it)]
        col = {name: head.index(name) for name in ("apir code", "quarter end", "platform", "group", "status", "note")}
        amount_col = next((i for i, h in enumerate(head) if h.startswith("rebate amount")), None)
        mismatch_col = head.index("rate mismatches") if "rate mismatches" in head else None
        data = [r for r in it if r and r[col["apir code"]]]
        wb.close()   # read-only workbooks keep the file open until closed

        if not (year and quarter):
            ends = {r[col["quarter end"]] for r in data if isinstance(r[col["quarter end"]], (date, datetime))}
            if len(ends) != 1:
                raise CommandError("Can't tell the quarter from the Quarter end column; pass --year and --quarter")
            end = ends.pop()
            year, quarter = end.year, (end.month - 1) // 3 + 1

        _, _, rows = _quarter_rows(year, quarter)
        index = {}
        for t in rows:
            for pname in {t["platform"].name, t["platform"].display_name}:
                if pname:
                    index[_key(pname, t["fund"].code, t["group"].name if t["group"] else "")] = t

        reason = f"Imported from {path.replace(chr(92), '/').rsplit('/', 1)[-1]} ({sheet})"
        done, missing, unknown = [], [], []
        with transaction.atomic():
            for r in data:
                t = index.get(_key(r[col["platform"]], r[col["apir code"]], r[col["group"]]))
                if not t:
                    missing.append(r)
                    continue
                raw = str(r[col["status"]] or "").strip()
                status = STATUS.get(raw.lower())
                if status is None:
                    unknown.append(raw)
                    status = TrackerRow.NOT_STARTED
                extra = []
                amount = None
                if amount_col is not None and isinstance(r[amount_col], (int, float)):
                    amount = Decimal(str(r[amount_col])).quantize(Decimal("0.01"))
                if mismatch_col is not None and isinstance(r[mismatch_col], (int, float)) and r[mismatch_col]:
                    extra.append(f"{r[mismatch_col]:,} rate mismatches")
                if raw.lower() == "n/a" or raw.lower() not in STATUS:   # keep what the tracker said
                    extra.append(f"status on tracker: {raw}")
                note = str(r[col["note"]] or "").strip()
                if extra:
                    note = (note + "\n" if note else "") + f"Q{quarter} tracker: " + "; ".join(extra)

                obj, _ = TrackerRow.objects.get_or_create(
                    year=year, quarter=quarter, platform=t["platform"], fund=t["fund"], group=t["group"])
                obj.status, obj.note = status, note
                if amount is not None:
                    obj.amount = amount
                obj._change_reason = reason
                obj.save()
                done.append((t, status))
            if dry_run:
                transaction.set_rollback(True)

        self.stdout.write(f"{year} Q{quarter}: {len(data)} Dashboard rows, {len(rows)} Tracker rows")
        self.stdout.write(f"  {'would update' if dry_run else 'updated'} {len(done)} rows")
        for code, label in TrackerRow.STATUSES:
            n = sum(1 for _, s in done if s == code)
            if n:
                self.stdout.write(f"    {label}: {n}")
        for r in missing:
            self.stdout.write(self.style.WARNING(
                f"  no Tracker row for {r[col['platform']]} · {r[col['apir code']]} · {r[col['group']]}"))
        if unknown:
            self.stdout.write(self.style.WARNING(f"  unknown statuses (set to Not yet start): {sorted(set(unknown))}"))
        matched = {id(t) for t, _ in done}
        for t in rows:
            if id(t) not in matched:
                self.stdout.write(f"  not on the Dashboard: {t['platform'].name} · {t['fund'].code} · {t['group'] or '–'}")
