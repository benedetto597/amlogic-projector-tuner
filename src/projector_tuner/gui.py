"""Desktop Tkinter GUI with optional system tray icon."""

from __future__ import annotations

from collections.abc import Callable
import logging
import subprocess
import threading
from typing import Any, Literal

from projector_tuner.adb import (
    AdbClient,
    AdbNotFound,
    ConnectOutcome,
    connect_projector,
    find_adb,
    merge_connection_config,
    resolve_serial,
)
from projector_tuner.config import load_config, save_config
from projector_tuner.device import Projector, Status
from projector_tuner.logsetup import redact, setup_logging

logger = logging.getLogger(__name__)


def _tcl_error_types() -> tuple[type[BaseException], ...]:
    """Return (tkinter.TclError,) lazily without requiring a display at import time."""
    try:
        import tkinter
    except ImportError:
        return ()
    return (tkinter.TclError,)


def _format_bool(value: bool | None, true_text: str = "On", false_text: str = "Off") -> str:
    if value is None:
        return "—"
    return true_text if value else false_text


def _build_tray_image() -> Any:
    """Create a 64x64 RGBA tray icon using Pillow."""
    from PIL import Image, ImageDraw

    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((4, 4, size - 4, size - 4), radius=14, fill=(30, 41, 59, 255))
    draw.ellipse((14, 14, size - 14, size - 14), fill=(56, 189, 248, 255))
    draw.ellipse((23, 23, size - 23, size - 23), fill=(15, 23, 42, 255))
    draw.ellipse((27, 25, 34, 32), fill=(240, 249, 255, 255))
    return img


def _start_tray_icon(
    on_show: Callable[[], None],
    on_connect: Callable[[], None],
    on_apply: Callable[[], None],
    on_quit: Callable[[], None],
) -> Any | None:
    """Start optional pystray system tray icon; returns None if unavailable."""
    try:
        import pystray
        image = _build_tray_image()
    except ImportError:
        return None
    except Exception:
        logger.exception("Failed to initialize system tray dependencies")
        return None

    try:
        menu = pystray.Menu(
            pystray.MenuItem("Show", lambda _icon, _item: on_show(), default=True),
            pystray.MenuItem("Connect", lambda _icon, _item: on_connect()),
            pystray.MenuItem("Apply game tweaks", lambda _icon, _item: on_apply()),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit", lambda _icon, _item: on_quit()),
        )
        icon = pystray.Icon("amlogic-projector-tuner", image, "Amlogic Projector Tuner", menu)
        icon.run_detached()
    except Exception:
        logger.exception("Failed to start system tray icon")
        return None
    return icon


