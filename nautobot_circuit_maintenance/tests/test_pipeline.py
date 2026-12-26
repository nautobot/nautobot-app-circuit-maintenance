"""Test the rules that the notification pipeline follows, whatever the content of the notifications."""

import itertools
from datetime import datetime, timezone
from unittest.mock import patch

from django.db import transaction
from nautobot.apps.testing import TestCase
from nautobot.circuits.models import Circuit

from nautobot_circuit_maintenance.handle_notifications.handler import HandleCircuitMaintenanceNotifications
from nautobot_circuit_maintenance.handle_notifications.sources import Source
from nautobot_circuit_maintenance.models import (
    CircuitImpact,
    CircuitMaintenance,
    Note,
    NotificationSource,
    ParsedNotification,
    RawNotification,
)

from .test_handler import generate_email_notification, get_base_notification_data
from .utils import get_mocked_logger

MODELS = (CircuitMaintenance, CircuitImpact, Note, RawNotification, ParsedNotification)


class TestPipelineRules(TestCase):
    """Run the Job with the same notifications in different ways."""

    fixtures = ["handle_notifications_job.yaml"]

    def setUp(self):
        notification_source = NotificationSource.objects.create(name="pipeline source")
        self.source = Source(name=notification_source.name, url="http://example.com")
        self.cids = list(Circuit.objects.filter(provider__name="ntt").order_by("cid").values_list("cid", flat=True))

    def _get_notification(self, hour, status, impacts):
        """Return a notification sent at that hour, when the provider only sets the day in the content."""
        notification_data = get_base_notification_data()
        notification_data["status"] = status
        notification_data["stamp"] = datetime(2021, 2, 4, tzinfo=timezone.utc)
        notification_data["email_date"] = datetime(2021, 2, 4, hour, tzinfo=timezone.utc)
        notification_data["start"] = f"202108{hour:02}T050000Z"
        notification_data["end"] = f"202108{hour:02}T070000Z"
        impacts = {**impacts, "unknown-cid": "OUTAGE"}
        notification_data["circuitimpacts"] = [{"cid": cid, "impact": impact} for cid, impact in impacts.items()]
        return generate_email_notification(notification_data, self.source)

    def _get_notifications(self):
        first, second = self.cids[:2]
        return [
            self._get_notification(9, "CONFIRMED", {first: "OUTAGE"}),
            self._get_notification(12, "RE-SCHEDULED", {first: "DEGRADED", second: "DEGRADED"}),
            self._get_notification(15, "COMPLETED", {second: "NO-IMPACT"}),
        ]

    @staticmethod
    def _run_job(notifications, **kwargs):
        job = HandleCircuitMaintenanceNotifications()
        job.logger = get_mocked_logger()
        with patch(
            "nautobot_circuit_maintenance.handle_notifications.handler.get_notifications", return_value=notifications
        ):
            job.run(**kwargs)
        return job

    @staticmethod
    def _get_counts():
        return {model.__name__: model.objects.count() for model in MODELS}

    def assert_newest_notification_applied(self):
        """Check that every value comes from the last notification of `_get_notifications`."""
        maintenance = CircuitMaintenance.objects.get()
        self.assertEqual(maintenance.status, "COMPLETED")
        self.assertIn("COMPLETED", maintenance.description)
        self.assertEqual(maintenance.start_time, datetime(2021, 8, 15, 5, tzinfo=timezone.utc))
        self.assertEqual(maintenance.end_time, datetime(2021, 8, 15, 7, tzinfo=timezone.utc))
        impacts = maintenance.circuitimpact_set.values_list("circuit__cid", "impact")
        self.assertEqual(list(impacts), [(self.cids[1], "NO-IMPACT")])
        self.assertEqual(maintenance.note_set.get().title, "Nonexistent circuit ID unknown-cid")
        self.assertEqual(maintenance.parsednotification_set.count(), 3)

    def test_result_does_not_depend_on_the_order(self):
        """The newest notification wins, whatever the order in which they are processed."""
        for order in itertools.permutations(enumerate(self._get_notifications(), start=1)):
            with self.subTest(order=[number for number, _ in order]):
                savepoint = transaction.savepoint()
                try:
                    self._run_job([notification for _, notification in order])
                    self.assert_newest_notification_applied()
                finally:
                    transaction.savepoint_rollback(savepoint)

    def test_result_does_not_depend_on_the_number_of_runs(self):
        """Notifications retrieved in separate runs give the same result as in one run."""
        for notification in self._get_notifications():
            self._run_job([notification])
        self.assert_newest_notification_applied()

    def test_second_run_adds_nothing(self):
        """Notifications that were already processed are ignored."""
        self._run_job(self._get_notifications())
        counts = self._get_counts()
        self._run_job(self._get_notifications())
        self.assertEqual(self._get_counts(), counts)
        self.assert_newest_notification_applied()

    def test_dry_run_saves_nothing(self):
        """A dry run processes the notifications without any change in the database."""
        counts = self._get_counts()
        job = self._run_job(self._get_notifications(), dryrun=True)
        self.assertEqual(self._get_counts(), counts)
        messages = [call.args[0] for call in job.logger.info.call_args_list]
        self.assertEqual(messages.count("DRYRUN mode, nothing has been committed."), 3)
        job.logger.error.assert_not_called()

    def test_wrong_notification_does_not_stop_the_rest(self):
        """A notification that can't be parsed leaves nothing in the database, and the rest are processed."""
        first, _, last = self._get_notifications()
        wrong = self._get_notification(10, "NOT-A-STATUS", {self.cids[0]: "OUTAGE"})
        job = self._run_job([first, wrong, last])

        self.assertEqual(
            [call.args[0] for call in job.logger.error.call_args_list],
            ["Parsing failed for notification", "Unexpected exception when parsing notifications"],
        )
        self.assertEqual(RawNotification.objects.count(), 2)
        self.assertEqual(CircuitMaintenance.objects.get().status, "COMPLETED")
