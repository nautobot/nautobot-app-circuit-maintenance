"""Test utilities."""

import logging
from unittest.mock import Mock, create_autospec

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


def assert_called_with_substring(mock, substring):
    """Helper function to check for substrings in mock called args."""
    for call_args in mock.call_args_list:
        args, _ = call_args
        for arg in args:
            if substring in arg:
                return
    raise AssertionError(f"Expected substring '{substring}' not found in any call arguments.")
