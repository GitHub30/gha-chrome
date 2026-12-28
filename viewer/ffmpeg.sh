#!/bin/bash
# Downloads a static ffmpeg with libaom, much faster to get than the apt package.
set -e
cd "$RUNNER_TEMP"
echo "imageio-ffmpeg==0.8.2 --hash=sha256:4749aa8d7c46c0c194373e97d0dba0b8cee66cd1c4fcea84a91ac37d46f79dc1" > ffmpeg.txt
python3 -m pip download --quiet --disable-pip-version-check --no-deps --only-binary :all: --require-hashes -r ffmpeg.txt -d wheel
unzip -p wheel/*.whl 'imageio_ffmpeg/binaries/ffmpeg-*' > ffmpeg.part
chmod +x ffmpeg.part
mv ffmpeg.part ffmpeg
