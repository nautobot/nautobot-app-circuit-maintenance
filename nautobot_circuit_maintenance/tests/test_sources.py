"""Test sources utils."""

import base64
import datetime
import imaplib
import json
import os
import tempfile
from email import message_from_bytes
from email.message import EmailMessage
from unittest.mock import ANY, create_autospec, patch

from django.conf import settings
from django.test import TestCase
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import HttpMockSequence, HttpRequest
from httplib2 import Response
from nautobot.circuits.models import Provider
from parameterized import parameterized
from pydantic import ValidationError

from nautobot_circuit_maintenance.enum import MessageProcessingStatus
from nautobot_circuit_maintenance.handle_notifications.sources import (
    IMAP,
    EmailSource,
    GmailAPI,
    GmailAPIOauth,
    GmailAPIServiceAccount,
    Source,
    get_notifications,
)
from nautobot_circuit_maintenance.models import NotificationSource

from .test_handler import generate_email_notification, get_base_notification_data
from .utils import MockedJob, assert_called_with_substring

SOURCE_IMAP = {
    "name": "source imap",
    "account": "me@example.com",
    "secret": "supersecret",
    "url": "imap://example.com",
}

SOURCE_GMAIL_API_SERVICE_ACCOUNT = {
    "name": "source gmail api service account",
    "account": "me@example.com",
    "url": "https://accounts.google.com/o/oauth2/auth",
    "credentials_file": "path_to_credentials_service_account.json",
}

SOURCE_GMAIL_API_OAUTH = {
    "name": "source gmail api oauth",
    "account": "me@example.com",
    "url": "https://accounts.google.com/o/oauth2/auth",
    "credentials_file": "path_to_credentials_oauth.json",
}


def get_email_message(
    sender="Sender <sender@example.com>",
    subject="Circuit Maintenance Notification",
    date="Mon, 1 Feb 2021 09:33:34 +0000",
) -> EmailMessage:
    """Return an email, from a sender related to the Provider in the fixtures by default."""
    email_message = EmailMessage()
    if sender:
        email_message["From"] = sender
    if subject:
        email_message["Subject"] = subject
    if date:
        email_message["Date"] = date
    email_message.set_content("Some text goes here")
    return email_message


class TestSource(TestCase):
    """Test case for IMAP Source."""

    fixtures = ["handle_notifications_job.yaml"]

    def setUp(self):
        """Prepare data for tests."""
        settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"]["notification_sources"] = [
            SOURCE_IMAP.copy(),
            SOURCE_GMAIL_API_SERVICE_ACCOUNT.copy(),
        ]
        # Deleting other NotificationSource to define a reliable state.
        NotificationSource.objects.exclude(
            name__in=[SOURCE_IMAP["name"], SOURCE_GMAIL_API_SERVICE_ACCOUNT["name"]]
        ).delete()

    def test_source_factory_nonexistent_name(self):
        """Validate Factory pattern for non existent name."""
        non_existent_name = "abc"
        with self.assertRaisesMessage(ValueError, f"Name {non_existent_name} not found in PLUGINS_CONFIG."):
            Source.init(name=non_existent_name)

    def test_source_factory_nonexistent_url(self):
        """Validate Factory pattern for non existent url."""
        del settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"]["notification_sources"][0]["url"]
        with self.assertRaisesMessage(ValueError, f"URL for {SOURCE_IMAP['name']} not found in PLUGINS_CONFIG"):
            Source.init(name=SOURCE_IMAP["name"])

    def test_source_factory_url_scheme_not_supported(self):
        """Validate Factory pattern for non existent url scheme."""
        settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"]["notification_sources"][0]["url"] = "ftp://example.com"
        with self.assertRaisesMessage(
            ValueError,
            "Scheme ftp not supported as Notification Source (only IMAP or HTTPS to accounts.google.com).",
        ):
            Source.init(name=SOURCE_IMAP["name"])

    def test_source_factory_url_malformed(self):
        """Validate Factory pattern for malformed url."""
        settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"]["notification_sources"][0]["url"] = "wrong url"
        with self.assertRaisesMessage(
            ValueError,
            "Scheme  not supported as Notification Source (only IMAP or HTTPS to accounts.google.com).",
        ):
            Source.init(name=SOURCE_IMAP["name"])


