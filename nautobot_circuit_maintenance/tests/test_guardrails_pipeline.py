"""Guardrails for the notification pipeline, from a mailbox to the Circuit Maintenances.

The whole Job runs against fake mail servers, which behave like the real ones where that has mattered: the IMAP session
states, the date formats of the searches, the pages of Gmail and the types of the identifiers.
`docs/dev/guardrails.md` lists the past bugs behind each check.
"""

import base64
import copy
import email
import imaplib
import itertools
import json
import re
import tempfile
import warnings
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from circuit_maintenance_parser.output import Impact, Status
from django.conf import settings
from django.test import override_settings
from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from googleapiclient.errors import HttpError
from httplib2 import Response
from nautobot.apps.testing import TestCase
from nautobot.circuits.models import Circuit, CircuitType, Provider
from nautobot.extras.models import Status as NautobotStatus

from nautobot_circuit_maintenance import import_notification_sources, metrics_app
from nautobot_circuit_maintenance.choices import CircuitImpactChoices, CircuitMaintenanceStatusChoices
from nautobot_circuit_maintenance.enum import MessageProcessingStatus
from nautobot_circuit_maintenance.handle_notifications import handler, sources
from nautobot_circuit_maintenance.jobs import location_search
from nautobot_circuit_maintenance.models import (
    CircuitImpact,
    CircuitMaintenance,
    Note,
    NotificationSource,
    ParsedNotification,
    RawNotification,
)

from .test_handler import generate_email_notification, get_base_notification_data
from .utils import MockedLogger, create_sample_circuit, create_sample_location

SENDER = "sender@example.com"
LAST_WEEK = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(days=7)
SOURCE_CONFIGS = {
    "IMAP": {"url": "imap://localhost:993", "account": "me", "secret": "a"},
    "EWS": {"url": "ews://localhost", "account": "me", "secret": "a", "authentication_user": "me"},
    "Gmail": {"url": "https://accounts.google.com/o/oauth2/auth", "account": "me@example.com"},
}


def build_email(provider="ntt", headers=None, charset="utf-8", **notification_data):
    """Return the bytes of a maintenance email. A header set to `None` is left out."""
    data = {**get_base_notification_data(provider), "stamp": LAST_WEEK, **notification_data}
    source = sources.Source(name="unused", url="http://localhost")
    message = email.message_from_bytes(generate_email_notification(data, source).raw_payload)
    for name, value in {"Subject": f"Notification {data['name']}"[:80], **(headers or {})}.items():
        del message[name]
        if value is not None:
            message[name] = value
    return message.as_bytes().replace("é".encode(), "é".encode(charset))


class FakeIMAP:
    """An IMAP server that only allows what the protocol allows in the current state of the session."""

    def __init__(self, emails=(), wrong_logins=0):
        self.emails = list(emails)
        self.wrong_logins = wrong_logins
        self.state = "NONAUTH"

    def _require(self, *states):
        if self.state not in states:
            raise imaplib.IMAP4.error(f"command illegal in state {self.state}")

    def login(self, *_):
        """Log in, or fail as often as asked."""
        self._require("NONAUTH")
        if self.wrong_logins:
            self.wrong_logins -= 1
            raise imaplib.IMAP4.error(b"Wrong password")
        self.state = "AUTH"

    def select(self, *_):
        """Open a mailbox."""
        self._require("AUTH", "SELECTED")
        self.state = "SELECTED"

    def search(self, _, criteria):
        """Return the numbers of the emails that match the sender and date."""
        self._require("SELECTED")
        sender = re.search(r'FROM "([^"]+)"', criteria)
        since = re.search(r'SINCE "([^"]+)"', criteria).group(1)
        since = datetime.strptime(f"{since} +0000", "%d-%b-%Y %z").date()
        found = []
        for number, content in enumerate(self.emails, start=1):
            message = email.message_from_bytes(content)
            if sender and sender.group(1) not in str(message["From"]).lower():
                continue
            if message["Date"] and parsedate_to_datetime(message["Date"]).date() < since:
                continue
            found.append(str(number).encode())
        return "OK", [b" ".join(found)]

    def fetch(self, msg_id, _):
        """Return one email."""
        self._require("SELECTED")
        return "OK", [(b"RFC822", self.emails[int(msg_id) - 1]), b")"]

    def close(self):
        """Close the mailbox."""
        self._require("SELECTED")
        self.state = "AUTH"

    def logout(self):
        """End the session."""
        self.state = "LOGOUT"


