"""Tests for resilient connect and serial resolution fallbacks."""

from __future__ import annotations

from pathlib import Path

import pytest

from projector_tuner.adb import (
    AdbClient,
    ConnectOutcome,
    RunResult,
    connect_projector,
    discover_tls_with_retry,
    resolve_serial,
)
from projector_tuner import cli
from projector_tuner.config import load_config


class SequenceRunner:
    """Fake ADB runner supporting sequential responses per command prefix."""

    def __init__(self, responses: dict[tuple[str, ...], list[RunResult] | RunResult]) -> None:
        self.responses: dict[tuple[str, ...], list[RunResult]] = {
            k: list(v) if isinstance(v, list) else [v] for k, v in responses.items()
        }
        self.calls: list[list[str]] = []

    def __call__(self, args: list[str], timeout: float) -> RunResult:
        self.calls.append(args)
        key = tuple(args[1:])
        for prefix, queue in self.responses.items():
            if key[: len(prefix)] == prefix:
                if len(queue) > 1:
                    return queue.pop(0)
                return queue[0]
        return RunResult(1, "", f"unexpected command: {key}")


MDNS_EMPTY = "List of discovered mdns services\n"
MDNS_FOUND = (
    "List of discovered mdns services\n"
    "adb-proj-01\t_adb-tls-connect._tcp\t192.168.1.50:37001\n"
)


def test_discover_tls_with_retry_succeeds_on_second_attempt():
    runner = SequenceRunner({
        ("mdns", "services"): [
            RunResult(0, MDNS_EMPTY, ""),
            RunResult(0, MDNS_FOUND, ""),
        ],
    })
    sleeps: list[float] = []
    client = AdbClient("adb", runner=runner)

    services = discover_tls_with_retry(client, attempts=3, delay=1.0, sleep=sleeps.append)

    assert len(services) == 1
    assert services[0].address == "192.168.1.50:37001"
    assert services[0].name == "adb-proj-01"
    assert len(runner.calls) == 2
    assert sleeps == [1.0]


def test_discover_tls_with_retry_exhausts_three_attempts():
    runner = SequenceRunner({
        ("mdns", "services"): RunResult(0, MDNS_EMPTY, ""),
    })
    sleeps: list[float] = []
    client = AdbClient("adb", runner=runner)

    services = discover_tls_with_retry(client, attempts=3, delay=1.0, sleep=sleeps.append)

    assert services == []
    assert len(runner.calls) == 3
    assert sleeps == [1.0, 1.0]


def test_connect_mdns_on_third_attempt_saves_address_and_name(tmp_path: Path, capsys):
    cfg_file = tmp_path / "config.json"
    runner = SequenceRunner({
        ("mdns", "services"): [
            RunResult(0, MDNS_EMPTY, ""),
            RunResult(0, MDNS_EMPTY, ""),
            RunResult(0, MDNS_FOUND, ""),
        ],
        ("connect", "192.168.1.50:37001"): RunResult(0, "connected to 192.168.1.50:37001", ""),
    })
    sleeps: list[float] = []
    client = AdbClient("adb", runner=runner)

    rc = cli._cmd_connect(
        client,
        {},
        None,
        config_file=cfg_file,
        sleep=sleeps.append,
        mac_lookup=lambda _ip: None,
    )

    assert rc == 0
    assert sleeps == [1.0, 1.0]
    assert load_config(cfg_file) == {
        "last_address": "192.168.1.50:37001",
        "device_name": "adb-proj-01",
    }
    assert "adb-proj-01 (192.168.1.50:37001)" in capsys.readouterr().out


def test_connect_falls_back_to_already_connected_network_serial(tmp_path: Path):
    cfg_file = tmp_path / "config.json"
    runner = SequenceRunner({
        ("mdns", "services"): RunResult(0, MDNS_EMPTY, ""),
        ("devices",): RunResult(
            0,
            "List of devices attached\n"
            "emulator-5554\tdevice\n"
            "192.168.1.99:37000\toffline\n"
            "192.168.1.50:37005\tdevice\n",
            "",
        ),
    })
    sleeps: list[float] = []
    client = AdbClient("adb", runner=runner)
    old_cfg = {"last_address": "192.168.1.50:37001", "device_name": "old-name"}

    rc = cli._cmd_connect(
        client,
        old_cfg,
        None,
        config_file=cfg_file,
        sleep=sleeps.append,
        mac_lookup=lambda _ip: None,
    )

    assert rc == 0
    assert sleeps == [1.0, 1.0]
    # Must treat already-connected network serial as success without calling `adb connect`
    assert not any(call[1] == "connect" for call in runner.calls)
    assert load_config(cfg_file) == {"last_address": "192.168.1.50:37005"}


