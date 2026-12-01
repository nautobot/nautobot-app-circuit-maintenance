"""Django API urlpatterns declaration for nautobot_circuit_maintenance app."""

from nautobot.apps.api import OrderedDefaultRouter

from nautobot_circuit_maintenance.api import views

router = OrderedDefaultRouter()
# add the name of your api endpoint, usually hyphenated model name in plural, e.g. "my-model-classes"
router.register("circuit-maintenances", views.MaintenanceTaskView)
router.register("circuit-impacts", views.MaintenanceCircuitImpactTaskView)
router.register("notification-sources", views.NotificationSourceTaskView)
router.register("parsed-notifications", views.ParsedNotificationTaskView)
router.register("raw-notifications", views.RawNotificationTaskView)

app_name = "nautobot_circuit_maintenance-api"
urlpatterns = router.urls
