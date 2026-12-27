"""Test utilities."""

import logging
from unittest.mock import Mock, create_autospec

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.test import override_settings
from nautobot.circuits.models import Circuit, CircuitTermination, CircuitType, Provider
from nautobot.dcim.models import Cable, Device, DeviceType, Interface, Location, LocationType, Manufacturer
from nautobot.extras.models import Role, Status

LOG_METHODS = ("debug", "info", "warning", "error", "exception", "critical")


class _FormatHandler(logging.Handler):
    """Format the records without writing them, letting any formatting error through."""

    def emit(self, record):
        self.format(record)


def get_mocked_logger():
    """Return a mocked logger that passes every call to a real one, so it fails whenever the real one does."""
    real_logger = logging.Logger("mocked_job", level=logging.DEBUG)
    real_logger.addHandler(_FormatHandler())

    def get_side_effect(method):
        def side_effect(message, *args, **kwargs):
            if not isinstance(message, str):
                raise TypeError(f"The log message must be a string, not {type(message).__name__}: {message!r}")
            getattr(real_logger, method)(message, *args, **kwargs)

        return side_effect

    logger = create_autospec(real_logger, instance=True)
    for method in LOG_METHODS:
        getattr(logger, method).side_effect = get_side_effect(method)
    return logger


class MockedJob:
    """Mocked job for testing."""

    def __init__(self):
        self.job_result = Mock()
        self.logger = get_mocked_logger()


def override_app_settings(test_case, **options):
    """Change some settings of the app, and restore them at the end of the test.

    Do not call it in a method decorated with `override_settings`: the settings of the decorator would be restored too,
    after the decorator removed them, and the next tests would use them.
    """
    app_settings = {**settings.PLUGINS_CONFIG["nautobot_circuit_maintenance"], **options}
    override = override_settings(
        PLUGINS_CONFIG={**settings.PLUGINS_CONFIG, "nautobot_circuit_maintenance": app_settings}
    )
    override.enable()
    test_case.addCleanup(override.disable)


def assert_called_with_substring(mock, substring):
    """Helper function to check for substrings in mock called args."""
    for call_args in mock.call_args_list:
        args, _ = call_args
        for arg in args:
            if substring in arg:
                return
    raise AssertionError(f"Expected substring '{substring}' not found in any call arguments.")


def create_connected_circuit(cid, provider=None, sides="AZ"):
    """Create a circuit that shares no related object with other circuits, except the Provider if there is one.

    Each of its sides is in the Location `<cid> <side>`, and has a cable to the Device `Device <cid> <side>`.
    """
    active = Status.objects.get(name="Active")
    circuit = Circuit.objects.create(
        cid=cid,
        provider=provider or Provider.objects.create(name=f"Provider of {cid}"),
        circuit_type=CircuitType.objects.create(name=f"Type of {cid}"),
        status=active,
    )
    location_type, _ = LocationType.objects.get_or_create(name="Site with circuits")
    location_type.content_types.add(*ContentType.objects.get_for_models(CircuitTermination, Device).values())
    role, _ = Role.objects.get_or_create(name="Edge router")
    role.content_types.add(ContentType.objects.get_for_model(Device))
    manufacturer, _ = Manufacturer.objects.get_or_create(name="Router manufacturer")
    device_type, _ = DeviceType.objects.get_or_create(manufacturer=manufacturer, model="Router")
    for side in sides:
        location = Location.objects.create(name=f"{cid} {side}", location_type=location_type, status=active)
        device = Device.objects.create(
            name=f"Device {cid} {side}", device_type=device_type, role=role, location=location, status=active
        )
        Cable.objects.create(
            termination_a=CircuitTermination.objects.create(circuit=circuit, term_side=side, location=location),
            termination_b=Interface.objects.create(device=device, name="uplink", type="1000base-t", status=active),
            status=Status.objects.get(name="Connected"),
        )
    circuit.refresh_from_db()
    return circuit
