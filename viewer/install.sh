#!/bin/bash
# Installs the parts of ubuntu-desktop-minimal that matter for the viewer, or only what is needed for sound.
# Usage: bash viewer/install.sh gnome|sound
# Unpacks the packages in parallel without their install scripts, which takes a fifth of the time that
# apt needs. apt does not know about them afterwards, which is fine for a runner that is thrown away.
. "$GITHUB_WORKSPACE/viewer/language.sh"
packages=(pipewire pipewire-pulse wireplumber libpulse0)
if [ "$1" = gnome ]; then
  packages+=(
    gnome-shell ubuntu-session ubuntu-settings ubuntu-wallpapers fonts-ubuntu
    gnome-shell-extension-ubuntu-dock gnome-shell-extension-appindicator gir1.2-dbusmenu-glib-0.4
    yaru-theme-gnome-shell yaru-theme-gtk yaru-theme-icon adwaita-icon-theme librsvg2-common
    gnome-settings-daemon libgl1-mesa-dri at-spi2-core xdg-user-dirs
    nautilus ptyxis gnome-text-editor gnome-calculator resources gnome-control-center network-manager
    libeatmydata1 python3-gi gstreamer1.0-pipewire gstreamer1.0-tools gstreamer1.0-plugins-base
  )
fi
# Don't write to the disk for now, as that slows down reading from it. The runner is thrown away anyway.
sudo sysctl -q vm.dirty_background_ratio=60 vm.dirty_ratio=80 vm.dirty_expire_centisecs=100000 vm.dirty_writeback_centisecs=0

if [ "$1" = gnome ]; then
  # GNOME's settings show an error without NetworkManager. It must leave the runner's connection alone.
  sudo mkdir -p /etc/NetworkManager/conf.d
  printf '%s\n' '[main]' dns=none rc-manager=unmanaged '[keyfile]' 'unmanaged-devices=*' |
    sudo tee /etc/NetworkManager/conf.d/viewer.conf > /dev/null
  # What GNOME draws with is part of the image, but reading it from the disk for the first time is slow.
  for file in /usr/lib/x86_64-linux-gnu/libgallium-*.so; do
    cat "$file" $(ldd "$file" | awk '/libLLVM/ { print $3 }') > /dev/null
  done &
  # The image can make every locale, but only has the English one.
  sudo locale-gen "$locale.UTF-8" > /dev/null &
  locale_gen=$!
fi

# Downloads what ../parts lists and ../done does not, and writes the name of each file that is complete.
# Usage: download <bytes per second that are too slow> <seconds>. With --retry, curl sometimes hangs.
download() {
  awk -v speed="$1" 'FILENAME == "../done" { done[$0]; next }
    !($2 in done) {
      if (n++) print "next"
      print "url = \"" $1 "\"\noutput = \"" $2 "\"\nfail\nsilent\nshow-error\nconnect-timeout = 3\nspeed-time = 3\nspeed-limit = " speed
      print "write-out = \"%{exitcode} %{filename_effective}\\n\""
      if ($3) print "range = " $3
    }' ../done ../parts > ../curlrc
  timeout "$2" stdbuf -oL curl --parallel --parallel-immediate --parallel-max 64 -K ../curlrc | sed -un 's/^0 //p' | tee -a ../done
}

# Reads the names of complete files, and writes them once their parts are put together.
join_parts() {
  declare -A count
  while read -r name; do
    file=${name%.part[0-9][0-9]}
    if [ "$file" != "$name" ]; then
      count[$file]=$((${count[$file]:-0} + 1))
      [ "${count[$file]}" = "$(grep -cF " $file.part" ../parts)" ] || continue
      cat "$file".part[0-9][0-9] > "$file"
    fi
    echo "$file"
  done
}

# Adds the translations, if there are any for the language.
add_language_pack() {
  local pack
  [ "$1" = gnome ] && [ -n "$language_pack" ] || return 0
  for pack in "language-pack-$language_pack" "language-pack-gnome-$language_pack"; do
    if apt-cache "${options[@]}" show "$pack" > /dev/null 2>&1; then packages+=("$pack"); fi
  done
}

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
  add_language_pack "$1"
  # Lines of: 'URL' file size SHA256:hash. The hashes come from the signed package lists.
  apt-get install "${options[@]}" -o Acquire::ForceHash=SHA256 -y -qq --no-install-recommends --print-uris "${packages[@]}" > ../uris &&
    sed -E "s#.* ([^ ]+) [0-9]+ SHA256:([0-9a-f]{64})\$#\2  \1#" ../uris > ../sums || return
  # Often a single connection is slow and everything would wait for it. So download at most 4 MB with each,
  # and start slow ones again. If that does not help, be patient. The largest files come first.
  # Lines of: URL file [first-last byte]
  sort -k 3,3nr ../uris | awk -v max=4000000 '{ gsub("\047", "", $1) }
    $3 <= max { print $1, $2 }
    $3 > max { for (i = 0; i * max < $3; i++) printf "%s %s.part%02d %d-%d\n", $1, $2, i, i * max, (i + 1) * max - 1 }' > ../parts
  : > ../done
  # Unpacks each package as soon as it is there, and only if its hash is right.
  { download 1500000 15 || download 1500000 15 || download 1000 120; } | join_parts | sudo xargs -P 4 -I{} bash -o pipefail -c \
    'grep -F "  {}" ../sums | sha256sum --check --quiet --strict &&
      dpkg-deb --fsys-tarfile "{}" | tar -x -C / --keep-directory-symlink --no-overwrite-dir' || return
  # What the install scripts would have done.
  library=/usr/lib/x86_64-linux-gnu
  if [ "$1" = gnome ]; then
    # Runs without waiting for the disk.
    fast=(sudo env "LD_PRELOAD=$library/libeatmydata.so")
    ("${fast[@]}" systemd-sysusers > /dev/null 2>&1 && sudo systemctl daemon-reload && sudo systemctl reload dbus) &
    users=$!
  fi
  # ldconfig would wait until everything is written to the disk, unless its file is somewhere else.
  sudo ldconfig -C /dev/shm/ld.so.cache && sudo cp /dev/shm/ld.so.cache /etc/ld.so.cache || return
  [ "$1" = gnome ] || return 0
  printf '%s\n' "glib-compile-schemas /usr/share/glib-2.0/schemas" "$library/glib-2.0/gio-querymodules $library/gio/modules" \
    "$library/gdk-pixbuf-2.0/gdk-pixbuf-query-loaders --update-cache" "update-desktop-database" |
    "${fast[@]}" xargs -P 4 -I{} sh -c '{} > /dev/null 2>&1 || echo "Failed: {}"'
  # GNOME starts with the file types of the image. Programs notice when there are more.
  "${fast[@]}" update-mime-database /usr/share/mime > /dev/null 2>&1 &
  wait $users
}

if ! (unpack "$1"); then
  echo "::warning::Installing with apt instead, which is slower"
  sudo apt-get update -qq
  options=()
  add_language_pack "$1"
  sudo DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends "${packages[@]}" > "$RUNNER_TEMP/apt.log" 2>&1 ||
    { tail -20 "$RUNNER_TEMP/apt.log"; exit 1; }
fi
[ "$1" != gnome ] || wait $locale_gen
