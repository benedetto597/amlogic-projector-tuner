#!/system/bin/sh
# Activa el modo juego HDMI solo cuando se abre la entrada o cambia la señal.
# Bloquea en logcat (0% CPU en reposo); no sondea.
P=/sys/module/aml_media/parameters
V=/sys/class/video
apply() {
  echo 2 > $P/game_mode
  echo 1 > $P/vdin_pc_mode
  echo N > $P/dnr_en
  echo 0 > $P/nr2_en
  echo 0 > $V/hdmin_delay_duration
}
logcat -v brief -T 1 -s TunableTvView:D DroidLogicTvInputService:D | while read -r l; do
  case "$l" in
    *doTune*|*onVideoAvailable*) ( sleep 2; apply; sleep 3; apply; sleep 6; apply ) & ;;
  esac
done
