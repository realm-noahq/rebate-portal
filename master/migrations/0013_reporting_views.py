"""Read-only views for Excel / Power BI and other tools that connect to the database directly.

vw_quarter_rates       (every database) the latest saved rate record for each quarter, one row per line and rate.
dbo.line_rates(@as_at) (SQL Server only) every master line with the rate that applies on a date, worked out live
                       with the same rules as master/rates.py. Keep the two in step: after changing either, run
                       `manage.py check_rate_function` against SQL Server.
vw_line_rates_today    (SQL Server only) dbo.line_rates for today.

SQLite has no table functions, so the live rate function is only created on SQL Server (the app does not need it).
"""
from django.db import migrations

QUARTER_VIEW = """
CREATE VIEW vw_quarter_rates AS
SELECT s.year, s.quarter, s.taken_at AS saved_at_utc, s.taken_by AS saved_by,
       r.row_id, r.fund, r.fund_name, r.platform, r.rebate_group, r.dealer_group, r.managed_portfolio,
       r.portfolio_code, r.from_date, r.to_date, r.days, r.rate, ROUND(r.rate * 10000, 4) AS rate_bps, r.source
FROM master_quarterrate r
JOIN master_quartersnapshot s ON s.id = r.snapshot_id
WHERE s.id = (SELECT MAX(s2.id) FROM master_quartersnapshot s2 WHERE s2.year = s.year AND s2.quarter = s.quarter)
"""

LINE_RATES_FUNCTION = """
CREATE FUNCTION dbo.line_rates(@as_at date) RETURNS TABLE AS RETURN
SELECT l.id AS line_id, l.row_id, f.code AS fund, COALESCE(NULLIF(f.short_name, ''), f.name) AS fund_name,
       p.name AS platform, g.name AS rebate_group, l.dealer_group, l.managed_portfolio, l.portfolio_code,
       l.start_date, l.end_date,
       CASE WHEN l.end_date <= @as_at THEN 'Removed'
            WHEN l.start_date > @as_at THEN 'Not started'
            ELSE 'Active' END AS status,
       lk.lookup_date,
       card.rate AS card_rate,
       ov.rate AS override_rate,
       COALESCE(ov.rate, card.rate) AS applied_rate,
       COALESCE(ov.rate, card.rate) * 10000 AS applied_bps,
       CASE WHEN ov.rate IS NOT NULL THEN 'Override'
            WHEN card.rate IS NOT NULL THEN 'Rate Card'
            ELSE 'Missing' END AS source
FROM master_rebateline l
JOIN master_fund f ON f.id = l.fund_id
JOIN master_platform p ON p.id = l.platform_id
LEFT JOIN master_rebategroup g ON g.id = l.group_id
-- the rate is looked up on the end date for lines that have already ended
CROSS APPLY (SELECT CASE WHEN l.end_date < @as_at THEN l.end_date ELSE @as_at END AS lookup_date) lk
-- rate card: latest entry on/before the lookup date; the line's own platform beats 'All platforms'
OUTER APPLY (SELECT TOP 1 e.rate FROM master_ratecardentry e
             WHERE e.fund_id = l.fund_id AND e.group_id = l.group_id
               AND (e.platform_id = l.platform_id OR e.platform_id IS NULL)
               AND e.effective_from <= lk.lookup_date
             ORDER BY CASE WHEN e.platform_id IS NULL THEN 1 ELSE 0 END, e.effective_from DESC, e.id DESC) card
-- override: the latest-starting one in force on the lookup date (a blank rate ends earlier overrides)
OUTER APPLY (SELECT TOP 1 o.rate FROM master_rateoverride o
             WHERE o.line_id = l.id AND o.effective_from <= lk.lookup_date
               AND (o.end_date IS NULL OR lk.lookup_date <= o.end_date)
             ORDER BY o.effective_from DESC, o.id DESC) ov
"""

TODAY_VIEW = "CREATE VIEW vw_line_rates_today AS SELECT * FROM dbo.line_rates(CAST(GETDATE() AS date))"


def create_sql_server_objects(apps, schema_editor):
    if schema_editor.connection.vendor == "microsoft":
        schema_editor.execute(LINE_RATES_FUNCTION)
        schema_editor.execute(TODAY_VIEW)


def drop_sql_server_objects(apps, schema_editor):
    if schema_editor.connection.vendor == "microsoft":
        schema_editor.execute("DROP VIEW IF EXISTS vw_line_rates_today")
        schema_editor.execute("DROP FUNCTION IF EXISTS dbo.line_rates")


class Migration(migrations.Migration):
    dependencies = [("master", "0012_quarter_rate_records")]
    operations = [
        migrations.RunSQL(QUARTER_VIEW, "DROP VIEW vw_quarter_rates"),
        migrations.RunPython(create_sql_server_objects, drop_sql_server_objects),
    ]
