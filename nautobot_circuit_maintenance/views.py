"""Views for Circuit Maintenance."""

import datetime
import logging

import google_auth_oauthlib
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.contenttypes.prefetch import GenericPrefetch
from django.db.models import Avg, DurationField, ExpressionWrapper, F, Prefetch
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.urls.exceptions import NoReverseMatch
from nautobot.apps.templatetags import pre_tag
from nautobot.apps.ui import (
    Breadcrumbs,
    Button,
    ButtonColorChoices,
    InstanceBreadcrumbItem,
    KeyValueTablePanel,
    ModelBreadcrumbItem,
    ObjectDetailContent,
    ObjectFieldsPanel,
    ObjectsTablePanel,
    SectionChoices,
    context_object_attr,
)
from nautobot.apps.views import (
    NautobotUIViewSet,
    ObjectBulkDestroyViewMixin,
    ObjectChangeLogViewMixin,
    ObjectDestroyViewMixin,
    ObjectDetailViewMixin,
    ObjectListView,
    ObjectListViewMixin,
)
from nautobot.circuits.models import Circuit, CircuitTermination
from nautobot.circuits.tables import ProviderTable
from nautobot.dcim.models import Interface
from oauthlib.oauth2.rfc6749.errors import OAuth2Error
from rest_framework.decorators import action

from nautobot_circuit_maintenance import filters, forms, models, tables
from nautobot_circuit_maintenance.api import serializers
from nautobot_circuit_maintenance.handle_notifications.sources import RedirectAuthorize, Source
from nautobot_circuit_maintenance.utils import get_app_settings

logger = logging.getLogger(__name__)


def get_circuit_impact_prefetch(*related_fields):
    """Prefetch the impacts of maintenances with their circuits, in the default order of the circuits.

    Args:
        *related_fields (str): Fields of the circuit to load too, besides the Provider.
    """
    return Prefetch(
        "circuitimpact_set",
        models.CircuitImpact.objects.select_related(
            "circuit__provider", *(f"circuit__{field}" for field in related_fields)
        ).order_by("circuit__provider__name", "circuit__cid"),
    )


def get_connected_device_prefetches():
    """Prefetch the Devices connected to both sides of the circuits, after `get_circuit_impact_prefetch`."""
    # Nautobot 3.1 stores the path in a field of the termination, and later versions allow a termination several paths
    path = "cable_paths" if hasattr(CircuitTermination, "cable_paths") else "_path"
    return [
        GenericPrefetch(
            f"circuitimpact_set__circuit__circuit_termination_{side}__{path}__destination",
            [Interface.objects.select_related("device__location", "module")],
        )
        for side in ("a", "z")
    ]


