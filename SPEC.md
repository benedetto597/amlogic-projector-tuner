# SPEC — amlogic-projector-tuner v0.1

Desktop app (Windows first, cross-platform where cheap) to control an Amlogic Android TV
projector over **ADB wireless debugging** (TLS + pairing code). Python ≥ 3.11, stdlib
`tkinter` for the window, optional `pystray` + `Pillow` for the tray icon.

## Hard rules
- No personal data in the repo: no real IPs, MACs, SSIDs, serials, emails, user names.
  Examples use `192.168.1.50:37000` style placeholders.
- Local/private state lives only in the user config file outside the repo (see `config.py`).
- All ADB calls go through an injectable runner so everything is testable without a device.
- Never run `adb` with `shell=True`; pass argument lists.

## Package layout (`src/projector_tuner/`)

### `adb.py`
- `@dataclass(frozen=True) RunResult(returncode: int, stdout: str, stderr: str)`
- `Runner = Callable[[list[str], float], RunResult]` — args list (adb path first), timeout seconds.
- `default_runner(args, timeout) -> RunResult`: `subprocess.run(..., capture_output=True, text=True, timeout=timeout)`;
  on Windows pass `creationflags=subprocess.CREATE_NO_WINDOW`. Timeout → `RunResult(124, "", "timeout")`.
- `class AdbNotFound(Exception)`.
- `find_adb(configured: str | None = None) -> str`: order — `configured` if it exists, `shutil.which("adb")`,
  `%LOCALAPPDATA%/Android/platform-tools/adb.exe` (Windows) / `~/Android/Sdk/platform-tools/adb`. Else raise `AdbNotFound`.
- `@dataclass(frozen=True) MdnsService(name: str, service_type: str, host: str, port: int)` with property
  `address -> "host:port"`.
- `parse_mdns_services(output: str) -> list[MdnsService]`: lines are TAB separated `name<TAB>type<TAB>host:port`;
  ignore header/blank/malformed lines; `service_type` stored without trailing dot (e.g. `_adb-tls-connect._tcp`).
- `class AdbClient(adb_path: str, runner: Runner = default_runner, timeout: float = 15.0)`:
  - `run(*args) -> RunResult` → `runner([adb_path, *args], timeout)`
  - `mdns_services() -> list[MdnsService]` (`mdns services`)
  - `discover_tls() -> list[MdnsService]` — only `_adb-tls-connect._tcp`
  - `pair(address: str, code: str) -> bool` (`pair address code`; True iff "Successfully paired" in stdout)
  - `connect(address: str) -> bool` (True iff stdout contains "connected to" and not "cannot"/"failed")
  - `disconnect(address: str) -> bool`
  - `devices() -> list[str]` — serials whose state is exactly `device` (`devices` output)
  - `shell(serial: str, script: str) -> RunResult` → `run("-s", serial, "shell", script)`

### `device.py`
- `@dataclass Status(connected: bool, service_running: bool | None = None, sync_delay_ms: int | None = None,
  dnr: bool | None = None, nr2: bool | None = None, low_latency: bool | None = None, hdmi: str | None = None)`
- `STATUS_SCRIPT: str` — one shell snippet printing `key=value` lines for keys
  `service, sync_delay, dnr, nr2, low_latency, hdmi` (see device facts below).
- `parse_status(text: str) -> Status` (connected=True):
  - `service=running` → True, other non-empty → False, missing/empty → None
  - `sync_delay` int or None; `dnr` `Y`→True `N`→False; `nr2`/`low_latency` int → `!= 0`
  - `hdmi=Hactive:1920;Vactive:1080;FrameRate:5998;` → `"1920x1080@60"` (rate/100 rounded);
    `Vactive:0`, empty or missing → None. Unparseable values → None (never raise).
- Script builders (return str): `apply_tweaks_script()`, `restore_defaults_script()`,
  `service_script(action: Literal["start","stop"])` (ValueError otherwise), `open_picture_menu_script()`.
- `class Projector(client: AdbClient, serial: str)`: `status() -> Status` (shell fails → `Status(connected=False)`),
  `apply_tweaks() -> bool`, `restore_defaults() -> bool`, `service(action) -> bool`, `open_picture_menu() -> bool`
  (bool = shell returncode == 0).

### `config.py`
- `config_path() -> Path`: `%APPDATA%/amlogic-projector-tuner/config.json` on Windows, else
  `~/.config/amlogic-projector-tuner/config.json`.
- `load_config(path: Path | None = None) -> dict` (missing/corrupt file → `{}`),
  `save_config(cfg: dict, path: Path | None = None) -> None` (creates parent dirs, UTF-8, indent 2).
- Known keys: `adb_path`, `last_address`, `device_name`.

### `cli.py`
`main(argv: list[str] | None = None) -> int` with argparse subcommands:
`discover`, `pair ADDRESS CODE`, `connect [ADDRESS]` (no address → first `discover_tls()` result, else
`last_address`), `status`, `apply`, `restore`, `service {start,stop}`, `picture-menu`, `gui`.
Saves `last_address`/`device_name` to config on successful connect. Exit 0 on success, 1 on failure.
`python -m projector_tuner` == `cli.main()`; no args → `gui`.

### `gui.py`
- `run_gui()`: Tkinter window "Amlogic Projector Tuner": status panel (connection, HDMI, service,
  sync delay, DNR, NR2, low latency) + buttons: Discover & Connect, Pair…, Refresh, Apply game tweaks,
  Restore defaults, Start service, Stop service, Open picture menu. Pair dialog asks address + 6-digit code.
- ADB calls run in a worker thread; UI updated with `root.after`. Buttons disabled while busy; errors shown in a status bar.
- Tray (if `pystray` importable): generated icon (Pillow), menu Show / Connect / Apply game tweaks / Quit;
  closing the window hides it to tray. Without pystray the window just closes the app.
- Must be importable without a display (no Tk calls at import time).

## Device facts (Amlogic T950S, Android 13 — keep generic in docs)
- Sync (A/V) delay applied to HDMI-in video: `/sys/class/video/hdmin_delay_duration` (write 0 to remove).
- Noise reduction: `/sys/module/aml_media/parameters/dnr_en` (`Y`/`N`), `.../nr2_en` (`1`/`0`).
- `.../use_low_latency` (1 causes tearing on tested unit — the app only reports it and forces 0 in apply).
- HDMI info: `/sys/class/hdmirx/hdmirx0/info` (lines `Hactive: 1920`, `Vactive: 1080`, `Frame Rate: 5998`).
- Boot service (optional, `device/`): init service `gamemode` (`getprop init.svc.gamemode`, `start|stop gamemode`).
- Hidden picture menu: `am start -n com.droidlogic.tv.settings/.pqsettings.PictureModeActivity`.
- apply: `dnr_en=N`, `nr2_en=0`, `use_low_latency=0`, `hdmin_delay_duration=0`.
- restore: `dnr_en=Y`, `nr2_en=1`, `use_low_latency=0` (sync delay is recomputed by the system on next input open).
- Writes to sysfs need root; the ADB shell on these userdebug builds is root.

## README.md (English, with a short Spanish section)
What it does, requirements (adb platform-tools, Python), how to enable wireless debugging (incl. using
Activity Launcher to open hidden `com.android.tv.settings` developer options), pairing, usage (GUI + CLI),
`device/` boot service install steps (`adb remount` overlay, reversible), safety/risk notes, license.
