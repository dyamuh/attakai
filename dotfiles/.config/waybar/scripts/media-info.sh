#!/usr/bin/env bash

STATUS=$(playerctl -p spotify status 2>/dev/null)
[ "$STATUS" != "Playing" ] && [ "$STATUS" != "Paused" ] && exit 0

TITLE=$(playerctl -p spotify metadata --format '{{title}}' 2>/dev/null)
ARTIST=$(playerctl -p spotify metadata --format '{{artist}}' 2>/dev/null)

[ -z "$TITLE" ] && exit 0
[ -z "$ARTIST" ] && ARTIST="Unknown artist"

TITLE=${TITLE//&/&amp;}
TITLE=${TITLE//</&lt;}
TITLE=${TITLE//>/&gt;}
ARTIST=${ARTIST//&/&amp;}
ARTIST=${ARTIST//</&lt;}
ARTIST=${ARTIST//>/&gt;}

[ ${#TITLE} -gt 34 ] && TITLE="${TITLE:0:33}…"
[ ${#ARTIST} -gt 42 ] && ARTIST="${ARTIST:0:41}…"

printf '{"text": "<b>%s</b>\\n<span size=\x27small\x27 color=\x27#bdae93\x27>%s</span>", "tooltip": "%s — %s"}\n' \
    "$TITLE" "$ARTIST" "$TITLE" "$ARTIST"