class TestEmailSource(TestCase):
    """Test case for EmailSource."""

    @parameterized.expand(
        [
            ["user@example.com", "user@example.com"],
            ["<user@example.com>", "user@example.com"],
            ["user <user@example.com>", "user@example.com"],
            ["No-reply via mailing list <mailing-list@example.com>", "mailing-list@example.com"],
        ]  # pylint: disable=too-many-arguments
    )
    def test_extract_email_source(self, email_source, email_source_output):
        """Test for extract_email_source."""
        self.assertEqual(EmailSource.extract_email_source(email_source), email_source_output)

    def test_process_email_success(self):
        """Test successful processing of a single email into a MaintenanceNotification."""
        provider = Provider.objects.create(name="zayo")
        provider.cf["emails_circuit_maintenances"] = "user@example.com"
        provider.save()

        source = IMAP(
            name="whatever", url="imap://localhost", account="account", password="pass", imap_server="localhost"
        )

        job = MockedJob()

        email_message = EmailMessage()
        email_message["From"] = "User <user@example.com>"
        email_message["Subject"] = "Circuit Maintenance Notification"
        email_message["Date"] = "Mon, 1 Feb 2021 09:33:34 +0000"
        email_message["Content-Type"] = "text/html"
        email_message.set_payload(b"Some text goes here")

        notification = source.process_email(job, email_message, b"12345")
        self.assertIsNotNone(notification)
        self.assertEqual(notification.msg_id, b"12345")
        self.assertEqual(notification.source, source)
        self.assertEqual(notification.sender, "user@example.com")
        self.assertEqual(notification.subject, "Circuit Maintenance Notification")
        self.assertEqual(notification.provider_type, "zayo")
        self.assertEqual(notification.raw_payload, email_message.as_bytes())

    def test_process_email_success_alternate_source_header(self):
        """Test successful processing of a single email with a non-standard source header."""
        provider = Provider.objects.create(name="zayo")
        provider.cf["emails_circuit_maintenances"] = "user@example.com"
        provider.save()

        source = IMAP(
            name="whatever",
            url="imap://localhost",
            account="account",
            password="pass",
            imap_server="localhost",
            source_header="X-Original-Sender",
        )

        job = MockedJob()

        email_message = EmailMessage()
        email_message["From"] = "Mailing List <mailing-list@example.com>"
        email_message["Date"] = "Mon, 1 Feb 2021 09:33:34 +0000"
        email_message["X-Original-Sender"] = "User <user@example.com>"
        email_message["Subject"] = "Circuit Maintenance Notification"
        email_message["Content-Type"] = "text/html"
        email_message.set_payload(b"Some text goes here")

        notification = source.process_email(job, email_message, b"12345")
        self.assertIsNotNone(notification)
        self.assertEqual(notification.msg_id, b"12345")
        self.assertEqual(notification.source, source)
        self.assertEqual(notification.sender, "user@example.com")
        self.assertEqual(notification.subject, "Circuit Maintenance Notification")
        self.assertEqual(notification.provider_type, "zayo")
        self.assertEqual(notification.raw_payload, email_message.as_bytes())

    def test_process_email_without_sender(self):
        """An email whose sender can't be determined is logged as an error."""
        source = IMAP(
            name="whatever", url="imap://localhost", account="account", password="pass", imap_server="localhost"
        )
        job = MockedJob()
        self.assertIsNone(source.process_email(job, get_email_message(sender=None), b"12345"))
        job.logger.error.assert_called_once_with(
            'Not possible to determine the email sender from "From: None"', extra=ANY
        )

    def test_process_email_with_headers_not_encoded(self):
        """Some senders don't encode the headers, and those emails have to be processed as well."""
        provider = Provider.objects.create(name="zayo")
        provider.cf["emails_circuit_maintenances"] = "user@example.com"
        provider.save()
        source = IMAP(
            name="whatever", url="imap://localhost", account="account", password="pass", imap_server="localhost"
        )
        raw_email = (
            "From: Réseau <user@example.com>\r\nSubject: Maintenance prévue\r\n"
            "Date: Mon, 1 Feb 2021 09:33:34 +0000\r\n\r\nSome text"
        ).encode("utf-8")

        notification = source.process_email(MockedJob(), message_from_bytes(raw_email), b"12345")
        self.assertEqual(notification.sender, "user@example.com")
        self.assertRegex(notification.subject, "^Maintenance pr.+vue$")

    def test_get_provider_type_from_email(self):
        provider = Provider.objects.create(name="abc d")
        provider.cf["emails_circuit_maintenances"] = "user@example.com"
        provider.save()
        source = IMAP(
            name="whatever", url="imap://localhost", account="account", password="pass", imap_server="localhost"
        )

        provider_type = source.get_provider_type_from_email("user@example.com")
        self.assertEqual(provider_type, "abc d")
        provider_type = source.get_provider_type_from_email("unknown")
        self.assertIsNone(provider_type)

        provider.cf["emails_circuit_maintenances"] = "user@example.com,"
        provider.save()
        self.assertIsNone(source.get_provider_type_from_email(""))


