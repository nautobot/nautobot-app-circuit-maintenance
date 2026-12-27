"""Tests for Overlap Jobs being included."""

# pylint: disable=missing-class-docstring,no-name-in-module
import warnings
from datetime import datetime, timedelta, timezone
from typing import NamedTuple
from unittest.mock import patch

from django.contrib.contenttypes.models import ContentType
from django.test import TestCase
from nautobot.circuits.models import Circuit, CircuitTermination, CircuitType, Provider
from nautobot.cloud.models import CloudAccount, CloudNetwork, CloudResourceType
from nautobot.dcim.models import Location, LocationType, Manufacturer
from nautobot.extras.models import Status

from nautobot_circuit_maintenance.jobs.location_search import (
    FindLocationsWithMaintenanceOverlap,
    check_for_overlap,
)
from nautobot_circuit_maintenance.models import CircuitImpact, CircuitMaintenance

from .utils import get_mocked_logger, override_app_settings

DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


class MockCircuitMaintenance(NamedTuple):
    start_time: datetime
    end_time: datetime


class TestOverlap(TestCase):
    def test_check_for_overlap_false(self):
        record1 = MockCircuitMaintenance(
            start_time=datetime.strptime("2020-10-04 10:00:00", DATE_FORMAT),
            end_time=datetime.strptime("2020-10-04 12:00:00", DATE_FORMAT),
        )
        record2 = MockCircuitMaintenance(
            start_time=datetime.strptime("2020-10-05 10:00:00", DATE_FORMAT),
            end_time=datetime.strptime("2020-10-05 12:00:00", DATE_FORMAT),
        )

        result = check_for_overlap(record1, record2)
        self.assertFalse(result)

    def test_check_for_overlap_true(self):
        record1 = MockCircuitMaintenance(
            start_time=datetime.strptime("2020-10-04 10:00:00", DATE_FORMAT),
            end_time=datetime.strptime("2020-10-04 12:00:00", DATE_FORMAT),
        )
        record2 = MockCircuitMaintenance(
            start_time=datetime.strptime("2020-10-04 11:00:00", DATE_FORMAT),
            end_time=datetime.strptime("2020-10-05 12:00:00", DATE_FORMAT),
        )

        result = check_for_overlap(record1, record2)
        self.assertTrue(result)

    def test_check_for_overlap_same_day_true(self):
        record1 = MockCircuitMaintenance(
            start_time=datetime.strptime("2020-10-04 10:00:00", DATE_FORMAT),
            end_time=datetime.strptime("2020-10-04 12:00:00", DATE_FORMAT),
        )
        record2 = MockCircuitMaintenance(
            start_time=datetime.strptime("2020-10-04 11:00:00", DATE_FORMAT),
            end_time=datetime.strptime("2020-10-04 11:30:00", DATE_FORMAT),
        )

        result = check_for_overlap(record1, record2)
        self.assertTrue(result)

    def test_check_for_overlap_same_day_false(self):
        record1 = MockCircuitMaintenance(
            start_time=datetime.strptime("2020-10-04 10:00:00", DATE_FORMAT),
            end_time=datetime.strptime("2020-10-04 12:00:00", DATE_FORMAT),
        )
        record2 = MockCircuitMaintenance(
            start_time=datetime.strptime("2020-10-04 09:00:00", DATE_FORMAT),
            end_time=datetime.strptime("2020-10-04 09:30:00", DATE_FORMAT),
        )

        result = check_for_overlap(record1, record2)
        self.assertFalse(result)


class TestFindLocationsWithMaintenanceOverlap(TestCase):
    """Run the overlap Job with `overlap_job_exclude_no_impact` enabled."""

    @classmethod
    def setUpTestData(cls):
        status = Status.objects.get(name="Active")
        location_type = LocationType.objects.create(name="Overlap Site")
        location_type.content_types.add(ContentType.objects.get_for_model(CircuitTermination))
        location = Location.objects.create(name="Overlap Location", location_type=location_type, status=status)
        provider = Provider.objects.create(name="Overlap Provider")
        circuit_type = CircuitType.objects.create(name="Overlap Circuit Type")
        start_time = datetime.now(timezone.utc) + timedelta(days=2)
        cls.impacts = []
        for index in range(2):
            circuit = Circuit.objects.create(
                cid=f"overlap-{index}", provider=provider, circuit_type=circuit_type, status=status
            )
            CircuitTermination.objects.create(circuit=circuit, term_side="A", location=location)
            maintenance = CircuitMaintenance.objects.create(
                name=f"overlap-{index}",
                start_time=start_time + timedelta(minutes=index),
                end_time=start_time + timedelta(hours=1),
            )
            cls.impacts.append(CircuitImpact.objects.create(maintenance=maintenance, circuit=circuit, impact="OUTAGE"))

    def _run_job(self):
        job = FindLocationsWithMaintenanceOverlap()
        job.logger = get_mocked_logger()
        override_app_settings(self, overlap_job_exclude_no_impact=True)
        with warnings.catch_warnings():
            # Python warnings, such as the one for a naive datetime, end up in the job result
            warnings.simplefilter("error", RuntimeWarning)
            job.run()
        return job

    def test_impacting_overlap_is_reported(self):
        self._run_job().logger.warning.assert_called_once()

    def test_no_impact_overlap_is_excluded(self):
        for index, name in enumerate(("maintenance that starts first", "maintenance that starts last")):
            with self.subTest(no_impact=name):
                CircuitImpact.objects.update(impact="OUTAGE")
                CircuitImpact.objects.filter(pk=self.impacts[index].pk).update(impact="NO-IMPACT")
                self._run_job().logger.warning.assert_not_called()

    @patch("nautobot_circuit_maintenance.jobs.location_search.timezone")
    def test_only_maintenances_from_today_are_checked(self, mock_timezone):
        mock_timezone.localtime.return_value = datetime(2021, 2, 4, 15, tzinfo=timezone.utc)
        midnight = datetime(2021, 2, 4, tzinfo=timezone.utc)
        for start_time, expected in ((midnight, 1), (midnight - timedelta(minutes=1), 0)):
            with self.subTest(start_time=start_time):
                CircuitMaintenance.objects.update(start_time=start_time, end_time=midnight + timedelta(hours=1))
                self.assertEqual(self._run_job().logger.warning.call_count, expected)

    def test_termination_on_cloud_network_is_ignored(self):
        manufacturer = Manufacturer.objects.create(name="Overlap Cloud Provider")
        cloud_network = CloudNetwork.objects.create(
            name="Overlap Cloud Network",
            cloud_account=CloudAccount.objects.create(
                name="Overlap Cloud Account", account_number="1", provider=manufacturer
            ),
            cloud_resource_type=CloudResourceType.objects.create(name="Overlap Cloud Type", provider=manufacturer),
        )
        CircuitTermination.objects.create(
            circuit=self.impacts[0].circuit, term_side="Z", cloud_network=cloud_network, location=None
        )
        self._run_job().logger.warning.assert_called_once()
