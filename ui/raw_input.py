"""本地物理键鼠监听：只把真实硬件输入当作「假熄屏」的自动点亮信号。

Windows 的 ``GetLastInputInfo`` 会把远程控制软件（WorkBuddy / ToDesk / 向日葵 等）
注入的键鼠事件、自动化脚本的 ``SendInput`` 一并算作输入，导致远程操作电脑时
也会点亮物理显示器。这里改用 Raw Input（``WM_INPUT``）区分输入来源：

- ``SendInput`` / ``keybd_event`` 等用户态注入不会产生 ``WM_INPUT``，自然被忽略；
- 远程控制软件常用的 VHF 虚拟 HID、RDP 虚拟键鼠、虚拟机 / 虚拟总线设备（含
  ``VHF``、``VIRTUAL``、``RDP``、``QEMU``、``VMWARE``、``VBOX`` 等关键字）按
  设备路径识别为虚拟设备，不点亮画面；
- 只有真实的本地物理键盘 / 鼠标才会触发 ``inputDetected(True, name)``。

手动入口（概览按钮 / 悬浮球面板 / 托盘「点亮画面」）不受此限制，任何来源都可
显式点亮面板。

除假熄屏期间的自动点亮外，启用「无本地键鼠 N 分钟后自动仅关画面」时监听器也会
保持激活，只用于刷新最近一次本地物理键鼠输入时间（远程 / 虚拟键鼠不会重置计时）。
"""
from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from typing import Optional

from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import QWidget

WM_INPUT = 0x00FF
RID_HEADER = 0x10000005
RIDI_DEVICENAME = 0x20000007
RIDEV_INPUTSINK = 0x00000100
RIM_TYPEMOUSE = 0
RIM_TYPEKEYBOARD = 1
SM_REMOTESESSION = 0x1000

# 设备路径中出现这些关键字即视为虚拟 / 远程键鼠（不用于自动点亮）
VIRTUAL_DEVICE_HINTS = (
    "VHF", "VIRTUAL", "RDP", "QEMU", "VMWARE", "VBOX", "USB_REDIRECT",
    "TODESK", "SUNLOGIN", "ORAY", "AWESUN", "TEAMVIEWER", "ANYDESK",
    "RUSTDESK", "PARSEC", "VNC", "SPLASHTOP", "NOMACHINE",
)


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [
        ("usUsagePage", wintypes.USHORT),
        ("usUsage", wintypes.USHORT),
        ("dwFlags", wintypes.DWORD),
        ("hwndTarget", wintypes.HWND),
    ]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [
        ("dwType", wintypes.DWORD),
        ("dwSize", wintypes.DWORD),
        ("hDevice", wintypes.HANDLE),
        ("wParam", wintypes.WPARAM),
    ]


def is_remote_session() -> bool:
    """当前进程是否运行在远程桌面会话中（RDP / 远程镜像）。"""
    if os.name != "nt":
        return False
    try:
        return bool(ctypes.windll.user32.GetSystemMetrics(SM_REMOTESESSION))
    except Exception:
        return False


def classify_device_name(name: str) -> bool:
    """设备路径是否属于本地物理键鼠（False = 虚拟 / 远程 / 无法识别）。"""
    up = (name or "").upper()
    if not up:
        return False
    return not any(hint in up for hint in VIRTUAL_DEVICE_HINTS)


def _user32():
    u = ctypes.windll.user32
    u.GetRawInputData.argtypes = [
        ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p,
        ctypes.POINTER(wintypes.UINT), wintypes.UINT,
    ]
    u.GetRawInputData.restype = wintypes.UINT
    u.GetRawInputDeviceInfoW.argtypes = [
        ctypes.c_void_p, wintypes.UINT, ctypes.c_void_p,
        ctypes.POINTER(wintypes.UINT),
    ]
    u.GetRawInputDeviceInfoW.restype = wintypes.UINT
    u.RegisterRawInputDevices.argtypes = [
        ctypes.c_void_p, wintypes.UINT, wintypes.UINT,
    ]
    u.RegisterRawInputDevices.restype = wintypes.BOOL
    return u


