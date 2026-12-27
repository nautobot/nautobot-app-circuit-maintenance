"""Tests for what the pages and the REST API respond with, beyond the generic view tests of Nautobot."""

import json
from datetime import datetime, timedelta, timezone

from django.urls import reverse
from nautobot.circuits.models import Provider
from nautobot.core.testing import APITestCase, TestCase

from nautobot_circuit_maintenance.models import (
    CircuitImpact,
    CircuitMaintenance,
    Note,
    NotificationSource,
    ParsedNotification,
    RawNotification,
)

from .utils import create_connected_circuit, override_app_settings


def create_maintenance(name, days=2, hours=1, circuits=()):
    """Create a maintenance that starts in a number of days, which can be negative."""
    start_time = datetime.now(timezone.utc) + timedelta(days=days)
    maintenance = CircuitMaintenance.objects.create(
        name=name, start_time=start_time, end_time=start_time + timedelta(hours=hours)
    )
    for circuit in circuits:
        CircuitImpact.objects.create(maintenance=maintenance, circuit=circuit)
    return maintenance


class DashboardResponseTest(TestCase):
    """What the dashboard shows."""

    url = reverse("plugins:nautobot_circuit_maintenance:circuitmaintenance_overview")

    def get_dashboard(self, **permission_options):
        """Return the dashboard of a user who can see maintenances."""
        self.add_permissions("nautobot_circuit_maintenance.view_circuitmaintenance", **permission_options)
        response = self.client.get(self.url)
        self.assertHttpStatus(response, 200)
        return response

    def assert_metrics(self, response, **metrics):
        """Check the values in the table of metrics."""
        for name, value in metrics.items():
            label = {
                "upcoming": "Upcoming Maintenances",
                "past_week": "Historical - 7 Day",
                "past_month": "Historical - 30 Days",
                "past_year": "Historical - 365 Days",
                "duration": "Average Duration of Maintenances",
                "future": "Future Maintenances",
                "per_month": "Average Number of Maintenances Per Month",
                "ratio": "Future Maintenance to Circuit Ratio",
            }[name]
            with self.subTest(metric=label):
                self.assertBodyContains(response, f"<tr><td>{label}</td><td>{value}</td></tr>", html=True)

    def test_anonymous_user_must_log_in(self):
        self.client.logout()
        self.assertRedirects(self.client.get(self.url), f"{reverse('login')}?next={self.url}")

    def test_permission_is_required(self):
        self.assertHttpStatus(self.client.get(self.url), 403)

    def test_without_maintenances(self):
        response = self.get_dashboard()
        self.assert_metrics(
            response,
            upcoming=0,
            past_week=0,
            past_month=0,
            past_year=0,
            duration="No maintenances found.",
            future=0,
            per_month=0,
            ratio=0,
        )

    def test_metrics(self):
        circuits = [create_connected_circuit(f"CID-{index}") for index in range(4)]
        create_maintenance("upcoming", days=3, hours=1, circuits=circuits[:2])
        create_maintenance("later", days=90, hours=2)
        create_maintenance("past week", days=-3, hours=3)
        create_maintenance("past month", days=-20, hours=4)
        create_maintenance("past year", days=-200, hours=5)

        self.assert_metrics(
            self.get_dashboard(),
            upcoming=1,
            past_week=1,
            past_month=2,
            past_year=3,
            duration="180.0 minutes",
            future=2,
            ratio=0.25,
        )

    def test_upcoming_circuits_and_devices(self):
        """Each upcoming circuit is listed with the locations and the devices at both of its ends."""
        circuit = create_connected_circuit("CID-1")
        circuit_without_z = create_connected_circuit("CID-2", sides="A")
        maintenance = create_maintenance("upcoming", circuits=[circuit, circuit_without_z])
        create_maintenance("later", days=90, circuits=[create_connected_circuit("CID-LATER")])
        start_time = maintenance.start_time.strftime("%Y-%m-%d %H:%M UTC")

        def link(instance):
            return f'<a href="{instance.get_absolute_url()}">{instance}</a>'

        response = self.get_dashboard()

        device_a, device_z, device_without_z = (
            termination.connected_endpoint.device
            for termination in (
                circuit.circuit_termination_a,
                circuit.circuit_termination_z,
                circuit_without_z.circuit_termination_a,
            )
        )
        for locations, row_circuit in (
            (f"{link(device_a.location)} | {link(device_z.location)}", circuit),
            (link(device_without_z.location), circuit_without_z),
        ):
            self.assertBodyContains(
                response,
                f"<tr><td>{link(row_circuit)}</td><td>{locations}</td><td>Active</td><td>{start_time}</td></tr>",
                html=True,
            )
        for device in (device_a, device_z, device_without_z):
            self.assertBodyContains(response, f"<tr><td>{link(device)}</td><td>{start_time}</td></tr>", html=True)
        self.assertNotIn("CID-LATER", response.content.decode())

    def test_number_of_days_is_configurable(self):
        override_app_settings(self, dashboard_n_days=5)
        create_maintenance("in range", days=3, circuits=[create_connected_circuit("CID-IN")])
        create_maintenance("out of range", days=10, circuits=[create_connected_circuit("CID-OUT")])

        response = self.get_dashboard()

        self.assertBodyContains(response, "Circuits With Maintenances in the Next 5 Days")
        self.assertBodyContains(response, "CID-IN")
        self.assertNotIn("CID-OUT", response.content.decode())

    def test_only_uses_maintenances_the_user_can_see(self):
        create_maintenance("visible", hours=1, circuits=[create_connected_circuit("CID-VISIBLE")])
        create_maintenance("visible too", hours=1)
        create_maintenance("hidden", days=2, hours=9, circuits=[create_connected_circuit("CID-HIDDEN")])
        create_maintenance("hidden too", days=-300, hours=9)

        response = self.get_dashboard(constraints={"name__startswith": "visible"})

        self.assertNotIn("CID-HIDDEN", response.content.decode())
        self.assert_metrics(response, upcoming=2, past_year=0, duration="60.0 minutes", future=2, per_month=2.0)


