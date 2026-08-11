"""
Master Servo Control  -  PC front end for pot_servo_control.ino

Drives any number of pot-controlled servos (up to 8) on an Arduino Uno/Nano.
For each servo you can pick which analog pin its potentiometer is on and which
digital pin the servo signal goes to, watch the angle live on a dial, set soft
min/max limits, detach it, or delete it. "Add servo" appends another axis.

Setup:
    pip install pyserial

Run:
    python "arduino app.py"

Then pick the Arduino's COM port (e.g. COM5 on Windows, /dev/ttyUSB0 or
/dev/ttyACM0 on Linux/Mac) and click Connect.

---------------------------------------------------------------------------
THE ARDUINO IS THE SOURCE OF TRUTH.

This app does not keep its own idea of the setup. On connect it asks the board
what it has ("?") and draws that. Every edit is sent as a command, and the
screen only changes when the board reports the change back.

That is why an illegal edit appears to "snap back": the board rejected it, said
why in the status bar, and carried on reporting the old value. What you see is
always what the hardware is actually doing - which matters, because the hardware
is the thing with servos bolted to it.

The setup lives in the Arduino's EEPROM once you press Save, so the board keeps
working the same way with no PC attached.

---------------------------------------------------------------------------
ABOUT THE INTERFACE

Everything here is drawn on a Canvas rather than assembled from stock Tk
widgets, because stock Tk cannot be talked out of looking like 1995 - the
bevels, the grey, and the system fonts are baked in.

The animation follows a few rules worth stating, because the temptation with a
tween engine is to use it everywhere:

  * Nothing animates that you do many times an hour. Typing a limit and pressing
    Enter applies instantly. An animated confirmation there would just be a
    delay you have to sit through, several hundred times an evening.

  * Things that ENTER use ease-out, so they start fast. Ease-in on an element
    appearing feels sluggish exactly when you are watching hardest.

  * Exits are faster than entries. Leaving should feel like getting out of the
    way, not a performance.

  * Everything is under 300ms. Cards stagger in at 60ms apart; past about 80ms
    a list starts to feel like it is loading rather than arriving.

  * The needle is eased toward the reported angle rather than snapped to it.
    This is the one place the smoothing is about DATA, not decoration: readings
    land every 60ms and a hard jump between them reads as jitter. The lag is
    ~100ms, far below what you can see when turning a pot by hand.

Set ANIMATIONS = False below to turn all of it off. Motion-sensitivity is a real
accessibility need, and the app is fully usable without any of this.
"""

import math
import queue
import sys
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import messagebox

import serial
import serial.tools.list_ports

# Must match pot_servo_control.ino. The old single-servo sketch used 9600; four
# or more channels do not fit in that, so both sides moved up together.
BAUD_RATE = 115200

MAX_CHANNELS = 8

ANIMATIONS = True

# Pot pins are analog channels. A0-A5 exist on every board; A6/A7 are Nano-only
# (on an Uno those pins do not physically exist and the reading is meaningless).
POT_PINS = [(0, "A0"), (1, "A1"), (2, "A2"), (3, "A3"), (4, "A4"), (5, "A5"),
            (6, "A6"), (7, "A7")]

# D0 and D1 are the USB serial RX/TX lines. A servo on either one kills the link
# to this app, so they are not offered at all. D13 has the onboard LED wired to
# it - harmless for a servo, but it makes the LED flicker.
SERVO_PINS = [(p, f"D{p}") for p in range(2, 14)]

POT_LABEL = dict(POT_PINS)
SERVO_LABEL = dict(SERVO_PINS)
POT_VALUE = {label: value for value, label in POT_PINS}
SERVO_VALUE = {label: value for value, label in SERVO_PINS}

POT_NOTE = {6: "Nano only", 7: "Nano only"}
SERVO_NOTE = {13: "onboard LED"}

# After the user changes a dropdown, ignore telemetry for it briefly. Without
# this, a status line already in flight when the click happened snaps the
# dropdown back for a frame before the real answer arrives.
ECHO_GUARD_S = 0.4


class C:
    """Palette. Dark, flat, low-chroma - the readings are the only thing that
    should be bright."""
    bg = "#0e1013"
    surface = "#16191e"
    surface_hi = "#1c212a"
    line = "#262b33"
    line_hi = "#333a45"
    text = "#e6e9ee"
    dim = "#8a929e"
    dimmer = "#586170"
    accent = "#4c8dff"
    accent_dim = "#24406f"
    good = "#34d399"
    warn = "#fbbf24"
    bad = "#f87171"
    track = "#232830"


# ------------------------------------------------------------------- easing
#
# GSAP's power curves, which are just t^n. power2.out is the workhorse: fast
# start, soft landing, no overshoot. There is deliberately no ease-in here -
# for UI it delays the first frames, which is the opposite of responsive.

def ease_out2(t):
    return 1 - (1 - t) ** 2


def ease_out3(t):
    return 1 - (1 - t) ** 3


def ease_in_out2(t):
    return 2 * t * t if t < 0.5 else 1 - (-2 * t + 2) ** 2 / 2


class Ticker:
    """One ~60fps loop driving every animation in the app.

    A timer per animation would mean dozens of independent Tk callbacks fighting
    for the event loop. One loop steps them all, then redraws each dirty widget
    exactly once - so a card whose angle, needle and hover all changed in the
    same frame is still only redrawn once.
    """

    def __init__(self, root):
        self.root = root
        self.values = []
        self.dirty = set()
        self._running = False

    def add(self, value):
        if value not in self.values:
            self.values.append(value)
        if not self._running:
            self._running = True
            self.root.after(16, self._tick)

    def _tick(self):
        now = time.monotonic()
        for value in list(self.values):
            if not value.step(now):
                try:
                    self.values.remove(value)
                except ValueError:
                    pass
        for redraw in list(self.dirty):
            try:
                redraw()
            except tk.TclError:
                pass            # widget was destroyed mid-animation
        self.dirty.clear()
        if self.values:
            self.root.after(16, self._tick)
        else:
            self._running = False


class Animated:
    """A float that moves to its target over time.

    Retargeting mid-flight starts from wherever it is now rather than restarting
    - the same reason Emil prefers CSS transitions over keyframes. Grab a card
    while it is fading in and it does not jump back to transparent.
    """

    def __init__(self, ticker, value, on_change=None):
        self.ticker = ticker
        self.value = float(value)
        self.on_change = on_change
        self._from = self.value
        self._to = self.value
        self._start = 0.0
        self._dur = 0.0
        self._ease = ease_out2

    def set(self, value):
        self.value = self._from = self._to = float(value)
        self._dur = 0.0
        self._mark()

    def to(self, target, duration=0.22, ease=ease_out2):
        target = float(target)
        if not ANIMATIONS or duration <= 0:
            self.set(target)
            return
        if abs(target - self.value) < 0.001:
            self._to = target
            return
        self._from = self.value
        self._to = target
        self._start = time.monotonic()
        self._dur = duration
        self._ease = ease
        self.ticker.add(self)

    def step(self, now):
        if self._dur <= 0:
            return False
        t = (now - self._start) / self._dur
        if t >= 1:
            self.value = self._to
            self._dur = 0.0
            self._mark()
            return False
        self.value = self._from + (self._to - self._from) * self._ease(t)
        self._mark()
        return True

    def _mark(self):
        if self.on_change:
            self.ticker.dirty.add(self.on_change)


