"""Command-line interface for amlogic-projector-tuner."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import asdict
import json
import logging
from pathlib import Path
import sys
import time
from typing import Any, Literal

from projector_tuner import __version__
from projector_tuner.adb import (
    AdbClient,
    AdbNotFound,
    ConnectOutcome,
    MacFinder,
    MacLookup,
    PortScanner,
    ProgressCallback,
    connect_projector,
    discover_tls_with_retry,
    find_adb,
    merge_connection_config,
    resolve_serial,
)
from projector_tuner.config import load_config, save_config
from projector_tuner.device import Projector, Status
from projector_tuner.logsetup import redact, setup_logging
from projector_tuner.netscan import find_ip_by_mac, mac_for_ip, scan_open_ports

logger = logging.getLogger(__name__)


def _error(message: str) -> None:
    logger.warning("%s", redact(message))
    print(message, file=sys.stderr)


def _cli_progress(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def _make_client(cfg: dict[str, Any], adb_override: str | None = None) -> AdbClient:
    configured = adb_override or cfg.get("adb_path")
    adb_path = find_adb(str(configured) if configured else None)
    return AdbClient(adb_path)


def _resolve_serial(
    client: AdbClient,
    cfg: dict[str, Any],
    serial: str | None = None,
    *,
    scanner: PortScanner = scan_open_ports,
    mac_finder: MacFinder = find_ip_by_mac,
    mac_lookup: MacLookup = mac_for_ip,
    on_progress: ProgressCallback | None = _cli_progress,
    on_connected: Callable[[ConnectOutcome], None] | None = None,
) -> str | None:
    return resolve_serial(
        client,
        cfg,
        serial,
        scanner=scanner,
        mac_finder=mac_finder,
        mac_lookup=mac_lookup,
        on_progress=on_progress,
        on_connected=on_connected,
    )


def _fmt_bool(value: bool | None, true_label: str = "on", false_label: str = "off") -> str:
    if value is None:
        return "unknown"
    return true_label if value else false_label


def _format_status(status: Status, serial: str | None = None) -> str:
    if not status.connected:
        return "Connected: no"
    conn = f"yes ({serial})" if serial else "yes"
    delay = f"{status.sync_delay_ms} ms" if status.sync_delay_ms is not None else "unknown"
    lines = [
        f"Connected: {conn}",
        f"HDMI: {status.hdmi or 'no signal'}",
        f"Service: {_fmt_bool(status.service_running, 'running', 'stopped')}",
        f"Sync delay: {delay}",
        f"DNR: {_fmt_bool(status.dnr)}",
        f"NR2: {_fmt_bool(status.nr2)}",
        f"Low latency: {_fmt_bool(status.low_latency)}",
    ]
    return "\n".join(lines)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="projector-tuner",
        description="Control HDMI latency tweaks on Amlogic Android TV projectors over wireless ADB.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--adb", metavar="PATH", help="Path to the adb executable")

    sub = parser.add_subparsers(dest="command")

    sub.add_parser("discover", help="Discover ADB wireless debugging devices via mDNS")

    p_pair = sub.add_parser("pair", help="Pair with a projector using its 6-digit wireless debugging code")
    p_pair.add_argument("address", metavar="ADDRESS", help="Pairing host:port (e.g. 192.168.1.50:37002)")
    p_pair.add_argument("code", metavar="CODE", help="6-digit pairing code shown on the projector")

    p_connect = sub.add_parser("connect", help="Connect to a projector (auto-discovers if ADDRESS omitted)")
    p_connect.add_argument(
        "address",
        metavar="ADDRESS",
        nargs="?",
        help="Optional connect host:port (e.g. 192.168.1.50:37001)",
    )
    p_connect.add_argument(
        "--host",
        metavar="HOST",
        help="Scan a specific host/IP for its wireless debugging port",
    )

    p_status = sub.add_parser("status", help="Read current projector status")
    p_status.add_argument("-s", "--serial", help="Target ADB serial/address")
    p_status.add_argument("--json", action="store_true", dest="as_json", help="Output status as JSON")

    p_apply = sub.add_parser("apply", help="Apply low-latency game tweaks")
    p_apply.add_argument("-s", "--serial", help="Target ADB serial/address")

    p_restore = sub.add_parser("restore", help="Restore default image processing parameters")
    p_restore.add_argument("-s", "--serial", help="Target ADB serial/address")

    p_service = sub.add_parser("service", help="Start or stop the optional gamemode boot service")
    p_service.add_argument("action", choices=("start", "stop"), help="Service action")
    p_service.add_argument("-s", "--serial", help="Target ADB serial/address")

    p_pic = sub.add_parser("picture-menu", help="Open the hidden Amlogic picture mode menu")
    p_pic.add_argument("-s", "--serial", help="Target ADB serial/address")

    sub.add_parser("gui", help="Launch the desktop GUI (default when no subcommand is given)")

    return parser


def _cmd_discover(
    client: AdbClient,
    *,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    services = discover_tls_with_retry(client, sleep=sleep)
    if not services:
        print("No ADB wireless debugging devices discovered.", file=sys.stderr)
        return 1
    for svc in services:
        print(f"{svc.name}\t{svc.address}")
    return 0


def _cmd_pair(client: AdbClient, address: str, code: str) -> int:
    if client.pair(address, code):
        print(f"Paired with {address}.")
        return 0
    _error(f"Error: failed to pair with {address}. Check address and 6-digit code.")
    return 1


def _cmd_connect(
    client: AdbClient,
    cfg: dict[str, Any],
    address: str | None,
    *,
    host: str | None = None,
    config_file: Path | None = None,
    sleep: Callable[[float], None] = time.sleep,
    scanner: PortScanner = scan_open_ports,
    mac_finder: MacFinder = find_ip_by_mac,
    mac_lookup: MacLookup = mac_for_ip,
    on_progress: ProgressCallback | None = _cli_progress,
) -> int:
    if address is not None and host is not None:
        _error("Error: specify either ADDRESS or --host, not both.")
        return 1

    try:
        outcome = connect_projector(
            client,
            cfg,
            address,
            host=host,
            sleep=sleep,
            scanner=scanner,
            mac_finder=mac_finder,
            mac_lookup=mac_lookup,
            on_progress=on_progress,
        )
    except RuntimeError as exc:
        _error(f"Error: {exc}")
        return 1

    updated = merge_connection_config(
        cfg,
        outcome.serial,
        outcome.device_name,
        outcome.device_mac,
    )
    save_config(updated, config_file)

    label = f"{outcome.device_name} ({outcome.serial})" if outcome.device_name else outcome.serial
    print(f"Connected to {label}.")
    return 0


def _require_projector(
    client: AdbClient,
    cfg: dict[str, Any],
    serial_arg: str | None,
    *,
    config_file: Path | None = None,
    scanner: PortScanner = scan_open_ports,
    mac_finder: MacFinder = find_ip_by_mac,
    mac_lookup: MacLookup = mac_for_ip,
    on_progress: ProgressCallback | None = _cli_progress,
) -> Projector | None:
    def _persist(outcome: ConnectOutcome) -> None:
        updated = merge_connection_config(
            cfg,
            outcome.serial,
            outcome.device_name,
            outcome.device_mac,
        )
        cfg.clear()
        cfg.update(updated)
        save_config(updated, config_file)

    serial = _resolve_serial(
        client,
        cfg,
        serial_arg,
        scanner=scanner,
        mac_finder=mac_finder,
        mac_lookup=mac_lookup,
        on_progress=on_progress,
        on_connected=_persist,
    )
    if serial is None:
        _error(
            "Error: no connected projector found. Run 'projector-tuner connect' first."
        )
        return None
    return Projector(client, serial)


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns 0 on success, 1 on failure."""
    setup_logging()
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command is None or args.command == "gui":
        from projector_tuner.gui import run_gui

        run_gui()
        return 0

    cfg = load_config()
    try:
        client = _make_client(cfg, args.adb)
    except AdbNotFound as exc:
        _error(f"Error: {exc}")
        return 1

    if args.command == "discover":
        return _cmd_discover(client)

    if args.command == "pair":
        return _cmd_pair(client, args.address, args.code)

    if args.command == "connect":
        return _cmd_connect(client, cfg, args.address, host=args.host)

    projector = _require_projector(client, cfg, getattr(args, "serial", None))
    if projector is None:
        return 1

    if args.command == "status":
        st = projector.status()
        if args.as_json:
            print(json.dumps(asdict(st), indent=2))
        else:
            print(_format_status(st, projector.serial))
        return 0 if st.connected else 1

    if args.command == "apply":
        if projector.apply_tweaks():
            print("Applied low-latency game tweaks.")
            return 0
        _error("Error: failed to apply game tweaks (root ADB shell required).")
        return 1

    if args.command == "restore":
        if projector.restore_defaults():
            print("Restored default parameters.")
            return 0
        _error("Error: failed to restore defaults.")
        return 1

    if args.command == "service":
        action: Literal["start", "stop"] = args.action
        if projector.service(action):
            print(f"Service gamemode: {action} requested.")
            return 0
        _error(f"Error: failed to {action} gamemode service.")
        return 1

    if args.command == "picture-menu":
        if projector.open_picture_menu():
            print("Opened picture mode menu on projector.")
            return 0
        _error("Error: failed to open picture mode menu.")
        return 1

    parser.print_help()
    return 1