class FakeGmail:
    """The part of the Gmail API that the app uses, with one message in each page of results."""

    def __init__(self, emails, failures=0):
        self.emails = emails
        self.failures = failures
        self.labels = []
        self.can_label = True
        self.close = Mock()

    def _request(self, result, error_status=None):
        def execute():
            status = error_status
            if self.failures:
                self.failures -= 1
                status = 503
            if status:
                raise HttpError(resp=Response({"status": status}), content=b"Error")
            return result

        return SimpleNamespace(execute=execute)

    def users(self):
        """Return the users resource."""
        return self

    def messages(self):
        """Return the messages resource."""
        return self

    def _page(self, number):
        page = {"messages": [{"id": str(number)}]} if number < len(self.emails) else {}
        return self._request({**page, "number": number})

    def list(self, userId, q):  # pylint: disable=invalid-name,unused-argument
        """Return the request for the first page."""
        if not re.match(r"after:\d{4}/\d{2}/\d{2}( |$)", q):
            raise AssertionError(f"Gmail does not understand {q!r}")
        return self._page(0)

    def list_next(self, _, response):
        """Return the request for the next page, if there is one."""
        number = response["number"] + 1
        return self._page(number) if number < len(self.emails) else None

    def get(self, userId, id, format):  # pylint: disable=invalid-name,redefined-builtin,unused-argument
        """Return the request for one email."""
        return self._request({"raw": base64.urlsafe_b64encode(self.emails[int(id)]).decode()})

    def modify(self, userId, id, body):  # pylint: disable=invalid-name,redefined-builtin,unused-argument
        """Return the request that applies labels."""
        if not isinstance(id, str):
            raise TypeError("Gmail needs a string as the message ID")
        self.labels.append((id, body["addLabelIds"]))
        return self._request({}, None if self.can_label else 403)


class FakeEWSMailbox(list):
    """An Exchange folder, of which every filter matches everything."""

    def filter(self, **_):
        """Return the same mailbox."""
        return self

    def count(self):  # pylint: disable=arguments-differ
        """Return the number of emails."""
        return len(self)


def _ews_account(emails):
    items = []
    for number, content in enumerate(emails):
        message = email.message_from_bytes(content)
        address = SimpleNamespace(email_address=str(message["From"]).rsplit("<", maxsplit=1)[-1].strip(">"))
        items.append(
            SimpleNamespace(
                id=str(number),
                sender=address,
                subject=message["Subject"],
                mime_content=content,
                datetime_created=parsedate_to_datetime(message["Date"]) if message["Date"] else LAST_WEEK,
            )
        )
    return SimpleNamespace(inbox=FakeEWSMailbox(items), protocol=Mock())


