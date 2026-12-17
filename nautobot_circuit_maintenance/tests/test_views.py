# TBD: Review skipped tests
# pylint: disable=duplicate-code,too-many-public-methods
"""Test for Circuit Maintenace Views."""

from datetime import datetime, timezone
from unittest import skip
from unittest.mock import patch

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.contrib.messages import ERROR, SUCCESS, get_messages
from django.urls import reverse
from nautobot.apps.testing import TestCase
from nautobot.circuits.models import Circuit, CircuitType, Provider
from nautobot.core.testing import ModelViewTestCase, ViewTestCases
from nautobot.extras.models import Status
from nautobot.users.models import ObjectPermission

from nautobot_circuit_maintenance.choices import NoteLevelChoices
from nautobot_circuit_maintenance.forms import NoteBulkEditForm
from nautobot_circuit_maintenance.handle_notifications.sources import RedirectAuthorize
from nautobot_circuit_maintenance.models import (
    CircuitImpact,
    CircuitMaintenance,
    Note,
    NotificationSource,
    ParsedNotification,
    RawNotification,
)
from nautobot_circuit_maintenance.views import CircuitMaintenanceOverview, RawObjectFieldsPanel


class CircuitMaintenanceTest(ViewTestCases.PrimaryObjectViewTestCase):
    """View tests for CircuitMaintenance."""

    model = CircuitMaintenance

    def _get_base_url(self):
        return f"plugins:{self.model._meta.app_label}:{self.model._meta.model_name}_{{}}"

    def assertInstanceEqual(self, instance, data, api=False):  # pylint: disable=arguments-differ
        """Used to overwrite inbuilt function. Causing type issues for datetimepicker."""

    @skip("Not implemented yet.")
    def test_has_advanced_tab(self):
        pass

    @skip("Not implemented yet.")
    def test_get_object_notes(self):
        pass

    @skip("Issue https://github.com/nautobot/nautobot/issues/3419")
    def test_queryset_to_csv(self):
        pass

    def test_detail_shows_notifying_provider(self):
        """The detail page names the Provider whose notification produced the maintenance."""
        maintenance = CircuitMaintenance.objects.first()
        provider = Provider.objects.create(name="Acme Telecom")
        raw_notification = RawNotification.objects.create(
            subject="Planned work",
            provider=provider,
            sender="noc@example.com",
            source=NotificationSource.objects.create(name="notifying-provider-source"),
            raw=b"Planned work",
            stamp=datetime.now(timezone.utc),
            parsed=True,
        )
        ParsedNotification.objects.create(maintenance=maintenance, raw_notification=raw_notification, json={})
        self.add_permissions("nautobot_circuit_maintenance.view_circuitmaintenance", "circuits.view_provider")

        response = self.client.get(maintenance.get_absolute_url())

        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        self.assertIn("Notifying Provider", content)
        self.assertIn(provider.get_absolute_url(), content)

    @classmethod
    def setUpTestData(cls):
        """Setup environment for testing."""
        CircuitMaintenance.objects.create(
            name="UT-TEST-1",
            start_time="2020-10-04T10:00:00Z",
            end_time="2020-10-04 12:00:00Z",
            status="TENTATIVE",
        )
        CircuitMaintenance.objects.create(
            name="UT-TEST-2",
            start_time="2020-10-05T10:00:00Z",
            end_time="2020-10-05 12:00:00Z",
            status="TENTATIVE",
        )
        CircuitMaintenance.objects.create(
            name="UT-TEST-3",
            start_time="2020-10-06 10:00:00Z",
            end_time="2020-10-06 12:00:00Z",
            status="TENTATIVE",
        )

        cls.form_data = {
            "name": "UT-TEST-10",
            "start_time": "2020-10-06 10:00:00Z",
            "end_time": "2020-10-06 12:00:00Z",
            "description": "TEST 0 descr",
            "status": "TENTATIVE",
        }

        cls.csv_data = (
            "name,start_time,end_time,description,status",
            "UT-TEST-20,2020-10-06T10:00:00Z,2020-10-06T12:00:00Z,TEST 20 descr,TENTATIVE",
            "UT-TEST-21,2020-10-06T10:00:00Z,2020-10-06T12:00:00Z,TEST 21 descr,TENTATIVE",
            "UT-TEST-22,2020-10-06T10:00:00Z,2020-10-06T12:00:00Z,TEST 22 descr,TENTATIVE",
        )

        cls.bulk_edit_data = {
            "status": "CANCELLED",
        }