class TestIMAPSource(TestCase):
    """Test case for IMAP Source."""

    fixtures = ["source_imap.yaml"]

    def setUp(self):
        """Prepare data for tests."""
        settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"]["notification_sources"] = [SOURCE_IMAP.copy()]
        # Deleting other NotificationSource to define a reliable state.
        NotificationSource.objects.exclude(name__in=[SOURCE_IMAP["name"]]).delete()
        self.notification_source = NotificationSource.objects.get(name=SOURCE_IMAP["name"])
        self.source = Source.init(name=SOURCE_IMAP["name"])
        self.job = MockedJob()

    def test_imap_restricted_password(self):
        """Test successful omit of password in output."""

        source = IMAP(
            name="whatever", url="imap://localhost", account="account", password="pass", imap_server="localhost"
        )
        assert "pass" not in repr(source)
        assert "account" in repr(source)

    def test_source_factory(self):
        """Validate Factory pattern for Source class."""
        source_instance = Source.init(name=SOURCE_IMAP["name"])
        self.assertIsInstance(source_instance, IMAP)
        self.assertEqual(source_instance.name, SOURCE_IMAP["name"])
        self.assertEqual(source_instance.url, SOURCE_IMAP["url"])
        self.assertEqual(source_instance.account, SOURCE_IMAP["account"])
        self.assertEqual(source_instance.password, SOURCE_IMAP["secret"])
        self.assertEqual(source_instance.imap_server, "example.com")
        self.assertEqual(source_instance.imap_port, 993)

    def test_source_factory_imap_no_account(self):
        """Validate Factory pattern IMAP without account settings."""
        del settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"]["notification_sources"][0]["account"]
        with self.assertRaises(ValidationError):
            Source.init(name=SOURCE_IMAP["name"])

    def test_source_factory_imap_no_secret(self):
        """Validate Factory pattern IMAP without secret settings."""
        del settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"]["notification_sources"][0]["secret"]
        with self.assertRaises(ValidationError):
            Source.init(name=SOURCE_IMAP["name"])

    def test_get_notifications_without_providers(self):
        """Test get_notifications when there are no Providers defined."""
        notification_source = NotificationSource.objects.get(name=SOURCE_IMAP["name"])
        notification_source.providers.set([])

        job = MockedJob()
        res = get_notifications(job, NotificationSource.objects.all(), 0)
        self.assertEqual([], res)
        source_name = SOURCE_IMAP["name"]
        job.logger.warning.assert_called_with(
            f"Skipping source '{source_name}' because no providers were defined.", extra=ANY
        )

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.IMAP.receive_notifications")
    def test_get_notifications_without_notifications(self, mock_receive_notifications):
        """Test get_notifications with provider without email in one of the provider and without notifications."""
        mock_receive_notifications.return_value = []
        original_provider = Provider.objects.all().first()
        new_provider = Provider.objects.create(name="something")
        notification_source = NotificationSource.objects.all().first()
        notification_source.providers.add(original_provider)
        notification_source.providers.add(new_provider)

        since = 0
        job = MockedJob()
        res = get_notifications(job, NotificationSource.objects.all(), since)
        self.assertEqual([], res)

        job.logger.warning.assert_called_with(
            f"Skipping {new_provider.name} because these providers have no email configured.", extra=ANY
        )
        job.logger.info.assert_called_with(
            f"No notifications received for {original_provider}, {new_provider} since {datetime.datetime.fromtimestamp(since).strftime('%d-%b-%Y')} from {notification_source.name}",
            extra=ANY,
        )

    def test_get_notifications_no_imap_account(self):
        """Test get_notifications without IMAP account."""
        del settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"]["notification_sources"][0]["account"]
        job = MockedJob()
        get_notifications(job, NotificationSource.objects.all(), 0)

        assert_called_with_substring(
            job.logger.warning,
            f"Notification Source {SOURCE_IMAP['name']} is not matching class expectations: 1 validation error for IMAP\naccount",
        )

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.IMAP.receive_notifications")
    def test_get_notifications(self, mock_receive_notifications):
        """Test get_notifications."""
        notification_data = get_base_notification_data()
        notification = generate_email_notification(notification_data, self.source)

        mock_receive_notifications.return_value = [notification]

        job = MockedJob()
        res = get_notifications(job, NotificationSource.objects.all(), 0)

        self.assertEqual(1, len(res))
        job.logger.warning.assert_not_called()

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.IMAP.receive_notifications")
    def test_get_notifications_multiple(self, mock_receive_notifications):
        """Test get_notifications multiple."""
        notification_data = get_base_notification_data()
        notification = generate_email_notification(notification_data, self.source)

        mock_receive_notifications.return_value = [notification, notification]

        job = MockedJob()
        res = get_notifications(job, NotificationSource.objects.all(), 0)

        self.assertEqual(2, len(res))
        job.logger.warning.assert_not_called()

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.IMAP.close_session")
    @patch("nautobot_circuit_maintenance.handle_notifications.sources.IMAP.open_session")
    def test_imap_test_authentication_ok(self, mock_open, mock_close):  # pylint: disable=unused-argument
        source = IMAP(
            name="whatever", url="imap://localhost", account="account", password="pass", imap_server="localhost"
        )
        res, message = source.test_authentication()
        self.assertEqual(res, True)
        self.assertEqual(message, "Test OK")

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.IMAP.open_session")
    def test_imap_test_authentication_ko(self, mock_open):
        mock_open.side_effect = Exception("error message")
        source = IMAP(
            name="whatever", url="imap://localhost", account="account", password="pass", imap_server="localhost"
        )
        res, message = source.test_authentication()
        self.assertEqual(res, False)
        self.assertEqual(message, "error message")

    @parameterized.expand(
        [
            ["name_1", "url1", "user_1", "password_1", "imap_server", 993, False],
            ["name_1", "url1", None, "password_1", "imap_server", 993, True],
            ["name_1", "url1", "user_1", None, "imap_server", 993, True],
            ["name_1", "url1", "user_1", "password_1", None, 993, True],
            ["name_1", "url1", "user_1", "password_1", "imap_server", None, False],
        ]
    )
    # pylint: disable=too-many-arguments,too-many-positional-arguments
    def test_imap_init(self, name, url, account, password, imap_server, imap_port, exception):
        """Test IMAP class init."""
        kwargs = {}
        if name:
            kwargs["name"] = name
        if url:
            kwargs["url"] = url
        if account:
            kwargs["account"] = account
        if password:
            kwargs["password"] = password
        if imap_server:
            kwargs["imap_server"] = imap_server
        if imap_port:
            kwargs["imap_port"] = imap_port

        if exception:
            with self.assertRaises(ValidationError):
                IMAP(**kwargs)
        else:
            IMAP(**kwargs)

    def _receive_notifications(self, since_timestamp=None):
        """Receive the notifications of a mailbox where only the last two emails can be processed."""
        emails = {
            b"1": get_email_message(sender=None),
            b"2": get_email_message(date=None),
            b"3": get_email_message(sender="unknown@example.com"),
            b"4": get_email_message(subject=None),
            b"5": get_email_message(),
            b"6": None,  # Deleted after the search
        }
        session = create_autospec(imaplib.IMAP4_SSL, instance=True, state="SELECTED")
        session.search.return_value = ("OK", [b"1 2 3 4 5 6"])
        session.fetch.side_effect = lambda msg_id, _: (
            "OK",
            [(msg_id + b" (RFC822 {100}", emails[msg_id].as_bytes()), b")"] if emails[msg_id] else [None],
        )
        self.source.session = session
        return session, self.source.receive_notifications(self.job, since_timestamp)

    def test_receive_notifications(self):
        """Emails are searched by sender and date, and the ones that can't be read don't stop the rest."""
        self.source.emails_to_fetch = ["sender@example.com"]
        session, result = self._receive_notifications(datetime.datetime(2021, 1, 31))

        session.select.assert_called_once_with("Inbox")
        session.search.assert_called_once_with(None, '(FROM "sender@example.com" SINCE "31-Jan-2021")')
        session.close.assert_called_once_with()
        self.assertEqual([notification.msg_id for notification in result], [b"4", b"5"])
        self.assertEqual(
            [notification.subject for notification in result], ["(no subject)", "Circuit Maintenance Notification"]
        )
        self.assertEqual(result[0].sender, "sender@example.com")
        self.assertEqual(result[0].provider_type, "ntt")
        self.assertEqual(result[0].date, "Mon, 01 Feb 2021 09:33:34 +0000")
        assert_called_with_substring(self.job.logger.error, f"Skipping email b'2' from {self.source.name}")
        assert_called_with_substring(
            self.job.logger.error, f"Skipping email b'6' from {self.source.name}: The server returned no content"
        )

    def test_receive_notifications_connection_lost(self):
        """Emails must not be skipped when the server fails, because they would not be retrieved again."""
        self.source.session = create_autospec(imaplib.IMAP4_SSL, instance=True, state="SELECTED")
        self.source.session.search.return_value = ("OK", [b"1"])
        self.source.session.fetch.side_effect = imaplib.IMAP4.abort("connection lost")
        with self.assertRaises(imaplib.IMAP4.abort):
            self.source.receive_notifications(MockedJob())

    def test_receive_notifications_alternate_source_header(self):
        """Emails are searched by the configured header."""
        self.source.emails_to_fetch = ["sender@example.com"]
        self.source.source_header = "X-Original-Sender"
        with patch.object(IMAP, "fetch_email", return_value=None):
            session, _ = self._receive_notifications()
        session.search.assert_called_once_with(None, '(HEADER X-Original-Sender "sender@example.com")')

    def test_open_session(self):
        """Test IMAP open_session logic."""
        imap_source = IMAP(
            name="whatever", url="imap://localhost", account="account", password="pass", imap_server="localhost"
        )

        self.assertIsNone(imap_source.session)
        with patch(
            "nautobot_circuit_maintenance.handle_notifications.sources.imaplib.IMAP4_SSL", autospec=True
        ) as mock_session:
            # First time we don't have a session and when the session is created starts with NONAUTH state
            mock_session.return_value.state = "NONAUTH"
            imap_source.open_session()
            # We expect to have a session created and having called login once.
            self.assertIsNotNone(imap_source.session)
            mock_session.return_value.login.assert_called_once()

        with patch(
            "nautobot_circuit_maintenance.handle_notifications.sources.imaplib.IMAP4_SSL", autospec=True
        ) as mock_session:
            # Now, we assume the login succeeded, and state changed to SELECTED
            mock_session.return_value.state = "SELECTED"
            imap_source.open_session()
            # We expect not extra calls to login
            mock_session.return_value.login.assert_not_called()

    def test_close_session(self):
        """Test IMAP close_session logic."""
        imap_source = IMAP(
            name="whatever", url="imap://localhost", account="account", password="pass", imap_server="localhost"
        )

        self.assertIsNone(imap_source.session)
        with patch(
            "nautobot_circuit_maintenance.handle_notifications.sources.imaplib.IMAP4_SSL", autospec=True
        ) as mock_session:
            imap_source.close_session()
            mock_session.return_value.close.assert_not_called()
            mock_session.return_value.logout.assert_not_called()

        with patch(
            "nautobot_circuit_maintenance.handle_notifications.sources.imaplib.IMAP4_SSL", autospec=True
        ) as mock_session:
            # Now we create the session manually
            imap_source.session = mock_session()
            mock_session.return_value.state = "SELECTED"
            imap_source.close_session()
            mock_session.return_value.close.assert_called_once()
            mock_session.return_value.logout.assert_not_called()

        with patch(
            "nautobot_circuit_maintenance.handle_notifications.sources.imaplib.IMAP4_SSL", autospec=True
        ) as mock_session:
            # Now we create the session manually
            imap_source.session = mock_session()
            mock_session.return_value.state = "AUTH"
            imap_source.close_session()
            mock_session.return_value.close.assert_not_called()
            mock_session.return_value.logout.assert_called_once()


