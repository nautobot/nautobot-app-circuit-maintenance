"""Tests for Handle Notifications methods."""

import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from email.utils import format_datetime
from unittest.mock import ANY, Mock, patch

from circuit_maintenance_parser import NotificationData, init_provider
from circuit_maintenance_parser.errors import ProviderError
from django.test import TestCase
from jinja2 import Template
from nautobot.circuits.models import Circuit, Provider

from nautobot_circuit_maintenance.handle_notifications.handler import (
    PLUGIN_SETTINGS,
    HandleCircuitMaintenanceNotifications,
    create_circuit_maintenance,
    get_maintenances_from_notification,
    get_since_reference,
    process_raw_notification,
    update_circuit_maintenance,
)
from nautobot_circuit_maintenance.handle_notifications.sources import MaintenanceNotification, Source
from nautobot_circuit_maintenance.models import (
    MAX_MAINTENANCE_NAME_LENGTH,
    MAX_NOTIFICATION_SENDER_LENGTH,
    MAX_NOTIFICATION_SUBJECT_LENGTH,
    CircuitImpact,
    CircuitMaintenance,
    Note,
    NotificationSource,
    ParsedNotification,
    RawNotification,
)

from .utils import get_mocked_logger


def generate_email_notification(notification_data: dict, source: Source):
    """Generate email notification text for a provider.

    The email is sent at `notification_data["email_date"]`, or at `notification_data["stamp"]` (the time set by the
    provider in the content) if not defined.
    """
    email_date = format_datetime(notification_data.get("email_date", notification_data["stamp"]))
    raw_notification_template = """
BEGIN:VCALENDAR
PRODID:Data::ICal 0.16
VERSION:2.0
BEGIN:VEVENT
DESCRIPTION:{{ obj.provider }} URGENT Maintenance Notification: {{ obj.status }} [{{ obj.name }}] Please refer to the email notification for more details regarding maintenance or outage reason and impact.
DTEND:{{ obj.end | default("20210808T071300Z") }}
DTSTAMP:{{ obj.stamp.strftime("%Y%m%dT%H%M%SZ") }}
DTSTART:{{ obj.start | default("20210808T050000Z") }}
SEQUENCE:1
SUMMARY:{{ obj.provider }} URGENT Maintenance Notification: {{ obj.status }} [{{ obj.name }}]
UID:{{ obj.name }}
X-MAINTNOTE-ACCOUNT:{{ obj.account }}
X-MAINTNOTE-IMPACT:OUTAGE
X-MAINTNOTE-MAINTENANCE-ID:{{ obj.name }}
{% for circuitimpact in obj.circuitimpacts -%}
X-MAINTNOTE-OBJECT-ID;X-MAINTNOTE-OBJECT-IMPACT={{ circuitimpact.impact }}:{{ circuitimpact.cid }}
{% endfor -%}
X-MAINTNOTE-PROVIDER:{{ obj.provider }}
X-MAINTNOTE-STATUS:{{ obj.status }}
END:VEVENT
END:VCALENDAR
"""

    template = Template(raw_notification_template)
    email_message = EmailMessage()
    email_message["From"] = "Sender <sender@example.com>"
    email_message["Date"] = email_date
    email_message["Subject"] = "Test subject " + "1234567890" * 20
    email_message["Content-Type"] = "text/calendar"
    email_message.set_payload(template.render(obj=notification_data).encode("utf-8"))

    return MaintenanceNotification(
        msg_id=b"12345",
        subject="Test subject " + "1234567890" * 20,
        sender="sender@example.com",
        source=source,
        raw_payload=email_message.as_bytes(),
        provider_type=notification_data["provider"],
        date=email_date,
    )


def get_base_notification_data(provider_type="ntt") -> dict:
    """Provides a dictionary of notification data to build notifications."""
    provider = Provider.objects.get(name=provider_type)

    notification_data = {
        "provider": provider.name,
        "account": f"ACC-{provider.name.upper()}",
        "name": f"MNT-{provider.name.upper()}",
        "status": "CONFIRMED",
        "circuitimpacts": [],
        "stamp": datetime(2021, 2, 1, 9, 33, 34, tzinfo=timezone.utc),
    }

    sample_circuits = Circuit.objects.filter(provider=provider)
    for circuit in sample_circuits:
        # Intentionally convert the CID reference to lower-case,
        # because all of our circuit lookups *should* be case-insensitive
        notification_data["circuitimpacts"].append({"cid": circuit.cid.lower(), "impact": "NO-IMPACT"})

    return notification_data


