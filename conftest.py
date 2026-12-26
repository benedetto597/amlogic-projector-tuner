"""Keep the suite offline: no real processes, TCP connections or user files."""

import asyncio
import socket
import subprocess

import pytest


@pytest.fixture(autouse=True)
def _offline(monkeypatch, tmp_path_factory):
    def _blocked(*_args, **_kwargs):
        raise AssertionError("tests must not start processes or open connections")

    monkeypatch.setattr(subprocess, "run", _blocked)
    monkeypatch.setattr(subprocess, "Popen", _blocked)
    monkeypatch.setattr(asyncio, "open_connection", _blocked)
    monkeypatch.setattr(socket, "create_connection", _blocked)
    home = str(tmp_path_factory.mktemp("home"))
    for name in ("APPDATA", "HOME", "USERPROFILE"):
        monkeypatch.setenv(name, home)
