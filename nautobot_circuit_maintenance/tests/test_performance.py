"""Tests for the work that the server does for each response.

They count database queries instead of measuring time, because the time depends on the machine that runs the tests. A
response that needs more queries when there is more data is fast in development and slow in production.
"""

import re
from collections import Counter
from datetime import datetime, timedelta, timezone

from django.db import connection
from django.db.models.signals import post_init
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from nautobot.core.testing import APITestCase, TestCase

from nautobot_circuit_maintenance.models import (
    CircuitImpact,
    CircuitMaintenance,
    Note,
    NotificationSource,
    ParsedNotification,
    RawNotification,
)

from .utils import create_connected_circuit

MODELS = (CircuitImpact, CircuitMaintenance, Note, NotificationSource, ParsedNotification, RawNotification)


class QueryGrowthTestCase(TestCase):
    """Compare the number of queries of the same request before and after adding data."""

    @classmethod
    def setUpTestData(cls):
        """Create one maintenance, circuit and source that every row is related to, and the first two rows."""
        cls.start_time = datetime.now(timezone.utc) + timedelta(days=2)
        cls.maintenance = cls.create_maintenance("Shared maintenance")
        cls.circuit = create_connected_circuit("Shared circuit")
        cls.source = NotificationSource.objects.create(name="Shared source")
        cls.add_rows("before", 2)

    @classmethod
    def create_maintenance(cls, name):
        """Create a maintenance that the dashboard shows as an upcoming one."""
        return CircuitMaintenance.objects.create(
            name=name, start_time=cls.start_time, end_time=cls.start_time + timedelta(hours=1)
        )

    @classmethod
    def add_rows(cls, prefix, count):
        """Add rows to every table. They have different related objects, so each lookup that is not joined counts."""
        for index in range(count):
            name = f"{prefix} {index}"
            circuit = create_connected_circuit(name)
            source = NotificationSource.objects.create(name=name)
            source.providers.add(circuit.provider)
            cls.source.providers.add(circuit.provider)
            maintenance = cls.create_maintenance(name)
            CircuitImpact.objects.create(maintenance=maintenance, circuit=cls.circuit)
            for related_maintenance in (maintenance, cls.maintenance):
                CircuitImpact.objects.create(maintenance=related_maintenance, circuit=circuit)
                Note.objects.create(maintenance=related_maintenance, title=name, comment=name)
                raw_notification = RawNotification.objects.create(
                    subject=f"{name} for {related_maintenance}",
                    raw=b"raw",
                    provider=circuit.provider,
                    source=source,
                    stamp=datetime.now(timezone.utc),
                    parsed=True,
                )
                ParsedNotification.objects.create(
                    maintenance=related_maintenance, raw_notification=raw_notification, json={"summary": name}
                )

    def setUp(self):
        """Let the user see the objects of the app, without the shortcuts that a superuser gets."""
        super().setUp()
        self.add_permissions(
            "circuits.view_circuit", *(f"{model._meta.app_label}.view_{model._meta.model_name}" for model in MODELS)
        )

    def get_queries(self, url, headers):
        """Return the response, and how often it read each table or join of tables.

        The first request is not counted, because it also fills caches.
        """
        self.client.get(url, **headers)
        with CaptureQueriesContext(connection) as queries:
            response = self.client.get(url, **headers)
        self.assertHttpStatus(response, 200)
        # PostgreSQL can read a table with a cursor, which has a different name each time
        statements = (re.sub(r"^DECLARE .+? FOR SELECT", "SELECT", query["sql"]) for query in queries.captured_queries)
        return response, Counter(statement.partition(" WHERE ")[0] for statement in statements)

    def assert_queries_do_not_grow(self, urls, headers):
        """Fail for each URL that needs more queries when it returns more rows."""
        before = {url: self.get_queries(url, headers) for url in urls}
        self.add_rows("after", 3)
        for url, (response_before, queries_before) in before.items():
            with self.subTest(url=url):
                response, queries = self.get_queries(url, headers)
                self.assertGreater(len(response.content), len(response_before.content), "The new rows are missing.")
                added = "\n".join(f"{count} x {sql}" for sql, count in (queries - queries_before).items())
                self.assertLessEqual(
                    queries.total(), queries_before.total(), f"3 more rows needed more queries:\n{added}"
                )


class APIPerformanceTest(QueryGrowthTestCase, APITestCase):
    """The REST API needs the same number of queries for any number of results."""

    def assert_lists_do_not_grow(self, models, query_string=""):
        """Check the list endpoint of each of the models."""
        self.assert_queries_do_not_grow(
            [
                reverse(f"plugins-api:nautobot_circuit_maintenance-api:{model._meta.model_name}-list") + query_string
                for model in models
            ],
            self.header,
        )

    def test_list(self):
        self.assert_lists_do_not_grow(MODELS)

    def test_list_with_nested_objects(self):
        # With a depth of 2, the REST API of Nautobot itself needs more queries for each circuit.
        self.assert_lists_do_not_grow(MODELS, "?depth=1")

    def test_list_with_many_to_many_fields(self):
        self.assert_lists_do_not_grow(MODELS, "?exclude_m2m=false")

    def test_csv_export(self):
        self.assert_lists_do_not_grow(MODELS, "?format=csv")


class UIPerformanceTest(QueryGrowthTestCase):
    """The pages need the same number of queries for any number of rows."""

    def test_list_pages(self):
        # Nautobot returns the page without the rows, and the browser then requests the table with this header.
        self.assert_queries_do_not_grow(
            [
                reverse(f"plugins:nautobot_circuit_maintenance:{model._meta.model_name}_list")
                for model in MODELS
                if model is not ParsedNotification  # It has no list page
            ],
            {"HTTP_HX_REQUEST": "true"},
        )

    def test_maintenance_page(self):
        self.assert_queries_do_not_grow([self.maintenance.get_absolute_url()], {})

    def test_circuit_page(self):
        self.assert_queries_do_not_grow([self.circuit.get_absolute_url()], {})

    def test_dashboard(self):
        self.assert_queries_do_not_grow(
            [reverse("plugins:nautobot_circuit_maintenance:circuitmaintenance_overview")], {}
        )

    def test_dashboard_only_loads_upcoming_maintenances(self):
        """The metrics are calculated by the database, instead of loading every maintenance since the app is used."""
        start_time = datetime.now(timezone.utc) - timedelta(days=5)
        for index in range(10):
            CircuitMaintenance.objects.create(
                name=f"past {index}", start_time=start_time, end_time=start_time + timedelta(hours=1)
            )
        loaded = set()

        def on_init(instance, **kwargs):  # pylint: disable=unused-argument
            loaded.add(instance.name)

        post_init.connect(on_init, sender=CircuitMaintenance)
        self.addCleanup(post_init.disconnect, on_init, sender=CircuitMaintenance)
        self.client.get(reverse("plugins:nautobot_circuit_maintenance:circuitmaintenance_overview"))

        self.assertIn("Shared maintenance", loaded)
        # The first and the last one are needed for the average number of maintenances per month
        self.assertLessEqual(len({name for name in loaded if name.startswith("past")}), 1)
