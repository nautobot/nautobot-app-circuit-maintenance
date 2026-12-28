"""Guardrails for the wiring between models, forms, filters, tables, views, URLs, menus and templates.

Every check walks the models and routes that the app registers, so new ones are covered without touching this file.
`docs/dev/guardrails.md` lists the past bugs behind each check.
"""

import datetime
import re
import sys
import uuid
import warnings
from pathlib import Path
from unittest.mock import patch

from django import forms as django_forms
from django.apps import apps
from django.contrib.contenttypes.models import ContentType
from django.db import models as django_models
from django.template import VariableDoesNotExist
from django.template import base as template_base
from django.test import override_settings
from django.urls import resolve, reverse
from django.utils import formats, timezone
from nautobot.apps.testing import TestCase
from nautobot.apps.utils import get_route_for_model
from nautobot.extras.choices import CustomFieldTypeChoices
from nautobot.extras.models import CustomField, ObjectChange

from nautobot_circuit_maintenance import filters, urls
from nautobot_circuit_maintenance.api import urls as api_urls
from nautobot_circuit_maintenance.models import CircuitImpact, CircuitMaintenance, RawNotification
from nautobot_circuit_maintenance.navigation import menu_items

from .utils import create_sample_objects

APP_LABEL = "nautobot_circuit_maintenance"
APP_MODELS = list(apps.get_app_config(APP_LABEL).get_models())
UI_VIEWSETS = [viewset for _, viewset, _ in urls.router.registry]
API_VIEWSETS = [viewset for _, viewset, _ in api_urls.router.registry]
FILTERSETS = [
    value for name, value in vars(filters).items() if name.endswith("FilterSet") and name != "NautobotFilterSet"
]
EXTRA_FIELD_PREFIXES = ("cf_", "cpf_", "cr_")

# Deleting a core object also deletes these records of ours. Anything else has to survive, usually with `SET_NULL`.
APPROVED_CASCADES_FROM_CORE = {"CircuitImpact.circuit"}


class ModelWiringTest(TestCase):
    """Checks on every model."""

    @classmethod
    def setUpTestData(cls):
        cls.samples = create_sample_objects()

    def test_samples_cover_every_model(self):
        """The other checks can only see models that have a sample."""
        self.assertEqual(set(self.samples), set(APP_MODELS), "Add the new model to `create_sample_objects()`.")

    def test_core_deletions_do_not_cascade(self):
        """Deleting a core object, such as a Provider, does not silently delete our records."""
        cascades = {
            f"{model.__name__}.{field.name}"
            for model in APP_MODELS
            for field in model._meta.get_fields()
            if isinstance(field, django_models.ForeignKey)
            and field.remote_field.on_delete is django_models.CASCADE
            and field.related_model._meta.app_label != APP_LABEL
        }
        self.assertEqual(cascades, APPROVED_CASCADES_FROM_CORE)

    def test_longest_representation_fits_the_change_log(self):
        """`str()` of an object with the longest possible values can be stored in the change log."""
        limit = ObjectChange._meta.get_field("object_repr").max_length

        def fill(instance, follow=True):
            for field in instance._meta.concrete_fields:
                if isinstance(field, django_models.CharField) and field.max_length and not field.choices:
                    setattr(instance, field.attname, "x" * field.max_length)
                elif follow and isinstance(field, django_models.ForeignKey) and getattr(instance, field.name):
                    fill(getattr(instance, field.name), follow=False)

        for model, instance in self.samples.items():
            with self.subTest(model=model.__name__):
                fill(instance)
                self.assertLessEqual(len(str(instance)), limit)


