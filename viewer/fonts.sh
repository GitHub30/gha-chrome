#!/bin/bash
# Downloads fonts for CJK (including Simplified Chinese and Korean), emoji and the script of the visitor's language.
. "$GITHUB_WORKSPACE/viewer/language.sh"
case $language in
  ar | fa | ur) script=Arabic ;;
  he) script=Hebrew ;;
  hi | mr | ne) script=Devanagari ;;
  bn) script=Bengali ;;
  ta) script=Tamil ;;
  th) script=Thai ;;
  *) script= ;;
esac
mkdir -p ~/.fonts
for path in ${script:+"google/fonts/main/ofl/notosans${script,,}/NotoSans$script%5Bwdth,wght%5D.ttf"} \
  notofonts/noto-cjk/main/Sans/OTC/NotoSansCJK-Regular.ttc \
  notofonts/noto-cjk/main/Sans/OTC/NotoSansCJK-Bold.ttc \
  google/fonts/main/ofl/notocoloremoji/NotoColorEmoji-Regular.ttf; do
  # Normally takes a second, but the server sometimes stalls or answers 503.
  curl -fsS --max-time 5 --retry 5 --retry-delay 1 --retry-all-errors \
    -o ~/.fonts/"$(basename "${path/\%5B*%5D/}")" "https://raw.githubusercontent.com/$path" || echo "::warning::Font download failed: $path" &
done
wait
