#!/usr/bin/env bash

CACHE="$HOME/.cache/attakai/media-art"
mkdir -p "$CACHE"

URL=$(playerctl -p spotify metadata --format '{{mpris:artUrl}}' 2>/dev/null)
[ -z "$URL" ] && URL=$(playerctl metadata --format '{{mpris:artUrl}}' 2>/dev/null)
[ -z "$URL" ] && exit 0

HASH=$(printf '%s' "$URL" | md5sum | cut -d' ' -f1)
ART="$CACHE/$HASH.img"

if [ ! -s "$ART" ]; then
    case "$URL" in
        file://*) cp "${URL#file://}" "$ART" 2>/dev/null ;;
        http*|https*)
            curl -fsSL --max-time 5 -A 'Mozilla/5.0' "$URL" -o "$ART.tmp" 2>/dev/null \
                && mv "$ART.tmp" "$ART" || rm -f "$ART.tmp"
            ;;
    esac
fi

[ -s "$ART" ] && printf '%s\n' "$ART"
