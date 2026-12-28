"""Guardrails that inspect the source code, for mistakes that no off-the-shelf lint rule covers.

Every check finds what it inspects by itself, so new code is covered without touching this file. `docs/dev/guardrails.md`
lists the past bugs behind each check.
"""

import ast
import json
import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path

import jsonschema
from django.conf import settings
from django.core.management import get_commands
from django.urls import NoReverseMatch, reverse
from nautobot.apps.testing import TestCase

from nautobot_circuit_maintenance import CircuitMaintenanceConfig
from nautobot_circuit_maintenance.enum import MessageProcessingStatus
from nautobot_circuit_maintenance.handle_notifications import sources

PACKAGE_DIR = Path(__file__).resolve().parent.parent
PROJECT_DIR = PACKAGE_DIR.parent
TEMPLATES = sorted((PACKAGE_DIR / "templates").rglob("*.html"))
MODULES = [path for path in sorted(PACKAGE_DIR.rglob("*.py")) if "tests" not in path.relative_to(PACKAGE_DIR).parts]
SAMPLE_URL_ARGUMENTS = {"pk": "00000000-0000-0000-0000-000000000000"}


def _calls(tree):
    """Yield every call in a syntax tree, with the bare name of what is called."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            yield node, getattr(node.func, "attr", getattr(node.func, "id", None))


def _all_subclasses(cls):
    """Return every direct and indirect subclass of a class."""
    return {cls} | {descendant for child in cls.__subclasses__() for descendant in _all_subclasses(child)}


def _absolute_imports(tree):
    """Yield the name of every module that is imported with its full name."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and not node.level:
            yield node.module


class PythonSourceTest(TestCase):
    """Checks on the Python code of the app."""

    def test_literal_url_lookups_resolve(self):
        """Every `reverse()` and `redirect()` to a literal URL name uses a name and arguments that exist."""
        checked = 0
        for path in MODULES:
            for call, function in _calls(ast.parse(path.read_text(encoding="utf-8"))):
                if function not in ("reverse", "redirect") or not call.args:
                    continue
                name = call.args[0]
                if not isinstance(name, ast.Constant) or ":" not in str(name.value):
                    continue
                keywords = {keyword.arg: keyword.value for keyword in call.keywords}
                arguments = keywords if function == "redirect" else {}
                if isinstance(keywords.get("kwargs"), ast.Dict):
                    keys = [key.value for key in keywords["kwargs"].keys]
                    arguments = dict(zip(keys, keywords["kwargs"].values, strict=True))
                kwargs = {
                    key: value.value if isinstance(value, ast.Constant) else SAMPLE_URL_ARGUMENTS.get(key, "sample")
                    for key, value in arguments.items()
                }
                args = [SAMPLE_URL_ARGUMENTS["pk"] for _ in getattr(keywords.get("args"), "elts", [])]
                with self.subTest(path=path.name, line=call.lineno, url=name.value):
                    try:
                        reverse(name.value, args=args or None, kwargs=kwargs or None)
                    except NoReverseMatch as error:
                        self.fail(str(error))
                    checked += 1
        self.assertGreater(checked, 0, "Found no URL lookups at all, so this test needs an update.")

    def test_google_api_requests_handle_errors(self):
        """Every request sent to the Google API is made where a transient `HttpError` is handled."""
        tree = ast.parse(Path(sources.__file__).read_text(encoding="utf-8"))
        functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef)]
        checked = 0
        for function in functions:
            handled = {
                getattr(handler.type, "id", None)
                for handler in ast.walk(function)
                if isinstance(handler, ast.ExceptHandler)
            }
            for call, name in _calls(function):
                if name == "execute":
                    checked += 1
                    self.assertIn(
                        "HttpError", handled, f"{function.name}() line {call.lineno}: use `_execute_with_retries()`."
                    )
        self.assertGreater(checked, 0, "Found no Google API requests at all, so this test needs an update.")

    def test_source_credentials_are_hidden_from_logs(self):
        """No Notification Source shows a credential in its `repr()`, because sources and notifications are logged."""
        secret_name = re.compile("password|secret|token|credential|key", re.IGNORECASE)
        for source_class in _all_subclasses(sources.Source):
            for name, field in source_class.model_fields.items():
                if secret_name.search(name) and name != "credentials_file":
                    with self.subTest(source=source_class.__name__, field=name):
                        self.assertFalse(field.repr, "Declare it with `Field(..., repr=False)`.")

    def test_migrations_only_import_the_framework(self):
        """Migrations run forever, so they must not depend on packages that the app may stop using."""
        allowed = {"django", "nautobot", "taggit", *sys.stdlib_module_names}  # Nautobot's own models need `taggit`.
        for path in sorted((PACKAGE_DIR / "migrations").glob("*.py")):
            for module in _absolute_imports(ast.parse(path.read_text(encoding="utf-8"))):
                with self.subTest(migration=path.name, module=module):
                    self.assertIn(module.split(".")[0], allowed)

    def test_imported_packages_are_declared(self):
        """Every package that the app imports is a dependency of the app, or of Nautobot, and not just present."""
        declared = {
            re.match(r"[\w.-]+", requirement).group().lower().replace("_", "-")
            for package in ("nautobot", "nautobot-circuit-maintenance")
            for requirement in metadata.requires(package)
        }
        # Compare files and not package names, because several distributions share the `google` package.
        available = {
            str(file)
            for distribution in metadata.distributions()
            if distribution.metadata["Name"].lower().replace("_", "-") in declared
            for file in distribution.files or []
        }
        for path in MODULES:
            for name in _absolute_imports(ast.parse(path.read_text(encoding="utf-8"))):
                if name.split(".")[0] in {*sys.stdlib_module_names, "nautobot", PACKAGE_DIR.name}:
                    continue
                file = name.replace(".", "/")
                with self.subTest(module=path.name, imported=name):
                    self.assertTrue(
                        {f"{file}.py", f"{file}/__init__.py"} & available, f"Declare the dependency that has {name}"
                    )

    def test_app_loads_without_optional_dependencies_or_deprecated_classes(self):
        """Nautobot starts when `exchangelib` is not installed, and the app uses no deprecated Nautobot class."""
        script = """
import sys, warnings
sys.modules["exchangelib"] = None
import nautobot
with warnings.catch_warnings(record=True) as caught:
    warnings.simplefilter("always")
    nautobot.setup(sys.argv[1])
    import nautobot.core.urls
    import nautobot_circuit_maintenance.jobs
found = {
    str(warning.message)
    for warning in caught
    if "nautobot_circuit_maintenance" in warning.filename
    and ("Nautobot" in str(warning.message) or warning.category.__module__.startswith("django"))
}
sys.exit("\\n".join(sorted(found)) or 0)
"""
        result = subprocess.run(
            [sys.executable, "-c", script, settings.SETTINGS_PATH],
            capture_output=True,
            text=True,
            check=False,
            timeout=120,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-3000:])


