# amlogic-projector-tuner

Desktop tray app and CLI to reduce HDMI-in input latency on Amlogic-based Android TV projectors over **ADB Wireless Debugging** (TLS + pairing code).

## What it does

Many budget Amlogic Android TV projectors apply an A/V sync buffer and video noise-reduction filters to the HDMI input, adding noticeable input lag for gaming or desktop use. Over wireless ADB, `amlogic-projector-tuner` lets you:

- Discover and connect to the projector via mDNS (`_adb-tls-connect._tcp`).
- Pair once using Android's 6-digit Wireless Debugging pairing code.
- Inspect live status: connection state, HDMI resolution/refresh rate, optional boot service status, sync delay (`hdmin_delay_duration`), DNR, NR2, and low-latency flag.
- Apply low-latency game tweaks (`dnr_en=N`, `nr2_en=0`, `use_low_latency=0`, `hdmin_delay_duration=0`) or restore default image processing parameters.
- Start/stop the optional `gamemode` init service.
- Open the hidden Amlogic picture mode menu (`com.droidlogic.tv.settings/.pqsettings.PictureModeActivity`).

## Requirements

- **Python >= 3.11** (with `tkinter`, included in standard Windows/macOS installers).
- **Android Platform-Tools (`adb`)** available on `PATH`, installed in `%LOCALAPPDATA%\Android\platform-tools\adb.exe` (Windows) or `~/Android/Sdk/platform-tools/adb` (Linux/macOS), or configured via `adb_path` in the user config file.
- Optional: `pystray` and `Pillow` for the system tray icon (installed by default with the package; without them, the GUI still works and closes normally).

## Installation

```bash
pip install .
```

For development and running tests:

```bash
pip install -e ".[dev]"
pytest
```

## Enabling Wireless Debugging on the projector

Android TV projectors often hide the standard Android Developer Options behind a custom launcher:

1. Open **Settings → About** and click **Build** 7 times until Developer Options are enabled.
2. If **Developer options** does not appear in the projector's stock settings menu, install **Activity Launcher** on the projector, open it, find **`com.android.tv.settings`** (Android TV Settings), and launch the **Developer options** activity.
3. Inside Developer Options, enable **Wireless debugging** (make sure the projector and your PC are on the same local network).

## Pairing (one-time setup)

1. On the projector, open **Developer options → Wireless debugging → Pair device with pairing code**.
2. Note the pairing **IP:port** (for example `192.168.1.50:37002`) and the **6-digit pairing code**.
3. Pair using either the GUI (**Pair…** button) or the CLI:

```bash
projector-tuner pair 192.168.1.50:37002 123456
```

After pairing succeeds, connect using **Discover & Connect** in the GUI or `projector-tuner connect` in the CLI.

## Usage

### GUI

Launch the desktop window (default when no subcommand is passed):

```bash
projector-tuner
# or
python -m projector_tuner
```

- All ADB operations run in a background worker thread so the window stays responsive.
- Action buttons are disabled while a command is in progress and errors appear in the bottom status bar.
- When `pystray` and `Pillow` are installed, closing the window minimizes it to the system tray (menu: **Show**, **Connect**, **Apply game tweaks**, **Quit**).

### CLI

```bash
# Discover wireless ADB devices on the LAN via mDNS
projector-tuner discover

# Pair with a 6-digit code
projector-tuner pair 192.168.1.50:37002 123456

# Auto-discover and connect (or specify host:port explicitly)
projector-tuner connect
projector-tuner connect 192.168.1.50:37001

# Inspect status (text or JSON)
projector-tuner status
projector-tuner status --json

# Apply game tweaks or restore defaults
projector-tuner apply
projector-tuner restore

# Control the optional gamemode boot service
projector-tuner service start
projector-tuner service stop

# Open the hidden Amlogic picture mode menu
projector-tuner picture-menu
```

When `ADDRESS` is omitted (or via **Discover & Connect** in the GUI), the app retries mDNS discovery up to 3 times (1 s apart), falls back to an already-connected network ADB device if present, and finally tries `last_address` from `config.json`. Status and action commands likewise prefer a connected device and fall back to `last_address`.

