#!/bin/bash
# Installs the parts of ubuntu-desktop-minimal that matter for the viewer, or only what is needed for sound.
# Usage: bash viewer/install.sh gnome|sound
# Unpacks the packages in parallel without their install scripts, which takes a fifth of the time that
# apt needs. apt does not know about them afterwards, which is fine for a runner that is thrown away.
packages=(pipewire pipewire-pulse wireplumber libpulse0)
if [ "$1" = gnome ]; then
  packages+=(
    gnome-shell ubuntu-session ubuntu-settings ubuntu-wallpapers fonts-ubuntu
    gnome-shell-extension-ubuntu-dock gnome-shell-extension-appindicator gir1.2-dbusmenu-glib-0.4
    yaru-theme-gnome-shell yaru-theme-gtk yaru-theme-icon adwaita-icon-theme librsvg2-common
    gnome-settings-daemon libgl1-mesa-dri at-spi2-core xdg-user-dirs language-pack-ja language-pack-gnome-ja
    nautilus ptyxis gnome-text-editor gnome-calculator gnome-system-monitor gnome-control-center
    python3-gi gstreamer1.0-pipewire gstreamer1.0-tools gstreamer1.0-plugins-base
  )
fi
# Only the package lists of Ubuntu itself.
options=(-o Dir::Etc::sourcelist=/etc/apt/sources.list.d/ubuntu.sources -o Dir::Etc::sourceparts=/dev/null
  -o Acquire::Languages=none -o Acquire::IndexTargets::deb::CNF::DefaultEnabled=false
  -o Acquire::IndexTargets::deb::DEP-11::DefaultEnabled=false)

# Chrome and what GNOME draws with are part of the image, but reading them from disk for the first time is slow.
[ "$1" = gnome ] && cat /usr/lib/x86_64-linux-gnu/lib{LLVM,gallium}*.so* /opt/google/chrome/{chrome,*.pak,icudtl.dat,locales/ja.pak} > /dev/null 2>&1 &

unpack() {
  set -o pipefail
  mkdir -p "$RUNNER_TEMP/debs" && cd "$RUNNER_TEMP/debs" || return
  mirror=$(awk 'NR == 1 { print $1 }' /etc/apt/apt-mirrors.txt)
  # Lines of: 'URL' file size SHA256:hash. The hashes come from the signed package lists.
  apt-get install "${options[@]}" -o Acquire::ForceHash=SHA256 -y -qq --no-install-recommends --print-uris "${packages[@]}" > ../uris &&
    sed -E "s#^'([^']+)' ([^ ]+) .*#url = \"\1\"\noutput = \"\2\"#; s#mirror\+file:/etc/apt/apt-mirrors.txt/#$mirror#" ../uris > ../curlrc &&
    curl -fsS --retry 3 --parallel --parallel-max 32 -K ../curlrc &&
    sed -E "s#.* ([^ ]+) [0-9]+ SHA256:([0-9a-f]{64})\$#\2  \1#" ../uris | sha256sum --check --quiet --strict &&
    printf '%s\n' *.deb | sudo xargs -P 4 -I{} bash -o pipefail -c \
      'dpkg-deb --fsys-tarfile "{}" | tar -x -C / --keep-directory-symlink --no-overwrite-dir' || return
  if [ "$1" != gnome ]; then sudo ldconfig; return; fi
  # What the install scripts would have done.
  library=/usr/lib/x86_64-linux-gnu
  sudo ldconfig && sudo systemd-sysusers > /dev/null 2>&1 && sudo systemctl daemon-reload && sudo systemctl reload dbus &&
    printf '%s\n' "glib-compile-schemas /usr/share/glib-2.0/schemas" "$library/glib-2.0/gio-querymodules $library/gio/modules" \
      "$library/gdk-pixbuf-2.0/gdk-pixbuf-query-loaders --update-cache" "update-mime-database /usr/share/mime" \
      "update-desktop-database" "locale-gen ja_JP.UTF-8" | sudo xargs -P 4 -I{} sh -c '{} > /dev/null 2>&1 || echo "Failed: {}"'
}

sudo apt-get update -qq "${options[@]}"
if ! (unpack "$1"); then
  echo "::warning::Installing with apt instead, which is slower"
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "${packages[@]}" > "$RUNNER_TEMP/apt.log" 2>&1 ||
    { tail -20 "$RUNNER_TEMP/apt.log"; exit 1; }
fi