class CircuitMaintenanceOverview(ObjectListView):  # pylint: disable=too-many-locals
    """View for an overview dashboard of summary view.

    This view provides a summary about the environment of circuit maintenances that have been recorded. Getting stats
    that provide a view into the upcoming maintenances and some metrics related to maintenances. This provides devices
    that are going to be impacted in the next n_days depending on configuration. This is based on circuit termination
    information.
    """

    action_buttons = ("export",)
    filterset = filters.CircuitMaintenanceFilterSet
    filterset_form = forms.CircuitMaintenanceFilterForm
    table = tables.CircuitMaintenanceTable
    template_name = "nautobot_circuit_maintenance/circuit_maintenance_overview.html"
    queryset = models.CircuitMaintenance.objects.all()  # Needs to remain all objects, otherwise other calcs will fail.
    extra_content = None

    def extra_context(self):
        """Extra content method on."""
        today = datetime.date.today()
        # add global aggregations to extra context.
        n_days = get_app_settings().get("dashboard_n_days")
        maintenance_in_upcoming_days = self.get_maintenances_next_n_days(start_date=today, n_days=n_days)

        # Get historical matrix for number of maintenances, includes calculating the average number per month
        historical_matrix = self._get_historical_matrix(start_date=today)

        # The average is None without maintenances
        average_duration = self.queryset.aggregate(
            average=Avg(ExpressionWrapper(F("end_time") - F("start_time"), output_field=DurationField()))
        )["average"]
        if average_duration is not None:
            average_maintenance_duration = f"{round(average_duration.total_seconds() / 60.0, 2)} minutes"
        else:
            average_maintenance_duration = "No maintenances found."

        # Get count of upcoming maintenances
        future_maintenance_count = self.calculate_future_maintenances(start_date=today)

        circuit_object_count = Circuit.objects.count()
        if circuit_object_count > 0:
            circuit_count_ratio = round(len(maintenance_in_upcoming_days) / circuit_object_count, 2)
        else:
            circuit_count_ratio = 0

        # Build up a dictionary of metrics to pass into the loop within the template
        metric_values = {
            "Upcoming Maintenances": len(maintenance_in_upcoming_days),
            "Historical - 7 Day": historical_matrix["past_7_days_maintenance"],
            "Historical - 30 Days": historical_matrix["past_30_days_maintenance"],
            "Historical - 365 Days": historical_matrix["past_365_days_maintenance"],
            "Average Duration of Maintenances": average_maintenance_duration,
            "Future Maintenances": future_maintenance_count,
            "Average Number of Maintenances Per Month": round(self.get_maintenances_per_month(), 1),
            "Future Maintenance to Circuit Ratio": circuit_count_ratio,
        }

        # Build out the extra content, but this does require that there is a method of `extra_content` to be created.
        # If this method is not defined, and returning the extra_content value, then the data will not be passed to the
        # template.
        self.extra_content = {
            "upcoming_maintenances": maintenance_in_upcoming_days,
            "circuit_maint_metric_data": metric_values,
            "n_days": n_days,
        }

        return self.extra_content

    def get_maintenances_next_n_days(self, start_date: datetime.date, n_days: int):
        """Gets maintenances in the next n number of days.

        Args:
            start_date (datetime.date): Date to start the search.
            n_days (int): Number of days up coming

        Returns:
            List: List of maintenances that are up coming
        """
        start_date_midnight = datetime.datetime.combine(start_date, datetime.datetime.min.time())
        end_date_midnight = start_date_midnight + datetime.timedelta(days=n_days)
        maintenances = self.queryset.filter(
            start_time__gte=start_date_midnight, start_time__lte=end_date_midnight
        ).prefetch_related(
            get_circuit_impact_prefetch("status", "circuit_termination_a", "circuit_termination_z"),
            *get_connected_device_prefetches(),
        )

        for maintenance in maintenances:
            # The `circuits` property would query the database again for each maintenance
            maintenance.impacted_circuits = tables.get_impacted_circuits(maintenance.circuitimpact_set)

        return list(maintenances)

    def get_maintenance_past_n_days(self, start_date: datetime.date, n_days: int):
        """Gets maintenances in the past n number of days.

        Args:
            start_date (datetime.date): Date to start the search.
            n_days (int): Should be a negative number for the number of days.

        Returns:
            QuerySet: Maintenances that started in those days
        """
        start_date_midnight = datetime.datetime.combine(start_date, datetime.datetime.min.time())
        end_date_midnight = start_date_midnight + datetime.timedelta(days=n_days)
        return self.queryset.filter(start_time__gte=end_date_midnight, start_time__lte=start_date_midnight)

    def _get_historical_matrix(self, start_date: datetime.date):
        """Gets the historical matrix of the past maintenances.

        Args:
            start_date (datetime.date): Date to start the search.

        Returns:
            dict: A dictionary that represents the historical matrix maintenance record data.

            {
                "past_7_days_maintenance": count of past 7 days of maintenance,
                "past_30_days_maintenance": count of past 30 days of maintenance,
                "past_365_days_maintenance": count of past 365 days of maintenances
            }
        """
        # TODO: Move to a generic function set up, since this is something that should be exposed via the Capacity
        #       Metrics app when enabled.
        return_dict = {
            "past_7_days_maintenance": self.get_maintenance_past_n_days(start_date=start_date, n_days=-7).count(),
            "past_30_days_maintenance": self.get_maintenance_past_n_days(start_date=start_date, n_days=-30).count(),
            "past_365_days_maintenance": self.get_maintenance_past_n_days(start_date=start_date, n_days=-365).count(),
        }
        return return_dict

    def calculate_future_maintenances(self, start_date: datetime.date):
        """Method to calculate future maintenances.

        Args:
            start_date (datetime.date): Date to start the search.

        Returns:
            int: Count of future maintenances
        """
        count = self.queryset.filter(
            start_time__gte=datetime.datetime.combine(start_date, datetime.datetime.min.time())
        ).count()

        return count

    @staticmethod
    def total_months(datetime_obj):
        """Method to return the total months."""
        return datetime_obj.month + 12 * datetime_obj.year

    def get_maintenances_per_month(self):
        """Calculates the number of circuit maintenances per month.

        Returns:
            float: Average maintenances per month
        """
        ordered_ckt_maintenance = self.queryset.order_by("start_time")
        if ordered_ckt_maintenance.count() < 2:
            return 0

        end = ordered_ckt_maintenance.last().start_time
        start = ordered_ckt_maintenance.first().start_time
        # Get the number of years between the first and last date, multiply that by 12
        # Then get the differences in months. Then add 1 to account for the current month.
        delta_months = (end.year - start.year) * 12 + end.month - start.month + 1

        return self.queryset.count() / delta_months