class MaintenanceResponseTest(TestCase):
    """What the pages about maintenances show."""

    def get_list(self, query_string=""):
        """Return the table of the list page, which the browser requests after the page itself."""
        self.add_permissions("nautobot_circuit_maintenance.view_circuitmaintenance")
        url = reverse("plugins:nautobot_circuit_maintenance:circuitmaintenance_list")
        response = self.client.get(url + query_string, HTTP_HX_REQUEST="true")
        self.assertHttpStatus(response, 200)
        return response

    def test_list_shows_each_provider_once(self):
        """A maintenance often affects several circuits of the same Provider."""
        providers = [Provider.objects.create(name=name) for name in ("Provider B", "Provider A")]
        circuits = [
            create_connected_circuit("CID-1", providers[0]),
            create_connected_circuit("CID-2", providers[0]),
            create_connected_circuit("CID-3", providers[1]),
        ]
        create_maintenance("maintenance", circuits=circuits)

        response = self.get_list()

        def links(*instances):
            return ", ".join(f'<a href="{instance.get_absolute_url()}">{instance}</a>' for instance in instances)

        self.assertBodyContains(response, f"<td>{links(providers[1], providers[0])}</td>", html=True)
        self.assertBodyContains(response, f"<td>{links(circuits[2], circuits[0], circuits[1])}</td>", html=True)

    def test_list_filtered_by_provider(self):
        """A maintenance with several matching circuits is listed once, and the others are not listed."""
        provider = Provider.objects.create(name="Provider A")
        create_maintenance(
            "matching", circuits=[create_connected_circuit(f"CID-{index}", provider) for index in range(2)]
        )
        create_maintenance("other", circuits=[create_connected_circuit("CID-OTHER")])

        response = self.get_list("?provider=Provider+A")

        self.assertBodyContains(response, ">matching</a>", count=1)
        self.assertNotIn("CID-OTHER", response.content.decode())

    def test_list_without_circuits(self):
        create_maintenance("without circuits")
        self.assertBodyContains(self.get_list(), ">without circuits</a>")

    def test_page_shows_related_objects(self):
        circuit = create_connected_circuit("CID-1")
        maintenance = create_maintenance("maintenance", circuits=[circuit])
        note = Note.objects.create(maintenance=maintenance, title="Call the NOC", comment="<b>Before</b> it starts")
        raw_notification = RawNotification.objects.create(
            subject="Planned work", raw=b"raw", provider=circuit.provider, stamp=datetime.now(timezone.utc), parsed=True
        )
        ParsedNotification.objects.create(
            maintenance=maintenance, raw_notification=raw_notification, json={"summary": "<i>Fiber</i>"}
        )
        self.add_permissions("nautobot_circuit_maintenance.view_circuitmaintenance")

        response = self.client.get(maintenance.get_absolute_url())

        for instance in (circuit, circuit.provider, note, raw_notification):
            self.assertBodyContains(response, f'<a href="{instance.get_absolute_url()}">{instance}</a>', html=True)
        for side in "AZ":
            self.assertBodyContains(response, f">CID-1 {side}</a>")
        self.assertBodyContains(response, "&lt;b&gt;Before&lt;/b&gt; it starts")
        self.assertBodyContains(response, "&lt;i&gt;Fiber&lt;/i&gt;")

    def test_page_shows_circuit_status(self):
        maintenance = create_maintenance("maintenance", circuits=[create_connected_circuit("CID-1")])
        self.add_permissions("nautobot_circuit_maintenance.view_circuitmaintenance")
        self.assertBodyContains(self.client.get(maintenance.get_absolute_url()), ">Active<")

    def test_run_job_button_opens_the_job(self):
        self.add_permissions("nautobot_circuit_maintenance.view_circuitmaintenance")
        response = self.client.get(reverse("plugins:nautobot_circuit_maintenance:circuitmaintenance_job"))
        job = "nautobot_circuit_maintenance.handle_notifications.handler.HandleCircuitMaintenanceNotifications"
        self.assertRedirects(
            response,
            reverse("extras:job_run_by_class_path", kwargs={"class_path": job}),
            fetch_redirect_response=False,
        )