class PipelineTestCase(TestCase):
    """Runs the Job with fake mail servers. A naive datetime anywhere is an error."""

    fixtures = ["handle_notifications_job.yaml"]

    def setUp(self):
        super().setUp()
        catcher = warnings.catch_warnings()
        catcher.__enter__()  # pylint: disable=unnecessary-dunder-call
        self.addCleanup(catcher.__exit__, None, None, None)
        warnings.filterwarnings("error", message=".*received a naive datetime", category=RuntimeWarning)
        NotificationSource.objects.all().delete()
        self.provider = Provider.objects.get(name="ntt")

    def run_job(self, emails, kind="IMAP", gmail=None, **job_kwargs):
        """Deliver emails to a mailbox of a kind, run the Job, and return its logger."""
        gmail = gmail or FakeGmail(emails)
        job = handler.HandleCircuitMaintenanceNotifications()
        job.logger = MockedLogger()
        with tempfile.NamedTemporaryFile("w", suffix=".json") as credentials_file:
            json.dump({"type": "service_account"}, credentials_file)
            credentials_file.flush()
            config = {**SOURCE_CONFIGS[kind], "name": kind, "credentials_file": credentials_file.name}
            config["labels"] = {status.value: status.value for status in MessageProcessingStatus}
            plugins_config = copy.deepcopy(settings.PLUGINS_CONFIG)
            plugins_config["nautobot_circuit_maintenance"]["notification_sources"] = [config]
            source, _ = NotificationSource.objects.get_or_create(name=kind)
            source.providers.set(Provider.objects.all())
            with (
                override_settings(PLUGINS_CONFIG=plugins_config),
                patch.object(sources.imaplib, "IMAP4_SSL", lambda *_, **__: FakeIMAP(emails)),
                patch.object(sources.exchangelib, "Account", lambda **_: _ews_account(emails)),
                patch.object(sources.exchangelib, "Configuration"),
                patch.object(sources.GmailAPIServiceAccount, "load_credentials"),
                patch.object(sources, "build", return_value=gmail),
                patch.object(sources.time, "sleep"),
            ):
                job.run(**{"days_to_look_back": 30, **job_kwargs})
        return job.logger

    @staticmethod
    def count_records():
        """Return how many records of each model exist."""
        models = (RawNotification, ParsedNotification, CircuitMaintenance, CircuitImpact, Note)
        return [model.objects.count() for model in models]


