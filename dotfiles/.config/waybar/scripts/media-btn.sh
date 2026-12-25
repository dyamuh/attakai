#!/usr/bin/env bash

ACTION="${1:-toggle}"
STATUS=$(playerctl -p spotify status 2>/dev/null)
[ "$STATUS" != "Playing" ] && [ "$STATUS" != "Paused" ] && exit 0

case "$ACTION" in
    prev)   echo "⏮" ;;
    next)   echo "⏭" ;;
    toggle) [ "$STATUS" = "Playing" ] && echo "⏸" || echo "▶" ;;
esac
