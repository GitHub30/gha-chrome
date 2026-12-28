#!/bin/bash
# Starts the viewer and a Cloudflare Quick Tunnel to it, and writes the resulting URL to $RUNNER_TEMP/url.
# Usage: DISPLAY=:99 [VIEWER_PASSWORD=...] bash viewer/tunnel.sh
token=${VIEWER_PASSWORD:-$(openssl rand -hex 16)}
FFMPEG=$RUNNER_TEMP/ffmpeg RTC_PACKAGES=$RUNNER_TEMP/rtc SOUND=$RUNNER_TEMP/sound VIEWER_TOKEN=$token \
  setsid nohup python3 "$GITHUB_WORKSPACE/viewer/server.py" > "$RUNNER_TEMP/viewer.log" 2>&1 &
cd "$RUNNER_TEMP" || exit
curl -fsSL --max-time 20 --retry 3 --retry-all-errors -o cloudflared \
  https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64
chmod +x cloudflared
# Connects with QUIC, or with HTTP/2 where that is blocked.
setsid nohup ./cloudflared tunnel --no-autoupdate --url http://127.0.0.1:6080 > tunnel.log 2>&1 &
for _ in $(seq 150); do
  url=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' tunnel.log | grep -v '//api\.' | head -1)
  if [ -n "$url" ] && grep -q 'Registered tunnel connection' tunnel.log; then
    # With a password, the URL alone is not enough and the viewer asks for it.
    if [ -z "$VIEWER_PASSWORD" ]; then echo "$url/$token/" > url; else echo "$url/" > url; fi
    exit
  fi
  sleep 0.2
done
echo "The tunnel did not start"
tail -5 viewer.log
grep -E 'ERR|failed' tunnel.log
exit 1
