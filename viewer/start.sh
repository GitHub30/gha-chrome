#!/bin/bash
# Starts the viewer and the tunnel, and downloads what they need, all in the background.
# Usage: DISPLAY=:99 [VIEWER_PASSWORD=...] bash viewer/start.sh
token=${VIEWER_PASSWORD:-$(openssl rand -hex 16)}
# With a password, the URL alone is not enough and the viewer asks for it.
if [ -z "$VIEWER_PASSWORD" ]; then echo "$token/" > "$RUNNER_TEMP/path"; else : > "$RUNNER_TEMP/path"; fi
FFMPEG=$RUNNER_TEMP/ffmpeg RTC_PACKAGES=$RUNNER_TEMP/rtc VIEWER_TOKEN=$token setsid nohup python3 "$GITHUB_WORKSPACE/viewer/server.py" > "$RUNNER_TEMP/viewer.log" 2>&1 &
cat > "$RUNNER_TEMP/tunnel.sh" <<'EOF'
curl -fsSL --max-time 20 --retry 3 --retry-all-errors -o cloudflared https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64
chmod +x cloudflared
exec ./cloudflared tunnel --no-autoupdate --protocol http2 --url http://127.0.0.1:6080
EOF
cd "$RUNNER_TEMP"
setsid nohup bash tunnel.sh > tunnel.log 2>&1 &
# CJK (including Simplified Chinese and Korean) and emoji.
cat > font.sh <<'EOF'
mkdir -p ~/.fonts
for path in notofonts/noto-cjk/main/Sans/OTC/NotoSansCJK-Regular.ttc \
  notofonts/noto-cjk/main/Sans/OTC/NotoSansCJK-Bold.ttc \
  google/fonts/main/ofl/notocoloremoji/NotoColorEmoji-Regular.ttf; do
  # Normally takes a second, but the server sometimes stalls or answers 503.
  curl -fsS --max-time 5 --retry 5 --retry-delay 1 --retry-all-errors \
    -o ~/.fonts/"${path##*/}" "https://raw.githubusercontent.com/$path" || echo "Failed: $path" &
done
wait
EOF
setsid nohup bash font.sh > font.log 2>&1 &
echo $! > font.pid
# A static ffmpeg with libaom, much faster to get than the apt package.
echo "imageio-ffmpeg==0.8.2 --hash=sha256:4749aa8d7c46c0c194373e97d0dba0b8cee66cd1c4fcea84a91ac37d46f79dc1" > ffmpeg.txt
cat > ffmpeg.sh <<'EOF'
set -e
python3 -m pip download --quiet --disable-pip-version-check --no-deps --only-binary :all: --require-hashes -r ffmpeg.txt -d wheel
unzip -p wheel/*.whl 'imageio_ffmpeg/binaries/ffmpeg-*' > ffmpeg.part
chmod +x ffmpeg.part
mv ffmpeg.part ffmpeg
EOF
setsid nohup bash ffmpeg.sh > ffmpeg.log 2>&1 &
# For the direct WebRTC connection. Nothing waits for it, the viewer starts on the tunnel.
cat > rtc.sh <<'EOF'
set -e
python3 -m pip install --quiet --disable-pip-version-check --no-deps --only-binary :all: --require-hashes \
  -r "$GITHUB_WORKSPACE/viewer/requirements.txt" --target rtc.part
PYTHONPATH=rtc.part python3 -c "import aiortc"
mv rtc.part rtc
EOF
setsid nohup bash rtc.sh > rtc.log 2>&1 &