class RouteWiringTest(TestCase):
    """Checks on every URL."""

    @classmethod
    def setUpTestData(cls):
        cls.samples = create_sample_objects()

    def _routes(self):
        """Yield the full name, the arguments and the model of every UI and REST API URL of the app."""
        models_by_name = {model._meta.model_name: model for model in APP_MODELS}
        for namespace, patterns in (
            (f"plugins:{APP_LABEL}", urls.urlpatterns),
            (f"plugins-api:{APP_LABEL}-api", api_urls.urlpatterns),
        ):
            for pattern in patterns:
                argument_names = set(pattern.pattern.regex.groupindex)
                if "format" in argument_names:
                    continue
                model = models_by_name.get(re.split("[_-]", pattern.name)[0])
                pk = str(self.samples[model].pk) if model else str(uuid.uuid4())
                yield (
                    f"{namespace}:{pattern.name}",
                    {name: pk if name.endswith("pk") else "Sample Source" for name in argument_names},
                    model,
                )

    def test_urls_are_not_shadowed(self):
        """Every URL leads to its own view, and not to an earlier pattern that also matches."""
        for name, kwargs, _ in self._routes():
            with self.subTest(route=name):
                match = resolve(reverse(name, kwargs=kwargs or None))
                self.assertEqual(f"{match.namespace}:{match.url_name}", name)

    def test_every_model_has_a_detail_page_and_an_api(self):
        """`get_absolute_url()` and the REST API lead to a view of the same model."""
        ui_models = {viewset.queryset.model for viewset in UI_VIEWSETS}
        api_models = {viewset.queryset.model for viewset in API_VIEWSETS}
        for model, instance in self.samples.items():
            with self.subTest(model=model.__name__):
                match = resolve(instance.get_absolute_url())
                view = getattr(match.func, "cls", None) or match.func.view_class
                self.assertIs(view.queryset.model, model)
                self.assertIn(model, api_models)
                reverse(get_route_for_model(model, "list", api=True))
                if model in ui_models:
                    reverse(get_route_for_model(model, "list"))

    @override_settings(EXEMPT_VIEW_PERMISSIONS=[])
    def test_no_url_is_open_without_permission(self):
        """No URL shows anything to a visitor who is not logged in, or to a user without any permission."""
        public = {f"plugins:{APP_LABEL}:docs"}
        harmless = {
            f"plugins:{APP_LABEL}:google_oauth2callback",  # Only reports that no authorization is in progress.
            f"plugins-api:{APP_LABEL}-api:api-root",  # Only lists the names of the endpoints.
        }
        for client, allowed in ((self.client_class(), public), (self.client, public | harmless)):
            for name, kwargs, _ in self._routes():
                if name in allowed:
                    continue
                with self.subTest(route=name, logged_in=client is self.client):
                    response = client.get(reverse(name, kwargs=kwargs or None))
                    if response.status_code == 302:
                        self.assertIn("login", response.url)
                    else:
                        self.assertIn(response.status_code, (401, 403, 404, 405))

    def test_menu_items_need_the_permission_of_their_page(self):
        """A menu item is shown exactly to the users who can open the page."""
        for item in (item for tab in menu_items for group in tab.groups for item in group.items):
            with self.subTest(item=item.name):
                match = resolve(item.link)
                view = getattr(match.func, "cls", None) or match.func.view_class
                self.assertEqual(set(item.permissions), {f"{APP_LABEL}.view_{view.queryset.model._meta.model_name}"})


