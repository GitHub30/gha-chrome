#!/bin/bash
# Starts the viewer, waits for the Cloudflare Quick Tunnel to it, and writes the resulting URL to $RUNNER_TEMP/url.
# Usage: DISPLAY=:99 [VIEWER_PASSWORD=...] bash viewer/tunnel.sh
token=${VIEWER_PASSWORD:-$(openssl rand -hex 16)}
FFMPEG=$RUNNER_TEMP/ffmpeg RTC_PACKAGES=$RUNNER_TEMP/rtc SOUND=$RUNNER_TEMP/sound VIEWER_TOKEN=$token \
  setsid nohup python3 "$GITHUB_WORKSPACE/viewer/server.py" > "$RUNNER_TEMP/viewer.log" 2>&1 &
cd "$RUNNER_TEMP" || exit
# The workflow already starts cloudflared before it gets this script, as Cloudflare needs the most time.
for _ in $(seq 300); do [ -s cloudflared.pid ] && break; sleep 0.2; done
# That takes 4 seconds, but sometimes it hangs, so try again. HTTP/2 also works where QUIC is blocked.
for protocol in started auto http2; do
  if [ "$protocol" != started ]; then
    kill "$(cat cloudflared.pid)"
    setsid nohup ./cloudflared tunnel --no-autoupdate --protocol "$protocol" --url http://127.0.0.1:6080 > tunnel.log 2>&1 &
    echo $! > cloudflared.pid
  fi
  for _ in $(seq 50); do
    url=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' tunnel.log | grep -v '//api\.' | head -1)
    if [ -n "$url" ] && grep -q 'Registered tunnel connection' tunnel.log; then break 2; fi
    sleep 0.2
  done
  url=
done
if [ -z "$url" ]; then
  echo "The tunnel did not start"
  tail -5 viewer.log
  grep -E 'ERR|failed' tunnel.log
  exit 1
fi

# With a password, the URL alone is not enough and the viewer asks for it.
if [ -z "$VIEWER_PASSWORD" ]; then echo "$url/$token/" > url; else echo "$url/" > url; fi
