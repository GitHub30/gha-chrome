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
# Connects with QUIC, or with HTTP/2 where that is blocked. That takes 4 seconds, but sometimes it hangs.
for protocol in auto auto http2; do
  setsid nohup ./cloudflared tunnel --no-autoupdate --protocol "$protocol" --url http://127.0.0.1:6080 > tunnel.log 2>&1 &
  for _ in $(seq 50); do
    url=$(grep -oE 'https://[a-z0-9-]+\.trycloudflare\.com' tunnel.log | grep -v '//api\.' | head -1)
    if [ -n "$url" ] && grep -q 'Registered tunnel connection' tunnel.log; then break 2; fi
    sleep 0.2
  done
  url=
  kill $!
done
if [ -z "$url" ]; then
  echo "The tunnel did not start"
  tail -5 viewer.log
  grep -E 'ERR|failed' tunnel.log
  exit 1
fi

# It takes some more seconds, sometimes minutes, until the address exists. Whoever opens it before
# that can't do so for another minute, as DNS servers remember what does not exist. So only ask the ones
# that know all addresses.
host=${url#https://}
reachable() {
  for server in $servers; do
    address=$(dig +short +time=1 +tries=1 "@$server" "$host" A | head -1)
    [ -n "$address" ] || return
  done
  curl -fs -o /dev/null --max-time 3 --resolve "$host:443:$address" "$url"
}
servers=$(dig +short trycloudflare.com NS)
echo "Waiting until Cloudflare has published the address"
end=$((SECONDS + 240))
until [ -z "$servers" ] || reachable; do
  if [ $SECONDS -ge $end ]; then
    echo "::warning::Cloudflare has not published the address yet. Wait a few minutes before you open it."
    break
  fi
  sleep 0.2
done
# With a password, the URL alone is not enough and the viewer asks for it.
if [ -z "$VIEWER_PASSWORD" ]; then echo "$url/$token/" > url; else echo "$url/" > url; fi
