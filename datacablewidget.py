#!/usr/bin/env python3
"""DataCablewidget — persistent USB cable-test widget, llmWidget style.

Sits on top of the desktop, watches the USB bus, and populates its fields
when a cable is plugged in: device enumeration, esptool chip capabilities,
serial throughput test. Gear button = settings, X = terminate.
"""
import os, sys, time, glob, re, json, subprocess, threading, ctypes

os.environ.setdefault("DISPLAY", ":1")
os.environ.setdefault("XDG_RUNTIME_DIR", "/run/user/1000")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1000/bus")

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk, Gdk, GLib

VERSION = "2.6"
CFG_DIR = os.path.expanduser("~/.config")
CFG_PATH = os.path.join(CFG_DIR, "datacablewidget.json")
LOG = os.path.expanduser("~/datacablewidget.log")

GREEN, RED, AMBER, DIM = "#5fd38d", "#ff6b6b", "#ffcc66", "#8a8f98"

CSS = b"""
window { background: rgba(24,26,32,0.96); color: #e6e6e6; border: 1px solid #444; border-radius: 6px; }
label { font-family: monospace; font-size: 10pt; }
button { padding: 0 6px; min-height: 0; min-width: 0; border: none; background: none; color: #8a8f98; font-size: 11pt; }
button:hover { color: #e6e6e6; }
"""


def load_cfg():
    c = {}
    try:
        with open(CFG_PATH) as f:
            c = json.load(f)
    except Exception:
        pass
    c.setdefault("test_seconds", 3)
    c.setdefault("baud", 115200)
    c.setdefault("esptool", True)
    c.setdefault("pos", None)
    return c


