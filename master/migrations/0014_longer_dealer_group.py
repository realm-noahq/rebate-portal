"""Dealer group names up to 300 characters (some imported ones are 215; SQL Server enforces the limit, SQLite didn't).

The reporting views/function read these tables, so they are dropped first and created again afterwards
(SQLite rebuilds a table to change a column, which a view on it would block).
"""
from importlib import import_module

from django.db import migrations, models

views = import_module("master.migrations.0013_reporting_views")


def drop_sql_server_objects(apps, schema_editor):
    views.drop_sql_server_objects(apps, schema_editor)


def create_sql_server_objects(apps, schema_editor):
    views.create_sql_server_objects(apps, schema_editor)


class Migration(migrations.Migration):

    dependencies = [
        ('master', '0013_reporting_views'),
    ]

    operations = [
        migrations.RunSQL("DROP VIEW vw_quarter_rates", views.QUARTER_VIEW),
        migrations.RunPython(drop_sql_server_objects, create_sql_server_objects),
        migrations.AlterField(
            model_name='historicalrebateline',
            name='dealer_group',
            field=models.CharField(blank=True, max_length=300, verbose_name='Dealer group / investment manager'),
        ),
        migrations.AlterField(
            model_name='quarterrate',
            name='dealer_group',
            field=models.CharField(blank=True, max_length=300),
        ),
        migrations.AlterField(
            model_name='rebateline',
            name='dealer_group',
            field=models.CharField(blank=True, max_length=300, verbose_name='Dealer group / investment manager'),
        ),
        migrations.RunSQL(views.QUARTER_VIEW, "DROP VIEW vw_quarter_rates"),
        migrations.RunPython(create_sql_server_objects, drop_sql_server_objects),
    ]