class MailboxTest(PipelineTestCase):
    """Checks on what comes in from every kind of mailbox."""

    def test_every_kind_of_source_delivers(self):
        """Every notification in a mailbox arrives, and emails from unknown senders are left out."""
        emails = [
            build_email(name="MNT-1"),
            build_email(name="MNT-2", headers={"From": "Somebody <somebody@example.com>"}),
            build_email(name="MNT-3"),
        ]
        for kind in SOURCE_CONFIGS:
            with self.subTest(source=kind):
                CircuitMaintenance.objects.all().delete()
                RawNotification.objects.all().delete()
                logger = self.run_job(emails, kind)
                self.assertEqual(
                    set(CircuitMaintenance.objects.values_list("name", flat=True)), {"ntt-MNT-1", "ntt-MNT-3"}
                )
                logger.error.assert_not_called()

    def test_unusual_emails_do_not_stop_the_job(self):
        """Whatever a known sender sends, the Job goes on and also handles the next email."""
        self.provider.cf["emails_circuit_maintenances"] = f"{SENDER}, no-reply+x@some-noc.example.com"
        self.provider.save()
        accepted = {
            "dashes and a plus in the address": {"headers": {"From": "NOC <No-Reply+x@Some-NOC.example.com>"}},
            "address without a name": {"headers": {"From": SENDER}},
            "address in upper case": {"headers": {"From": f"<{SENDER.upper()}>"}},
            "encoded subject": {"headers": {"Subject": "=?utf-8?q?Mantenci=C3=B3n?="}},
            "very long subject": {"headers": {"Subject": "x" * 900}},
            "very long names": {"name": "M" * 500, "circuitimpacts": [{"cid": "c" * 500, "impact": "OUTAGE"}]},
        }
        # Our code or the parser library cannot use these, which must not affect any other email.
        rejected = {
            "text that is not UTF-8": {"account": "é", "charset": "latin-1"},
            "no subject": {"headers": {"Subject": None}},
            "no date": {"headers": {"Date": None}},
            "no body": {"headers": {"Content-Type": "text/plain"}},
            "unknown status": {"status": "SOMETHING-ELSE"},
        }
        for kind, (name, changes) in itertools.product(("IMAP", "Gmail"), {**accepted, **rejected}.items()):
            with self.subTest(source=kind, email=name):
                CircuitMaintenance.objects.all().delete()
                RawNotification.objects.all().delete()
                self.run_job([build_email(**changes), build_email(name="NEXT")], kind)
                self.assertTrue(CircuitMaintenance.objects.filter(name="ntt-NEXT").exists())
                self.assertEqual(CircuitMaintenance.objects.count(), 2 if name in accepted else 1)

    def test_provider_custom_fields_can_have_any_state(self):
        """The custom fields of a Provider can be missing, empty, padded with spaces, or name another parser."""
        emails = [build_email()]
        for data in ({}, {"emails_circuit_maintenances": None, "provider_parser_circuit_maintenances": None}):
            Provider.objects.exclude(pk=self.provider.pk).update(_custom_field_data=data)
            for name, own_data in (("ntt", data), ("My ISP", {"provider_parser_circuit_maintenances": "NTT"})):
                with self.subTest(others=data, own=own_data):
                    self.provider.name = name
                    self.provider._custom_field_data = {  # pylint: disable=protected-access
                        **own_data,
                        "emails_circuit_maintenances": f"other@example.com , {SENDER} ",
                    }
                    self.provider.save()
                    CircuitMaintenance.objects.all().delete()
                    RawNotification.objects.all().delete()
                    self.run_job(emails)
                    self.assertEqual(CircuitMaintenance.objects.count(), 1)

    def test_next_run_overlaps_with_the_previous_one(self):
        """The search goes back a full day before the last notification, because mail servers only compare dates."""
        self.run_job([build_email()])
        last_run = RawNotification.objects.last().last_updated
        with patch.object(sources.IMAP, "receive_notifications", return_value=[]) as mock_receive:
            self.run_job([], days_to_look_back=None)
        self.assertLessEqual(mock_receive.call_args.args[1], last_run - timedelta(days=1))

    def test_gmail_errors_and_labels(self):
        """Every Gmail request is retried after a temporary error, and labels are applied if that is allowed."""
        emails = [build_email(name="1"), build_email(name="2")]
        for can_label in (True, False):
            with self.subTest(can_label=can_label):
                CircuitMaintenance.objects.all().delete()
                RawNotification.objects.all().delete()
                gmail = FakeGmail(emails, failures=2)
                gmail.can_label = can_label
                self.run_job(emails, "Gmail", gmail)
                self.assertEqual(CircuitMaintenance.objects.count(), 2)
                self.assertEqual({msg_id for msg_id, _ in gmail.labels}, {"0", "1"})

    def test_imap_session_recovers_from_a_failed_login(self):
        """A failed login leaves no broken session behind, and a successful check ends the session."""
        source = sources.IMAP(name="a", url="imap://localhost", account="me", password="a", imap_server="localhost")
        server = FakeIMAP(wrong_logins=1)
        with patch.object(sources.imaplib, "IMAP4_SSL", return_value=server):
            self.assertEqual(source.test_authentication(), (False, "Wrong password"))
            self.assertEqual(source.test_authentication(), (True, "Test OK"))
        self.assertEqual(server.state, "LOGOUT")

    def test_authentication_errors_without_a_message_are_reported(self):
        """Any error during the authentication check becomes a message."""
        source = sources.IMAP(name="a", url="imap://localhost", account="me", password="a", imap_server="localhost")
        with patch.object(sources.imaplib, "IMAP4_SSL", side_effect=TimeoutError):
            self.assertFalse(source.test_authentication()[0])