class CircuitImpactTest(ViewTestCases.OrganizationalObjectViewTestCase):
    """View tests for CircuitImpact."""

    model = CircuitImpact

    def _get_base_url(self):
        return f"plugins:{self.model._meta.app_label}:{self.model._meta.model_name}_{{}}"

    def assertInstanceEqual(self, instance, data, api=False):  # pylint: disable=arguments-differ
        """Used to overwrite inbuilt function. Causing type issues for datetimepicker."""

    @skip("Not implemented yet.")
    def test_has_advanced_tab(self):
        pass

    @skip("Not implemented yet.")
    def test_get_object_notes(self):
        pass

    @skip("Not implemented yet.")
    def test_list_objects_unknown_filter_no_strict_filtering(self):
        pass

    @skip("Not implemented yet.")
    def test_list_objects_unknown_filter_strict_filtering(self):
        pass

    @classmethod
    def setUpTestData(cls):
        """Setup environment for testing."""
        providers = Provider.objects.bulk_create(
            (
                Provider(name="Provider 3"),
                Provider(name="Provider 4"),
            )
        )

        circuit_types = CircuitType.objects.bulk_create(
            (
                CircuitType(name="Circuit Type 3"),
                CircuitType(name="Circuit Type 4"),
            )
        )

        status = Status.objects.get(name="Active")

        circuits = Circuit.objects.bulk_create(
            (
                Circuit(cid="Circuit 4", provider=providers[0], circuit_type=circuit_types[0], status=status),
                Circuit(cid="Circuit 5", provider=providers[1], circuit_type=circuit_types[1], status=status),
                Circuit(cid="Circuit 6", provider=providers[1], circuit_type=circuit_types[0], status=status),
                Circuit(cid="Circuit 7", provider=providers[1], circuit_type=circuit_types[0], status=status),
                Circuit(cid="Circuit 8", provider=providers[1], circuit_type=circuit_types[0], status=status),
            )
        )

        maintenances = CircuitMaintenance.objects.bulk_create(
            (
                CircuitMaintenance(
                    name="UT-TEST-3", start_time="2020-10-04 10:00:00Z", end_time="2020-10-04 12:00:00Z"
                ),
                CircuitMaintenance(
                    name="UT-TEST-4", start_time="2020-10-05 10:00:00Z", end_time="2020-10-05 12:00:00Z"
                ),
            )
        )

        cls.maintenance = maintenances[0]
        cls.circuit = circuits[0]
        CircuitImpact.objects.bulk_create(
            (
                CircuitImpact(maintenance=maintenances[0], circuit=circuits[0]),
                CircuitImpact(maintenance=maintenances[1], circuit=circuits[0]),
                CircuitImpact(maintenance=maintenances[1], circuit=circuits[-1]),
            )
        )

        cls.form_data = {
            "maintenance": maintenances[0],
            "circuit": circuits[1],
            "impact": "NO-IMPACT",
        }

        cls.csv_data = (
            "maintenance,circuit,impact",
            f"{maintenances[0].name},{circuits[2].composite_key},NO-IMPACT",
            f"{maintenances[0].name},{circuits[3].composite_key},OUTAGE",
            f"{maintenances[0].name},{circuits[4].composite_key},DEGRADED",
        )

        cls.bulk_edit_data = {
            "impact": "OUTAGE",
        }

    def test_maintenance_detail_links_circuits(self):
        """The Circuits panel on a maintenance links each circuit ID to the circuit itself."""
        self.add_permissions(
            "nautobot_circuit_maintenance.view_circuitmaintenance",
            "nautobot_circuit_maintenance.view_circuitimpact",
            "circuits.view_circuit",
        )
        response = self.client.get(self.maintenance.get_absolute_url())
        self.assertContains(response, f'<a href="{self.circuit.get_absolute_url()}">{self.circuit.cid}</a>', html=True)

    def test_list_objects_shows_maintenance(self):
        """The Circuit Impact list view includes the maintenance each impact belongs to."""
        self.add_permissions("nautobot_circuit_maintenance.view_circuitimpact")
        # The list page loads its table rows in a follow-up HTMX request.
        response = self.client.get(self._get_url("list"), headers={"HX-Request": "true"})
        self.assertContains(response, self.maintenance.get_absolute_url())

    def test_list_objects_with_constrained_permission(self):
        """TODO: fix because it's checking the get_absolute_url() in a wrong page."""


