from django.urls import path

from . import views

app_name = "master"

urlpatterns = [
    path("", views.overview, name="overview"),
    path("lines/", views.lines, name="lines"),
    path("rates/", views.rates, name="rates"),
    path("rates/current-rate/", views.current_rate, name="current_rate"),
    path("rates/adhoc-lines/", views.adhoc_lines, name="adhoc_lines"),
    path("checks/", views.checks, name="checks"),
    path("quarter/", views.quarter, name="quarter"),
    path("quarter/row/", views.quarter_row, name="quarter_row"),
]
