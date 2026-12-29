#!/bin/bash
# Starts Ubuntu's GNOME without a screen. viewer/gnome.py then adds a virtual one of the viewer's size.
# Usage, after viewer/install.sh gnome: DBUS_SESSION_BUS_ADDRESS=... bash viewer/gnome.sh
unset DISPLAY
export GSK_RENDERER=cairo  # Without a GPU, programs open faster than with OpenGL.
export GIO_USE_NETWORK_MONITOR=netlink  # NetworkManager would tell programs that they are offline.
. "$GITHUB_WORKSPACE/viewer/language.sh"
export LANG=$locale.UTF-8 LANGUAGE=$languages XDG_SESSION_TYPE=wayland XDG_CURRENT_DESKTOP=ubuntu:GNOME XDG_SESSION_CLASS=user \
  XDG_SESSION_DESKTOP=ubuntu DESKTOP_SESSION=ubuntu GNOME_SHELL_SESSION_MODE=ubuntu XDG_MENU_PREFIX=gnome- \
  XDG_CONFIG_DIRS=/etc/xdg/xdg-ubuntu:/etc/xdg \
  XDG_DATA_DIRS=/usr/share/ubuntu:/usr/share/gnome:/usr/local/share:/usr/share
extensions=~/.local/share/gnome-shell/extensions
mkdir -p "$extensions" ~/.local/share/{applications,gnome-shell} ~/.config/systemd/user
touch ~/.local/share/gnome-shell/lock-warning-shown  # GNOME would show that it can't lock the screen.
cp -r "$GITHUB_WORKSPACE/viewer/gnome-extension" "$extensions/viewer@gha-chrome"
cd ~ || exit
xdg-user-dirs-update

while read -r schema key value; do gsettings set "$schema" "$key" "$value"; done <<'EOF'
org.gnome.shell favorite-apps ['google-chrome.desktop','org.gnome.Nautilus.desktop','org.gnome.Ptyxis.desktop','org.gnome.TextEditor.desktop','org.gnome.Settings.desktop']
org.gnome.shell enabled-extensions ['viewer@gha-chrome']
org.gnome.shell disable-extension-version-validation true
org.gnome.desktop.interface enable-animations false
org.gnome.desktop.session idle-delay 0
org.gnome.desktop.lockdown disable-lock-screen true
EOF

# The same options as in the Chrome workflow.
sed 's|^Exec=/usr/bin/google-chrome-stable|& --no-first-run --no-default-browser-check --password-store=basic|' \
  /usr/share/applications/google-chrome.desktop > ~/.local/share/applications/google-chrome.desktop

# Programs wait for the graphical session, which only a service can start.
cat > ~/.config/systemd/user/desktop.service <<EOF
[Unit]
BindsTo=graphical-session.target
Before=graphical-session.target
Wants=graphical-session-pre.target
After=graphical-session-pre.target
[Service]
Type=notify
ExecStart=/usr/bin/gnome-shell --headless --wayland
StandardOutput=file:$RUNNER_TEMP/gnome.log
StandardError=inherit
EOF
systemctl --user daemon-reload
dbus-update-activation-environment --systemd --all
bash "$GITHUB_WORKSPACE/viewer/audio.sh"
if ! timeout 40 systemctl --user start desktop; then
  echo "GNOME did not start"
  tail -20 "$RUNNER_TEMP/gnome.log"
  journalctl --user -n 40 --no-pager
  exit 1
fi
sudo systemctl start --no-block NetworkManager
# Chrome opens faster once its files were read.
cat /opt/google/chrome/{chrome,*.pak,icudtl.dat,locales/$language*.pak} > /dev/null 2>&1 &
