"""
Structured logging configuration with secret redaction.

Provides JSON and text formatters with automatic redaction of sensitive data.
"""

import logging
import sys
import re
from typing import Any, Dict
from datetime import datetime


# Secrets to redact (case-insensitive patterns)
SECRET_PATTERNS = [
    r'(api[_-]?key["\']?\s*[:=]\s*["\']?)([^"\'}\s,]+)',
    r'(api[_-]?secret["\']?\s*[:=]\s*["\']?)([^"\'}\s,]+)',
    r'(password["\']?\s*[:=]\s*["\']?)([^"\'}\s,]+)',
    r'(token["\']?\s*[:=]\s*["\']?)([^"\'}\s,]+)',
    r'(Authorization[:\s]+Bearer\s+)(\S+)',
]


def redact_secrets(text: str) -> str:
    """
    Redact secrets from log messages.

    Args:
        text: Log message text

    Returns:
        Text with secrets replaced by [REDACTED]
    """
    result = text

    for pattern in SECRET_PATTERNS:
        result = re.sub(
            pattern,
            r'\1[REDACTED]',
            result,
            flags=re.IGNORECASE
        )

    return result


class SecretRedactingFormatter(logging.Formatter):
    """Logging formatter that redacts secrets."""

    def format(self, record: logging.LogRecord) -> str:
        """Format log record with secret redaction."""
        # Format the message normally first
        formatted = super().format(record)

        # Redact secrets
        return redact_secrets(formatted)


class JSONFormatter(SecretRedactingFormatter):
    """JSON logging formatter with secret redaction."""

    def format(self, record: logging.LogRecord) -> str:
        """Format log record as JSON."""
        import json

        log_data: Dict[str, Any] = {
            "timestamp": datetime.utcnow().isoformat() + "Z",
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        # Add exception info if present
        if record.exc_info:
            log_data["exception"] = self.formatException(record.exc_info)

        # Add extra fields
        if hasattr(record, "extra"):
            log_data.update(record.extra)

        # Add context from record
        for key in ["venue", "symbol", "trade_id", "opportunity_id"]:
            if hasattr(record, key):
                log_data[key] = getattr(record, key)

        # Convert to JSON
        json_str = json.dumps(log_data, default=str)

        # Redact secrets
        return redact_secrets(json_str)


class TextFormatter(SecretRedactingFormatter):
    """Text logging formatter with secret redaction."""

    def __init__(self):
        """Initialize text formatter."""
        fmt = "%(asctime)s - %(name)s - %(levelname)s - %(message)s"
        super().__init__(fmt=fmt, datefmt="%Y-%m-%d %H:%M:%S")


def setup_logging(log_level: str = "INFO", log_format: str = "json"):
    """
    Setup application logging.

    Args:
        log_level: Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL)
        log_format: Log format ("json" or "text")
    """
    # Get root logger
    root_logger = logging.getLogger()
    root_logger.setLevel(getattr(logging, log_level.upper()))

    # Remove existing handlers
    for handler in root_logger.handlers[:]:
        root_logger.removeHandler(handler)

    # Create console handler
    console_handler = logging.StreamHandler(sys.stdout)
    console_handler.setLevel(getattr(logging, log_level.upper()))

    # Set formatter
    if log_format == "json":
        formatter = JSONFormatter()
    else:
        formatter = TextFormatter()

    console_handler.setFormatter(formatter)

    # Add handler to root logger
    root_logger.addHandler(console_handler)

    # Reduce noise from external libraries
    logging.getLogger("urllib3").setLevel(logging.WARNING)
    logging.getLogger("websockets").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("asyncio").setLevel(logging.WARNING)

    # Log startup message
    root_logger.info(
        f"Logging initialized: level={log_level}, format={log_format}"
    )


# Convenience function for structured logging
def log_structured(
    logger: logging.Logger,
    level: str,
    message: str,
    **kwargs
):
    """
    Log a structured message with additional context.

    Args:
        logger: Logger instance
        level: Log level (debug, info, warning, error, critical)
        message: Log message
        **kwargs: Additional context fields
    """
    log_func = getattr(logger, level.lower())
    log_func(message, extra=kwargs)