class CircuitMaintenanceUIViewSet(NautobotUIViewSet):
    """UIViewSet for CircuitMaintenance."""

    bulk_update_form_class = forms.CircuitMaintenanceBulkEditForm
    filterset_class = filters.CircuitMaintenanceFilterSet
    filterset_form_class = forms.CircuitMaintenanceFilterForm
    form_class = forms.CircuitMaintenanceForm
    queryset = models.CircuitMaintenance.objects.order_by("-start_time").prefetch_related(get_circuit_impact_prefetch())
    serializer_class = serializers.CircuitMaintenanceSerializer
    table_class = tables.CircuitMaintenanceTable
    action_buttons = ("add", "export")

    def get_extra_context(self, request, instance=None):
        """Extend content of detailed view for Circuit Maintenance."""
        if instance is None:
            return {}

        maintenance_note = models.Note.objects.filter(maintenance=instance)
        circuits = models.CircuitImpact.objects.filter(maintenance=instance).select_related(
            "circuit__provider",
            "circuit__circuit_type",
            "circuit__status",
            "circuit__circuit_termination_a__location",
            "circuit__circuit_termination_a__provider_network",
            "circuit__circuit_termination_z__location",
            "circuit__circuit_termination_z__provider_network",
        )
        parsednotification = (
            models.ParsedNotification.objects.filter(maintenance=instance)
            .select_related("raw_notification")
            .defer("raw_notification__raw")
            .order_by("-raw_notification__stamp")
        )

        return {
            "circuits": circuits,
            "maintenance_note": maintenance_note,
            "parsednotification": parsednotification,
        }

    @action(detail=False, methods=["get"], url_path="job", url_name="job", custom_view_base_action="view")
    def run_job(self, request):
        """Trigger the Job to look for new Circuit Maintenances."""
        return redirect(
            reverse(
                "extras:job_run_by_class_path",
                kwargs={
                    "class_path": "nautobot_circuit_maintenance.handle_notifications.handler.HandleCircuitMaintenanceNotifications"
                },
            )
        )


class CircuitImpactUIViewSet(NautobotUIViewSet):
    """UIViewSet for CircuitImpact."""

    bulk_update_form_class = forms.CircuitImpactBulkEditForm
    filterset_class = filters.CircuitImpactFilterSet
    filterset_form_class = forms.CircuitImpactFilterForm
    form_class = forms.CircuitImpactForm
    queryset = models.CircuitImpact.objects.all()
    serializer_class = serializers.CircuitImpactSerializer
    table_class = tables.CircuitImpactTable
    action_buttons = ("add", "export")


class NoteUIViewSet(NautobotUIViewSet):
    """UIViewSet for Note."""

    bulk_update_form_class = forms.NoteBulkEditForm
    filterset_class = filters.NoteFilterSet
    filterset_form_class = forms.NoteFilterForm
    form_class = forms.NoteForm
    queryset = models.Note.objects.all()
    serializer_class = serializers.NoteSerializer
    table_class = tables.NoteTable
    action_buttons = ("add", "export")


class RawNotificationUIViewSet(
    ObjectDetailViewMixin,
    ObjectListViewMixin,
    ObjectDestroyViewMixin,
    ObjectBulkDestroyViewMixin,
    ObjectChangeLogViewMixin,
):
    """UIViewSet for RawNotification."""

    # pylint: disable=abstract-method

    filterset_class = filters.RawNotificationFilterSet
    filterset_form_class = forms.RawNotificationFilterForm
    queryset = models.RawNotification.objects.all()
    serializer_class = serializers.RawNotificationSerializer
    table_class = tables.RawNotificationTable
    action_buttons = ("export",)

    def get_extra_context(self, request, instance=None):
        """Extend content of detailed view for RawNotification."""
        context = super().get_extra_context(request, instance)
        if self.action == "retrieve":
            if instance.parsed:
                parsed_notification = models.ParsedNotification.objects.filter(raw_notification=instance).last()
            else:
                parsed_notification = None
            try:
                if isinstance(instance.raw, bytes):
                    raw_repr = instance.raw.decode("utf-8", "strict")
                else:
                    raw_repr = instance.raw.tobytes().decode("utf-8", "strict")
            except UnicodeDecodeError as exc:
                raw_repr = "Raw content was not able to be decoded with utf-8"
                logger.warning("%s: %s", raw_repr, exc)

            context.update({"parsed_notification": parsed_notification, "raw_repr": raw_repr})

        return context


