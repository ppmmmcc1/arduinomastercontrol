# Arduino Master Servo Control

Control up to **8 potentiometer-driven servos** from a PC app. Turn a pot, the servo
follows. Set soft angle limits so a servo can't drive into a hard stop, pick which pins
each servo and pot use from dropdowns, add or remove axes on the fly, and save the whole
setup to the Arduino's EEPROM so it keeps working with no PC attached.

Built for a 4-axis robot arm using MG90S servos, but nothing is hardcoded to that.

---

## What's in here

| File | What it is |
|---|---|
| `Master Servo Control.pyw` | **Double-click this.** One-click launcher — checks dependencies, opens the app, connects. |
| `arduino app.py` | The app itself. |
| `pot_servo_control/pot_servo_control.ino` | Arduino firmware. Upload this to the board. |
| `requirements.txt` | The single Python dependency. |

---

## Setup — do this once

You need **two** things installed: Python (for the app) and the Arduino IDE (to flash
the board). Then upload the firmware.

### 1. Install Python

Download from [python.org/downloads](https://www.python.org/downloads/) — 3.8 or newer.

> **On the installer's first screen, tick "Add python.exe to PATH".**
> It's easy to miss and everything else fails without it. If you forget, re-run the
> installer and choose Modify.

### 2. Get this code

Either download the ZIP from the green **Code** button on GitHub and extract it, or:

```bash
git clone https://github.com/ppmmmcc1/arduinomastercontrol.git
```

Keep all the files together in one folder — the launcher finds the app by looking next
to itself, so it works from anywhere (Desktop, USB stick, Documents) as long as the
folder stays intact.

### 3. Install the Arduino IDE and flash the board

Download from [arduino.cc/en/software](https://www.arduino.cc/en/software).

1. Plug the Arduino in with a USB cable.
2. Open `pot_servo_control/pot_servo_control.ino`.
3. **Tools → Board** → your board (Arduino Nano or Arduino Uno).
4. **Tools → Port** → the COM port that appeared when you plugged it in.
5. Click **Upload** (→).

**If you get `not in sync` on a Nano:** set **Tools → Processor → ATmega328P (Old
Bootloader)** and upload again. Most cheap Nano clones need this. It's harmless to try
both — a wrong guess just fails without writing anything.

The Servo library it needs is bundled with the IDE, so there's nothing else to install.

### 4. Run the app

Double-click **`Master Servo Control.pyw`**.

The first time, it'll offer to install `pyserial` — say yes, it takes a few seconds and
only happens once. Then the app opens and connects automatically if there's exactly one
board plugged in.

That's it. You should see a card per servo with a live angle dial.

> Want a Desktop shortcut? Right-click `Master Servo Control.pyw` → **Send to → Desktop
> (create shortcut)**.

---

## Wiring

| | Where it goes |
|---|---|
| **Pot** wiper (middle leg) | Any analog pin, `A0`–`A5` (`A6`/`A7` on a Nano only) |
| **Pot** outer legs | 5V and GND — either way round |
| **Servo** signal (orange) | Any digital pin, `D2`–`D13` |
| **Servo** power (red/brown) | **A separate 5V supply — not the Arduino.** See below. |

Defaults are `A0→D3`, `A1→D5`, `A2→D6`, `A3→D9`. You can change any of it from the
dropdowns in the app; you don't have to rewire to match.

`D0` and `D1` aren't offered — they're the USB serial lines, and a servo on either one
kills the connection to the app.

If a servo runs **backwards**, swap that pot's two outer wires.

### ⚠️ Servo power — the thing that will waste your afternoon

**Do not run the servos off the Arduino's 5V pin.**

An MG90S pulls around 700 mA when it stalls, and several stall together the moment the
arm hits the table. The Arduino's onboard regulator can't supply that, so the 5V rail
collapses and the board **resets mid-move**. It looks exactly like a random crash or a
bad USB cable, and you will go looking for a software bug that isn't there.

Use a separate 5V supply — a 2 A+ USB charger, a BEC, or 4×AA — for the servos' red
wires, and **connect its ground to the Arduino's ground**. That shared ground isn't
optional: without it the servos have no reference for the signal pulses and twitch at
random. Only the orange signal wires go to the Arduino.

---

## Using it

- **Angle dial** — live position, with the allowed range in blue and the limits marked
  in orange.
- **Pot / Servo pin dropdowns** — reassign pins live. The board applies it immediately.
- **Min / Max** — type a value and press **Enter**, or just click away. **Esc** cancels.
  Values outside the servo's range are refused and the field snaps back.
- **Detach** — cuts the signal so the servo goes limp. Useful when one is buzzing or
  fighting a jammed linkage. **It is not a brake — anything it was holding up will drop.**
- **Delete** — removes that servo. The ones after it move up a number.
- **+ Add servo** — adds an axis on the first free pins, up to 8.
- **Save to Arduino** — writes the setup to EEPROM so the board keeps it after a power
  cycle, with or without a PC attached.

### How it thinks

**The Arduino is the source of truth, not the app.** On connect, the app asks the board
what it has and draws that. Every edit is a command, and the screen only updates when
the board confirms it.

So if a value "snaps back", that's not a glitch — the board rejected it and said why in
the status bar at the bottom. What you see always matches what the hardware is actually
doing, which matters when the hardware has servos bolted to it.

---

## Troubleshooting

**App opens but shows "waiting for data" / no servo cards**
The board has different firmware on it. Re-upload `pot_servo_control.ino` — the app and
firmware talk at 115200 baud, and older sketches used 9600.

**`Access is denied` when uploading from the Arduino IDE**
The app is holding the COM port. **Disconnect in the app (or close it) before
uploading.** This one catches everyone.

**"No data from the board for 3s"**
Almost always the servos browning out the board — see the power section above.

**Angles drift and jitter with nothing connected**
Normal. Unwired analog pins float and read noise. Wire a pot and that channel goes solid.

**No serial ports found**
Check the USB cable — some are charge-only with no data lines. On a CH340 clone you may
need the [CH340 driver](https://www.wch-ic.cn/downloads/CH341SER_EXE.html).

**`python` isn't recognised / launcher does nothing**
Python isn't on PATH. Re-run the Python installer, choose **Modify**, and tick
"Add python.exe to PATH".

---

## Notes

- Tested on Arduino Nano (CH340 clone) and compiles clean for Uno. ~26% flash, 18% RAM.
- Windows-focused instructions, but the app is plain Python + Tkinter and runs on
  macOS/Linux too — the port is `/dev/ttyUSB0` or `/dev/ttyACM0` there.
- Set `ANIMATIONS = False` at the top of `arduino app.py` to disable all UI motion.
