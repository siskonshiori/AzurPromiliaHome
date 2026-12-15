"""KiboMill entry point."""

import ctypes
import os
import sys

from gui import App


def _enable_dpi_awareness():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def _resource_dir():
    if getattr(sys, "frozen", False):
        return getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def _writer_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def main():
    _enable_dpi_awareness()
    assets = os.path.join(_resource_dir(), "assets")
    app = App(assets, _writer_dir())
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