class _ProjectorApp:
    """Tkinter application controller."""

    def __init__(self, root: Any) -> None:
        import tkinter as tk
        from tkinter import ttk

        self._tk = tk
        self._ttk = ttk
        self.root = root
        self.root.report_callback_exception = self._report_tk_exception
        self.root.title("Amlogic Projector Tuner")
        self.root.resizable(False, False)

        self._cfg: dict[str, Any] = load_config()
        self._serial: str | None = None
        self._device_name: str | None = (
            str(self._cfg["device_name"]) if isinstance(self._cfg.get("device_name"), str) else None
        )
        self._busy = False
        self._closing = False
        self._buttons: list[Any] = []
        self._status_vars: dict[str, Any] = {}
        self._status_bar_var = tk.StringVar(value="Ready.")
        self._status_bar_label: Any = None

        self._build_ui()

        self._tray_icon = _start_tray_icon(
            on_show=lambda: self._post(self._show_window),
            on_connect=lambda: self._post(self._on_discover_connect),
            on_apply=lambda: self._post(self._on_apply_tweaks),
            on_quit=lambda: self._post(self._quit_app),
        )

        self.root.protocol("WM_DELETE_WINDOW", self._on_close_window)
        self.root.after(150, self._on_initial_check)

    def _build_ui(self) -> None:
        tk = self._tk
        ttk = self._ttk

        main = ttk.Frame(self.root, padding=12)
        main.grid(row=0, column=0, sticky="nsew")

        status_frame = ttk.LabelFrame(main, text="Projector Status", padding=10)
        status_frame.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        status_frame.columnconfigure(1, weight=1, minsize=210)

        rows = (
            ("connection", "Connection:"),
            ("hdmi", "HDMI:"),
            ("service", "Service:"),
            ("sync_delay", "Sync delay:"),
            ("dnr", "DNR:"),
            ("nr2", "NR2:"),
            ("low_latency", "Low latency:"),
        )
        for idx, (key, label_text) in enumerate(rows):
            var = tk.StringVar(value="Disconnected" if key == "connection" else "—")
            self._status_vars[key] = var
            ttk.Label(status_frame, text=label_text).grid(
                row=idx, column=0, sticky="w", padx=(0, 12), pady=2
            )
            ttk.Label(status_frame, textvariable=var).grid(
                row=idx, column=1, sticky="w", pady=2
            )

        actions_frame = ttk.LabelFrame(main, text="Actions", padding=10)
        actions_frame.grid(row=1, column=0, sticky="ew", pady=(0, 10))
        actions_frame.columnconfigure(0, weight=1, uniform="btn")
        actions_frame.columnconfigure(1, weight=1, uniform="btn")

        button_specs = [
            ("Discover & Connect", self._on_discover_connect),
            ("Pair…", self._on_pair_dialog),
            ("Refresh", self._on_refresh),
            ("Apply game tweaks", self._on_apply_tweaks),
            ("Restore defaults", self._on_restore_defaults),
            ("Start service", lambda: self._on_service("start")),
            ("Stop service", lambda: self._on_service("stop")),
            ("Open picture menu", self._on_open_picture_menu),
        ]
        for idx, (text, cmd) in enumerate(button_specs):
            btn = ttk.Button(actions_frame, text=text, command=cmd, width=20)
            btn.grid(row=idx // 2, column=idx % 2, sticky="ew", padx=4, pady=4)
            self._buttons.append(btn)

        sep = ttk.Separator(main, orient="horizontal")
        sep.grid(row=2, column=0, sticky="ew", pady=(0, 6))

        self._status_bar_label = ttk.Label(
            main,
            textvariable=self._status_bar_var,
            wraplength=360,
            anchor="w",
        )
        self._status_bar_label.grid(row=3, column=0, sticky="ew")

    def _report_tk_exception(
        self,
        exc_type: type[BaseException],
        exc_value: BaseException,
        exc_tb: Any,
    ) -> None:
        logger.error(
            "Unhandled Tk callback exception",
            exc_info=(exc_type, exc_value, exc_tb),
        )

    def _post(self, callback: Callable[[], None]) -> None:
        if self._closing:
            return
        try:
            self.root.after(0, callback)
        except (RuntimeError, *_tcl_error_types()):
            pass

    def _set_status_bar(self, message: str, *, is_error: bool = False) -> None:
        self._status_bar_var.set(message)
        if self._status_bar_label is not None:
            color = "#b00020" if is_error else "#1f2937"
            self._status_bar_label.configure(foreground=color)

    def _post_progress(self, message: str) -> None:
        self._post(lambda msg=message: self._set_status_bar(msg, is_error=False))

    def _set_busy(self, busy: bool, message: str | None = None) -> None:
        self._busy = busy
        state = "disabled" if busy else "normal"
        for btn in self._buttons:
            btn.configure(state=state)
        if message is not None:
            self._set_status_bar(message, is_error=False)

    def _update_status_panel(self, status: Status, serial: str | None = None) -> None:
        if not status.connected:
            self._status_vars["connection"].set("Disconnected")
            for key in ("hdmi", "service", "sync_delay", "dnr", "nr2", "low_latency"):
                self._status_vars[key].set("—")
            return

        if serial and self._device_name and self._cfg.get("last_address") == serial:
            conn_text = f"Connected ({self._device_name} — {serial})"
        elif serial:
            conn_text = f"Connected ({serial})"
        else:
            conn_text = "Connected"

        self._status_vars["connection"].set(conn_text)
        self._status_vars["hdmi"].set(status.hdmi or "No signal")
        self._status_vars["service"].set(_format_bool(status.service_running, "Running", "Stopped"))
        delay_text = f"{status.sync_delay_ms} ms" if status.sync_delay_ms is not None else "—"
        self._status_vars["sync_delay"].set(delay_text)
        self._status_vars["dnr"].set(_format_bool(status.dnr))
        self._status_vars["nr2"].set(_format_bool(status.nr2))
        self._status_vars["low_latency"].set(_format_bool(status.low_latency))

    def _get_client(self) -> AdbClient:
        configured = self._cfg.get("adb_path")
        adb_path = find_adb(str(configured) if configured else None)
        return AdbClient(adb_path)

    def _resolve_active_serial(
        self,
        client: AdbClient,
        cfg_snapshot: dict[str, Any],
        *,
        allow_scan: bool = True,
    ) -> tuple[str | None, dict[str, Any]]:
        updated_cfg = dict(cfg_snapshot)

        def _on_connected(outcome: ConnectOutcome) -> None:
            nonlocal updated_cfg
            updated_cfg = merge_connection_config(
                updated_cfg,
                outcome.serial,
                outcome.device_name,
                outcome.device_mac,
            )
            save_config(updated_cfg)

        serial = resolve_serial(
            client,
            updated_cfg,
            preferred=self._serial,
            allow_scan=allow_scan,
            on_progress=self._post_progress if allow_scan else None,
            on_connected=_on_connected,
        )
        return serial, updated_cfg

    def _run_task(
        self,
        busy_message: str,
        worker: Callable[[], Any],
        on_success: Callable[[Any], None],
    ) -> None:
        if self._busy or self._closing:
            return
        self._set_busy(True, busy_message)

        def target() -> None:
            try:
                result = worker()
            except (AdbNotFound, RuntimeError, OSError, subprocess.SubprocessError) as exc:
                logger.warning("Background task failed (%s): %s", type(exc).__name__, redact(str(exc)))
                self._post(lambda err=exc: self._finish_error(err))
            except Exception as exc:
                logger.exception("Unexpected error in background task")
                self._post(lambda err=exc: self._finish_error(err))
            else:
                self._post(lambda res=result: self._finish_success(res, on_success))

        threading.Thread(target=target, daemon=True).start()

    def _finish_error(self, exc: Exception) -> None:
        if self._closing:
            return
        self._set_busy(False)
        self._set_status_bar(f"Error: {exc}", is_error=True)

    def _finish_success(self, result: Any, on_success: Callable[[Any], None]) -> None:
        if self._closing:
            return
        self._set_busy(False)
        on_success(result)

    def _apply_updated_cfg(self, updated: dict[str, Any]) -> None:
        self._cfg = updated
        saved_name = updated.get("device_name")
        self._device_name = saved_name if isinstance(saved_name, str) and saved_name else None

    def _on_initial_check(self) -> None:
        cfg_snapshot = dict(self._cfg)

        def work() -> tuple[str | None, dict[str, Any], Status]:
            client = self._get_client()
            serial, updated = self._resolve_active_serial(
                client, cfg_snapshot, allow_scan=False
            )
            if not serial:
                return None, updated, Status(connected=False)
            return serial, updated, Projector(client, serial).status()

        def done(result: tuple[str | None, dict[str, Any], Status]) -> None:
            serial, updated, st = result
            self._apply_updated_cfg(updated)
            self._serial = serial if st.connected else None
            self._update_status_panel(st, self._serial)
            if st.connected:
                self._set_status_bar(f"Connected to {self._serial}.")
            else:
                self._set_status_bar("Not connected. Click 'Discover & Connect' or 'Pair…'.")

        self._run_task("Checking ADB status…", work, done)

    def _on_discover_connect(self) -> None:
        cfg_snapshot = dict(self._cfg)

        def work() -> tuple[str, dict[str, Any], Status]:
            client = self._get_client()
            outcome = connect_projector(
                client,
                cfg_snapshot,
                on_progress=self._post_progress,
            )
            updated = merge_connection_config(
                cfg_snapshot,
                outcome.serial,
                outcome.device_name,
                outcome.device_mac,
            )
            save_config(updated)
            st = Projector(client, outcome.serial).status()
            return outcome.serial, updated, st

        def done(result: tuple[str, dict[str, Any], Status]) -> None:
            target, updated, st = result
            self._apply_updated_cfg(updated)
            self._serial = target if st.connected else None
            self._update_status_panel(st, target)
            if st.connected:
                self._set_status_bar(f"Connected to {target}.")
            else:
                self._set_status_bar(
                    f"Connected to {target}, but status read failed.", is_error=True
                )

        self._run_task("Discovering and connecting…", work, done)

    def _on_refresh(self) -> None:
        cfg_snapshot = dict(self._cfg)

        def work() -> tuple[str | None, dict[str, Any], Status]:
            client = self._get_client()
            serial, updated = self._resolve_active_serial(client, cfg_snapshot)
            if not serial:
                raise RuntimeError("No connected projector. Click 'Discover & Connect' first.")
            return serial, updated, Projector(client, serial).status()

        def done(result: tuple[str | None, dict[str, Any], Status]) -> None:
            serial, updated, st = result
            self._apply_updated_cfg(updated)
            self._serial = serial if st.connected else None
            self._update_status_panel(st, serial)
            if st.connected:
                self._set_status_bar("Status refreshed.")
            else:
                self._set_status_bar("Projector is offline or disconnected.", is_error=True)

        self._run_task("Refreshing status…", work, done)

    def _run_projector_action(
        self,
        busy_message: str,
        success_message: str,
        failure_message: str,
        action: Callable[[Projector], bool],
    ) -> None:
        cfg_snapshot = dict(self._cfg)

        def work() -> tuple[str, dict[str, Any], bool, Status]:
            client = self._get_client()
            serial, updated = self._resolve_active_serial(client, cfg_snapshot)
            if not serial:
                raise RuntimeError("No connected projector. Click 'Discover & Connect' first.")
            proj = Projector(client, serial)
            ok = action(proj)
            st = proj.status()
            return serial, updated, ok, st

        def done(result: tuple[str, dict[str, Any], bool, Status]) -> None:
            serial, updated, ok, st = result
            self._apply_updated_cfg(updated)
            self._serial = serial if st.connected else None
            self._update_status_panel(st, serial)
            if ok:
                self._set_status_bar(success_message)
            else:
                logger.warning("%s", failure_message)
                self._set_status_bar(failure_message, is_error=True)

        self._run_task(busy_message, work, done)

    def _on_apply_tweaks(self) -> None:
        self._run_projector_action(
            "Applying game tweaks…",
            "Applied low-latency game tweaks.",
            "Failed to apply tweaks (root ADB shell required).",
            lambda proj: proj.apply_tweaks(),
        )

    def _on_restore_defaults(self) -> None:
        self._run_projector_action(
            "Restoring defaults…",
            "Restored default image parameters.",
            "Failed to restore defaults.",
            lambda proj: proj.restore_defaults(),
        )

    def _on_service(self, action: Literal["start", "stop"]) -> None:
        verb = "Starting" if action == "start" else "Stopping"
        past = "Started" if action == "start" else "Stopped"
        self._run_projector_action(
            f"{verb} gamemode service…",
            f"{past} gamemode service.",
            f"Failed to {action} gamemode service.",
            lambda proj: proj.service(action),
        )

    def _on_open_picture_menu(self) -> None:
        self._run_projector_action(
            "Opening picture menu…",
            "Opened picture mode menu on projector.",
            "Failed to open picture mode menu.",
            lambda proj: proj.open_picture_menu(),
        )

    def _on_pair_dialog(self) -> None:
        if self._busy:
            return
        tk = self._tk
        ttk = self._ttk

        dlg = tk.Toplevel(self.root)
        dlg.title("Pair Wireless Debugging")
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()

        frame = ttk.Frame(dlg, padding=12)
        frame.grid(row=0, column=0, sticky="nsew")

        ttk.Label(
            frame,
            text="Enter the IP:port and 6-digit code shown on the projector:",
        ).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))

        addr_var = tk.StringVar()
        code_var = tk.StringVar()
        err_var = tk.StringVar()

        ttk.Label(frame, text="Address (IP:port):").grid(row=1, column=0, sticky="w", pady=4)
        addr_entry = ttk.Entry(frame, textvariable=addr_var, width=26)
        addr_entry.grid(row=1, column=1, sticky="ew", padx=(8, 0), pady=4)

        ttk.Label(frame, text="6-digit code:").grid(row=2, column=0, sticky="w", pady=4)
        code_entry = ttk.Entry(frame, textvariable=code_var, width=26)
        code_entry.grid(row=2, column=1, sticky="ew", padx=(8, 0), pady=4)

        ttk.Label(frame, textvariable=err_var, foreground="#b00020").grid(
            row=3, column=0, columnspan=2, sticky="w", pady=(4, 4)
        )

        btn_row = ttk.Frame(frame)
        btn_row.grid(row=4, column=0, columnspan=2, sticky="e", pady=(6, 0))

        def submit(_event: Any = None) -> None:
            address = addr_var.get().strip()
            code = code_var.get().strip()
            if ":" not in address:
                err_var.set("Enter address as host:port (e.g. 192.168.1.50:37002).")
                return
            if len(code) != 6 or not code.isdigit():
                err_var.set("Pairing code must be 6 digits.")
                return
            dlg.destroy()
            self._perform_pair(address, code)

        ttk.Button(btn_row, text="Cancel", command=dlg.destroy).grid(row=0, column=0, padx=(0, 6))
        ttk.Button(btn_row, text="Pair", command=submit).grid(row=0, column=1)

        dlg.bind("<Return>", submit)
        dlg.bind("<Escape>", lambda _event: dlg.destroy())
        addr_entry.focus_set()

    def _perform_pair(self, address: str, code: str) -> None:
        def work() -> bool:
            client = self._get_client()
            return client.pair(address, code)

        def done(ok: bool) -> None:
            if ok:
                self._set_status_bar(
                    f"Paired with {address}. Click 'Discover & Connect' to connect."
                )
            else:
                logger.warning("Pairing failed")
                self._set_status_bar(
                    f"Pairing with {address} failed. Verify address and 6-digit code.",
                    is_error=True,
                )

        self._run_task(f"Pairing with {address}…", work, done)

    def _show_window(self) -> None:
        if self._closing:
            return
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def _on_close_window(self) -> None:
        if self._tray_icon is not None:
            self.root.withdraw()
        else:
            self._quit_app()

    def _quit_app(self) -> None:
        if self._closing:
            return
        self._closing = True
        if self._tray_icon is not None:
            try:
                self._tray_icon.stop()
            except Exception:
                logger.exception("Failed to stop system tray icon")
            self._tray_icon = None
        try:
            self.root.destroy()
        except _tcl_error_types():
            pass


def run_gui() -> None:
    """Launch the Amlogic Projector Tuner desktop window."""
    setup_logging()
    import tkinter as tk

    root = tk.Tk()
    _ProjectorApp(root)
    root.mainloop()
