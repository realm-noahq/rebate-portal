from django.urls import path
from django.views.generic import RedirectView

from . import views, views_rate_card, views_reports

app_name = "master"

urlpatterns = [
    path("", views.overview, name="overview"),
    path("quarter/pick/", views.set_quarter, name="set_quarter"),
    path("lines/", views.lines, name="lines"),
    path("lines/add/", views.add_lines, name="add_lines"),
    path("rates/", views.rates, name="rates"),
    path("rates/card/<int:pk>/", views_rate_card.rate_card_item, name="rate_card_item"),
    path("rates/rate-card.xlsx", views.rate_card_download, name="rate_card_download"),
    path("rates/current-rate/", views.current_rate, name="current_rate"),
    path("rates/change-impact/", views.rate_change_impact, name="rate_change_impact"),
    path("rates/adhoc-lines/", views.adhoc_lines, name="adhoc_lines"),
    path("reports/", views_reports.reports, name="reports"),
    path("reports/report.xlsx", views_reports.reports_download, name="reports_download"),
    path("checks/", views.checks, name="checks"),
    path("tracker/", views.quarter, name="quarter"),
    path("tracker/row/", views.quarter_row, name="quarter_row"),
    path("tracker/import/", views.import_dashboard, name="import_dashboard"),
    path("tracker/template/", views.import_template, name="import_template"),
    path("quarter/", RedirectView.as_view(pattern_name="master:quarter", query_string=True)),   # old address
]
