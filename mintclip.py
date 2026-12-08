#!/usr/bin/env python3
"""
MintClip - clipboard history manager (text + images) for Linux Mint Cinnamon.

Usage:
  mintclip.py --install     Install to ~/.local/bin, autostart on login, add menu entry, start it
  mintclip.py --uninstall   Remove all of that (your history is kept)
  mintclip.py               Start the background service (tray icon + global hotkey)
  mintclip.py --toggle      Show/hide the history popup (talks to the running service)

Tray icon: left-click = history, right-click = pause / clear / settings / quit.
Log file (useful if the hotkey misbehaves): ~/.local/share/mintclip/mintclip.log

Needs only packages that ship with Mint (python3-gi, GTK3, libX11).
Optional: xdotool (auto-paste after picking an item), gir1.2-xapp-1.0 (tray icon).
"""
import ctypes
import ctypes.util
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time

import gi

gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Pango  # noqa: E402

try:
    gi.require_version("XApp", "1.0")
    from gi.repository import XApp
except (ValueError, ImportError):
    XApp = None

APP_ID = "org.local.MintClip"
DATA_DIR = os.path.join(GLib.get_user_data_dir(), "mintclip")
IMG_DIR = os.path.join(DATA_DIR, "images")
HISTORY_FILE = os.path.join(DATA_DIR, "history.json")
CONFIG_FILE = os.path.join(DATA_DIR, "config.json")
LOG_FILE = os.path.join(DATA_DIR, "mintclip.log")
BIN_PATH = os.path.expanduser("~/.local/bin/mintclip")
AUTOSTART = os.path.expanduser("~/.config/autostart/mintclip.desktop")
LAUNCHER = os.path.expanduser("~/.local/share/applications/mintclip.desktop")

# Old versions registered a Cinnamon custom keybinding; --install cleans it up.
OLD_KB_ID = "mintclip"
OLD_KB_PATH = f"/org/cinnamon/desktop/keybindings/custom-keybindings/{OLD_KB_ID}/"
OLD_KB_SCHEMA = "org.cinnamon.desktop.keybindings.custom-keybinding"

DEFAULT_CONFIG = {
    "max_items": 200,
    "max_chars": 100000,
    "max_image_mb": 15,
    "autopaste": True,
    "hotkey": "<Ctrl><Alt>v",
    "expire_days": 7,  # unpinned items older than this are deleted; 0 = keep forever
}
FALLBACK_HOTKEYS = ["<Ctrl><Alt>v", "<Ctrl><Alt>h"]

TEXT_TARGETS = {"UTF8_STRING", "TEXT", "STRING", "COMPOUND_TEXT",
                "text/plain", "text/plain;charset=utf-8"}
# Password managers (KeePassXC, Bitwarden, ...) set this to say "don't record me".
SECRET_HINT = "x-kde-passwordManagerHint"
# Window classes that need Ctrl+Shift+V instead of Ctrl+V.
TERMINALS = ("terminal", "konsole", "xterm", "tilix", "terminator", "alacritty",
             "kitty", "rxvt", "sakura", "guake", "tilda", "terminology",
             "yakuake", "wezterm")