class FormAndFilterWiringTest(TestCase):
    """Checks on the forms, filters, tables and serializers of every view."""

    @classmethod
    def setUpTestData(cls):
        cls.samples = create_sample_objects()

    def _sample_value(self, form_field):
        """Return a value that the form field accepts, or `None` if none is known."""
        if hasattr(form_field, "queryset"):
            candidates = [getattr(instance, "pk", None) for instance in form_field.queryset[:1]]
        else:
            choices = [choice[0] for choice in getattr(form_field, "choices", []) if choice[0] not in ("", None)]
            candidates = [*choices[:1], "2026-01-31T00:00:00Z", "2026-01-31", "true", "1", str(uuid.uuid4()), "sample"]
        for candidate in candidates:
            for value in (candidate, [candidate]):
                try:
                    if form_field.clean(value) not in ("", None, []):
                        return value
                except (django_forms.ValidationError, TypeError, ValueError, AttributeError):
                    continue
        return None

    def test_view_components_belong_to_the_model(self):
        """The filters, forms, tables and serializers of a view are the ones of its model."""
        for viewset in UI_VIEWSETS + API_VIEWSETS:
            model = viewset.queryset.model
            for attribute in (
                "filterset_class",
                "filterset_form_class",
                "table_class",
                "serializer_class",
                "form_class",
            ):
                component = getattr(viewset, attribute, None)
                with self.subTest(view=viewset.__name__, attribute=attribute):
                    if component is None:
                        required = ["filterset_class", "serializer_class"]
                        if viewset in UI_VIEWSETS:
                            required += ["filterset_form_class", "table_class"]
                        self.assertNotIn(attribute, required, "Without it, users cannot filter or show the list.")
                        continue
                    meta = getattr(component, "_meta", None) or getattr(component, "Meta", None)
                    self.assertIs(getattr(component, "model", None) or meta.model, model)

    def test_every_filter_can_be_queried(self):
        """Every filter, including `q`, builds a query that the database accepts."""
        for filterset in FILTERSETS:
            for name, filter_field in filterset.base_filters.items():
                value = "sample" if name == "q" else self._sample_value(filter_field.field)
                if value is None:
                    continue
                with self.subTest(filterset=filterset.__name__, filter=name):
                    list(filterset({name: value}, filterset._meta.model.objects.all()).qs)

    def test_filter_forms_match_their_filters(self):
        """Every filter form field is optional, has a filter, and filters the list without an error."""
        self.user.is_superuser = True
        self.user.save()
        for viewset in UI_VIEWSETS:
            model = viewset.queryset.model
            list_url = reverse(f"plugins:{APP_LABEL}:{model._meta.model_name}_list")
            for name, field in viewset.filterset_form_class().fields.items():
                if name.startswith(EXTRA_FIELD_PREFIXES):
                    continue
                with self.subTest(form=viewset.filterset_form_class.__name__, field=name):
                    self.assertFalse(field.required, "Filter form fields must be optional.")
                    self.assertIn(name, viewset.filterset_class.base_filters, "There is no such filter.")
                    if name in {model_field.name for model_field in model._meta.fields if model_field.choices}:
                        self.assertIsInstance(field, django_forms.MultipleChoiceField)
                    value = self._sample_value(field)
                    if value is not None:
                        response = self.client.get(list_url, {name: value})
                        self.assertNotContains(response, "Invalid filters were specified")

    def test_bulk_edit_forms_match_their_model(self):
        """Bulk edit acts on the right model, needs no field, and only offers to clear what may be empty."""
        for viewset in UI_VIEWSETS:
            form_class = getattr(viewset, "bulk_update_form_class", None)
            if form_class is None:
                continue
            model = viewset.queryset.model
            form = form_class(model)
            with self.subTest(form=form_class.__name__):
                self.assertIs(form.fields["pk"].queryset.model, model)
                self.assertEqual([name for name, field in form.fields.items() if field.required and name != "pk"], [])
            for name in form.nullable_fields:
                if name.startswith(EXTRA_FIELD_PREFIXES):
                    continue
                with self.subTest(form=form_class.__name__, nullable_field=name):
                    self.assertTrue(model._meta.get_field(name).blank, "The model requires a value.")