def save_cfg(c):
    os.makedirs(CFG_DIR, exist_ok=True)
    with open(CFG_PATH, "w") as f:
        json.dump(c, f)


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    try:
        with open(LOG, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass


# ---------------- X11 override-redirect ----------------
# Smithay X WM (cosmic-comp's X11 WM on this Xwayland display) ignores
# ConfigureWindow move requests for managed windows, so w.move() is dropped
# and the WM picks the placement. Making the window override-redirect makes
# the WM ignore it entirely: placement sticks AND w.move() (drag) works.
#
# Field order below is the real XSetWindowAttributes(3) layout — note
# override_redirect is the 13th field (offset 88 on x86_64), AFTER
# save_under / event_mask / do_not_propagate_mask. Putting it right after
# backing_pixel (the "obvious" spot) silently writes the wrong bytes.
class _XSetWindowAttributes(ctypes.Structure):
    _fields_ = [
        ("background_pixmap", ctypes.c_ulong),
        ("background_pixel", ctypes.c_ulong),
        ("border_pixmap", ctypes.c_ulong),
        ("border_pixel", ctypes.c_ulong),
        ("bit_gravity", ctypes.c_int),
        ("win_gravity", ctypes.c_int),
        ("backing_store", ctypes.c_int),
        ("backing_planes", ctypes.c_ulong),
        ("backing_pixel", ctypes.c_ulong),
        ("save_under", ctypes.c_int),
        ("event_mask", ctypes.c_long),
        ("do_not_propagate_mask", ctypes.c_long),
        ("override_redirect", ctypes.c_int),
        ("colormap", ctypes.c_ulong),
        ("cursor", ctypes.c_ulong),
    ]


_x11_lib = None
_xdisp = None


def _x11():
    global _x11_lib
    if _x11_lib is None:
        x = ctypes.CDLL("libX11.so.6")
        x.XOpenDisplay.restype = ctypes.c_void_p
        x.XOpenDisplay.argtypes = [ctypes.c_char_p]
        x.XChangeWindowAttributes.restype = ctypes.c_int
        x.XChangeWindowAttributes.argtypes = [ctypes.c_void_p, ctypes.c_ulong,
                                              ctypes.c_ulong, ctypes.c_void_p]
        x.XRaiseWindow.restype = ctypes.c_int
        x.XRaiseWindow.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
        x.XFlush.argtypes = [ctypes.c_void_p]
        _x11_lib = x
    return _x11_lib


def _xdisplay():
    global _xdisp
    if _xdisp is None:  # one connection for the life of the widget; XOpenDisplay
        _xdisp = _x11().XOpenDisplay(os.environ.get("DISPLAY", ":1").encode())
    return _xdisp


def set_override_redirect(widget):
    """Flip the GTK window to override-redirect so the WM never manages it."""
    try:
        win = widget.get_window()
        if win is None:
            return False
        xid = win.get_xid()
        d = _xdisplay()
        if not d:
            return False
        a = _XSetWindowAttributes()
        a.override_redirect = 1
        rc = _x11().XChangeWindowAttributes(d, xid, 512, ctypes.byref(a))  # CWOverrideRedirect
        _x11().XFlush(d)
        log(f"override_redirect xid={xid:#x} rc={rc}")
        return rc == 1
    except Exception as e:
        log(f"override_redirect FAILED: {e!r}")
        return False


def raise_window(widget):
    """Keep-alive-on-top: override-redirect windows get no WM stacking help."""
    try:
        win = widget.get_window()
        if win is None:
            return
        d = _xdisplay()
        if d:
            _x11().XRaiseWindow(d, win.get_xid())
            _x11().XFlush(d)
    except Exception:
        pass


# ---------------- backend ----------------

def scan():
    # device entries only (2-1.1), not interfaces (2-1.1:1.0) — one event per plug
    return set(d for d in os.listdir("/sys/bus/usb/devices")
               if re.match(r"^\d+-\d+(\.\d+)?$", d))


def sysfs(busid, key):
    try:
        with open(f"/sys/bus/usb/devices/{busid}/{key}") as f:
            return f.read().strip()
    except OSError:
        return ""


def find_tty(busid):
    # /dev/ttyACM0 is a plain device node, not a symlink — map it to its
    # sysfs USB parent via /sys/class/tty/<name>/device
    for tty in sorted(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*")):
        try:
            p = os.path.realpath(f"/sys/class/tty/{os.path.basename(tty)}/device")
            # strict match: /1-1: (interface of this exact device), not /1-10/
            if f"/{busid}:" in p or p.endswith(f"/{busid}"):
                return tty
        except OSError:
            pass
    return None


def sh(cmd, timeout=60):
    try:
        return subprocess.run(cmd, shell=True, capture_output=True,
                              text=True, timeout=timeout).stdout
    except Exception:
        return ""


def enumerate_device(busid):
    """Quick sysfs + lsusb enumeration. Returns dict of fields."""
    vid = sysfs(busid, "idVendor")
    pid = sysfs(busid, "idProduct")
    prod = sysfs(busid, "product") or "USB device"
    manuf = sysfs(busid, "manufacturer") or "?"
    speed = sysfs(busid, "speed")
    spd = {"480": "480M high-speed", "12": "12M full-speed",
           "1.5": "1.5M low-speed"}.get(speed, f"{speed}M")
    tty = find_tty(busid)
    drv = ""
    bus, dev = busid.split("-")
    t = sh("lsusb -t 2>/dev/null", 10)
    for line in t.splitlines():
        if busid in line:
            m = re.search(r"Driver=(\S+)", line)
            if m:
                drv = m.group(1)
    return {"name": prod, "manuf": manuf, "vid": vid, "pid": pid,
            "port": busid, "speed": spd, "tty": tty, "driver": drv}


def esptool_test(tty):
    # --no-stub: ROM loader, no stub files needed (Debian esptool package is
    # missing stub_flasher JSONs). Read-only probe — chip_id/flash_id never write.
    out = sh(f"esptool --port {tty} --no-stub --before default_reset chip_id 2>&1")
    if "Chip is" not in out and "MAC:" not in out:
        return None
    chip = re.search(r"Chip is (.+)", out)
    feats = re.search(r"Features: (.+)", out)
    mac = re.search(r"MAC: (\S+)", out)
    crystal = re.search(r"Crystal is (.+)", out)
    flash = sh(f"esptool --port {tty} --no-stub flash_id 2>&1")
    fsize = re.search(r"Detected flash size: (.+)", flash)
    return {"chip": chip.group(1) if chip else "?",
            "features": feats.group(1) if feats else "?",
            "flash": fsize.group(1) if fsize else "?",
            "mac": mac.group(1) if mac else "?",
            "crystal": crystal.group(1) if crystal else ""}


def serial_speed_test(tty, seconds, baud):
    try:
        import serial
    except ImportError:
        return "pyserial not installed — skipped"
    try:
        s = serial.Serial(tty, baud, timeout=0.1)
        s.setDTR(False)
        s.setRTS(True)
        time.sleep(0.1)
        s.setRTS(False)
        t0 = time.time()
        n = 0
        while time.time() - t0 < seconds:
            n += len(s.read(4096))
        s.close()
        if n == 0:
            return f"0 bytes in {seconds}s — idle firmware or dead data lines"
        return f"{n} bytes in {seconds}s ({n / seconds:.0f} B/s) — data lines OK"
    except Exception as e:
        return f"FAIL: {e}"


# ---------------- widget ----------------

class CableWidget:
    def __init__(self):
        self.cfg = load_cfg()
        self.gen = 0
        self.busy = False
        self.baseline = scan()
        self.seen = set(self.baseline)

        prov = Gtk.CssProvider()
        prov.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(
            Gdk.Screen.get_default(), prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        w = Gtk.Window()
        self.win = w
        w.set_decorated(False)
        w.set_keep_above(True)
        w.set_accept_focus(False)
        w.set_skip_taskbar_hint(True)
        w.set_type_hint(Gdk.WindowTypeHint.UTILITY)
        w.set_resizable(False)
        # realize fires before map: flip to override-redirect first so the WM
        # never grabs the window — placement and drag then both work.
        w.connect("realize", lambda *_: set_override_redirect(w))

        eb = Gtk.EventBox()
        eb.add_events(Gdk.EventMask.BUTTON_PRESS_MASK |
                      Gdk.EventMask.BUTTON_RELEASE_MASK |
                      Gdk.EventMask.POINTER_MOTION_MASK)
        eb.connect("button-press-event", self.on_press)
        eb.connect("motion-notify-event", self.on_motion)
        eb.connect("button-release-event", self.on_release)
        w.add(eb)
        self._drag = None

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_border_width(10)
        eb.add(box)

        # title row: name + gear + X
        top = Gtk.Box(spacing=0)
        t = Gtk.Label(xalign=0)
        t.set_markup(f'<b>DataCablewidget</b> <span foreground="{DIM}">v{VERSION}</span>')
        top.pack_start(t, False, False, 0)
        gear = Gtk.Button.new_with_label("⚙")
        gear.set_relief(Gtk.ReliefStyle.NONE)
        gear.set_tooltip_text("settings")
        gear.connect("clicked", lambda *_: self.open_settings())
        xb = Gtk.Button.new_with_label("✕")
        xb.set_relief(Gtk.ReliefStyle.NONE)
        xb.set_tooltip_text("terminate")
        xb.connect("clicked", lambda *_: Gtk.main_quit())
        # pack_end: first packed lands rightmost — X always top-right
        top.pack_end(xb, False, False, 0)
        top.pack_end(gear, False, False, 0)
        box.pack_start(top, False, False, 0)

        # status row
        self.status = Gtk.Label(xalign=0)
        self.status.set_markup(f'<span foreground="{DIM}">●</span> waiting — plug a cable in')
        box.pack_start(self.status, False, False, 0)

        # fields
        self.rows = {}
        grid = Gtk.Grid(column_spacing=10, row_spacing=1)
        n = 0
        for key in ("device", "usb", "serial", "chip", "caps", "flash", "mac", "test", "event"):
            k = Gtk.Label(xalign=0)
            k.set_markup(f'<span foreground="{DIM}">{key:6s}</span>')
            v = Gtk.Label(xalign=0)
            grid.attach(k, 0, n, 1, 1)
            grid.attach(v, 1, n, 1, 1)
            self.rows[key] = v
            n += 1
        box.pack_start(grid, False, False, 0)

        w.show_all()
        # override-redirect was set at realize (pre-map), so the WM never
        # manages this window. The post-map move below is a plain
        # ConfigureWindow nothing can veto — placement sticks, and the manual
        # drag (w.move) works for the same reason.
        def place():
            if self.cfg["pos"]:
                w.move(int(self.cfg["pos"][0]), int(self.cfg["pos"][1]))
            else:
                w.move(10, 10)  # default: top-left of the screen
            raise_window(w)
            log(f"placed at {w.get_position()}")
            return False
        GLib.timeout_add(200, place)
        w.connect("configure-event", self.on_configure)
        self._save_id = None

        log(f"DataCablewidget v{VERSION} up. Baseline: {sorted(self.baseline)}")
        threading.Thread(target=self.watch_kernel, daemon=True).start()
        threading.Thread(target=self.poll, daemon=True).start()

    # ---- window plumbing (manual drag: WM-independent, works under Xwayland)
    # The drag must move the toplevel window (self.win), not the EventBox that
    # receives the events — Gtk.Widget has no move()/get_position(), only
    # Gtk.Window does, so the old w.move() on the EventBox was a no-op/attr error.
    def on_press(self, w, ev):
        raise_window(self.win)
        if ev.button == 1:
            self._drag = (ev.x_root, ev.y_root) + self.win.get_position()
        elif ev.button == 3:
            Gtk.main_quit()
        return True

    def on_motion(self, w, ev):
        if self._drag and (ev.state & Gdk.ModifierType.BUTTON1_MASK):
            x0, y0, wx, wy = self._drag
            self.win.move(wx + ev.x_root - x0, wy + ev.y_root - y0)
        return False

    def on_release(self, w, ev):
        if self._drag:
            self.save_pos()
        self._drag = None
        return False

    def on_configure(self, *_):
        if self._save_id:
            GLib.source_remove(self._save_id)
        self._save_id = GLib.timeout_add(800, self.save_pos)
        return False

    def save_pos(self):
        self._save_id = None
        x, y = self.win.get_position()
        if self.cfg.get("pos") != [x, y]:
            self.cfg["pos"] = [x, y]
            save_cfg(self.cfg)
        return False

    # ---- field updates (must run on GTK thread)
    def set_status(self, dot_color, text):
        self.status.set_markup(
            f'<span foreground="{dot_color}">●</span> ' + GLib.markup_escape_text(text))

    def set_field(self, key, text, color=None):
        text = GLib.markup_escape_text(text) if text else ""
        if color:
            text = f'<span foreground="{color}">{text}</span>'
        self.rows[key].set_markup(text)

    def clear_fields(self):
        for v in self.rows.values():
            v.set_markup("")

    def event(self, msg):
        self.set_field("event", msg, DIM)
        log(msg)

    # ---- settings dialog
    def open_settings(self):
        dlg = Gtk.Dialog(title="DataCablewidget settings",
                         transient_for=self.win, modal=True)
        dlg.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dlg.add_button("Save", Gtk.ResponseType.OK)
        box = dlg.get_content_area()
        box.set_spacing(6)
        box.set_border_width(10)

        def row(label, widget):
            b = Gtk.Box(spacing=8)
            l = Gtk.Label(label=label, xalign=0)
            b.pack_start(l, False, False, 0)
            b.pack_start(widget, True, True, 0)
            box.pack_start(b, False, False, 0)

        e_sec = Gtk.Entry(text=str(self.cfg["test_seconds"]))
        e_baud = Gtk.Entry(text=str(self.cfg["baud"]))
        ck = Gtk.CheckButton(label="run esptool chip enumeration")
        ck.set_active(bool(self.cfg["esptool"]))
        row("serial test seconds", e_sec)
        row("baud", e_baud)
        row("", ck)
        dlg.show_all()
        r = dlg.run()
        if r == Gtk.ResponseType.OK:
            try:
                self.cfg["test_seconds"] = max(1, int(e_sec.get_text()))
            except ValueError:
                pass
            try:
                self.cfg["baud"] = int(e_baud.get_text())
            except ValueError:
                pass
            self.cfg["esptool"] = ck.get_active()
            save_cfg(self.cfg)
            self.event("settings saved")
        dlg.destroy()

    # ---- device handling
    def handle_connect(self, busid):
        self.gen += 1
        gen = self.gen
        GLib.idle_add(self._show_pending, gen, busid)

        def work():
            info = enumerate_device(busid)
            # tty node can lag the sysfs entry by a beat (udev/driver bind) —
            # wait for it or the probe silently skips
            if not info["tty"]:
                for _ in range(15):
                    time.sleep(0.2)
                    info["tty"] = find_tty(busid)
                    if info["tty"]:
                        break
            GLib.idle_add(self._show_connect, gen, info)
            log(f"CONNECT {busid} tty={info['tty']} vid={info['vid']}")
            try:
                if self.cfg["esptool"] and info["vid"].lower() in ("303a", "10c4", "1a86") and info["tty"]:
                    chip = esptool_test(info["tty"])
                    log(f"PROBE {busid} -> {chip}")
                    GLib.idle_add(self._show_chip, gen, chip)
                if info["tty"]:
                    res = serial_speed_test(info["tty"], self.cfg["test_seconds"], self.cfg["baud"])
                    log(f"SERIAL {busid} -> {res}")
                    GLib.idle_add(self._show_test, gen, res)
            except Exception as e:
                log(f"PROBE ERROR {busid}: {e!r}")
        threading.Thread(target=work, daemon=True).start()
        return False

    def _show_pending(self, gen, busid):
        if gen != self.gen:
            return False
        self.clear_fields()
        self.set_status(AMBER, f"enumerating {busid}…")
        return False

    def _show_connect(self, gen, info):
        if gen != self.gen:
            return False
        self.clear_fields()
        self.set_status(GREEN, f"{info['name']} connected")
        self.set_field("device", f"{info['name']} ({info['manuf']})")
        self.set_field("usb", f"{info['vid']}:{info['pid']}  port {info['port']}  {info['speed']}"
                        + (f"  drv {info['driver']}" if info["driver"] else ""))
        self.set_field("serial", info["tty"] or "none")
        self.event(f"CONNECT {info['port']} {info['name']}")
        return False

    def _show_chip(self, gen, chip):
        if gen != self.gen:
            return False
        if chip:
            self.set_field("chip", chip["chip"])
            self.set_field("caps", chip["features"])
            self.set_field("flash", chip["flash"])
            self.set_field("mac", chip["mac"])
            if chip.get("crystal"):
                self.set_field("event", f"probe ok — {chip['chip']}, {chip['flash']} flash", GREEN)
        else:
            self.set_field("chip", "esptool FAIL — chip did not respond", RED)
        return False

    def _show_test(self, gen, res):
        if gen != self.gen:
            return False
        color = GREEN if "OK" in res else (RED if "FAIL" in res or "0 bytes" in res else AMBER)
        self.set_field("test", res, color)
        return False

    def handle_disconnect(self, busid):
        self.gen += 1
        GLib.idle_add(self._show_disconnect, busid)
        return False

    def _show_disconnect(self, busid):
        self.clear_fields()
        self.set_status(DIM, "cable pulled — waiting")
        self.event(f"DISCONNECT {busid}")
        return False

    # ---- watchers
    def poll(self):
        while True:
            now = scan()
            # no baseline filter: devices present at startup must still react
            # to unplug/replug — that's the whole point of cable testing
            for busid in sorted(now - self.seen):
                GLib.idle_add(self.handle_connect, busid)
            for busid in sorted(self.seen - now):
                GLib.idle_add(self.handle_disconnect, busid)
            self.seen = now
            time.sleep(0.4)

    def watch_kernel(self):
        p = subprocess.Popen(["journalctl", "-k", "-f", "-n", "0", "--no-pager"],
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
        if not p.stdout:
            return
        for line in p.stdout:
            if re.search(r"error (-\d+)|device descriptor read|cannot enable|overflow", line):
                log(f"KERNEL {line.strip()}")
                GLib.idle_add(self._show_kernel, line.strip())

    def _show_kernel(self, line):
        self.set_status(RED, "USB enumeration problem")
        self.set_field("event", line[:80], RED)
        return False


def main():
    CableWidget()
    Gtk.main()


if __name__ == "__main__":
    main()