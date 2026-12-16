# DataCablewidget

USB cable tester for ESP32 boards, as a persistent desktop widget (llmWidget
style: dark, monospace, sticks on top). Sits on the machine (currently
3541pop), watches the USB bus, and populates its fields every time a cable
is plugged in. No popups, no clicking — plug cables, read the widget.

## Fields

- **device** — product name + manufacturer
- **usb** — VID:PID, port, negotiated USB speed (480M/12M/1.5M), kernel driver
- **serial** — the tty the cable exposed
- **chip / caps / flash / mac** — esptool chip enumeration (ESP32-family
  boards only): chip model + revision, features (WiFi/BLE), flash size, MAC
- **test** — serial throughput test: resets the board over DTR/RTS, captures
  serial output for a few seconds, reports bytes/sec. Bytes flowing = data
  lines work.
- **event** — last connect/disconnect/error line

## Cable verdicts

- **Nothing changes** → charge-only cable or bad connection. That IS the verdict.
- **Green status + chip info + "data lines OK"** → real data cable, board works.
- **Red FAIL** → kernel enumeration errors or esptool/serial failure — marginal cable.

## Controls

- Drag anywhere to move (position persists)
- Right-click or **✕** — terminate
- **⚙** — settings: serial test duration, baud, esptool on/off
  (saved to `~/.config/datacablewidget.json`)

Events log to `~/datacablewidget.log`.

## Usage

```
python3 datacablewidget.py
```

Needs: python3 + pygobject (GTK3), pyserial, esptool (optional), a display.

## Why

Testing a pile of USB cables against an ESP32CAN board by hand is slow.
This makes each plug-in self-documenting: plug, read the widget, move on.