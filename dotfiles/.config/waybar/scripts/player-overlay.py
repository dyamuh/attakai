#!/usr/bin/python3
"""Fullscreen Spotify player and synchronized lyrics overlay for Waybar."""

import fcntl
import hashlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
import urllib.request
from pathlib import Path

os.environ["GDK_BACKEND"] = "wayland"

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("GtkLayerShell", "0.1")
gi.require_version("Gdk", "3.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, GtkLayerShell, Pango, PangoCairo


HOME = Path.home()
CACHE = Path(os.environ.get("XDG_CACHE_HOME", HOME / ".cache")) / "waybar"
RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp"))
LOCK_PATH = RUNTIME / "waybar-player-overlay.lock"
PREFETCH_LOCK = RUNTIME / "waybar-player-overlay-prefetch.lock"
CSS_PATH = Path(__file__).with_name("player-overlay.css")
LYRICS_CACHE = CACHE / "lyrics"
LEGACY_LYRICS_CACHE = LYRICS_CACHE / "current-liriqo.json"


def command(*args, timeout=1.0):
    try:
        result = subprocess.run(args, text=True, capture_output=True, timeout=timeout, check=False)
        if result.returncode == 0:
            return result.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        pass
    return ""


def metadata():
    raw = command(
        "playerctl", "-p", "spotify", "metadata", "--format",
        "{{title}}\n{{artist}}\n{{album}}\n{{mpris:length}}\n{{mpris:artUrl}}",
    )
    rows = raw.splitlines()
    rows += [""] * (5 - len(rows))
    try:
        duration = max(0.0, float(rows[3]) / 1_000_000)
    except (ValueError, TypeError):
        duration = 0.0
    return {
        "title": rows[0],
        "artist": rows[1],
        "album": rows[2],
        "duration": duration,
        "art": rows[4],
        "key": "\x1f".join(rows[:4]),
    }


def track_art_path(art):
    if not art:
        return ""
    parsed = urllib.parse.urlparse(art)
    if parsed.scheme == "file":
        return urllib.parse.unquote(parsed.path)
    if not parsed.scheme and os.path.isabs(art):
        return art
    if parsed.scheme not in ("http", "https"):
        return ""
    CACHE.mkdir(parents=True, exist_ok=True)
    suffix = Path(parsed.path).suffix or ".jpg"
    name = hashlib.sha256(art.encode()).hexdigest()
    target = CACHE / f"overlay-cover-{name}{suffix}"
    for attempt in range(2):
        try:
            if not target.is_file() or target.stat().st_size == 0:
                request = urllib.request.Request(art, headers={"User-Agent": "WaybarPlayerOverlay/1.0"})
                with urllib.request.urlopen(request, timeout=5) as response:
                    target.write_bytes(response.read())
            GdkPixbuf.Pixbuf.new_from_file_at_scale(str(target), 64, 64, True)
            return str(target)
        except Exception:
            try:
                target.unlink(missing_ok=True)
            except OSError:
                pass
            if attempt == 1:
                return ""
    return ""


def fetch_liriqo_lyrics(track):
    params = {
        "artist": track["artist"],
        "title": track["title"],
        "duration": str(round(track["duration"])) if track["duration"] > 0 else "",
    }
    params = {key: value for key, value in params.items() if value}
    request = urllib.request.Request(
        "https://api.liriqo-alfarrizi.my.id/v1/lyrics?" + urllib.parse.urlencode(params),
        headers={
            "User-Agent": "WaybarFullscreenPlayer/1.0",
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(request, timeout=6) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, (dict, list)):
        return ""
    return json.dumps(payload, ensure_ascii=False)


def fetch_lrcmux_lyrics(track):
    params = {"artist": track["artist"], "title": track["title"]}
    request = urllib.request.Request(
        "https://api.lrcmux.dev/compat/kpoe/v2/lyrics/get?" + urllib.parse.urlencode(params),
        headers={
            "User-Agent": "WaybarFullscreenPlayer/1.0",
            "Accept": "application/json",
            "Referer": "https://lrcmux.dev/",
        },
    )
    with urllib.request.urlopen(request, timeout=6) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, (dict, list)):
        return ""
    return json.dumps(payload, ensure_ascii=False)


def fetch_lrclib_lyrics(track):
    params = {"track_name": track["title"], "artist_name": track["artist"]}
    if track["album"]:
        params["album_name"] = track["album"]
    if track["duration"] > 0:
        params["duration"] = str(round(track["duration"]))
    request = urllib.request.Request(
        "https://lrclib.net/api/get?" + urllib.parse.urlencode(params),
        headers={"User-Agent": "WaybarFullscreenPlayer/1.0 (local desktop player)"},
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if not isinstance(payload, dict):
        return ""
    return payload.get("syncedLyrics") or payload.get("plainLyrics") or ""


def fetch_provider(provider, track, attempts=2):
    for attempt in range(attempts):
        try:
            result = provider(track)
            if result and parse_lyrics(result):
                return result
        except Exception:
            pass
        if attempt + 1 < attempts:
            time.sleep(0.4 * (attempt + 1))
    return ""


def fetch_lyrics(track):
    for provider in (fetch_liriqo_lyrics, fetch_lrcmux_lyrics, fetch_lrclib_lyrics):
        try:
            result = fetch_provider(provider, track)
            if result and parse_lyrics(result):
                return result
        except Exception:
            continue
    return ""


class TimedLine(str):
    """A lyric line that also carries [(start_seconds, word), ...]."""
    words = ()


def parse_json_lyrics(raw):
    """Parse timed or plain lyrics from the Liriqo response."""
    try:
        data = raw if isinstance(raw, dict) else json.loads(raw)
        if not isinstance(data, dict):
            return []
        if data.get("error") or data.get("status") == "error":
            return []
        primary = data.get("primary")
        if isinstance(primary, dict):
            items = primary.get("timed")
            if isinstance(items, list):
                lines = []
                for item in items:
                    if not isinstance(item, dict) or not isinstance(item.get("text"), str):
                        continue
                    try:
                        at = float(item["start"]) / 1000
                    except (KeyError, TypeError, ValueError):
                        at = None
                    words = []
                    for word in item.get("words") or []:
                        if not isinstance(word, dict) or not isinstance(word.get("text"), str):
                            continue
                        try:
                            words.append((float(word["start"]) / 1000, word["text"]))
                        except (KeyError, TypeError, ValueError):
                            words = []
                            break
                    if words:
                        spaced, cursor = [], 0
                        for word_at, word_text in words:
                            match_at = item["text"].find(word_text, cursor)
                            if match_at < 0:
                                spaced = []
                                break
                            spaced.append((word_at, item["text"][cursor:match_at] + word_text))
                            cursor = match_at + len(word_text)
                        if spaced:
                            if cursor < len(item["text"]):
                                last_at, last_text = spaced[-1]
                                spaced[-1] = (last_at, last_text + item["text"][cursor:])
                            words = spaced
                        else:
                            words = []
                    line = TimedLine(item["text"].strip())
                    line.words = words
                    if line:
                        lines.append((at, line))
                if lines:
                    return lines
            plain = primary.get("plain", "")
            if isinstance(plain, str) and plain.strip():
                return [(None, line.strip()) for line in plain.splitlines() if line.strip()]
            return []

        items = data.get("lyrics")
        if not isinstance(items, list):
            return []
        lines = []
        for item in items:
            if not isinstance(item, dict):
                continue
            words = []
            for word in item.get("syllabus") or []:
                if not isinstance(word, dict) or not isinstance(word.get("text"), str):
                    continue
                try:
                    words.append((float(word["time"]) / 1000, word["text"]))
                except (KeyError, TypeError, ValueError):
                    words = []
                    break
            text = item.get("text", "")
            try:
                at = float(item["time"]) / 1000
            except (KeyError, TypeError, ValueError):
                at = None
            if text.strip():
                line = TimedLine(text.strip())
                line.words = words
                lines.append((at, line))
        return lines
    except (ValueError, KeyError, TypeError, AttributeError):
        return None


def parse_lyrics(raw):
    if isinstance(raw, str):
        stripped = raw.lstrip()
        if stripped.startswith("{"):
            parsed = parse_json_lyrics(raw)
            return parsed if parsed is not None else []
        if stripped.startswith("["):
            try:
                data = json.loads(raw)
            except ValueError:
                pass
            else:
                parsed = parse_json_lyrics(data)
                return parsed if parsed is not None else []
    parsed = parse_json_lyrics(raw)
    if parsed is not None:
        return parsed
    if not isinstance(raw, str):
        return []
    lines = []
    pattern = re.compile(r"\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\]\s*(.*)")
    for raw_line in raw.splitlines():
        match = pattern.match(raw_line)
        if match:
            minutes, seconds, fraction, text = match.groups()
            millis = int((fraction or "0").ljust(3, "0"))
            at = int(minutes) * 60 + int(seconds) + millis / 1000
            if text.strip():
                lines.append((at, text.strip()))
        elif raw_line.strip() and not raw_line.strip().startswith("["):
            lines.append((None, raw_line.strip()))
    return lines


def atomic_write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        temp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        temp.replace(path)
        return True
    except (OSError, TypeError, ValueError):
        try:
            temp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def read_json_dict(path):
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except (OSError, ValueError, TypeError, AttributeError):
        return {}


def track_cache_id(track):
    key = "\x1f".join(
        unicodedata.normalize("NFKC", str(track.get(field, "") or "")).strip().casefold()
        for field in ("title", "artist")
    )
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def track_cache_path(track):
    return LYRICS_CACHE / f"{track_cache_id(track)}.json"


def read_cached_lyrics(track):
    payload = read_json_dict(track_cache_path(track))
    text = payload.get("lyrics", "")
    if isinstance(text, str) and text and parse_lyrics(text):
        return text
    legacy = read_json_dict(LEGACY_LYRICS_CACHE)
    if legacy.get("track_key") == track.get("key") and isinstance(legacy.get("lyrics"), str):
        return legacy["lyrics"]
    return ""


def write_cached_lyrics(track, text):
    if not isinstance(text, str) or not text or not parse_lyrics(text):
        return False
    return atomic_write_json(track_cache_path(track), {
        "track_key": track.get("key", ""),
        "title": track.get("title", ""),
        "artist": track.get("artist", ""),
        "lyrics": text,
        "fetched_at": time.time(),
    })


def prune_lyrics_cache():
    try:
        files = [p for p in LYRICS_CACHE.glob("*.json") if p.is_file()]
        if len(files) <= 200:
            return
        now = time.time()
        for path in sorted(files, key=lambda p: p.stat().st_mtime)[:-200]:
            if now - path.stat().st_mtime > 7 * 86400:
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
    except OSError:
        pass


def prefetch_daemon():
    LYRICS_CACHE.mkdir(parents=True, exist_ok=True)
    seen = {}
    last_prune = 0.0
    while True:
        now = time.time()
        try:
            track = metadata()
            if track["title"]:
                key = track_cache_id(track)
                if not read_cached_lyrics(track) and now - seen.get(key, 0) > 60:
                    seen[key] = now
                    def worker(current=track):
                        try:
                            text = fetch_lyrics(current)
                            if text:
                                write_cached_lyrics(current, text)
                        except Exception:
                            pass
                    threading.Thread(target=worker, daemon=True).start()
            if now - last_prune > 300:
                prune_lyrics_cache()
                last_prune = now
        except Exception:
            pass
        time.sleep(1.0)


def grapheme_splits(text):
    """Return offsets that keep combining marks attached to their letters."""
    splits = [0]
    for index in range(1, len(text) + 1):
        if index < len(text) and (
            unicodedata.combining(text[index])
            or text[index] == "\ufe0f"
            or text[index - 1] == "\u200d"
        ):
            continue
        splits.append(index)
    return splits


def split_parenthetical_lyric(text, timed_words=()):
    matches = list(re.finditer(r"\([^()]*\)", text))
    if not matches:
        return text, "", list(timed_words), []
    sub_ranges = [(match.start(), match.end()) for match in matches]
    main_text = re.sub(r"\([^()]*\)", " ", text)
    main_text = re.sub(r"\s+", " ", main_text).strip()
    sub_text = " ".join(match.group(0) for match in matches)
    main_words, sub_words = [], []
    cursor = 0
    for at, word in timed_words:
        start = text.find(word, cursor)
        if start < 0:
            return main_text, sub_text, [], []
        for offset, char in enumerate(word):
            position = start + offset
            target = sub_words if any(left <= position < right for left, right in sub_ranges) else main_words
            if target and target[-1][0] == at:
                target[-1] = (at, target[-1][1] + char)
            else:
                target.append((at, char))
        cursor = start + len(word)
    return main_text, sub_text, main_words, sub_words


ICONS = {
    "shuffle": ('s', 'M3 7h4l10 10h4M3 17h4L17 7h4M18 4l3 3-3 3M18 14l3 3-3 3'),
    "previous": ('f', 'M6 5h2v14H6zM20 5v14L9 12z'),
    "play": ('f', 'M7 4l13 8-13 8z'),
    "pause": ('f', 'M6 5h4v14H6zM14 5h4v14h-4z'),
    "next": ('f', 'M16 5h2v14h-2zM4 5l11 7-11 7z'),
    "repeat": ('s', 'M4 12V9a3 3 0 013-3h13M17 3l3 3-3 3M20 12v3a3 3 0 01-3 3H4M7 21l-3-3 3-3'),
}


DEFAULT_COLORS = """
@define-color bg0 #282828;
@define-color bg1 #3c3836;
@define-color fg0 #fbf1c7;
@define-color gray #928374;
@define-color yellow #d79921;
"""


def theme_colors():
    """Return the @define-color lines of the current theme.

    colors.css is the link the theme switcher points at the active theme.
    """
    theme = Path(__file__).resolve().parent.parent / "colors.css"
    try:
        text = re.sub(r"/\*.*?\*/", "", theme.read_text(encoding="utf-8"), flags=re.S)
    except (OSError, UnicodeError):
        return ""
    return "\n".join(re.findall(r"@define-color\s+[^;]+;", text))


def load_css():
    overlay = CSS_PATH.read_text(encoding="utf-8")
    provider = Gtk.CssProvider()
    try:
        provider.load_from_data((DEFAULT_COLORS + theme_colors() + "\n" + overlay).encode())
    except GLib.Error as error:
        print(f"Theme not loaded: {error}")
        provider.load_from_data((DEFAULT_COLORS + overlay).encode())
    Gtk.StyleContext.add_provider_for_screen(
        Gdk.Screen.get_default(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )


def theme_color(widget, name):
    _found, color = widget.get_style_context().lookup_color(name)
    return "#%02x%02x%02x" % tuple(round(c * 255) for c in (color.red, color.green, color.blue))


def icon_pixbuf(name, color, size):
    kind, d = ICONS[name]
    paint = f'fill="{color}"' if kind == "f" else f'fill="none" stroke="{color}" stroke-width="2"'
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" '
           f'viewBox="0 0 24 24"><path d="{d}" {paint}/></svg>')
    loader = GdkPixbuf.PixbufLoader.new_with_type("svg")
    loader.write(svg.encode())
    loader.close()
    return loader.get_pixbuf()


class CoverArt(Gtk.DrawingArea):
    """Draw cover art through a Cairo rounded-rectangle clip."""

    def __init__(self, size):
        super().__init__()
        self.pixbuf = None
        self.size = size
        self.set_size_request(size, size)
        self.set_hexpand(False)
        self.set_vexpand(False)
        self.get_style_context().add_class("art-frame")

    def set_pixbuf(self, pixbuf):
        self.pixbuf = pixbuf
        self.queue_draw()

    def do_draw(self, cr):
        allocation = self.get_allocation()
        width, height = allocation.width, allocation.height
        radius = 20
        cr.new_path()
        cr.arc(width - radius, radius, radius, -math.pi / 2, 0)
        cr.arc(width - radius, height - radius, radius, 0, math.pi / 2)
        cr.arc(radius, height - radius, radius, math.pi / 2, math.pi)
        cr.arc(radius, radius, radius, math.pi, math.pi * 1.5)
        cr.close_path()
        _found, background = self.get_style_context().lookup_color("bg1")
        Gdk.cairo_set_source_rgba(cr, background)
        cr.fill_preserve()
        cr.clip()

        if self.pixbuf is not None:
            x = (width - self.pixbuf.get_width()) / 2
            y = (height - self.pixbuf.get_height()) / 2
            Gdk.cairo_set_source_pixbuf(cr, self.pixbuf, x, y)
            cr.paint()
        else:
            layout = self.create_pango_layout("♫")
            desc = Pango.FontDescription("JetBrainsMono Nerd Font 72")
            layout.set_font_description(desc)
            text_width, text_height = layout.get_pixel_size()
            _found, accent = self.get_style_context().lookup_color("yellow")
            Gdk.cairo_set_source_rgba(cr, accent)
            cr.move_to((width - text_width) / 2, (height - text_height) / 2)
            PangoCairo.show_layout(cr, layout)
        return False


class PlayerOverlay:
    def __init__(self):
        CACHE.mkdir(parents=True, exist_ok=True)
        self.track = {}
        self.track_key = ""
        self.lyric_lines = []
        self.lyrics_key = ""
        self.last_lyrics_index = -2
        self.art_key = ""
        self.seek_dragging = False
        self.volume_dragging = False
        self.lyric_labels = []

        self.window = Gtk.Window(type=Gtk.WindowType.TOPLEVEL)
        self.window.set_title("Music player")
        self.window.set_decorated(False)
        self.window.set_resizable(False)
        visual = self.window.get_screen().get_rgba_visual()
        if visual:
            self.window.set_visual(visual)
        self.window.get_style_context().add_class("player-overlay")
        GtkLayerShell.init_for_window(self.window)
        GtkLayerShell.set_layer(self.window, GtkLayerShell.Layer.OVERLAY)
        for edge in (GtkLayerShell.Edge.TOP, GtkLayerShell.Edge.BOTTOM,
                     GtkLayerShell.Edge.LEFT, GtkLayerShell.Edge.RIGHT):
            GtkLayerShell.set_anchor(self.window, edge, True)
        GtkLayerShell.set_exclusive_zone(self.window, -1)
        GtkLayerShell.set_keyboard_mode(self.window, GtkLayerShell.KeyboardMode.EXCLUSIVE)

        load_css()
        self.root = Gtk.Overlay()
        self.root.set_hexpand(True)
        self.root.set_vexpand(True)
        self.window.add(self.root)
        self.backdrop = Gtk.EventBox()
        self.backdrop.set_hexpand(True)
        self.backdrop.set_vexpand(True)
        self.backdrop.set_visible_window(False)
        self.backdrop.add_events(Gdk.EventMask.BUTTON_PRESS_MASK)
        self.backdrop.connect("button-press-event", self.close_outside)
        self.root.add(self.backdrop)

        self.card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=32)
        self.card.get_style_context().add_class("card")
        self.card.set_size_request(900, 560)
        self.card.set_halign(Gtk.Align.CENTER)
        self.card.set_valign(Gtk.Align.CENTER)
        self.root.add_overlay(self.card)

        self.left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.left.set_size_request(360, -1)
        self.left.set_valign(Gtk.Align.CENTER)
        self.card.pack_start(self.left, False, False, 0)

        self.cover = CoverArt(260)
        self.cover.set_halign(Gtk.Align.CENTER)
        self.left.pack_start(self.cover, False, False, 0)

        self.title = self.centered_label("track-title")
        self.meta = self.centered_label("track-meta")
        names = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        names.pack_start(self.title, False, False, 0)
        names.pack_start(self.meta, False, False, 0)
        self.left.pack_start(names, False, False, 0)

        self.seek = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 1, 0.1)
        self.seek.set_draw_value(False)
        self.seek.connect("button-press-event", self.seek_press)
        self.seek.connect("button-release-event", self.seek_release)
        times = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.elapsed = self.time_label("0:00")
        self.total = self.time_label("0:00")
        times.pack_start(self.elapsed, False, False, 0)
        times.pack_end(self.total, False, False, 0)
        seek_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        seek_box.pack_start(self.seek, False, False, 0)
        seek_box.pack_start(times, False, False, 0)
        self.left.pack_start(seek_box, False, False, 0)

        self.transport = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        self.transport.get_style_context().add_class("transport")
        self.transport.set_halign(Gtk.Align.CENTER)
        self.left.pack_start(self.transport, False, False, 0)
        self.shuffle = self.transport_button("shuffle", "gray", 20, "Shuffle", "shuffle")
        self.previous = self.transport_button("previous", "fg0", 22, "Previous", "previous")
        self.play = self.transport_button("pause", "bg0", 24, "Pause", "play-pause", primary=True)
        self.next = self.transport_button("next", "fg0", 22, "Next", "next")
        self.repeat = self.transport_button("repeat", "gray", 20, "Repeat", "loop")

        volume_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.volume = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.volume.set_draw_value(False)
        self.volume.connect("button-press-event", self.volume_press)
        self.volume.connect("button-release-event", self.volume_release)
        self.volume.connect("value-changed", self.volume_changed)
        volume_row.pack_start(self.volume, True, True, 0)
        self.volume_value = self.time_label("")
        self.volume_value.set_width_chars(4)
        self.volume_value.set_xalign(1)
        volume_row.pack_start(self.volume_value, False, False, 0)
        self.left.pack_start(volume_row, False, False, 0)

        self.lyrics_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        self.lyrics_card.get_style_context().add_class("lyrics-card")
        self.card.pack_start(self.lyrics_card, True, True, 0)

        heading = Gtk.Label(label="LYRICS", xalign=0)
        heading.get_style_context().add_class("lyrics-heading")
        self.lyrics_card.pack_start(heading, False, False, 0)
        self.lyrics_scroll = Gtk.ScrolledWindow()
        self.lyrics_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.EXTERNAL)
        self.lyrics_scroll.get_style_context().add_class("lyrics-scroll")
        self.lyrics_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=20)
        self.lyrics_scroll.add(self.lyrics_list)
        self.lyrics_card.pack_start(self.lyrics_scroll, True, True, 0)

        hint = Gtk.Label(label="Esc or click outside to close", xalign=0)
        hint.get_style_context().add_class("lyrics-note")
        self.lyrics_card.pack_end(hint, False, False, 0)
        self.lyrics_note = Gtk.Label(label="", xalign=0)
        self.lyrics_note.get_style_context().add_class("lyrics-note")
        self.lyrics_note.set_no_show_all(True)
        self.lyrics_card.pack_end(self.lyrics_note, False, False, 0)
        self.retry_lyrics = Gtk.Button(label="Retry lyrics")
        self.retry_lyrics.get_style_context().add_class("retry-lyrics")
        self.retry_lyrics.set_halign(Gtk.Align.START)
        self.retry_lyrics.set_no_show_all(True)
        self.retry_lyrics.connect("clicked", self.retry_lyrics_clicked)
        self.lyrics_card.pack_end(self.retry_lyrics, False, False, 0)

        self.window.connect("key-press-event", self.key_press)
        self.window.connect("destroy", Gtk.main_quit)
        signal.signal(signal.SIGUSR1, lambda *_: GLib.idle_add(self.toggle))
        self.window.show_all()
        self.window.present()
        GLib.timeout_add(500, self.poll)
        self.poll()

    @staticmethod
    def time_label(text):
        label = Gtk.Label(label=text)
        label.get_style_context().add_class("time-label")
        return label

    @staticmethod
    def centered_label(css_class):
        label = Gtk.Label()
        label.get_style_context().add_class(css_class)
        label.set_ellipsize(Pango.EllipsizeMode.END)
        label.set_max_width_chars(24)
        return label

    def transport_button(self, icon, color, size, tooltip, action, primary=False):
        button = Gtk.Button()
        button.add(Gtk.Image.new_from_pixbuf(icon_pixbuf(icon, theme_color(self.window, color), size)))
        button.set_tooltip_text(tooltip)
        button.set_valign(Gtk.Align.CENTER)
        button.set_can_focus(False)
        if primary:
            button.get_style_context().add_class("primary")
        button.connect("clicked", lambda *_: self.run_playerctl(action))
        self.transport.pack_start(button, False, False, 0)
        return button

    @staticmethod
    def set_icon(button, name, color, size):
        button.get_child().set_from_pixbuf(icon_pixbuf(name, theme_color(button, color), size))

    def show_note(self, text):
        self.lyrics_note.set_text(text)
        self.lyrics_note.set_visible(bool(text))

    @staticmethod
    def run_playerctl(*args):
        if args == ("shuffle",):
            state = command("playerctl", "-p", "spotify", "shuffle")
            args = ("shuffle", "Off" if state == "On" else "On")
        elif args == ("loop",):
            state = command("playerctl", "-p", "spotify", "loop")
            args = ("loop", "None" if state in ("Playlist", "Track") else "Playlist")
        subprocess.Popen(["playerctl", "-p", "spotify", *args],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def close_outside(self, widget, event):
        allocation = self.card.get_allocation()
        if not allocation.x <= event.x <= allocation.x + allocation.width or \
                not allocation.y <= event.y <= allocation.y + allocation.height:
            self.window.destroy()
            return True
        return False

    def key_press(self, _widget, event):
        if event.keyval == Gdk.KEY_Escape:
            self.window.destroy()
            return True
        if event.keyval == Gdk.KEY_space:
            self.run_playerctl("play-pause")
            return True
        return False

    def toggle(self):
        if self.window.get_visible():
            self.window.destroy()
        return False

    def seek_press(self, *_):
        self.seek_dragging = True
        return False

    def seek_release(self, *_):
        duration = self.track.get("duration", 0)
        if duration > 0:
            self.run_playerctl("position", str(self.seek.get_value()))
        self.seek_dragging = False
        return False

    def volume_changed(self, scale):
        value = int(scale.get_value())
        self.volume_value.set_text(f"{value}%")
        if self.volume_dragging:
            subprocess.Popen(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{value}%"],
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def volume_press(self, *_):
        self.volume_dragging = True
        return False

    def volume_release(self, *_):
        value = int(self.volume.get_value())
        subprocess.Popen(["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{value}%"],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.volume_dragging = False
        return False

    @staticmethod
    def format_time(seconds):
        seconds = max(0, int(seconds))
        return f"{seconds // 60}:{seconds % 60:02d}"

    def set_cover(self, path, art_key):
        if art_key != self.art_key:
            return False
        if path and os.path.isfile(path):
            try:
                pixbuf = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, 260, 260, True)
                self.cover.set_pixbuf(pixbuf)
            except Exception:
                self.cover.set_pixbuf(None)
        else:
            self.cover.set_pixbuf(None)
        return False

    def start_art_fetch(self, track):
        art_key = track["art"]
        self.art_key = art_key

        def worker():
            path = track_art_path(art_key)
            GLib.idle_add(self.set_cover, path, art_key)

        threading.Thread(target=worker, daemon=True).start()

    def start_lyrics_fetch(self, track, force=False, attempt=0):
        key = track["key"]
        self.lyrics_key = key
        self.lyric_lines = []
        self.last_lyrics_index = -2
        self.build_lyrics()

        cached = "" if force else read_cached_lyrics(track)
        if cached:
            self.finish_lyrics(key, cached)
            return
        self.show_note("Looking up lyrics…")
        self.retry_lyrics.hide()

        def worker():
            text = ""
            try:
                text = fetch_lyrics(track)
            except Exception:
                pass
            GLib.idle_add(self.finish_lyrics, key, text, attempt, track)

        threading.Thread(target=worker, daemon=True).start()

    def finish_lyrics(self, key, text, attempt=0, track=None):
        if key != self.lyrics_key:
            return False
        try:
            self.lyric_lines = parse_lyrics(text)
        except Exception:
            self.lyric_lines = []
        if self.lyric_lines:
            self.show_note("")
            self.retry_lyrics.hide()
            write_cached_lyrics(track or self.track, text)
        else:
            self.show_note("Lyrics unavailable for this track. Retrying…" if attempt < 2
                           else "Lyrics unavailable for this track.")
            self.retry_lyrics.show()
            if attempt < 2:
                GLib.timeout_add_seconds(3 * (attempt + 1), self.auto_retry_lyrics, key, attempt + 1)
        self.last_lyrics_index = -2
        self.build_lyrics()
        self.render_lyrics(0)
        return False

    def auto_retry_lyrics(self, key, attempt):
        if key != self.lyrics_key or not self.track:
            return False
        cached = read_cached_lyrics(self.track)
        if cached:
            self.finish_lyrics(key, cached)
        else:
            self.start_lyrics_fetch(self.track, force=True, attempt=attempt)
        return False

    def retry_lyrics_clicked(self, *_):
        if self.track:
            self.start_lyrics_fetch(self.track, force=True)

    def build_lyrics(self):
        for child in self.lyrics_list.get_children():
            child.destroy()
        self.lyric_labels, self.lyric_times = [], []
        self.last_lyrics_index = -2
        timed = any(at is not None for at, _line in self.lyric_lines)
        for at, line in self.lyric_lines:
            if timed and at is None:
                continue
            text = re.sub(r"<\d+:\d+(?:\.\d+)?>", "", line).strip()
            main_text, sub_text, main_words, sub_words = split_parenthetical_lyric(
                text, getattr(line, "words", ())
            )
            label = Gtk.Label(label=main_text, xalign=0)
            label.set_line_wrap(True)
            label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
            label.set_max_width_chars(1)
            label.get_style_context().add_class("lyric")
            label.get_style_context().add_class("far" if timed else "plain")
            label.words, label.sung = main_words, None
            label.word_frames = self.word_frames(main_words)
            sub_label = None
            if sub_text:
                sub_label = Gtk.Label(label=sub_text, xalign=0)
                sub_label.set_line_wrap(True)
                sub_label.set_line_wrap_mode(Pango.WrapMode.WORD_CHAR)
                sub_label.set_max_width_chars(1)
                sub_label.get_style_context().add_class("lyric")
                sub_label.get_style_context().add_class("lyric-parenthetical")
                sub_label.get_style_context().add_class("far" if timed else "plain")
                sub_label.words, sub_label.sung = sub_words, None
                sub_label.word_frames = self.word_frames(sub_words)
            label.sub_label = sub_label
            self.lyrics_list.pack_start(self.lyric_row(label, at, sub_label), False, False, 0)
            self.lyric_labels.append(label)
            self.lyric_times.append(at)
        pad = 200 if timed else 0
        self.lyrics_list.set_margin_top(pad)
        self.lyrics_list.set_margin_bottom(pad)
        self.lyrics_list.show_all()
        self.lyrics_scroll.get_vadjustment().set_value(0)

    @staticmethod
    def word_frames(words):
        frames = []
        for index, (word_at, word) in enumerate(words):
            word_end = words[index + 1][0] if index + 1 < len(words) else word_at + 0.24
            splits = grapheme_splits(word)
            escaped = [GLib.markup_escape_text(word[:split]) for split in splits]
            escaped_rest = [GLib.markup_escape_text(word[split:]) for split in splits]
            frames.append((word_at, word_end, escaped, escaped_rest))
        return frames

    def render_lyrics(self, position):
        playing = self.play.get_tooltip_text() == "Pause"
        self.lyric_clock = (position, GLib.get_monotonic_time(), playing)
        if not getattr(self, "lyric_timer", None):
            self.lyric_timer = GLib.timeout_add(16, self.tick_lyrics)

    def lyric_row(self, label, at, sub_label=None):
        row = Gtk.EventBox()
        row.set_visible_window(False)
        if sub_label:
            stack = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            stack.pack_start(label, False, False, 0)
            stack.pack_start(sub_label, False, False, 0)
            row.add(stack)
        else:
            row.add(label)
        row.add_events(Gdk.EventMask.ENTER_NOTIFY_MASK | Gdk.EventMask.LEAVE_NOTIFY_MASK
                       | Gdk.EventMask.BUTTON_PRESS_MASK)
        row.connect("enter-notify-event", self.lyric_hover, label, at, True)
        row.connect("leave-notify-event", self.lyric_hover, label, at, False)
        row.connect("button-press-event", self.lyric_click, at)
        return row

    def lyric_hover(self, _row, event, label, at, inside):
        for part in (label, getattr(label, "sub_label", None)):
            if part:
                style = part.get_style_context()
                (style.add_class if inside else style.remove_class)("hover")
        cursor = None
        if inside and at is not None:
            cursor = Gdk.Cursor.new_from_name(event.window.get_display(), "pointer")
        event.window.set_cursor(cursor)
        return False

    def lyric_click(self, _row, event, at):
        if event.button == 1 and at is not None:
            self.run_playerctl("position", f"{at + 0.01:.2f}")
            self.seek.set_value(at)
            playing = self.play.get_tooltip_text() == "Pause"
            self.lyric_clock = (at + 0.01, GLib.get_monotonic_time(), playing)
        return True

    def fill_words(self, label, position):
        if not label.words:
            return
        markup = []
        for at, end, escaped, escaped_rest in label.word_frames:
            progress = min(1.0, max(0.0, (position - at) / max(0.04, end - at)))
            split = round((len(escaped) - 1) * progress)
            done, rest = escaped[split], escaped_rest[split]
            markup.append(done)
            if rest:
                markup.append(f'<span alpha="40%">{rest}</span>')
        markup = "".join(markup).strip()
        if markup != label.sung:
            label.sung = markup
            label.set_markup(markup)

    def tick_lyrics(self):
        if not self.lyric_labels or self.lyric_times[0] is None:
            return True
        position, read_at, playing = self.lyric_clock
        if playing:
            position += (GLib.get_monotonic_time() - read_at) / 1_000_000 + 0.15
        current = -1
        for index, at in enumerate(self.lyric_times):
            if at <= position:
                current = index
        if current != self.last_lyrics_index:
            self.last_lyrics_index = current
            for index, label in enumerate(self.lyric_labels):
                distance = max(abs(index - max(current, 0)), 1)
                for part in (label, getattr(label, "sub_label", None)):
                    if not part:
                        continue
                    if index != current and part.sung is not None:
                        part.set_text(part.get_text())
                        part.sung = None
                    style = part.get_style_context()
                    for name in ("current", "near1", "near2", "near3", "far"):
                        style.remove_class(name)
                    if index == current:
                        style.add_class("current")
                    else:
                        style.add_class(f"near{distance}" if distance <= 3 else "far")
            self.scroll_frames = 20
        if current >= 0:
            label = self.lyric_labels[current]
            self.fill_words(label, position)
            if label.sub_label:
                self.fill_words(label.sub_label, position)
        if getattr(self, "scroll_frames", 0) > 0:
            self.scroll_frames -= 1
            self.scroll_to_lyric(self.lyric_labels[max(current, 0)])
        return True

    def scroll_to_lyric(self, label):
        box = label.get_allocation()
        view = self.lyrics_scroll.get_vadjustment()
        top = box.y - self.lyrics_list.get_allocation().y + self.lyrics_list.get_margin_top()
        target = top + box.height / 2 - view.get_page_size() / 2
        step = (target - view.get_value()) * (0.25 if self.scroll_frames else 1)
        view.set_value(view.get_value() + step)

    def poll(self):
        data = metadata()
        if not data["title"]:
            self.window.destroy()
            return False
        if data["key"] != self.track_key:
            self.track = data
            self.track_key = data["key"]
            self.title.set_text(data["title"])
            self.meta.set_text(" · ".join(part for part in (data["artist"], data["album"]) if part))
            self.start_art_fetch(data)
            self.start_lyrics_fetch(data)
            self.seek.set_range(0, max(1, data["duration"]))
        elif data["art"] != self.track.get("art"):
            self.track["art"] = data["art"]
            self.start_art_fetch(data)

        status = command("playerctl", "-p", "spotify", "status")
        self.set_icon(self.play, "pause" if status == "Playing" else "play", "bg0", 24)
        self.play.set_tooltip_text("Pause" if status == "Playing" else "Play")
        shuffle = command("playerctl", "-p", "spotify", "shuffle")
        repeat = command("playerctl", "-p", "spotify", "loop")
        self.set_icon(self.shuffle, "shuffle", "yellow" if shuffle == "On" else "gray", 20)
        self.set_icon(self.repeat, "repeat", "yellow" if repeat in ("Playlist", "Track") else "gray", 20)

        try:
            position = float(command("playerctl", "-p", "spotify", "position") or 0)
        except ValueError:
            position = 0
        duration = data["duration"]
        if not self.seek_dragging:
            self.seek.set_value(min(position, duration) if duration else 0)
        self.elapsed.set_text(self.format_time(position))
        self.total.set_text(self.format_time(duration))
        self.render_lyrics(position)

        volume = command("pactl", "get-sink-volume", "@DEFAULT_SINK@")
        match = re.search(r"(\d+)%", volume)
        if match and not self.volume_dragging:
            value = int(match.group(1))
            self.volume.set_value(value)
            self.volume_value.set_text(f"{value}%")
        return True


def prefetch_main():
    try:
        PREFETCH_LOCK.parent.mkdir(parents=True, exist_ok=True)
        lock = open(PREFETCH_LOCK, "a+")
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (OSError, BlockingIOError):
        return 0
    lock.seek(0)
    lock.truncate()
    lock.write(str(os.getpid()))
    lock.flush()
    prefetch_daemon()
    return 0


def main():
    lock = None
    lock_path = None
    for candidate in (LOCK_PATH, CACHE / "player-overlay.lock"):
        try:
            candidate.parent.mkdir(parents=True, exist_ok=True)
            attempt = open(candidate, "a+")
        except OSError:
            continue
        try:
            fcntl.flock(attempt.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            try:
                pid = int(candidate.read_text().strip())
                os.kill(pid, signal.SIGUSR1)
            except (ValueError, OSError):
                pass
            attempt.close()
            return 0
        lock, lock_path = attempt, candidate
        break
    if lock is None:
        raise RuntimeError("Could not create a lock file for the player overlay")
    lock.seek(0)
    lock.truncate()
    lock.write(str(os.getpid()))
    lock.flush()
    PlayerOverlay()
    Gtk.main()
    return 0


if __name__ == "__main__":
    if "--prefetch" in sys.argv:
        raise SystemExit(prefetch_main())
    raise SystemExit(main())
