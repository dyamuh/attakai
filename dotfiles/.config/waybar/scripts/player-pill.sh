#!/usr/bin/env bash

set -u
mode="${1:-title}"

lock="${XDG_RUNTIME_DIR:-/tmp}/waybar-player-overlay-prefetch.lock"
flock -n "$lock" true 2>/dev/null && (nohup "$HOME/.config/waybar/scripts/player-overlay.py" --prefetch >/dev/null 2>&1 &)

hidden_art() {
    printf '%s\n' /nonexistent
}

blank_art() {
    local image="${XDG_CACHE_HOME:-$HOME/.cache}/waybar/player-art-blank.svg" color
    mkdir -p "${image%/*}"
    color="$(grep -E '@define-color[[:space:]]+bg1[[:space:]]' "${XDG_CONFIG_HOME:-$HOME/.config}/waybar/colors.css" 2>/dev/null | grep -oE '#[[:xdigit:]]{6}' | tail -1)"
    printf '<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128"><rect width="128" height="128" rx="28" fill="%s"/></svg>' "${color:-#3c3836}" > "$image"
    printf '%s\n' "$image"
}

case "$mode" in
    prev-icon)
        playerctl -p spotify status >/dev/null 2>&1 && printf '\n'
        ;;
    next-icon)
        playerctl -p spotify status >/dev/null 2>&1 && printf '\n'
        ;;
    title)
        playerctl -p spotify status >/dev/null 2>&1 || exit 0
        title="$(playerctl -p spotify metadata --format '{{ title }}' 2>/dev/null || true)"
        [[ -n "$title" ]] && printf '%s\n' "$title"
        ;;
    state)
        playerctl -p spotify status >/dev/null 2>&1 || exit 0
        if [[ "$(playerctl -p spotify status 2>/dev/null || true)" == Playing ]]; then
            printf '\n'
        else
            printf '\n'
        fi
        ;;
    watch-state)
        while true; do
            if [[ "$(playerctl -p spotify status 2>/dev/null || true)" == Playing ]]; then
                printf '\n'
            else
                printf '\n'
            fi
            playerctl -p spotify --follow status 2>/dev/null | while IFS= read -r status; do
                if [[ "$status" == Playing ]]; then
                    printf '\n'
                else
                    printf '\n'
                fi
            done
            sleep 0.2
        done
        ;;
    art)
        playerctl -p spotify status >/dev/null 2>&1 || { hidden_art; exit 0; }
        art="$(playerctl -p spotify metadata mpris:artUrl 2>/dev/null || true)"
        if [[ "$art" == file://* ]]; then
            source="${art#file://}"
        elif [[ "$art" == /* ]]; then
            source="$art"
        elif [[ "$art" == http://* || "$art" == https://* ]]; then
            cache="${XDG_CACHE_HOME:-$HOME/.cache}/waybar"
            mkdir -p "$cache"
            key="$(printf '%s' "$art" | sha256sum | cut -d' ' -f1)"
            source="$cache/player-art-$key"
            if [[ ! -s "$source" ]]; then
                curl -fsSL --max-time 5 "$art" -o "$source" 2>/dev/null || { rm -f "$source"; blank_art; exit 0; }
            fi
        else
            blank_art
            exit 0
        fi

        [[ -s "$source" ]] || { blank_art; exit 0; }
        cache="${XDG_CACHE_HOME:-$HOME/.cache}/waybar"
        mkdir -p "$cache"
        stamp="$(stat -c '%Y-%s' "$source" 2>/dev/null || printf '0-0')"
        key="$(printf 'rounded-v1:%s:%s' "$source" "$stamp" | sha256sum | cut -d' ' -f1)"
        image="$cache/player-art-rounded-$key.svg"
        if [[ ! -s "$image" ]]; then
            mime="$(file -b --mime-type "$source" 2>/dev/null || printf 'image/jpeg')"
            encoded="$(base64 -w0 "$source" 2>/dev/null)" || { blank_art; exit 0; }
            cat > "$image" <<EOF
<svg xmlns="http://www.w3.org/2000/svg" width="128" height="128" viewBox="0 0 128 128">
  <defs><clipPath id="cover"><rect width="128" height="128" rx="28"/></clipPath></defs>
  <image href="data:$mime;base64,$encoded" width="128" height="128" preserveAspectRatio="xMidYMid slice" clip-path="url(#cover)"/>
</svg>
EOF
        fi
        printf '%s\n' "$image"
        ;;
esac
