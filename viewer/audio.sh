#!/bin/bash
# Starts PipeWire with a speaker and a microphone that are pipes to viewer/server.py.
# The microphone has the higher priority, as what the speaker plays could also be the default input.
# Usage, after installing pipewire, pipewire-pulse and wireplumber: bash viewer/audio.sh
SOUND=${SOUND:-$RUNNER_TEMP/sound}
mkdir -p ~/.config/pipewire/pipewire.conf.d "$SOUND"
cat > ~/.config/pipewire/pipewire.conf.d/viewer.conf <<EOF
context.properties = {
  default.clock.quantum = 480
  default.clock.min-quantum = 480
}
context.modules = [
  { name = libpipewire-module-pipe-tunnel
    args = {
      tunnel.mode = sink
      pipe.filename = "$SOUND/speaker"
      stream.props = { node.name = viewer-speaker, node.description = "Browser speaker", priority.session = 1000 }
    } }
  { name = libpipewire-module-pipe-tunnel
    args = {
      tunnel.mode = source
      pipe.filename = "$SOUND/microphone"
      audio.rate = 24000
      audio.channels = 1
      audio.position = [ MONO ]
      stream.props = { node.name = viewer-microphone, node.description = "Browser microphone", priority.session = 2000 }
    } }
]
EOF
systemctl --user daemon-reload
systemctl --user start pipewire wireplumber pipewire-pulse
