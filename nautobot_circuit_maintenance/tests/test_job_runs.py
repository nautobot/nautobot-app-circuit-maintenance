"""Run the Jobs as a Nautobot worker does, with the real logger and the Job inputs."""

import imaplib
from datetime import datetime, timedelta, timezone
from unittest.mock import create_autospec, patch

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from nautobot.apps.testing import TestCase, create_job_result_and_run_job
from nautobot.circuits.models import Circuit, CircuitTermination, CircuitType, Provider
from nautobot.dcim.models import Location, LocationType
from nautobot.extras.choices import JobResultStatusChoices, LogLevelChoices
from nautobot.extras.models import JobLogEntry, Status

from nautobot_circuit_maintenance.handle_notifications.sources import Source
from nautobot_circuit_maintenance.jobs.location_search import PLUGIN_SETTINGS
from nautobot_circuit_maintenance.models import CircuitImpact, CircuitMaintenance, NotificationSource, RawNotification

from .test_handler import generate_email_notification


class JobRunTestCase(TestCase):
    """Base class with a Provider that has two circuits in the same location.

    Job logs normally use a separate connection, which only works with `TransactionTestCase`. That class empties the
    database, which breaks the next run with `--keepdb`, so these tests save the logs with the default connection. As a
    result, logs written inside a transaction that is rolled back, such as in a dry run, are lost.
    """

    databases = ("default", "job_logs")

    def setUp(self):
        super().setUp()
        patcher = patch("nautobot.extras.models.jobs.JOB_LOGS", None)
        patcher.start()
        self.addCleanup(patcher.stop)
        status = Status.objects.get(name="Active")
        self.provider = Provider.objects.create(name="ntt")
        self.provider.cf["emails_circuit_maintenances"] = "sender@example.com"
        self.provider.validated_save()
        circuit_type = CircuitType.objects.create(name="Transit")
        location_type = LocationType.objects.create(name="Job Run Site")
        location_type.content_types.add(ContentType.objects.get_for_model(CircuitTermination))
        self.location = Location.objects.create(name="Job Run Location", location_type=location_type, status=status)
        self.circuits = []
        for index in range(2):
            circuit = Circuit.objects.create(
                cid=f"job-run-{index}", provider=self.provider, circuit_type=circuit_type, status=status
            )
            CircuitTermination.objects.create(circuit=circuit, term_side="A", location=self.location)
            self.circuits.append(circuit)

    def assert_job_succeeded(self, job_result):
        """Check the status, and that nothing was logged as an error."""
        logs = JobLogEntry.objects.filter(job_result=job_result)
        errors = logs.filter(log_level__in=(LogLevelChoices.LOG_ERROR, LogLevelChoices.LOG_CRITICAL))
        self.assertEqual(list(errors.values_list("message", flat=True)), [])
        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_SUCCESS, job_result.traceback)

    @staticmethod
    def get_warnings(job_result):
        """Return the messages logged as warnings."""
        logs = JobLogEntry.objects.filter(job_result=job_result, log_level=LogLevelChoices.LOG_WARNING)
        return list(logs.values_list("message", flat=True))