class LocalInputWatcher(QWidget):
    """隐藏窗口：通过 Raw Input 捕获本地物理键鼠输入并分类。"""

    # (是否本地物理设备, 设备路径)
    inputDetected = pyqtSignal(bool, str)

    def __init__(self, parent: Optional[QWidget] = None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self._active = False
        self._registered = False
        self.available = False
        self._device_cache: dict[int, tuple[bool, str]] = {}
        self._ignored_logged = False
        self._hwnd = 0
        if os.name == "nt":
            self._register()

    # ── 注册 / 启停 ────────────────────────────────────────────────────
    def _register(self) -> None:
        try:
            self._hwnd = int(self.winId())
            devs = (RAWINPUTDEVICE * 2)()
            for i, usage in enumerate((0x02, 0x06)):   # mouse / keyboard
                devs[i].usUsagePage = 0x01
                devs[i].usUsage = usage
                devs[i].dwFlags = RIDEV_INPUTSINK
                devs[i].hwndTarget = self._hwnd
            ok = _user32().RegisterRawInputDevices(
                devs, 2, ctypes.sizeof(RAWINPUTDEVICE))
            self._registered = bool(ok)
            self.available = bool(ok)
        except Exception:
            self._registered = False
            self.available = False

    def set_active(self, active: bool) -> None:
        """监听开关：假熄屏期间或启用自动仅关画面计时时保持激活。"""
        active = bool(active)
        if active == self._active:
            return
        self._active = active
        if active:
            self._ignored_logged = False

    def reset_ignored(self) -> None:
        """重新允许提示一次「已忽略远程 / 虚拟键鼠输入」（每次进入假熄屏时调用）。"""
        self._ignored_logged = False

    def stop(self) -> None:
        self.set_active(False)
        if self._registered:
            try:
                devs = (RAWINPUTDEVICE * 2)()
                for i, usage in enumerate((0x02, 0x06)):
                    devs[i].usUsagePage = 0x01
                    devs[i].usUsage = usage
                    devs[i].dwFlags = 0x00000001  # RIDEV_REMOVE
                    devs[i].hwndTarget = None
                _user32().RegisterRawInputDevices(
                    devs, 2, ctypes.sizeof(RAWINPUTDEVICE))
            except Exception:
                pass
            self._registered = False
            self.available = False

    # ── 消息处理 ───────────────────────────────────────────────────────
    def nativeEvent(self, eventType, message):  # noqa: N802
        if self._active:
            try:
                if bytes(eventType) in (b"windows_generic_MSG", b"windows_dispatcher_MSG"):
                    msg = wintypes.MSG.from_address(int(message))
                    if msg.message == WM_INPUT:
                        self._handle_raw_input(msg.lParam)
            except Exception:
                pass
        return False, 0

    def _handle_raw_input(self, lparam) -> None:
        hdr = RAWINPUTHEADER()
        size = wintypes.UINT(ctypes.sizeof(RAWINPUTHEADER))
        got = _user32().GetRawInputData(
            ctypes.c_void_p(int(lparam)), RID_HEADER, ctypes.byref(hdr),
            ctypes.byref(size), ctypes.sizeof(RAWINPUTHEADER))
        if got in (0, 0xFFFFFFFF):
            return
        if hdr.dwType not in (RIM_TYPEMOUSE, RIM_TYPEKEYBOARD):
            return
        device = int(hdr.hDevice or 0)
        info = self._device_cache.get(device)
        if info is None:
            name = self._device_name(device)
            info = (classify_device_name(name), name)
            self._device_cache[device] = info
        is_local, name = info
        if is_local:
            self.inputDetected.emit(True, name)
        elif not self._ignored_logged:
            self._ignored_logged = True
            self.inputDetected.emit(False, name)

    @staticmethod
    def _device_name(device: int) -> str:
        if not device:
            return ""
        try:
            u = _user32()
            n = wintypes.UINT(0)
            u.GetRawInputDeviceInfoW(
                ctypes.c_void_p(device), RIDI_DEVICENAME, None, ctypes.byref(n))
            if not n.value:
                return ""
            buf = ctypes.create_unicode_buffer(n.value + 1)
            n2 = wintypes.UINT(n.value + 1)
            u.GetRawInputDeviceInfoW(
                ctypes.c_void_p(device), RIDI_DEVICENAME,
                ctypes.cast(buf, ctypes.c_void_p), ctypes.byref(n2))
            return buf.value
        except Exception:
            return ""