class NoteTest(ViewTestCases.OrganizationalObjectViewTestCase):
    """View tests for Note."""

    model = Note

    def _get_base_url(self):
        return f"plugins:{self.model._meta.app_label}:{self.model._meta.model_name}_{{}}"

    def assertInstanceEqual(self, instance, data, api=False):  # pylint: disable=arguments-differ
        """Used to overwrite inbuilt function. Causing type issues for datetimepicker."""

    @skip("Not implemented yet.")
    def test_has_advanced_tab(self):
        pass

    @skip("Not implemented yet.")
    def test_get_object_anonymous(self):
        pass

    @skip("Not Implemented")
    def test_list_objects_unknown_filter_no_strict_filtering(self):
        pass

    @skip("Not Implemented")
    def test_list_objects_unknown_filter_strict_filtering(self):
        pass

    @skip("Not Implemented")
    def test_get_object_notes(self):
        pass

    @skip("Issue https://github.com/nautobot/nautobot/issues/3419")
    def test_queryset_to_csv(self):
        pass

    @classmethod
    def setUpTestData(cls):
        """Setup environment for testing."""

        maintenance = CircuitMaintenance.objects.create(
            name="UT-TEST-1", start_time="2020-10-04 10:00:00Z", end_time="2020-10-04 12:00:00Z"
        )

        Note.objects.create(maintenance=maintenance, title="Note 0", comment="comment 0")
        Note.objects.create(maintenance=maintenance, title="Note 1", comment="comment 1")
        Note.objects.create(maintenance=maintenance, title="Note 2", comment="comment 2")

        cls.form_data = {"maintenance": maintenance, "title": "Note 3", "level": "INFO", "comment": "comment 3"}

        cls.csv_data = (
            "maintenance,title,level,comment",
            f"{maintenance.name},Note 4,INFO,comment 4",
            f"{maintenance.name},Note 5,INFO,comment 5",
        )

        cls.bulk_edit_data = {"level": "WARNING"}

    def test_list_objects_with_constrained_permission(self):
        """TODO: fix because it's checking the get_absolute_url() in a wrong page."""

    def test_bulk_edit_form_accepts_level_only(self):
        """Bulk editing only `level` validates without supplying `title` or `comment`."""
        data = {"pk": list(Note.objects.values_list("pk", flat=True)), "level": NoteLevelChoices.WARNING}
        form = NoteBulkEditForm(Note, data)
        self.assertTrue(form.is_valid(), form.errors)

    def test_bulk_edit_form_level_is_choice(self):
        """The bulk-edit `level` field only accepts `NoteLevelChoices` values."""
        data = {"pk": list(Note.objects.values_list("pk", flat=True)), "level": "NOT-A-LEVEL"}
        form = NoteBulkEditForm(Note, data)
        self.assertFalse(form.is_valid())
        self.assertIn("level", form.errors)

    def test_bulk_edit_form_only_nulls_blankable_fields(self):
        """Every "Set null" field must allow a blank value, or the bulk-edit job fails on `full_clean()`."""
        form = NoteBulkEditForm(Note, {"pk": list(Note.objects.values_list("pk", flat=True))})
        for field_name in form.nullable_fields:
            model_field = Note._meta.get_field(field_name)
            with self.subTest(field=field_name):
                self.assertTrue(model_field.null or model_field.blank)
        self.assertNotIn("level", form.nullable_fields)


