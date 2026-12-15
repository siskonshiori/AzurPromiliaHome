"""Scancode keyboard and relative mouse injection through SendInput."""

import ctypes
import time
from ctypes import wintypes

user32 = ctypes.windll.user32

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_ABSOLUTE = 0x8000
MOUSEEVENTF_WHEEL = 0x0800
ULONG_PTR = ctypes.c_uint64 if ctypes.sizeof(ctypes.c_void_p) == 8 else ctypes.c_uint32

SCANCODES = {
    "w": 0x11,
    "a": 0x1E,
    "s": 0x1F,
    "d": 0x20,
    "space": 0x39,
    "z": 0x2C,
    "shift": 0x2A,
    "m": 0x32,
    "esc": 0x01,
    "1": 0x02,
    "2": 0x03,
    "3": 0x04,
}


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class HARDWAREINPUT(ctypes.Structure):
    _fields_ = [
        ("uMsg", wintypes.DWORD),
        ("wParamL", wintypes.WORD),
        ("wParamH", wintypes.WORD),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", MOUSEINPUT), ("ki", KEYBDINPUT), ("hi", HARDWAREINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUTUNION)]


assert ctypes.sizeof(INPUT) == 40, ctypes.sizeof(INPUT)
user32.SendInput.argtypes = [wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int]
user32.SendInput.restype = wintypes.UINT

_held = set()


def _send(event):
    array = (INPUT * 1)(event)
    user32.SendInput(1, array, ctypes.sizeof(INPUT))


def key_down(name):
    if name in _held:
        return
    scan = SCANCODES[name]
    _send(INPUT(1, _INPUTUNION(ki=KEYBDINPUT(0, scan, KEYEVENTF_SCANCODE, 0, 0))))
    _held.add(name)


def key_up(name):
    if name not in _held:
        return
    scan = SCANCODES[name]
    _send(INPUT(1, _INPUTUNION(ki=KEYBDINPUT(0, scan, KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP, 0, 0))))
    _held.discard(name)


def tap(name, seconds=0.12):
    key_down(name)
    time.sleep(seconds)
    key_up(name)


def hold(name, down):
    (key_down if down else key_up)(name)


def mouse_move(dx, dy=0):
    if not dx and not dy:
        return
    _send(INPUT(0, _INPUTUNION(mi=MOUSEINPUT(int(dx), int(dy), 0, MOUSEEVENTF_MOVE, 0, 0))))


def _abs_move(x, y, steps=24):
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    sx, sy = point.x, point.y
    width = user32.GetSystemMetrics(0) or 1
    height = user32.GetSystemMetrics(1) or 1
    for i in range(1, steps + 1):
        px = sx + (x - sx) * i / steps
        py = sy + (y - sy) * i / steps
        _send(INPUT(0, _INPUTUNION(mi=MOUSEINPUT(
            int(px * 65535 / width), int(py * 65535 / height), 0,
            MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE, 0, 0))))
        time.sleep(0.01)
    time.sleep(0.05)


def click(x, y, steps=24):
    _abs_move(x, y, steps)
    user32.mouse_event(0x0002, 0, 0, 0, 0)
    time.sleep(0.05)
    user32.mouse_event(0x0004, 0, 0, 0, 0)


def wheel(notches, x=None, y=None, pause=0.06):
    """Scroll by notches (positive = up) at the given screen position."""
    if x is not None and y is not None:
        _abs_move(x, y, steps=12)
        time.sleep(0.05)
    step = 120 if notches >= 0 else -120
    for _ in range(abs(int(notches))):
        _send(INPUT(0, _INPUTUNION(mi=MOUSEINPUT(0, 0, step, MOUSEEVENTF_WHEEL, 0, 0))))
        time.sleep(pause)


def release_all():
    for name in list(_held):
        try:
            key_up(name)
        except Exception:
            pass


def force_release():
    """Send key-up for every known key, including keys left down by an earlier crash."""
    for name in SCANCODES:
        try:
            scan = SCANCODES[name]
            _send(INPUT(1, _INPUTUNION(ki=KEYBDINPUT(0, scan, KEYEVENTF_SCANCODE | KEYEVENTF_KEYUP, 0, 0))))
        except Exception:
            pass
    _held.clear()
