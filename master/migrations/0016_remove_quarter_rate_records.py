"""Remove the quarter rate records (and the vw_quarter_rates view on them).

Not needed: rates are effective-dated and every change is kept in the change history, so the rate for any line on
any date can always be worked out again. The SQL Server live-rate function and vw_line_rates_today stay.
"""
from importlib import import_module

from django.db import migrations

views = import_module("master.migrations.0013_reporting_views")


class Migration(migrations.Migration):

    dependencies = [
        ('master', '0015_dealer_group_details_to_note'),
    ]

    operations = [
        migrations.RunSQL("DROP VIEW vw_quarter_rates", views.QUARTER_VIEW),
        migrations.DeleteModel(
            name='QuarterRate',
        ),
        migrations.DeleteModel(
            name='QuarterSnapshot',
        ),
    ]