class NotificationSourceTest(
    ViewTestCases.GetObjectViewTestCase,
    ViewTestCases.GetObjectChangelogViewTestCase,
    # ViewTestCases.CreateObjectViewTestCase,
    ViewTestCases.EditObjectViewTestCase,
    # ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    # ViewTestCases.BulkImportObjectsViewTestCase,
    # ViewTestCases.BulkDeleteObjectsViewTestCase,
):
    """View tests for NotificationSource."""

    model = NotificationSource
    # Validate needs `change`; it then redirects to the detail page, which needs `view`.
    custom_action_required_permissions = {
        "validate": [
            "nautobot_circuit_maintenance.view_notificationsource",
            "nautobot_circuit_maintenance.change_notificationsource",
        ],
    }

    def _get_base_url(self):
        return f"plugins:{self.model._meta.app_label}:{self.model._meta.model_name}_{{}}"

    def assertInstanceEqual(self, instance, data, api=False):  # pylint: disable=arguments-differ
        """Used to overwrite inbuilt function. Causing type issues for datetimepicker."""

    @skip("Not implemented yet.")
    def test_has_advanced_tab(self):
        pass

    @skip("Not implemented yet.")
    def test_get_object_anonymous(self):
        pass

    @classmethod
    def setUpTestData(cls):
        """Setup environment for testing."""
        providers = Provider.objects.bulk_create(
            (
                Provider(name="Provider 3"),
                Provider(name="Provider 4"),
            )
        )

        notificationsource_1 = NotificationSource.objects.create(name="whatever 1")
        notificationsource_2 = NotificationSource.objects.create(name="whatever 2")

        notificationsource_1.providers.set(providers)
        notificationsource_2.providers.set(providers)

        cls.form_data = {
            "name": "whatever 3",
            "providers": providers,
        }

        cls.csv_data = (
            "name",
            "whatever 4",
            "whatever 5",
        )

        cls.SOURCE_1 = {
            "name": "example",
            "account": "me@example.com",
            "secret": "supersecret",
            "url": "imap://example.com",
        }
        settings.PLUGINS_CONFIG = {"nautobot_circuit_maintenance": {"notification_sources": [cls.SOURCE_1.copy()]}}
        NotificationSource.objects.create(name=cls.SOURCE_1["name"])

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.IMAP.test_authentication")
    def test_validate_view_ok(self, mock_test_authentication):
        """Test for custom NotificationSourceValidate view."""
        mock_test_authentication.return_value = True, "Test OK"

        # Adding test to user to run Validate
        obj_perm = ObjectPermission(name="Test permission", actions=["view", "change"])
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))
        source = NotificationSource.objects.get(name=self.SOURCE_1["name"])
        response = self.client.get(
            reverse(
                "plugins:nautobot_circuit_maintenance:notificationsource_validate",
                kwargs={"pk": source.pk},
            ),
            follow=True,
        )
        self.assertRedirects(response, source.get_absolute_url())
        self.assertContains(response, "SUCCESS: Test OK", status_code=200)

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.IMAP.test_authentication")
    def test_validate_view_ko(self, mock_test_authentication):
        """Test for custom NotificationSourceValidate view."""
        mock_test_authentication.return_value = False, "Some error"

        # Adding test to user to run Validate
        obj_perm = ObjectPermission(name="Test permission", actions=["view", "change"])
        obj_perm.save()
        obj_perm.users.add(self.user)
        obj_perm.object_types.add(ContentType.objects.get_for_model(self.model))
        source = NotificationSource.objects.get(name=self.SOURCE_1["name"])

        response = self.client.get(
            reverse(
                "plugins:nautobot_circuit_maintenance:notificationsource_validate",
                kwargs={"pk": source.pk},
            ),
            follow=True,
        )
        self.assertRedirects(response, source.get_absolute_url())
        self.assertContains(response, "FAILED: Some error", status_code=200)

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.IMAP.test_authentication")
    def test_validate_view_ignores_unsafe_return_url(self, mock_test_authentication):
        """An off-site `return_url` must not be followed; the validate view falls back to the detail page."""
        mock_test_authentication.return_value = True, "Test OK"
        self.add_permissions(
            "nautobot_circuit_maintenance.view_notificationsource",
            "nautobot_circuit_maintenance.change_notificationsource",
        )
        source = NotificationSource.objects.get(name=self.SOURCE_1["name"])

        url = reverse("plugins:nautobot_circuit_maintenance:notificationsource_validate", kwargs={"pk": source.pk})
        for unsafe_url in ("https://evil.example.com/", "//evil.example.com/", "/\\evil.example.com"):
            with self.subTest(return_url=unsafe_url):
                response = self.client.get(url, {"return_url": unsafe_url})
                self.assertRedirects(response, source.get_absolute_url(), fetch_redirect_response=False)

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.IMAP.test_authentication")
    def test_validate_view_follows_safe_return_url(self, mock_test_authentication):
        """A same-host `return_url` is followed, and the result is queued as a flash message."""
        mock_test_authentication.return_value = True, "Test OK"
        self.add_permissions(
            "nautobot_circuit_maintenance.view_notificationsource",
            "nautobot_circuit_maintenance.change_notificationsource",
        )
        source = NotificationSource.objects.get(name=self.SOURCE_1["name"])
        list_url = reverse("plugins:nautobot_circuit_maintenance:notificationsource_list")

        url = reverse("plugins:nautobot_circuit_maintenance:notificationsource_validate", kwargs={"pk": source.pk})
        response = self.client.get(url, {"return_url": list_url})
        self.assertRedirects(response, list_url, fetch_redirect_response=False)
        # Asserted on the message store rather than the rendered page: list views deliver flash messages
        # through a follow-up htmx table request, which the test client does not make.
        self.assertIn(
            (SUCCESS, "SUCCESS: Test OK"),
            [(message.level, str(message)) for message in get_messages(response.wsgi_request)],
        )

    def test_validate_view_unconfigured_source(self):
        """A source missing from the plugin configuration reports a FAILED message on the detail page."""
        self.add_permissions(
            "nautobot_circuit_maintenance.view_notificationsource",
            "nautobot_circuit_maintenance.change_notificationsource",
        )
        source = NotificationSource.objects.get(name="whatever 1")
        url = reverse("plugins:nautobot_circuit_maintenance:notificationsource_validate", kwargs={"pk": source.pk})
        expected_message = "FAILED: Name whatever 1 not found in PLUGINS_CONFIG."

        response = self.client.get(url)
        self.assertRedirects(response, source.get_absolute_url(), fetch_redirect_response=False)
        self.assertIn(
            (ERROR, expected_message),
            [(message.level, str(message)) for message in get_messages(response.wsgi_request)],
        )

        response = self.client.get(url, follow=True)
        self.assertContains(response, expected_message, status_code=200)

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.IMAP.test_authentication")
    def test_validate_view_redirect_authorize(self, mock_test_authentication):
        """A source that raises `RedirectAuthorize` is redirected to the named OAuth authorization view."""
        source = NotificationSource.objects.get(name=self.SOURCE_1["name"])
        mock_test_authentication.side_effect = RedirectAuthorize(url_name="google_authorize", source_name=source.name)
        self.add_permissions(
            "nautobot_circuit_maintenance.view_notificationsource",
            "nautobot_circuit_maintenance.change_notificationsource",
        )

        response = self.client.get(
            reverse("plugins:nautobot_circuit_maintenance:notificationsource_validate", kwargs={"pk": source.pk})
        )
        self.assertRedirects(
            response,
            reverse("plugins:nautobot_circuit_maintenance:google_authorize", kwargs={"name": source.name}),
            fetch_redirect_response=False,
        )

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.IMAP.test_authentication")
    def test_validate_view_redirect_authorize_unresolvable(self, mock_test_authentication):
        """A `RedirectAuthorize` naming an unknown URL reports a FAILED message instead of erroring."""
        source = NotificationSource.objects.get(name=self.SOURCE_1["name"])
        mock_test_authentication.side_effect = RedirectAuthorize(url_name="no_such_view", source_name=source.name)
        self.add_permissions(
            "nautobot_circuit_maintenance.view_notificationsource",
            "nautobot_circuit_maintenance.change_notificationsource",
        )

        response = self.client.get(
            reverse("plugins:nautobot_circuit_maintenance:notificationsource_validate", kwargs={"pk": source.pk}),
            follow=True,
        )
        self.assertRedirects(response, source.get_absolute_url())
        self.assertContains(
            response, "FAILED: Redirect required but target URL could not be resolved.", status_code=200
        )

    def test_detail_view_renders_source_details(self):
        """The detail view shows the source type, account and providers; Validate Authentication needs `change`."""
        self.add_permissions("nautobot_circuit_maintenance.view_notificationsource")
        source = NotificationSource.objects.get(name=self.SOURCE_1["name"])
        source.providers.set(Provider.objects.filter(name="Provider 3"))

        # Providers are permission-restricted: without `circuits.view_provider` they are not listed.
        response = self.client.get(source.get_absolute_url())
        self.assertHttpStatus(response, 200)
        self.assertBodyContains(response, "No providers found")
        self.assertNotIn("Provider 3", response.content.decode(response.charset))

        self.add_permissions("circuits.view_provider")
        response = self.client.get(source.get_absolute_url())
        self.assertHttpStatus(response, 200)
        self.assertIsNotNone(response.context.get("object_detail_content"))
        self.assertEqual(
            response.context["source_details"],
            {"Type": "IMAP", "Account ID": self.SOURCE_1["account"], "Authentication Status": None},
        )
        # `hide_if_unset` drops the row entirely when the source initialized cleanly.
        self.assertNotIn("Authentication Status", response.content.decode(response.charset))
        self.assertBodyContains(response, self.SOURCE_1["account"])
        self.assertBodyContains(response, "Provider 3")
        validate_url = reverse(
            "plugins:nautobot_circuit_maintenance:notificationsource_validate", kwargs={"pk": source.pk}
        )
        self.assertNotIn(validate_url, response.content.decode(response.charset))

        self.add_permissions("nautobot_circuit_maintenance.change_notificationsource")
        response = self.client.get(source.get_absolute_url())
        self.assertBodyContains(response, "Validate Authentication")
        self.assertBodyContains(response, validate_url)

    def test_detail_view_reports_unconfigured_source(self):
        """A NotificationSource missing from the plugin configuration shows why it couldn't be initialized."""
        self.add_permissions("nautobot_circuit_maintenance.view_notificationsource")
        source = NotificationSource.objects.get(name="whatever 1")

        response = self.client.get(source.get_absolute_url())
        self.assertHttpStatus(response, 200)
        self.assertIn("Failed to initialize source", response.context["source_details"]["Authentication Status"])
        self.assertBodyContains(response, "Failed to initialize source")

    def test_list_objects_with_constrained_permission(self):
        """TODO: fix because it's checking the get_absolute_url() in a wrong page."""

    @patch("nautobot_circuit_maintenance.handle_notifications.sources.IMAP.test_authentication")
    def test_custom_actions(self, mock_test_authentication):  # pylint: disable=arguments-differ
        """Overload core test and mock the test_authentication function so we don't have to wait for it to time out."""
        mock_test_authentication.return_value = True, "Test OK"
        return super().test_custom_actions()


