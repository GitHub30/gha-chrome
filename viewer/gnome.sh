#!/bin/bash
# Starts Ubuntu's GNOME session on a virtual display that can change its size, and waits for the viewer's URL.
# Usage, after viewer/start.sh: DISPLAY=:99 DBUS_SESSION_BUS_ADDRESS=... bash viewer/gnome.sh
export LANG=ja_JP.UTF-8 LANGUAGE=ja XDG_SESSION_TYPE=x11 XDG_CURRENT_DESKTOP=ubuntu:GNOME XDG_SESSION_CLASS=user \
  XDG_SESSION_DESKTOP=ubuntu DESKTOP_SESSION=ubuntu GNOME_SHELL_SESSION_MODE=ubuntu XDG_MENU_PREFIX=gnome- \
  XDG_CONFIG_DIRS=/etc/xdg/xdg-ubuntu:/etc/xdg \
  XDG_DATA_DIRS=/usr/share/ubuntu:/usr/share/gnome:/usr/local/share:/usr/share
cd ~ || exit
xdg-user-dirs-update

# Desktop programs only see fonts that are complete when they start.
timeout 30 tail --pid="$(cat "$RUNNER_TEMP/font.pid")" -f /dev/null || echo "::warning::Font download is slow"

set_all() { while read -r schema key value; do gsettings set "$schema" "$key" "$value"; done; }
set_all <<'EOF'
org.gnome.shell favorite-apps ['google-chrome.desktop','org.gnome.Nautilus.desktop','org.gnome.Terminal.desktop','org.gnome.TextEditor.desktop','org.gnome.Settings.desktop']
org.gnome.desktop.interface enable-animations false
org.gnome.desktop.session idle-delay 0
org.gnome.desktop.screensaver lock-enabled false
org.gnome.desktop.lockdown disable-lock-screen true
EOF

# The same options as in the Chrome workflow.
mkdir -p ~/.local/share/applications
sed 's|^Exec=/usr/bin/google-chrome-stable|& --no-first-run --no-default-browser-check|' \
  /usr/share/applications/google-chrome.desktop > ~/.local/share/applications/google-chrome.desktop

# Only serves as a display here. Unlike Xvfb it can change its size.
setsid nohup Xvnc "$DISPLAY" -geometry 1280x800 -depth 24 -SecurityTypes None -rfbport -1 > "$RUNNER_TEMP/display.log" 2>&1 &
for _ in $(seq 50); do [ -S "/tmp/.X11-unix/X${DISPLAY#:}" ] && break; sleep 0.1; done
dbus-update-activation-environment --systemd --all
setsid nohup gnome-session --session=ubuntu > "$RUNNER_TEMP/gnome.log" 2>&1 &

cd "$RUNNER_TEMP" || exit
for _ in $(seq 150); do
  url=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' tunnel.log | grep -v '//api\.' | head -1)
  if [ -n "$url" ] && [ -x ffmpeg ] && grep -q 'Registered tunnel connection' tunnel.log &&
    gdbus call --session --dest org.gnome.Shell --object-path /org/gnome/Shell \
      --method org.freedesktop.DBus.Properties.Get org.gnome.Shell ShellVersion > /dev/null 2>&1; then ready=1; break; fi
  sleep 0.2
done
if [ -z "$ready" ]; then
  echo "GNOME, ffmpeg or tunnel did not start"
  tail -20 display.log gnome.log ffmpeg.log; journalctl --user -n 40 --no-pager; grep -E 'ERR|failed' tunnel.log
  exit 1
fi
echo "$url/$(cat path)" > url
