#!/bin/bash
# Start Xvfb, enable the KiCad IPC API server, open a demo board in the PCB editor,
# then run the given command (default: keep the container alive).
set -u
T0=$(date +%s.%N)
export DISPLAY="${DISPLAY:-:99}"
CFG="$HOME/.config/kicad/10.0"
mkdir -p "$CFG" /tmp/kicad /tmp/work

Xvfb "$DISPLAY" -screen 0 1600x1000x24 -nolisten tcp >/tmp/xvfb.log 2>&1 &
for _ in $(seq 50); do xdpyinfo >/dev/null 2>&1 && break; sleep 0.1; done

# IPC API server switch (kicad_common.json, section "api").
cat > "$CFG/kicad_common.json" <<JSON
{
  "api": { "enable_server": true, "interpreter_path": "" },
  "system": { "first_run_shown": true },
  "session": { "remember_open_files": false }
}
JSON

# Work on a copy so the image's demo files stay untouched.
cp -r "$BOARD_SRC"/. /tmp/work/
BOARD="/tmp/work/$BOARD_FILE"

pcbnew "$BOARD" >/tmp/pcbnew.log 2>&1 &

# KiCad shows a modal first-run wizard ("KiCad Setup") even with the config above, and the
# API answers "not ready" while it is open. No config key found. There is no window manager,
# so focus the window by name and use the keyboard: Escape = Cancel, Enter = Yes on the
# "Confirmation" box. (xdotool key --window does not reach GTK; windowfocus + key does.)
# Under CPU load the Confirmation box can take several seconds to appear, so wait for it, and only
# record success once the wizard window is gone; otherwise the ready loop calls this again.
dismiss_wizard() {
  local w c
  w=$(xdotool search --name "KiCad Setup" 2>/dev/null | head -1)
  [ -n "$w" ] || return 1
  c=$(xdotool search --name "Confirmation" 2>/dev/null | head -1)
  if [ -z "$c" ]; then
    xdotool windowfocus "$w"; xdotool key Escape
    for _ in $(seq 40); do
      c=$(xdotool search --name "Confirmation" 2>/dev/null | head -1)
      [ -n "$c" ] && break
      sleep 0.25
    done
  fi
  [ -n "$c" ] && { xdotool windowfocus --sync "$c"; xdotool key Return; sleep 0.5; }
  if [ -z "$(xdotool search --name "KiCad Setup" 2>/dev/null)" ]; then
    echo "first-run wizard dismissed" >>/tmp/wizard.log
  fi
}

# API is ready when the socket exists and a ping answers.
for i in $(seq 600); do
  if [ -S /tmp/kicad/api.sock ] && /opt/kipy/bin/python - <<'PY' 2>/dev/null
from kipy import KiCad
KiCad(timeout_ms=2000).ping()
PY
  then
    echo "API_READY_SECONDS=$(python3 -c "import time,sys;print(round(time.time()-float(sys.argv[1]),2))" "$T0")"; touch /tmp/api_ready; break
  fi
  [ -f /tmp/wizard.log ] || dismiss_wizard
  sleep 0.5
done
[ -f /tmp/api_ready ] || echo "API_NOT_READY (see /tmp/pcbnew.log)"
exec "$@"
