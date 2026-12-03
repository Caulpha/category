"""Application diagnostics.

Wide ``except Exception`` handlers at UI and worker boundaries are sometimes
unavoidable.  Silent ``pass`` is not: it hides configuration, draft and
indexing failures that users later experience as missing data.  This module
provides one logging boundary shared by those handlers.
"""

from __future__ import annotations

import logging
import os
import threading
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOGGER_NAME = "category"
_LOG_MAX_BYTES = 1_000_000
_LOG_BACKUP_COUNT = 3
_configure_lock = threading.Lock()
_configured = False

logger = logging.getLogger(LOGGER_NAME)
logger.setLevel(logging.DEBUG)
# Keep propagation enabled so test runners and an embedding process can
# observe records; configure_logging() deliberately does not touch root.
logger.propagate = True
logger.addHandler(logging.NullHandler())


def log_path() -> Path:
    """Return the log file location, respecting XDG state and test overrides."""

    override = os.environ.get("CATEGORY_LOG_PATH")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "state"
    return root / "category" / "category.log"


def configure_logging() -> None:
    """Install the file handler once; fall back to stderr when unavailable."""

    global _configured
    with _configure_lock:
        if _configured:
            return
        formatter = logging.Formatter(
            "%(asctime)s %(levelname)s %(name)s [%(threadName)s]: %(message)s"
        )
        handler: logging.Handler
        try:
            path = log_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            handler = RotatingFileHandler(
                path,
                maxBytes=_LOG_MAX_BYTES,
                backupCount=_LOG_BACKUP_COUNT,
                encoding="utf-8",
            )
        except OSError:
            handler = logging.StreamHandler()
        handler.setLevel(logging.DEBUG)
        handler.setFormatter(formatter)
        logger.addHandler(handler)
        _configured = True


def report_exception(
    context: str, exc: BaseException, *, level: str = "warning"
) -> None:
    """Record an exception handled at a boundary, with its traceback."""

    numeric = getattr(logging, level.upper(), logging.WARNING)
    logger.log(
        numeric,
        "%s: %s",
        context,
        exc,
        exc_info=(type(exc), exc, exc.__traceback__),
    )


def reset_for_testing() -> None:
    """Drop configured handlers so a test can point at a temporary log file."""

    global _configured
    with _configure_lock:
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()
        logger.addHandler(logging.NullHandler())
        _configured = False