# ------------------------------------------------------------------ helpers
def log(msg):
    try:
        os.makedirs(DATA_DIR, mode=0o700, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except OSError:
        pass


def load_json(path, default):
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


def pretty_hotkey(spec):
    mods = re.findall(r"<(\w+)>", spec)
    key = spec.rsplit(">", 1)[-1]
    names = ["Ctrl" if m.lower() in ("ctrl", "control") else m.capitalize() for m in mods]
    names.append(key.upper() if len(key) == 1 else key)
    return "+".join(names)


# ----------------------------------------------------------------- storage
class History:
    def __init__(self, config):
        self.config = config
        self.items = load_json(HISTORY_FILE, [])
        if not isinstance(self.items, list):
            self.items = []
        os.makedirs(IMG_DIR, mode=0o700, exist_ok=True)

    def save(self):
        save_json(HISTORY_FILE, self.items)
        self._prune_files()

    def _prune_files(self):
        keep = {i["file"] for i in self.items if i.get("type") == "image"}
        try:
            for name in os.listdir(IMG_DIR):
                if name not in keep:
                    os.remove(os.path.join(IMG_DIR, name))
        except OSError:
            pass

    def trim(self):
        pinned = [i for i in self.items if i.get("pinned")]
        rest = sorted((i for i in self.items if not i.get("pinned")),
                      key=lambda i: i["time"], reverse=True)
        keep = max(self.config["max_items"] - len(pinned), 0)
        self.items = pinned + rest[:keep]

    def expire(self):
        """Delete unpinned items older than expire_days. Returns True if any were removed."""
        days = self.config.get("expire_days", 0)
        if not days:
            return False
        cutoff = time.time() - days * 86400
        kept = [i for i in self.items if i.get("pinned") or i["time"] >= cutoff]
        if len(kept) == len(self.items):
            return False
        log(f"expired {len(self.items) - len(kept)} old items")
        self.items = kept
        self.save()
        return True

    def add_text(self, text):
        for it in self.items:
            if it.get("type", "text") == "text" and it["text"] == text:
                it["time"] = time.time()
                break
        else:
            self.items.append({"type": "text", "text": text,
                               "pinned": False, "time": time.time()})
        self.trim()
        self.save()

    def add_image(self, key, w, h, filename):
        for it in self.items:
            if it.get("type") == "image" and it.get("hash") == key:
                it["time"] = time.time()
                break
        else:
            self.items.append({"type": "image", "hash": key, "file": filename,
                               "text": f"Image {w}×{h}", "pinned": False,
                               "time": time.time()})
        self.trim()
        self.save()

    def has_image(self, key):
        return any(i.get("type") == "image" and i.get("hash") == key for i in self.items)

    def sorted(self, query=""):
        q = query.lower()
        items = [i for i in self.items if q in i["text"].lower()]
        return sorted(items, key=lambda i: (not i.get("pinned"), -i["time"]))

    def remove(self, item):
        self.items = [i for i in self.items if i is not item]
        self.save()

    def toggle_pin(self, item):
        item["pinned"] = not item.get("pinned", False)
        self.save()

    def clear_unpinned(self):
        self.items = [i for i in self.items if i.get("pinned")]
        self.save()


# ----------------------------------------------------------- global hotkey
_x_error_seen = [False]


@ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p)
def _x_error_handler(_dpy, _ev):
    _x_error_seen[0] = True
    return 0