class OAuthTokenTest(TestCase):
    """Checks on the Google token that is stored in a Notification Source."""

    def setUp(self):
        super().setUp()
        self.record = NotificationSource(name="Gmail")
        self.record.token = Credentials(
            "token", refresh_token="refresh", token_uri="http://localhost", client_id="a", client_secret="a"
        )
        self.record.save()

    @staticmethod
    def _check_authentication():
        source = sources.GmailAPIOauth(name="Gmail", url="http://localhost", account="me", credentials_file="a")
        return source.test_authentication()

    def test_authentication_check_refreshes_a_valid_token(self):
        """The authentication check proves that the token can still be refreshed."""
        with patch.object(Credentials, "refresh") as mock_refresh:
            self.assertEqual(self._check_authentication(), (True, "Test OK"))
        mock_refresh.assert_called_once()

    def test_rejected_token_is_discarded(self):
        """After Google rejects the token, the user is asked to authorize again."""
        with patch.object(Credentials, "refresh", side_effect=RefreshError("rejected")):
            self.assertFalse(self._check_authentication()[0])
            with self.assertRaises(sources.RedirectAuthorize):
                self._check_authentication()


class ProcessingTest(PipelineTestCase):
    """Checks on what the notifications turn into."""

    def test_latest_notification_wins_in_any_order(self):
        """The order in which notifications arrive does not change the result."""
        statuses = ("TENTATIVE", "CONFIRMED", "RE-SCHEDULED", "CANCELLED")
        emails = [
            build_email(status=status, stamp=LAST_WEEK + timedelta(hours=hours))
            for hours, status in enumerate(statuses)
        ]
        for order in itertools.permutations(emails):
            with self.subTest(order=[emails.index(content) for content in order]):
                CircuitMaintenance.objects.all().delete()
                RawNotification.objects.all().delete()
                self.run_job(order)
                self.assertEqual(CircuitMaintenance.objects.get().status, statuses[-1])
                self.assertEqual(ParsedNotification.objects.count(), len(emails))

    def test_processing_twice_changes_nothing(self):
        """Emails that are fetched again, or that repeat a circuit, do not create anything twice."""
        circuits = [{"cid": cid, "impact": "OUTAGE"} for cid in ("CID-000001", "cid-000001", "UNKNOWN", "UNKNOWN")]
        emails = [build_email(circuitimpacts=circuits)]
        self.run_job(emails)
        self.assertEqual(self.count_records(), [1, 1, 1, 1, 1])
        self.run_job(emails)
        self.assertEqual(self.count_records(), [1, 1, 1, 1, 1])
        update = build_email(circuitimpacts=circuits, stamp=LAST_WEEK + timedelta(hours=1))
        logger = self.run_job([update])
        self.assertEqual(self.count_records(), [2, 2, 1, 1, 1])
        logger.error.assert_not_called()

    def test_dry_run_saves_nothing(self):
        """A dry run leaves the database as it was."""
        self.run_job([build_email()], dryrun=True)
        self.assertEqual(self.count_records(), [0, 0, 0, 0, 0])

    def test_providers_can_use_the_same_identifiers(self):
        """Two Providers can use the same maintenance and circuit IDs, subject and time."""
        other = Provider.objects.get(name="packetfabric")
        for provider in (self.provider, other):
            Circuit.objects.create(
                cid="SHARED",
                provider=provider,
                circuit_type=CircuitType.objects.first(),
                status=NautobotStatus.objects.get(name="Active"),
            )
        circuits = [{"cid": "SHARED", "impact": "OUTAGE"}]
        self.run_job(
            [
                build_email(name="SAME", circuitimpacts=circuits),
                build_email(other.name, {"From": "sender2@example.com"}, name="SAME", circuitimpacts=circuits),
            ]
        )
        self.assertEqual(self.count_records(), [2, 2, 2, 2, 0])
        for impact in CircuitImpact.objects.all():
            self.assertTrue(impact.maintenance.name.startswith(impact.circuit.provider.name))

    def test_every_status_and_impact_of_the_parser_is_supported(self):
        """Whatever the parser library may return can be saved, both in a new and in an existing maintenance."""
        for hours, (status, impact) in enumerate(itertools.product(Status, Impact)):
            with self.subTest(status=status.value, impact=impact.value):
                circuits = [{"cid": cid, "impact": impact.value} for cid in ("CID-000001", "CID-000002")]
                stamp = LAST_WEEK + timedelta(hours=hours)
                content = {"status": status.value, "circuitimpacts": circuits, "stamp": stamp}
                logger = self.run_job([build_email(name="OLD", **content), build_email(name=str(hours), **content)])
                logger.error.assert_not_called()
                impacts = CircuitImpact.objects.filter(maintenance__name="ntt-OLD").values_list("impact", flat=True)
                self.assertEqual(set(impacts), {impact.value})
                for maintenance in CircuitMaintenance.objects.all():
                    self.assertIn(maintenance.status, CircuitMaintenanceStatusChoices.values())
        self.assertEqual({impact.value for impact in Impact}, set(CircuitImpactChoices.values()))