class TestHandleNotificationsJob(TestCase):  # pylint: disable=too-many-public-methods
    """Test case for all the related methods in Handle Notifications."""

    fixtures = ["handle_notifications_job.yaml"]

    def setUp(self):
        self.notification_source = NotificationSource.objects.create(name="whatever 1")
        self.source = Source(name=self.notification_source.name, url="http://example.com")
        self.job = HandleCircuitMaintenanceNotifications()
        self.job.logger = get_mocked_logger()
        setattr(self.job, "debug", True)

    def test_run_simple(self):
        """Test the simple execution to create a Circuit Maintenance."""
        notification_data = get_base_notification_data()
        test_notification = generate_email_notification(notification_data, self.source)

        with (
            patch(
                "nautobot_circuit_maintenance.handle_notifications.handler.get_notifications"
            ) as mock_get_notifications,
            patch("nautobot_circuit_maintenance.handle_notifications.sources.Source.tag_message") as mock_tag_message,
        ):
            mock_get_notifications.return_value = [test_notification]
            processed_notifications = self.job.run()

            mock_get_notifications.assert_called_once()
            self.assertEqual(1, len(processed_notifications))
            self.assertEqual(1, len(RawNotification.objects.all()))
            self.assertEqual(1, len(ParsedNotification.objects.all()))
            self.assertEqual(1, len(CircuitMaintenance.objects.all()))
            self.assertEqual(2, len(CircuitImpact.objects.all()))
            self.assertEqual(0, len(Note.objects.all()))
            mock_tag_message.assert_called_with(self.job, test_notification.msg_id, "parsed")
            self.job.logger.info.assert_called_with("1 notifications processed.")

    def test_run_nonexistent_circuit(self):
        """Test when a Notification contains a nonexistent circuit."""
        notification_data = get_base_notification_data()
        fake_cid = "nonexistent circuit"
        notification_data["circuitimpacts"].append({"cid": fake_cid, "impact": "NO-IMPACT"})
        test_notification = generate_email_notification(notification_data, self.source)

        with (
            patch(
                "nautobot_circuit_maintenance.handle_notifications.handler.get_notifications"
            ) as mock_get_notifications,
            patch("nautobot_circuit_maintenance.handle_notifications.sources.Source.tag_message") as mock_tag_message,
        ):
            mock_get_notifications.return_value = [test_notification]
            processed_notifications = self.job.run()

            mock_get_notifications.assert_called_once()
            self.assertEqual(1, len(processed_notifications))
            self.assertEqual(1, len(RawNotification.objects.all()))
            self.assertEqual(1, len(ParsedNotification.objects.all()))
            self.assertEqual(1, len(CircuitMaintenance.objects.all()))
            self.assertEqual(2, len(CircuitImpact.objects.all()))
            self.assertEqual(1, len(Note.objects.all()))
            self.assertIn(fake_cid, Note.objects.all().first().title)
            mock_tag_message.assert_any_call(self.job, test_notification.msg_id, "parsed")
            mock_tag_message.assert_any_call(self.job, test_notification.msg_id, "unknown-cids")
            self.job.logger.info.assert_called_with("1 notifications processed.")

            # Do some checking of string representation length for potential change-logging issues
            # (ObjectChange.object_repr field has a limit of 200 characters)
            for model in (
                RawNotification,
                ParsedNotification,
                CircuitMaintenance,
                CircuitImpact,
                Note,
            ):
                objectchange = model.objects.first().to_objectchange("create")
                objectchange.request_id = uuid.uuid4()
                objectchange.save()
                self.assertLessEqual(len(str(model.objects.first())), 200)

    def test_run_no_notifications(self):
        """Test when a there are no notifications."""

        with patch(
            "nautobot_circuit_maintenance.handle_notifications.handler.get_notifications"
        ) as mock_get_notifications:
            mock_get_notifications.return_value = []
            processed_notifications = self.job.run()

            mock_get_notifications.assert_called_once()
            self.assertEqual(0, len(processed_notifications))
            self.assertEqual(0, len(RawNotification.objects.all()))
            self.assertEqual(0, len(ParsedNotification.objects.all()))
            self.assertEqual(0, len(CircuitMaintenance.objects.all()))
            self.assertEqual(0, len(CircuitImpact.objects.all()))
            self.assertEqual(0, len(Note.objects.all()))
            self.job.logger.info.assert_called_with("No notifications received.")

    def test_run_logs_parser_version(self):
        """Test that the job logs the installed circuit-maintenance-parser version."""
        with (
            patch(
                "nautobot_circuit_maintenance.handle_notifications.handler.importlib.metadata.version",
                return_value="9.9.9",
            ) as mock_version,
            patch("nautobot_circuit_maintenance.handle_notifications.handler.get_notifications", return_value=[]),
        ):
            self.job.run()

        mock_version.assert_called_with("circuit-maintenance-parser")
        self.job.logger.info.assert_any_call("Using `circuit-maintenance-parser` version `%s`.", "9.9.9")

    def test_run_no_notification_source(self):
        """Test when a there are no Notification Sources."""

        NotificationSource.objects.all().delete()
        processed_notifications = self.job.run()
        self.assertEqual(0, len(processed_notifications))
        self.job.logger.warning.assert_called_with("No notification sources configured to retrieve notifications from.")

    def test_run_invalid_notification(self):
        """Test when a there is an invalid notification."""

        notification_data = get_base_notification_data()
        notification_data["status"] = "Non valid status"
        test_notification = generate_email_notification(notification_data, self.source)

        with (
            patch(
                "nautobot_circuit_maintenance.handle_notifications.handler.get_notifications"
            ) as mock_get_notifications,
            patch("nautobot_circuit_maintenance.handle_notifications.sources.Source.tag_message") as mock_tag_message,
        ):
            mock_get_notifications.return_value = [test_notification]
            self.job.run()

            mock_get_notifications.assert_called_once()
            self.assertEqual(0, len(RawNotification.objects.all()))
            self.assertEqual(0, len(ParsedNotification.objects.all()))
            self.assertEqual(0, len(CircuitMaintenance.objects.all()))
            self.assertEqual(0, len(CircuitImpact.objects.all()))
            self.assertEqual(0, len(Note.objects.all()))
            mock_tag_message.assert_called_with(self.job, test_notification.msg_id, "parsing-failed")

    def test_process_raw_notification_no_provider_in_parser(self):
        """Test process_raw_notification with non existant Provider in the parser library."""
        notification_data = get_base_notification_data()
        test_notification = generate_email_notification(notification_data, self.source)
        test_notification.provider_type = "abc"
        with patch("nautobot_circuit_maintenance.handle_notifications.sources.Source.tag_message") as mock_tag_message:
            res = process_raw_notification(self.job, test_notification)

        self.assertNotEqual(res, None)
        mock_tag_message.assert_called_with(self.job, test_notification.msg_id, "parsing-failed")
        self.job.logger.warning.assert_called_with(
            f"Notification Parser not found for {test_notification.provider_type}", extra=ANY
        )

    def test_process_raw_notification_no_provider_in_plugin(self):
        """Test process_raw_notification with non existant provider in the App."""
        notification_data = get_base_notification_data()
        test_notification = generate_email_notification(notification_data, self.source)
        test_notification.provider_type = "telstra"
        with patch("nautobot_circuit_maintenance.handle_notifications.sources.Source.tag_message") as mock_tag_message:
            res = process_raw_notification(self.job, test_notification)

        self.assertEqual(res, None)
        mock_tag_message.assert_called_with(self.job, test_notification.msg_id, "unknown-provider")
        self.job.logger.warning.assert_called_with(
            "Raw notification not created because is referencing to a provider not existent.", extra=ANY
        )

    def test_process_raw_notification(self):
        """Test process_raw_notification."""
        notification_data = get_base_notification_data()
        test_notification = generate_email_notification(notification_data, self.source)
        res = process_raw_notification(self.job, test_notification)

        raw_notification = RawNotification.objects.get(pk=res)
        self.assertEqual(raw_notification.pk, res)
        self.assertEqual(raw_notification.parsed, True)
        self.assertEqual(1, len(ParsedNotification.objects.all()))
        self.job.logger.info.assert_any_call("Raw notification created.", extra=ANY)

    def test_process_raw_notification_duplicated_issue(self):
        """Test process_raw_notification duplicated."""
        self.test_process_raw_notification()
        notification_data = get_base_notification_data()
        test_notification = generate_email_notification(notification_data, self.source)

        # A duplicated RawNotification skip creation
        res = process_raw_notification(self.job, test_notification)
        self.assertEqual(res, None)
        self.assertIn("Raw notification already existed with ID", str(self.job.logger.debug.call_args))

        # After a duplicated RawNotification, a new RawNotification should be inserted
        test_notification.subject = "another_subject"
        res = process_raw_notification(self.job, test_notification)
        raw_notification = RawNotification.objects.get(pk=res)
        self.assertEqual(raw_notification.pk, res)

    def test_process_raw_notification_parser_issue(self):
        """Test process_raw_notification with parsing issues"""
        notification_data = get_base_notification_data()
        notification_data["status"] = "Non valid status"
        test_notification = generate_email_notification(notification_data, self.source)
        with patch("nautobot_circuit_maintenance.handle_notifications.sources.Source.tag_message") as mock_tag_message:
            with self.assertRaises(ProviderError):
                process_raw_notification(self.job, test_notification)

        self.assertEqual(0, len(ParsedNotification.objects.all()))
        mock_tag_message.assert_called_with(self.job, test_notification.msg_id, "parsing-failed")
        self.job.logger.info.assert_any_call("Raw notification created.", extra=ANY)
        self.job.logger.error.assert_called()

    def test_get_maintenances_from_notification(self):
        """Test get_maintenances_from_notification."""
        notification_data = get_base_notification_data()
        test_notification = generate_email_notification(notification_data, self.source)
        provider = Provider.objects.get(name=test_notification.provider_type)
        with patch("nautobot_circuit_maintenance.handle_notifications.sources.Source.tag_message") as mock_tag_message:
            parser_maintenances = get_maintenances_from_notification(self.job, test_notification, provider)

        self.assertEqual(1, len(parser_maintenances))
        mock_tag_message.assert_called_with(self.job, test_notification.msg_id, "parsed")

    def test_get_maintenances_from_notification_wrong_data(self):
        """Test get_maintenances_from_notification."""
        notification_data = get_base_notification_data()
        notification_data["status"] = "Non valid status"
        test_notification = generate_email_notification(notification_data, self.source)
        provider = Provider.objects.get(name=test_notification.provider_type)
        with patch("nautobot_circuit_maintenance.handle_notifications.sources.Source.tag_message") as mock_tag_message:
            with self.assertRaises(ProviderError):
                get_maintenances_from_notification(self.job, test_notification, provider)

        mock_tag_message.assert_called_with(self.job, test_notification.msg_id, "parsing-failed")
        self.job.logger.error.assert_called()

    def test_get_maintenances_from_notification_data_not_accepted(self):
        """An email that the parser library can't read is logged with its subject."""
        test_notification = generate_email_notification(get_base_notification_data(), self.source)
        test_notification.subject = "Unreadable email"
        provider = Provider.objects.get(name=test_notification.provider_type)
        with patch(
            "nautobot_circuit_maintenance.handle_notifications.handler.NotificationData.init_from_email_bytes",
            return_value=None,
        ):
            with self.assertRaisesMessage(ValueError, "Notification data was not accepted by the parser"):
                get_maintenances_from_notification(self.job, test_notification, provider)

        self.job.logger.error.assert_called_once_with(
            "Notification data was not accepted by the parser for `Unreadable email`", extra=ANY
        )

    def test_get_maintenances_from_notification_non_existent_provider_in_parser(self):
        """Test get_maintenances_from_notification."""
        notification_data = get_base_notification_data()
        test_notification = generate_email_notification(notification_data, self.source)
        provider = Provider.objects.get(name=test_notification.provider_type)
        provider.cf["provider_parser_circuit_maintenances"] = "unkown_provider_in_parser"
        with patch("nautobot_circuit_maintenance.handle_notifications.sources.Source.tag_message") as mock_tag_message:
            parser_maintenances = get_maintenances_from_notification(self.job, test_notification, provider)

        self.assertIsNone(parser_maintenances)
        mock_tag_message.assert_called_with(self.job, test_notification.msg_id, "parsing-failed")
        assert isinstance(self.job.logger.warning, Mock)
        self.job.logger.warning.assert_called_with(f"Notification Parser not found for {provider.name}", extra=ANY)

    def test_create_circuit_maintenance(self):
        """Test create_circuit_maintenance."""
        notification_data = get_base_notification_data()
        test_notification = generate_email_notification(notification_data, self.source)
        provider = Provider.objects.get(name=test_notification.provider_type)
        RawNotification.objects.get_or_create(
            subject=test_notification.subject[:MAX_NOTIFICATION_SUBJECT_LENGTH],
            provider=provider,
            raw=test_notification.raw_payload,
            sender=test_notification.sender,
            source=self.notification_source,
            stamp=datetime.now(timezone.utc),
        )
        parser_provider = init_provider(provider_type=test_notification.provider_type)
        data_to_process = NotificationData.init_from_email_bytes(test_notification.raw_payload)
        parsed_maintenance = parser_provider.get_maintenances(data_to_process)[0]
        create_circuit_maintenance(
            self.job,
            test_notification,
            f"{provider.name}-{parsed_maintenance.maintenance_id}",
            parsed_maintenance,
            provider,
        )
        self.assertEqual(1, len(CircuitMaintenance.objects.all()))
        self.assertEqual(2, len(CircuitImpact.objects.all()))
        self.assertEqual(0, len(Note.objects.all()))

    def test_create_circuit_maintenance_no_circuits(self):
        """Test create_circuit_maintenance without existent circuits."""
        notification_data = get_base_notification_data()
        notification_data["circuitimpacts"] = [{"cid": "nonexistent", "impact": "NO-IMPACT"}]
        test_notification = generate_email_notification(notification_data, self.source)
        provider = Provider.objects.get(name=test_notification.provider_type)
        RawNotification.objects.get_or_create(
            subject=test_notification.subject[:MAX_NOTIFICATION_SUBJECT_LENGTH],
            provider=provider,
            raw=test_notification.raw_payload,
            sender=test_notification.sender,
            source=self.notification_source,
            stamp=datetime.now(timezone.utc),
        )
        parser_provider = init_provider(provider_type=test_notification.provider_type)
        data_to_process = NotificationData.init_from_email_bytes(test_notification.raw_payload)
        parsed_maintenance = parser_provider.get_maintenances(data_to_process)[0]
        with patch("nautobot_circuit_maintenance.handle_notifications.sources.Source.tag_message") as mock_tag_message:
            create_circuit_maintenance(
                self.job,
                test_notification,
                f"{provider.name}-{parsed_maintenance.maintenance_id}",
                parsed_maintenance,
                provider,
            )

        self.assertEqual(1, len(CircuitMaintenance.objects.all()))
        self.assertEqual(0, len(CircuitImpact.objects.all()))
        self.assertEqual(1, len(Note.objects.all()))
        mock_tag_message.assert_called_with(self.job, test_notification.msg_id, "unknown-cids")

    def test_create_circuit_maintenance_unknown_status(self):
        """Test create_circuit_maintenance with an unknown status."""
        notification_data = get_base_notification_data()
        test_notification = generate_email_notification(notification_data, self.source)
        provider = Provider.objects.get(name=test_notification.provider_type)
        RawNotification.objects.get_or_create(
            subject=test_notification.subject[:MAX_NOTIFICATION_SUBJECT_LENGTH],
            provider=provider,
            raw=test_notification.raw_payload,
            sender=test_notification.sender,
            source=self.notification_source,
            stamp=datetime.now(timezone.utc),
        )
        parser_provider = init_provider(provider_type=test_notification.provider_type)
        data_to_process = NotificationData.init_from_email_bytes(test_notification.raw_payload)
        parsed_maintenance = parser_provider.get_maintenances(data_to_process)[0]
        parsed_maintenance.status = "No idea!"
        create_circuit_maintenance(
            self.job,
            test_notification,
            f"{provider.name}-{parsed_maintenance.maintenance_id}",
            parsed_maintenance,
            provider,
        )

        self.assertEqual(1, len(CircuitMaintenance.objects.all()))
        self.assertEqual(2, len(CircuitImpact.objects.all()))
        self.assertEqual(0, len(Note.objects.all()))

        self.assertEqual("UNKNOWN", CircuitMaintenance.objects.first().status)

    def test_update_circuit_maintenance(self):
        """Test update_circuit_maintenance."""
        notification_data = get_base_notification_data()
        test_notification = generate_email_notification(notification_data, self.source)
        provider = Provider.objects.get(name=test_notification.provider_type)
        with patch(
            "nautobot_circuit_maintenance.handle_notifications.handler.get_notifications"
        ) as mock_get_notifications:
            mock_get_notifications.return_value = [test_notification]
            self.job.run()

        # Adding changes
        notification_data["status"] = "COMPLETED"
        circuit_to_update = notification_data["circuitimpacts"].pop()
        notification_data["circuitimpacts"].pop()
        notification_data["circuitimpacts"].append({"cid": "nonexistent", "impact": "NO-IMPACT"})
        circuit_to_update["impact"] = "OUTAGE"
        notification_data["circuitimpacts"].append(circuit_to_update)
        test_notification = generate_email_notification(notification_data, self.source)
        parser_provider = init_provider(provider_type=test_notification.provider_type)
        data_to_process = NotificationData.init_from_email_bytes(test_notification.raw_payload)
        parsed_maintenance = parser_provider.get_maintenances(data_to_process)[0]
        maintenance_id = f"{provider.name}-{parsed_maintenance.maintenance_id}"
        circuit_maintenance_entry = CircuitMaintenance.objects.get(name=maintenance_id)
        update_circuit_maintenance(self.job, test_notification, circuit_maintenance_entry, parsed_maintenance, provider)
        self.assertEqual(1, len(CircuitMaintenance.objects.all()))
        self.assertEqual(1, len(CircuitImpact.objects.all()))
        self.assertEqual(1, len(Note.objects.all()))
        circuit_maintenance_entry = CircuitMaintenance.objects.get(name=maintenance_id)
        self.assertEqual(notification_data["status"], circuit_maintenance_entry.status)
        circuit_impact_entry = CircuitImpact.objects.get(circuit__cid__iexact=circuit_to_update["cid"])
        self.assertEqual(circuit_to_update["impact"], circuit_impact_entry.impact)

    def test_update_circuit_maintenance_unordered_notifications(self):
        """Test update_circuit_maintenance with unordered notifications."""
        notification_data = get_base_notification_data()
        test_notification_older = generate_email_notification(notification_data, self.source)

        notification_data["status"] = "COMPLETED"
        notification_data["stamp"] = datetime(2021, 2, 2, 9, 33, 34, tzinfo=timezone.utc)
        test_notification_newer = generate_email_notification(notification_data, self.source)

        provider = Provider.objects.get(name=test_notification_older.provider_type)
        with (
            patch(
                "nautobot_circuit_maintenance.handle_notifications.handler.get_notifications"
            ) as mock_get_notifications,
            patch("nautobot_circuit_maintenance.handle_notifications.sources.Source.tag_message") as mock_tag_message,
        ):
            # We simulate that the newer notifications are retrieved first, so processed first
            mock_get_notifications.return_value = [test_notification_newer, test_notification_older]
            self.job.run()

        # Verify that both notifications where related to same CircuitMaintenance
        self.assertEqual(1, len(CircuitMaintenance.objects.all()))

        mock_tag_message.assert_called_with(self.job, test_notification_older.msg_id, "out-of-sequence")

        maintenance_id = f"{provider.name}-{notification_data['name']}"
        circuit_maintenance_entry = CircuitMaintenance.objects.get(name=maintenance_id)
        # Verify that the final status of the CircuitMaintenance depends on the newest notification
        self.assertEqual(circuit_maintenance_entry.status, "COMPLETED")
        # Verify that both parsed notifications are linked to the CircuitMaintenance for future reference
        self.assertEqual(len(circuit_maintenance_entry.parsednotification_set.all()), 2)

    def test_update_circuit_maintenance_late_notification_between_others(self):
        """A late notification is compared with the newest one already processed, not with the oldest."""
        notifications = []
        for day, status in ((1, "CONFIRMED"), (3, "COMPLETED"), (2, "IN-PROCESS")):
            notification_data = get_base_notification_data()
            notification_data["status"] = status
            notification_data["stamp"] = datetime(2021, 2, day, 9, 33, 34, tzinfo=timezone.utc)
            notifications.append(generate_email_notification(notification_data, self.source))

        with patch(
            "nautobot_circuit_maintenance.handle_notifications.handler.get_notifications", return_value=notifications
        ):
            self.job.run()

        circuit_maintenance_entry = CircuitMaintenance.objects.get()
        self.assertEqual(circuit_maintenance_entry.status, "COMPLETED")
        self.assertEqual(circuit_maintenance_entry.parsednotification_set.count(), 3)

    def test_update_circuit_maintenance_provider_stamp_with_day_precision(self):
        """Several updates on the same day are all applied when the provider only sets the day in the content."""
        notifications = []
        for hour, status in ((9, "CONFIRMED"), (12, "RE-SCHEDULED"), (15, "CANCELLED")):
            notification_data = get_base_notification_data()
            notification_data["status"] = status
            notification_data["stamp"] = datetime(2021, 2, 4, tzinfo=timezone.utc)
            notification_data["email_date"] = datetime(2021, 2, 4, hour, tzinfo=timezone.utc)
            notifications.append(generate_email_notification(notification_data, self.source))

        with patch(
            "nautobot_circuit_maintenance.handle_notifications.handler.get_notifications", return_value=notifications
        ):
            self.job.run()

        self.assertEqual(CircuitMaintenance.objects.get().status, "CANCELLED")

    def test_update_circuit_maintenance_status_no_change(self):
        """Test update_circuit_maintenance with a "NO-CHANGE" status value."""
        notification_data = get_base_notification_data()
        test_notification = generate_email_notification(notification_data, self.source)
        provider = Provider.objects.get(name=test_notification.provider_type)
        with patch(
            "nautobot_circuit_maintenance.handle_notifications.handler.get_notifications"
        ) as mock_get_notifications:
            mock_get_notifications.return_value = [test_notification]
            self.job.run()

        # Adding changes
        parser_provider = init_provider(provider_type=test_notification.provider_type)
        data_to_process = NotificationData.init_from_email_bytes(test_notification.raw_payload)
        parsed_maintenance = parser_provider.get_maintenances(data_to_process)[0]
        parsed_maintenance.status = "NO-CHANGE"
        maintenance_id = f"{provider.name}-{parsed_maintenance.maintenance_id}"
        circuit_maintenance_entry = CircuitMaintenance.objects.get(name=maintenance_id)

        update_circuit_maintenance(self.job, test_notification, circuit_maintenance_entry, parsed_maintenance, provider)

        circuit_maintenance_entry = CircuitMaintenance.objects.get(name=maintenance_id)
        # Status should not be changed:
        self.assertEqual("CONFIRMED", circuit_maintenance_entry.status)

    def test_create_or_update_circuit_maintenance_truncated_fields(self):
        """Test create_or_update_circuit_maintenance with long fields that must be truncated to fit the DB."""
        notification_data = get_base_notification_data()
        notification_data["name"] = f"MNT-{'1234567890' * 20}"
        test_notification = generate_email_notification(notification_data, self.source)
        test_notification.subject = "abcdefghijiklmnopqrstuvwxyz " * 10
        test_notification.sender = f"{'abcdefghij' * 20}@example.com"

        notification_data["status"] = "COMPLETED"
        notification_data["stamp"] = datetime(2021, 2, 2, 9, 33, 34, tzinfo=timezone.utc)
        test_notification_newer = generate_email_notification(notification_data, self.source)
        test_notification_newer.subject = "abcdefghijiklmnopqrstuvwxyz " * 10
        test_notification_newer.sender = f"{'abcdefghij' * 20}@example.com"
        provider = Provider.objects.get(name=test_notification.provider_type)
        with patch("nautobot_circuit_maintenance.handle_notifications.handler.get_notifications") as mock_get_notif:
            mock_get_notif.return_value = [test_notification, test_notification_newer]
            self.job.run()

        # Make sure raw notification sender and subject were correctly truncated
        self.assertEqual(2, len(RawNotification.objects.all()))
        for raw_notification in RawNotification.objects.filter(provider=provider):
            self.assertEqual(MAX_NOTIFICATION_SENDER_LENGTH, len(raw_notification.sender))
            self.assertEqual(test_notification.sender[:MAX_NOTIFICATION_SENDER_LENGTH], raw_notification.sender)
            self.assertEqual(MAX_NOTIFICATION_SUBJECT_LENGTH, len(raw_notification.subject))
            self.assertEqual(test_notification.subject[:MAX_NOTIFICATION_SENDER_LENGTH], raw_notification.subject)

        # Make sure maintenance name was correctly truncated on both create and update
        maintenance_id = f"{provider.name}-{notification_data['name']}"[:MAX_MAINTENANCE_NAME_LENGTH]
        self.assertEqual(MAX_MAINTENANCE_NAME_LENGTH, len(maintenance_id))
        self.assertEqual(1, len(CircuitMaintenance.objects.all()))
        circuit_maintenance_entry = CircuitMaintenance.objects.get(name=maintenance_id)
        self.assertEqual("COMPLETED", circuit_maintenance_entry.status)
        # Verify that both parsed notifications are linked to the CircuitMaintenance for future reference
        self.assertEqual(len(circuit_maintenance_entry.parsednotification_set.all()), 2)

    def test_get_since_with_previous_raw_notification(self):
        """Test get_since_reference with a previous raw_notification."""
        notification_data = get_base_notification_data()
        test_notification = generate_email_notification(notification_data, self.source)
        raw_id = process_raw_notification(self.job, test_notification)
        since_reference = get_since_reference(self.job)
        self.assertEqual(since_reference, int(RawNotification.objects.get(id=raw_id).last_updated.timestamp()))

    def test_get_since_first_run_uses_configured_default(self):
        """Without prior notifications or overrides, the initial-days-since default is used."""
        expected = int(
            (
                datetime.now(timezone.utc) - timedelta(days=PLUGIN_SETTINGS["raw_notification_initial_days_since"])
            ).timestamp()
        )
        since_reference = get_since_reference(self.job)
        # Allow a small delta for the seconds elapsed during the test run.
        self.assertAlmostEqual(since_reference, expected, delta=30)

    def test_get_since_days_to_look_back_override(self):
        """`days_to_look_back` overrides the watermark with `now - N days`, ignoring prior notifications."""
        process_raw_notification(self.job, generate_email_notification(get_base_notification_data(), self.source))
        expected = int((datetime.now(timezone.utc) - timedelta(days=45)).timestamp())
        since_reference = get_since_reference(self.job, days_to_look_back=45)
        self.assertAlmostEqual(since_reference, expected, delta=30)

    def test_get_since_fetch_since_override(self):
        """`fetch_since` overrides the watermark with the supplied datetime."""
        process_raw_notification(self.job, generate_email_notification(get_base_notification_data(), self.source))
        fetch_since = datetime(2021, 1, 1, tzinfo=timezone.utc)
        since_reference = get_since_reference(self.job, fetch_since=fetch_since)
        self.assertEqual(since_reference, int(fetch_since.timestamp()))

    def test_get_since_both_overrides_use_earliest(self):
        """When both overrides are set, the earliest (furthest-back) start time wins."""
        fetch_since = datetime(2021, 1, 1, tzinfo=timezone.utc)  # far in the past
        # days_to_look_back=1 is much more recent than 2021, so fetch_since should win.
        since_reference = get_since_reference(self.job, days_to_look_back=1, fetch_since=fetch_since)
        self.assertEqual(since_reference, int(fetch_since.timestamp()))

    def test_run_invalid_fetch_since_raises(self):
        """An unparseable `fetch_since` value fails the job loudly instead of silently doing nothing."""
        with self.assertRaises(ValueError):
            self.job.run(fetch_since="not-a-date")

    def test_update_circuit_maintenance_with_duplicated_notes(self):
        """Test update_circuit_maintenance with duplicated notes."""
        notification_data = get_base_notification_data()
        # Updating the circuit impact to reference to an unexistent cid
        for circuitimpact in notification_data["circuitimpacts"]:
            circuitimpact["cid"] = ""

        with patch(
            "nautobot_circuit_maintenance.handle_notifications.handler.get_notifications"
        ) as mock_get_notifications:
            test_notification = generate_email_notification(notification_data, self.source)
            mock_get_notifications.return_value = [test_notification]
            self.job.run()
            # Running it again with another notification but for same maintenance wit the same unexistent circuit
            test_notification = generate_email_notification(notification_data, self.source)
            test_notification.subject = "another subject"
            mock_get_notifications.return_value = [test_notification]
            self.job.run()

        self.assertEqual(1, len(CircuitMaintenance.objects.all()))
        self.assertEqual(0, len(CircuitImpact.objects.all()))
        self.assertEqual(1, len(Note.objects.all()))

    def test_create_circuit_maintenance_duplicated_circuit_id(self):
        """Test create_circuit_maintenance."""
        notification_data = get_base_notification_data()
        test_notification = generate_email_notification(notification_data, self.source)
        provider = Provider.objects.get(name=test_notification.provider_type)
        RawNotification.objects.get_or_create(
            subject=test_notification.subject[:MAX_NOTIFICATION_SUBJECT_LENGTH],
            provider=provider,
            raw=test_notification.raw_payload,
            sender=test_notification.sender,
            source=self.notification_source,
            stamp=datetime.now(timezone.utc),
        )
        parser_provider = init_provider(provider_type=test_notification.provider_type)
        data_to_process = NotificationData.init_from_email_bytes(test_notification.raw_payload)
        parsed_maintenance = parser_provider.get_maintenances(data_to_process)[0]
        # Duplicating the circuit ID
        parsed_maintenance.circuits[1].circuit_id = parsed_maintenance.circuits[0].circuit_id
        create_circuit_maintenance(
            self.job,
            test_notification,
            f"{provider.name}-{parsed_maintenance.maintenance_id}",
            parsed_maintenance,
            provider,
        )
        self.assertEqual(1, len(CircuitMaintenance.objects.all()))
        self.assertEqual(1, len(CircuitImpact.objects.all()))
        self.assertEqual(0, len(Note.objects.all()))