class ParsedNotificationUIViewSet(ObjectDetailViewMixin, ObjectChangeLogViewMixin):
    """UIViewSet for ParsedNotification, which has no list view: its pages are reached from the related objects."""

    # pylint: disable=abstract-method

    queryset = models.ParsedNotification.objects.all()
    serializer_class = serializers.ParsedNotificationSerializer
    breadcrumbs = Breadcrumbs(
        items={
            "detail": [
                ModelBreadcrumbItem(model=models.RawNotification),
                InstanceBreadcrumbItem(instance=context_object_attr("raw_notification")),
            ]
        }
    )

    object_detail_content = ObjectDetailContent(
        panels=(
            ObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields=["maintenance", "raw_notification", "json"],
                key_transforms={"json": "JSON"},
                # The parser returns the JSON as a string that is already indented.
                value_transforms={"json": [pre_tag]},
            ),
        ),
    )


class NotificationSourceUIViewSet(NautobotUIViewSet):
    """UIViewSet for NotificationSource."""

    bulk_update_form_class = forms.NotificationSourceBulkEditForm
    filterset_class = filters.NotificationSourceFilterSet
    filterset_form_class = forms.NotificationSourceFilterSetForm
    form_class = forms.NotificationSourceForm
    queryset = models.NotificationSource.objects.all()
    serializer_class = serializers.NotificationSourceSerializer
    table_class = tables.NotificationSourceTable
    action_buttons = ("edit", "export")

    object_detail_content = ObjectDetailContent(
        panels=(
            ObjectFieldsPanel(
                weight=100,
                section=SectionChoices.LEFT_HALF,
                fields=["name", "attach_all_providers"],
            ),
            KeyValueTablePanel(
                weight=200,
                section=SectionChoices.LEFT_HALF,
                label="Source Details",
                context_data_key="source_details",
                hide_if_unset=["Authentication Status"],
            ),
            ObjectsTablePanel(
                weight=100,
                section=SectionChoices.RIGHT_HALF,
                table_class=ProviderTable,
                table_attribute="providers",
                related_field_name="notificationsource",
                table_title="Providers",
                exclude_columns=["pk"],
                add_button_route=None,
                enable_related_link=False,
            ),
        ),
        extra_buttons=(
            Button(
                weight=100,
                label="Validate Authentication",
                icon="mdi-shield-check",
                color=ButtonColorChoices.BLUE,
                link_name="plugins:nautobot_circuit_maintenance:notificationsource_validate",
                required_permissions=["nautobot_circuit_maintenance.change_notificationsource"],
            ),
        ),
    )

    def get_extra_context(self, request, instance=None):
        """Add the source details computed from the plugin configuration to the detail view."""
        context = super().get_extra_context(request, instance)

        if self.action == "retrieve":
            try:
                source = Source.init(name=instance.name)
                source_details = {
                    "Type": source.__class__.__name__,
                    "Account ID": source.get_account_id(),
                    "Authentication Status": None,
                }
            except ValueError as exc:
                msg = f"Failed to initialize source: {exc}"
                logger.warning(msg, exc_info=True, extra={"object": instance})
                source_details = {
                    "Type": None,
                    "Account ID": None,
                    "Authentication Status": msg,
                }
            context["source_details"] = source_details
        return context

    @action(
        detail=True,
        methods=["get"],
        url_path="validate",
        url_name="validate",
        custom_view_base_action="change",
    )
    def validate_source(self, request, pk=None):  # pylint: disable=unused-argument
        """Validate NotificationSource authentication and report the result as a message on the return page.

        Validating can refresh or clear the stored OAuth token and can start the Google authorization flow, which
        replaces it, so this action requires `change` permission on the Notification Source.
        """
        instance = self.get_object()
        return_url = self.get_return_url(request, instance)

        try:
            source = Source.init(name=instance.name)
            is_authenticated, mess_auth = source.test_authentication()
            message = f"{'SUCCESS' if is_authenticated else 'FAILED'}: {mess_auth}"
        except ValueError as exc:
            message = f"FAILED: {exc}"
        except RedirectAuthorize as exc:
            try:
                return redirect(
                    reverse(
                        f"plugins:nautobot_circuit_maintenance:{str(exc.url_name)}",
                        kwargs={"name": exc.source_name},
                    )
                )
            except NoReverseMatch:
                message = "FAILED: Redirect required but target URL could not be resolved."

        if message.startswith("SUCCESS"):
            messages.success(request, message)
        else:
            messages.error(request, message)
        return redirect(return_url)


