"""Utilities shared by the modules of the app."""

from django.conf import settings


def get_app_settings():
    """Return the settings of the app from `PLUGINS_CONFIG`.

    Call it where a setting is used instead of keeping the result in a module, so tests can use `override_settings`.
    """
    return settings.PLUGINS_CONFIG.get("nautobot_circuit_maintenance", {})