class CircuitPageResponseTest(TestCase):
    """What the app adds to the page of a circuit."""

    @classmethod
    def setUpTestData(cls):
        """Create two circuits of different Providers with the same ID, which Nautobot allows."""
        cls.circuit = create_connected_circuit("CID-1")
        cls.other_circuit = create_connected_circuit("CID-1 ", Provider.objects.create(name="Other"), sides="")
        cls.other_circuit.cid = "CID-1"
        cls.other_circuit.save()

    def get_maintenances(self):
        """Return the names of the maintenances on the page, in the same order."""
        self.add_permissions("circuits.view_circuit")
        response = self.client.get(self.circuit.get_absolute_url())
        self.assertBodyContains(response, "<strong>Circuit Maintenances</strong>")
        content = response.content.decode()
        names = [
            name for name in CircuitMaintenance.objects.values_list("name", flat=True) if f">{name}</a>" in content
        ]
        return sorted(names, key=lambda name: content.index(f">{name}</a>"))

    def test_without_maintenances(self):
        self.assertEqual(self.get_maintenances(), [])

    def test_ignores_the_same_circuit_id_of_another_provider(self):
        create_maintenance("own maintenance", circuits=[self.circuit])
        create_maintenance("other maintenance", circuits=[self.other_circuit])
        self.assertEqual(self.get_maintenances(), ["own maintenance"])

    def test_shows_the_five_latest(self):
        """The upcoming maintenances matter more than the first ones that the circuit ever had."""
        for days in (-60, 10, -50, -40, -30, -20, -10):
            create_maintenance(f"maintenance {days}", days=days, circuits=[self.circuit])
        self.assertEqual(self.get_maintenances(), [f"maintenance {days}" for days in (10, -10, -20, -30, -40)])


class RawNotificationResponseTest(TestCase):
    """What the page of a raw notification shows for the content of the email."""

    def get_page(self, raw):
        """Return the page of a notification with this content."""
        raw_notification = RawNotification.objects.create(
            subject="Planned work", raw=raw, stamp=datetime.now(timezone.utc)
        )
        self.add_permissions("nautobot_circuit_maintenance.view_rawnotification")
        return self.client.get(raw_notification.get_absolute_url())

    def test_html_is_escaped(self):
        response = self.get_page(b"<script>alert('mail')</script>")
        self.assertBodyContains(response, "&lt;script&gt;alert(&#x27;mail&#x27;)&lt;/script&gt;")
        self.assertNotIn("<script>alert('mail')", response.content.decode())

    def test_undecodable_content(self):
        with self.assertLogs("nautobot_circuit_maintenance.views", "WARNING"):
            response = self.get_page(b"\xff\xfe")
        self.assertBodyContains(response, "Raw content was not able to be decoded with utf-8")