def mix(a, b, t):
    """Blend two #rrggbb colours. Used for hover and state fades."""
    t = max(0.0, min(1.0, t))
    return "#" + "".join(
        f"{round(int(a[i:i + 2], 16) + (int(b[i:i + 2], 16) - int(a[i:i + 2], 16)) * t):02x}"
        for i in (1, 3, 5))


def round_rect(canvas, x1, y1, x2, y2, r, **kw):
    """Canvas has no rounded rectangle. A smoothed polygon is the usual trick and
    is good enough at these radii."""
    r = min(r, abs(x2 - x1) / 2, abs(y2 - y1) / 2)
    pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r, x2, y2 - r, x2, y2,
           x2 - r, y2, x1 + r, y2, x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
    return canvas.create_polygon(pts, smooth=True, **kw)


class Fonts:
    ready = False

    @classmethod
    def init(cls, root):
        if cls.ready:
            return
        family = "Segoe UI"
        available = set(tkfont.families(root))
        for candidate in ("Segoe UI Variable Text", "Segoe UI", "Inter", "Helvetica Neue"):
            if candidate in available:
                family = candidate
                break
        mono = "Consolas"
        for candidate in ("Cascadia Mono", "JetBrains Mono", "Consolas"):
            if candidate in available:
                mono = candidate
                break

        cls.h1 = tkfont.Font(family=family, size=11, weight="bold")
        cls.body = tkfont.Font(family=family, size=9)
        cls.small = tkfont.Font(family=family, size=8)
        cls.tiny = tkfont.Font(family=family, size=7)
        cls.num = tkfont.Font(family=mono, size=24, weight="bold")
        cls.mono = tkfont.Font(family=mono, size=8)
        cls.badge = tkfont.Font(family=mono, size=9, weight="bold")
        cls.ready = True


class Popup:
    """A borderless floating list. Used for both dropdowns and the overflow menu.

    Fades in over 140ms - long enough to read as deliberate, short enough that it
    never gets in the way of a second click.
    """

    open_popup = None

    def __init__(self, app, x, y, items, on_pick, width=150, current=None):
        Popup.close_any()
        Popup.open_popup = self

        self.app = app
        self.items = items                 # (label, note, value, enabled)
        self.on_pick = on_pick
        self.row_h = 26
        pad = 5
        height = len(items) * self.row_h + pad * 2

        self.win = tk.Toplevel(app.root)
        self.win.overrideredirect(True)
        self.win.configure(bg=C.line_hi)
        self.win.attributes("-topmost", True)

        screen_h = app.root.winfo_screenheight()
        if y + height > screen_h - 20:
            y = max(10, y - height - 30)
        self.win.geometry(f"{width}x{height}+{int(x)}+{int(y)}")

        self.canvas = tk.Canvas(self.win, width=width, height=height, bg=C.surface_hi,
                                highlightthickness=1, highlightbackground=C.line_hi, bd=0)
        self.canvas.pack(fill="both", expand=True)

        self.hover = -1
        self.width = width
        self.pad = pad
        self.current = current
        self._draw()

        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", lambda e: self._set_hover(-1))
        self.canvas.bind("<Button-1>", self._on_click)
        self.win.bind("<Escape>", lambda e: Popup.close_any())
        self.win.bind("<FocusOut>", lambda e: Popup.close_any())
        self.win.focus_force()

        if ANIMATIONS:
            self.win.attributes("-alpha", 0.0)
            self._fade(0.0)

    def _fade(self, t):
        if not self.win.winfo_exists():
            return
        t = min(1.0, t + 0.14)
        try:
            self.win.attributes("-alpha", ease_out2(t))
        except tk.TclError:
            return
        if t < 1.0:
            self.win.after(16, lambda: self._fade(t))

    def _draw(self):
        self.canvas.delete("all")
        for i, (label, note, _value, enabled) in enumerate(self.items):
            y = self.pad + i * self.row_h
            if i == self.hover and enabled:
                round_rect(self.canvas, 3, y + 1, self.width - 3, y + self.row_h - 1, 5,
                           fill=C.accent_dim, outline="")
            colour = C.text if enabled else C.dimmer
            if label == self.current:
                colour = C.accent
            self.canvas.create_text(13, y + self.row_h / 2, text=label, anchor="w",
                                    fill=colour, font=Fonts.body)
            if note:
                self.canvas.create_text(self.width - 12, y + self.row_h / 2, text=note,
                                        anchor="e", fill=C.dimmer, font=Fonts.tiny)

    def _row_at(self, y):
        i = int((y - self.pad) // self.row_h)
        return i if 0 <= i < len(self.items) else -1

    def _set_hover(self, i):
        if i != self.hover:
            self.hover = i
            self._draw()

    def _on_motion(self, event):
        self._set_hover(self._row_at(event.y))

    def _on_click(self, event):
        i = self._row_at(event.y)
        if i < 0 or not self.items[i][3]:
            return
        value = self.items[i][2]
        Popup.close_any()
        self.on_pick(value)

    @classmethod
    def close_any(cls):
        popup = cls.open_popup
        cls.open_popup = None
        if popup is not None:
            try:
                popup.win.destroy()
            except tk.TclError:
                pass


class Hit:
    """A clickable region drawn on a canvas.

    Not a Tk widget: a rectangle, a redraw callback and a command. Hover and
    press are animated floats the owner reads when it redraws, which is what
    lets a button dim, lift and press without a single stock widget involved.
    """

    def __init__(self, owner, name, command, enabled=True):
        self.owner = owner
        self.name = name
        self.command = command
        self.enabled = enabled
        self.box = (0, 0, 0, 0)
        self.hover = Animated(owner.ticker, 0.0, owner.redraw)
        self.press = Animated(owner.ticker, 0.0, owner.redraw)

    def contains(self, x, y):
        x1, y1, x2, y2 = self.box
        return x1 <= x <= x2 and y1 <= y <= y2

    def set_enabled(self, value):
        value = bool(value)
        if value != self.enabled:
            self.enabled = value
            if not value:
                self.hover.set(0.0)
                self.press.set(0.0)
            self.owner.redraw()


class CanvasPanel:
    """Base for anything drawn on its own canvas: routes pointer events to Hits
    and gives subclasses a redraw() that coalesces."""

    def __init__(self, app, parent, height, bg=None):
        self.app = app
        self.ticker = app.ticker
        self.hits = []
        self.active = None
        self.canvas = tk.Canvas(parent, height=height, bg=bg or C.bg,
                                highlightthickness=0, bd=0)
        self.canvas.bind("<Configure>", lambda e: self.redraw())
        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Leave>", self._on_leave)
        self.canvas.bind("<Button-1>", self._on_press)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)

    def hit(self, name, command, enabled=True):
        h = Hit(self, name, command, enabled)
        self.hits.append(h)
        return h

    def find(self, name):
        return next((h for h in self.hits if h.name == name), None)

    def _on_motion(self, event):
        cursor = ""
        for h in self.hits:
            inside = h.enabled and h.contains(event.x, event.y)
            # 120ms: hover happens constantly, so it has to be quick enough to
            # feel like a response rather than a transition you wait out.
            h.hover.to(1.0 if inside else 0.0, 0.12)
            if inside:
                cursor = "hand2"
        try:
            self.canvas.config(cursor=cursor)
        except tk.TclError:
            pass

    def _on_leave(self, _event):
        for h in self.hits:
            h.hover.to(0.0, 0.12)

    def _on_press(self, event):
        self.canvas.focus_set()
        for h in self.hits:
            if h.enabled and h.contains(event.x, event.y):
                self.active = h
                h.press.to(1.0, 0.09)
                return
        self.active = None

    def _on_release(self, event):
        h = self.active
        self.active = None
        if h is None:
            return
        h.press.to(0.0, 0.16)
        if h.enabled and h.contains(event.x, event.y) and h.command:
            h.command()

    def clear(self):
        """Wipe the drawing, but NOT embedded widgets.

        canvas.delete("all") also deletes the canvas items that host real Tk
        widgets, which unmaps them - the text fields vanish and never come back,
        because the code that positions them still holds their now-dead item id.
        Deleting only the graphical items leaves the fields in place, keeps focus
        where it was, and keeps whatever the user was halfway through typing.
        """
        canvas = self.canvas
        for item in canvas.find_all():
            if canvas.type(item) != "window":
                canvas.delete(item)

    def redraw(self):
        raise NotImplementedError

    def destroy(self):
        self.canvas.destroy()


