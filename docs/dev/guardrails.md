# Guardrails

These automated checks exist because this app has broken in the same ways more than once. Each one covers a whole kind of mistake instead of one past bug, and finds what it has to check by itself, for example by walking all registered models and views. New code is therefore covered without extra work.

## What Runs

| Check | How to run it | What it stops | Past bugs |
| --- | --- | --- | --- |
| Ruff rules | `invoke ruff --action lint` | Naive datetimes (`DTZ`), catching `IntegrityError` inside a transaction (`TID251`), a `None` default on a parameter that does not allow it (`RUF013`), likely bugs (`B`, `PIE`, `PLE`, `DJ`) | #104, #107, #108, #118 |
| Types | `invoke mypy` | Wrong arguments, assigning to a method, a possible `None` or an attribute that a class does not have | #74, #100 |
| Template indentation | `invoke djhtml --check` | Templates whose indentation hides their structure. `invoke djhtml` fixes them | |
| App configuration | `invoke validate-app-config` | A development configuration that does not match `app-config-schema.json` | |
| Source code | `invoke unittest --label nautobot_circuit_maintenance.tests.test_guardrails_static` | URL names that do not exist, undeclared dependencies, a crash without `exchangelib`, deprecated Nautobot classes, credentials in logs, third-party imports in migrations, Gmail requests without a retry, links without text, relative README images, documented commands that do not exist, settings that are missing from `app-config-schema.json` | #11, #19, #62, #217, #263, #267, #278, #289, #298, #305, #323, #332, #336, #348, #370 |
| Wiring | `invoke unittest --label nautobot_circuit_maintenance.tests.test_guardrails_wiring` | Forms, filters, tables, views, permissions, menus and templates that do not match their model or each other, and pages without custom fields | #24, #32, #57, #58, #61, #112, #130, #133, #134, #157, #198, #222, #302, #312, #377, #426 |
| Pipeline | `invoke unittest --label nautobot_circuit_maintenance.tests.test_guardrails_pipeline` | Emails that stop the Job, are lost, are processed twice or in the wrong order, in the whole Job with fake IMAP, Gmail and Exchange servers | #8, #42, #45, #46, #53, #74 to #77, #81, #84, #85, #99, #122, #123, #126, #140 to #143, #146, #147, #152, #158, #162, #163, #166, #168, #172, #199, #216, #220, #221 |

`tests/__init__.py` also refuses to look up public host names, so a test that needs the internet fails at once and does not hang. The loggers in `tests/utils.py` reject the calls that a real logger rejects.

## When a Check Fails

Fix the code, not the check. These are the places where a deliberate exception belongs:

- **A new model**: add a complete instance to `create_sample_objects()` in `tests/utils.py`. A test fails until you do.
- **A foreign key to a Nautobot model that has to cascade**: add it to `APPROVED_CASCADES_FROM_CORE` in `tests/test_guardrails_wiring.py`.
- **A URL that everybody may open**: add it to `public` in `test_no_url_is_open_without_permission`.
- **A new setting**: add it to `app-config-schema.json`, with the default from `default_settings` if it has one.
- **A new kind of notification source**: add its configuration to `SOURCE_CONFIGS` in `tests/test_guardrails_pipeline.py`, with a fake server that is as strict as the real one.
- **An undeclared dependency**: declare it in `pyproject.toml`, then run `invoke lock` and `invoke build`, because the test reads the installed package.

After you fix a bug, ask which of these checks should have found it, and extend that one if you can. For an email that broke the Job, that is usually one line in `test_unusual_emails_do_not_stop_the_job`.

## What Is Not Covered

- Mistakes in the [parser library](https://github.com/networktocode/circuit-maintenance-parser), such as a wrong date in a provider's email.
- A value that exists but is the wrong one to show. Only the date of a notification (#112) and the two sides of a circuit (#198, #222) are checked.
- The layout of a page, and data that a migration changes or loses.
- Types of anything that comes from Nautobot or Django. Nautobot has no type information, so mypy treats those objects as `Any`, and only the tests see a wrong attribute on a model.