class ConfigurationSyncTest(TestCase):
    """Checks on what `post_migrate` does with the configuration."""

    def _sync(self, *configs):
        plugins_config = {"nautobot_circuit_maintenance": {"notification_sources": list(configs)}}
        with override_settings(PLUGINS_CONFIG=plugins_config):
            import_notification_sources(sender=None)
        return dict(NotificationSource.objects.values_list("name", "attach_all_providers"))

    def test_records_always_follow_the_configuration(self):
        """After every change of the configuration, the records match it."""
        for value in (False, True, False):
            self.assertEqual(self._sync({"name": "a", "attach_all_providers": value}), {"a": value})
        self.assertEqual(self._sync({"name": "b"}), {"b": False})


class ProviderValidationTest(TestCase):
    """Checks on the validation of Providers."""

    def test_provider_can_be_saved_again(self):
        """A Provider is not in conflict with its own emails."""
        provider = Provider.objects.create(name="Any")
        provider.cf["emails_circuit_maintenances"] = SENDER
        provider.validated_save()
        provider.validated_save()


class OverlapJobTest(TestCase):
    """Checks on the Job that finds overlapping maintenances."""

    def test_overlap_is_reported_once_for_each_location(self):
        """Overlaps are found on both sides of a circuit, without a side, and with the impact setting on or off."""
        location = create_sample_location()
        start = datetime.now(timezone.utc) + timedelta(days=2)
        maintenances = {}
        for name, sides in {"A": {"side_a": location}, "Z": {"side_z": location}, "none": {}}.items():
            maintenances[name] = CircuitMaintenance.objects.create(
                name=name, start_time=start, end_time=start + timedelta(hours=1)
            )
            CircuitImpact.objects.create(
                maintenance=maintenances[name], circuit=create_sample_circuit(cid=name, **sides), impact="NO-IMPACT"
            )
        for exclude_no_impact, impact, expected in (
            (False, "NO-IMPACT", 1),
            (True, "NO-IMPACT", 0),
            (True, "OUTAGE", 1),
        ):
            with self.subTest(exclude_no_impact=exclude_no_impact, impact=impact):
                CircuitImpact.objects.update(impact=impact)
                job = location_search.FindLocationsWithMaintenanceOverlap()
                job.logger = MockedLogger()
                with patch.dict(location_search.PLUGIN_SETTINGS, {"overlap_job_exclude_no_impact": exclude_no_impact}):
                    job.run()
                self.assertEqual(job.logger.warning.call_count, expected)


class MetricsTest(TestCase):
    """Checks on the application metrics."""

    def test_labels_stay_aligned_when_a_value_is_missing(self):
        """Every metric has a value for every label, also for a termination without a location."""
        provider = Provider.objects.create(name="Any")
        network = provider.provider_networks.create(name="Any")
        create_sample_circuit(provider=provider, side_a=create_sample_location(), side_z=network)
        metric = next(metrics_app.metric_circuit_operational())
        self.assertEqual(len(metric.samples), 2)
        for sample in metric.samples:
            self.assertEqual(set(sample.labels), set(metrics_app.DEFAULT_LABELS))
