"""Test sources utils."""

# import base64
import datetime
import json
import logging
import os
from email.message import EmailMessage
from unittest.mock import ANY, MagicMock, patch

import exchangelib
from django.conf import settings
from django.test import TestCase
from googleapiclient.errors import HttpError
from httplib2 import Response
from nautobot.circuits.models import Provider
from parameterized import parameterized
from pydantic import ValidationError

from nautobot_circuit_maintenance.handle_notifications.sources import (
    IMAP,
    EmailSource,
    ExchangeWebService,
    GmailAPI,
    GmailAPIOauth,
    GmailAPIServiceAccount,
    MaintenanceNotification,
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

    def test_open_session(self):
        """Test IMAP open_session logic."""
        imap_source = IMAP(
            name="whatever", url="imap://localhost", account="account", password="pass", imap_server="localhost"
        )

        self.assertIsNone(imap_source.session)
        with patch("nautobot_circuit_maintenance.handle_notifications.sources.imaplib.IMAP4_SSL") as mock_session:
            # First time we don't have a session and when the session is created starts with NONAUTH state
            mock_session.return_value.state = "NONAUTH"
            imap_source.open_session()
            # We expect to have a session created and having called login once.
            self.assertIsNotNone(imap_source.session)
            mock_session.return_value.login.assert_called_once()

        with patch("nautobot_circuit_maintenance.handle_notifications.sources.imaplib.IMAP4_SSL") as mock_session:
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
        with patch("nautobot_circuit_maintenance.handle_notifications.sources.imaplib.IMAP4_SSL") as mock_session:
            imap_source.close_session()
            mock_session.return_value.close.assert_not_called()
            mock_session.return_value.logout.assert_not_called()

        with patch("nautobot_circuit_maintenance.handle_notifications.sources.imaplib.IMAP4_SSL") as mock_session:
            # Now we create the session manually
            imap_source.session = mock_session()
            mock_session.return_value.state = "SELECTED"
            imap_source.close_session()
            mock_session.return_value.close.assert_called_once()
            mock_session.return_value.logout.assert_not_called()

        with patch("nautobot_circuit_maintenance.handle_notifications.sources.imaplib.IMAP4_SSL") as mock_session:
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
        settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"]["notification_sources"] = [
            SOURCE_GMAIL_API_SERVICE_ACCOUNT.copy(),
            SOURCE_GMAIL_API_OAUTH.copy(),
        ]
        # Deleting other NotificationSource and Provider to define a reliable state.
        NotificationSource.objects.exclude(name__in=[SOURCE_GMAIL_API_SERVICE_ACCOUNT["name"]]).delete()
        self.notification_source = NotificationSource.objects.get(name=SOURCE_GMAIL_API_SERVICE_ACCOUNT["name"])

        with open(SOURCE_GMAIL_API_SERVICE_ACCOUNT["credentials_file"], "w", encoding="utf-8") as credentials_file:
            json.dump({"type": "service_account"}, credentials_file)

        with open(SOURCE_GMAIL_API_OAUTH["credentials_file"], "w", encoding="utf-8") as credentials_file:
            json.dump({"web": {}}, credentials_file)

        self.source = Source.init(name=SOURCE_GMAIL_API_SERVICE_ACCOUNT["name"])
        self.job = MockedJob()

    def tearDown(self):
        """Clean up data from tests."""
        os.remove(SOURCE_GMAIL_API_SERVICE_ACCOUNT["credentials_file"])
        os.remove(SOURCE_GMAIL_API_OAUTH["credentials_file"])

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

    @patch("time.sleep", return_value=None)
    def test_execute_retry_logic(self, mock_sleep):
        """Test the googleapi execute retry logic."""
        mock_request = MagicMock()

        # Mock the execute method to raise an HttpError the first time and succeed the second time
        mock_request.execute.side_effect = [
            HttpError(resp=Response({"status": 503}), content=b"Service Unavailable"),  # First attempt fails
            "Success!",  # Second attempt succeeds
        ]

        result = self.source._execute_with_retries(mock_request, self.job)  # pylint: disable=protected-access
        self.assertEqual(result, "Success!")
        self.assertEqual(mock_request.execute.call_count, 2)
        mock_sleep.assert_called_once_with(1)  # Initial delay of 1 second


