import logging
import sys
import threading

import pytest

from projector_tuner import cli, logsetup
from projector_tuner.adb import AdbNotFound
from projector_tuner.config import config_path


@pytest.fixture(autouse=True)
def _clean_logger(monkeypatch):
    monkeypatch.setattr(sys, "excepthook", lambda *_a: None)
    monkeypatch.setattr(threading, "excepthook", lambda _a: None)
    yield
    logger = logging.getLogger("projector_tuner")
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()


@pytest.mark.parametrize(
    "secret",
    [
        "aa:bb:cc:dd:ee:ff",
        "AA-BB-CC-DD-EE-FF",
        "192.168.1.50:37001",
        "10.0.0.7",
        "fe80::a1b2:c3ff:fed4:e5f6",
        "adb-R58M12ABC-xYz123",
        "123456",
    ],
)
def test_redact_removes_secret(secret):
    out = logsetup.redact(f"before {secret} after")
    assert secret not in out
    assert out.startswith("before ") and out.endswith(" after")


@pytest.mark.parametrize(
    "text",
    [
        "error: device 'ABC123XYZ' not found",
        "['adb', '-s', 'ABC123XYZ', 'shell']",
        "adb -s ABC123XYZ shell",
        r'File "C:\Users\ABC123XYZ\app.py", line 12',
        r"'C:\\Users\\ABC123XYZ\\app.py'",
        "/home/ABC123XYZ/app.py",
    ],
)
def test_redact_serials_and_user_names(text):
    assert "ABC123XYZ" not in logsetup.redact(text)


@pytest.mark.parametrize(
    "text",
    [
        r'File "C:\Users\Jane Doe\app.py", line 12',
        r"'C:\\Users\\Jane Doe\\app.py'",
        "mac:aa:bb:cc:dd:ee:ff",
        "id-aa-bb-cc-dd-ee-ff",
    ],
)
def test_redact_names_with_spaces_and_prefixed_macs(text):
    out = logsetup.redact(text)
    assert "Doe" not in out and "cc:dd" not in out and "cc-dd" not in out


def test_redact_keeps_harmless_text():
    text = "2026-01-01 10:20:30,123 exit 124 line 4567 _adb-tls-connect._tcp"
    assert logsetup.redact(text) == text


def test_log_redacts_message_and_traceback(tmp_path):
    path = tmp_path / "a.log"
    logsetup.setup_logging(path)
    try:
        raise RuntimeError("could not connect to 192.168.1.50:37001 aa:bb:cc:dd:ee:ff 123456")
    except RuntimeError:
        logging.getLogger("projector_tuner.x").exception("connect failed on %s", "192.168.1.9")
    content = path.read_text(encoding="utf-8")
    assert "connect failed" in content and "RuntimeError" in content
    for secret in ("192.168.1", "aa:bb:cc", "123456"):
        assert secret not in content


def test_log_is_size_bounded(tmp_path):
    logsetup.setup_logging(tmp_path / "a.log")
    for _ in range(5000):
        logging.getLogger("projector_tuner.x").warning("x" * 200)
    files = list(tmp_path.glob("a.log*"))
    assert 1 < len(files) <= 1 + logsetup.LOG_BACKUPS
    assert all(f.stat().st_size <= logsetup.LOG_MAX_BYTES for f in files)


def test_setup_is_idempotent_and_logs_uncaught(tmp_path):
    path = tmp_path / "a.log"
    logsetup.setup_logging(path)
    logsetup.setup_logging(path)
    thread = threading.Thread(target=lambda: 1 / 0)
    thread.start()
    thread.join()
    try:
        raise KeyError("boom")
    except KeyError:
        sys.excepthook(*sys.exc_info())
    content = path.read_text(encoding="utf-8")
    assert content.count("ZeroDivisionError: ") == 1
    assert content.count("KeyError: 'boom'") == 1


def test_setup_never_raises_on_unusable_path(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    logsetup.setup_logging(blocker / "a.log")
    logging.getLogger("projector_tuner.x").warning("still alive")


def test_default_path_is_next_to_config():
    assert logsetup.log_path().parent == config_path().parent


def test_cli_main_logs_errors(monkeypatch, capsys):
    def _missing(*_args, **_kwargs):
        raise AdbNotFound("Could not find 'adb'.")

    monkeypatch.setattr(cli, "find_adb", _missing)
    assert cli.main(["status"]) == 1
    assert "Could not find" in logsetup.log_path().read_text(encoding="utf-8")