class TestHandleNotificationsJobRun(JobRunTestCase):
    """Run "Update Circuit Maintenances" from an email in an IMAP server to the Circuit Maintenance."""

    def setUp(self):
        super().setUp()
        source = {
            "name": "job run source",
            "url": "imap://example.com",
            "account": "me@example.com",
            "secret": "supersecret",
            "attach_all_providers": True,
        }
        patcher = patch.dict(settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"], notification_sources=[source])
        patcher.start()
        self.addCleanup(patcher.stop)
        NotificationSource.objects.all().delete()
        NotificationSource.objects.create(name=source["name"]).providers.add(self.provider)

    def _run_job(self, **kwargs):
        email = generate_email_notification(
            {
                "provider": "ntt",
                "account": "ACC",
                "name": "MNT-1",
                "status": "CONFIRMED",
                "circuitimpacts": [{"cid": circuit.cid, "impact": "OUTAGE"} for circuit in self.circuits],
                "stamp": datetime(2021, 2, 1, 9, 33, 34, tzinfo=timezone.utc),
            },
            source=Source(name="job run source", url="imap://example.com"),
        ).raw_payload
        session = create_autospec(imaplib.IMAP4_SSL, instance=True, state="NONAUTH")
        session.search.return_value = ("OK", [b"1"])
        session.fetch.return_value = ("OK", [(b"1 (RFC822 {100}", email), b")"])
        with patch(
            "nautobot_circuit_maintenance.handle_notifications.sources.imaplib.IMAP4_SSL",
            autospec=True,
            return_value=session,
        ):
            return create_job_result_and_run_job(
                "nautobot_circuit_maintenance.handle_notifications.handler",
                "HandleCircuitMaintenanceNotifications",
                **kwargs,
            )

    def test_run(self):
        """The email ends up as a Circuit Maintenance that impacts both circuits."""
        job_result = self._run_job()
        self.assert_job_succeeded(job_result)
        self.assertEqual(self.get_warnings(job_result), [])

        maintenance = CircuitMaintenance.objects.get()
        self.assertEqual(maintenance.name, "ntt-MNT-1")
        self.assertEqual(maintenance.status, "CONFIRMED")
        self.assertEqual(set(maintenance.circuits), set(self.circuits))
        self.assertTrue(RawNotification.objects.get().parsed)

    def test_dry_run(self):
        """A dry run finishes without errors and saves nothing."""
        job_result = self._run_job(dryrun=True)
        self.assert_job_succeeded(job_result)
        logs = JobLogEntry.objects.filter(job_result=job_result, message="DRYRUN mode, nothing has been committed.")
        self.assertEqual(logs.count(), 1)
        self.assertFalse(RawNotification.objects.exists())
        self.assertFalse(CircuitMaintenance.objects.exists())

    def test_wrong_input(self):
        """A date that can't be parsed fails the Job with an explanation."""
        job_result = self._run_job(fetch_since="not a date")
        self.assertEqual(job_result.status, JobResultStatusChoices.STATUS_FAILURE)
        self.assertIn("Invalid 'Fetch notifications since' value 'not a date'", job_result.traceback)


class TestOverlapJobRun(JobRunTestCase):
    """Run "Find Locations With Circuit Maintenance Overlap" with two maintenances in the same location."""

    def setUp(self):
        super().setUp()
        start_time = datetime.now(timezone.utc) + timedelta(days=2)
        self.impacts = []
        for index, circuit in enumerate(self.circuits):
            maintenance = CircuitMaintenance.objects.create(
                name=f"job-run-{index}",
                start_time=start_time + timedelta(minutes=index),
                end_time=start_time + timedelta(hours=1),
            )
            self.impacts.append(CircuitImpact.objects.create(maintenance=maintenance, circuit=circuit, impact="OUTAGE"))

    def _run_job(self, exclude_no_impact):
        with patch.dict(PLUGIN_SETTINGS, {"overlap_job_exclude_no_impact": exclude_no_impact}):
            job_result = create_job_result_and_run_job(
                "nautobot_circuit_maintenance.jobs.location_search", "FindLocationsWithMaintenanceOverlap"
            )
        self.assert_job_succeeded(job_result)
        return self.get_warnings(job_result)

    def test_run(self):
        """The overlap is logged once, unless one of the sides has no impact and the setting excludes it."""
        for impacts, exclude_no_impact, expected in (
            (("OUTAGE", "OUTAGE"), False, 1),
            (("OUTAGE", "OUTAGE"), True, 1),
            (("NO-IMPACT", "OUTAGE"), False, 1),
            (("NO-IMPACT", "OUTAGE"), True, 0),
            (("OUTAGE", "NO-IMPACT"), True, 0),
            (("NO-IMPACT", "NO-IMPACT"), True, 0),
        ):
            with self.subTest(impacts=impacts, exclude_no_impact=exclude_no_impact):
                for circuit_impact, impact in zip(self.impacts, impacts):
                    circuit_impact.impact = impact
                    circuit_impact.save()
                warnings = self._run_job(exclude_no_impact)
                self.assertEqual(len(warnings), expected, warnings)
                for warning in warnings:
                    self.assertIn("overlapping maintenance for location: Job Run Location", warning)
