# DataCablewidget - agent rules

Scope: this folder only. Source of truth: this repo on pop-os, `/home/a/DataCablewidget`.

## What this is
A compact desktop widget (llmWidget style: dark, monospace, stays on top) that runs on the laptop 3541pop and tests USB cables. Plug a cable in and the fields fill in by themselves: device, VID:PID and USB speed, tty, read-only esptool probe (chip, features, flash, MAC), serial throughput, and a verdict (data cable / charge-only or bad / FAIL). No popups: David rejected them. No flashing: probe only.

| Path | Role |
|---|---|
| `datacablewidget.py` | the whole widget (GTK3 + pyserial + esptool) |
| `README.md` | fields, verdicts, controls |
| 3541pop:`/home/a/datacablewidget.py` | deployed copy (scp from here) |
| 3541pop:`/home/a/datacablewidget.log` | event log: CONNECT, PROBE, SERIAL, placed at |
| 3541pop:`~/.config/datacablewidget.json` | settings incl. saved `pos` |

## Finish line
On 3541pop the widget sits top-left by default, can be dragged, stays on top, and fills in its fields when a cable is plugged in. When all four are verified, commit, report, and stop.

## Target facts (3541pop)
- Desktop is COSMIC. The widget runs on Xwayland, `DISPLAY=:1`.
- Its X11 window manager ("Smithay X WM") ignores move requests on managed windows. Placement and drag work only because the window is override-redirect (set at realize, before map).
- Verify placement on the real window: `DISPLAY=:1 xwininfo -root -tree | grep -i datacable`, then `xwininfo -id <id>` and check "Absolute upper-left" and "Override Redirect State: yes".
- A saved `pos` in the config overrides the top-left default. If placement looks wrong, check the config before changing code.
- Debian's esptool lacks its stub files: use `--no-stub` for probes.
- SSH from pop-os: `ssh -o BatchMode=yes 3541pop '...'`. Launch detached: `setsid nohup python3 /home/a/datacablewidget.py </dev/null >/home/a/datacablewidget.log 2>&1 & disown`.

## Deploy and verify
1. Back up first: `cp datacablewidget.py datacablewidget.py.bak-<date>-<tag>`.
2. `python3 -m py_compile datacablewidget.py`.
3. Stop the old instance by exact PID: `ps -eo pid,args | grep '[p]ython3 /home/a/datacablewidget.py'`, then `kill <pid>`. Never `pkill -f`/`pgrep -f` a pattern that also appears in your own SSH command line; it kills your session.
4. scp, relaunch, confirm exactly one instance is running.
5. Verify on the deployed widget: xwininfo position and override-redirect, the "placed at" log line, a real cable plug-in (CONNECT/PROBE/SERIAL in the log), and a drag (David drags it, or the saved `pos` changes).
6. Commit each working version (v2.x) and push to origin.

## Working rules
- One hypothesis per step; change one thing, then check the result.
- Check docs, man pages or headers before guessing struct layouts, offsets or API details.
- A standalone test script is not proof. Test the deployed widget itself.
- Don't install packages or study other widgets' backends unless that is the actual fix.
- Keep reasoning short and act. Don't deliberate over command-guard wording; use the documented form.
- If the same step fails twice, stop and report to David.
- When David says stop, stop. Report the state and wait.
- Keep the UI compact: no debug log lines for routine events (press/release), no redundant elements.
- Never read files under ~/.hermes/cache/pruned/; re-read the original project file instead. Read only the line ranges you need, and don't re-read an unchanged file.
- Plain, short reports: what changed, the evidence (xwininfo / log lines), commit id.
