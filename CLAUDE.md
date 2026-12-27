# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What This Is

A Nautobot App (Django app, `nautobot_circuit_maintenance`) that reads provider maintenance emails, parses them with the separate [circuit-maintenance-parser](https://github.com/networktocode/circuit-maintenance-parser) library, and creates or updates maintenance records tied to Nautobot Circuits. Provider-specific email parsing belongs in that library, not here.

## Commands

Everything goes through `invoke` (`tasks.py`). By default each task runs inside the `nautobot` container (`exec` if it is running, a one-off `run` otherwise), so build the image first. Set `INVOKE_NAUTOBOT_CIRCUIT_MAINTENANCE_LOCAL=true` to run on the host instead, as CI does for the non-Django linters.

```shell
poetry install
poetry run invoke build                 # needed again after dependency changes
poetry run invoke start                 # Nautobot on :8080, live docs on :8001
poetry run invoke stop                  # `destroy` also deletes the database volume

poetry run invoke tests                 # linters (all but djhtml), docs build and unit tests; --lint-only skips the unit tests
poetry run invoke ruff --fix            # format and lint; --action format|lint for one of them
poetry run invoke pylint
poetry run invoke djlint                # also: yamllint, markdownlint, and `djhtml --check` (without --check it rewrites the templates)
poetry run invoke check-migrations
poetry run invoke makemigrations --name <name>
poetry run invoke build-and-check-docs  # mkdocs --strict; new pages must be added to nav in mkdocs.yml
```

Running a subset of tests (`unittest` builds the docs first unless told not to):

```shell
poetry run invoke unittest --skip-docs-build --keepdb --label nautobot_circuit_maintenance.tests.test_handler
poetry run invoke unittest --skip-docs-build --keepdb --pattern test_update_circuit_maintenance_unordered_notifications
```

### Quick check while you work

`--label` takes several modules separated by spaces. With `--keepdb`, only the first run creates the database, which takes a few minutes.

- **Pipeline** (`handle_notifications/`, `jobs/`): run this for any change to how emails are retrieved, matched or saved. It takes seconds, and it includes both Jobs run as a worker runs them.

  ```shell
  T=nautobot_circuit_maintenance.tests
  poetry run invoke unittest --skip-docs-build --keepdb --label "$T.test_handler $T.test_sources $T.test_sources_exchange $T.test_pipeline $T.test_jobs $T.test_job_runs"
  ```

- **`views.py`, `forms.py`, `tables.py`, `navigation.py`, templates:** `test_views`, `test_navigation`, and `test_google_oauth` for the Google authorization views.
- **`models.py`, `filters.py`, `api/`:** `test_models`, `test_filters`, `test_api`, `test_graphql` and `test_views`.
- **`metrics_app.py`:** `test_app_metrics`.
- **`custom_validators.py`, `template_content.py`, the `post_migrate` handlers in `__init__.py`:** no test checks them, so add one with any change.

### Before opening a PR

1. `poetry run invoke tests`, which also fails if the coverage is below `fail_under` in `pyproject.toml`. Raise that minimum when the coverage grows.
2. `poetry run towncrier check --compare-with origin/develop`.
3. For changes to queries, models or views, run the unit tests with MySQL and with `stable` too (see below). The generic view tests of Nautobot change between versions.
4. For a bug fix, undo the fix and check that the new test fails.

### Other environments

- If ports 8080 or 8001 are taken by another stack, set `INVOKE_NAUTOBOT_CIRCUIT_MAINTENANCE_EPHEMERAL_PORTS=1`; the assigned ports are written to `.service_ports.json`. It has no effect with `invoke.mysql.yml`, which has its own commented line for it.
- `INVOKE_NAUTOBOT_CIRCUIT_MAINTENANCE_NAUTOBOT_VER` and `..._PYTHON_VER` select the versions to build and test against. For MySQL, `cp invoke.mysql.yml invoke.yml`, and delete `invoke.yml` afterwards. CI tests the oldest supported Nautobot with PostgreSQL, and `stable` with PostgreSQL and MySQL.
- **Run `invoke stop` before changing the version or the database, then `invoke build`.** Commands use the `nautobot` container that is already running, so they would silently test the previous environment.

## Architecture

### Notification pipeline

The core flow is the `HandleCircuitMaintenanceNotifications` Job in `handle_notifications/handler.py`, which pulls from the sources in `handle_notifications/sources.py`:

1. `get_since_reference` picks the start time: the Job's lookback inputs, else the latest `RawNotification`, else `raw_notification_initial_days_since`.
2. `get_notifications` loops over `NotificationSource` records. `Source.init(name)` looks the name up in `PLUGINS_CONFIG` and picks a class from the URL scheme: `imap://` → `IMAP`, `ews://` → `ExchangeWebService` (optional `exchangelib` extra), `https://accounts.google.com` → `GmailAPIServiceAccount` or `GmailAPIOauth`, depending on the credentials file. New source types are added here.
3. The sender address is matched to a Provider through the Provider custom field `emails_circuit_maintenances`. Unmatched emails are dropped.
4. `process_raw_notification` runs in one transaction per notification, so one bad email does not stop the rest, and a dry run rolls back by raising `DryRunTransactionSkip`. It saves a `RawNotification` (skipped if the same subject, provider and stamp already exist), then calls the parser, choosing it by the Provider custom field `provider_parser_circuit_maintenances` or else the Provider name.
5. Each parsed maintenance creates or updates a `CircuitMaintenance` named `<provider name>-<maintenance id>`. Its `CircuitImpact` rows are synced to the notification's circuit IDs (matched case-insensitively within the Provider), and unknown circuit IDs become a warning `Note`. Notifications can arrive out of order; stale ones must not overwrite newer data, but are still stored as `ParsedNotification`.

Along the way, `source.tag_message(...)` reports a `MessageProcessingStatus`. It is a no-op except for Gmail, which applies the configured labels, so new exit paths in the pipeline should tag too. The labels are not part of the database transaction, so a dry run applies them as well.

### Configuration lives in two places

Source definitions and secrets are in `PLUGINS_CONFIG["nautobot_circuit_maintenance"]["notification_sources"]`, while `NotificationSource` rows hold only the name, `attach_all_providers`, the attached Providers and the Google OAuth token (pickled in `_token`). `post_migrate` handlers in `__init__.py` sync the two, **deleting `NotificationSource` rows that are not in the config**, and create the two Provider custom fields. This is why the source UI has no "add" button and the REST endpoint is read-only.

Read the settings with `get_app_settings()` from `utils.py` at the point of use. Do not keep the result in a module, because `override_settings` would not affect it. The exception is `metrics.enable`, which `ready()` reads once at startup.

### Other pieces

- `jobs/__init__.py` registers both Jobs, including the overlap Job in `jobs/location_search.py`. The class path of the notification Job is hard-coded in `CircuitMaintenanceUIViewSet.run_job` and stored in users' databases, so moving or renaming a Job class needs a migration (see `migrations/0013_rename_site_search_job.py`).
- `custom_validators.py` and `template_content.py` extend core Nautobot: validation of the Provider custom fields, and a maintenance panel on the Circuit page.
- `metrics_app.py` is registered only when `metrics.enable` is set, and needs the optional `nautobot-capacity-metrics` package.
- Every UI view of a model is a `NautobotUIViewSet` or is built from its mixins, except the dashboard (`ObjectListView`). `NotificationSource` and `ParsedNotification` use the UI component framework (`object_detail_content`), while the other detail pages use templates. A view set only finds a template named `<model>_retrieve.html`, so `note.html` is not used and the Note page shows only the title (#395 replaces it).

### Tests

- `tests/utils.py` has `MockedJob` and `get_mocked_logger()` for calling pipeline functions without running a Job. Every call goes through a real logger, so a wrong call fails as it would in production. `override_app_settings(self, name=value)` changes settings of the app until the end of the test.
- Mock the clients of email servers with `create_autospec` or `autospec=True`, never with a plain `Mock`, which accepts calls that the real client rejects. A test must never reach the network.
- `generate_email_notification` in `tests/test_handler.py` builds realistic iCalendar notifications, and other modules reuse it. Give each email its own date when the order matters.
- `test_pipeline.py` has the rules that hold for any email: the result does not depend on the order or the number of runs, a dry run saves nothing, and a wrong email does not stop the rest. Add new rules there.
- `test_job_runs.py` runs the Jobs through Nautobot. It uses `TestCase`, because `TransactionTestCase` empties the database and breaks the next run with `--keepdb`.
- `test_views.py` is mostly the generic view tests of Nautobot. Do not replace one with an empty method: skip it with a specific reason.
- `test_responses.py` has what the pages and the REST API respond with beyond those: the content of each page, what a user without permission gets, and what must never be returned, such as the OAuth token.
- `test_performance.py` requests each page and endpoint, adds rows, and fails if the second request needs more queries. The failure lists the added queries. Fix it with `select_related` or `prefetch_related` in the view, and add new pages and endpoints there. It does not measure time, which depends on the machine.

## Contributing Conventions

- Work branches from `develop`. Fixes for older Nautobot versions go to the latest `ltm-<major.minor>` branch.
- Every PR to `develop` needs a towncrier fragment, `changes/<issue or PR number>.<type>`, written as full past-tense sentences, one release note per line. Besides the usual types, this repo has `breaking`, `dependencies`, `documentation` and `housekeeping` (see `[tool.towncrier]` in `pyproject.toml`). Check with `poetry run towncrier check --compare-with origin/develop`.
- Release notes in `docs/admin/release_notes/` are generated from the fragments at release time; do not add entries for unreleased changes by hand.
