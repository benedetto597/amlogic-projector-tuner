"""Network scanning and ARP/MAC lookup utilities (standard library only)."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
import ipaddress
import re
import subprocess
import sys
from typing import Any

DEFAULT_TLS_PORTS = range(30000, 50000)

PortProbe = Callable[[str, int, float], Awaitable[bool]]
Pinger = Callable[[str, float], Any]
ArpReader = Callable[[], dict[str, str]]
PingSweeper = Callable[[str], None]

_MAC_RE = re.compile(
    r"^[0-9a-fA-F]{2}(?:(?::[0-9a-fA-F]{2}){5}|(?:-[0-9a-fA-F]{2}){5})$"
)
_LINUX_NEIGH_RE = re.compile(
    r"^\s*(\d{1,3}(?:\.\d{1,3}){3})\s+dev\s+\S+\s+lladdr\s+"
    r"([0-9a-fA-F]{2}(?:(?::[0-9a-fA-F]{2}){5}|(?:-[0-9a-fA-F]{2}){5}))(?:\s|$)"
)
_WINDOWS_ARP_RE = re.compile(
    r"^\s*(\d{1,3}(?:\.\d{1,3}){3})\s+"
    r"([0-9a-fA-F]{2}(?:(?::[0-9a-fA-F]{2}){5}|(?:-[0-9a-fA-F]{2}){5}))(?:\s|$)"
)
_BSD_ARP_RE = re.compile(
    r"\((\d{1,3}(?:\.\d{1,3}){3})\)\s+at\s+"
    r"([0-9a-fA-F]{1,2}(?::[0-9a-fA-F]{1,2}){5})(?:\s|$)"
)


def normalize_mac(mac: str) -> str:
    """Normalize a MAC address to lowercase colon-separated form.

    Accepts ':' or '-' separators in any case. Raises ValueError if invalid.
    """
    if not isinstance(mac, str):
        raise ValueError("MAC address must be a string")
    cleaned = mac.strip()
    if not _MAC_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid MAC address: {mac!r}")
    return cleaned.replace("-", ":").lower()


def _is_ignored_mac(mac: str) -> bool:
    """Return True for broadcast, zero, or multicast MAC addresses."""
    return (
        mac == "ff:ff:ff:ff:ff:ff"
        or mac == "00:00:00:00:00:00"
        or mac.startswith("01:00:5e:")
        or mac.startswith("33:33:")
    )


def extract_host(address_or_host: str) -> str | None:
    """Extract the host/IP portion from 'host:port' or a bare host string."""
    raw = address_or_host.strip()
    if not raw:
        return None
    if ":" in raw:
        host, _port = raw.rsplit(":", 1)
        host = host.strip()
        return host or None
    return raw


def ipv4_prefix(host: str) -> str | None:
    """Return the /24 prefix (e.g. '192.168.1') for an IPv4 address, or None."""
    cleaned = host.strip()
    try:
        addr = ipaddress.IPv4Address(cleaned)
    except ValueError:
        return None
    octets = str(addr).split(".")
    return ".".join(octets[:3])


def parse_arp_table(text: str) -> dict[str, str]:
    """Parse Windows `arp -a`, Linux `ip neigh`, or BSD/macOS `arp -a` output.

    Returns a mapping of IPv4 address -> normalized lowercase MAC address,
    excluding broadcast, multicast, and malformed entries.
    """
    mapping: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        ip_str: str | None = None
        mac_raw: str | None = None

        match = _LINUX_NEIGH_RE.match(line)
        if match:
            ip_str, mac_raw = match.group(1), match.group(2)
        else:
            match = _WINDOWS_ARP_RE.match(line)
            if match:
                ip_str, mac_raw = match.group(1), match.group(2)
            else:
                match = _BSD_ARP_RE.search(line)
                if match:
                    ip_str = match.group(1)
                    mac_raw = ":".join(part.zfill(2) for part in match.group(2).split(":"))

        if not ip_str or not mac_raw:
            continue

        try:
            ip_obj = ipaddress.IPv4Address(ip_str)
        except ValueError:
            continue
        if ip_obj.is_multicast or ip_str == "255.255.255.255":
            continue

        try:
            mac = normalize_mac(mac_raw)
        except ValueError:
            continue
        if _is_ignored_mac(mac):
            continue

        mapping[ip_str] = mac
    return mapping


async def _tcp_probe(host: str, port: int, timeout: float) -> bool:
    """Attempt a TCP connection to host:port within timeout seconds."""
    try:
        _reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port),
            timeout=timeout,
        )
    except (OSError, asyncio.TimeoutError):
        return False
    writer.close()
    try:
        await asyncio.wait_for(writer.wait_closed(), timeout=0.2)
    except (OSError, asyncio.TimeoutError):
        pass
    return True


async def _scan_open_ports_async(
    host: str,
    port_list: list[int],
    timeout: float,
    concurrency: int,
    probe: PortProbe,
) -> list[int]:
    sem = asyncio.Semaphore(max(1, concurrency))
    open_ports: list[int] = []

    async def _check(port: int) -> None:
        async with sem:
            if await probe(host, port, timeout):
                open_ports.append(port)

    await asyncio.gather(*(_check(port) for port in port_list))
    open_ports.sort()
    return open_ports


def scan_open_ports(
    host: str,
    ports: Iterable[int] = DEFAULT_TLS_PORTS,
    timeout: float = 1.0,
    concurrency: int = 1500,
    probe: PortProbe | None = None,
) -> list[int]:
    """Concurrently probe TCP ports on `host` and return sorted open ports."""
    port_list = list(ports)
    if not port_list:
        return []
    probe_fn = probe if probe is not None else _tcp_probe
    return asyncio.run(
        _scan_open_ports_async(host, port_list, timeout, concurrency, probe_fn)
    )


def _ping_host(ip: str, timeout: float) -> None:
    """Ping a single IP once to populate the OS ARP cache."""
    kwargs: dict[str, object] = {
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "timeout": max(timeout + 1.0, 2.0),
    }
    if sys.platform == "win32":
        timeout_ms = max(1, int(round(timeout * 1000)))
        cmd = ["ping", "-n", "1", "-w", str(timeout_ms), ip]
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        timeout_s = max(1, int(round(timeout)))
        cmd = ["ping", "-c", "1", "-W", str(timeout_s), ip]

    try:
        subprocess.run(cmd, **kwargs)  # type: ignore[arg-type]
    except (OSError, subprocess.SubprocessError):
        pass


def ping_sweep(
    prefix: str,
    timeout: float = 0.6,
    pinger: Pinger | None = None,
    max_workers: int = 64,
) -> None:
    """Ping prefix.1 through prefix.254 concurrently to populate the ARP cache."""
    clean_prefix = prefix.strip().rstrip(".")
    try:
        ipaddress.IPv4Address(f"{clean_prefix}.1")
    except ValueError as exc:
        raise ValueError(f"Invalid IPv4 /24 prefix: {prefix!r}") from exc

    ping_fn = pinger if pinger is not None else _ping_host
    targets = [f"{clean_prefix}.{host_id}" for host_id in range(1, 255)]
    workers = max(1, min(max_workers, len(targets)))
    with ThreadPoolExecutor(max_workers=workers) as executor:
        list(executor.map(lambda ip: ping_fn(ip, timeout), targets))


def read_arp_table() -> dict[str, str]:
    """Read and parse the local OS ARP/neighbor cache."""
    kwargs: dict[str, object] = {
        "capture_output": True,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
        "timeout": 5.0,
    }
    if sys.platform == "win32":
        commands = [["arp", "-a"]]
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    else:
        commands = [["ip", "neigh"], ["arp", "-a"]]

    for cmd in commands:
        try:
            proc = subprocess.run(cmd, **kwargs)  # type: ignore[arg-type]
        except FileNotFoundError:
            continue
        except (OSError, subprocess.SubprocessError):
            return {}
        if proc.returncode == 0:
            return parse_arp_table(proc.stdout)
    return {}


def find_ip_by_mac(
    mac: str,
    prefix: str,
    sweep: PingSweeper = ping_sweep,
    arp: ArpReader = read_arp_table,
) -> str | None:
    """Find a host's IPv4 address by MAC after sweeping the given /24 prefix."""
    target = normalize_mac(mac)
    sweep(prefix)
    table = arp()
    clean_prefix = prefix.strip().rstrip(".") + "."
    fallback: str | None = None
    for ip, entry_mac in table.items():
        try:
            normalized = normalize_mac(entry_mac)
        except ValueError:
            continue
        if normalized == target:
            if ip.startswith(clean_prefix):
                return ip
            if fallback is None:
                fallback = ip
    return fallback


def mac_for_ip(
    ip: str,
    arp: ArpReader = read_arp_table,
) -> str | None:
    """Look up the normalized MAC address for an IPv4 address in the ARP cache."""
    target_ip = ip.strip()
    if not target_ip:
        return None
    table = arp()
    raw = table.get(target_ip)
    if raw is None:
        return None
    try:
        return normalize_mac(raw)
    except ValueError:
        return None
