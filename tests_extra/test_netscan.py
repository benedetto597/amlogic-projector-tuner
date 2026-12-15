"""Tests for netscan utilities and port-scan / MAC-lookup connect fallbacks."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from projector_tuner import cli
from projector_tuner.adb import (
    AdbClient,
    ConnectOutcome,
    RunResult,
    connect_projector,
    resolve_serial,
)
from projector_tuner.config import load_config
from projector_tuner.netscan import (
    extract_host,
    find_ip_by_mac,
    ipv4_prefix,
    mac_for_ip,
    normalize_mac,
    parse_arp_table,
    ping_sweep,
    scan_open_ports,
)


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


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("aa:bb:cc:dd:ee:ff", "aa:bb:cc:dd:ee:ff"),
        ("AA:BB:CC:DD:EE:FF", "aa:bb:cc:dd:ee:ff"),
        ("AA-BB-CC-DD-EE-FF", "aa:bb:cc:dd:ee:ff"),
        ("  1a-2B-3c-4D-5e-6F  ", "1a:2b:3c:4d:5e:6f"),
    ],
)
def test_normalize_mac_valid(raw: str, expected: str):
    assert normalize_mac(raw) == expected


@pytest.mark.parametrize(
    "invalid",
    [
        "",
        "aa:bb:cc:dd:ee",
        "aa:bb:cc:dd:ee:ff:00",
        "aa:bb:cc:dd:ee:f",
        "gg:bb:cc:dd:ee:ff",
        "aa:bb-cc:dd:ee:ff",
        "aabbccddeeff",
        "not-a-mac",
    ],
)
def test_normalize_mac_invalid(invalid: str):
    with pytest.raises(ValueError):
        normalize_mac(invalid)


def test_parse_arp_table_windows_and_broadcast_filtering():
    windows_arp = (
        "\n"
        "Interface: 192.168.1.10 --- 0x12\n"
        "  Internet Address      Physical Address      Type\n"
        "  192.168.1.1           00-11-22-33-44-01     dynamic\n"
        "  192.168.1.50          AA-BB-CC-DD-EE-FF     dynamic\n"
        "  192.168.1.255         ff-ff-ff-ff-ff-ff     static\n"
        "  224.0.0.22            01-00-5e-00-00-16     static\n"
        "  239.255.255.250       01-00-5e-7f-ff-fa     static\n"
        "  255.255.255.255       ff-ff-ff-ff-ff-ff     static\n"
        "  999.168.1.1           aa-bb-cc-dd-ee-02     dynamic\n"
        "  garbage line with no ip or mac\n"
    )
    assert parse_arp_table(windows_arp) == {
        "192.168.1.1": "00:11:22:33:44:01",
        "192.168.1.50": "aa:bb:cc:dd:ee:ff",
    }


def test_parse_arp_table_linux_ip_neigh():
    linux_neigh = (
        "192.168.1.1 dev wlan0 lladdr 00:11:22:33:44:01 REACHABLE\n"
        "192.168.1.50 dev wlan0 lladdr AA:BB:CC:DD:EE:FF STALE\n"
        "192.168.1.60 dev wlan0 FAILED\n"
        "192.168.1.61 dev wlan0 INCOMPLETE\n"
        "192.168.1.255 dev wlan0 lladdr ff:ff:ff:ff:ff:ff PERMANENT\n"
        "224.0.0.251 dev wlan0 lladdr 01:00:5e:00:00:fb NOARP\n"
        "fe80::1 dev wlan0 lladdr 00:11:22:33:44:01 router STALE\n"
    )
    assert parse_arp_table(linux_neigh) == {
        "192.168.1.1": "00:11:22:33:44:01",
        "192.168.1.50": "aa:bb:cc:dd:ee:ff",
    }


def test_parse_arp_table_bsd_format():
    bsd_arp = (
        "? (192.168.1.50) at a:bb:cc:dd:ee:f on en0 ifscope [ethernet]\n"
        "? (192.168.1.255) at ff:ff:ff:ff:ff:ff on en0 ifscope [ethernet]\n"
    )
    assert parse_arp_table(bsd_arp) == {
        "192.168.1.50": "0a:bb:cc:dd:ee:0f",
    }


def test_scan_open_ports_with_fake_probe_sorted_and_bounded():
    open_set = {44123, 31000, 37555}
    active = 0
    max_active = 0

    async def fake_probe(host: str, port: int, timeout: float) -> bool:
        nonlocal active, max_active
        assert host == "192.168.1.50"
        assert timeout == 0.25
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0)
        active -= 1
        return port in open_set

    ports = [44123, 30001, 37555, 30002, 31000, 49999, 32000, 33000]
    found = scan_open_ports(
        "192.168.1.50",
        ports=ports,
        timeout=0.25,
        concurrency=3,
        probe=fake_probe,
    )

    assert found == [31000, 37555, 44123]
    assert max_active <= 3


def test_scan_open_ports_empty_returns_empty():
    assert scan_open_ports("192.168.1.50", ports=[]) == []


def test_ping_sweep_calls_pinger_for_all_254_hosts():
    seen: list[tuple[str, float]] = []

    def fake_pinger(ip: str, timeout: float) -> None:
        seen.append((ip, timeout))

    ping_sweep("192.168.1.", timeout=0.4, pinger=fake_pinger, max_workers=16)

    ips = {ip for ip, _ in seen}
    assert len(ips) == 254
    assert "192.168.1.1" in ips
    assert "192.168.1.254" in ips
    assert all(t == 0.4 for _, t in seen)


def test_ping_sweep_invalid_prefix_raises():
    with pytest.raises(ValueError):
        ping_sweep("999.168.1", pinger=lambda _ip, _t: None)


def test_find_ip_by_mac_and_mac_for_ip_with_fakes():
    swept: list[str] = []
    arp_table = {
        "192.168.1.1": "00:11:22:33:44:01",
        "192.168.1.77": "aa:bb:cc:dd:ee:ff",
    }

    ip = find_ip_by_mac(
        "AA-BB-CC-DD-EE-FF",
        "192.168.1",
        sweep=swept.append,
        arp=lambda: arp_table,
    )
    assert swept == ["192.168.1"]
    assert ip == "192.168.1.77"

    missing = find_ip_by_mac(
        "10:20:30:40:50:60",
        "192.168.1",
        sweep=swept.append,
        arp=lambda: arp_table,
    )
    assert missing is None

    assert mac_for_ip("192.168.1.77", arp=lambda: arp_table) == "aa:bb:cc:dd:ee:ff"
    assert mac_for_ip("192.168.1.99", arp=lambda: arp_table) is None


def test_extract_host_and_ipv4_prefix():
    assert extract_host("192.168.1.50:37001") == "192.168.1.50"
    assert extract_host("192.168.1.50") == "192.168.1.50"
    assert extract_host("  ") is None
    assert ipv4_prefix("192.168.1.50") == "192.168.1"
    assert ipv4_prefix("projector.local") is None


def test_connect_projector_falls_back_to_port_scan_and_learns_mac():
    runner = SequenceRunner({
        ("mdns", "services"): RunResult(0, MDNS_EMPTY, ""),
        ("devices",): RunResult(0, "List of devices attached\n", ""),
        ("connect", "192.168.1.50:37001"): RunResult(1, "cannot connect to 192.168.1.50:37001", ""),
        ("connect", "192.168.1.50:35000"): RunResult(1, "failed to connect to 192.168.1.50:35000", ""),
        ("connect", "192.168.1.50:41234"): RunResult(0, "connected to 192.168.1.50:41234", ""),
    })
    scanned_hosts: list[str] = []
    progress: list[str] = []

    def fake_scanner(host: str) -> list[int]:
        scanned_hosts.append(host)
        return [35000, 41234, 48000]

    client = AdbClient("adb", runner=runner)
    outcome = connect_projector(
        client,
        {"last_address": "192.168.1.50:37001", "device_name": "adb-proj-01"},
        sleep=lambda _: None,
        scanner=fake_scanner,
        mac_finder=lambda _mac, _prefix: None,
        mac_lookup=lambda ip: "aa:bb:cc:dd:ee:ff" if ip == "192.168.1.50" else None,
        on_progress=progress.append,
    )

    assert outcome == ConnectOutcome(
        serial="192.168.1.50:41234",
        device_name="adb-proj-01",
        source="port_scan",
        device_mac="aa:bb:cc:dd:ee:ff",
    )
    assert scanned_hosts == ["192.168.1.50"]
    assert ["adb", "connect", "192.168.1.50:48000"] not in runner.calls
    assert any("Scanning 192.168.1.50 for wireless debugging port" in msg for msg in progress)


def test_connect_projector_falls_back_to_mac_lookup_after_ip_change():
    runner = SequenceRunner({
        ("mdns", "services"): RunResult(0, MDNS_EMPTY, ""),
        ("devices",): RunResult(0, "List of devices attached\n", ""),
        ("connect", "192.168.1.50:37001"): RunResult(1, "cannot connect to 192.168.1.50:37001", ""),
        ("connect", "192.168.1.77:42999"): RunResult(0, "connected to 192.168.1.77:42999", ""),
    })
    scanned_hosts: list[str] = []
    mac_queries: list[tuple[str, str]] = []
    progress: list[str] = []

    def fake_scanner(host: str) -> list[int]:
        scanned_hosts.append(host)
        if host == "192.168.1.77":
            return [42999]
        return []

    def fake_mac_finder(mac: str, prefix: str) -> str | None:
        mac_queries.append((mac, prefix))
        return "192.168.1.77"

    client = AdbClient("adb", runner=runner)
    outcome = connect_projector(
        client,
        {
            "last_address": "192.168.1.50:37001",
            "device_name": "adb-proj-01",
            "device_mac": "AA-BB-CC-DD-EE-FF",
        },
        sleep=lambda _: None,
        scanner=fake_scanner,
        mac_finder=fake_mac_finder,
        mac_lookup=lambda _ip: None,
        on_progress=progress.append,
    )

    assert outcome == ConnectOutcome(
        serial="192.168.1.77:42999",
        device_name="adb-proj-01",
        source="mac_lookup",
        device_mac="aa:bb:cc:dd:ee:ff",
    )
    assert scanned_hosts == ["192.168.1.50", "192.168.1.77"]
    assert mac_queries == [("aa:bb:cc:dd:ee:ff", "192.168.1")]
    assert any("192.168.1.0/24" in msg for msg in progress)
    assert any("Scanning 192.168.1.77 for wireless debugging port" in msg for msg in progress)


def test_connect_projector_supports_fixed_host_config_key():
    runner = SequenceRunner({
        ("mdns", "services"): RunResult(0, MDNS_EMPTY, ""),
        ("devices",): RunResult(0, "List of devices attached\n", ""),
        ("connect", "192.168.1.88:39001"): RunResult(0, "connected to 192.168.1.88:39001", ""),
    })
    client = AdbClient("adb", runner=runner)

    outcome = connect_projector(
        client,
        {"host": "192.168.1.88"},
        sleep=lambda _: None,
        scanner=lambda host: [39001] if host == "192.168.1.88" else [],
        mac_finder=lambda _mac, _prefix: None,
        mac_lookup=lambda ip: "10:20:30:40:50:60" if ip == "192.168.1.88" else None,
    )

    assert outcome == ConnectOutcome(
        serial="192.168.1.88:39001",
        device_name=None,
        source="port_scan",
        device_mac="10:20:30:40:50:60",
    )


def test_cli_connect_with_host_persists_last_address_and_mac(tmp_path: Path, capsys):
    cfg_file = tmp_path / "config.json"
    runner = SequenceRunner({
        ("connect", "192.168.1.50:40123"): RunResult(0, "connected to 192.168.1.50:40123", ""),
    })
    client = AdbClient("adb", runner=runner)

    rc = cli._cmd_connect(
        client,
        {},
        None,
        host="192.168.1.50",
        config_file=cfg_file,
        sleep=lambda _: None,
        scanner=lambda host: [40123] if host == "192.168.1.50" else [],
        mac_finder=lambda _mac, _prefix: None,
        mac_lookup=lambda ip: "aa:bb:cc:dd:ee:ff" if ip == "192.168.1.50" else None,
    )

    assert rc == 0
    captured = capsys.readouterr()
    assert "Scanning 192.168.1.50 for wireless debugging port" in captured.err
    assert "Connected to 192.168.1.50:40123." in captured.out
    assert load_config(cfg_file) == {
        "last_address": "192.168.1.50:40123",
        "device_mac": "aa:bb:cc:dd:ee:ff",
    }
    # Explicit --host should not run mDNS
    assert not any(call[1] == "mdns" for call in runner.calls)


def test_cli_parser_accepts_connect_host():
    parser = cli._build_parser()
    args = parser.parse_args(["connect", "--host", "192.168.1.50"])
    assert args.command == "connect"
    assert args.host == "192.168.1.50"
    assert args.address is None


def test_resolve_serial_falls_back_to_port_scan_and_mac_lookup():
    runner = SequenceRunner({
        ("devices",): RunResult(0, "List of devices attached\n", ""),
        ("mdns", "services"): RunResult(0, MDNS_EMPTY, ""),
        ("connect", "192.168.1.50:37001"): RunResult(1, "cannot connect", ""),
        ("connect", "192.168.1.77:43210"): RunResult(0, "connected to 192.168.1.77:43210", ""),
    })
    client = AdbClient("adb", runner=runner)
    outcomes: list[ConnectOutcome] = []

    serial = resolve_serial(
        client,
        {"last_address": "192.168.1.50:37001", "device_mac": "aa:bb:cc:dd:ee:ff"},
        scanner=lambda host: [43210] if host == "192.168.1.77" else [],
        mac_finder=lambda _mac, _prefix: "192.168.1.77",
        mac_lookup=lambda _ip: None,
        on_connected=outcomes.append,
    )

    assert serial == "192.168.1.77:43210"
    assert len(outcomes) == 1
    assert outcomes[0].source == "mac_lookup"
    assert outcomes[0].serial == "192.168.1.77:43210"