@login_required
def google_authorize(request, name):
    """View to start the Google OAuth authorization flow.

    Completing the flow replaces the source's stored credentials, so it requires `change` permission on the
    Notification Source. Sources the user cannot change return 404, which also avoids revealing source names.
    """
    notification_source = get_object_or_404(
        models.NotificationSource.objects.restrict(request.user, "change"), name=name
    )
    source = Source.init(name=notification_source.name)
    request.session["CLIENT_SECRETS_FILE"] = source.credentials_file
    request.session["SCOPES"] = source.SCOPES + source.extra_scopes
    request.session["SOURCE_NAME"] = notification_source.name

    # Create flow instance to manage the OAuth 2.0 Authorization Grant Flow steps.
    flow = google_auth_oauthlib.flow.Flow.from_client_secrets_file(
        request.session["CLIENT_SECRETS_FILE"], scopes=request.session["SCOPES"]
    )
    # The URI created here must exactly match one of the authorized redirect URIs
    # for the OAuth 2.0 client, which you configured in the Google Cloud Console. If this
    # value doesn't match an authorized URI, you will get a 'redirect_uri_mismatch'
    # error.

    flow.redirect_uri = (
        request.scheme
        + "://"
        + request.get_host()
        + reverse("plugins:nautobot_circuit_maintenance:google_oauth2callback")
    )
    authorization_url, state = flow.authorization_url(
        # Enable offline access so that you can refresh an access token without
        # re-prompting the user for permission. Recommended for web server apps.
        access_type="offline",
        # Enable incremental authorization. Recommended as a best practice.
        include_granted_scopes="true",
        # With "consent" as prompt option, we are going to ask for consent to authorize that the Application
        # that has been created in the API Console can read emails. The default option only asks about it one
        # time for different client usages, so if the Nautobot server was not the first one, it won't have the
        # necessary "refresh_token" in the response, that is used to automatically renew the token when expired,
        # without asking the user for login every time.
        prompt="consent",
    )
    # Store the state so the callback can verify the auth server response.
    request.session["state"] = state

    return redirect(authorization_url)


@login_required
def google_oauth2callback(request):
    """View to receive the callback from Google OAuth authorization flow and store the resulting credentials."""
    # The flow parameters are single-use, so remove them from the session. Replay protection comes from the OAuth
    # `state` check in `fetch_token`; popping only stops leftover values from being reused after a completed flow.
    source_name = request.session.pop("SOURCE_NAME", None)
    client_secrets_file = request.session.pop("CLIENT_SECRETS_FILE", None)
    scopes = request.session.pop("SCOPES", None)
    state = request.session.pop("state", None)
    if not (source_name and client_secrets_file and state):
        messages.error(
            request, "Google authorization was not started from Nautobot. Start it again from the Notification Source."
        )
        return redirect("plugins:nautobot_circuit_maintenance:notificationsource_list")

    # Re-check permission when saving rather than trusting that the authorize step was allowed.
    notification_source = get_object_or_404(
        models.NotificationSource.objects.restrict(request.user, "change"), name=source_name
    )

    # Specify the state when creating the flow in the callback so that it can be
    # verified in the authorization server response.
    flow = google_auth_oauthlib.flow.Flow.from_client_secrets_file(client_secrets_file, scopes=scopes, state=state)
    flow.redirect_uri = (
        request.scheme
        + "://"
        + request.get_host()
        + reverse("plugins:nautobot_circuit_maintenance:google_oauth2callback")
    )
    # Use the authorization server's response to fetch the OAuth 2.0 tokens. This also rejects a mismatched `state`
    # and an authorization the user cancelled or denied on Google's consent page.
    try:
        flow.fetch_token(authorization_response=request.build_absolute_uri())
    except OAuth2Error as exc:
        logger.warning("Google authorization for %s failed: %s", notification_source.name, exc)
        messages.error(request, f"Google authorization failed: {exc.description or exc.error}")
        return redirect(notification_source.get_absolute_url())

    notification_source.token = flow.credentials
    notification_source.save()

    return redirect("plugins:nautobot_circuit_maintenance:notificationsource_validate", pk=notification_source.pk)
