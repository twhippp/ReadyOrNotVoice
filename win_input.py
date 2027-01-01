"""Send keyboard and mouse input to the focused game window on Windows."""
from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)

ULONG_PTR = ctypes.c_size_t
INPUT_MOUSE = 0
INPUT_KEYBOARD = 1

KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008

MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_XDOWN = 0x0080
MOUSEEVENTF_XUP = 0x0100
MOUSEEVENTF_WHEEL = 0x0800
XBUTTON1 = 0x0001
XBUTTON2 = 0x0002


class KEYBDINPUT(ctypes.Structure):
    _fields_ = [
        ("wVk", wintypes.WORD),
        ("wScan", wintypes.WORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ULONG_PTR),
    ]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("ki", KEYBDINPUT), ("mi", MOUSEINPUT)]


class INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


user32.SendInput.argtypes = (wintypes.UINT, ctypes.POINTER(INPUT), ctypes.c_int)
user32.SendInput.restype = wintypes.UINT
user32.MapVirtualKeyW.argtypes = (wintypes.UINT, wintypes.UINT)
user32.MapVirtualKeyW.restype = wintypes.UINT

_VK_NAMES = {
    "backspace": 0x08,
    "tab": 0x09,
    "enter": 0x0D,
    "return": 0x0D,
    "shift": 0x10,
    "ctrl": 0x11,
    "control": 0x11,
    "alt": 0x12,
    "lshift": 0xA0,
    "rshift": 0xA1,
    "lctrl": 0xA2,
    "rctrl": 0xA3,
    "lalt": 0xA4,
    "ralt": 0xA5,
    "space": 0x20,
    "escape": 0x1B,
    "esc": 0x1B,
    "capslock": 0x14,
    "pageup": 0x21,
    "pagedown": 0x22,
    "end": 0x23,
    "home": 0x24,
}
for _i in range(1, 13):
    _VK_NAMES[f"f{_i}"] = 0x6F + _i  # F1 = 0x70

_MOUSE_BUTTONS = {
    "mouse1": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 0),
    "left": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 0),
    "lmb": (MOUSEEVENTF_LEFTDOWN, MOUSEEVENTF_LEFTUP, 0),
    "mouse2": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 0),
    "right": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 0),
    "rmb": (MOUSEEVENTF_RIGHTDOWN, MOUSEEVENTF_RIGHTUP, 0),
    "mouse3": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0),
    "middle": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0),
    "mmb": (MOUSEEVENTF_MIDDLEDOWN, MOUSEEVENTF_MIDDLEUP, 0),
    "mouse4": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON1),
    "mouse5": (MOUSEEVENTF_XDOWN, MOUSEEVENTF_XUP, XBUTTON2),
}


def _vk_for(name: str) -> int:
    key = name.strip().lower()
    if key in _VK_NAMES:
        return _VK_NAMES[key]
    if len(key) == 1 and (key.isalpha() or key.isdigit()):
        return ord(key.upper())
    raise ValueError(f"Unknown key name: {name!r}")


def _send(inputs: list[INPUT]) -> None:
    if not inputs:
        return
    array = (INPUT * len(inputs))(*inputs)
    sent = user32.SendInput(len(inputs), array, ctypes.sizeof(INPUT))
    if sent != len(inputs):
        raise ctypes.WinError(ctypes.get_last_error())


def _key_event(vk: int, up: bool) -> INPUT:
    scan = user32.MapVirtualKeyW(vk, 0)
    flags = KEYEVENTF_SCANCODE | (KEYEVENTF_KEYUP if up else 0)
    inp = INPUT()
    inp.type = INPUT_KEYBOARD
    inp.u.ki = KEYBDINPUT(wVk=0, wScan=scan, dwFlags=flags, time=0, dwExtraInfo=0)
    return inp


def _mouse_event(down_flag: int, up_flag: int, down: bool, data: int = 0) -> INPUT:
    inp = INPUT()
    inp.type = INPUT_MOUSE
    if down_flag == MOUSEEVENTF_WHEEL:
        inp.u.mi = MOUSEINPUT(dx=0, dy=0, mouseData=ctypes.c_uint(data).value,
                              dwFlags=MOUSEEVENTF_WHEEL, time=0, dwExtraInfo=0)
    else:
        inp.u.mi = MOUSEINPUT(dx=0, dy=0, mouseData=data,
                              dwFlags=down_flag if down else up_flag, time=0, dwExtraInfo=0)
    return inp


def press_key(name: str, hold_ms: float = 40.0) -> None:
    """Press and release one key or mouse button by name (for example 'f5', '1', 'mouse3')."""
    key = name.strip().lower()
    hold = max(0.0, hold_ms) / 1000.0

    if key in ("wheelup", "wheeldown"):
        delta = 120 if key == "wheelup" else -120
        _send([_mouse_event(MOUSEEVENTF_WHEEL, 0, True, delta)])
        time.sleep(0.02)
        return

    if key in _MOUSE_BUTTONS:
        down_flag, up_flag, data = _MOUSE_BUTTONS[key]
        _send([_mouse_event(down_flag, up_flag, True, data)])
        time.sleep(hold)
        _send([_mouse_event(down_flag, up_flag, False, data)])
        return

    vk = _vk_for(key)
    _send([_key_event(vk, False)])
    time.sleep(hold)
    _send([_key_event(vk, True)])


def game_focused(name_contains: str = "ReadyOrNot") -> bool:
    """True when the foreground window belongs to the game process."""
    try:
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return False
        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return False
        import psutil
        return name_contains.lower() in psutil.Process(pid.value).name().lower()
    except Exception:
        return False