class Button:
    """Draw-only button. Styling lives in one place so every button in the app
    presses the same way."""

    def __init__(self, hit, label, kind="ghost"):
        self.hit = hit
        self.label = label
        self.kind = kind

    def draw(self, canvas, x, y, w, h, align="left"):
        if align == "right":
            x -= w
        elif align == "center":
            x -= w / 2
        self.hit.box = (x, y, x + w, y + h)

        hover = self.hit.hover.value
        press = self.hit.press.value
        # Press shrinks the button by 1.5px a side. scale(0.97) is the CSS
        # equivalent; at this size a couple of pixels reads the same way.
        inset = press * 1.5

        if not self.hit.enabled:
            fill, edge, fg = C.surface, C.line, C.dimmer
        elif self.kind == "primary":
            fill = mix(C.accent, "#ffffff", hover * 0.12)
            fill = mix(fill, "#000000", press * 0.16)
            edge, fg = fill, "#ffffff"
        elif self.kind == "danger":
            fill = mix(C.surface, C.bad, 0.10 + hover * 0.22)
            edge = mix(C.line, C.bad, 0.3 + hover * 0.4)
            fg = mix(C.dim, C.bad, 0.5 + hover * 0.5)
        else:
            fill = mix(C.surface, C.surface_hi, hover)
            fill = mix(fill, "#000000", press * 0.25)
            edge = mix(C.line, C.line_hi, hover)
            fg = mix(C.dim, C.text, hover)

        round_rect(canvas, x + inset, y + inset, x + w - inset, y + h - inset, 6,
                   fill=fill, outline=edge)
        canvas.create_text(x + w / 2, y + h / 2 + 0.5, text=self.label, fill=fg,
                           font=Fonts.body)
        return x


class Dropdown:
    """Pin picker. Keeps Combobox's get()/set() so the rest of the app - and the
    audit harness - talks to it the same way."""

    def __init__(self, hit, options, notes, on_pick, width=76):
        self.hit = hit
        self.options = options            # (value, label)
        self.notes = notes
        self.on_pick = on_pick
        self.width = width
        self._label = ""
        self.hit.command = self.open

    def get(self):
        return self._label

    def set(self, label):
        self._label = label
        self.hit.owner.redraw()

    def open(self):
        canvas = self.hit.owner.canvas
        x1, y1, _x2, y2 = self.hit.box
        items = [(label, self.notes.get(value, ""), label, True)
                 for value, label in self.options]
        Popup(self.hit.owner.app,
              canvas.winfo_rootx() + x1,
              canvas.winfo_rooty() + y2 + 4,
              items, self.on_pick, width=max(self.width + 60, 130),
              current=self._label)

    def draw(self, canvas, x, y, h, align="left"):
        w = self.width
        if align == "right":
            x -= w
        self.hit.box = (x, y, x + w, y + h)
        hover = self.hit.hover.value
        fill = mix(C.surface, C.surface_hi, hover)
        edge = mix(C.line, C.line_hi, hover)
        round_rect(canvas, x, y, x + w, y + h, 6, fill=fill, outline=edge)
        canvas.create_text(x + 10, y + h / 2, text=self._label, anchor="w",
                           fill=mix(C.dim, C.text, hover), font=Fonts.body)
        cx, cy = x + w - 13, y + h / 2
        canvas.create_line(cx - 3.5, cy - 1.5, cx, cy + 2, cx + 3.5, cy - 1.5,
                           fill=mix(C.dimmer, C.text, hover), width=1.4,
                           capstyle="round", joinstyle="round")
        return x


