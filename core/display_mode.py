"""笔记本（有内置屏）/ 台式机模式识别与偏好。

与 Mac 版 AppMenuBarPanel 的「跟随 / 独立 + 内建屏亮度」行为对齐：
- 笔记本模式：浮窗显示外接显示器亮度 + 内建屏亮度与「跟随 / 独立」分段
- 台式机模式：仅显示外接显示器亮度，不出现笔记本专属控件
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Literal

from .credentials import load_settings, save_settings

DisplayMode = Literal["auto", "laptop", "desktop"]


class DISPLAY_DEVICEW(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD),
        ("DeviceName", wintypes.WCHAR * 32),
        ("DeviceString", wintypes.WCHAR * 128),
        ("StateFlags", wintypes.DWORD),
        ("DeviceID", wintypes.WCHAR * 128),
        ("DeviceKey", wintypes.WCHAR * 128),
    ]


def _has_internal_display_device() -> bool:
    """枚举活动显示设备，查找非外接（LCD/Internal/Embedded）的内置面板。"""
    try:
        user32 = ctypes.windll.user32
        dev = DISPLAY_DEVICEW()
        dev.cb = ctypes.sizeof(DISPLAY_DEVICEW)
        i = 0
        while user32.EnumDisplayDevicesW(None, i, ctypes.byref(dev), 0):
            if dev.StateFlags & 0x00000001:  # ATTACHED_TO_DESKTOP
                ident = (dev.DeviceID + " " + dev.DeviceString).lower()
                external = ("hdmi\\", "dp\\", "disp\\", "usb\\", "usbc")
                internal = ("lcd\\", "internal", "embedded", "panel", "built-in", "内置")
                if any(k in ident for k in internal) and not any(k in ident for k in external):
                    return True
            i += 1
    except Exception:
        pass
    return False


def _has_battery() -> bool:
    """台式机通常无电池；SystemBatteriesPresent 位于 SYSTEM_POWER_CAPABILITIES 偏移 30。"""
    try:
        buf = ctypes.create_string_buffer(128)
        if ctypes.windll.powrprof.GetPwrCapabilities(buf):
            return bool(buf.raw[30]) or bool(buf.raw[2])  # 电池或翻盖（LidPresent）
    except Exception:
        pass
    return False


_detect_cache: Optional[Literal["laptop", "desktop"]] = None


def detect_display_mode() -> Literal["laptop", "desktop"]:
    global _detect_cache
    if _detect_cache is None:
        _detect_cache = "laptop" if (_has_internal_display_device() or _has_battery()) else "desktop"
    return _detect_cache


def get_display_mode_preference() -> DisplayMode:
    value = load_settings().get("display_mode", "auto")
    return value if value in ("auto", "laptop", "desktop") else "auto"


def set_display_mode_preference(mode: DisplayMode) -> None:
    if mode not in ("auto", "laptop", "desktop"):
        return
    s = load_settings()
    s["display_mode"] = mode
    save_settings(s)


def resolved_display_mode() -> Literal["laptop", "desktop"]:
    pref = get_display_mode_preference()
    return detect_display_mode() if pref == "auto" else pref
