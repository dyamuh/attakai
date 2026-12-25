#!/usr/bin/env bash

HWMON=$(grep -l 'nct6779' /sys/class/hwmon/hwmon*/name 2>/dev/null | sed 's|/name||')
STATE_FILE="/tmp/waybar_fan_mode"
[ ! -f "$STATE_FILE" ] && echo "balanced" > "$STATE_FILE"
MODE=$(cat "$STATE_FILE")

cpu_usage() {
    read -r _ u1 n1 s1 i1 _ < <(awk '/^cpu /{print}' /proc/stat)
    sleep 0.2
    read -r _ u2 n2 s2 i2 _ < <(awk '/^cpu /{print}' /proc/stat)
    local idle=$((i2 - i1)) total=$(((u2+n2+s2+i2) - (u1+n1+s1+i1)))
    [ "$total" -le 0 ] && echo 0 || echo $(( (total - idle) * 100 / total ))
}

ram_info() {
    awk '/^MemTotal:/{t=$2} /^MemAvailable:/{a=$2} END{
        u=t-a; printf "%d %d %d", int(u*100/t+0.5), int(u/1024), int(t/1024)
    }' /proc/meminfo
}

disk_info() {
    df -P / | awk 'NR==2{gsub(/%/,"",$5); printf "%d %.1fG %.1fG", $5, $3/1048576, $2/1048576}'
}

fan_info() {
    if [ -n "$HWMON" ]; then
        local rpm=0 pwm=0
        [ -r "$HWMON/fan2_input" ] && rpm=$(cat "$HWMON/fan2_input")
        [ -r "$HWMON/pwm2" ] && pwm=$(cat "$HWMON/pwm2")
        printf '%d %d %d\n' "$rpm" "$((pwm * 100 / 255))" "$pwm"
    else
        echo "0 0 0"
    fi
}

bar() {
    local pct=$1 n=10 filled empty i f="" e=""
    [ "$pct" -gt 100 ] && pct=100
    filled=$(( (pct * n + 50) / 100 ))
    empty=$((n - filled))
    for ((i=0; i<filled; i++)); do f+="█"; done
    for ((i=0; i<empty; i++)); do e+="░"; done
    printf '%s%s' "$f" "$e"
}

set_fan() {
    local new_mode="$1"
    [ -z "$HWMON" ] && return 1
    case "$new_mode" in
        silent)
            echo "silent" > "$STATE_FILE"
            echo 1 > "$HWMON/pwm2_enable"
            echo 75 > "$HWMON/pwm2"
            ;;
        performance)
            echo "performance" > "$STATE_FILE"
            echo 1 > "$HWMON/pwm2_enable"
            echo 255 > "$HWMON/pwm2"
            ;;
        *)
            echo "balanced" > "$STATE_FILE"
            echo 5 > "$HWMON/pwm2_enable"
            ;;
    esac
    pkill -RTMIN+8 waybar 2>/dev/null
}

ROFI_ARGS=(-dmenu -i -theme ~/.config/rofi/main.rasi \
    -theme-str 'configuration {show-icons: false; font: "JetBrainsMono Nerd Font 16";} window {width: 620px; border: 2px; border-color: #504945; border-radius: 18px; background-color: #282828;} inputbar {enabled: false;} listview {lines: 8; fixed-height: true; padding: 14px 18px; spacing: 5px;} element {padding: 8px 14px; border-radius: 12px; text-color: #bdae93;} element selected {background-color: #3c3836; text-color: #8ec07c;}')

CPU=$(cpu_usage)
read -r RAM RAM_USED RAM_TOTAL <<< "$(ram_info)"
read -r DISK DISK_USED DISK_TOTAL <<< "$(disk_info)"
read -r RPM FAN_PCT PWM <<< "$(fan_info)"

CPU_BAR=$(bar "$CPU")
RAM_BAR=$(bar "$RAM")
DISK_BAR=$(bar "$DISK")
FAN_BAR=$(bar "$FAN_PCT")

case "$MODE" in
    silent)      FAN_ICON=""; FAN_LABEL="Silent" ;;
    performance) FAN_ICON=""; FAN_LABEL="Perf" ;;
    *)           FAN_ICON=""; FAN_LABEL="Auto" ;;
esac

case "${1:-}" in
    menu)
        CHOICE=$(printf "   󰋊  CPU    %3d%%  %s\n\
     RAM    %3d%%  %s   %d / %d MiB\n\
     DISK   %3d%%  %s   %s / %s\n\
     FAN    %3d%%  %s   %d RPM · %s\n\
  %s   Silent (quiet, 30%%)\n\
  %s   Balanced (Auto)\n\
  %s   Performance (100%%)\n\
       Top processes…\n" \
            "$CPU" "$CPU_BAR" \
            "$RAM" "$RAM_BAR" "$RAM_USED" "$RAM_TOTAL" \
            "$DISK" "$DISK_BAR" "$DISK_USED" "$DISK_TOTAL" \
            "$FAN_PCT" "$FAN_BAR" "$RPM" "$FAN_LABEL" \
            "$([ "$MODE" = silent ] && echo '●' || echo ' ')" \
            "$([ "$MODE" = balanced ] && echo '●' || echo ' ')" \
            "$([ "$MODE" = performance ] && echo '●' || echo ' ')" \
            | rofi "${ROFI_ARGS[@]}")
        case "$CHOICE" in
            *"Silent (quiet"*)    set_fan silent ;;
            *"Performance (100%"*) set_fan performance ;;
            *"Balanced (Auto"*)   set_fan balanced ;;
            *"Top processes"*)    "$0" procs ;;
        esac
        exit 0
        ;;
    procs)
        ps -eo pcpu,pmem,pid,comm --sort=-pcpu | head -n 10 \
            | awk 'NR==1{printf "  %-7s %-7s %-8s %s\n","CPU%","MEM%","PID","Process"; next}
                   {printf "  %-7s %-7s %-8s %s\n",$1,$2,$3,$4}' \
            | rofi "${ROFI_ARGS[@]}" -p "󰋊 Processes" >/dev/null
        exit 0
        ;;
esac

TEXT="<span foreground='#8ec07c'>󰋊</span>"
TITLE="CPU:  ${CPU}%  ${CPU_BAR}\nRAM:  ${RAM}%  ${RAM_BAR} (${RAM_USED} / ${RAM_TOTAL} MiB)\nDisk: ${DISK}%  ${DISK_BAR} (${DISK_USED} / ${DISK_TOTAL})\nFan:  ${FAN_PCT}%  ${FAN_BAR} (${RPM} RPM, ${FAN_LABEL})\n\nClick for task manager and fan settings"

printf '{"text": "%s", "tooltip": "%s", "class": "%s"}\n' "$TEXT" "$TITLE" "$MODE"
