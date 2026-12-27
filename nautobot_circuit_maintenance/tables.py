"""Tables for Circuit Maintenance."""

import django_tables2 as tables
from nautobot.core.tables import BaseTable, ToggleColumn

from .models import CircuitImpact, CircuitMaintenance, Note, NotificationSource, RawNotification


def get_impacted_circuits(circuit_impacts):
    """Return the circuits of the impacts of a maintenance."""
    return [circuit_impact.circuit for circuit_impact in circuit_impacts.all()]


def get_impacted_providers(circuit_impacts):
    """Return the Providers of the impacts of a maintenance, each of them once."""
    return list(dict.fromkeys(circuit.provider for circuit in get_impacted_circuits(circuit_impacts)))


class CircuitMaintenanceTable(BaseTable):
    """Table to display maintenance model.

    The view should prefetch `circuitimpact_set`. Otherwise, each row needs its own queries.
    """

    name = tables.Column(linkify=True)
    circuits = tables.ManyToManyColumn(
        accessor="circuitimpact_set", filter=get_impacted_circuits, linkify_item=True, verbose_name="Circuits"
    )
    providers = tables.ManyToManyColumn(
        accessor="circuitimpact_set", filter=get_impacted_providers, linkify_item=True, verbose_name="Providers"
    )

    pk = ToggleColumn()

    class Meta(BaseTable.Meta):
        """Meta for class CircuitMaintenanceTable."""

        model = CircuitMaintenance
        fields = (
            "pk",
            "ack",
            "name",
            "status",
            "providers",
            "circuits",
            "start_time",
            "end_time",
        )


class RawNotificationTable(BaseTable):
    """Table to display Raw Notifications model."""

    subject = tables.Column(linkify=True)
    source = tables.Column(linkify=True)
    provider = tables.Column(linkify=True)

    pk = ToggleColumn()

    class Meta(BaseTable.Meta):
        """Meta for class CircuitMaintenanceNofiticationRawTable."""

        model = RawNotification
        fields = (
            "pk",
            "subject",
            "provider",
            "sender",
            "source",
            "parsed",
            "stamp",
        )


class CircuitImpactTable(BaseTable):
    """Table to display Circuit Impact model."""

    pk = ToggleColumn()
    maintenance = tables.Column(linkify=True)
    circuit = tables.Column(linkify=True)
    impact = tables.Column(linkify=True)

    class Meta(BaseTable.Meta):
        """Meta for class CircuitImpactTable."""

        model = CircuitImpact
        fields = ("pk", "maintenance", "circuit", "impact")


class NoteTable(BaseTable):
    """Table to display Note model."""

    pk = ToggleColumn()
    maintenance = tables.Column(linkify=True)
    title = tables.Column(linkify=True)

    class Meta(BaseTable.Meta):
        """Meta for class NoteTable."""

        model = Note
        fields = ("pk", "maintenance", "title", "level", "comment", "last_updated")


class NotificationSourceTable(BaseTable):
    """Table to display Circuit Impact model."""

    pk = ToggleColumn()
    name = tables.Column(linkify=True)
    providers = tables.ManyToManyColumn(linkify_item=True)

    class Meta(BaseTable.Meta):
        """Meta for class NotificationSourceTable."""

        model = NotificationSource
        fields = ("pk", "name", "attach_all_providers", "providers")