class RawObjectFieldsPanelTest(TestCase):
    """Tests for rendering the raw content of a RawNotification."""

    def test_render_raw(self):
        panel = RawObjectFieldsPanel(weight=100, fields=("raw",))
        cases = (
            ("bytes", b"hello", "<pre>hello</pre>"),
            ("memoryview", memoryview(b"hello"), "<pre>hello</pre>"),
            ("str", "hello", "<pre>hello</pre>"),
            ("None", None, "<pre></pre>"),
            ("unconvertible", object(), "<pre></pre>"),
        )
        for label, value, expected in cases:
            with self.subTest(label):
                self.assertEqual(panel.render_value("raw", value, {}), expected)

    def test_render_raw_invalid_utf8(self):
        """Undecodable content is rendered with replacement characters and a warning is logged."""
        panel = RawObjectFieldsPanel(weight=100, fields=("raw",))
        with self.assertLogs("nautobot_circuit_maintenance.views", level="WARNING"):
            rendered = panel.render_value("raw", b"caf\xe9", {})
        self.assertEqual(rendered, "<pre>caf\ufffd</pre>")


class RawNotificationTest(
    ViewTestCases.GetObjectViewTestCase,
    # ViewTestCases.GetObjectChangelogViewTestCase,
    # ViewTestCases.CreateObjectViewTestCase,
    # ViewTestCases.EditObjectViewTestCase,
    ViewTestCases.DeleteObjectViewTestCase,
    ViewTestCases.ListObjectsViewTestCase,
    # ViewTestCases.BulkImportObjectsViewTestCase,
    ViewTestCases.BulkDeleteObjectsViewTestCase,
):
    """View tests for RawNotification."""

    model = RawNotification

    def _get_base_url(self):
        return f"plugins:{self.model._meta.app_label}:{self.model._meta.model_name}_{{}}"

    def assertInstanceEqual(self, instance, data, api=False):  # pylint: disable=arguments-differ
        """Used to overwrite inbuilt function. Causing type issues for datetimepicker."""

    @classmethod
    def setUpTestData(cls):
        """Setup environment for testing."""
        providers = (
            Provider(name="Provider 3"),
            Provider(name="Provider 4"),
        )
        Provider.objects.bulk_create(providers)

        source = NotificationSource.objects.create(name="whatever 1")

        RawNotification.objects.create(
            subject="whatever",
            provider=providers[0],
            sender="whatever",
            source=source,
            raw=b"whatever 1",
            stamp=datetime.now(timezone.utc),
        )

        RawNotification.objects.create(
            subject="whatever",
            provider=providers[1],
            source=source,
            raw=b"whatever 2",
            stamp=datetime.now(timezone.utc),
        )

        RawNotification.objects.create(
            subject="whatever",
            provider=providers[1],
            source=source,
            raw=b"whatever 2",
            stamp=datetime.now(timezone.utc),
        )

    def test_list_objects_with_constrained_permission(self):
        """TODO: fix because it's checking the get_absolute_url() in a wrong page."""

    def test_detail_links_parsed_notification_and_maintenance(self):
        """The detail page links to the parsed notification and the maintenance it produced."""
        raw_notification = RawNotification.objects.first()
        raw_notification.parsed = True
        raw_notification.save()
        maintenance = CircuitMaintenance.objects.create(
            name="UID-RAW-LINK", start_time="2026-01-01T00:00:00Z", end_time="2026-01-02T00:00:00Z"
        )
        parsed_notification = ParsedNotification.objects.create(
            maintenance=maintenance, raw_notification=raw_notification, json={}
        )
        self.add_permissions(
            "nautobot_circuit_maintenance.view_rawnotification",
            "nautobot_circuit_maintenance.view_parsednotification",
            "nautobot_circuit_maintenance.view_circuitmaintenance",
        )

        response = self.client.get(raw_notification.get_absolute_url())

        self.assertHttpStatus(response, 200)
        content = response.content.decode(response.charset)
        self.assertIn(parsed_notification.get_absolute_url(), content)
        self.assertIn(maintenance.get_absolute_url(), content)

    @skip("Not implemented yet.")
    def test_has_advanced_tab(self):
        pass

    @skip("Not implemented yet.")
    def test_get_object_anonymous(self):
        pass

    def test_get_object_without_provider(self):
        """A RawNotification whose Provider was deleted renders a placeholder instead of a broken link (#157)."""
        raw_notification = RawNotification.objects.create(
            subject="orphaned",
            provider=None,
            source=NotificationSource.objects.first(),
            raw=b"orphaned",
            stamp=datetime.now(timezone.utc),
        )
        self.add_permissions("nautobot_circuit_maintenance.view_rawnotification")

        response = self.client.get(raw_notification.get_absolute_url())

        self.assertHttpStatus(response, 200)
        self.assertNotIn('<a href="">None</a>', response.content.decode(response.charset))


