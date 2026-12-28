"""Access-control and behaviour tests for the Google OAuth authorization views."""

import copy
import json
import os
import tempfile
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages import ERROR, get_messages
from django.test import override_settings
from django.urls import reverse
from google.oauth2.credentials import Credentials
from nautobot.apps.testing import TestCase
from nautobot.extras.models import ObjectChange
from nautobot.users.models import ObjectPermission

from nautobot_circuit_maintenance.handle_notifications.sources import RedirectAuthorize
from nautobot_circuit_maintenance.models import NotificationSource

SOURCE_NAME = "gmail oauth source"
ORIGINAL_TOKEN = "original-operator-token"
NEW_TOKEN = "newly-authorized-token"
GMAIL_READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


def token_endpoint_response():
    """A successful response from Google's token endpoint, as `requests_oauthlib` receives it."""
    response = MagicMock(status_code=200, headers={})
    response.text = json.dumps(
        {
            "access_token": NEW_TOKEN,
            "refresh_token": "new-refresh-token",
            "token_type": "Bearer",
            "expires_in": 3600,
            "scope": GMAIL_READONLY_SCOPE,
        }
    )
    return response


class GoogleOAuthViewsTest(TestCase):
    """The OAuth views must only let users who can change a Notification Source replace its credentials."""

    def setUp(self):
        super().setUp()
        handle, self.secrets_path = tempfile.mkstemp(suffix=".json")
        with os.fdopen(handle, "w") as secrets_file:
            json.dump(
                {
                    "web": {
                        "client_id": "test-client-id",
                        "client_secret": "test-client-secret",
                        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                        "token_uri": "https://oauth2.googleapis.com/token",
                        "redirect_uris": [
                            "http://testserver/plugins/circuit-maintenance/source/google_oauth2callback/"
                        ],
                    }
                },
                secrets_file,
            )
        plugins_config = copy.deepcopy(settings.PLUGINS_CONFIG)
        plugins_config.setdefault("nautobot_circuit_maintenance", {})["notification_sources"] = [
            {
                "name": SOURCE_NAME,
                "account": "noc@example.com",
                "url": "https://accounts.google.com/o/oauth2/auth",
                "credentials_file": self.secrets_path,
            }
        ]
        settings_override = override_settings(PLUGINS_CONFIG=plugins_config)
        settings_override.enable()
        self.addCleanup(settings_override.disable)
        self.addCleanup(os.remove, self.secrets_path)
        # The test client talks plain HTTP; oauthlib refuses non-HTTPS callbacks unless this is set.
        environ_override = patch.dict(os.environ, {"OAUTHLIB_INSECURE_TRANSPORT": "1"})
        environ_override.start()
        self.addCleanup(environ_override.stop)

        self.source = NotificationSource.objects.create(name=SOURCE_NAME)
        self.source.token = ORIGINAL_TOKEN
        self.source.save()
        self.authorize_url = reverse(
            "plugins:nautobot_circuit_maintenance:google_authorize", kwargs={"name": SOURCE_NAME}
        )
        self.callback_url = reverse("plugins:nautobot_circuit_maintenance:google_oauth2callback")

    def _stored_access_token(self):
        """Return the access token stored on the source.

        `setUp` stores a plain string, and a completed flow stores Google `Credentials`, whose `token` attribute holds
        the access token.
        """
        self.source.refresh_from_db()
        stored = self.source.token
        if isinstance(stored, Credentials):
            return stored.token
        return stored

    def _callback(self, state=None, **params):
        """Call the callback with only the HTTP request to Google's token endpoint mocked.

        The real `state` check in `requests_oauthlib` runs. `state` defaults to the one stored by the authorize step.
        """
        if state is None:
            state = self.client.session.get("state", "no-flow-started")
        query = {"state": state, "code": "test-code", **params}
        with patch("requests_oauthlib.OAuth2Session.request", return_value=token_endpoint_response()):
            return self.client.get(self.callback_url, query)

    def _assert_login_redirect(self, response):
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("login")), response.url)

    def _assert_no_flow_in_session(self):
        for key in ("SOURCE_NAME", "CLIENT_SECRETS_FILE", "SCOPES", "state"):
            self.assertNotIn(key, self.client.session)

    def test_authorize_requires_login(self):
        self.client.logout()
        self._assert_login_redirect(self.client.get(self.authorize_url))
        self._assert_no_flow_in_session()

    def test_callback_requires_login(self):
        self.client.logout()
        self._assert_login_redirect(self._callback())
        self.assertEqual(self._stored_access_token(), ORIGINAL_TOKEN)

    def test_authorize_without_permission_returns_404(self):
        self.assertHttpStatus(self.client.get(self.authorize_url), 404)
        self._assert_no_flow_in_session()

    def test_authorize_with_view_only_permission_returns_404(self):
        self.add_permissions("nautobot_circuit_maintenance.view_notificationsource")
        self.assertHttpStatus(self.client.get(self.authorize_url), 404)
        self._assert_no_flow_in_session()

    def test_authorize_unknown_source_returns_404(self):
        self.add_permissions("nautobot_circuit_maintenance.change_notificationsource")
        url = reverse("plugins:nautobot_circuit_maintenance:google_authorize", kwargs={"name": "no such source"})
        self.assertHttpStatus(self.client.get(url), 404)

    def test_authorize_other_kind_of_source_returns_404(self):
        """Only a source with Google OAuth credentials has an authorization flow."""
        self.add_permissions("nautobot_circuit_maintenance.change_notificationsource")
        config = settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"]["notification_sources"][0]
        config.update({"url": "imap://localhost", "secret": "a"})
        self.assertHttpStatus(self.client.get(self.authorize_url), 404)
        self._assert_no_flow_in_session()

    def test_permission_constrained_to_another_source(self):
        """`change` permission on a different Notification Source does not allow linking this one."""
        self.add_permissions("nautobot_circuit_maintenance.change_notificationsource")
        self.client.get(self.authorize_url)
        state = self.client.session["state"]

        ObjectPermission.objects.filter(users=self.user).delete()
        constrained = ObjectPermission.objects.create(
            name="Change another source only", actions=["change"], constraints={"name": "another source"}
        )
        constrained.object_types.add(ContentType.objects.get_for_model(NotificationSource))
        constrained.users.add(self.user)

        self.assertHttpStatus(self.client.get(self.authorize_url), 404)
        self.assertHttpStatus(self._callback(state=state), 404)
        self.assertEqual(self._stored_access_token(), ORIGINAL_TOKEN)

    def test_full_flow_with_change_permission(self):
        """A user who can change the source is sent to Google, and the callback stores the new credentials."""
        self.add_permissions("nautobot_circuit_maintenance.change_notificationsource")

        response = self.client.get(self.authorize_url)
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith("https://accounts.google.com/"), response.url)
        self.assertEqual(self.client.session["SOURCE_NAME"], SOURCE_NAME)

        response = self._callback()
        self.assertRedirects(
            response,
            reverse("plugins:nautobot_circuit_maintenance:notificationsource_validate", kwargs={"pk": self.source.pk}),
            fetch_redirect_response=False,
        )
        self.assertEqual(self._stored_access_token(), NEW_TOKEN)
        self._assert_no_flow_in_session()
        # The save is change-logged with the callback view as context, which operators can use to detect tampering.
        self.assertTrue(
            ObjectChange.objects.filter(
                changed_object_id=self.source.pk, change_context_detail__icontains="google_oauth2callback"
            ).exists()
        )

    def test_callback_rejects_mismatched_state(self):
        self.add_permissions("nautobot_circuit_maintenance.change_notificationsource")
        self.client.get(self.authorize_url)

        response = self._callback(state="forged-state")
        self.assertRedirects(response, self.source.get_absolute_url(), fetch_redirect_response=False)
        self.assertIn(ERROR, [message.level for message in get_messages(response.wsgi_request)])
        self.assertEqual(self._stored_access_token(), ORIGINAL_TOKEN)

    def test_callback_handles_denied_consent(self):
        """Cancelling on Google's consent page reports an error instead of failing with a 500."""
        self.add_permissions("nautobot_circuit_maintenance.change_notificationsource")
        self.client.get(self.authorize_url)
        state = self.client.session["state"]

        with patch("requests_oauthlib.OAuth2Session.request") as token_request:
            response = self.client.get(self.callback_url, {"state": state, "error": "access_denied"})
        token_request.assert_not_called()
        self.assertRedirects(response, self.source.get_absolute_url(), fetch_redirect_response=False)
        self.assertIn(ERROR, [message.level for message in get_messages(response.wsgi_request)])
        self.assertEqual(self._stored_access_token(), ORIGINAL_TOKEN)

    def test_callback_rechecks_permission(self):
        """Losing `change` permission between the two steps blocks the save."""
        self.add_permissions("nautobot_circuit_maintenance.change_notificationsource")
        self.client.get(self.authorize_url)
        state = self.client.session["state"]
        ObjectPermission.objects.filter(users=self.user).delete()

        self.assertHttpStatus(self._callback(state=state), 404)
        self.assertEqual(self._stored_access_token(), ORIGINAL_TOKEN)

    def test_callback_without_started_flow(self):
        """Hitting the callback directly reports an error instead of failing with a 500."""
        self.add_permissions("nautobot_circuit_maintenance.change_notificationsource")

        response = self._callback()
        self.assertRedirects(
            response,
            reverse("plugins:nautobot_circuit_maintenance:notificationsource_list"),
            fetch_redirect_response=False,
        )
        self.assertIn(ERROR, [message.level for message in get_messages(response.wsgi_request)])
        self.assertEqual(self._stored_access_token(), ORIGINAL_TOKEN)

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.GmailAPIOauth.test_authentication")
    def test_validate_requires_change_permission(self, mock_test_authentication):
        """View-only users cannot run Validate, which can refresh, clear or replace the stored token."""
        self.add_permissions("nautobot_circuit_maintenance.view_notificationsource")
        url = reverse("plugins:nautobot_circuit_maintenance:notificationsource_validate", kwargs={"pk": self.source.pk})

        self.assertHttpStatus(self.client.get(url), 403)
        mock_test_authentication.assert_not_called()
        self.assertEqual(self._stored_access_token(), ORIGINAL_TOKEN)
        self._assert_no_flow_in_session()

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.GmailAPIOauth.test_authentication")
    def test_validate_with_change_permission_starts_flow(self, mock_test_authentication):
        mock_test_authentication.side_effect = RedirectAuthorize(url_name="google_authorize", source_name=SOURCE_NAME)
        self.add_permissions(
            "nautobot_circuit_maintenance.view_notificationsource",
            "nautobot_circuit_maintenance.change_notificationsource",
        )

        url = reverse("plugins:nautobot_circuit_maintenance:notificationsource_validate", kwargs={"pk": self.source.pk})
        self.assertRedirects(self.client.get(url), self.authorize_url, fetch_redirect_response=False)