class Hotkey:
    """Grabs a key combo on the X root window and calls back when pressed."""
    MODS = {"super": 64, "mod4": 64, "ctrl": 4, "control": 4,
            "alt": 8, "mod1": 8, "shift": 1}
    LOCK, NUMLOCK = 2, 16

    def __init__(self, spec, callback):
        self.spec = spec
        self.callback = callback
        self.error = None
        self.last = 0.0

    def start(self):
        try:
            self._start()
        except Exception as e:  # never take the whole app down
            self.error = str(e)
        return self.error is None

    def _start(self):
        mods = 0
        for name in re.findall(r"<(\w+)>", self.spec):
            if name.lower() not in self.MODS:
                raise ValueError(f"unknown modifier <{name}>")
            mods |= self.MODS[name.lower()]
        if not mods & (4 | 8 | 64):
            raise ValueError("needs Ctrl, Alt or Super (Shift alone would block typing)")
        keyval = Gdk.keyval_from_name(self.spec.rsplit(">", 1)[-1])
        if not keyval:
            raise ValueError(f"unknown key in hotkey '{self.spec}'")

        x = ctypes.CDLL(ctypes.util.find_library("X11") or "libX11.so.6")
        x.XOpenDisplay.restype = ctypes.c_void_p
        x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x.XDefaultRootWindow.restype = ctypes.c_ulong
        x.XDefaultRootWindow.argtypes = [ctypes.c_void_p]
        x.XKeysymToKeycode.restype = ctypes.c_ubyte
        x.XKeysymToKeycode.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x.XGrabKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong,
                               ctypes.c_int, ctypes.c_int, ctypes.c_int]
        x.XUngrabKey.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_uint, ctypes.c_ulong]
        x.XSelectInput.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_long]
        x.XSync.argtypes = [ctypes.c_void_p, ctypes.c_int]
        x.XCloseDisplay.argtypes = [ctypes.c_void_p]
        x.XNextEvent.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        x.XSetErrorHandler.restype = ctypes.c_void_p
        x.XSetErrorHandler.argtypes = [ctypes.c_void_p]

        dpy = x.XOpenDisplay(None)
        if not dpy:
            raise RuntimeError("cannot open X display")
        root = x.XDefaultRootWindow(dpy)
        keycode = x.XKeysymToKeycode(dpy, keyval)
        if not keycode:
            raise RuntimeError("key has no keycode")

        _x_error_seen[0] = False
        old = x.XSetErrorHandler(ctypes.cast(_x_error_handler, ctypes.c_void_p))
        for extra in (0, self.LOCK, self.NUMLOCK, self.LOCK | self.NUMLOCK):
            x.XGrabKey(dpy, keycode, mods | extra, root, 0, 1, 1)
        x.XSelectInput(dpy, root, 1)  # KeyPressMask
        x.XSync(dpy, 0)
        failed = _x_error_seen[0]
        if failed:  # release any partial grabs
            x.XUngrabKey(dpy, keycode, 1 << 15, root)  # AnyModifier
            x.XSync(dpy, 0)
        x.XSetErrorHandler(old)
        if failed:
            x.XCloseDisplay(dpy)
            raise RuntimeError("already used by another program or the desktop")

        threading.Thread(target=self._loop, args=(x, dpy, keycode), daemon=True).start()

    def _loop(self, x, dpy, keycode):
        buf = ctypes.create_string_buffer(192)  # sizeof(XEvent)
        while True:
            x.XNextEvent(dpy, buf)
            if ctypes.c_int.from_buffer(buf, 0).value != 2:  # KeyPress
                continue
            evtime = ctypes.c_ulong.from_buffer(buf, 56).value
            code = ctypes.c_uint.from_buffer(buf, 84).value
            now = time.time()
            if code == keycode and now - self.last > 0.3:
                self.last = now
                GLib.idle_add(self._fire, evtime)

    def _fire(self, evtime):
        self.callback(evtime)
        return False


# --------------------------------------------------------------------- UI
CSS = b"""
.mc-row { padding: 2px 4px; }
.mc-hint { opacity: 0.6; font-size: 90%; }
"""


