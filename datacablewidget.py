#!/usr/bin/env python3
"""DataCablewidget — sit on 3541pop, plug cables into the ESP32CAN board, get a popup.

On every USB connect:
  - enumerates the device (VID:PID, product, USB speed, interfaces, driver, tty)
  - runs esptool chip detection (if it's an ESP32-family chip)
  - runs a serial throughput test (reset + capture, bytes/sec)
  - pops a zenity widget with all of it

On disconnect: logs + popup that the cable was pulled.

Bad cable behaviour:
  - charge-only cable  -> device never enumerates -> nothing pops (that IS the result)
  - flaky/marginal     -> enumeration errors or failed tests pop as FAIL
"""
import os, sys, time, glob, re, subprocess, threading

os.environ.setdefault("DISPLAY", ":1")
os.environ.setdefault("XDG_RUNTIME_DIR", "/run/user/1000")
os.environ.setdefault("DBUS_SESSION_BUS_ADDRESS", "unix:path=/run/user/1000/bus")

LOG = os.path.expanduser("~/datacablewidget.log")
POLL = 0.4

# devices present at startup are the laptop's internals — ignore them
BASELINE = set()


def log(msg):
    line = f"[{time.strftime('%H:%M:%S')}] {msg}"
    print(line, flush=True)
    try:
        with open(LOG, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass


def popup(text, title="DataCablewidget", seconds=25):
    def run():
        try:
            p = subprocess.Popen(
                ["zenity", "--info", "--title=" + title, "--width=620",
                 "--text=" + text],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            time.sleep(seconds)
            if p.poll() is None:
                p.terminate()
        except Exception as e:
            log(f"popup failed: {e}")
    threading.Thread(target=run, daemon=True).start()


def sh(cmd, timeout=40):
    try:
        return subprocess.run(cmd, shell=True, capture_output=True,
                              text=True, timeout=timeout).stdout
    except Exception:
        return ""


def scan():
    return set(d for d in os.listdir("/sys/bus/usb/devices")
               if re.match(r"^\d+-\d", d))


def sysfs(busid, key):
    try:
        with open(f"/sys/bus/usb/devices/{busid}/{key}") as f:
            return f.read().strip()
    except OSError:
        return ""


def find_tty(busid):
    for tty in sorted(glob.glob("/dev/ttyACM*") + glob.glob("/dev/ttyUSB*")):
        try:
            if busid in os.path.realpath(tty):
                return tty
        except OSError:
            pass
    return None


def enumerate_device(busid):
    """Full device + capability enumeration. Returns (report_text, tty)."""
    vid = sysfs(busid, "idVendor")
    pid = sysfs(busid, "idProduct")
    prod = sysfs(busid, "product")
    manuf = sysfs(busid, "manufacturer")
    speed = sysfs(busid, "speed")
    tty = find_tty(busid)

    spd = {"480": "480M high-speed", "12": "12M full-speed",
           "1.5": "1.5M low-speed"}.get(speed, f"{speed}M")

    lines = [f"<b>{prod or 'USB device'}</b>  ({manuf or 'unknown vendor'})",
             f"VID:PID  {vid}:{pid}    port  {busid}",
             f"USB speed  {spd}",
             f"serial     {tty or 'none'}"]

    # interfaces + driver from lsusb
    bus, dev = busid.split("-")
    v = sh(f"lsusb -s {bus}:{dev} -v 2>/dev/null")
    for m in re.finditer(r"Interface (\d+:\d+).*?bInterfaceClass\s+\d+\s+(.+)", v):
        lines.append(f"iface      {m.group(1)}  {m.group(2).strip()}")
    t = sh("lsusb -t 2>/dev/null")
    for line in t.splitlines():
        if busid in line:
            m = re.search(r"Driver=(\S+)", line)
            if m:
                lines.append(f"driver     {m.group(1)}")
    return "\n".join(lines), tty


def esptool_test(tty):
    """Chip capability enumeration via esptool."""
    out = sh(f"esptool --port {tty} --before default_reset chip_id 2>&1", timeout=60)
    if "Chip is" not in out:
        return None, out
    chip = re.search(r"Chip is (.+)", out)
    feats = re.search(r"Features: (.+)", out)
    mac = re.search(r"MAC: (\S+)", out)
    flash = sh(f"esptool --port {tty} flash_id 2>&1", timeout=60)
    fsize = re.search(r"Detected flash size: (.+)", flash)
    lines = []
    if chip:
        lines.append(f"chip       {chip.group(1)}")
    if feats:
        lines.append(f"features   {feats.group(1)}")
    if fsize:
        lines.append(f"flash      {fsize.group(1)}")
    if mac:
        lines.append(f"MAC        {mac.group(1)}")
    return "\n".join(lines), out


def serial_speed_test(tty, seconds=3):
    """Reset the board, capture serial output, measure throughput."""
    try:
        import serial
    except ImportError:
        return "serial     pyserial not installed — skipped"
    try:
        s = serial.Serial(tty, 115200, timeout=0.1)
        s.setDTR(False)
        s.setRTS(True)
        time.sleep(0.1)
        s.setRTS(False)
        t0 = time.time()
        n = 0
        while time.time() - t0 < seconds:
            n += len(s.read(4096))
        s.close()
        rate = n / seconds
        if n == 0:
            return f"serial     0 bytes in {seconds}s — no output (idle firmware or dead data lines)"
        return f"serial     {n} bytes in {seconds}s ({rate:.0f} B/s) — data lines OK"
    except Exception as e:
        return f"serial     FAIL: {e}"


def handle_connect(busid):
    log(f"CONNECT {busid}")
    report, tty = enumerate_device(busid)
    text = report

    # ESP32-family? (Espressif native USB, CP210x, CH340) run chip enumeration
    vid = sysfs(busid, "idVendor").lower()
    if vid in ("303a", "10c4", "1a86") and tty:
        chip, raw = esptool_test(tty)
        if chip:
            text += "\n" + chip
        else:
            text += "\nesptool    FAIL — chip did not respond (marginal cable?)"
            log(f"  esptool failed on {tty}")

    if tty:
        text += "\n" + serial_speed_test(tty)

    popup(text)
    log("  " + text.replace("\n", " | "))


def watch_kernel_errors():
    """Surface enumeration failures (descriptor read errors = bad cable)."""
    p = subprocess.Popen(
        ["journalctl", "-k", "-f", "-n", "0", "--no-pager"],
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    for line in p.stdout:
        if re.search(r"error (-\d+)|device descriptor read|cannot enable|overflow", line):
            log(f"KERNEL {line.strip()}")
            if "error" in line or "descriptor" in line:
                popup(f"<b>USB enumeration problem</b>\n\n{line.strip()}\n\n"
                      "Likely a bad/marginal cable or power issue.",
                      title="DataCablewidget FAIL")


def main():
    BASELINE.update(scan())
    log(f"DataCablewidget up. Baseline (ignored): {sorted(BASELINE)}")
    log("Plug a cable into the ESP32CAN board — a widget will pop with device info + tests.")
    popup("DataCablewidget is running.\n\nPlug a cable into the ESP32CAN board.\n"
          "A widget will pop with device enumeration + speed tests.\n\n"
          "Nothing pops = charge-only cable or bad connection.",
          title="DataCablewidget", seconds=15)

    threading.Thread(target=watch_kernel_errors, daemon=True).start()

    seen = set(BASELINE)
    while True:
        now = scan()
        for busid in sorted(now - seen):
            handle_connect(busid)
        for busid in sorted(seen - now):
            if busid not in BASELINE:
                log(f"DISCONNECT {busid}")
                popup(f"<b>Cable pulled</b>\n\nport {busid} went away.",
                      title="DataCablewidget", seconds=8)
        seen = now
        time.sleep(POLL)


if __name__ == "__main__":
    main()