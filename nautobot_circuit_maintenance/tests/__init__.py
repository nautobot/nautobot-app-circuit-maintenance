"""Unit tests for nautobot_circuit_maintenance app."""

import socket
from unittest.mock import patch

_getaddrinfo = socket.getaddrinfo


def _refuse_external_hosts(host, *args, **kwargs):
    """Fail lookups of public host names at once, so that a test can never wait on, or depend on, the internet.

    Single-label names (`localhost`, or `db` and `redis` in the development environment) and loopback addresses
    still work, because Nautobot itself needs them.
    """
    name = host.decode() if isinstance(host, bytes) else host
    if name and "." in name and not name.startswith("127."):
        raise socket.gaierror(socket.EAI_NONAME, f"Tests must not use the network, but tried to reach {name!r}")
    return _getaddrinfo(host, *args, **kwargs)


patch("socket.getaddrinfo", _refuse_external_hosts).start()