class Popup(Gtk.Window):
    def __init__(self, app):
        super().__init__(type=Gtk.WindowType.TOPLEVEL)
        self.app = app
        self.shown_at = 0
        self.was_active = False
        self.set_title("Clipboard History")
        self.set_default_size(440, 520)
        self.set_decorated(False)
        self.set_skip_taskbar_hint(True)
        self.set_skip_pager_hint(True)
        self.set_keep_above(True)
        self.set_type_hint(Gdk.WindowTypeHint.DIALOG)
        self.set_border_width(8)

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        self.add(box)

        top = Gtk.Box(spacing=6)
        self.entry = Gtk.SearchEntry()
        self.entry.set_placeholder_text("Search clipboard history…")
        self.entry.connect("search-changed", lambda *_: self.refresh())
        self.entry.connect("activate", lambda *_: self.activate_selected())
        top.pack_start(self.entry, True, True, 0)
        clear = Gtk.Button.new_from_icon_name("edit-clear-all-symbolic", Gtk.IconSize.BUTTON)
        clear.set_tooltip_text("Clear history (keeps pinned items)")
        clear.connect("clicked", self.on_clear)
        top.pack_start(clear, False, False, 0)
        box.pack_start(top, False, False, 0)

        scroll = Gtk.ScrolledWindow()
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.connect("row-activated", lambda _lb, row: self.pick(row.item))
        scroll.add(self.listbox)
        box.pack_start(scroll, True, True, 0)

        hint = Gtk.Label(label="↑↓ select · Enter paste · Ctrl+Del delete · Esc close")
        hint.get_style_context().add_class("mc-hint")
        box.pack_start(hint, False, False, 0)

        self.connect("key-press-event", self.on_key)
        self.connect("notify::is-active", self.on_active)
        self.connect("delete-event", lambda *_: (self.hide(), True)[1])

    # --- list handling
    def refresh(self):
        for child in self.listbox.get_children():
            self.listbox.remove(child)
        for item in self.app.history.sorted(self.entry.get_text()):
            self.listbox.add(self.make_row(item))
        self.listbox.show_all()
        self.select_first()

    def make_row(self, item):
        row = Gtk.ListBoxRow()
        row.item = item
        hb = Gtk.Box(spacing=6)
        hb.get_style_context().add_class("mc-row")

        if item.get("type") == "image":
            thumb = self.app.thumbnail(item)
            if thumb is not None:
                hb.pack_start(Gtk.Image.new_from_pixbuf(thumb), False, False, 0)
            label = Gtk.Label(label=item["text"], xalign=0)
        else:
            text = item["text"].strip().replace("\n", " ↵ ").replace("\t", " ")
            label = Gtk.Label(label=text[:300], xalign=0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            label.set_max_width_chars(48)
            label.set_tooltip_text(item["text"][:1000])
        hb.pack_start(label, True, True, 0)

        pin = Gtk.ToggleButton()
        pin.set_relief(Gtk.ReliefStyle.NONE)
        pin.set_image(Gtk.Image.new_from_icon_name(
            "starred-symbolic" if item.get("pinned") else "non-starred-symbolic",
            Gtk.IconSize.BUTTON))
        pin.set_active(item.get("pinned", False))
        pin.set_tooltip_text("Pin / unpin")
        pin.set_can_focus(False)
        pin.connect("clicked", lambda *_: (self.app.history.toggle_pin(item), self.refresh()))
        hb.pack_start(pin, False, False, 0)

        rm = Gtk.Button.new_from_icon_name("window-close-symbolic", Gtk.IconSize.BUTTON)
        rm.set_relief(Gtk.ReliefStyle.NONE)
        rm.set_tooltip_text("Delete")
        rm.set_can_focus(False)
        rm.connect("clicked", lambda *_: (self.app.history.remove(item), self.refresh()))
        hb.pack_start(rm, False, False, 0)

        row.add(hb)
        return row

    def select_first(self):
        rows = self.listbox.get_children()
        if rows:
            self.listbox.select_row(rows[0])

    def move_selection(self, delta):
        rows = self.listbox.get_children()
        if not rows:
            return
        cur = self.listbox.get_selected_row()
        idx = rows.index(cur) if cur in rows else -1
        idx = max(0, min(len(rows) - 1, idx + delta))
        self.listbox.select_row(rows[idx])
        adj = self.listbox.get_adjustment()
        alloc = rows[idx].get_allocation()
        if adj:
            if alloc.y < adj.get_value():
                adj.set_value(alloc.y)
            elif alloc.y + alloc.height > adj.get_value() + adj.get_page_size():
                adj.set_value(alloc.y + alloc.height - adj.get_page_size())

    def activate_selected(self):
        row = self.listbox.get_selected_row()
        if row:
            self.pick(row.item)

    # --- actions
    def pick(self, item):
        self.hide()
        self.app.set_clipboard(item)
        if self.app.config.get("autopaste") and shutil.which("xdotool"):
            GLib.timeout_add(180, self.app.send_paste)

    def on_clear(self, *_):
        self.app.history.clear_unpinned()
        self.refresh()

    def on_key(self, _w, ev):
        k = ev.keyval
        if k == Gdk.KEY_Escape:
            self.hide()
            return True
        if k == Gdk.KEY_Down:
            self.move_selection(1)
            return True
        if k == Gdk.KEY_Up:
            self.move_selection(-1)
            return True
        if k == Gdk.KEY_Delete and (ev.state & Gdk.ModifierType.CONTROL_MASK):
            row = self.listbox.get_selected_row()
            if row:
                self.app.history.remove(row.item)
                self.refresh()
            return True
        return False

    def on_active(self, *_):
        if self.is_active():
            self.was_active = True
        # Only auto-close after we actually had focus and then lost it.
        elif self.get_visible() and self.was_active and time.time() - self.shown_at > 0.3:
            self.hide()

    def show_popup(self, event_time=0):
        self.app.history.expire()
        self.entry.set_text("")
        self.refresh()
        self.set_position(Gtk.WindowPosition.MOUSE)
        self.shown_at = time.time()
        self.was_active = False
        self.show_all()
        t = event_time or Gtk.get_current_event_time()
        self.present_with_time(t)
        win = self.get_window()
        if win is not None:
            win.focus(t)
        self.entry.grab_focus()

    def toggle(self, event_time=0):
        if self.get_visible():
            self.hide()
        else:
            self.show_popup(event_time)


MODIFIER_KEY_PREFIXES = ("Shift", "Control", "Alt", "Super", "Meta", "Hyper",
                         "ISO_Level", "Caps_Lock", "Num_Lock")


class SettingsDialog(Gtk.Dialog):
    def __init__(self, app):
        super().__init__(title="MintClip Settings")
        self.app = app
        self.new_hotkey = app.config["hotkey"]
        self.capturing = False
        self.set_default_size(400, -1)
        self.add_button("Cancel", Gtk.ResponseType.CANCEL)
        self.add_button("Save", Gtk.ResponseType.OK)

        grid = Gtk.Grid(column_spacing=12, row_spacing=10)
        grid.set_border_width(16)
        self.get_content_area().add(grid)

        grid.attach(Gtk.Label(label="History shortcut", xalign=0), 0, 0, 1, 1)
        self.hk_btn = Gtk.Button(label=pretty_hotkey(self.new_hotkey))
        self.hk_btn.set_tooltip_text("Click, then press the new key combination")
        self.hk_btn.connect("clicked", self.start_capture)
        grid.attach(self.hk_btn, 1, 0, 1, 1)

        status = Gtk.Label(xalign=0)
        status.set_line_wrap(True)
        status.set_max_width_chars(46)
        status.get_style_context().add_class("mc-hint")
        status.set_text(app.hotkey_note or f"Active: {pretty_hotkey(app.hotkey.spec)}"
                        if app.hotkey else app.hotkey_note)
        grid.attach(status, 0, 1, 2, 1)

        tip = Gtk.Label(xalign=0)
        tip.set_line_wrap(True)
        tip.set_max_width_chars(46)
        tip.get_style_context().add_class("mc-hint")
        tip.set_text("Tip: Cinnamon often claims Super+letter shortcuts itself, "
                     "so Ctrl+Alt combinations are the safest choice.")
        grid.attach(tip, 0, 5, 2, 1)

        grid.attach(Gtk.Label(label="History size", xalign=0), 0, 2, 1, 1)
        self.spin = Gtk.SpinButton.new_with_range(10, 1000, 10)
        self.spin.set_value(app.config["max_items"])
        grid.attach(self.spin, 1, 2, 1, 1)

        grid.attach(Gtk.Label(label="Delete unpinned after (days, 0 = never)", xalign=0), 0, 3, 1, 1)
        self.exp = Gtk.SpinButton.new_with_range(0, 365, 1)
        self.exp.set_value(app.config["expire_days"])
        grid.attach(self.exp, 1, 3, 1, 1)

        self.auto = Gtk.CheckButton(label="Paste automatically after choosing an item")
        self.auto.set_active(app.config["autopaste"])
        if not shutil.which("xdotool"):
            self.auto.set_sensitive(False)
            self.auto.set_tooltip_text("Install xdotool to enable: sudo apt install xdotool")
        grid.attach(self.auto, 0, 4, 2, 1)

        self.connect("key-press-event", self.on_key)
        self.connect("response", self.on_response)
        self.show_all()

    def start_capture(self, *_):
        self.capturing = True
        self.hk_btn.set_label("Press new shortcut… (Esc cancels)")

    def on_key(self, _w, ev):
        if not self.capturing:
            return False
        name = Gdk.keyval_name(ev.keyval) or ""
        if ev.keyval == Gdk.KEY_Escape:
            self.capturing = False
            self.hk_btn.set_label(pretty_hotkey(self.new_hotkey))
            return True
        if name.startswith(MODIFIER_KEY_PREFIXES):
            return True  # wait for the real key
        st = ev.state
        if not st & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.MOD1_MASK
                     | Gdk.ModifierType.MOD4_MASK | Gdk.ModifierType.SUPER_MASK):
            self.hk_btn.set_label("Needs Ctrl, Alt or Super…")
            return True
        mods = ""
        if st & Gdk.ModifierType.CONTROL_MASK:
            mods += "<Ctrl>"
        if st & Gdk.ModifierType.MOD1_MASK:
            mods += "<Alt>"
        if st & Gdk.ModifierType.SHIFT_MASK:
            mods += "<Shift>"
        if st & (Gdk.ModifierType.MOD4_MASK | Gdk.ModifierType.SUPER_MASK):
            mods += "<Super>"
        key = Gdk.keyval_name(Gdk.keyval_to_lower(ev.keyval))
        self.new_hotkey = mods + key
        self.capturing = False
        self.hk_btn.set_label(pretty_hotkey(self.new_hotkey))
        return True

    def on_response(self, _d, resp):
        if resp == Gtk.ResponseType.OK:
            cfg = self.app.config
            changed = self.new_hotkey != cfg["hotkey"]
            cfg["hotkey"] = self.new_hotkey
            cfg["max_items"] = int(self.spin.get_value())
            cfg["autopaste"] = self.auto.get_active()
            cfg["expire_days"] = int(self.exp.get_value())
            save_json(CONFIG_FILE, cfg)
            self.app.history.trim()
            self.app.history.expire()
            self.app.history.save()
            if changed:
                self.app.restart()
        self.app.settings = None
        self.destroy()


