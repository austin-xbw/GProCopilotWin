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


_WTS_CONNECT_STATE = 8      # WTS_INFO_CLASS.WTSConnectState
_WTS_ACTIVE = 0             # WTS_CONNECTSTATE_CLASS.WTSActive
_WTS_DISCONNECTED = 4       # WTS_CONNECTSTATE_CLASS.WTSDisconnected


def session_connect_state() -> Optional[int]:
    """当前进程所在 Windows 会话的连接状态（WTS_CONNECTSTATE_CLASS）。

    0 = WTSActive（活动 / 已连接），4 = WTSDisconnected（会话已断开，
    例如远程桌面客户端退出后），查询失败返回 None。
    """
    if os.name != "nt":
        return None
    try:
        k32 = ctypes.windll.kernel32
        wts = ctypes.windll.wtsapi32
        k32.ProcessIdToSessionId.argtypes = [
            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ]
        k32.ProcessIdToSessionId.restype = wintypes.BOOL
        wts.WTSQuerySessionInformationW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD),
        ]
        wts.WTSQuerySessionInformationW.restype = wintypes.BOOL
        wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
        sid = wintypes.DWORD(0)
        if not k32.ProcessIdToSessionId(k32.GetCurrentProcessId(), ctypes.byref(sid)):
            return None
        buf = ctypes.c_void_p()
        size = wintypes.DWORD(0)
        if not wts.WTSQuerySessionInformationW(
                None, sid.value, _WTS_CONNECT_STATE, ctypes.byref(buf), ctypes.byref(size)):
            return None
        try:
            if not buf.value or size.value < ctypes.sizeof(ctypes.c_int):
                return None
            return int(ctypes.c_int.from_address(buf.value).value)
        finally:
            wts.WTSFreeMemory(buf)
    except Exception:
        return None


def remote_session_active() -> bool:
    """当前是否处于「活动中的远程桌面会话」（RDP 已连接并正在操作）。

    远程会话期间程序应冻结全部配置写入（含预设 / 定时任务 / 手动调整）并关闭
    画面；会话断开（用户退出远程）后返回 False，由调用方点亮画面并恢复逻辑。
    非远程会话返回 False；会话状态查询失败但系统报告为远程会话时按活动中处理。
    """
    if not is_remote_session():
        return False
    state = session_connect_state()
    if state is None:
        return True
    return state != _WTS_DISCONNECTED


def remote_session_disconnected() -> bool:
    """是否处于「远程桌面会话且已断开连接」状态。

    此时本地物理键鼠输入送往控制台会话（例如登录界面），本会话的 Raw Input
    与系统输入时间都收不到任何本地输入，无法靠键鼠自动点亮显示器。
    """
    if not is_remote_session():
        return False
    return session_connect_state() == _WTS_DISCONNECTED


def classify_device_name(name: str) -> bool:
    """设备路径是否属于本地物理键鼠（False = 虚拟 / 远程 / 无法识别）。"""
    up = (name or "").upper()
    if not up:
        return False
    return not any(hint in up for hint in VIRTUAL_DEVICE_HINTS)


def _kernel32():
    k = ctypes.windll.kernel32
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    k.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
    ]
    k.QueryFullProcessImageNameW.restype = wintypes.BOOL
    return k


def _token_integrity_rid(pid: int) -> Optional[int]:
    """返回进程令牌的完整性级别 RID（0x2000 中 / 0x3000 高 / 0x4000 系统）。"""
    if os.name != "nt" or pid <= 0:
        return None
    try:
        k = _kernel32()
        adv = ctypes.windll.advapi32
        adv.OpenProcessToken.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE),
        ]
        adv.OpenProcessToken.restype = wintypes.BOOL
        adv.GetTokenInformation.argtypes = [
            wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ]
        adv.GetTokenInformation.restype = wintypes.BOOL
        h = k.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            tok = wintypes.HANDLE()
            if not adv.OpenProcessToken(h, 0x0008, ctypes.byref(tok)):  # TOKEN_QUERY
                return None
            try:
                size = wintypes.DWORD(0)
                # TokenIntegrityLevel = 25
                adv.GetTokenInformation(tok, 25, None, 0, ctypes.byref(size))
                if size.value <= 0:
                    return None
                buf = ctypes.create_string_buffer(size.value)
                if not adv.GetTokenInformation(tok, 25, buf, size, ctypes.byref(size)):
                    return None
                # SID_AND_ATTRIBUTES { PSID Sid; DWORD Attributes; }
                sid_ptr = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
                if not sid_ptr:
                    return None
                # SID 头 8 字节（Revision / SubAuthorityCount / 6 字节 Authority），
                # 最后一个 SubAuthority 即完整性级别 RID。
                header = ctypes.string_at(sid_ptr, 8)
                count = header[1]
                if count < 1:
                    return 0
                tail = ctypes.string_at(sid_ptr + 8 + 4 * (count - 1), 4)
                return int(wintypes.DWORD.from_buffer_copy(tail).value)
            finally:
                k.CloseHandle(tok)
        finally:
            k.CloseHandle(h)
    except Exception:
        return None


def _process_image_name(pid: int) -> str:
    if os.name != "nt" or pid <= 0:
        return ""
    try:
        k = _kernel32()
        h = k.OpenProcess(0x1000, False, pid)
        if not h:
            return ""
        try:
            size = wintypes.DWORD(260)
            buf = ctypes.create_unicode_buffer(size.value)
            if k.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                return os.path.basename(buf.value)
        finally:
            k.CloseHandle(h)
    except Exception:
        pass
    return ""


def foreground_blocks_raw_input() -> tuple[bool, str]:
    """前台窗口属于更高完整性级别（管理员 / 受保护）进程时，Windows 的 UIPI 会
    阻止 Raw Input（``WM_INPUT``）送达本进程；此时需回退到系统输入时间判定。

    返回 ``(是否受限, 说明)``。前台为本进程或无前台窗口时不受限。
    """
    if os.name != "nt":
        return False, ""
    try:
        u = ctypes.windll.user32
        u.GetForegroundWindow.restype = wintypes.HWND
        u.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD),
        ]
        u.GetWindowThreadProcessId.restype = wintypes.DWORD
        hwnd = u.GetForegroundWindow()
        if not hwnd:
            return False, ""
        pid = wintypes.DWORD(0)
        u.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        fg_pid = int(pid.value)
        if fg_pid <= 0 or fg_pid == os.getpid():
            return False, ""
        own = _token_integrity_rid(os.getpid())
        fg = _token_integrity_rid(fg_pid)
        if fg is None:
            # 读不到前台令牌：通常是管理员 / 反作弊等受保护进程，按受限处理
            name = _process_image_name(fg_pid)
            return True, f"pid={fg_pid} {name}".strip()
        if own is not None and fg > own:
            name = _process_image_name(fg_pid)
            return True, f"pid={fg_pid} {name}".strip()
        return False, ""
    except Exception:
        return False, ""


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