class TestExchangeWebService(TestCase):
    """Test methods of the ExchangeWebService EmailSource class."""

    @staticmethod
    def _get_ews_source_instance(**kwargs):
        """Return an ExchangeWebService instance."""
        ews_source = ExchangeWebService(
            name="EWS Test",
            url="ews://localhost",
            account="email.user@localhost",
            password="pass",
            access_type="delegate",
            authentication_user="domain\\user",
            server="localhost",
            **kwargs,
        )
        return ews_source

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.exchangelib.Account")
    @patch("nautobot_circuit_maintenance.handle_notifications.sources.exchangelib.Configuration")
    @patch("nautobot_circuit_maintenance.handle_notifications.sources.exchangelib.Credentials")
    def test_open_session(self, credentials_mock, configuration_mock, account_mock):
        """Test EWS open_session method."""
        ews_source = self._get_ews_source_instance()

        with self.subTest("ews_source.session is None"):
            self.assertIsNone(ews_source.session)

        ews_source.open_session()

        with self.subTest("ews_source.session is an Account"):
            self.assertEqual(ews_source.session, account_mock.return_value)

        with self.subTest("Credentials call args"):
            credentials_mock.assert_called_with(
                username="domain\\user",
                password="pass",
            )

        with self.subTest("Configuration call args"):
            configuration_mock.assert_called_with(
                server="localhost",
                credentials=credentials_mock.return_value,
            )

        with self.subTest("Check omitted password in `repr`"):
            assert "pass" not in repr(ews_source)
            assert "domain\\\\user" in repr(ews_source)

    def test_close_session(self):
        """Test EWS close_session method."""
        session_mock = MagicMock()
        ews_source = self._get_ews_source_instance()
        ews_source.session = session_mock
        ews_source.close_session()

        with self.subTest("ews_source.session is None after close_session"):
            self.assertIsNone(ews_source.session)

        with self.subTest("session.protocol is closed"):
            session_mock.protocol.close.assert_called_once()

        with self.subTest("ews_source.session is unchanged when session is None"):
            ews_source.session = None
            ews_source.close_session()
            self.assertIsNone(ews_source.session)

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.ExchangeWebService.close_session")
    @patch("nautobot_circuit_maintenance.handle_notifications.sources.ExchangeWebService.open_session")
    def test_authentication_logic(self, open_session_mock, close_session_mock):
        """Test EWS _authentication_logic method."""
        ews_source = self._get_ews_source_instance()
        ews_source._authentication_logic()  # pylint: disable=protected-access

        with self.subTest("ews_source.open_session is called"):
            open_session_mock.assert_called_once()

        with self.subTest("ews_source.close_session is called"):
            close_session_mock.assert_called_once()

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.ExchangeWebService.open_session")
    def test_receive_notifications__with_folder(self, open_session_mock):
        """Test EWS receive_notifications method."""
        job_mock = MockedJob()
        session_mock = MagicMock()
        ews_source = self._get_ews_source_instance(folder="circuit-notifications")
        ews_source.session = session_mock
        result = ews_source.receive_notifications(job_mock)

        with self.subTest("received notifications"):
            self.assertEqual(result, [])

        with self.subTest("ews_source.open_session is called"):
            open_session_mock.assert_called_once()

        with self.subTest("mailbox filter called with sender__in"):
            mailbox = session_mock.inbox.__truediv__.return_value
            mailbox.filter.assert_any_call(sender__in=[])

        with self.subTest("log_debug called with mailbox.count"):
            mailbox = session_mock.inbox.__truediv__().filter()  # pylint: disable=unnecessary-dunder-call
            job_mock.logger.debug.assert_any_call(f"Fetched {mailbox.count()} emails from {ews_source.name} source.")

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.ExchangeWebService.get_provider_type_from_email")
    @patch("nautobot_circuit_maintenance.handle_notifications.sources.ExchangeWebService.open_session")
    def test_receive_notifications__leaves_out_unknown_senders(self, _, provider_type_mock):
        """Items from unknown senders are left out, using a real logger because mocked ones accept any arguments."""
        job_mock = MagicMock(logger=logging.getLogger("test_ews"))
        provider_type_mock.side_effect = lambda sender: "NSP" if sender == "noc@nsp" else None
        items = []
        for sender in ("noc@nsp", "unknown@nsp"):
            item = MagicMock(id=b"msg_id", subject="subject", mime_content=b"raw payload")
            item.sender.email_address = sender
            items.append(item)

        ews_source = self._get_ews_source_instance()
        ews_source.session = MagicMock()
        mailbox = ews_source.session.inbox.filter.return_value
        mailbox.__iter__.return_value = items
        with self.assertLogs("test_ews", level="DEBUG") as logs:
            result = ews_source.receive_notifications(job_mock)

        self.assertEqual([notification.sender for notification in result], ["noc@nsp"])
        self.assertIn(f"Raw notifications created 1 from {ews_source.name}.", logs.output[-1])

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.ExchangeWebService.get_provider_type_from_email")
    def test_get_notification_from_item__uppercase_sender(self, provider_type_mock):
        """The Provider emails are stored in lowercase, so the sender is converted before looking for its Provider."""
        provider_type_mock.return_value = "NSP"
        item = MagicMock(id=b"msg_id", subject="subject", mime_content=b"raw payload")
        item.sender.email_address = "NOC@nsp"

        notification = self._get_ews_source_instance().get_notification_from_item(MagicMock(), item)

        provider_type_mock.assert_called_once_with("noc@nsp")
        self.assertEqual(notification.sender, "noc@nsp")

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.ExchangeWebService.open_session")
    def test_receive_notifications__with_since_timestamp(self, open_session_mock):
        """Test EWS receive_notifications method."""
        job_mock = MockedJob()
        since_timestamp = datetime.datetime(2021, 9, 20, 17, 49, 50, 0)
        session_mock = MagicMock()
        ews_source = self._get_ews_source_instance()
        ews_source.emails_to_fetch = ["noc@nsp"]
        ews_source.session = session_mock
        result = ews_source.receive_notifications(job_mock, since_timestamp)

        with self.subTest("received notifications"):
            self.assertEqual(result, [])

        with self.subTest("ews_source.open_session is called"):
            open_session_mock.assert_called_once()

        with self.subTest("mailbox filter called with sender__in"):
            session_mock.inbox.filter.assert_any_call(sender__in=["noc@nsp"])

        with self.subTest("mailbox filter called with datetime_received__gte"):
            epoch = int(since_timestamp.strftime("%s"))
            since_time = exchangelib.EWSDateTime.fromtimestamp(epoch, tz=exchangelib.UTC)
            mailbox = session_mock.inbox.filter.return_value
            mailbox.filter.assert_called_once_with(datetime_received__gte=since_time)

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.ExchangeWebService.get_provider_type_from_email")
    def test_get_notification_from_item__with_provider_type(self, provider_type_mock):
        """Test EWS get_notification_from_item method."""
        job_mock = MockedJob()
        item_mock = MagicMock(
            id=b"msg_id",
            subject="subject",
            mime_content=b"raw payload",
        )
        item_mock.sender.email_address = "noc@nsp"
        provider_type_mock.return_value = "NSP"

        ews_source = self._get_ews_source_instance()
        result = ews_source.get_notification_from_item(job_mock, item_mock)

        with self.subTest("check result"):
            expected = MaintenanceNotification(
                source=ews_source,
                sender=item_mock.sender.email_address,
                subject=item_mock.subject,
                provider_type=provider_type_mock.return_value,
                raw_payload=item_mock.mime_content,
                date=str(item_mock.datetime_created),
                msg_id=item_mock.id,
            )
            self.assertEqual(result, expected)

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.ExchangeWebService.get_provider_type_from_email")
    def test_get_notification_from_item__without_provider_type(self, provider_type_mock):
        """Test EWS get_notification_from_item method."""
        job_mock = MockedJob()
        item_mock = MagicMock()
        item_mock.sender.email_address = "noc@nsp"
        provider_type_mock.return_value = None

        ews_source = self._get_ews_source_instance()
        result = ews_source.get_notification_from_item(job_mock, item_mock)

        with self.subTest("check result is None"):
            self.assertEqual(result, None)

        with self.subTest("logger.warning called with message"):
            job_mock.logger.warning.assert_called_once_with(
                f"Not possible to determine the provider_type for {item_mock.sender.email_address}",
                extra={"object": "noc@nsp"},
            )