class ServoCard(CanvasPanel):
    """One servo. Everything here is drawn; the only real widgets are the three
    text fields, because Canvas has no text input and hand-rolling one would be
    a worse experience than a flat, borderless Entry."""

    HEIGHT = 152

    def __init__(self, app, parent, index):
        super().__init__(app, parent, self.HEIGHT, bg=C.bg)
        self.index = index

        self.angle = 0
        self.lo = 0
        self.hi = 180
        self.enabled = True
        self.pot = 0
        self.servo_pin = 2
        self.seen = False
        self._guard_until = 0.0

        self.anim_angle = Animated(self.ticker, 0.0, self.redraw)
        self.anim_lo = Animated(self.ticker, 0.0, self.redraw)
        self.anim_hi = Animated(self.ticker, 180.0, self.redraw)
        self.anim_live = Animated(self.ticker, 1.0, self.redraw)     # 1 held, 0 limp
        self.anim_in = Animated(self.ticker, 1.0, self.redraw)       # entry

        self.pot_combo = Dropdown(self.hit("pot", None), POT_PINS, POT_NOTE,
                                  self._pick_pot, width=72)
        self.servo_combo = Dropdown(self.hit("servo", None), SERVO_PINS, SERVO_NOTE,
                                    self._pick_servo, width=72)
        self.detach_btn = Button(self.hit("detach", self.toggle_attach), "Detach")
        self.delete_btn = Button(self.hit("delete", self.delete), "Delete", "danger")
        self.reset_btn = Button(self.hit("reset", self.send_reset), "Reset")

        self.name_entry = self._entry(120, Fonts.body, C.text)
        self.min_entry = self._entry(38, Fonts.mono, C.dim, self.send_min, lambda: self.lo)
        self.max_entry = self._entry(38, Fonts.mono, C.dim, self.send_max, lambda: self.hi)

        self.canvas.pack(fill="x", pady=3)
        self.redraw()

    def _entry(self, width, font, fg, on_commit=None, current=None):
        e = tk.Entry(self.canvas, bd=0, highlightthickness=0, relief="flat",
                     bg=C.surface, fg=fg, font=font, insertbackground=C.accent,
                     justify="left", width=6, disabledbackground=C.surface)
        e.configure(selectbackground=C.accent_dim, selectforeground=C.text)
        if on_commit:
            # Keyboard-initiated: applies instantly, no animation, no delay.
            e.bind("<Return>", lambda ev: on_commit())
            e.bind("<KP_Enter>", lambda ev: on_commit())
            # ...and on clicking away, because nobody should have to know that
            # Enter is the magic word. Blur only commits a value that actually
            # parses and actually differs, so tabbing through or clearing the
            # field by accident stays silent instead of throwing an error.
            e.bind("<FocusOut>", lambda ev: self._commit_on_blur(e, current, on_commit))
            e.bind("<Escape>", lambda ev: self._revert_entry(e, current))
        else:
            e.bind("<FocusOut>", lambda ev: self.redraw())
        e.bind("<FocusIn>", lambda ev: self.redraw())
        e._px_width = width
        return e

    def _commit_on_blur(self, entry, current, on_commit):
        raw = entry.get().strip()
        live = str(current())
        if raw and raw != live:
            on_commit()
        elif not raw:
            entry.insert(0, live)     # emptied and abandoned - put it back
        self.redraw()

    def _revert_entry(self, entry, current):
        entry.delete(0, "end")
        entry.insert(0, str(current()))
        self.canvas.focus_set()
        self.redraw()

    # ---------------------------------------------------------------- drawing

    def redraw(self):
        c = self.canvas
        if not c.winfo_exists():
            return
        self.clear()
        w = c.winfo_width() or 640
        h = self.HEIGHT

        # Entry: fade + 10px rise. ease-out so it starts fast.
        t = self.anim_in.value
        dy = (1 - t) * 10
        live = self.anim_live.value

        body = mix(C.bg, C.surface, t)
        edge = mix(C.bg, C.line, t)
        round_rect(c, 6, 6 + dy, w - 6, h - 6 + dy, 10, fill=body, outline=edge)
        if t < 0.999:
            # Nothing in reality vanishes completely, so the card never starts
            # from nothing - it starts dim and close, and arrives.
            pass

        top = 24 + dy
        # index badge
        badge = mix(C.track, C.accent_dim, live)
        round_rect(c, 20, top - 11, 48, top + 11, 6, fill=badge, outline="")
        c.create_text(34, top, text=f"{self.index + 1:02d}", fill=mix(C.dimmer, C.text, live),
                      font=Fonts.badge)

        # name field
        self._place(self.name_entry, 58, top - 10, 130, 20)

        # pin pickers, right side of the top row
        gap = 8
        x = w - 20
        self.delete_btn.draw(c, x, top - 12, 62, 24, align="right")
        x -= 62 + gap
        self.detach_btn.draw(c, x, top - 12, 62, 24, align="right")
        x -= 62 + gap * 2
        self.servo_combo.draw(c, x, top - 12, 24, align="right")
        x -= self.servo_combo.width
        c.create_text(x - 9, top, text="→", fill=C.dimmer, font=Fonts.body)
        x -= 18
        self.pot_combo.draw(c, x, top - 12, 24, align="right")

        # ---- dial
        self._draw_dial(c, 78, 96 + dy, 42, live)

        # ---- readout
        rx = 140
        ry = 74 + dy
        angle_col = mix(C.dimmer, C.text, live)
        c.create_text(rx, ry, text=f"{self.angle}", anchor="w", fill=angle_col,
                      font=Fonts.num)
        offset = Fonts.num.measure(f"{self.angle}")
        c.create_text(rx + offset + 2, ry - 6, text="°", anchor="w",
                      fill=mix(C.dimmer, C.dim, live), font=Fonts.h1)

        state = (f"{POT_LABEL.get(self.pot, '?')} → {SERVO_LABEL.get(self.servo_pin, '?')}"
                 if self.seen else "waiting for data")
        c.create_text(rx, ry + 24, text=state, anchor="w", fill=C.dimmer, font=Fonts.small)
        if not self.enabled and self.seen:
            width_px = Fonts.small.measure(state)
            c.create_text(rx + width_px + 12, ry + 24, text="DETACHED", anchor="w",
                          fill=C.warn, font=Fonts.tiny)

        # ---- travel bar: the whole 0-180 sweep with the allowed band on top
        bx, by, bw = rx, ry + 44, w - rx - 210
        bw = max(bw, 120)
        c.create_line(bx, by, bx + bw, by, fill=C.track, width=4, capstyle="round")
        lo_x = bx + (self.anim_lo.value / 180) * bw
        hi_x = bx + (self.anim_hi.value / 180) * bw
        c.create_line(lo_x, by, hi_x, by, width=4, capstyle="round",
                      fill=mix(C.dimmer, C.accent, live))
        px = bx + (self.anim_angle.value / 180) * bw
        c.create_oval(px - 4, by - 4, px + 4, by + 4,
                      fill=mix(C.dim, "#ffffff", live), outline=C.surface, width=2)

        # ---- limit fields
        fx = w - 196
        c.create_text(fx, by, text="MIN", anchor="w", fill=C.dimmer, font=Fonts.tiny)
        self._place(self.min_entry, fx + 30, by - 10, 40, 20)
        c.create_text(fx + 84, by, text="MAX", anchor="w", fill=C.dimmer, font=Fonts.tiny)
        self._place(self.max_entry, fx + 114, by - 10, 40, 20)
        self.reset_btn.draw(c, w - 20, by - 12, 52, 24, align="right")

        for entry in (self.name_entry, self.min_entry, self.max_entry):
            self._underline(c, entry)

    def _place(self, entry, x, y, w, h):
        # Verify the item is still on the canvas rather than trusting the stored
        # id. A stale id silently positions nothing, which is how the fields went
        # missing in the first place - the widget exists, is simply never mapped,
        # and there is no error to notice.
        win = getattr(entry, "_win", None)
        if win is None or not self.canvas.find_withtag(win):
            entry._win = self.canvas.create_window(x, y, window=entry, anchor="nw",
                                                   width=w, height=h)
        else:
            self.canvas.coords(win, x, y)
            self.canvas.itemconfig(win, width=w, height=h)
        entry._box = (x, y, w, h)

    def _underline(self, c, entry):
        x, y, w, h = entry._box
        focused = entry is entry.focus_get()
        c.create_line(x, y + h + 1, x + w, y + h + 1,
                      fill=C.accent if focused else C.line_hi, width=1)

    def _draw_dial(self, c, cx, cy, r, live):
        """0-180 gauge. Grey full travel, accent band for the allowed arc, needle
        at the (eased) reported angle."""
        def point(deg, radius):
            rad = math.radians(180 - deg)
            return cx + radius * math.cos(rad), cy - radius * math.sin(rad)

        c.create_arc(cx - r, cy - r, cx + r, cy + r, start=0, extent=180,
                     style="arc", outline=C.track, width=7)

        lo, hi = self.anim_lo.value, self.anim_hi.value
        if hi > lo + 0.2:
            c.create_arc(cx - r, cy - r, cx + r, cy + r, start=180 - hi, extent=hi - lo,
                         style="arc", outline=mix(C.dimmer, C.accent, live), width=7)

        for limit in (lo, hi):
            x1, y1 = point(limit, r - 10)
            x2, y2 = point(limit, r + 6)
            c.create_line(x1, y1, x2, y2, fill=mix(C.dimmer, C.warn, live), width=2,
                          capstyle="round")

        nx, ny = point(self.anim_angle.value, r - 7)
        c.create_line(cx, cy, nx, ny, width=2.5, capstyle="round",
                      fill=mix(C.dimmer, C.text, live))
        c.create_oval(cx - 3.5, cy - 3.5, cx + 3.5, cy + 3.5,
                      fill=mix(C.dim, C.text, live), outline="")
        c.create_text(cx - r - 2, cy + 11, text="180", fill=C.dimmer, font=Fonts.tiny)
        c.create_text(cx + r + 2, cy + 11, text="0", fill=C.dimmer, font=Fonts.tiny)

    def animate_in(self, delay):
        if not ANIMATIONS:
            self.anim_in.set(1.0)
            return
        self.anim_in.set(0.0)
        # 60ms stagger: enough to read as a sequence, short enough that eight
        # cards are all present in under half a second.
        self.canvas.after(int(delay * 1000),
                          lambda: self.anim_in.to(1.0, 0.26, ease_out3))

    # -------------------------------------------------------------- telemetry

    def update_from(self, data):
        first = not self.seen
        self.angle = data["V"]
        self.lo = data["L"]
        self.hi = data["H"]
        self.enabled = bool(data["E"])
        self.pot = data["P"]
        self.servo_pin = data["S"]
        self.seen = True

        # The needle is eased toward each reading. 110ms is below the threshold
        # where you would notice lag turning a pot, and it turns 60ms sampling
        # steps into continuous motion.
        if first:
            self.anim_angle.set(self.angle)
            self.anim_lo.set(self.lo)
            self.anim_hi.set(self.hi)
        else:
            self.anim_angle.to(self.angle, 0.11, ease_out2)
            self.anim_lo.to(self.lo, 0.2)
            self.anim_hi.to(self.hi, 0.2)
        self.anim_live.to(1.0 if self.enabled else 0.0, 0.2)

        self.detach_btn.label = "Detach" if self.enabled else "Attach"

        guarded = time.monotonic() < self._guard_until
        try:
            focused = self.canvas.focus_get()
        except KeyError:
            focused = None

        if not guarded:
            want = POT_LABEL.get(self.pot)
            if want and self.pot_combo.get() != want:
                self.pot_combo.set(want)
            want = SERVO_LABEL.get(self.servo_pin)
            if want and self.servo_combo.get() != want:
                self.servo_combo.set(want)

        if focused is not self.min_entry and self.min_entry.get() != str(self.lo):
            self.min_entry.delete(0, "end")
            self.min_entry.insert(0, str(self.lo))
        if focused is not self.max_entry and self.max_entry.get() != str(self.hi):
            self.max_entry.delete(0, "end")
            self.max_entry.insert(0, str(self.hi))

        self.redraw()

    # ---------------------------------------------------------------- actions

    def _guard(self):
        self._guard_until = time.monotonic() + ECHO_GUARD_S

    def _pick_pot(self, label):
        self.pot_combo.set(label)
        self._on_pin_change()

    def _pick_servo(self, label):
        self.servo_combo.set(label)
        self._on_pin_change()

    def _revert_combos(self):
        self.pot_combo.set(POT_LABEL.get(self.pot, ""))
        self.servo_combo.set(SERVO_LABEL.get(self.servo_pin, ""))

    def _on_pin_change(self, _event=None):
        """Both dropdowns send the same command: the board takes all four fields
        at once, so a pin change carries the current limits along with it."""
        pot = POT_VALUE.get(self.pot_combo.get())
        pin = SERVO_VALUE.get(self.servo_combo.get())
        if pot is None or pin is None:
            return
        if pot == self.pot and pin == self.servo_pin:
            return

        # The board is the real guard, but catching a clash here lets us name
        # which servo you collided with instead of showing a terse ERR.
        for other in self.app.channels:
            if other is self:
                continue
            if pot == other.pot:
                self.app.set_status(
                    f"{POT_LABEL[pot]} is already used by servo {other.index + 1:02d}.",
                    error=True)
                self._revert_combos()
                return
            if pin == other.servo_pin:
                self.app.set_status(
                    f"{SERVO_LABEL[pin]} is already used by servo {other.index + 1:02d}.",
                    error=True)
                self._revert_combos()
                return

        self._guard()
        if self.app.send(f"C{self.index}:{pot},{pin},{self.lo},{self.hi}"):
            self.app.set_status(
                f"Servo {self.index + 1:02d}: {POT_LABEL[pot]} → {SERVO_LABEL[pin]}")

    def _reject(self, entry, live, message):
        """Refuse a value and put the board's real one back.

        Telemetry deliberately will not overwrite a field you are focused in, so
        without this a rejected number just sits there looking accepted while the
        board holds something else. Everywhere else in this app the screen shows
        what the hardware actually has; a rejected edit must not be the exception.
        The text is selected so retyping is one keystroke away.
        """
        self.app.set_status(message, error=True)
        entry.delete(0, "end")
        entry.insert(0, str(live))
        entry.selection_range(0, "end")
        self.redraw()

    def _entry_int(self, entry, what, live):
        raw = entry.get().strip()
        try:
            value = int(raw)
        except ValueError:
            self._reject(entry, live, f"{what} must be a whole number, not {raw!r}.")
            return None
        if not 0 <= value <= 180:
            self._reject(entry, live, f"{what} must be between 0 and 180.")
            return None
        return value

    def send_min(self):
        value = self._entry_int(self.min_entry, "Min", self.lo)
        if value is None:
            return
        if value >= self.hi:
            self._reject(self.min_entry, self.lo,
                         f"Min must be below max ({self.hi}°). Raise the max first.")
            return
        if self.app.send(f"L{self.index}:{value}"):
            self.app.set_status(f"Servo {self.index + 1:02d} min set to {value}°.")

    def send_max(self):
        value = self._entry_int(self.max_entry, "Max", self.hi)
        if value is None:
            return
        if value <= self.lo:
            self._reject(self.max_entry, self.hi,
                         f"Max must be above min ({self.lo}°). Lower the min first.")
            return
        if self.app.send(f"H{self.index}:{value}"):
            self.app.set_status(f"Servo {self.index + 1:02d} max set to {value}°.")

    def send_reset(self):
        if self.app.send(f"R{self.index}"):
            self.app.set_status(f"Servo {self.index + 1:02d} limits reset to 0-180°.")

    def toggle_attach(self):
        want = 0 if self.enabled else 1
        if self.app.send(f"E{self.index}:{want}"):
            self.app.set_status(f"Servo {self.index + 1:02d} "
                                + ("attached." if want else "detached - it is now limp."))

    def delete(self):
        if not messagebox.askyesno(
            "Delete servo",
            f"Delete servo {self.index + 1:02d}?\n\n"
            "It gets detached, and any servos numbered after it move up one.\n\n"
            "This changes the board's setup, not your wiring.",
            parent=self.app.root,
        ):
            return
        # Tell the app which one is going, so the names on the cards below can
        # shift down with the board's channels instead of being left one out.
        self.app.pending_delete = self.index
        if self.app.send(f"D{self.index}"):
            self.app.set_status(f"Deleted servo {self.index + 1:02d}.")
        else:
            self.app.pending_delete = None

    def destroy(self):
        for entry in (self.name_entry, self.min_entry, self.max_entry):
            entry.destroy()
        super().destroy()


