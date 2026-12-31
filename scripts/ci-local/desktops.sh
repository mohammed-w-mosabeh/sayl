#!/usr/bin/env bash
# Opens the packaged app in sway, KWin (Wayland) and a bare X server, and photographs each.
#
#   scripts/ci-local/desktops.sh [x11] [sway] [kwin]    (default: all three)
#
# Needs the AppImage that package.sh build leaves in build/ci-local/dist, and the image of run.sh.
# The compositors run nested in a virtual X server inside a container without a network, so this
# machine's own desktop is not touched. Not covered: GNOME Shell and KDE Plasma themselves.
# The pictures are in build/ci-local/desktops; look at them, a blank window also ends well.
set -euo pipefail

if [[ ${1:-} != --inside ]]; then
  repo=$(cd "$(dirname "$0")/../.." && pwd)
  out="$repo/build/ci-local/desktops"
  mkdir -p "$out"
  desktops=("$@")
  ((${#desktops[@]})) || desktops=(x11 sway kwin)
  declare -A pids=()
  for desktop in "${desktops[@]}"; do
    docker run --rm --init --network none --shm-size=1g --security-opt seccomp=unconfined \
      --volume "$repo:/src:ro" --volume "$out:/out" --volume /usr/share/fonts:/usr/share/fonts:ro \
      sayl-ci:noble bash /src/scripts/ci-local/desktops.sh --inside "$desktop" \
      >"$out/$desktop.log" 2>&1 &
    pids[$desktop]=$!
  done
  failed=0
  for desktop in "${!pids[@]}"; do
    if wait "${pids[$desktop]}"; then echo "done  $desktop"; else echo "FAIL  $desktop" && failed=1; fi
  done
  exit "$failed"
fi

desktop=$2
cd /tmp
/src/build/ci-local/dist/*.AppImage --appimage-extract >/dev/null
export LIBGL_ALWAYS_SOFTWARE=1 GDK_GL=software WEBKIT_DISABLE_DMABUF_RENDERER=1 GSETTINGS_BACKEND=memory
unset DISPLAY WAYLAND_DISPLAY

Xvfb :7 -screen 0 1280x800x24 -fbdir /tmp >/dev/null 2>&1 &
sleep 1
case $desktop in
x11) export DISPLAY=:7 XDG_SESSION_TYPE=x11 ;;
sway)
  printf 'output * mode 1280x800\nseat * hide_cursor 1\n' >/tmp/sway.conf
  DISPLAY=:7 WLR_BACKENDS=x11 WLR_RENDERER=pixman sway -c /tmp/sway.conf &
  export XDG_CURRENT_DESKTOP=sway
  ;;
kwin)
  DISPLAY=:7 dbus-run-session -- kwin_wayland --x11-display :7 --width 1280 --height 800 --no-lockscreen --socket wayland-kwin &
  export XDG_CURRENT_DESKTOP=KDE
  ;;
esac
if [[ $desktop != x11 ]]; then
  for _ in $(seq 60); do
    socket=$(find "$XDG_RUNTIME_DIR" -maxdepth 1 -name 'wayland-*' -type s | head -n 1)
    [[ -n $socket ]] && break
    sleep 0.5
  done
  export WAYLAND_DISPLAY=${socket##*/} XDG_SESSION_TYPE=wayland GDK_BACKEND=wayland
fi

shot() { ffmpeg -loglevel error -y -f image2 -c:v xwd -i /tmp/Xvfb_screen0 "/out/$desktop-$1.png"; }

mkdir -p ~/.config/sayl
echo 'ytdlp_index = "http://127.0.0.1:9"' >~/.config/sayl/config.toml
dbus-run-session -- bash -ec '
  squashfs-root/AppRun sayld >/tmp/sayld.log 2>&1 & sayld=$!
  for _ in $(seq 80); do squashfs-root/AppRun sayl ls >/dev/null 2>&1 && break; sleep 0.5; done
  squashfs-root/AppRun >/tmp/app.log 2>&1 & app=$!
  sleep 15; touch /tmp/first; sleep 3
  kill $app; wait $app 2>/dev/null || true
  squashfs-root/AppRun sayl config ui "{\"language\": \"ar\", \"theme\": \"dark\", \"welcomed\": true}"
  squashfs-root/AppRun sayl add http://127.0.0.1:9/file.iso >/dev/null || true
  rm -rf ~/.local/share/io.github.*  # The window'"'"'s own copy of the preferences.
  squashfs-root/AppRun >>/tmp/app.log 2>&1 & app=$!
  sleep 12; touch /tmp/second; sleep 3
  kill $app $sayld; wait || true
' &
session=$!
for name in first second; do
  for _ in $(seq 200); do [[ -e /tmp/$name ]] && break; sleep 0.5; done
  shot "$name"
done
wait "$session" || true
tail -n 30 /tmp/app.log /tmp/sayld.log
[[ -s /out/$desktop-first.png && -s /out/$desktop-second.png ]]