class APIResponseTest(APITestCase):
    """What the REST API responds with."""

    def get(self, name, query_string="", status_code=200, **kwargs):
        """Return the response of an endpoint of the app."""
        url = reverse(f"plugins-api:nautobot_circuit_maintenance-api:{name}", kwargs=kwargs or None)
        response = self.client.get(url + query_string, **self.header)
        self.assertHttpStatus(response, status_code)
        return response

    def test_authentication_is_required(self):
        url = reverse("plugins-api:nautobot_circuit_maintenance-api:circuitmaintenance-list")
        self.assertHttpStatus(self.client.get(url), 403)

    def test_permission_is_required(self):
        maintenance = create_maintenance("maintenance")
        self.get("circuitmaintenance-list", status_code=403)
        self.get("circuitmaintenance-detail", status_code=403, pk=maintenance.pk)

    def test_unknown_object(self):
        self.add_permissions("nautobot_circuit_maintenance.view_circuitmaintenance")
        note = Note.objects.create(maintenance=create_maintenance("maintenance"), title="note", comment="comment")
        self.get("circuitmaintenance-detail", status_code=404, pk=note.pk)

    def test_unknown_filter(self):
        self.add_permissions("nautobot_circuit_maintenance.view_circuitmaintenance")
        response = self.get("circuitmaintenance-list", "?unknown=1", status_code=400)
        self.assertEqual(response.json(), {"unknown": ["Unknown filter field"]})

    def test_pagination(self):
        """The pages have every maintenance once, in the order of the start time."""
        self.add_permissions("nautobot_circuit_maintenance.view_circuitmaintenance")
        for days in (3, 1, 5, 2, 4):
            create_maintenance(f"day {days}", days=days)

        response = self.get("circuitmaintenance-list", "?limit=2").json()
        names = [result["name"] for result in response["results"]]
        self.assertEqual((response["count"], len(names), response["previous"]), (5, 2, None))
        while response["next"]:
            response = self.client.get(response["next"], **self.header).json()
            names.extend(result["name"] for result in response["results"])

        self.assertEqual(names, [f"day {days}" for days in range(1, 6)])

    def test_maintenances_filtered_by_circuit_and_provider(self):
        """A maintenance with several matching circuits is returned once."""
        self.add_permissions("nautobot_circuit_maintenance.view_circuitmaintenance")
        provider = Provider.objects.create(name="Provider A")
        circuits = [create_connected_circuit(f"CID-{index}", provider) for index in range(2)]
        create_maintenance("matching", circuits=circuits)
        create_maintenance("other", circuits=[create_connected_circuit("CID-OTHER")])
        for query_string in ("?provider=Provider+A", "?circuit=CID-0&circuit=CID-1", f"?circuit={circuits[1].pk}"):
            with self.subTest(query_string=query_string):
                response = self.get("circuitmaintenance-list", query_string).json()
                self.assertEqual(response["count"], 1)
                self.assertEqual([result["name"] for result in response["results"]], ["matching"])

    def test_circuit_impact_refers_to_related_objects(self):
        self.add_permissions("nautobot_circuit_maintenance.view_circuitimpact")
        circuit = create_connected_circuit("CID-1")
        maintenance = create_maintenance("maintenance", circuits=[circuit])
        (result,) = self.get("circuitimpact-list").json()["results"]
        self.assertEqual(result["impact"], "OUTAGE")
        self.assertEqual(result["maintenance"]["id"], str(maintenance.pk))
        self.assertEqual(result["circuit"]["id"], str(circuit.pk))

    def test_notification_source_never_includes_the_token(self):
        """The token gives access to the mailbox, so it must not be in any format or level of detail."""
        self.add_permissions(
            "nautobot_circuit_maintenance.view_notificationsource", "nautobot_circuit_maintenance.view_rawnotification"
        )
        source = NotificationSource.objects.create(name="Gmail")
        source.token = "secret-token"  # noqa: S105
        source.save()
        RawNotification.objects.create(subject="mail", raw=b"raw", source=source, stamp=datetime.now(timezone.utc))
        responses = [
            self.get("notificationsource-detail", "?exclude_m2m=false", pk=source.pk),
            *(
                self.get("notificationsource-list", query)
                for query in ("?depth=2", "?exclude_m2m=false", "?format=csv")
            ),
            self.get("rawnotification-list", "?depth=2"),
        ]
        for response in responses:
            with self.subTest(url=response.request["PATH_INFO"], query=response.request["QUERY_STRING"]):
                self.assertIn(str(source.pk), response.content.decode())
                self.assertNotIn("token", response.content.decode())

    def test_notification_source_is_read_only(self):
        self.add_permissions(
            "nautobot_circuit_maintenance.add_notificationsource",
            "nautobot_circuit_maintenance.view_notificationsource",
        )
        url = reverse("plugins-api:nautobot_circuit_maintenance-api:notificationsource-list")
        response = self.client.post(url, json.dumps({"name": "new"}), content_type="application/json", **self.header)
        self.assertHttpStatus(response, 405)
        self.assertFalse(NotificationSource.objects.filter(name="new").exists())
