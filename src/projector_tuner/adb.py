"""ADB subprocess wrapper and mDNS wireless discovery."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any, Literal

TLS_CONNECT_SERVICE = "_adb-tls-connect._tcp"
TLS_PAIRING_SERVICE = "_adb-tls-pairing._tcp"


@dataclass(frozen=True)
class RunResult:
    """Result of executing an external command."""

    returncode: int
    stdout: str
    stderr: str


Runner = Callable[[list[str], float], RunResult]


def default_runner(args: list[str], timeout: float) -> RunResult:
    """Execute a command via subprocess without a shell."""
    kwargs: dict[str, object] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            **kwargs,  # type: ignore[arg-type]
        )
    except subprocess.TimeoutExpired:
        return RunResult(124, "", "timeout")
    return RunResult(proc.returncode, proc.stdout, proc.stderr)


class AdbNotFound(Exception):
    """Raised when the adb executable cannot be located."""


def find_adb(configured: str | None = None) -> str:
    """Locate the adb executable from config, PATH, or standard SDK folders."""
    if configured:
        candidate = Path(configured).expanduser()
        if candidate.is_file():
            return str(candidate)

    on_path = shutil.which("adb")
    if on_path:
        return on_path

    candidates: list[Path] = []
    if sys.platform == "win32":
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            base = Path(local_app_data) / "Android"
            candidates.append(base / "platform-tools" / "adb.exe")
            candidates.append(base / "Sdk" / "platform-tools" / "adb.exe")
    else:
        candidates.append(Path.home() / "Android" / "Sdk" / "platform-tools" / "adb")

    for path in candidates:
        if path.is_file():
            return str(path)

    raise AdbNotFound(
        "Could not find 'adb'. Install Android Platform-Tools and add it to PATH, "
        "or set 'adb_path' in config.json."
    )


@dataclass(frozen=True)
class MdnsService:
    """An ADB service discovered over mDNS."""

    name: str
    service_type: str
    host: str
    port: int

    @property
    def address(self) -> str:
        return f"{self.host}:{self.port}"


def parse_mdns_services(output: str) -> list[MdnsService]:
    """Parse `adb mdns services` output into MdnsService records."""
    services: list[MdnsService] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or "\t" not in line:
            continue
        parts = [part.strip() for part in raw_line.split("\t")]
        if len(parts) != 3:
            continue
        name, raw_type, addr = parts
        service_type = raw_type.rstrip(".")
        if not name or not service_type or ":" not in addr:
            continue
        host, port_str = addr.rsplit(":", 1)
        host = host.strip()
        if not host:
            continue
        try:
            port = int(port_str)
        except ValueError:
            continue
        if not (1 <= port <= 65535):
            continue
        services.append(MdnsService(name=name, service_type=service_type, host=host, port=port))
    return services


class AdbClient:
    """Thin, testable wrapper around the adb CLI."""

    def __init__(
        self,
        adb_path: str,
        runner: Runner = default_runner,
        timeout: float = 15.0,
    ) -> None:
        self.adb_path = adb_path
        self.runner = runner
        self.timeout = timeout

    def run(self, *args: str) -> RunResult:
        return self.runner([self.adb_path, *args], self.timeout)

    def mdns_services(self) -> list[MdnsService]:
        res = self.run("mdns", "services")
        if res.returncode != 0:
            return []
        return parse_mdns_services(res.stdout)

    def discover_tls(self) -> list[MdnsService]:
        return [svc for svc in self.mdns_services() if svc.service_type == TLS_CONNECT_SERVICE]

    def pair(self, address: str, code: str) -> bool:
        res = self.run("pair", address, code)
        return "Successfully paired" in res.stdout

    def connect(self, address: str) -> bool:
        res = self.run("connect", address)
        out = res.stdout.lower()
        return "connected to" in out and "cannot" not in out and "failed" not in out

    def disconnect(self, address: str) -> bool:
        res = self.run("disconnect", address)
        if res.returncode != 0:
            return False
        combined = f"{res.stdout}\n{res.stderr}".lower()
        return "error" not in combined

    def devices(self) -> list[str]:
        res = self.run("devices")
        if res.returncode != 0:
            return []
        serials: list[str] = []
        for raw_line in res.stdout.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("List of devices"):
                continue
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                serials.append(parts[0])
        return serials

    def shell(self, serial: str, script: str) -> RunResult:
        return self.run("-s", serial, "shell", script)


@dataclass(frozen=True)
class ConnectOutcome:
    """Resolved connection target and how it was obtained."""

    serial: str
    device_name: str | None
    source: Literal["explicit", "mdns", "connected", "last_address"]


def discover_tls_with_retry(
    client: AdbClient,
    attempts: int = 3,
    delay: float = 1.0,
    sleep: Callable[[float], None] = time.sleep,
) -> list[MdnsService]:
    """Run discover_tls() up to `attempts` times, sleeping `delay` seconds between retries."""
    total = max(1, attempts)
    for idx in range(total):
        services = client.discover_tls()
        if services:
            return services
        if idx + 1 < total and delay > 0:
            sleep(delay)
    return []


def merge_connection_config(
    cfg: dict[str, Any],
    serial: str,
    device_name: str | None = None,
) -> dict[str, Any]:
    """Return a copy of cfg updated with last_address and device_name when known."""
    updated = dict(cfg)
    prev_address = updated.get("last_address")
    updated["last_address"] = serial
    if device_name is not None:
        updated["device_name"] = device_name
    elif prev_address != serial:
        updated.pop("device_name", None)
    return updated


def connect_projector(
    client: AdbClient,
    cfg: dict[str, Any],
    address: str | None = None,
    *,
    attempts: int = 3,
    delay: float = 1.0,
    sleep: Callable[[float], None] = time.sleep,
) -> ConnectOutcome:
    """Resolve and connect to a wireless ADB projector.

    When `address` is omitted:
      1) Retry `discover_tls()` up to `attempts` times (`delay` seconds apart);
         if found, connect to the first discovered service.
      2) Else use an already-connected network serial (contains ':') from `devices()`.
      3) Else try connecting to `last_address` from `cfg`.
      4) Else raise RuntimeError.
    """
    saved_addr = cfg.get("last_address")
    saved_addr_str = saved_addr.strip() if isinstance(saved_addr, str) and saved_addr.strip() else None
    saved_name = cfg.get("device_name")
    saved_name_str = saved_name if isinstance(saved_name, str) and saved_name else None

    if address is not None:
        target = address.strip()
        if not target:
            raise RuntimeError(
                "no wireless ADB device discovered and no saved address. "
                "Pair first or provide ADDRESS (e.g. 192.168.1.50:37001)."
            )
        if not client.connect(target):
            raise RuntimeError(f"could not connect to {target}.")
        name = saved_name_str if saved_addr_str == target else None
        return ConnectOutcome(serial=target, device_name=name, source="explicit")

    services = discover_tls_with_retry(client, attempts=attempts, delay=delay, sleep=sleep)
    if services:
        svc = services[0]
        if not client.connect(svc.address):
            raise RuntimeError(f"could not connect to {svc.address}.")
        return ConnectOutcome(serial=svc.address, device_name=svc.name, source="mdns")

    net_devices = [serial for serial in client.devices() if ":" in serial]
    if net_devices:
        chosen = saved_addr_str if saved_addr_str in net_devices else net_devices[0]
        name = saved_name_str if saved_addr_str == chosen else None
        return ConnectOutcome(serial=chosen, device_name=name, source="connected")

    if saved_addr_str:
        if not client.connect(saved_addr_str):
            raise RuntimeError(f"could not connect to {saved_addr_str}.")
        return ConnectOutcome(serial=saved_addr_str, device_name=saved_name_str, source="last_address")

    raise RuntimeError(
        "no wireless ADB device discovered and no saved address. "
        "Pair first or provide ADDRESS (e.g. 192.168.1.50:37001)."
    )


def resolve_serial(
    client: AdbClient,
    cfg: dict[str, Any],
    serial: str | None = None,
    *,
    preferred: str | None = None,
) -> str | None:
    """Resolve target ADB serial for status/actions.

    Order:
      1) Explicit `serial` argument if provided.
      2) Connected serial from `client.devices()` (preferring `preferred`, then
         `last_address`, then any network serial containing ':', then first serial).
      3) Fallback to `last_address` from `cfg` (reconnecting via `client.connect()`).
    """
    if serial:
        return serial

    devices = client.devices()
    saved_addr = cfg.get("last_address")
    saved_addr_str = saved_addr.strip() if isinstance(saved_addr, str) and saved_addr.strip() else None

    if devices:
        if preferred and preferred in devices:
            return preferred
        if saved_addr_str and saved_addr_str in devices:
            return saved_addr_str
        net_devices = [d for d in devices if ":" in d]
        if net_devices:
            return net_devices[0]
        return devices[0]

    if saved_addr_str and client.connect(saved_addr_str):
        return saved_addr_str

    return None