class ParsedNotificationTest(
    ViewTestCases.GetObjectViewTestCase,
    # ViewTestCases.GetObjectChangelogViewTestCase,
    # ViewTestCases.CreateObjectViewTestCase,
    # ViewTestCases.EditObjectViewTestCase,
    # ViewTestCases.DeleteObjectViewTestCase,
    # ViewTestCases.ListObjectsViewTestCase,
    # ViewTestCases.BulkImportObjectsViewTestCase,
    # ViewTestCases.BulkDeleteObjectsViewTestCase,
):
    """View tests for ParsedNotification."""

    model = ParsedNotification

    def _get_base_url(self):
        return f"plugins:{self.model._meta.app_label}:{self.model._meta.model_name}_{{}}"

    def assertInstanceEqual(self, instance, data, api=False):  # pylint: disable=arguments-differ
        """Used to overwrite inbuilt function. Causing type issues for datetimepicker."""

    @classmethod
    def setUpTestData(cls):
        """Setup environment for testing."""
        providers = Provider.objects.bulk_create(
            (
                Provider(name="Provider 3"),
                Provider(name="Provider 4"),
            )
        )

        source = NotificationSource.objects.create(name="whatever 1")

        raw_notification = RawNotification.objects.create(
            subject="whatever subject 1",
            provider=providers[0],
            sender="whatever sender 1",
            source=source,
            raw=b"whatever raw 1",
            stamp=datetime.now(timezone.utc),
        )
        circuit_maintenance = CircuitMaintenance.objects.create(
            name="UT-TEST-1", start_time="2020-10-04 10:00:00Z", end_time="2020-10-04 12:00:00Z"
        )
        ParsedNotification.objects.create(maintenance=circuit_maintenance, raw_notification=raw_notification, json="{}")
        cls.circuit_maintenance = circuit_maintenance

        raw_notification_2 = RawNotification.objects.create(
            subject="whatever subject 2",
            provider=providers[0],
            sender="whatever sender 2",
            source=source,
            raw=b"whatever raw 2",
            stamp=datetime.now(timezone.utc),
        )
        circuit_maintenance_2 = CircuitMaintenance.objects.create(
            name="UT-TEST-2", start_time="2020-10-04 10:00:00Z", end_time="2020-10-04 12:00:00Z"
        )
        ParsedNotification.objects.create(
            maintenance=circuit_maintenance_2, raw_notification=raw_notification_2, json="{}"
        )

    @skip("Not implemented yet.")
    def test_has_advanced_tab(self):
        pass

    @skip("Not implemented yet.")
    def test_get_object_anonymous(self):
        pass

    def test_maintenance_detail_shows_notification_received(self):
        """The Notifications panel on a maintenance shows when each notification was received."""
        self.add_permissions(
            "nautobot_circuit_maintenance.view_circuitmaintenance",
            "nautobot_circuit_maintenance.view_parsednotification",
        )
        response = self.client.get(self.circuit_maintenance.get_absolute_url())
        self.assertContains(response, "Received")
        self.assertContains(response, "whatever subject 1")


