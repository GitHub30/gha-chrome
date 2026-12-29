#!/bin/bash
# Turns $VIEWER_LANGUAGE, the language of the visitor's browser such as "ja" or "pt-BR", into what programs need:
# $locale (pt_BR), $languages (pt_BR:pt), $language (pt) and $language_pack (pt). Everything unknown is English.
# Usage: . viewer/language.sh
locale=en_US
supported=$(sed -nE 's/^([a-z]{2,3}_[A-Z]{2})(\.UTF-8)? UTF-8.*/\1/p' /usr/share/i18n/SUPPORTED)
if [[ $VIEWER_LANGUAGE =~ ^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$ ]]; then
  IFS=- read -ra tags <<< "$VIEWER_LANGUAGE"
  language=${tags[0],,}
  region=
  for tag in "${tags[@]:1}"; do
    case ${tag,,} in
      hant) region=${region:-TW} ;;
      hans) region=CN ;;
      419) region=MX ;;  # Latin America
      ??) [ "$region${tag^^}" = CNTW ] || region=${tag^^} ;;
    esac
  done
  case $language in
    no) language=nb ;;
    iw) language=he ;;
    in) language=id ;;
  esac
  case $language in
    ar) usual=ar_EG ;;
    *) usual=$(python3 -c 'import locale, sys; print(locale.normalize(sys.argv[1])[:5])' "$language") ;;
  esac
  for name in "${language}_$region" "$usual" "$(grep -m1 "^${language}_" <<< "$supported")"; do
    if [[ $name == "$language"_* ]] && grep -qx "$name" <<< "$supported"; then locale=$name && break; fi
  done
fi
language=${locale%_*}
languages=$locale:$language
language_pack=$language
case $locale in
  en_US) languages=en_US:en language_pack= ;;  # Programs are in English without any.
  zh_CN | zh_SG) languages=$locale:zh_CN language_pack=zh-hans ;;
  zh_*) languages=$locale:zh_TW language_pack=zh-hant ;;
esac