Local connection state (`adb_path`, `last_address`, `device_name`) is stored outside the repository in:

- Windows: `%APPDATA%\amlogic-projector-tuner\config.json`
- Linux / macOS: `~/.config/amlogic-projector-tuner/config.json`

## Optional boot service (`device/`)

Tweaks applied over ADB live in sysfs/RAM and reset when the projector reboots or switches HDMI inputs. The `device/` directory contains an optional, event-driven init service (`gamemode.sh` + `gamemode.rc`) that waits on `logcat` (0% idle CPU) and re-applies game mode parameters whenever the HDMI input tunes or signal changes.

### Installing via `adb remount` overlay (reversible)

> Only do this on builds where `adb root` / `adb remount` is supported and you understand the risks below.

```bash
# 1. Connect to the projector
adb connect 192.168.1.50:37001

# 2. Enable overlayfs remount (may require one reboot the first time)
adb -s 192.168.1.50:37001 remount

# 3. Push the script and init service definition
adb -s 192.168.1.50:37001 push device/gamemode.sh /vendor/bin/gamemode.sh
adb -s 192.168.1.50:37001 push device/gamemode.rc /vendor/etc/init/gamemode.rc

# 4. Set permissions and SELinux context
adb -s 192.168.1.50:37001 shell "chmod 0755 /vendor/bin/gamemode.sh && chmod 0644 /vendor/etc/init/gamemode.rc"

# 5. Reboot to start the service automatically
adb -s 192.168.1.50:37001 reboot
```

### Reverting / uninstalling

- **Temporarily stop:** `projector-tuner service stop` (or `adb shell stop gamemode`).
- **Remove the files:** run `adb remount`, delete `/vendor/bin/gamemode.sh` and `/vendor/etc/init/gamemode.rc`, then reboot.
- Because `adb remount` writes to an overlay on modern Android builds, removing the files (or re-enabling verity with `adb enable-verity`) restores the original vendor partition cleanly.

## Safety and risk notes

- **Root ADB shell required:** Writing to `/sys/module/aml_media/parameters/*` and `/sys/class/video/hdmin_delay_duration` requires root privileges (present by default on many Amlogic `userdebug` projector firmwares). On locked `user` builds, status reads may partially work while writes will fail harmlessly.
- **No `use_low_latency=1`:** Enabling `use_low_latency=1` causes screen tearing on tested units, so this tool only reports its value and forces it to `0` when applying tweaks.
- **Runtime tweaks are temporary:** Using **Apply game tweaks** / **Restore defaults** only modifies runtime sysfs parameters and does not modify flash storage.
- **Boot service uses `adb remount`:** Modifying `/vendor` via `adb remount` overlay can affect OTA updates if left active. Keep backups and proceed at your own risk.

## License

MIT License — see [LICENSE](LICENSE).

---

## Español

Aplicación de escritorio (bandeja del sistema + CLI) para reducir la latencia de entrada HDMI en proyectores Android TV con SoC Amlogic usando **depuración inalámbrica ADB** (TLS + código de emparejamiento).

### Inicio rápido

1. **Activar depuración inalámbrica:** en el proyector, habilita las *Opciones de desarrollador* (7 pulsaciones en *Compilación*). Si el menú está oculto, instala **Activity Launcher** y abre las opciones de desarrollador de `com.android.tv.settings`. Activa **Depuración inalámbrica**.
2. **Emparejar una sola vez:** abre *Vincular dispositivo con código de vinculación* en el proyector y ejecuta:
   ```bash
   projector-tuner pair 192.168.1.50:37002 123456
   ```
3. **Usar la app o la CLI:**
   ```bash
   projector-tuner              # Abre la interfaz gráfica
   projector-tuner connect      # Descubre por mDNS y conecta
   projector-tuner status       # Muestra estado HDMI, retardo y filtros
   projector-tuner apply        # Aplica ajustes de baja latencia
   projector-tuner restore      # Restaura los valores por defecto
   ```

Los ajustes aplicados desde la app son temporales en memoria (se reinician al apagar el proyector). Si deseas aplicarlos automáticamente al abrir la entrada HDMI, consulta la sección **Optional boot service (`device/`)** arriba para instalar el servicio reversible `gamemode`.