class PageRenderingTest(TestCase):
    """Checks on the rendered pages of every model."""

    def setUp(self):
        super().setUp()
        self.user.is_superuser = True
        self.user.save()

    def _pages(self, samples):
        """Yield the URL of every page of the app that shows data."""
        yield reverse(f"plugins:{APP_LABEL}:circuitmaintenance_overview")
        yield samples[CircuitImpact].circuit.get_absolute_url()
        for viewset in UI_VIEWSETS:
            yield reverse(f"plugins:{APP_LABEL}:{viewset.queryset.model._meta.model_name}_list")
        for instance in samples.values():
            yield instance.get_absolute_url()

    def test_templates_only_use_attributes_that_exist(self):
        """No template of ours uses an attribute that the model does not have, which Django silently ignores."""
        used = set()
        for path in Path(filters.__file__).parent.rglob("templates/**/*.html"):
            for expression in re.findall(r"{[{%](.*?)[}%]}", path.read_text(encoding="utf-8")):
                used.update(re.findall(r"\.(\w+)", expression))
        missing = set()

        def record_failed_lookup(*_, **__):
            error = sys.exc_info()[1]
            if isinstance(error, VariableDoesNotExist) and isinstance(error.params[1], django_models.Model):
                name, instance = error.params
                if name in used:
                    missing.add(f"{type(instance).__name__}.{name}")

        with patch.object(template_base.logger, "debug", record_failed_lookup):
            for url in self._pages(create_sample_objects()):
                with self.subTest(url=url):
                    missing.clear()
                    self.assertHttpStatus(self.client.get(url), 200)
                    self.assertEqual(missing, set())

    def test_every_template_is_used(self):
        """Every template of ours is part of a page, and not replaced by a generic one because of its name."""
        rendered = set()
        for url in self._pages(create_sample_objects()):
            rendered.update(template.name for template in self.client.get(url).templates)
        ours = {f"{APP_LABEL}/{path.name}" for path in Path(filters.__file__).parent.rglob("templates/**/*.html")}
        self.assertEqual(ours - rendered, set())

    def test_pages_render_without_optional_relations(self):
        """Pages work, and have no links to nowhere, when the optional relations of an object are empty."""
        samples = create_sample_objects()
        RawNotification.objects.update(provider=None, source=None)
        for termination in samples[CircuitImpact].circuit.circuit_terminations.all():
            termination.delete()
        for url in self._pages(samples):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertHttpStatus(response, 200)
                self.assertNotRegex(response.content.decode(), r'<a href="">')

    def test_detail_pages_show_custom_fields(self):
        """The detail page of every model shows the custom fields that users add to it."""
        custom_field = CustomField.objects.create(
            type=CustomFieldTypeChoices.TYPE_TEXT, label="Guardrail Field", key="guardrail_field"
        )
        custom_field.content_types.set([ContentType.objects.get_for_model(model) for model in APP_MODELS])
        for model, instance in create_sample_objects().items():
            with self.subTest(model=model.__name__):
                self.assertContains(self.client.get(instance.get_absolute_url()), "Guardrail Field")

    def test_pages_use_aware_datetimes(self):
        """Pages never compare a time zone aware field to a naive datetime, which shifts the result by hours."""
        samples = create_sample_objects()
        with warnings.catch_warnings():
            warnings.filterwarnings("error", message=".*received a naive datetime", category=RuntimeWarning)
            for url in self._pages(samples):
                with self.subTest(url=url):
                    self.assertHttpStatus(self.client.get(url), 200)

    def test_notifications_show_when_they_were_received(self):
        """Pages show the date on which a notification was received, and not the one on which it was processed."""
        samples = create_sample_objects()
        notification = samples[RawNotification]
        notification.stamp = datetime.datetime(2001, 2, 3, tzinfo=datetime.timezone.utc)
        notification.validated_save()
        for model in (CircuitMaintenance, RawNotification):
            with self.subTest(model=model.__name__):
                response = self.client.get(samples[model].get_absolute_url())
                self.assertContains(response, formats.localize(timezone.localtime(notification.stamp)))

    def test_related_objects_link_to_each_other(self):
        """The pages of a maintenance and of its circuit link to each other, and to both sides of the circuit."""
        samples = create_sample_objects()
        maintenance, circuit = samples[CircuitMaintenance], samples[CircuitImpact].circuit
        related = [circuit, circuit.provider, circuit.circuit_termination_a.location]
        related.append(circuit.circuit_termination_z.provider_network)
        response = self.client.get(maintenance.get_absolute_url())
        for instance in related:
            with self.subTest(maintenance_page=str(instance)):
                self.assertContains(response, f'href="{instance.get_absolute_url()}"')
        self.assertContains(self.client.get(circuit.get_absolute_url()), f'href="{maintenance.get_absolute_url()}"')
