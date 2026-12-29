#!/bin/bash
# Starts the viewer, waits for the Cloudflare Quick Tunnel to it, and writes the resulting URL to $RUNNER_TEMP/url.
# Usage: DISPLAY=:99 [VIEWER_PASSWORD=...] bash viewer/tunnel.sh
token=${VIEWER_PASSWORD:-$(openssl rand -hex 16)}
FFMPEG=$RUNNER_TEMP/ffmpeg RTC_PACKAGES=$RUNNER_TEMP/rtc SOUND=$RUNNER_TEMP/sound VIEWER_TOKEN=$token \
  setsid nohup python3 "$GITHUB_WORKSPACE/viewer/server.py" > "$RUNNER_TEMP/viewer.log" 2>&1 &
cd "$RUNNER_TEMP" || exit
# The workflow already starts cloudflared before it gets this script, as Cloudflare needs the most time.
for _ in $(seq 300); do [ -s cloudflared.pid ] && break; sleep 0.2; done
# That takes 4 seconds, but sometimes longer or it hangs. So start another one after 10 and 20 seconds, and use
# whichever is connected first. HTTP/2 also works where QUIC is blocked. Each one has its own log, as they would
# overwrite each other's lines.
logs=(tunnel.log)
pids=("$(cat cloudflared.pid)")
start() {
  local log=tunnel-$1.log
  setsid nohup ./cloudflared tunnel --no-autoupdate --protocol "$1" --url http://127.0.0.1:6080 > "$log" 2>&1 &
  logs+=("$log")
  pids+=($!)
}
url=
SECONDS=0
while [ -z "$url" ] && [ $SECONDS -lt 60 ]; do
  sleep 0.2
  if [ ${#logs[@]} = 1 ] && [ $SECONDS -ge 10 ]; then start auto; fi
  if [ ${#logs[@]} = 2 ] && [ $SECONDS -ge 20 ]; then start http2; fi
  for i in "${!logs[@]}"; do
    grep -qs 'Registered tunnel connection' "${logs[i]}" || continue
    url=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' "${logs[i]}" | grep -v '//api\.' | head -1)
    [ -n "$url" ] && break
  done
done
if [ -z "$url" ]; then
  echo "The tunnel did not start"
  tail -n 8 viewer.log "${logs[@]}"
  exit 1
fi
for j in "${!pids[@]}"; do [ "$j" = "$i" ] || kill "${pids[j]}"; done

# With a password, the URL alone is not enough and the viewer asks for it.
if [ -z "$VIEWER_PASSWORD" ]; then echo "$url/$token/" > url; else echo "$url/" > url; fi