class DashboardTest(ModelViewTestCase):
    """View tests for CircuitMaintenance Dashboard."""

    model = CircuitMaintenance

    def _get_base_url(self):
        return f"plugins:{self.model._meta.app_label}:{self.model._meta.model_name}_{{}}"

    def assertInstanceEqual(self, instance, data, api=False):  # pylint: disable=arguments-differ
        """Used to overwrite inbuilt function. Causing type issues for datetimepicker."""

    @classmethod
    def setUpTestData(cls):
        """Setup environment for testing."""
        cls.maintenances_before = []
        cls.maintenances_after = []
        cls.seven_days = []
        cls.thirty_days = []
        cls.year_days = []
        cls.test_date = datetime.strptime("2022-08-25", "%Y-%m-%d").date()
        circuit_maintenances_create_list = [
            {
                "name": "UT-TEST-1",
                "start_time": "2022-08-24 10:00:00Z",
                "end_time": "2022-08-24 12:00:00Z",
                "lists": ["maintenances_before", "7_days"],
            },
            {
                "name": "UT-TEST-4",
                "start_time": "2022-08-16 10:00:00Z",
                "end_time": "2022-08-16 12:00:00Z",
                "lists": ["maintenances_before", "30_days"],
            },
            {
                "name": "UT-TEST-2",
                "start_time": "2022-08-26 10:00:00Z",
                "end_time": "2022-08-26 12:00:00Z",
                "lists": ["maintenances_after"],
            },
            {
                "name": "UT-TEST-3",
                "start_time": "2022-08-27 10:00:00Z",
                "end_time": "2022-08-27 12:00:00Z",
                "lists": ["maintenances_after"],
            },
            {
                "name": "UT-TEST-5",
                "start_time": "2022-03-27 10:00:00Z",
                "end_time": "2022-03-27 12:00:00Z",
                "lists": ["maintenances_before", "365_days"],
            },
        ]

        for circuit_maintenance in circuit_maintenances_create_list:
            ckt_mnt = CircuitMaintenance.objects.create(
                name=circuit_maintenance["name"],
                start_time=circuit_maintenance["start_time"],
                end_time=circuit_maintenance["end_time"],
            )

            # Check for each list to append the maintenance test to
            print(circuit_maintenance["lists"])
            if "maintenances_before" in circuit_maintenance["lists"]:
                cls.maintenances_before.append(ckt_mnt)

            if "maintenances_after" in circuit_maintenance["lists"]:
                cls.maintenances_after.append(ckt_mnt)

            if "7_days" in circuit_maintenance["lists"]:
                cls.seven_days.append(ckt_mnt)
                cls.thirty_days.append(ckt_mnt)
                cls.year_days.append(ckt_mnt)

            if "30_days" in circuit_maintenance["lists"]:
                cls.thirty_days.append(ckt_mnt)
                cls.year_days.append(ckt_mnt)

            if "365_days" in circuit_maintenance["lists"]:
                cls.year_days.append(ckt_mnt)

    def test_get_maintenances_next_n_days(self):
        """Test get maintenances in the next n days."""
        test_object = CircuitMaintenanceOverview()

        self.assertListEqual(
            test_object.get_maintenances_next_n_days(start_date=self.test_date, n_days=7), self.maintenances_after
        )

    def test_get_maintenance_past_n_days(self):
        """Test get maintenances in the past n days."""
        test_object = CircuitMaintenanceOverview()

        self.assertListEqual(
            test_object.get_maintenance_past_n_days(start_date=self.test_date, n_days=-7), self.seven_days
        )

    def test_get_historical_matrix(self):
        """Test of _get_historical_matrix."""
        test_object = CircuitMaintenanceOverview()
        result = test_object._get_historical_matrix(start_date=self.test_date)  # pylint: disable=protected-access

        # Testing the length of the list items, the queryset will have these in a different order.
        self.assertEqual(len(result["past_7_days_maintenance"]), len(self.seven_days))
        self.assertEqual(len(result["past_30_days_maintenance"]), len(self.thirty_days))
        self.assertEqual(len(result["past_365_days_maintenance"]), len(self.year_days))

    def test_calculate_future_maintenances(self):
        test_object = CircuitMaintenanceOverview()
        result = test_object.calculate_future_maintenances(start_date=self.test_date)

        self.assertEqual(result, 2)

    def test_get_maintenances_per_month(self):
        test_object = CircuitMaintenanceOverview()
        expected_result = 5 / 6.0
        result = test_object.get_maintenances_per_month()

        self.assertEqual(expected_result, result)


