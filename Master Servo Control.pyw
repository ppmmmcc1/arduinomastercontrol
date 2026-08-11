"""
Master Servo Control  -  one-click launcher

Double-click this file. It checks everything the app needs, installs the one
dependency if it is missing, opens the app, and connects to the Arduino.

Saved as .pyw rather than .py on purpose: Windows runs .pyw with pythonw.exe,
which means no black console window flashes up behind the app.

WHAT IT DOES, in order:

  1. Checks the Python version.
  2. Checks pyserial is importable, and offers to install it if not. That is the
     only dependency, and it is the one thing that will not be there on a fresh
     machine - a school PC, say.
  3. Finds "arduino app.py" next to this file and starts it.
  4. Passes --auto, so if exactly one serial port exists the app connects to it
     without being asked. With two or more it leaves the choice to you rather
     than opening someone else's device.

If anything goes wrong it says so in a dialog. A launcher that fails silently is
worse than no launcher, because you are left double-clicking an icon that does
nothing and no idea why.
"""

import importlib.util
import os
import subprocess
import sys
import tkinter as tk
from tkinter import messagebox

APP_FILENAME = "arduino app.py"
MIN_PYTHON = (3, 8)

HERE = os.path.dirname(os.path.abspath(__file__))


def die(title, message):
    root = tk.Tk()
    root.withdraw()
    messagebox.showerror(title, message)
    root.destroy()
    sys.exit(1)


def find_app():
    """Look next to this launcher first, then in the working directory.

    Searching by name rather than hardcoding a full path is what lets the whole
    folder be copied to a memory stick, or to a school PC, and still work.
    """
    for folder in (HERE, os.getcwd()):
        candidate = os.path.join(folder, APP_FILENAME)
        if os.path.isfile(candidate):
            return candidate
    die("App not found",
        f"Could not find {APP_FILENAME!r}.\n\n"
        f"It needs to sit in the same folder as this launcher:\n{HERE}")


def ensure_pyserial():
    """Import pyserial, installing it if this machine has never had it."""
    if importlib.util.find_spec("serial") is not None:
        try:
            import serial.tools.list_ports          # noqa: F401
            return
        except ImportError:
            # A module called "serial" exists but is not pyserial. Usually means
            # somebody has a file named serial.py sitting in the folder, which
            # shadows the real package - a genuinely baffling failure otherwise.
            die("Wrong 'serial' module",
                "Python found a module called 'serial' that is not pyserial.\n\n"
                "Check for a file named serial.py in this folder and rename it.")

    root = tk.Tk()
    root.withdraw()
    ok = messagebox.askyesno(
        "One-time setup",
        "This app needs the 'pyserial' package to talk to the Arduino, and it is "
        "not installed yet.\n\nInstall it now? It takes a few seconds and only "
        "happens once.")
    if not ok:
        root.destroy()
        sys.exit(0)

    splash = tk.Toplevel()
    splash.title("Installing")
    splash.geometry("300x90")
    splash.configure(bg="#16191e")
    tk.Label(splash, text="Installing pyserial...", bg="#16191e", fg="#e6e9ee",
             font=("Segoe UI", 10)).pack(expand=True)
    splash.update()

    # CREATE_NO_WINDOW: under pythonw there is no console, and without this flag
    # pip would pop its own one up mid-install.
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", "pyserial"],
            capture_output=True, text=True, creationflags=flags, timeout=180)
    except Exception as exc:
        root.destroy()
        die("Install failed", f"Could not run pip:\n\n{exc}")

    splash.destroy()
    root.destroy()

    if result.returncode != 0:
        tail = (result.stderr or result.stdout or "").strip().splitlines()[-6:]
        die("Install failed",
            "pip could not install pyserial.\n\n"
            + "\n".join(tail)
            + f"\n\nYou can try it by hand:\n{sys.executable} -m pip install pyserial")

    if importlib.util.find_spec("serial") is None:
        die("Install incomplete",
            "pyserial reported success but still cannot be imported.\n\n"
            "Close this and run the launcher again - a fresh Python process\n"
            "usually picks it up.")


def main():
    if sys.version_info < MIN_PYTHON:
        die("Python too old",
            f"This needs Python {MIN_PYTHON[0]}.{MIN_PYTHON[1]} or newer.\n\n"
            f"You are running {sys.version.split()[0]} from:\n{sys.executable}")

    app_path = find_app()
    ensure_pyserial()

    # Run the app in THIS process rather than spawning another interpreter. One
    # process means one window in the taskbar, no orphan if the launcher is
    # closed, and any crash surfaces here where there is a dialog to show it.
    sys.path.insert(0, os.path.dirname(app_path))
    spec = importlib.util.spec_from_file_location("servo_app", app_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["servo_app"] = module
    try:
        spec.loader.exec_module(module)
        module.main(["--auto"])
    except SystemExit:
        raise
    except Exception as exc:
        import traceback
        die("The app crashed on startup",
            f"{type(exc).__name__}: {exc}\n\n"
            + "".join(traceback.format_exc().splitlines(True)[-6:]))


if __name__ == "__main__":
    main()
