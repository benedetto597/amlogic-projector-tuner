"""Device shell scripts, status parser, and Projector controller."""

from __future__ import annotations

from dataclasses import dataclass
import logging
from typing import Literal

from projector_tuner.adb import AdbClient, RunResult
from projector_tuner.logsetup import redact

logger = logging.getLogger(__name__)

_AML_PARAMS = "/sys/module/aml_media/parameters"
_HDMIN_DELAY = "/sys/class/video/hdmin_delay_duration"
_HDMIRX_INFO = "/sys/class/hdmirx/hdmirx0/info"
_PICTURE_MENU_ACTIVITY = "com.droidlogic.tv.settings/.pqsettings.PictureModeActivity"

STATUS_SCRIPT = f"""\
echo "service=$(getprop init.svc.gamemode 2>/dev/null)"
echo "sync_delay=$(cat {_HDMIN_DELAY} 2>/dev/null)"
echo "dnr=$(cat {_AML_PARAMS}/dnr_en 2>/dev/null)"
echo "nr2=$(cat {_AML_PARAMS}/nr2_en 2>/dev/null)"
echo "low_latency=$(cat {_AML_PARAMS}/use_low_latency 2>/dev/null)"
hdmi=""
if [ -r {_HDMIRX_INFO} ]; then
  while IFS= read -r line; do
    trimmed=${{line#"${{line%%[! 	]*}}"}}
    case "$trimmed" in
      Hactive:*) hdmi="${{hdmi}}Hactive:${{trimmed#*:}};" ;;
      Vactive:*) hdmi="${{hdmi}}Vactive:${{trimmed#*:}};" ;;
      "Frame Rate:"*|FrameRate:*) hdmi="${{hdmi}}FrameRate:${{trimmed#*:}};" ;;
    esac
  done < {_HDMIRX_INFO}
fi
echo "hdmi=$(printf '%s' "$hdmi" | tr -d ' \\t\\r')"
"""


@dataclass
class Status:
    """Current projector state read over ADB."""

    connected: bool
    service_running: bool | None = None
    sync_delay_ms: int | None = None
    dnr: bool | None = None
    nr2: bool | None = None
    low_latency: bool | None = None
    hdmi: str | None = None


def _parse_int(value: str | None) -> int | None:
    if value is None or not value:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def _parse_yn(value: str | None) -> bool | None:
    if value is None:
        return None
    upper = value.upper()
    if upper == "Y":
        return True
    if upper == "N":
        return False
    return None


def _parse_int_bool(value: str | None) -> bool | None:
    parsed = _parse_int(value)
    return None if parsed is None else parsed != 0


def _parse_hdmi(value: str | None) -> str | None:
    if not value:
        return None
    fields: dict[str, int] = {}
    for item in value.split(";"):
        if ":" not in item:
            continue
        raw_key, raw_val = item.split(":", 1)
        key = raw_key.replace(" ", "").strip()
        num = _parse_int(raw_val.strip())
        if key and num is not None:
            fields[key] = num

    hactive = fields.get("Hactive")
    vactive = fields.get("Vactive")
    if hactive is None or vactive is None or hactive <= 0 or vactive <= 0:
        return None

    frame_rate = fields.get("FrameRate")
    if frame_rate is not None and frame_rate > 0:
        hz = round(frame_rate / 100)
        return f"{hactive}x{vactive}@{hz}"
    return f"{hactive}x{vactive}"


def parse_status(text: str) -> Status:
    """Parse key=value status output from STATUS_SCRIPT."""
    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        if "=" not in raw_line:
            continue
        key, val = raw_line.split("=", 1)
        key = key.strip()
        if key:
            values[key] = val.strip()

    raw_service = values.get("service", "")
    service_running: bool | None = None
    if raw_service:
        service_running = raw_service == "running"

    return Status(
        connected=True,
        service_running=service_running,
        sync_delay_ms=_parse_int(values.get("sync_delay")),
        dnr=_parse_yn(values.get("dnr")),
        nr2=_parse_int_bool(values.get("nr2")),
        low_latency=_parse_int_bool(values.get("low_latency")),
        hdmi=_parse_hdmi(values.get("hdmi")),
    )


def apply_tweaks_script() -> str:
    """Shell snippet to disable noise reduction and zero HDMI-in sync delay."""
    return (
        f"echo N > {_AML_PARAMS}/dnr_en && "
        f"echo 0 > {_AML_PARAMS}/nr2_en && "
        f"echo 0 > {_AML_PARAMS}/use_low_latency && "
        f"echo 0 > {_HDMIN_DELAY}"
    )


def restore_defaults_script() -> str:
    """Shell snippet to restore default noise reduction parameters."""
    return (
        f"echo Y > {_AML_PARAMS}/dnr_en && "
        f"echo 1 > {_AML_PARAMS}/nr2_en && "
        f"echo 0 > {_AML_PARAMS}/use_low_latency"
    )


def service_script(action: Literal["start", "stop"]) -> str:
    """Shell snippet to start or stop the optional gamemode init service."""
    if action not in ("start", "stop"):
        raise ValueError(f"Unsupported service action: {action!r} (expected 'start' or 'stop')")
    return f"{action} gamemode"


def open_picture_menu_script() -> str:
    """Shell snippet to launch the hidden Amlogic picture mode settings activity."""
    return f"am start -n {_PICTURE_MENU_ACTIVITY}"


class Projector:
    """High-level controller for an Amlogic projector over ADB."""

    def __init__(self, client: AdbClient, serial: str) -> None:
        self.client = client
        self.serial = serial

    def _run_shell(self, operation: str, script: str) -> RunResult:
        res = self.client.shell(self.serial, script)
        if res.returncode != 0:
            err = redact(res.stderr.strip())[:200]
            logger.warning(
                "Projector %s failed (exit %d): %s",
                operation,
                res.returncode,
                err,
            )
        return res

    def status(self) -> Status:
        res = self._run_shell("status", STATUS_SCRIPT)
        if res.returncode != 0:
            return Status(connected=False)
        return parse_status(res.stdout)

    def apply_tweaks(self) -> bool:
        return self._run_shell("apply_tweaks", apply_tweaks_script()).returncode == 0

    def restore_defaults(self) -> bool:
        return self._run_shell("restore_defaults", restore_defaults_script()).returncode == 0

    def service(self, action: Literal["start", "stop"]) -> bool:
        return self._run_shell(f"service {action}", service_script(action)).returncode == 0

    def open_picture_menu(self) -> bool:
        return self._run_shell("open_picture_menu", open_picture_menu_script()).returncode == 0