# -------------------------------------------------------------------- app
class MintClip(Gtk.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID,
                         flags=Gio.ApplicationFlags.HANDLES_COMMAND_LINE)
        self.config = {**DEFAULT_CONFIG, **load_json(CONFIG_FILE, {})}
        self.history = History(self.config)
        self.popup = None
        self.clipboard = None
        self.ignore_until = 0.0
        self.paused = False
        self.thumbs = {}
        self.hotkey = None
        self.hotkey_note = ""
        self.settings = None
        self.tray = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        self.hold()  # keep running with no windows open
        try:
            if os.path.getsize(LOG_FILE) > 200_000:
                os.remove(LOG_FILE)
        except OSError:
            pass
        self.popup = Popup(self)
        self.clipboard = Gtk.Clipboard.get(Gdk.SELECTION_CLIPBOARD)
        self.clipboard.connect("owner-change", self.on_owner_change)
        self.start_hotkey()
        self.build_tray()
        self.history.expire()
        GLib.timeout_add_seconds(3600, lambda: (self.history.expire(), True)[1])
        log("started")

    def do_command_line(self, cmdline):
        args = cmdline.get_arguments()[1:]
        if "--toggle" in args:
            self.popup.toggle()
        elif "--show" in args:
            self.popup.show_popup()
        return 0

    # --- hotkey
    def start_hotkey(self):
        wanted = self.config["hotkey"]
        first_error = None
        for spec in dict.fromkeys([wanted, *FALLBACK_HOTKEYS]):
            hk = Hotkey(spec, self.on_hotkey)
            if hk.start():
                self.hotkey = hk
                log(f"hotkey active: {spec}")
                if spec != wanted:
                    self.hotkey_note = (f"{pretty_hotkey(wanted)} unavailable ({first_error}); "
                                        f"using {pretty_hotkey(spec)} instead.")
                return
            log(f"hotkey {spec} failed: {hk.error}")
            first_error = first_error or hk.error
        self.hotkey = None
        self.hotkey_note = f"No hotkey active ({first_error}). Use the tray icon."

    def on_hotkey(self, evtime):
        log("hotkey pressed")
        self.popup.toggle(evtime)

    def restart(self):
        cmd = " ".join(shlex.quote(p) for p in (sys.executable, os.path.abspath(sys.argv[0])))
        subprocess.Popen(["sh", "-c", f"sleep 1; exec {cmd}"], start_new_session=True)
        self.quit()

    # --- clipboard capture
    def on_owner_change(self, clipboard, _event):
        if self.paused or time.time() < self.ignore_until:
            return
        clipboard.request_targets(self.on_targets)

    def on_targets(self, clipboard, atoms, *_):
        if not atoms:
            return
        names = {a.name() for a in atoms}
        if SECRET_HINT in names:
            return  # password manager asked not to be recorded
        if names & TEXT_TARGETS:  # text wins (e.g. spreadsheet cells carry both)
            clipboard.request_text(self.on_text)
        elif any(n.startswith("image/") for n in names):
            clipboard.request_image(self.on_image)

    def on_text(self, _cb, text, *_):
        if not text or not text.strip() or len(text) > self.config["max_chars"]:
            return
        self.history.add_text(text)

    def on_image(self, _cb, pixbuf, *_):
        if pixbuf is None:
            return
        w, h = pixbuf.get_width(), pixbuf.get_height()
        if w * h > 60_000_000:
            return
        digest = hashlib.sha1(pixbuf.get_pixels())
        digest.update(f"{w}x{h}x{pixbuf.get_n_channels()}".encode())
        key = digest.hexdigest()[:20]
        filename = key + ".png"
        if not self.history.has_image(key):
            ok, data = pixbuf.save_to_bufferv("png", [], [])
            if not ok or len(data) > self.config["max_image_mb"] * 1024 * 1024:
                return
            fd = os.open(os.path.join(IMG_DIR, filename),
                         os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "wb") as f:
                f.write(data)
        self.history.add_image(key, w, h, filename)

    def thumbnail(self, item):
        f = item["file"]
        if f not in self.thumbs:
            try:
                self.thumbs[f] = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    os.path.join(IMG_DIR, f), 200, 56, True)
            except GLib.Error:
                self.thumbs[f] = None
        return self.thumbs[f]

    # --- clipboard restore
    def set_clipboard(self, item):
        self.ignore_until = time.time() + 0.6
        if item.get("type") == "image":
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file(os.path.join(IMG_DIR, item["file"]))
            except GLib.Error:
                return
            self.clipboard.set_image(pb)
        else:
            self.clipboard.set_text(item["text"], -1)
            self.clipboard.store()
        item["time"] = time.time()
        self.history.save()

    @staticmethod
    def send_paste():
        keys, cls = "ctrl+v", ""
        try:
            cls = subprocess.run(
                ["xdotool", "getactivewindow", "getwindowclassname"],
                capture_output=True, text=True, timeout=1).stdout.strip().lower()
            if any(t in cls for t in TERMINALS):
                keys = "ctrl+shift+v"
        except (OSError, subprocess.SubprocessError):
            pass
        log(f"auto-paste into '{cls}' with {keys}")
        subprocess.Popen(["xdotool", "key", "--clearmodifiers", keys])
        return False

    # --- settings + tray
    def open_settings(self):
        if self.settings is None:
            self.settings = SettingsDialog(self)
        self.settings.present()

    def build_tray(self):
        if XApp is None:
            return
        try:
            menu = Gtk.Menu()

            def add(item):
                menu.append(item)
                return item

            add(Gtk.MenuItem(label="Show history")).connect(
                "activate", lambda *_: self.popup.show_popup())
            pause = add(Gtk.CheckMenuItem(label="Pause recording"))
            pause.connect("toggled", lambda mi: setattr(self, "paused", mi.get_active()))
            add(Gtk.MenuItem(label="Clear history")).connect(
                "activate", lambda *_: self.history.clear_unpinned())
            add(Gtk.SeparatorMenuItem())
            add(Gtk.MenuItem(label="Settings…")).connect(
                "activate", lambda *_: self.open_settings())
            add(Gtk.MenuItem(label="Quit")).connect("activate", lambda *_: self.quit())
            menu.show_all()

            self.tray = XApp.StatusIcon()
            self.tray.set_name("MintClip")
            self.tray.set_icon_name("edit-paste-symbolic")
            tip = "Clipboard history"
            if self.hotkey:
                tip += f" ({pretty_hotkey(self.hotkey.spec)})"
            if self.hotkey_note:
                tip += f"\n{self.hotkey_note}"
            self.tray.set_tooltip_text(tip)
            self.tray.set_secondary_menu(menu)
            self.tray.connect("activate", lambda *_: self.popup.toggle())
        except Exception as e:  # tray is optional
            log(f"tray unavailable: {e}")


