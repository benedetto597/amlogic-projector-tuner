# Amlogic Projector Tuner

![Python](https://img.shields.io/badge/python-3.11%2B-blue)
![Platform](https://img.shields.io/badge/platform-Windows%20%7C%20Linux%20%7C%20macOS-lightgrey)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

Desktop system-tray app and CLI to reduce HDMI-in input latency on Amlogic-based Android TV projectors over **ADB Wireless Debugging** (TLS + 6-digit pairing code). Built with Python standard-library `tkinter`, optional `pystray`/`Pillow` tray integration, and a fully mockable ADB subprocess layer (`shell=False`) with an optional, event-driven on-device boot service.

## Overview

Many budget Amlogic Android TV projectors apply an audio/video sync buffer (`/sys/class/video/hdmin_delay_duration`) and video noise-reduction filters (`dnr_en`, `nr2_en`) to the HDMI input, adding noticeable input lag for gaming and desktop use.

`amlogic-projector-tuner` connects to the projector over Android's TLS-encrypted wireless ADB interface so you can inspect live HDMI and video-pipeline telemetry, zero out the HDMI-in sync buffer and disable noise reduction at runtime, restore stock image processing on demand, and control an optional `logcat`-driven boot service (`device/`) that re-applies game mode whenever the HDMI input tunes or changes signal.

## Features

- **One-time ADB TLS pairing:** Pair via Android Wireless Debugging's 6-digit pairing code from the GUI (`Pair…` dialog with address and 6-digit validation) or `projector-tuner pair`.
- **Resilient discovery & no-mDNS fallback connect:** Queries `adb mdns services` for `_adb-tls-connect._tcp` (up to 3 attempts, 1 s apart), falls back to an already-connected network serial and saved `last_address`, then asynchronously scans TLS wireless debugging ports (`30000–49999`) on the known host and finally locates the projector by saved `device_mac` via ping sweep + ARP cache if its DHCP IP changed.
- **Live projector telemetry:** Runs a single shell probe (`STATUS_SCRIPT`) to read connection state, HDMI resolution and refresh rate (`/sys/class/hdmirx/hdmirx0/info`), optional `gamemode` service state (`init.svc.gamemode`), sync delay in ms, DNR, NR2, and `use_low_latency`. Supports text and `--json` output.
- **Runtime low-latency tweaks & clean restore:** Applies `dnr_en=N`, `nr2_en=0`, `use_low_latency=0`, and `hdmin_delay_duration=0` in sysfs/RAM without touching flash storage, or restores `dnr_en=Y`, `nr2_en=1`, and `use_low_latency=0`.
- **Desktop GUI with optional system tray:** Responsive `tkinter`/`ttk` window that runs every ADB operation on a background daemon thread (`root.after` UI marshalling), disables buttons while busy, and minimizes to a Pillow-generated `pystray` tray icon (**Show**, **Connect**, **Apply game tweaks**, **Quit**) when installed.
- **Hidden Amlogic menu & boot service control:** Opens `com.droidlogic.tv.settings/.pqsettings.PictureModeActivity` and starts/stops the optional `gamemode` Android `init` service.
- **Event-driven on-device boot service (`device/`):** Optional `gamemode.rc` + `gamemode.sh` blocks on `logcat` (`0%` idle CPU) and re-applies low-latency parameters on `doTune` and `onVideoAvailable` HDMI events.

## Architecture

Every GUI action and CLI subcommand delegates to `Projector` and `AdbClient`, which executes `adb` via an injectable `Runner` callable (`subprocess.run` with explicit argument lists and a 15 s timeout).

```mermaid
sequenceDiagram
    actor User
    participant App as projector-tuner GUI / CLI
    participant ADB as AdbClient subprocess
    participant Proj as Amlogic Projector

    rect rgb(240, 248, 255)
        Note over User,Proj: 1. One-time ADB Wireless Debugging pairing
        User->>App: pair address + 6-digit code
        App->>ADB: adb pair host:pair-port code
        ADB->>Proj: TLS pairing handshake _adb-tls-pairing._tcp
        Proj-->>ADB: Successfully paired
        ADB-->>App: Paired
    end

    rect rgb(240, 255, 244)
        Note over User,Proj: 2. mDNS discovery & connection
        User->>App: connect or Discover & Connect
        App->>ADB: adb mdns services (up to 3x, 1s apart)
        ADB-->>App: _adb-tls-connect._tcp host:port
        App->>ADB: adb connect host:port
        ADB->>Proj: TLS ADB session
        App->>App: Persist last_address & device_name in config.json
    end

    rect rgb(255, 250, 240)
        Note over User,Proj: 3. Apply low-latency sysfs settings
        User->>App: apply or Apply game tweaks
        App->>ADB: adb -s serial shell apply_tweaks_script
        ADB->>Proj: Write dnr_en=N, nr2_en=0, use_low_latency=0<br/>Write hdmin_delay_duration=0
        Proj-->>ADB: exit 0
    end

    rect rgb(248, 245, 255)
        Note over User,Proj: 4. Verify live status or revert to defaults
        App->>ADB: adb -s serial shell STATUS_SCRIPT
        ADB->>Proj: Read hdmirx0/info, hdmin_delay_duration,<br/>dnr_en, nr2_en, use_low_latency, init.svc.gamemode
        Proj-->>App: Parsed Status (HDMI, delay ms, filters, service)
        opt Revert image processing
            User->>App: restore or Restore defaults
            App->>ADB: adb -s serial shell restore_defaults_script
            ADB->>Proj: Write dnr_en=Y, nr2_en=1, use_low_latency=0
            Proj-->>ADB: exit 0 (sync delay resets on next HDMI open)
        end
    end
```

### What the code changes on the projector

| Sysfs / Android interface | `apply` (runtime) | `restore` (runtime) | `device/gamemode.sh` (boot service) | Purpose |
|---|---|---|---|---|
| `/sys/class/video/hdmin_delay_duration` | `0` | *(recomputed on next HDMI open)* | `0` | Removes the HDMI-in A/V sync delay buffer |
| `/sys/module/aml_media/parameters/dnr_en` | `N` | `Y` | `N` | Disables/restores Digital Noise Reduction |
| `/sys/module/aml_media/parameters/nr2_en` | `0` | `1` | `0` | Disables/restores secondary noise reduction (NR2) |
| `/sys/module/aml_media/parameters/use_low_latency` | `0` | `0` | *(untouched)* | Kept at `0` because `1` causes screen tearing on tested units |
| `/sys/module/aml_media/parameters/game_mode` | *(untouched)* | *(untouched)* | `2` | Enables Amlogic kernel game mode on HDMI tune |
| `/sys/module/aml_media/parameters/vdin_pc_mode` | *(untouched)* | *(untouched)* | `1` | Enables video-in PC mode on HDMI tune |
| `/sys/class/hdmirx/hdmirx0/info` | *(read-only)* | *(read-only)* | *(untouched)* | Reports `Hactive`, `Vactive`, and `Frame Rate` (`status`) |
| `com.droidlogic.tv.settings/.pqsettings.PictureModeActivity` | *(via `picture-menu`)* | — | — | Opens the hidden Amlogic picture mode menu |

### Connection fallback order

When `ADDRESS` and `--host` are omitted in `connect` (or via **Discover & Connect** in the GUI), `connect_projector()` resolves the target in order:

1. Retry `adb mdns services` for `_adb-tls-connect._tcp` up to 3 times (1 s apart) and connect to the first discovered service.
2. Reuse an already-connected network serial (`host:port`) from `adb devices` (preferring `last_address` if present; ignoring USB-only serials).
3. Attempt `adb connect` to `last_address` stored in `config.json`.
4. Scan open TCP ports (`30000–49999`) asynchronously on the configured `host` / `last_address` IP and try `adb connect host:port` on each open port (first success wins).
5. If `device_mac` is stored in `config.json` and the previous host yielded no working port, run a `/24` ping sweep + ARP lookup to locate the projector's new IP, scan its TLS ports, and connect.

On any successful connection, `last_address` and `device_mac` (learned automatically from the local ARP cache when missing) are persisted to `config.json`. Status and action commands (`status`, `apply`, `restore`, `service`, `picture-menu`) use `resolve_serial()`, which honors `-s`/`--serial`, prefers an already-connected device or `last_address`, and falls back to the same mDNS, port-scan, and MAC-lookup resolution when needed.

## Tech stack

| Layer | Technology |
|---|---|
| Language | Python 3.11+ |
| Desktop UI | `tkinter` / `ttk` (Python standard library) |
| System tray (optional) | `pystray` >= 0.19, `Pillow` >= 10 |
| Device transport | Android Platform-Tools (`adb`) over TLS Wireless Debugging & mDNS |
| On-device boot service (optional) | Android `init` (`.rc`) + POSIX shell (`/system/bin/sh`) + `logcat` |
| Packaging & testing | `setuptools` (`pyproject.toml`), `pytest` >= 8 |

## Getting started

### Prerequisites

- **Python >= 3.11** with `tkinter` (bundled with standard Windows/macOS installers; on Debian/Ubuntu install `python3-tk`).
- **Android Platform-Tools (`adb`)** on `PATH`, installed in a standard SDK folder, or pointed to by `adb_path` in `config.json` (or `--adb PATH`).
- A projector and PC on the same local network with **Wireless debugging** enabled.

### Installation

```bash
git clone https://github.com/<owner>/amlogic-projector-tuner.git
cd amlogic-projector-tuner
python -m venv .venv
source .venv/bin/activate          # Windows (PowerShell): .venv\Scripts\Activate.ps1
pip install .
```

For development and running the test suite:

```bash
pip install -e ".[dev]"
```

### Windows executables

Two standalone one-file Windows executables can be built locally with PyInstaller:

```bash
pip install ".[build]"
python scripts/build_exe.py
```

This produces `dist/projector-tuner.exe` (console CLI) and `dist/projector-tuner-gui.exe` (windowed tray GUI). Both executables are also built on every GitHub Actions CI run and uploaded as the `projector-tuner-windows` workflow artifact.

- Android Platform-Tools (`adb`) is still required separately on `PATH`, in standard SDK folders, or via `adb_path` in `config.json`.
- The executables are unsigned, so Windows SmartScreen may display a warning on first launch.

### Enable Wireless Debugging on the projector

Many Android TV projectors hide stock Android Developer Options behind a custom launcher:

1. Open **Settings → About** and click **Build** 7 times until Developer Options are enabled.
2. If **Developer options** does not appear in the projector's stock menu, install **Activity Launcher** on the projector, find **`com.android.tv.settings`** (Android TV Settings), and launch the **Developer options** activity.
3. Inside Developer Options, enable **Wireless debugging**.

### One-time pairing

1. On the projector, open **Developer options → Wireless debugging → Pair device with pairing code**.
2. Note the pairing **IP:port** and **6-digit code** displayed on screen.
3. Pair via the GUI (**Pair…** button) or CLI:

```bash
projector-tuner pair <projector-ip>:<pairing-port> <6-digit-code>
```

After pairing succeeds, click **Discover & Connect** in the GUI or run `projector-tuner connect`.

## Usage

### Desktop GUI & system tray

Launch the desktop window (default when no subcommand is given):

```bash
projector-tuner
# or
python -m projector_tuner
# or explicitly
projector-tuner gui
```

- On startup, the app runs a background ADB check and populates the **Projector Status** panel (Connection, HDMI, Service, Sync delay, DNR, NR2, Low latency).
- All ADB calls execute on a daemon worker thread so the window never freezes; buttons stay disabled while a command is running and errors display in the bottom status bar.
- When `pystray` and `Pillow` are available, closing the window minimizes it to the system tray (**Show**, **Connect**, **Apply game tweaks**, **Quit**). Without `pystray`, closing the window exits normally.

### CLI

```bash
# Discover wireless ADB devices on the LAN via mDNS
projector-tuner discover

# Pair with a 6-digit Wireless Debugging code
projector-tuner pair <projector-ip>:<pairing-port> <6-digit-code>

# Auto-discover and connect, scan a specific IP, or specify host:port explicitly
projector-tuner connect
projector-tuner connect --host <projector-ip>
projector-tuner connect <projector-ip>:<connect-port>

# Inspect live projector status (plain text or JSON)
projector-tuner status
projector-tuner status --json

# Apply low-latency game tweaks or restore defaults
projector-tuner apply
projector-tuner restore

# Start or stop the optional gamemode boot service
projector-tuner service start
projector-tuner service stop

# Open the hidden Amlogic picture mode menu
projector-tuner picture-menu
```

Global options: `--adb PATH` overrides the `adb` binary location, `--version` prints the package version, and `-s SERIAL` / `--serial SERIAL` targets a specific ADB device on status and action subcommands. All commands exit `0` on success and `1` on failure.

## Configuration

Local connection state is stored outside the repository in a user-level JSON file:

- **Windows:** `%APPDATA%\amlogic-projector-tuner\config.json`
- **Linux / macOS:** `~/.config/amlogic-projector-tuner/config.json`

| Key | Type | Purpose |
|---|---|---|
| `adb_path` | `string` | Optional explicit path to the `adb` executable (checked before `PATH` and SDK defaults) |
| `last_address` | `string` | Last successfully connected `host:port` serial, used as a fallback if mDNS is empty |
| `host` | `string` | Optional fixed projector IP/host to port-scan when `last_address` is unreachable or unset |
| `device_name` | `string` | mDNS service name captured during discovery, displayed in the GUI and CLI connect output |
| `device_mac` | `string` | Normalized lowercase MAC (`aa:bb:cc:dd:ee:ff`) learned from the ARP cache to rediscover the projector after a DHCP IP change |

If `adb_path` is not set (and `--adb` is not passed), `find_adb()` checks `PATH`, then `%LOCALAPPDATA%\Android\platform-tools\adb.exe` and `%LOCALAPPDATA%\Android\Sdk\platform-tools\adb.exe` on Windows, or `~/Android/Sdk/platform-tools/adb` on Linux/macOS. Missing or malformed `config.json` files are treated as `{}`.

## Error log

Warnings, failed ADB commands, and uncaught exceptions are written to a rotating UTF-8 log file next to `config.json` (created on first logged event):

- **Windows:** `%APPDATA%\amlogic-projector-tuner\projector-tuner.log`
- **Linux / macOS:** `~/.config/amlogic-projector-tuner/projector-tuner.log`

The log rotates at **256 KiB** (`256 * 1024` bytes) and keeps up to **2** backup files (`projector-tuner.log.1`, `projector-tuner.log.2`). Before anything is written—including tracebacks—the formatter redacts MAC addresses, IPv4 (with optional `:port`) and IPv6 addresses, `adb-*` mDNS/device names, ADB `-s`/device serials, standalone 6-digit pairing codes, and user names in home paths (`C:\Users\...`, `/home/...`, `/Users/...`). Redaction is best-effort, so review the log before sharing it publicly.

## Connection troubleshooting

### `adb mdns services` returns nothing (mDNS blocked)

Many home routers isolate or drop multicast/mDNS traffic between 2.4 GHz and 5 GHz Wi-Fi bands (or between Ethernet and Wi-Fi). When mDNS is blocked, `projector-tuner` does not depend on it:

- Once you have paired and connected at least once (or set `"host": "<projector-ip>"` in `config.json`), `projector-tuner connect` and **Discover & Connect** automatically fall back to a bounded asynchronous TCP port scan of `30000–49999` on the projector's IP.
- You can also scan a known IP directly at any time:

```bash
projector-tuner connect --host <projector-ip>
```

### Wireless debugging port changes on every boot

Android Wireless Debugging binds to a random ephemeral TLS port in `30000–49999` whenever the projector reboots or Wi-Fi reconnects. When the saved `last_address` refuses the connection, `projector-tuner` automatically scans the projector's IP, tries each open port in order, and updates `last_address` in `config.json` on success (showing live progress in both the CLI and the GUI status bar).

### Wireless debugging turns off after reboot (`device/adbwifi.*`)

Stock Android resets `adb_wifi_enabled` to `0` on every reboot, so you would otherwise have to open Developer Options and toggle Wireless Debugging manually each time. On builds that support `adb remount`, you can install the optional `device/adbwifi.sh` + `device/adbwifi.rc` init service alongside `gamemode.*`:

```bash
adb -s <projector-ip>:<connect-port> remount
adb -s <projector-ip>:<connect-port> push device/adbwifi.sh /vendor/bin/adbwifi.sh
adb -s <projector-ip>:<connect-port> push device/adbwifi.rc /vendor/etc/init/adbwifi.rc
adb -s <projector-ip>:<connect-port> shell "chmod 0755 /vendor/bin/adbwifi.sh && chmod 0644 /vendor/etc/init/adbwifi.rc"
adb -s <projector-ip>:<connect-port> reboot
```

On boot, `adbwifi` waits up to ~2 minutes for `wlan0` to receive an IPv4 address and then runs `settings put global adb_wifi_enabled 1`. TLS authentication remains enforced: only computers that have previously completed the 6-digit pairing handshake can connect.

### Projector IP changes over DHCP (recommended: DHCP reservation)

When `projector-tuner` connects, it automatically learns the projector's MAC address (`device_mac`) from the local ARP cache and saves it in `config.json`. If DHCP later assigns the projector a new IP on the same `/24` subnet, `projector-tuner` runs a concurrent ping sweep, reads the OS ARP/neighbor table (`arp -a` on Windows, `ip neigh` on Linux) to locate the new IP for `device_mac`, scans its TLS ports, and reconnects.

For the fastest and most reliable reconnects, **configure a static DHCP reservation** for your projector's MAC address in your router settings (and optionally set `"host": "<projector-ip>"` in `config.json`) so the projector always receives the same IP.

## Optional boot service

Runtime tweaks applied from the desktop app live in sysfs/RAM and reset when the projector reboots or switches HDMI inputs. The `device/` directory provides an optional, event-driven Android `init` service (`gamemode.rc` + `gamemode.sh`) that blocks on `logcat` (`TunableTvView:D`, `DroidLogicTvInputService:D`, `0%` idle CPU) and re-applies low-latency settings in three staggered passes (`2 s`, `5 s`, `11 s`) whenever `doTune` or `onVideoAvailable` fires.

### Installing via `adb remount` overlay (reversible)

> Only install this on builds where `adb root` / `adb remount` is supported and you accept the risks noted under [Security](#security).

```bash
# 1. Connect to the projector
adb connect <projector-ip>:<connect-port>

# 2. Enable overlayfs remount (may require one reboot the first time)
adb -s <projector-ip>:<connect-port> remount

# 3. Push the script and init service definition
adb -s <projector-ip>:<connect-port> push device/gamemode.sh /vendor/bin/gamemode.sh
adb -s <projector-ip>:<connect-port> push device/gamemode.rc /vendor/etc/init/gamemode.rc

# 4. Set permissions
adb -s <projector-ip>:<connect-port> shell "chmod 0755 /vendor/bin/gamemode.sh && chmod 0644 /vendor/etc/init/gamemode.rc"

# 5. Reboot to start the service automatically on sys.boot_completed=1
adb -s <projector-ip>:<connect-port> reboot
```

### Reverting / uninstalling

- **Temporarily stop:** `projector-tuner service stop` (runs `stop gamemode`).
- **Remove completely:** run `adb remount`, delete `/vendor/bin/gamemode.sh` and `/vendor/etc/init/gamemode.rc`, then reboot. Because `adb remount` writes to an overlay on modern Android builds, removing those files (or running `adb enable-verity`) cleanly restores the original `/vendor` partition.

## Security

- **TLS-authenticated ADB pairing:** Pairing uses Android Wireless Debugging's built-in TLS pairing flow (`adb pair <host:port> <6-digit-code>`). The 6-digit pairing code is ephemeral, never persisted to disk, and only forwarded to the local `adb` binary; `config.json` stores only `adb_path`, `last_address`, `host`, `device_name`, and `device_mac` outside the repository.
- **No host shell injection:** `default_runner()` and `netscan` subprocess calls (`ping`, `arp`/`ip neigh`) invoke executables with explicit argument lists (`subprocess.run(args, ...)` with `shell=False`) and `CREATE_NO_WINDOW` on Windows.
- **Root ADB shell requirement:** Writing to `/sys/module/aml_media/parameters/*` and `/sys/class/video/hdmin_delay_duration` requires root privileges (often enabled by default on Amlogic `userdebug` projector firmwares). On locked `user` builds, status reads may partially succeed while writes fail harmlessly with exit code `1`. Keep Wireless Debugging restricted to trusted local networks.
- **Runtime vs. persistent modifications:** `apply` and `restore` modify only volatile sysfs parameters in RAM and never write to flash. Installing the optional `device/` boot service via `adb remount` modifies `/vendor` through an overlay, which can interfere with OTA updates while active.
- **Tearing guardrail:** Enabling `use_low_latency=1` caused screen tearing on tested units, so the tool only reports its value and explicitly forces `0` in both `apply` and `restore`.

## Testing

All ADB interactions go through an injectable `Runner`, so the full suite runs offline with no projector attached:

```bash
pytest
```

The test suite across `tests/test_core.py`, `tests_extra/test_connect.py`, `tests_extra/test_netscan.py`, `tests_extra/test_logging.py`, and `tests_extra/test_errors.py` covers:

- `adb mdns services` parsing, TLS pairing/connect/disconnect/devices detection, and failure handling.
- Resilient `connect_projector()` retries (3 attempts, 1 s backoff), connected network-serial reuse, USB-serial skipping, `last_address` fallback, `port_scan` fallback, `mac_lookup` fallback, and `host` config / `--host` CLI scanning.
- `netscan` MAC normalization, Windows/Linux ARP table parsing (with broadcast/multicast filtering), bounded async port scanning, ping sweeps, and MAC-to-IP lookup via injectable fakes.
- `resolve_serial()` precedence and explicit `-s` overrides.
- `STATUS_SCRIPT` parsing (full, partial, malformed, and zero-resolution HDMI output) and shell script builders.
- `config.json` roundtrip and corrupt-file recovery.
- Redacted rotating log formatting (messages and tracebacks), size bounds, idempotent setup, uncaught `sys`/`threading` exception hooks, and unusable-path fallback.
- Concrete exception handling across ADB timeouts, MAC lookup, GUI worker/teardown/tray boundaries, and an AST check forbidding silent broad `except` handlers.
- Headless importability of `projector_tuner.gui` without an active display.

## Project structure

```text
amlogic-projector-tuner/
├── .github/workflows/
│   └── ci.yml               GitHub Actions CI (pytest on Python 3.11/3.13 + PyInstaller build artifact)
├── scripts/
│   └── build_exe.py         PyInstaller build script for projector-tuner.exe and projector-tuner-gui.exe
├── src/projector_tuner/
│   ├── __init__.py          Package version (0.1.0)
│   ├── __main__.py          Entry point for `python -m projector_tuner`
│   ├── adb.py               ADB subprocess runner, mDNS discovery, pairing, connect & serial fallbacks
│   ├── netscan.py           Async TLS port scanner, ARP/neighbor parser, ping sweep & MAC lookup
│   ├── device.py            Sysfs status probe/parser, tweak/restore/service/menu scripts, Projector class
│   ├── config.py            Cross-platform user config.json load/save outside the repo
│   ├── logsetup.py          Redacted rotating file logger and uncaught exception hooks
│   ├── cli.py               argparse CLI (`projector-tuner`) with text and JSON status output
│   └── gui.py               Tkinter/ttk window, background worker thread, optional pystray tray icon
├── device/
│   ├── adbwifi.rc           Optional Android init service to re-enable wireless ADB on boot
│   ├── adbwifi.sh           Waits for wlan0 and sets adb_wifi_enabled=1
│   ├── gamemode.rc          Optional Android init service definition (starts on sys.boot_completed=1)
│   └── gamemode.sh          Event-driven logcat listener that re-applies low-latency params on HDMI tune
├── conftest.py              Test guard: no real processes, connections or user files
├── tests/
│   └── test_core.py         Core unit tests (mDNS, AdbClient, status parser, scripts, config, headless GUI)
├── tests_extra/
│   ├── test_connect.py      Resilient connect retry and serial-resolution fallback tests
│   ├── test_netscan.py      Port scanner, ARP parser, MAC lookup, and scan/MAC fallback tests
│   ├── test_logging.py      Redaction, rotating file log bounds, idempotency, and CLI error logging tests
│   └── test_errors.py       Concrete exception boundaries, GUI worker/tray logging, and AST except guard
├── pyproject.toml           Package metadata, dependencies, `projector-tuner` console script, pytest config
├── SPEC.md                  Original v0.1 technical specification
└── LICENSE                  MIT License
```

## Roadmap

- Support selecting among multiple discovered projectors in the GUI when more than one `_adb-tls-connect._tcp` device is on the LAN.

## License

[MIT](LICENSE) © 2026 Edgar Benedetto
