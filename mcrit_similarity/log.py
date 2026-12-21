"""Logging that works inside Binary Ninja and in unit tests."""

from __future__ import annotations

import functools
import logging

from mcrit_similarity import LOGGER_NAME

_python_logger = logging.getLogger(LOGGER_NAME)


@functools.cache
def _bn_logger():
    try:
        from binaryninja import Logger

        return Logger(0, LOGGER_NAME)
    except Exception:
        return None


def _log(bn_method: str, level: int, message: str) -> None:
    logger = _bn_logger()
    if logger is not None:
        getattr(logger, bn_method)(message)
    else:
        _python_logger.log(level, message)


log_info = functools.partial(_log, "log_info", logging.INFO)
log_warn = functools.partial(_log, "log_warn", logging.WARNING)
log_error = functools.partial(_log, "log_error", logging.ERROR)
log_debug = functools.partial(_log, "log_debug", logging.DEBUG)
