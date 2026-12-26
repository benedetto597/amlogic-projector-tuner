import ast
import logging
from pathlib import Path
import subprocess
import sys
import types

import pytest

from projector_tuner import gui
from projector_tuner.adb import (
    AdbClient,
    AdbNotFound,
    RunResult,
    connect_projector,
    default_runner,
)


def _ok_client():
    return AdbClient("adb", runner=lambda _a, _t: RunResult(0, "connected to x", ""))


def test_mac_lookup_failure_is_logged_not_raised(caplog):
    def boom(_ip):
        raise OSError("arp unavailable")

    outcome = connect_projector(_ok_client(), {}, "192.168.1.50:37001", mac_lookup=boom)
    assert outcome.device_mac is None
    assert any(r.levelno == logging.WARNING for r in caplog.records)


def test_mac_lookup_programming_error_propagates():
    def boom(_ip):
        raise KeyError("bug")

    with pytest.raises(KeyError):
        connect_projector(_ok_client(), {}, "192.168.1.50:37001", mac_lookup=boom)


def test_adb_timeout_is_logged_without_arguments(monkeypatch, caplog):
    def _timeout(args, **_kwargs):
        raise subprocess.TimeoutExpired(cmd=args, timeout=1)

    monkeypatch.setattr(subprocess, "run", _timeout)
    res = default_runner(["adb", "pair", "192.168.1.50:37001", "123456"], 1)
    assert res.returncode == 124
    assert "pair" in caplog.text
    assert "123456" not in caplog.text and "192.168" not in caplog.text


class _SyncThread:
    def __init__(self, target, daemon=None):
        self._target = target

    def start(self):
        self._target()


def _app():
    app = object.__new__(gui._ProjectorApp)
    app.root = types.SimpleNamespace(after=lambda _ms, cb: cb(), destroy=lambda: None)
    app._busy = False
    app._closing = False
    app._tray_icon = None
    app.messages = []
    app._set_busy = lambda busy, message=None: setattr(app, "_busy", busy)
    app._set_status_bar = lambda message, is_error=False: app.messages.append(is_error)
    return app


@pytest.mark.parametrize(
    "error,level",
    [
        (AdbNotFound("no adb"), logging.WARNING),
        (OSError("network down"), logging.WARNING),
        (RuntimeError("could not connect"), logging.WARNING),
        (KeyError("bug"), logging.ERROR),
    ],
)
def test_worker_failure_keeps_app_alive_and_logs(monkeypatch, caplog, error, level):
    monkeypatch.setattr(gui.threading, "Thread", _SyncThread)
    app = _app()

    def worker():
        raise error

    app._run_task("Connecting", worker, lambda _r: None)
    assert app._busy is False
    assert app.messages[-1] is True
    records = [r for r in caplog.records if r.name == "projector_tuner.gui"]
    assert records and records[-1].levelno == level
    if level == logging.ERROR:
        assert records[-1].exc_info


def test_post_and_quit_survive_teardown_errors(caplog):
    def _raise(*_args):
        raise RuntimeError("main thread is not in main loop")

    app = _app()
    app.root = types.SimpleNamespace(after=_raise, destroy=lambda: None)
    app._post(lambda: None)
    app._tray_icon = types.SimpleNamespace(stop=_raise)
    app._quit_app()
    assert app._tray_icon is None
    assert any(r.levelno >= logging.ERROR for r in caplog.records)


def test_tray_start_failure_is_logged(monkeypatch, caplog):
    class _Icon:
        def __init__(self, *_args):
            pass

        def run_detached(self):
            raise ValueError("no tray")

    menu = type("Menu", (), {"SEPARATOR": None, "__init__": lambda self, *a: None})
    fake = types.SimpleNamespace(Icon=_Icon, Menu=menu, MenuItem=lambda *a, **k: None)
    monkeypatch.setitem(sys.modules, "pystray", fake)
    monkeypatch.setattr(gui, "_build_tray_image", lambda: None)
    noop = lambda: None
    assert gui._start_tray_icon(noop, noop, noop, noop) is None
    assert any(r.levelno >= logging.ERROR for r in caplog.records)


def test_no_silent_broad_excepts():
    for path in Path(gui.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.ExceptHandler) and (
                node.type is None
                or getattr(node.type, "id", "") in {"Exception", "BaseException"}
            ):
                assert "logger." in ast.unparse(node), f"{path.name}:{node.lineno}"
