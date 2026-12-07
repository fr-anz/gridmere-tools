#!/usr/bin/env bash
# Launch Gridmere in its own fullscreen Xwayland server so it keeps X focus
# while you use other windows. Gridmere Fisher's Background input talks to it.
#
#   ./run_game.sh            # display :5 on the laptop screen (eDP-1)
#   ./run_game.sh :6 DP-1    # another display number / monitor
#
# The niri rule in ~/.config/niri/cfg/rules.kdl puts the "Xwayland on :5" window
# on the "fishing" workspace. Background capture reads directly from the X server,
# so you can switch workspaces or cover the window freely.
set -euo pipefail

DISPLAY_NUM="${1:-:5}"
OUTPUT="${2:-eDP-1}"
GAME_DIR="${GRIDMERE_DIR:-$HOME/Downloads/Gridmere 30.11.26}"
SOCKET="/tmp/.X11-unix/X${DISPLAY_NUM#:}"

if [[ -e "$SOCKET" ]]; then
    echo "Display $DISPLAY_NUM is already in use; pass another, e.g. ./run_game.sh :6" >&2
    exit 1
fi

# The monitor's logical size, e.g. "1920 1080".
read -r WIDTH HEIGHT < <(niri msg --json outputs | python3 -c "
import json, sys
logical = json.load(sys.stdin)['$OUTPUT']['logical']
print(logical['width'], logical['height'])")

# -geometry fixes the X screen size; without it a fullscreen Xwayland stays 640x480
# and the game starts at that size.
Xwayland "$DISPLAY_NUM" -fullscreen -geometry "${WIDTH}x${HEIGHT}" -output "$OUTPUT" -nolisten tcp &
XWL=$!
trap 'kill "$XWL" 2>/dev/null' EXIT

# Wait until the X screen has the monitor's size, so the game starts at full resolution.
for _ in $(seq 50); do
    [[ "$(DISPLAY="$DISPLAY_NUM" xdotool getdisplaygeometry 2>/dev/null)" == "$WIDTH $HEIGHT" ]] && break
    sleep 0.1
done
echo "X screen $DISPLAY_NUM: $(DISPLAY="$DISPLAY_NUM" xdotool getdisplaygeometry)"

cd "$GAME_DIR"
# Unset WAYLAND_DISPLAY so Wine uses its X11 driver on the nested server, and ask
# Unity for a borderless window covering the whole screen.
env -u WAYLAND_DISPLAY DISPLAY="$DISPLAY_NUM" gamemoderun wine Gridmere.exe \
    -screen-width "$WIDTH" -screen-height "$HEIGHT" -screen-fullscreen 0 -popupwindow
