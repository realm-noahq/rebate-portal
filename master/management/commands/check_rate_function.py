"""Check that SQL Server's dbo.line_rates gives the same rates as the app, for every line on many dates.

    manage.py check_rate_function                 # every quarter start from 2024 to next year, plus today
    manage.py check_rate_function 2026-10-01 ...  # just these dates

Run it after moving to SQL Server and after any change to master/rates.py or the function (migration 0013).
"""
from datetime import date, datetime

from django.core.management.base import BaseCommand, CommandError
from django.db import connection

from master.models import RebateLine
from master.rates import RateBook, quarter_bounds

FIELDS = ("status", "card_rate", "override_rate", "applied_rate", "source")


class Command(BaseCommand):
    help = "Compare SQL Server's dbo.line_rates with the app's rate engine."

    def add_arguments(self, parser):
        parser.add_argument("dates", nargs="*", help="YYYY-MM-DD (default: every quarter start, plus today)")

    def handle(self, *args, dates, **opts):
        if connection.vendor != "microsoft":
            raise CommandError("dbo.line_rates only exists on SQL Server (set REBATEHUB_DB_ENGINE=mssql).")
        if dates:
            days = [datetime.strptime(d, "%Y-%m-%d").date() for d in dates]
        else:
            days = [quarter_bounds(y, q)[0] for y in range(2024, date.today().year + 2) for q in (1, 2, 3, 4)]
            days.append(date.today())
        book = RateBook()
        lines = list(RebateLine.objects.all())
        bad = 0
        for d in days:
            with connection.cursor() as cur:
                cur.execute("SELECT line_id, status, card_rate, override_rate, applied_rate, source "
                            "FROM dbo.line_rates(%s)", [d])
                sql = {r[0]: dict(zip(FIELDS, r[1:])) for r in cur.fetchall()}
            for line in lines:
                app = book.evaluate(line, d)
                want = {"status": app.status, "card_rate": app.card_rate, "override_rate": app.override_rate,
                        "applied_rate": app.applied_rate, "source": app.source}
                got = sql.get(line.id)
                if got != want:
                    bad += 1
                    if bad <= 20:
                        self.stdout.write(f"{d} {line.row_id}: app {want} / SQL Server {got}")
        checked = len(days) * len(lines)
        if bad:
            raise CommandError(f"{bad} of {checked} line-dates differ.")
        self.stdout.write(self.style.SUCCESS(f"OK: {checked} line-dates checked over {len(days)} dates, all the same."))
