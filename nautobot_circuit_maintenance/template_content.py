"""Additions to existing Nautobot page content."""

from nautobot.apps.ui import TemplateExtension

from .models import CircuitImpact


# pylint: disable=abstract-method
class CircuitMaintenanceContent(TemplateExtension):
    """Add the maintenances to the Circuit view."""

    model = "circuits.circuit"

    def right_page(self):
        """Show a table with the five latest maintenances on the right side of the view."""
        circuitimpacts = (
            CircuitImpact.objects.filter(circuit=self.context["object"])
            .select_related("maintenance")
            .order_by("-maintenance__start_time")[:5]
        )
        return self.render(
            "nautobot_circuit_maintenance/circuit_extension.html", extra_context={"circuitimpacts": circuitimpacts}
        )


template_extensions = [CircuitMaintenanceContent]
