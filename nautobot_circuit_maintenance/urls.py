"""URLS for Circuit Maintenance."""

from django.templatetags.static import static
from django.urls import path
from django.views.generic import RedirectView
from nautobot.apps.urls import NautobotUIViewSetRouter

from . import views

app_name = "nautobot_circuit_maintenance"

router = NautobotUIViewSetRouter()
router.register("circuit-impacts", views.CircuitImpactUIViewSet)
router.register("circuit-maintenances", views.CircuitMaintenanceUIViewSet)
router.register("raw-notifications", views.RawNotificationUIViewSet)
router.register("notification-sources", views.NotificationSourceUIViewSet)

urlpatterns = [
    # Overview
    path(
        "circuit-maintenances/overview/", views.CircuitMaintenanceOverview.as_view(), name="circuitmaintenance_overview"
    ),
    # Parsed Notification
    path(
        "parsed-notifications/<uuid:pk>/",
        views.ParsedNotificationView.as_view(),
        name="parsednotification",
    ),
    # Notification Source
    path("notification-sources/google_authorize/<str:name>/", views.google_authorize, name="google_authorize"),
    path("notification-sources/google_oauth2callback/", views.google_oauth2callback, name="google_oauth2callback"),
    path("docs/", RedirectView.as_view(url=static("nautobot_circuit_maintenance/docs/index.html")), name="docs"),
]

urlpatterns += router.urls