class Header(CanvasPanel):
    HEIGHT = 66

    def __init__(self, app, parent):
        super().__init__(app, parent, self.HEIGHT, bg=C.bg)
        self.port_combo = Dropdown(self.hit("port", None), [], {}, app.pick_port, width=132)
        self.connect_btn = Button(self.hit("connect", app.toggle_connection),
                                  "Connect", "primary")
        self.refresh_btn = Button(self.hit("refresh", app.refresh_ports), "Refresh")
        self.menu_btn = Button(self.hit("menu", app.open_menu), "⋮")
        self.pulse = Animated(self.ticker, 0.0, self.redraw)
        self.canvas.pack(fill="x")

    def redraw(self):
        c = self.canvas
        if not c.winfo_exists():
            return
        self.clear()
        w = c.winfo_width() or 700
        c.create_text(20, 24, text="MASTER SERVO CONTROL", anchor="w", fill=C.text,
                      font=Fonts.h1)
        c.create_text(20, 43, text=f"{MAX_CHANNELS} channels max  ·  {BAUD_RATE} baud",
                      anchor="w", fill=C.dimmer, font=Fonts.tiny)

        x = w - 20
        self.menu_btn.draw(c, x, 21, 30, 26, align="right")
        x -= 30 + 8
        self.connect_btn.draw(c, x, 21, 84, 26, align="right")
        x -= 84 + 8
        self.refresh_btn.draw(c, x, 21, 64, 26, align="right")
        x -= 64 + 8
        self.port_combo.draw(c, x, 21, 26, align="right")
        x -= self.port_combo.width + 14

        connected = self.app.running
        colour = C.good if connected else C.dimmer
        glow = self.pulse.value
        if connected and glow > 0:
            c.create_oval(x - 5 - glow * 4, 34 - 5 - glow * 4, x + 5 + glow * 4,
                          34 + 5 + glow * 4, fill="", outline=mix(C.bg, C.good, 0.5 * (1 - glow)))
        c.create_oval(x - 4, 30, x + 4, 38, fill=colour, outline="")
        c.create_text(x - 12, 34, text="Connected" if connected else "Not connected",
                      anchor="e", fill=C.dim if connected else C.dimmer, font=Fonts.small)

        c.create_line(0, self.HEIGHT - 1, w, self.HEIGHT - 1, fill=C.line)

    def ping(self):
        """One soft ring when the link comes up. Rare event, so it can afford a
        moment of delight; anything more would be noise."""
        if not ANIMATIONS:
            return
        self.pulse.set(0.0)
        self.pulse.to(1.0, 0.5, ease_out3)