class TemplateSourceTest(TestCase):
    """Checks on the HTML templates of the app."""

    def test_links_have_a_text(self):
        """No link is closed before its text, which would leave nothing to click on."""
        for path in TEMPLATES:
            with self.subTest(template=path.name):
                self.assertEqual(re.findall(r"<a\b[^>]*>\s*</a>", path.read_text(encoding="utf-8")), [])

    def test_url_tags_resolve(self):
        """Every `{% url %}` tag uses a URL name and arguments that exist."""
        for path in TEMPLATES:
            for name, arguments in re.findall(r"{%\s*url\s+'([^']+)'([^%]*)%}", path.read_text(encoding="utf-8")):
                keys = re.findall(r"(\w+)=", arguments)
                with self.subTest(template=path.name, url=name):
                    try:
                        reverse(name, kwargs={key: SAMPLE_URL_ARGUMENTS.get(key, "sample") for key in keys} or None)
                    except NoReverseMatch as error:
                        self.fail(str(error))


class DocumentationTest(TestCase):
    """Checks on the documentation."""

    def setUp(self):
        super().setUp()
        if not (PROJECT_DIR / "docs").is_dir():
            self.skipTest("The documentation sources are not available.")

    def test_readme_images_are_absolute(self):
        """PyPI also shows the README, and relative images are broken there."""
        readme = (PROJECT_DIR / "README.md").read_text(encoding="utf-8")
        images = re.findall(r"!\[[^\]]*\]\(([^)\s]+)", readme) + re.findall(r"<img[^>]*\bsrc=\"([^\"]+)", readme)
        self.assertNotEqual(images, [])
        self.assertEqual([image for image in images if not image.startswith("https://")], [])

    def test_documented_commands_exist(self):
        """Every `nautobot-server` command shown in the documentation is a real command."""
        commands = set(get_commands()) | {"init", "start", "test"}
        for path in sorted((PROJECT_DIR / "docs").rglob("*.md")):
            if "release_notes" in path.parts:
                continue
            for command in re.findall(r"nautobot-server[ \t]+([a-z][\w-]*)", path.read_text(encoding="utf-8")):
                with self.subTest(page=path.name, command=command):
                    self.assertIn(command, commands | {"rqw"})


class ConfigurationSchemaTest(TestCase):
    """Checks on the schema that `invoke validate-app-config` uses."""

    @classmethod
    def setUpTestData(cls):
        """Load the schema."""
        cls.schema = json.loads((PACKAGE_DIR / "app-config-schema.json").read_text(encoding="utf-8"))

    def test_schema_has_every_setting(self):
        """Every setting that the code reads is in the schema, with the same default."""
        source_schema = self.schema["properties"]["notification_sources"]["items"]
        documented = {
            **self.schema["properties"],
            **self.schema["properties"]["metrics"]["properties"],
            **source_schema["properties"],
        }
        pattern = re.compile(r"""(?:PLUGIN_SETTINGS|config|notification_source|\{\}\))\.get\(\s*"(\w+)""")
        used = {name for path in MODULES for name in pattern.findall(path.read_text(encoding="utf-8"))}
        self.assertIn("folder", used)
        self.assertEqual(used - set(documented), set())
        for name, default in CircuitMaintenanceConfig.default_settings.items():
            with self.subTest(setting=name):
                self.assertEqual(documented[name]["default"], default)
        labels = source_schema["properties"]["labels"]["properties"]
        self.assertEqual(set(labels), {status.value for status in MessageProcessingStatus})

    def test_schema_rejects_mistakes(self):
        """A configuration with a misspelled, missing or badly typed setting is not valid."""
        source = {"name": "mailbox", "url": "imap://localhost", "account": "me", "secret": "a"}
        jsonschema.validate({"notification_sources": [source]}, self.schema)
        for mistake in (
            {"dashboard_days": 30},
            {"dashboard_n_days": "30"},
            {"notification_sources": source},
            {"notification_sources": [{**source, "password": "a"}]},
            {"notification_sources": [{"name": "mailbox"}]},
            {"metrics": {"enabled": True}},
        ):
            with self.subTest(mistake=mistake), self.assertRaises(jsonschema.ValidationError):
                jsonschema.validate(mistake, self.schema)