class DashboardTestZeroMaintenances(ModelViewTestCase):
    """View tests for CircuitMaintenance Dashboard."""

    model = CircuitMaintenance

    def _get_base_url(self):
        return f"plugins:{self.model._meta.app_label}:{self.model._meta.model_name}_{{}}"

    def assertInstanceEqual(self, instance, data, api=False):  # pylint: disable=arguments-differ
        """Used to overwrite inbuilt function. Causing type issues for datetimepicker."""

    @classmethod
    def setUpTestData(cls):
        """Setup environment for testing."""
        cls.maintenances_before = []
        cls.maintenances_after = []
        cls.seven_days = []
        cls.thirty_days = []
        cls.year_days = []
        cls.test_date = datetime.strptime("2022-08-25", "%Y-%m-%d").date()

    def test_get_maintenances_next_n_days(self):
        """Test get maintenances in the next n days."""
        CircuitMaintenance.objects.all().delete()
        test_object = CircuitMaintenanceOverview()

        self.assertListEqual(
            test_object.get_maintenances_next_n_days(start_date=self.test_date, n_days=7), self.maintenances_after
        )

    def test_get_maintenance_past_n_days(self):
        """Test get maintenances in the past n days."""
        test_object = CircuitMaintenanceOverview()

        self.assertListEqual(
            test_object.get_maintenance_past_n_days(start_date=self.test_date, n_days=-7), self.seven_days
        )

    def test_get_historical_matrix(self):
        """Test of _get_historical_matrix."""
        test_object = CircuitMaintenanceOverview()
        result = test_object._get_historical_matrix(start_date=self.test_date)  # pylint: disable=protected-access

        # Testing the length of the list items, the queryset will have these in a different order.
        self.assertEqual(len(result["past_7_days_maintenance"]), len(self.seven_days))
        self.assertEqual(len(result["past_30_days_maintenance"]), len(self.thirty_days))
        self.assertEqual(len(result["past_365_days_maintenance"]), len(self.year_days))

    def test_calculate_future_maintenances(self):
        test_object = CircuitMaintenanceOverview()
        result = test_object.calculate_future_maintenances(start_date=self.test_date)

        self.assertEqual(result, 0)

    def test_get_maintenances_per_month(self):
        test_object = CircuitMaintenanceOverview()
        expected_result = 0
        result = test_object.get_maintenances_per_month()

        self.assertEqual(expected_result, result)