class Footer(CanvasPanel):
    HEIGHT = 76

    def __init__(self, app, parent):
        super().__init__(app, parent, self.HEIGHT, bg=C.bg)
        self.add_btn = Button(self.hit("add", app.add_servo), "+   Add servo", "primary")
        self.detach_all_btn = Button(self.hit("detach", lambda: app.all_attach(False)),
                                     "Detach all")
        self.save_btn = Button(self.hit("save", app.save_config), "Save to Arduino")
        self.status = ""
        self.status_error = False
        self.fade = Animated(self.ticker, 1.0, self.redraw)
        self.canvas.pack(fill="x", side="bottom")

    def redraw(self):
        c = self.canvas
        if not c.winfo_exists():
            return
        self.clear()
        w = c.winfo_width() or 700
        c.create_line(0, 0, w, 0, fill=C.line)
        self.add_btn.draw(c, 20, 16, 116, 30)
        self.detach_all_btn.draw(c, 144, 16, 92, 30)
        self.save_btn.draw(c, 244, 16, 120, 30)

        if self.status:
            colour = C.bad if self.status_error else C.dimmer
            colour = mix(C.bg, colour, self.fade.value)
            c.create_text(20, 60, text=self.status, anchor="w", fill=colour,
                          font=Fonts.small)

    def set_status(self, text, error=False):
        self.status = text
        self.status_error = error
        # Fades in rather than blinking. 180ms, ease-out - long enough to catch
        # the eye, short enough that a fast sequence of messages keeps up.
        self.fade.set(0.35 if ANIMATIONS else 1.0)
        self.fade.to(1.0, 0.18)
        self.redraw()


