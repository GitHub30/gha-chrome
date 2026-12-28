#!/bin/bash
# Checks again and again whether the URL can be opened. Cloudflare takes seconds, sometimes minutes, to publish
# a new address. Whoever opens it before that may have to wait another minute, as DNS servers remember what does
# not exist. So this only asks the ones that know all addresses.
# Usage, after viewer/tunnel.sh: bash viewer/check.sh
url=$(cat "$RUNNER_TEMP/url")
host=${url#https://}
host=${host%%/*}
servers=$(dig +short trycloudflare.com NS)

reachable() {
  [ -n "$servers" ] || servers=$(dig +short trycloudflare.com NS)
  address=
  for server in $servers; do
    address=$(dig +short +time=1 +tries=1 "@$server" "$host" A | head -1)
    [ -n "$address" ] || return
  done
  [ -n "$address" ] && curl -fs -o /dev/null --max-time 3 --resolve "$host:443:$address" "https://$host/"
}

next=0
until reachable; do
  if [ $SECONDS -ge 600 ]; then
    echo "::error::Cloudflare has not published the address after 10 minutes. Run the workflow again later."
    exit 1
  fi
  if [ $SECONDS -ge $next ]; then
    echo "$SECONDS s: can't be opened yet"
    next=$((SECONDS + 5))
  fi
  sleep 0.5
done
echo "$SECONDS s: can be opened now"
echo "$url"
