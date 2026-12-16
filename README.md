# DataCablewidget

USB cable tester for ESP32 boards. Sits on a Linux box (currently 3541pop),
watches the USB bus, and pops a widget with full device info every time a
cable is plugged in.

## What it does

On every USB connect:

- **Enumerates the device** — VID:PID, product, manufacturer, negotiated USB
  speed (480M/12M/1.5M), interfaces, kernel driver, serial port
- **Chip capabilities** — if it's ESP32-family (Espressif/CP210x/CH340), runs
  esptool: chip model, revision, features (WiFi/BLE), flash size, MAC
- **Speed test** — resets the board over DTR/RTS, captures serial output for
  3s, reports bytes/sec. Bytes flowing = data lines work.
- Pops a zenity widget with all of it, logs everything to
  `~/datacablewidget.log`

On disconnect: logs + popup that the cable was pulled.

Kernel enumeration errors (descriptor read failures etc.) pop as FAIL —
the marginal-cable signal.

## Cable verdicts

- **Nothing pops** → charge-only cable or bad connection. That IS the result.
- **Widget with chip info + bytes flowing** → cable is a real data cable, board works.
- **FAIL popups** → cable/board is marginal.

## Usage

```
python3 datacablewidget.py
```

Needs: python3, pyserial, esptool (optional, for chip enumeration),
zenity (popups), running on a machine with a display.

## Why

Testing a pile of USB cables against an ESP32CAN board by hand is slow.
This makes each plug-in self-documenting: plug, read the popup, move on.