class TestGmailAPISource(TestCase):
    """Test case for GmailAPI Source."""

    fixtures = ["source_gmail_api.yaml"]

    def setUp(self):
        """Prepare data for tests."""
        credentials_dir = tempfile.TemporaryDirectory()  # pylint: disable=consider-using-with
        self.addCleanup(credentials_dir.cleanup)
        for source, content in (
            (SOURCE_GMAIL_API_SERVICE_ACCOUNT, {"type": "service_account"}),
            (SOURCE_GMAIL_API_OAUTH, {"web": {}}),
        ):
            path = os.path.join(credentials_dir.name, source["credentials_file"])
            with open(path, "w", encoding="utf-8") as credentials_file:
                json.dump(content, credentials_file)
            patcher = patch.dict(source, credentials_file=path)
            patcher.start()
            self.addCleanup(patcher.stop)

        settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"]["notification_sources"] = [
            SOURCE_GMAIL_API_SERVICE_ACCOUNT.copy(),
            SOURCE_GMAIL_API_OAUTH.copy(),
        ]
        # Deleting other NotificationSource and Provider to define a reliable state.
        NotificationSource.objects.exclude(name__in=[SOURCE_GMAIL_API_SERVICE_ACCOUNT["name"]]).delete()
        self.notification_source = NotificationSource.objects.get(name=SOURCE_GMAIL_API_SERVICE_ACCOUNT["name"])

        self.source = Source.init(name=SOURCE_GMAIL_API_SERVICE_ACCOUNT["name"])
        self.job = MockedJob()

    def test_source_factory_service_account(self):
        """Validate Factory pattern for Source class."""
        source_instance = Source.init(name=SOURCE_GMAIL_API_SERVICE_ACCOUNT["name"])
        self.assertIsInstance(source_instance, GmailAPIServiceAccount)
        self.assertEqual(source_instance.name, SOURCE_GMAIL_API_SERVICE_ACCOUNT["name"])
        self.assertEqual(source_instance.url, SOURCE_GMAIL_API_SERVICE_ACCOUNT["url"])
        self.assertEqual(source_instance.account, SOURCE_GMAIL_API_SERVICE_ACCOUNT["account"])
        self.assertEqual(source_instance.credentials_file, SOURCE_GMAIL_API_SERVICE_ACCOUNT["credentials_file"])

    def test_source_factory_oauth(self):
        """Validate Factory pattern for Source class."""
        source_instance = Source.init(name=SOURCE_GMAIL_API_OAUTH["name"])
        self.assertIsInstance(source_instance, GmailAPIOauth)
        self.assertEqual(source_instance.name, SOURCE_GMAIL_API_OAUTH["name"])
        self.assertEqual(source_instance.url, SOURCE_GMAIL_API_OAUTH["url"])
        self.assertEqual(source_instance.account, SOURCE_GMAIL_API_OAUTH["account"])
        self.assertEqual(source_instance.credentials_file, SOURCE_GMAIL_API_OAUTH["credentials_file"])

    def test_source_factory_no_account(self):
        """Validate Factory pattern Gmail API without account settings."""
        del settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"]["notification_sources"][0]["account"]
        with self.assertRaises(ValidationError):
            Source.init(name=SOURCE_GMAIL_API_SERVICE_ACCOUNT["name"])

    def test_source_factory_no_credentials(self):
        """Validate Factory pattern Gmail API without credentials_file."""
        del settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"]["notification_sources"][0]["credentials_file"]
        with self.assertRaises(ValueError):
            Source.init(name=SOURCE_GMAIL_API_SERVICE_ACCOUNT["name"])

    def test_source_factory_credentials_file_non_existent(self):
        """Validate Factory pattern Gmail API with credentials_file unexistent."""
        settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"]["notification_sources"][0]["credentials_file"] = "fake"
        with self.assertRaises(ValueError):
            Source.init(name=SOURCE_GMAIL_API_SERVICE_ACCOUNT["name"])

    def test_get_notifications_without_providers(self):
        """Test get_notifications when there are no Providers defined."""
        notification_source = NotificationSource.objects.get(name=SOURCE_GMAIL_API_SERVICE_ACCOUNT["name"])
        notification_source.providers.set([])

        res = get_notifications(self.job, NotificationSource.objects.all(), 0)
        self.assertEqual([], res)
        source_name = SOURCE_GMAIL_API_SERVICE_ACCOUNT["name"]
        self.job.logger.warning.assert_called_with(
            f"Skipping source '{source_name}' because no providers were defined.", extra=ANY
        )

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.GmailAPIServiceAccount.receive_notifications")
    def test_get_notifications_without_notifications(self, mock_receive_notifications):
        """Test get_notifications with provider without email in one of the provider and without notifications."""
        mock_receive_notifications.return_value = []
        original_provider = Provider.objects.all().first()
        new_provider = Provider.objects.create(name="something")
        notification_source = NotificationSource.objects.all().first()
        notification_source.providers.add(original_provider)
        notification_source.providers.add(new_provider)

        since = 0
        res = get_notifications(self.job, NotificationSource.objects.all(), since)
        self.assertEqual([], res)

        self.job.logger.warning.assert_called_with(
            f"Skipping {new_provider.name} because these providers have no email configured.", extra=ANY
        )
        self.job.logger.info.assert_called_with(
            f"No notifications received for {original_provider}, {new_provider} since {datetime.datetime.fromtimestamp(since).strftime('%d-%b-%Y')} from {notification_source.name}",
            extra=ANY,
        )

    def test_get_notifications_no_account(self):
        """Test get_notifications without account."""
        del settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"]["notification_sources"][0]["account"]
        get_notifications(self.job, NotificationSource.objects.all(), 0)

        assert_called_with_substring(
            self.job.logger.warning,
            f"Notification Source {SOURCE_GMAIL_API_SERVICE_ACCOUNT['name']} is not matching class expectations: 1 validation error for GmailAPIServiceAccount\naccount",
        )

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.GmailAPI.receive_notifications")
    def test_get_notifications(self, mock_receive_notifications):
        """Test get_notifications."""
        notification_data = get_base_notification_data()
        notification = generate_email_notification(notification_data, self.source)

        mock_receive_notifications.return_value = [notification]

        res = get_notifications(self.job, NotificationSource.objects.all(), 0)

        self.assertEqual(1, len(res))
        self.job.logger.warning.assert_not_called()

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.GmailAPI.receive_notifications")
    def test_get_notifications_multiple(self, mock_receive_notifications):
        """Test get_notifications multiple."""
        notification_data = get_base_notification_data()
        notification = generate_email_notification(notification_data, self.source)

        mock_receive_notifications.return_value = [notification, notification]

        res = get_notifications(self.job, NotificationSource.objects.all(), 0)

        self.assertEqual(2, len(res))
        self.job.logger.warning.assert_not_called()

    @parameterized.expand(
        [
            ["name_1", "url1", "user_1", "credentials_file", False],
            ["name_1", "url1", None, "credentials_file", True],
            ["name_1", "url1", "user_1", None, True],
        ]
    )
    # pylint: disable=too-many-arguments,too-many-positional-arguments
    def test_gmail_api_service_account_init(self, name, url, account, credentials_file, exception):
        """Test Gmail API class init."""
        kwargs = {}
        if name:
            kwargs["name"] = name
        if url:
            kwargs["url"] = url
        if account:
            kwargs["account"] = account
        if credentials_file:
            kwargs["credentials_file"] = credentials_file

        if exception:
            with self.assertRaises(ValidationError):
                GmailAPI(**kwargs)
        else:
            GmailAPI(**kwargs)

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.GmailAPI.load_credentials")
    def test_gmail_api_test_authentication_ok(self, mock_credentials):  # pylint: disable=unused-argument
        source = GmailAPI(
            name="whatever",
            url="https://accounts.google.com/o/oauth2/auth",
            account="account",
            credentials_file="path_to_file",
        )
        res, message = source.test_authentication()
        self.assertEqual(res, True)
        self.assertEqual(message, "Test OK")

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.GmailAPI.load_credentials")
    def test_gmail_api_test_authentication_ko(self, mock_credentials):  # pylint: disable=unused-argument
        mock_credentials.side_effect = Exception("error message")
        source = GmailAPI(
            name="whatever",
            url="https://accounts.google.com/o/oauth2/auth",
            account="account",
            credentials_file="path_to_file",
        )
        res, message = source.test_authentication()
        self.assertEqual(res, False)
        self.assertEqual(message, "error message")

    @staticmethod
    def email_setup():
        """Helper method for several test cases below."""
        provider = Provider.objects.create(name="zayo")
        provider.cf["emails_circuit_maintenances"] = "user@example.com"
        provider.save()

        job = MockedJob()

        source = GmailAPI(
            name="whatever",
            url="https://accounts.google.com/o/oauth2/auth",
            account="account",
            credentials_file="path_to_file",
        )

        return (provider, job, source)

    @parameterized.expand(
        [
            [
                None,
                "From",
                ["email1@example.com", "email2@example.com"],
                [],
                " {from:email1@example.com from:email2@example.com}",
            ],
            [
                datetime.datetime(2021, 9, 20, 17, 49, 50, 0, tzinfo=datetime.timezone.utc),
                "From",
                ["email1@example.com", "email2@example.com"],
                [],
                "after:2021/09/20 {from:email1@example.com from:email2@example.com}",
            ],
            [None, "X-Original-Sender", ["email1@example.com", "email2@example.com"], [], ""],
            [
                None,
                "X-Original-Sender",
                ["email1@example.com", "email2@example.com"],
                ["mailinglist1@example.com", "mailinglist2@example.com"],
                " {from:mailinglist1@example.com from:mailinglist2@example.com}",
            ],
            [
                datetime.datetime(2021, 9, 20, 17, 49, 50, 0, tzinfo=datetime.timezone.utc),
                "X-Original-Sender",
                ["email1@example.com", "email2@example.com"],
                ["mailinglist1@example.com", "mailinglist2@example.com"],
                "after:2021/09/20 {from:mailinglist1@example.com from:mailinglist2@example.com}",
            ],
        ]
    )
    # pylint: disable=too-many-arguments,too-many-positional-arguments
    def test_get_search_criteria(
        self, since_timestamp, source_header, emails_to_fetch, limit_emails_with_not_header_from, result
    ):
        """Test the get_search_criteria method."""
        source = GmailAPI(
            name="whatever",
            url="https://accounts.google.com/o/oauth2/auth",
            account="account",
            credentials_file="path_to_file",
            source_header=source_header,
            limit_emails_with_not_header_from=limit_emails_with_not_header_from,
        )

        source.emails_to_fetch = emails_to_fetch

        self.assertEqual(result, source._get_search_criteria(since_timestamp))  # pylint: disable=protected-access

    def _patch_gmail_api(self, *responses):
        """Use the Gmail API definition that ships with `googleapiclient`, replacing only the HTTP requests."""
        http = HttpMockSequence([({"status": "200"}, json.dumps(response)) for response in responses])
        http.close = lambda: None
        service = build("gmail", "v1", http=http, static_discovery=True)
        for patcher in (
            patch(
                "nautobot_circuit_maintenance.handle_notifications.sources.build", autospec=True, return_value=service
            ),
            patch.object(GmailAPIServiceAccount, "load_credentials"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        return http

    def test_receive_notifications(self):
        """All the pages of the search are retrieved, and emails that can't be read don't stop the rest."""
        without_date, unknown_sender, valid = [
            {"raw": base64.urlsafe_b64encode(email_message.as_bytes()).decode()}
            for email_message in (
                get_email_message(date=None),
                get_email_message(sender="unknown@example.com"),
                get_email_message(),
            )
        ]
        http = self._patch_gmail_api(
            {"messages": [{"id": "id1"}, {"id": "id2"}], "nextPageToken": "page2"},
            {"messages": [{"id": "id3"}]},
            without_date,
            {},  # Response to adding the label
            unknown_sender,
            valid,
        )
        self.source.emails_to_fetch = ["sender@example.com"]
        self.source.labels = {"parsing-failed": "Label_1"}
        result = self.source.receive_notifications(self.job, datetime.datetime(2021, 1, 31))

        self.assertEqual([notification.sender for notification in result], ["sender@example.com"])
        self.assertEqual(result[0].msg_id, b"id3")
        self.assertEqual(result[0].provider_type, "ntt")
        requests = [uri for uri, *_ in http.request_sequence]
        self.assertEqual(len(requests), 6)
        self.assertIn("q=after%3A2021%2F01%2F31+%7Bfrom%3Asender%40example.com%7D", requests[0])
        self.assertIn("pageToken=page2", requests[1])
        self.assertIn("/messages/id1?format=raw", requests[2])
        self.assertIn("/messages/id1/modify", requests[3])

    def test_tag_message(self):
        """The label configured for the tag is added to the message."""
        http = self._patch_gmail_api({})
        self.source.build_service()
        self.source.labels = {"parsed": "Label_1"}
        self.source.tag_message(self.job, b"id1", MessageProcessingStatus.IGNORED)
        self.assertEqual(http.request_sequence, [])

        self.source.tag_message(self.job, b"id1", MessageProcessingStatus.PARSED)
        uri, method, body, _ = http.request_sequence[0]
        self.assertIn("/messages/id1/modify", uri)
        self.assertEqual(method, "POST")
        self.assertEqual(json.loads(body), {"addLabelIds": ["Label_1"]})
        self.job.logger.warning.assert_not_called()

    @patch("time.sleep", return_value=None)
    def test_execute_retry_logic(self, mock_sleep):
        """Test the googleapi execute retry logic."""
        mock_request = create_autospec(HttpRequest, instance=True)

        # Mock the execute method to raise an HttpError the first time and succeed the second time
        mock_request.execute.side_effect = [
            HttpError(resp=Response({"status": 503}), content=b"Service Unavailable"),  # First attempt fails
            "Success!",  # Second attempt succeeds
        ]

        result = self.source._execute_with_retries(mock_request, self.job)  # pylint: disable=protected-access
        self.assertEqual(result, "Success!")
        self.assertEqual(mock_request.execute.call_count, 2)
        mock_sleep.assert_called_once_with(1)  # Initial delay of 1 second