class ServoApp:
    def __init__(self, root):
        self.root = root
        self.root.title("Master Servo Control")
        self.root.geometry("760x800")
        self.root.minsize(700, 460)
        self.root.configure(bg=C.bg)

        Fonts.init(root)
        self.ticker = Ticker(root)

        self.ser = None
        self.running = False
        self.reader_thread = None
        self.rx = queue.Queue()

        self.channels = []
        self.channel_count = 0
        self.last_report = 0.0
        self._boot_probe = None
        self.pending_delete = None
        self.port = ""

        self.header = Header(self, root)
        self._build_scroll_area()
        self.footer = Footer(self, root)

        self.refresh_ports()
        self.set_connected(False)

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.bind("<Button-1>", lambda e: Popup.close_any(), add="+")
        self.root.after(40, self._drain)
        self.root.after(1000, self._watchdog)

    # ----------------------------------------------------------------- layout

    def _build_scroll_area(self):
        wrap = tk.Frame(self.root, bg=C.bg)
        wrap.pack(fill="both", expand=True)

        self.canvas = tk.Canvas(wrap, borderwidth=0, highlightthickness=0, bg=C.bg)
        self.canvas.pack(side="left", fill="both", expand=True, padx=(8, 0))

        self.scrollbar = tk.Canvas(wrap, width=10, bg=C.bg, highlightthickness=0, bd=0)
        self.scrollbar.pack(side="right", fill="y", padx=(0, 4))

        self.inner = tk.Frame(self.canvas, bg=C.bg)
        self.inner_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw")

        self.inner.bind("<Configure>", lambda e: self._sync_scroll())
        self.canvas.bind("<Configure>",
                         lambda e: (self.canvas.itemconfig(self.inner_id, width=e.width),
                                    self._sync_scroll()))
        self.canvas.bind("<MouseWheel>", self._on_wheel)

        self.empty = tk.Canvas(self.inner, height=200, bg=C.bg, highlightthickness=0, bd=0)
        self.empty_text = ""
        self.empty.bind("<Configure>", lambda e: self._draw_empty())

        # Bind on the toplevel: the pointer is nearly always over a child widget,
        # and children do not forward wheel events to the canvas underneath.
        self.root.bind_all("<MouseWheel>", self._on_wheel)
        self.root.bind_all("<Button-4>", self._on_wheel)      # X11
        self.root.bind_all("<Button-5>", self._on_wheel)

    def _draw_empty(self):
        c = self.empty
        c.delete("all")
        w = c.winfo_width() or 700
        for i, line in enumerate(self.empty_text.split("\n")):
            c.create_text(w / 2, 70 + i * 22, text=line, fill=C.dimmer if i else C.dim,
                          font=Fonts.body if i == 0 else Fonts.small)

    def set_empty(self, text):
        self.empty_text = text
        if text:
            self.empty.pack(fill="x", pady=40)
            self._draw_empty()
        else:
            self.empty.pack_forget()

    def _sync_scroll(self):
        self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        self._draw_scrollbar()

    def _draw_scrollbar(self):
        """A hairline track. Stock Tk scrollbars are the single most dated thing
        on screen, so this replaces it."""
        c = self.scrollbar
        c.delete("all")
        h = c.winfo_height() or 400
        try:
            first, last = self.canvas.yview()
        except tk.TclError:
            return
        if last - first >= 0.999:
            return
        y1, y2 = first * h, last * h
        round_rect(c, 3, y1 + 2, 7, y2 - 2, 2, fill=C.line_hi, outline="")

    def _on_wheel(self, event):
        if Popup.open_popup is not None:
            return
        if getattr(event, "num", 0) == 4:
            step = -1
        elif getattr(event, "num", 0) == 5:
            step = 1
        else:
            step = -1 if event.delta > 0 else 1
        self.canvas.yview_scroll(step, "units")
        self._draw_scrollbar()

    # ------------------------------------------------------------------ menu

    def open_menu(self):
        hit = self.header.find("menu")
        x1, _y1, _x2, y2 = hit.box
        connected = self.running
        items = [
            ("Reload setup from Arduino", "", "reload", connected),
            ("Save setup to EEPROM", "", "save", connected),
            ("Attach all", "", "attach", connected),
            ("Detach all", "", "detach", connected),
            ("Reset all limits", "", "reset", connected),
            ("Wiring and power", "", "wiring", True),
            ("About", "", "about", True),
            ("Exit", "", "exit", True),
        ]
        actions = {"reload": self.reload_config, "save": self.save_config,
                   "attach": lambda: self.all_attach(True),
                   "detach": lambda: self.all_attach(False),
                   "reset": self.reset_all, "wiring": self.show_wiring,
                   "about": self.show_about, "exit": self.on_close}
        Popup(self, self.header.canvas.winfo_rootx() + x1 - 120,
              self.header.canvas.winfo_rooty() + y2 + 4,
              items, lambda key: actions[key](), width=190)

    # ------------------------------------------------------------- connection

    def pick_port(self, label):
        self.port = label
        self.header.port_combo.set(label)

    def refresh_ports(self):
        ports = [(p.device, p.device) for p in serial.tools.list_ports.comports()]
        descriptions = {p.device: (p.description or "")[:22]
                        for p in serial.tools.list_ports.comports()}
        self.header.port_combo.options = ports
        self.header.port_combo.notes = descriptions
        devices = [d for d, _ in ports]
        if not devices:
            self.port = ""
            self.header.port_combo.set("no ports")
            self.set_status("No serial ports found. Is the Arduino plugged in?")
        else:
            if self.port not in devices:
                self.port = devices[0]
            self.header.port_combo.set(self.port)
            self.set_status(f"{len(devices)} serial port(s) found.")

    def toggle_connection(self):
        if self.running:
            self.disconnect()
        else:
            self.connect()

    def connect(self):
        port = self.port.strip()
        if not port:
            messagebox.showwarning("No port", "Pick a serial port first.", parent=self.root)
            return
        try:
            self.ser = serial.Serial(port, BAUD_RATE, timeout=0.3)
        except Exception as exc:
            messagebox.showerror("Connection failed", str(exc), parent=self.root)
            self.ser = None
            return

        self.running = True
        self.last_report = time.monotonic()
        self.set_connected(True)
        self.reader_thread = threading.Thread(target=self._read_loop, daemon=True)
        self.reader_thread.start()

        # An Uno/Nano resets when the port opens and spends ~2s in the bootloader,
        # so an immediate "?" is answered by nothing. Ask now in case it did not
        # reset, and again once it has booted.
        self.send("?")
        self._boot_probe = self.root.after(2200, self._boot_ask)
        self.set_status(f"Connected to {port} at {BAUD_RATE} baud. Waiting for the board...")

    def _boot_ask(self):
        self._boot_probe = None
        if self.running:
            self.send("?")

    def disconnect(self):
        was_running = self.running
        self.running = False

        if self._boot_probe is not None:
            self.root.after_cancel(self._boot_probe)
            self._boot_probe = None

        thread = self.reader_thread
        self.reader_thread = None
        if thread and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=1.0)

        # Throw away anything the reader already queued. Without this, a status
        # line that arrived microseconds before the disconnect gets drained
        # afterwards and rebuilds the cards we just tore down - leaving a
        # disconnected app showing frozen servos that look live.
        while True:
            try:
                self.rx.get_nowait()
            except queue.Empty:
                break

        if self.ser:
            try:
                self.ser.close()
            except Exception:
                pass
        self.ser = None

        self.set_connected(False)
        if was_running:
            self.set_status("Disconnected.")

    def set_connected(self, connected):
        self.header.connect_btn.label = "Disconnect" if connected else "Connect"

        # Everything below changes the board's setup, so all of it needs a board.
        for hit in ("add", "detach", "save"):
            self.footer.find(hit).set_enabled(connected)
        self.header.redraw()

        if connected:
            self.header.ping()
        else:
            for channel in self.channels:
                channel.destroy()
            self.channels.clear()
            self.channel_count = 0
            self.set_empty("Not connected\nPick the Arduino's port above, then press Connect")

    # ------------------------------------------------------------------ serial

    def send(self, command):
        if not self.ser or not self.running:
            self.set_status("Not connected.", error=True)
            return False
        try:
            self.ser.write((command + "\n").encode("ascii"))
            return True
        except Exception as exc:
            self.set_status(f"Send failed: {exc}", error=True)
            self.disconnect()
            return False

    def _read_loop(self):
        """Runs off the main thread. Only ever puts text on the queue - Tk is not
        thread-safe and must be touched from the main thread alone."""
        port = self.ser
        while self.running:
            try:
                raw = port.readline()
            except Exception as exc:
                if self.running:
                    self.rx.put(("dead", str(exc)))
                return
            if not raw:
                continue                        # read timeout, nothing waiting
            line = raw.decode("ascii", errors="ignore").strip()
            if line:
                self.rx.put(("line", line))

    def _drain(self):
        """Pump the queue on the Tk thread.

        Batched on a timer rather than one root.after() per line: eight channels
        at ~16 reports a second is over 130 lines a second, and scheduling a
        callback for each would flood the event loop and make the window sluggish.
        """
        pending = []
        try:
            while True:
                pending.append(self.rx.get_nowait())
        except queue.Empty:
            pass

        for kind, payload in pending:
            if kind == "dead":
                self.set_status(f"Serial link lost: {payload}", error=True)
                self.disconnect()
                break
            if self.running:      # drop telemetry that outlived the connection
                self._handle_line(payload)

        self.root.after(40, self._drain)

    def _watchdog(self):
        """Say so if the board goes quiet while still nominally connected.

        The usual cause is the servos browning the board out - it resets, and
        without this the last angles just sit there looking alive.
        """
        if self.running and self.channels and time.monotonic() - self.last_report > 3.0:
            self.set_status(
                "No data from the board for 3s. If the servos are on the Arduino's "
                "5V pin, they are browning it out - see the menu, Wiring and power.",
                error=True)
        self.root.after(1000, self._watchdog)

    def _handle_line(self, line):
        if line.startswith("ERR:"):
            self.set_status(f"Arduino refused that: {line[4:]}", error=True)
            return
        if line.startswith("OK:"):
            self.set_status(f"Arduino: {line[3:]}")
            return

        if line.startswith("N:"):
            try:
                count = int(line[2:])
            except ValueError:
                return
            self.last_report = time.monotonic()
            self._set_channel_count(count)
            return

        if not line.startswith("A:"):
            return                              # boot banner or unrelated noise

        try:
            fields = dict(item.split(":", 1) for item in line.split(","))
            data = {k: int(fields[k]) for k in ("A", "V", "L", "H", "E", "P", "S")}
        except (ValueError, KeyError):
            return                              # partial line; the next is 60ms away

        index = data["A"]
        if 0 <= index < len(self.channels):
            self.channels[index].update_from(data)
            self.last_report = time.monotonic()

    def _set_channel_count(self, count):
        count = max(0, min(MAX_CHANNELS, count))
        if count == self.channel_count and len(self.channels) == count:
            return
        grew = count > len(self.channels)
        self.channel_count = count

        # Cards are rebuilt from the end, so the names you typed would end up
        # attached to the wrong servos after a delete from the middle. Carry them
        # across by hand, shifted the same way the board shifts its channels.
        names = [c.name_entry.get() for c in self.channels]
        if self.pending_delete is not None:
            if count < len(names) and 0 <= self.pending_delete < len(names):
                names.pop(self.pending_delete)
            self.pending_delete = None

        while len(self.channels) > count:
            self.channels.pop().destroy()
        added = []
        while len(self.channels) < count:
            card = ServoCard(self, self.inner, len(self.channels))
            self.channels.append(card)
            added.append(card)

        for channel, name in zip(self.channels, names):
            if name and channel.name_entry.get() != name:
                channel.name_entry.delete(0, "end")
                channel.name_entry.insert(0, name)

        # Stagger only when the list actually grows. Re-drawing after a delete
        # should feel like a gap closing, not the whole list re-entering.
        for i, card in enumerate(added):
            card.animate_in(i * 0.06 if grew and len(added) > 1 else 0.0)

        self.set_empty("" if count else "No servos configured\nPress Add servo to create one")
        self.footer.find("add").set_enabled(self.running and count < MAX_CHANNELS)
        self._sync_scroll()

    # ------------------------------------------------------------------ actions

    def add_servo(self):
        if not self.running:
            self.set_status("Connect to the Arduino first.", error=True)
            return
        if self.channel_count >= MAX_CHANNELS:
            messagebox.showinfo("At the limit",
                                f"{MAX_CHANNELS} servos is the maximum.", parent=self.root)
            return

        used_pots = {c.pot for c in self.channels}
        used_pins = {c.servo_pin for c in self.channels}
        pot = next((v for v, _ in POT_PINS if v not in used_pots), None)
        pin = next((v for v, _ in SERVO_PINS if v not in used_pins), None)

        if pot is None or pin is None:
            messagebox.showinfo(
                "No free pins",
                "Every analog pin, or every usable digital pin, is already taken.\n\n"
                "Change or delete another servo to free one up.",
                parent=self.root)
            return

        if self.send(f"C{self.channel_count}:{pot},{pin},0,180"):
            self.set_status(f"Adding servo {self.channel_count + 1:02d} on "
                            f"{POT_LABEL[pot]} → {SERVO_LABEL[pin]}.")

    def all_attach(self, attach):
        if not self.channels:
            self.set_status("No servos to change.")
            return
        if not attach and not messagebox.askyesno(
            "Detach all",
            "Detach every servo?\n\n"
            "They go limp immediately and stop holding position - anything the arm "
            "is holding up will drop.",
            parent=self.root,
        ):
            return
        for channel in self.channels:
            if not self.send(f"E{channel.index}:{1 if attach else 0}"):
                return
        self.set_status("All servos attached." if attach
                        else "All servos detached - they are limp.")

    def reset_all(self):
        if self.send("R"):
            self.set_status("All limits reset to 0-180°.")

    def reload_config(self):
        if self.send("?"):
            self.set_status("Asked the board for its current setup.")

    def save_config(self):
        if self.send("S"):
            self.set_status("Saving setup to the Arduino's EEPROM...")

    def set_status(self, text, error=False):
        self.footer.set_status(text, error)

    @property
    def status_text(self):
        return self.footer.status

    # --------------------------------------------------------------------- help

    def show_wiring(self):
        messagebox.showinfo(
            "Wiring and power",
            "POTS\n"
            "  Wiper (middle leg) -> any analog pin, A0-A5.\n"
            "  A6/A7 work on a Nano only.\n"
            "  Outer legs -> 5V and GND, either way round.\n"
            "  If a servo runs backwards, swap that pot's two outer wires.\n\n"
            "SERVOS\n"
            "  Signal (orange) -> any digital pin, D2-D13.\n"
            "  D0 and D1 are the USB serial lines and are not offered - a servo on\n"
            "  either one kills the link to this app.\n\n"
            "POWER - THE ONE THAT BITES\n"
            "  Do NOT run the servos off the Arduino's 5V pin. An MG90S pulls about\n"
            "  700mA stalled, and several stall together the moment the arm hits\n"
            "  something. The onboard regulator cannot supply that, so the 5V rail\n"
            "  collapses and the board RESETS mid-move. It looks like a random crash\n"
            "  or a bad USB cable.\n\n"
            "  Use a separate 5V supply (2A+ charger, BEC, or 4x AA) for the red\n"
            "  wires, and connect its GROUND to the Arduino's GND. That shared ground\n"
            "  is not optional - without it the servos twitch at random.",
            parent=self.root)

    def show_about(self):
        messagebox.showinfo(
            "About",
            "Master Servo Control\n\n"
            f"Front end for pot_servo_control.ino - up to {MAX_CHANNELS} servos.\n"
            f"Serial: {BAUD_RATE} baud.\n\n"
            "The Arduino holds the setup, not this app. Everything on screen is\n"
            "reported back by the board, so the display always matches the hardware.\n\n"
            "Press Save to Arduino to keep the setup in EEPROM across power cycles.",
            parent=self.root)

    def on_close(self):
        Popup.close_any()
        if self.running:
            self.disconnect()
        self.root.destroy()


    def auto_connect(self):
        """Connect without being asked, but only when there is exactly one port.

        With two or more, guessing is worse than doing nothing: the wrong guess
        opens someone else's device and holds the port, and the fix (spot it,
        disconnect, pick the right one) is more work than choosing in the first
        place. One port is not a guess, so that case connects.
        """
        ports = [p.device for p in serial.tools.list_ports.comports()]
        if len(ports) == 1:
            self.port = ports[0]
            self.header.port_combo.set(self.port)
            self.connect()
        elif len(ports) > 1:
            self.set_status(f"{len(ports)} serial ports found - pick the Arduino's and "
                            f"press Connect.")


def main(argv=None):
    argv = list(argv if argv is not None else sys.argv[1:])
    root = tk.Tk()
    root.configure(bg=C.bg)
    app = ServoApp(root)
    if "--auto" in argv:
        # After the window is up, so a failure shows in the UI rather than as a
        # dialog against nothing.
        root.after(250, app.auto_connect)
    root.mainloop()


if __name__ == "__main__":
    main()
