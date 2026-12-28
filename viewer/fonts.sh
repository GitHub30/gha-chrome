#!/bin/bash
# Downloads fonts for CJK (including Simplified Chinese and Korean) and emoji.
mkdir -p ~/.fonts
for path in notofonts/noto-cjk/main/Sans/OTC/NotoSansCJK-Regular.ttc \
  notofonts/noto-cjk/main/Sans/OTC/NotoSansCJK-Bold.ttc \
  google/fonts/main/ofl/notocoloremoji/NotoColorEmoji-Regular.ttf; do
  # Normally takes a second, but the server sometimes stalls or answers 503.
  curl -fsS --max-time 5 --retry 5 --retry-delay 1 --retry-all-errors \
    -o ~/.fonts/"${path##*/}" "https://raw.githubusercontent.com/$path" || echo "::warning::Font download failed: $path" &
done
wait
