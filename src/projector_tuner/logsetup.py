"""Redacted rotating file logging and uncaught exception hooks (stdlib only)."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path
import re
import sys
import threading

from projector_tuner.config import config_path

LOG_MAX_BYTES = 256 * 1024
LOG_BACKUPS = 2

_LOGGER_NAME = "projector_tuner"
_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"

# 1. Home directory paths (Windows single/double backslash or forward slash, Unix /home and /Users)
_WIN_HOME_RE = re.compile(
    r"(?i)[a-z]:(?:\\\\|\\|/)users(?:\\\\|\\|/)"
    # User folders may contain spaces: take the whole segment when a separator follows it.
    r"(?:[^\\/'\"<>|\r\n]+(?=[\\/])|[^\\/\s'\"<>|,]+)"
)
_UNIX_HOME_RE = re.compile(
    r"(?<![A-Za-z0-9_])/(?:home|Users)/[^/\s'\"<>|,]+"
)

# 2. ADB serials in list-repr, command-line -s, and adb error forms
_SERIAL_LIST_RE = re.compile(r"(['\"]-s['\"],\s*)(['\"])[^'\"]+\2")
_SERIAL_FLAG_RE = re.compile(r"(?<!\S)(-s\s+)(['\"]?)[^\s,'\"]+\2")
_SERIAL_DEVICE_RE = re.compile(r"(\bdevice\s+)(['\"])[^'\"]+\2")

# 3. mDNS / ADB device names starting with 'adb-' (excluding '_adb-...')
_MDNS_DEVICE_RE = re.compile(
    r"(?<![A-Za-z0-9_-])adb-[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+)*"
)

# 4. MAC addresses (colon or hyphen separated)
_MAC_RE = re.compile(
    r"(?<![0-9a-fA-F])[0-9a-fA-F]{2}(?:(?::[0-9a-fA-F]{2}){5}|(?:-[0-9a-fA-F]{2}){5})(?![0-9a-fA-F])"
)

# 5. IPv6 addresses (full 8 groups or compressed '::' form, optional brackets/port/zone)
_IPV6_CORE = (
    r"(?:(?:[0-9a-fA-F]{1,4}:){7}[0-9a-fA-F]{1,4}"
    r"|(?:[0-9a-fA-F]{1,4}:){1,7}:(?:[0-9a-fA-F]{1,4}(?::[0-9a-fA-F]{1,4})*)?"
    r"|:(?::[0-9a-fA-F]{1,4}){1,7})"
    r"(?:%[A-Za-z0-9_.-]+)?"
)
_IPV6_RE = re.compile(
    rf"(?:\[{_IPV6_CORE}\](?::\d{{1,5}})?|(?<![0-9a-zA-Z_:])(?:{_IPV6_CORE})(?![0-9a-zA-Z_:]))"
)

# 6. IPv4 addresses with optional :port
_OCTET = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_IPV4_RE = re.compile(rf"\b{_OCTET}(?:\.{_OCTET}){{3}}(?::\d{{1,5}})?\b")

# 7. Standalone 6-digit numbers (pairing codes)
_PAIR_CODE_RE = re.compile(r"(?<![0-9A-Za-z_])\d{6}(?![0-9A-Za-z_])")


def log_path() -> Path:
    """Return the default rotating log path next to config.json."""
    return config_path().parent / "projector-tuner.log"


def redact(text: str) -> str:
    """Best-effort redaction of addresses, MACs, serials, pairing codes, and user names."""
    if not text:
        return text
    out = _WIN_HOME_RE.sub("~", text)
    out = _UNIX_HOME_RE.sub("~", out)
    out = _SERIAL_LIST_RE.sub(r"\1\2<device>\2", out)
    out = _SERIAL_FLAG_RE.sub(r"\1\2<device>\2", out)
    out = _SERIAL_DEVICE_RE.sub(r"\1\2<device>\2", out)
    out = _MDNS_DEVICE_RE.sub("<device>", out)
    out = _MAC_RE.sub("<mac>", out)
    out = _IPV6_RE.sub("<ip>", out)
    out = _IPV4_RE.sub("<ip>", out)
    out = _PAIR_CODE_RE.sub("<code>", out)
    return out


class _RedactingFormatter(logging.Formatter):
    """Formatter that redacts the entire formatted output including tracebacks."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def _install_excepthooks() -> None:
    if not getattr(sys.excepthook, "_projector_tuner_hook", False):
        prev_sys_hook = sys.excepthook

        def _sys_excepthook(
            exc_type: type[BaseException],
            exc_value: BaseException,
            exc_tb: object,
        ) -> None:
            if not issubclass(exc_type, KeyboardInterrupt):
                logging.getLogger(_LOGGER_NAME).error(
                    "Uncaught exception",
                    exc_info=(exc_type, exc_value, exc_tb),  # type: ignore[arg-type]
                )
            prev_sys_hook(exc_type, exc_value, exc_tb)

        _sys_excepthook._projector_tuner_hook = True  # type: ignore[attr-defined]
        sys.excepthook = _sys_excepthook

    if not getattr(threading.excepthook, "_projector_tuner_hook", False):
        prev_thread_hook = threading.excepthook

        def _threading_excepthook(args: threading.ExceptHookArgs) -> None:
            if args.exc_type is not None and not issubclass(args.exc_type, SystemExit):
                logging.getLogger(_LOGGER_NAME).error(
                    "Uncaught exception in thread %s",
                    getattr(args.thread, "name", "unknown"),
                    exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
                )
            prev_thread_hook(args)

        _threading_excepthook._projector_tuner_hook = True  # type: ignore[attr-defined]
        threading.excepthook = _threading_excepthook


def setup_logging(path: Path | None = None) -> None:
    """Attach a redacted rotating file handler and uncaught exception hooks.

    Idempotent and never raises: falls back to NullHandler if the log path
    cannot be created or opened.
    """
    logger = logging.getLogger(_LOGGER_NAME)
    logger.setLevel(logging.INFO)

    already_configured = any(
        getattr(handler, "_projector_tuner_handler", False)
        for handler in logger.handlers
    )
    if not already_configured:
        target = path if path is not None else log_path()
        handler: logging.Handler
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists() and target.is_dir():
                raise OSError(f"Log path is a directory: {target}")
            file_handler = RotatingFileHandler(
                target,
                maxBytes=LOG_MAX_BYTES,
                backupCount=LOG_BACKUPS,
                encoding="utf-8",
                delay=True,
            )
            file_handler.setFormatter(_RedactingFormatter(_LOG_FORMAT))
            handler = file_handler
        except OSError:
            handler = logging.NullHandler()

        handler._projector_tuner_handler = True  # type: ignore[attr-defined]
        logger.addHandler(handler)

    _install_excepthooks()
