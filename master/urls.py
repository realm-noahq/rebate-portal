from django.urls import path

from . import views

app_name = "master"

urlpatterns = [
    path("", views.overview, name="overview"),
    path("lines/", views.lines, name="lines"),
    path("rates/", views.rates, name="rates"),
    path("checks/", views.checks, name="checks"),
    path("quarter/", views.quarter, name="quarter"),
]
