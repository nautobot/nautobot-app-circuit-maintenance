"""Test the Exchange Web Services source."""

import datetime
from types import SimpleNamespace
from unittest.mock import create_autospec, patch

import exchangelib
from exchangelib.folders import Inbox
from exchangelib.protocol import BaseProtocol
from exchangelib.queryset import QuerySet
from nautobot.apps.testing import TestCase

from nautobot_circuit_maintenance.handle_notifications.sources import ExchangeWebService, MaintenanceNotification

from .utils import MockedJob, assert_called_with_substring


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

    @staticmethod
    def _get_session(*items):
        """Return a session with a mailbox that only accepts the calls that `exchangelib` accepts."""
        emails = create_autospec(QuerySet, instance=True)
        emails.filter.return_value = emails
        emails.count.return_value = len(items)
        emails.__iter__.side_effect = lambda: iter(items)
        inbox = create_autospec(Inbox, instance=True)
        inbox.__truediv__.return_value = inbox
        inbox.filter.return_value = emails
        return SimpleNamespace(inbox=inbox, protocol=create_autospec(BaseProtocol, instance=True))

    @staticmethod
    def _get_item(sender="noc@nsp", subject="subject", mime_content=b"raw payload"):
        """Return an email as `exchangelib` does."""
        return exchangelib.Message(
            id="msg_id",
            sender=exchangelib.Mailbox(email_address=sender) if sender else None,
            subject=subject,
            mime_content=mime_content,
            datetime_created=exchangelib.EWSDateTime(2021, 2, 1, 9, 33, 34, tzinfo=exchangelib.UTC),
        )

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.exchangelib.Account", autospec=True)
    @patch("nautobot_circuit_maintenance.handle_notifications.sources.exchangelib.Configuration", autospec=True)
    @patch("nautobot_circuit_maintenance.handle_notifications.sources.exchangelib.Credentials", autospec=True)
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
        session_mock = self._get_session()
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
        session_mock = self._get_session()
        ews_source = self._get_ews_source_instance(folder="circuit-notifications")
        ews_source.session = session_mock
        result = ews_source.receive_notifications(job_mock)

        with self.subTest("received notifications"):
            self.assertEqual(result, [])

        with self.subTest("ews_source.open_session is called"):
            open_session_mock.assert_called_once()

        with self.subTest("mailbox filter called with sender__in"):
            session_mock.inbox.__truediv__.assert_called_once_with("circuit-notifications")
            session_mock.inbox.filter.assert_any_call(sender__in=[])

        with self.subTest("log_debug called with mailbox.count"):
            job_mock.logger.debug.assert_any_call(f"Fetched 0 emails from {ews_source.name} source.")

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.ExchangeWebService.get_provider_type_from_email")
    @patch("nautobot_circuit_maintenance.handle_notifications.sources.ExchangeWebService.open_session")
    def test_receive_notifications__leaves_out_unknown_senders(self, _, provider_type_mock):
        """Items from unknown senders, or that can't be read, don't stop the rest."""
        job_mock = MockedJob()
        provider_type_mock.side_effect = lambda sender: "NSP" if sender == "noc@nsp" else None

        ews_source = self._get_ews_source_instance()
        ews_source.session = self._get_session(
            self._get_item(sender=None),
            exchangelib.errors.ErrorItemCorrupt("corrupt"),
            self._get_item(mime_content=None),
            self._get_item(subject=None),
            self._get_item(sender="unknown@nsp"),
            self._get_item(),
        )
        result = ews_source.receive_notifications(job_mock)

        self.assertEqual([notification.sender for notification in result], ["noc@nsp", "noc@nsp"])
        self.assertEqual([notification.subject for notification in result], ["(no subject)", "subject"])
        assert_called_with_substring(job_mock.logger.error, f"Skipping email 'msg_id' from {ews_source.name}")
        job_mock.logger.debug.assert_called_with(f"Raw notifications created 2 from {ews_source.name}.")

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.ExchangeWebService.get_provider_type_from_email")
    def test_get_notification_from_item__uppercase_sender(self, provider_type_mock):
        """The Provider emails are stored in lowercase, so the sender is converted before looking for its Provider."""
        provider_type_mock.return_value = "NSP"
        notification = self._get_ews_source_instance().get_notification_from_item(
            MockedJob(), self._get_item(sender="NOC@nsp")
        )

        provider_type_mock.assert_called_once_with("noc@nsp")
        self.assertEqual(notification.sender, "noc@nsp")

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.ExchangeWebService.open_session")
    def test_receive_notifications__with_since_timestamp(self, open_session_mock):
        """Test EWS receive_notifications method."""
        job_mock = MockedJob()
        since_timestamp = datetime.datetime(2021, 9, 20, 17, 49, 50, 0)
        session_mock = self._get_session()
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
        item = self._get_item()
        provider_type_mock.return_value = "NSP"

        ews_source = self._get_ews_source_instance()
        result = ews_source.get_notification_from_item(job_mock, item)

        with self.subTest("check result"):
            expected = MaintenanceNotification(
                source=ews_source,
                sender="noc@nsp",
                subject=item.subject,
                provider_type=provider_type_mock.return_value,
                raw_payload=item.mime_content,
                date=str(item.datetime_created),
                msg_id=item.id,
            )
            self.assertEqual(result, expected)

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.ExchangeWebService.get_provider_type_from_email")
    def test_get_notification_from_item__without_provider_type(self, provider_type_mock):
        """Test EWS get_notification_from_item method."""
        job_mock = MockedJob()
        item = self._get_item()
        provider_type_mock.return_value = None

        ews_source = self._get_ews_source_instance()
        result = ews_source.get_notification_from_item(job_mock, item)

        with self.subTest("check result is None"):
            self.assertEqual(result, None)

        with self.subTest("logger.warning called with message"):
            job_mock.logger.warning.assert_called_once_with(
                "Not possible to determine the provider_type for noc@nsp",
                extra={"object": "noc@nsp"},
            )
