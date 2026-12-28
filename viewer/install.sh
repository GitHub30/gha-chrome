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
    nautilus ptyxis gnome-text-editor gnome-calculator resources gnome-control-center
    libeatmydata1 python3-gi gstreamer1.0-pipewire gstreamer1.0-tools gstreamer1.0-plugins-base
  )
fi
# Chrome and what GNOME draws with are part of the image, but reading them from disk for the first time is slow.
[ "$1" = gnome ] && cat /usr/lib/x86_64-linux-gnu/lib{LLVM,gallium}*.so* /opt/google/chrome/{chrome,*.pak,icudtl.dat,locales/ja.pak} > /dev/null 2>&1 &

# The image can make the Japanese locale, but does not have it.
[ "$1" = gnome ] && sudo locale-gen ja_JP.UTF-8 > /dev/null &

unpack() {
  set -o pipefail
  mkdir -p "$RUNNER_TEMP/debs" "$RUNNER_TEMP/lists/partial" && cd "$RUNNER_TEMP/debs" || return
  # Everything is in "main", so leave out the other package lists. They are ten times as big.
  mirror=$(awk 'NR == 1 { print $1 }' /etc/apt/apt-mirrors.txt)
  release=$(lsb_release -cs)
  cat > ../main.sources <<EOF
Types: deb
URIs: $mirror
Suites: $release $release-updates $release-security
Components: main
Signed-By: /usr/share/keyrings/ubuntu-archive-keyring.gpg
EOF
  options=(-o "Dir::Etc::sourcelist=$RUNNER_TEMP/main.sources" -o Dir::Etc::sourceparts=/dev/null
    -o "Dir::State::lists=$RUNNER_TEMP/lists" -o Dir::Cache::pkgcache= -o Dir::Cache::srcpkgcache= -o Acquire::Languages=none
    -o Acquire::IndexTargets::deb::CNF::DefaultEnabled=false -o Acquire::IndexTargets::deb::DEP-11::DefaultEnabled=false)
  sudo apt-get update -qq "${options[@]}" || return
  # Lines of: 'URL' file size SHA256:hash. The hashes come from the signed package lists.
  apt-get install "${options[@]}" -o Acquire::ForceHash=SHA256 -y -qq --no-install-recommends --print-uris "${packages[@]}" > ../uris &&
    sed -E "s#^'([^']+)' ([^ ]+) .*#url = \"\1\"\noutput = \"\2\"#" ../uris > ../curlrc &&
    curl -fsS --connect-timeout 3 --speed-time 3 --speed-limit 1000 --retry 5 --retry-delay 1 \
      --parallel --parallel-immediate --parallel-max 64 -K ../curlrc && # Tries again if a download hangs.
    sed -E "s#.* ([^ ]+) [0-9]+ SHA256:([0-9a-f]{64})\$#\2  \1#" ../uris > ../sums &&
    sha256sum --check --quiet --strict ../sums || return
  awk '{ print $2 }' ../sums | sudo xargs -P 4 -I{} bash -o pipefail -c \
    'dpkg-deb --fsys-tarfile "{}" | tar -x -C / --keep-directory-symlink --no-overwrite-dir' || return
  # What the install scripts would have done. ldconfig would wait until everything is written to
  # the disk, unless its file is somewhere else.
  sudo ldconfig -C /dev/shm/ld.so.cache && sudo cp /dev/shm/ld.so.cache /etc/ld.so.cache || return
  [ "$1" = gnome ] || return 0
  library=/usr/lib/x86_64-linux-gnu
  # The rest runs without waiting for the disk, too.
  fast=(sudo env "LD_PRELOAD=$library/libeatmydata.so")
  "${fast[@]}" systemd-sysusers > /dev/null 2>&1 && sudo systemctl daemon-reload && sudo systemctl reload dbus &&
    printf '%s\n' "glib-compile-schemas /usr/share/glib-2.0/schemas" "$library/glib-2.0/gio-querymodules $library/gio/modules" \
      "$library/gdk-pixbuf-2.0/gdk-pixbuf-query-loaders --update-cache" "update-mime-database /usr/share/mime" \
      "update-desktop-database" | "${fast[@]}" xargs -P 4 -I{} sh -c '{} > /dev/null 2>&1 || echo "Failed: {}"'
}

if ! (unpack "$1"); then
  echo "::warning::Installing with apt instead, which is slower"
  sudo apt-get update -qq
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "${packages[@]}" > "$RUNNER_TEMP/apt.log" 2>&1 ||
    { tail -20 "$RUNNER_TEMP/apt.log"; exit 1; }
fi
wait
