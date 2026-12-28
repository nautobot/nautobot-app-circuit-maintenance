"""Test utilities."""

import datetime
import logging
from unittest.mock import Mock

from django.contrib.contenttypes.models import ContentType
from nautobot.circuits.models import Circuit, CircuitTermination, CircuitType, Provider, ProviderNetwork
from nautobot.dcim.models import Location, LocationType
from nautobot.extras.models import Status

from nautobot_circuit_maintenance.models import (
    CircuitImpact,
    CircuitMaintenance,
    Note,
    NotificationSource,
    ParsedNotification,
    RawNotification,
)


def _add(level):
    # The signature is the one of the real `logging.Logger` methods, so that a call the real logger would reject, such as
    # `logger.debug(message="...")`, also fails in tests.
    def side_effect(msg, *args, exc_info=None, extra=None, stack_info=False, stacklevel=1):  # pylint: disable=unused-argument
        if not isinstance(msg, str):
            raise TypeError(f"logger.{level} needs a string message, not {msg!r}")
        logging.warning("MockedLogger.%s called with: %s (extra: %s)", level, msg % args if args else msg, extra)

    return Mock(side_effect=side_effect)


class MockedLogger:
    """Mocked logger for testing."""

    def __init__(self):
        self.debug = _add("debug")
        self.info = _add("info")
        self.warning = _add("warning")
        self.error = _add("error")


class MockedJob:
    """Mocked job for testing."""

    def __init__(self):
        self.job_result = Mock()
        self.logger = MockedLogger()


def assert_called_with_substring(mock, substring):
    """Helper function to check for substrings in mock called args."""
    for call_args in mock.call_args_list:
        args, _ = call_args
        for arg in args:
            if substring in arg:
                return
    raise AssertionError(f"Expected substring '{substring}' not found in any call arguments.")


def create_sample_circuit(cid="SAMPLE-CID", provider=None, side_a=None, side_z=None):
    """Create a Circuit, terminated on the given Locations or Provider Networks (a side can also be left out)."""
    status = Status.objects.get(name="Active")
    provider = provider or Provider.objects.get_or_create(name="Sample Provider")[0]
    circuit_type, _ = CircuitType.objects.get_or_create(name="Sample Circuit Type")
    circuit = Circuit.objects.create(cid=cid, provider=provider, circuit_type=circuit_type, status=status)
    for term_side, endpoint in (("A", side_a), ("Z", side_z)):
        if endpoint is not None:
            field = "provider_network" if isinstance(endpoint, ProviderNetwork) else "location"
            CircuitTermination.objects.create(circuit=circuit, term_side=term_side, **{field: endpoint})
    circuit.refresh_from_db()
    return circuit


def create_sample_location(name="Sample Location"):
    """Create a Location on which circuits can terminate."""
    location_type, _ = LocationType.objects.get_or_create(name="Sample Location Type")
    location_type.content_types.add(ContentType.objects.get_for_model(CircuitTermination))
    status = Status.objects.get(name="Active")
    return Location.objects.get_or_create(name=name, location_type=location_type, defaults={"status": status})[0]


def create_sample_objects():
    """Create one instance of every model of this app, with every optional field and relation filled in.

    Returns:
        dict: The instance to use for each model class.
    """
    provider = Provider.objects.create(name="Sample Provider")
    provider_network = ProviderNetwork.objects.create(name="Sample Provider Network", provider=provider)
    circuit = create_sample_circuit(provider=provider, side_a=create_sample_location(), side_z=provider_network)
    now = datetime.datetime.now(datetime.timezone.utc)
    maintenance = CircuitMaintenance.objects.create(
        name="Sample Maintenance",
        description="Sample description",
        start_time=now + datetime.timedelta(days=1),
        end_time=now + datetime.timedelta(days=2),
    )
    source = NotificationSource.objects.create(name="Sample Source")
    source.providers.add(provider)
    raw_notification = RawNotification.objects.create(
        raw=b"Sample payload",
        subject="Sample subject",
        provider=provider,
        sender="noc@example.com",
        source=source,
        parsed=True,
        stamp=now,
    )
    instances = [
        maintenance,
        CircuitImpact.objects.create(maintenance=maintenance, circuit=circuit),
        Note.objects.create(maintenance=maintenance, title="Sample note", comment="Sample comment"),
        source,
        raw_notification,
        ParsedNotification.objects.create(maintenance=maintenance, raw_notification=raw_notification, json={"a": "b"}),
    ]
    return {type(instance): instance for instance in instances}
