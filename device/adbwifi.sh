#!/system/bin/sh
# Re-enable ADB wireless debugging after boot (Android resets it on every boot).
# Still requires TLS pairing: only previously paired computers can connect.
# Waits up to ~2 min for Wi-Fi to come up, then enables it once.
i=0
while [ $i -lt 60 ]; do
  if ip -4 addr show wlan0 2>/dev/null | grep -q "inet "; then
    sleep 5
    settings put global adb_wifi_enabled 1
    exit 0
  fi
  i=$((i + 1))
  sleep 2
done
exit 1
