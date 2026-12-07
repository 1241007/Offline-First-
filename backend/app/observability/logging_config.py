"""Structured logging configuration with correlation ID propagation."""

from __future__ import annotations

import logging

from app.middleware.correlation import correlation_id_var

LOG_FORMAT = "%(asctime)s [%(levelname)s] [%(correlation_id)s] %(name)s: %(message)s"


class CorrelationIdLogFilter(logging.Filter):
    """Inject the active request correlation ID onto every log record."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.correlation_id = correlation_id_var.get() or "-"
        return True


def configure_logging(level: int = logging.INFO) -> logging.Logger:
    """Configure root logging to include correlation IDs on all log records."""
    root_logger = logging.getLogger()
    root_logger.setLevel(level)

    if not root_logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter(LOG_FORMAT))
        root_logger.addHandler(handler)
    else:
        for handler in root_logger.handlers:
            if not type(handler).__module__.startswith("_pytest"):
                handler.setFormatter(logging.Formatter(LOG_FORMAT))

    for handler in root_logger.handlers:
        if not any(isinstance(f, CorrelationIdLogFilter) for f in handler.filters):
            handler.addFilter(CorrelationIdLogFilter())

    if not any(isinstance(f, CorrelationIdLogFilter) for f in root_logger.filters):
        root_logger.addFilter(CorrelationIdLogFilter())

    return root_logger
