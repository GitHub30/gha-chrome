#!/bin/bash
# Installs the packages for the direct WebRTC connection. The viewer works through the tunnel until then.
set -e
cd "$RUNNER_TEMP"
python3 -m pip install --quiet --disable-pip-version-check --no-deps --only-binary :all: --require-hashes \
  -r "$GITHUB_WORKSPACE/viewer/requirements.txt" --target rtc.part
PYTHONPATH=rtc.part python3 -c "import aiortc"
mv rtc.part rtc