def test_connect_ignores_usb_only_devices_and_falls_back_to_last_address(tmp_path: Path):
    cfg_file = tmp_path / "config.json"
    runner = SequenceRunner({
        ("mdns", "services"): RunResult(0, MDNS_EMPTY, ""),
        ("devices",): RunResult(0, "List of devices attached\nUSB12345\tdevice\n", ""),
        ("connect", "192.168.1.50:37001"): RunResult(0, "connected to 192.168.1.50:37001", ""),
    })
    sleeps: list[float] = []
    client = AdbClient("adb", runner=runner)
    cfg = {"last_address": "192.168.1.50:37001", "device_name": "adb-proj-01"}

    rc = cli._cmd_connect(
        client,
        cfg,
        None,
        config_file=cfg_file,
        sleep=sleeps.append,
        mac_lookup=lambda _ip: None,
    )

    assert rc == 0
    assert sleeps == [1.0, 1.0]
    assert ["adb", "connect", "192.168.1.50:37001"] in runner.calls
    assert load_config(cfg_file) == {
        "last_address": "192.168.1.50:37001",
        "device_name": "adb-proj-01",
    }


def test_connect_error_when_nothing_found_and_no_last_address(tmp_path: Path, capsys):
    cfg_file = tmp_path / "config.json"
    runner = SequenceRunner({
        ("mdns", "services"): RunResult(0, MDNS_EMPTY, ""),
        ("devices",): RunResult(0, "List of devices attached\n", ""),
    })
    sleeps: list[float] = []
    client = AdbClient("adb", runner=runner)

    rc = cli._cmd_connect(
        client,
        {},
        None,
        config_file=cfg_file,
        sleep=sleeps.append,
        mac_lookup=lambda _ip: None,
    )

    assert rc == 1
    assert sleeps == [1.0, 1.0]
    assert not cfg_file.exists()
    assert "no wireless ADB device discovered" in capsys.readouterr().err


def test_connect_last_address_failure_returns_error(tmp_path: Path, capsys):
    cfg_file = tmp_path / "config.json"
    runner = SequenceRunner({
        ("mdns", "services"): RunResult(0, MDNS_EMPTY, ""),
        ("devices",): RunResult(0, "List of devices attached\n", ""),
        ("connect", "192.168.1.50:37001"): RunResult(1, "cannot connect to 192.168.1.50:37001", ""),
    })
    sleeps: list[float] = []
    client = AdbClient("adb", runner=runner)

    rc = cli._cmd_connect(
        client,
        {"last_address": "192.168.1.50:37001"},
        None,
        config_file=cfg_file,
        sleep=sleeps.append,
        scanner=lambda _host: [],
        mac_lookup=lambda _ip: None,
    )

    assert rc == 1
    assert not cfg_file.exists()
    assert "could not connect to 192.168.1.50:37001" in capsys.readouterr().err


def test_connect_explicit_address_skips_mdns_and_devices():
    runner = SequenceRunner({
        ("connect", "192.168.1.50:37010"): RunResult(0, "connected to 192.168.1.50:37010", ""),
    })
    client = AdbClient("adb", runner=runner)

    outcome = connect_projector(
        client,
        {},
        "192.168.1.50:37010",
        sleep=lambda _: None,
        mac_lookup=lambda _ip: None,
    )

    assert outcome == ConnectOutcome(
        serial="192.168.1.50:37010",
        device_name=None,
        source="explicit",
    )
    assert runner.calls == [["adb", "connect", "192.168.1.50:37010"]]


def test_resolve_serial_prefers_connected_device_over_last_address():
    runner = SequenceRunner({
        ("devices",): RunResult(
            0,
            "List of devices attached\nemulator-5554\tdevice\n192.168.1.50:37009\tdevice\n",
            "",
        ),
    })
    client = AdbClient("adb", runner=runner)

    serial = resolve_serial(
        client,
        {"last_address": "192.168.1.50:37001"},
        mac_lookup=lambda _ip: None,
    )

    assert serial == "192.168.1.50:37009"
    assert not any(call[1] == "connect" for call in runner.calls)


def test_resolve_serial_falls_back_to_last_address_when_no_connected_devices():
    runner = SequenceRunner({
        ("devices",): RunResult(0, "List of devices attached\n", ""),
        ("connect", "192.168.1.50:37001"): RunResult(0, "connected to 192.168.1.50:37001", ""),
    })
    client = AdbClient("adb", runner=runner)

    serial = resolve_serial(
        client,
        {"last_address": "192.168.1.50:37001"},
        mac_lookup=lambda _ip: None,
    )

    assert serial == "192.168.1.50:37001"
    assert ["adb", "connect", "192.168.1.50:37001"] in runner.calls


def test_resolve_serial_returns_none_when_last_address_unreachable():
    runner = SequenceRunner({
        ("devices",): RunResult(0, "List of devices attached\n", ""),
        ("connect", "192.168.1.50:37001"): RunResult(1, "cannot connect to 192.168.1.50:37001", ""),
    })
    client = AdbClient("adb", runner=runner)

    assert (
        resolve_serial(
            client,
            {"last_address": "192.168.1.50:37001"},
            scanner=lambda _host: [],
            mac_lookup=lambda _ip: None,
        )
        is None
    )


def test_resolve_serial_explicit_overrides_everything():
    runner = SequenceRunner({})
    client = AdbClient("adb", runner=runner)

    assert resolve_serial(client, {"last_address": "192.168.1.50:37001"}, "192.168.1.50:39999") == "192.168.1.50:39999"
    assert runner.calls == []