# ------------------------------------------------------------- install
def gsettings(*args):
    return subprocess.run(["gsettings", *args], capture_output=True, text=True).stdout.strip()


def remove_old_keybinding():
    """The first version bound Super+V via Cinnamon; that could block our own grab."""
    import ast
    out = gsettings("get", "org.cinnamon.desktop.keybindings", "custom-list").replace("@as", "").strip()
    try:
        lst = list(ast.literal_eval(out))
    except (ValueError, SyntaxError):
        return
    if OLD_KB_ID in lst:
        lst.remove(OLD_KB_ID)
        gsettings("set", "org.cinnamon.desktop.keybindings", "custom-list", str(lst))
    base = f"{OLD_KB_SCHEMA}:{OLD_KB_PATH}"
    for key in ("name", "command", "binding"):
        gsettings("reset", base, key)


def kill_running():
    pids = subprocess.run(["pgrep", "-f", BIN_PATH], capture_output=True, text=True).stdout.split()
    for pid in pids:
        if int(pid) != os.getpid():
            try:
                os.kill(int(pid), 15)
            except OSError:
                pass


def install():
    kill_running()
    remove_old_keybinding()
    os.makedirs(os.path.dirname(BIN_PATH), exist_ok=True)
    if os.path.abspath(__file__) != BIN_PATH:
        shutil.copyfile(os.path.abspath(__file__), BIN_PATH)
    os.chmod(BIN_PATH, 0o755)

    for path, exec_line, extra in (
        (AUTOSTART, BIN_PATH, "X-GNOME-Autostart-enabled=true\n"),
        (LAUNCHER, f"{BIN_PATH} --show", "Categories=Utility;\n"),
    ):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write("[Desktop Entry]\nType=Application\nName=MintClip\n"
                    "Comment=Clipboard history manager\n"
                    f"Exec={exec_line}\nIcon=edit-paste\n{extra}")

    time.sleep(1)  # let the old instance release its hotkey
    subprocess.Popen([BIN_PATH], start_new_session=True)
    print("Installed and running. Click the tray icon (or press the hotkey) for history.")
    print(f"If the hotkey misbehaves, check: {LOG_FILE}")
    if not shutil.which("xdotool"):
        print("Tip: `sudo apt install xdotool` enables auto-paste after selecting an item.")


def uninstall():
    kill_running()
    remove_old_keybinding()
    for p in (AUTOSTART, LAUNCHER, BIN_PATH):
        if os.path.exists(p):
            os.remove(p)
    print("Removed. History kept at", DATA_DIR)


if __name__ == "__main__":
    if "--install" in sys.argv:
        install()
    elif "--uninstall" in sys.argv:
        uninstall()
    else:
        sys.exit(MintClip().run(sys.argv))
