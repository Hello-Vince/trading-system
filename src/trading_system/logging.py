from __future__ import annotations

import logging
from collections.abc import MutableMapping, Sequence
from typing import Any, cast

import structlog

from trading_system.domain.observability import CORRELATION_KEYS, redact_mapping

_configured_secrets: tuple[str, ...] = ()


def _redact_log_event(
    _logger: Any, _method: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    redacted = redact_mapping(event_dict, secrets=_configured_secrets)
    event_dict.clear()
    event_dict.update(cast(dict[str, Any], redacted))
    return event_dict


def bind_trading_context(**values: object) -> None:
    bound: dict[str, str] = {}
    for key, value in values.items():
        if key not in CORRELATION_KEYS or value is None:
            continue
        bound[key] = str(value)
    if bound:
        structlog.contextvars.bind_contextvars(**bound)


def configure_logging(level: str, secrets: Sequence[str] = ()) -> None:
    global _configured_secrets
    _configured_secrets = tuple(
        secret for secret in secrets if secret and len(secret) >= 8
    )
    logging.basicConfig(level=level, format="%(message)s")
    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.StackInfoRenderer(),
            structlog.processors.format_exc_info,
            _redact_log_event,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(
            logging.getLevelNamesMapping()[level]
        ),
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=True,
    )
