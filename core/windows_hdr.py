"""Windows 系统级 HDR 开关（DisplayConfig API，Win11 24H2+）。

与 `pipeline` 里显示器侧的 HDR 画面模式不同：
- 本模块控制的是 Windows「设置 → 系统 → 显示 → 使用 HDR」，即主机是否输出 HDR(PQ) 信号；
- 显示器侧画面模式由固件随信号域自动切换，程序通过 Agent `video.info.isHDR` 回读。

实现参考 Win32 DisplayConfig：
- `DISPLAYCONFIG_DEVICE_INFO_GET_ADVANCED_COLOR_INFO_2`（15）读取 HDR 支持/开启状态；
- `DISPLAYCONFIG_DEVICE_INFO_SET_HDR_STATE`（16）切换每台显示器的 HDR 开关；
- 不支持 V2 的旧系统回退到 `GET_ADVANCED_COLOR_INFO`（9）。
- 写入后按设备稳定标识重新枚举并回读确认；仅活跃控制台会话可用。
"""

from __future__ import annotations

import ctypes
import os
import threading
import time
from ctypes import wintypes
from dataclasses import asdict, dataclass
from typing import Optional

QDC_ONLY_ACTIVE_PATHS = 2
ERROR_INSUFFICIENT_BUFFER = 122

_DEVICE_INFO_GET_TARGET_NAME = 2
_DEVICE_INFO_GET_ADVANCED_COLOR_INFO = 9
_DEVICE_INFO_GET_ADVANCED_COLOR_INFO_2 = 15
_DEVICE_INFO_SET_HDR_STATE = 16

# V2 Flags：bit4 支持用户开启 HDR（即使当前活动模式为 SDR），bit5 用户 HDR 开关已开启
_HDR_SUPPORTED_FLAG = 1 << 4
_HDR_USER_ENABLED_FLAG = 1 << 5
_POLICY_BLOCKED_FLAG = 1 << 3

_VDISPLAY_HINTS = (
    "virtual", "idd", "parsec", "mumu", "mu mu", "oray", "gameviewer",
    "remote", "spacedesk", "meta", "oculus", "vdd",
)
_MONITOR_HINTS = ("redmi", "xiaomi", "mi monitor", "g pro", "gpro")

# 远程桌面（RDP）会话的虚拟显示路径：Windows 会暴露为 Default_Monitor，
# 其 outputTechnology 常为 0xFFFFFFFF。它不是物理显示器，既不能代表
# 真实显示器的 HDR 信号域，也不允许 DisplayConfigSetDeviceInfo 写入
# （会返回 code=31 显示设备未就绪）。
_REMOTE_DISPLAY_HINTS = (
    "default_monitor", "rdpdd", "remote display", "indirect display",
)
REMOTE_SESSION_ERROR = (
    "当前为远程桌面会话，Windows HDR 无法在远程会话中切换；"
    "请在主机本地会话操作，或在显示器端手动切换信号域"
)
NON_INTERACTIVE_SESSION_ERROR = (
    "当前会话不是可交互的本地控制台会话（例如已断开的远程桌面会话），"
    "暂时无法切换 Windows HDR；进入本地控制台会话后会自动套用"
)

_SM_REMOTESESSION = 0x1000
_WTS_CONNECT_STATE = 8      # WTS_INFO_CLASS.WTSConnectState
_WTS_ACTIVE = 0             # WTS_CONNECTSTATE_CLASS.WTSActive

_ACTION_LOCK = threading.RLock()


def session_is_interactive() -> bool:
    """当前进程所在 Windows 会话是否可用于 DisplayConfig（交互式本地会话）。

    已断开的远程桌面会话（WTSDisconnected）与远程桌面会话本身无法枚举 / 写入
    显示路径（QueryDisplayConfig 返回 code=5）；查询失败时按可用处理，由实际
    调用结果判断。
    """
    if os.name != "nt":
        return False
    try:
        if ctypes.windll.user32.GetSystemMetrics(_SM_REMOTESESSION):
            return False
        k32 = ctypes.windll.kernel32
        wts = ctypes.windll.wtsapi32
        k32.ProcessIdToSessionId.argtypes = [
            wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        k32.ProcessIdToSessionId.restype = wintypes.BOOL
        wts.WTSQuerySessionInformationW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.DWORD)]
        wts.WTSQuerySessionInformationW.restype = wintypes.BOOL
        wts.WTSFreeMemory.argtypes = [ctypes.c_void_p]
        sid = wintypes.DWORD(0)
        if not k32.ProcessIdToSessionId(k32.GetCurrentProcessId(), ctypes.byref(sid)):
            return True
        buf = ctypes.c_void_p()
        size = wintypes.DWORD(0)
        if not wts.WTSQuerySessionInformationW(
                None, sid.value, _WTS_CONNECT_STATE, ctypes.byref(buf), ctypes.byref(size)):
            return True
        try:
            if not buf.value or size.value < ctypes.sizeof(ctypes.c_int):
                return True
            state = int(ctypes.c_int.from_address(buf.value).value)
        finally:
            wts.WTSFreeMemory(buf)
        return state == _WTS_ACTIVE
    except Exception:
        return True


def session_blocks_hdr_switch() -> bool:
    """当前会话是否暂时无法切换 Windows HDR（已断开的远程会话 / 非交互式会话）。"""
    return not session_is_interactive()


class WindowsHdrError(RuntimeError):
    """Windows HDR 读取/切换失败。"""


@dataclass
class WindowsHdrState:
    supported: bool = False
    enabled: bool = False
    display_name: str = ""
    device_path: str = ""
    technology: int = 0
    active_color_mode: int = 0
    limited_by_policy: bool = False
    error: Optional[str] = None

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class _DisplayTarget:
    name: str
    device_path: str
    manufacturer: int
    product: int
    connector: int
    technology: int
    adapter_low: int
    adapter_high: int
    target_id: int
    hdr_supported: bool
    hdr_enabled: bool
    active_color_mode: int
    limited_by_policy: bool
    available: bool

    @property
    def stable_key(self) -> str:
        return (f"{self.device_path}|{self.manufacturer:04X}:{self.product:04X}|"
                f"{self.connector}|{self.technology}")


class _LUID(ctypes.Structure):
    _fields_ = [("LowPart", wintypes.DWORD), ("HighPart", wintypes.LONG)]


class _Rational(ctypes.Structure):
    _fields_ = [("Numerator", wintypes.UINT), ("Denominator", wintypes.UINT)]


class _PathSourceInfo(ctypes.Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
        ("modeInfoIdx", wintypes.UINT),
        ("statusFlags", wintypes.UINT),
    ]


class _PathTargetInfo(ctypes.Structure):
    _fields_ = [
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
        ("modeInfoIdx", wintypes.UINT),
        ("outputTechnology", wintypes.UINT),
        ("rotation", wintypes.UINT),
        ("scaling", wintypes.UINT),
        ("refreshRate", _Rational),
        ("scanLineOrdering", wintypes.UINT),
        ("targetAvailable", wintypes.BOOL),
        ("statusFlags", wintypes.UINT),
    ]


class _PathInfo(ctypes.Structure):
    _fields_ = [
        ("sourceInfo", _PathSourceInfo),
        ("targetInfo", _PathTargetInfo),
        ("flags", wintypes.UINT),
    ]


class _ModeInfo(ctypes.Structure):
    # QueryDisplayConfig 需要与真实结构同样大小的缓冲区；内容不需要解析。
    _fields_ = [("infoType", wintypes.UINT), ("_pad", ctypes.c_byte * 60)]


class _DeviceInfoHeader(ctypes.Structure):
    _fields_ = [
        ("type", wintypes.UINT),
        ("size", wintypes.UINT),
        ("adapterId", _LUID),
        ("id", wintypes.UINT),
    ]


class _TargetDeviceName(ctypes.Structure):
    _fields_ = [
        ("header", _DeviceInfoHeader),
        ("flags", wintypes.UINT),
        ("outputTechnology", wintypes.UINT),
        ("edidManufactureId", wintypes.WORD),
        ("edidProductCodeId", wintypes.WORD),
        ("connectorInstance", wintypes.UINT),
        ("monitorFriendlyDeviceName", wintypes.WCHAR * 64),
        ("monitorDevicePath", wintypes.WCHAR * 128),
    ]


class _ColorInfoV1(ctypes.Structure):
    _fields_ = [
        ("header", _DeviceInfoHeader),
        ("flags", wintypes.UINT),
        ("colorEncoding", wintypes.UINT),
        ("bitsPerColorChannel", wintypes.UINT),
    ]


class _ColorInfoV2(ctypes.Structure):
    _fields_ = [
        ("header", _DeviceInfoHeader),
        ("flags", wintypes.UINT),
        ("colorEncoding", wintypes.UINT),
        ("bitsPerColorChannel", wintypes.UINT),
        ("activeColorMode", wintypes.UINT),
    ]


class _SetHdrState(ctypes.Structure):
    _fields_ = [
        ("header", _DeviceInfoHeader),
        ("enable", wintypes.UINT),
    ]


def _load_user32():
    try:
        return ctypes.WinDLL("user32", use_last_error=True)
    except Exception:
        return None


_user32 = _load_user32() if hasattr(ctypes, "WinDLL") else None
if _user32 is not None:
    _user32.GetDisplayConfigBufferSizes.argtypes = [
        wintypes.UINT, ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT)]
    _user32.GetDisplayConfigBufferSizes.restype = wintypes.LONG
    _user32.QueryDisplayConfig.argtypes = [
        wintypes.UINT, ctypes.POINTER(wintypes.UINT),
        ctypes.POINTER(_PathInfo), ctypes.POINTER(wintypes.UINT),
        ctypes.POINTER(_ModeInfo), ctypes.c_void_p]
    _user32.QueryDisplayConfig.restype = wintypes.LONG
    _user32.DisplayConfigGetDeviceInfo.argtypes = [ctypes.c_void_p]
    _user32.DisplayConfigGetDeviceInfo.restype = wintypes.LONG
    _user32.DisplayConfigSetDeviceInfo.argtypes = [ctypes.c_void_p]
    _user32.DisplayConfigSetDeviceInfo.restype = wintypes.LONG


def _win_error_text(code: int) -> str:
    if code == 5:
        return "没有权限访问当前桌面会话（DisplayConfig 仅支持交互式控制台会话）"
    if code == 87:
        return "系统不支持该 DisplayConfig 请求（需要 Windows 11 24H2 及以上）"
    if code == 31:
        return "显示设备未就绪"
    return f"Win32 错误 {code}"


def _query_paths() -> list[_PathInfo]:
    if _user32 is None:
        raise WindowsHdrError("当前系统不是 Windows，无法控制 Windows HDR")
    last_error = 0
    for _ in range(4):
        path_count = wintypes.UINT(0)
        mode_count = wintypes.UINT(0)
        ret = _user32.GetDisplayConfigBufferSizes(
            QDC_ONLY_ACTIVE_PATHS, ctypes.byref(path_count), ctypes.byref(mode_count))
        if ret != 0:
            raise WindowsHdrError(
                f"读取显示配置失败：{_win_error_text(ret)} (code={ret})")
        paths = (_PathInfo * max(1, path_count.value))()
        modes = (_ModeInfo * max(1, mode_count.value))()
        ret = _user32.QueryDisplayConfig(
            QDC_ONLY_ACTIVE_PATHS,
            ctypes.byref(path_count), paths,
            ctypes.byref(mode_count), modes, None)
        if ret == ERROR_INSUFFICIENT_BUFFER:
            last_error = ret
            continue
        if ret != 0:
            raise WindowsHdrError(
                f"枚举当前显示路径失败：{_win_error_text(ret)} (code={ret})")
        return [paths[i] for i in range(path_count.value)]
    raise WindowsHdrError(
        f"显示配置在枚举期间发生变化（code={last_error}），请重试")


def _make_header(info_type: int, size: int, adapter: _LUID, target_id: int):
    return _DeviceInfoHeader(type=info_type, size=size,
                             adapterId=_LUID(adapter.LowPart, adapter.HighPart),
                             id=target_id)


def _get_target_name(path: _PathInfo) -> _TargetDeviceName:
    pkt = _TargetDeviceName()
    pkt.header = _make_header(_DEVICE_INFO_GET_TARGET_NAME,
                              ctypes.sizeof(_TargetDeviceName),
                              path.targetInfo.adapterId, path.targetInfo.id)
    ret = _user32.DisplayConfigGetDeviceInfo(ctypes.byref(pkt))
    if ret != 0:
        raise WindowsHdrError(f"读取显示器名称失败 (code={ret})")
    return pkt


def _get_color_info(path: _PathInfo) -> tuple[bool, bool, int, bool]:
    """返回 (hdr_supported, hdr_enabled, active_mode, policy_blocked)。"""
    info2 = _ColorInfoV2()
    info2.header = _make_header(_DEVICE_INFO_GET_ADVANCED_COLOR_INFO_2,
                                ctypes.sizeof(_ColorInfoV2),
                                path.targetInfo.adapterId, path.targetInfo.id)
    ret = _user32.DisplayConfigGetDeviceInfo(ctypes.byref(info2))
    if ret == 0:
        flags = int(info2.flags)
        return (
            bool(flags & _HDR_SUPPORTED_FLAG),
            bool(flags & _HDR_USER_ENABLED_FLAG),
            int(info2.activeColorMode),
            bool(flags & _POLICY_BLOCKED_FLAG),
        )
    # 旧版 Windows 回退到 V1；V1 的 bit0/bit1 表示支持/已启用
    info1 = _ColorInfoV1()
    info1.header = _make_header(_DEVICE_INFO_GET_ADVANCED_COLOR_INFO,
                                ctypes.sizeof(_ColorInfoV1),
                                path.targetInfo.adapterId, path.targetInfo.id)
    ret1 = _user32.DisplayConfigGetDeviceInfo(ctypes.byref(info1))
    if ret1 != 0:
        raise WindowsHdrError(
            f"读取 HDR 能力失败：{_win_error_text(ret)} / fallback {ret1}")
    flags = int(info1.flags)
    return (
        bool(flags & 0x1),
        bool(flags & 0x2),
        0,
        bool(flags & 0x8),
    )


def _is_virtual(target: _DisplayTarget) -> bool:
    text = f"{target.name} {target.device_path}".lower()
    return any(hint in text for hint in _VDISPLAY_HINTS)


def _is_remote_display(target: _DisplayTarget) -> bool:
    """是否为远程桌面 / 间接显示虚拟路径（不能用于 HDR 联动）。"""
    text = f"{target.name} {target.device_path}".lower()
    if any(hint in text for hint in _REMOTE_DISPLAY_HINTS):
        return True
    return int(target.technology) == 0xFFFFFFFF


def _select_targets(targets: list[_DisplayTarget]) -> list[_DisplayTarget]:
    """选出应由本程序联动控制的物理 HDR 显示器（排除远程/虚拟屏/内置屏）。"""
    avail = [t for t in targets if t.available and not _is_remote_display(t)]
    if not avail:
        return []
    physical = [t for t in avail if not _is_virtual(t)]
    pool = physical or avail
    hdr_capable = [t for t in pool if t.hdr_supported]
    if hdr_capable:
        pool = hdr_capable
    external = [t for t in pool if not (int(t.technology) & 0x80000000)]
    if external:
        pool = external
    named = [t for t in pool
             if any(h in t.name.lower() for h in _MONITOR_HINTS)]
    return named or pool


def _select_target(targets: list[_DisplayTarget]) -> Optional[_DisplayTarget]:
    selected = _select_targets(targets)
    return selected[0] if selected else None


def _enumerate_targets() -> list[_DisplayTarget]:
    paths = _query_paths()
    out: list[_DisplayTarget] = []
    for path in paths:
        try:
            name_pkt = _get_target_name(path)
            supported, enabled, active_mode, policy = _get_color_info(path)
        except WindowsHdrError:
            continue
        ti = path.targetInfo
        out.append(_DisplayTarget(
            name=(name_pkt.monitorFriendlyDeviceName or "").strip(),
            device_path=(name_pkt.monitorDevicePath or "").strip(),
            manufacturer=int(name_pkt.edidManufactureId),
            product=int(name_pkt.edidProductCodeId),
            connector=int(name_pkt.connectorInstance),
            technology=int(name_pkt.outputTechnology or ti.outputTechnology),
            adapter_low=int(ti.adapterId.LowPart),
            adapter_high=int(ti.adapterId.HighPart),
            target_id=int(ti.id),
            hdr_supported=supported,
            hdr_enabled=enabled,
            active_color_mode=active_mode,
            limited_by_policy=policy,
            available=bool(ti.targetAvailable),
        ))
    return out


def list_displays() -> list[dict]:
    """列出全部活跃显示目标（诊断/测试用，只读）。"""
    try:
        selected_keys = {t.stable_key for t in _select_targets(_enumerate_targets())}
        return [
            {
                "name": t.name, "device_path": t.device_path,
                "manufacturer": f"{t.manufacturer:04X}",
                "product": f"{t.product:04X}", "connector": t.connector,
                "technology": t.technology,
                "available": t.available,
                "hdr_supported": t.hdr_supported,
                "hdr_enabled": t.hdr_enabled,
                "active_color_mode": t.active_color_mode,
                "limited_by_policy": t.limited_by_policy,
                "selected": t.stable_key in selected_keys,
            }
            for t in _enumerate_targets()
        ]
    except Exception as exc:
        return [{"error": str(exc)}]


def query() -> WindowsHdrState:
    """读取当前目标显示器的 Windows HDR 支持与开关状态（不抛异常）。"""
    with _ACTION_LOCK:
        try:
            targets = _enumerate_targets()
            selected = _select_targets(targets)
            if not selected:
                if any(_is_remote_display(t) for t in targets):
                    return WindowsHdrState(error=REMOTE_SESSION_ERROR)
                return WindowsHdrState(error="未找到可用的活跃显示器")
            target = selected[0]
            return WindowsHdrState(
                supported=target.hdr_supported,
                enabled=target.hdr_enabled,
                display_name=target.name,
                device_path=target.device_path,
                technology=target.technology,
                active_color_mode=target.active_color_mode,
                limited_by_policy=target.limited_by_policy,
                error=None,
            )
        except Exception as exc:
            return WindowsHdrState(error=str(exc))


def _read_target_by_key(key: str) -> Optional[_DisplayTarget]:
    for target in _enumerate_targets():
        if target.stable_key == key:
            return target
    return None


def set_enabled(enabled: bool, wait: bool = True, timeout: float = 3.5,
                target_key: Optional[str] = None) -> WindowsHdrState:
    """切换 Windows HDR 并回读校验；多台受控显示器逐台写入并全部校验。"""
    want = bool(enabled)
    with _ACTION_LOCK:
        targets = _enumerate_targets()
        selected = _select_targets(targets)
        if target_key:
            selected = [t for t in selected if t.stable_key == target_key]
        if not selected:
            if any(_is_remote_display(t) for t in targets):
                raise WindowsHdrError(REMOTE_SESSION_ERROR)
            raise WindowsHdrError("未找到可用的活跃显示器")
        if not any(t.hdr_supported for t in selected):
            name = selected[0].name or "当前显示器"
            raise WindowsHdrError(f"显示器「{name}」不支持 Windows HDR")
        if all(t.limited_by_policy for t in selected):
            raise WindowsHdrError("Windows HDR 被系统策略限制，无法切换")
        keys = [t.stable_key for t in selected]
        need_set: list[_DisplayTarget] = []
        for target in selected:
            if not target.hdr_supported or target.limited_by_policy:
                continue
            if target.hdr_enabled != want:
                need_set.append(target)
        for target in need_set:
            pkt = _SetHdrState()
            pkt.header = _make_header(_DEVICE_INFO_SET_HDR_STATE,
                                      ctypes.sizeof(_SetHdrState),
                                      _LUID(target.adapter_low, target.adapter_high),
                                      target.target_id)
            pkt.enable = 1 if want else 0
            ret = _user32.DisplayConfigSetDeviceInfo(ctypes.byref(pkt))
            if ret != 0:
                raise WindowsHdrError(
                    f"切换 Windows HDR 失败：{_win_error_text(ret)} (code={ret})")
        primary = selected[0]
        if not wait or not need_set:
            primary = _read_target_by_key(primary.stable_key) or primary
            return WindowsHdrState(
                supported=primary.hdr_supported, enabled=primary.hdr_enabled,
                display_name=primary.name, device_path=primary.device_path,
                technology=primary.technology,
                active_color_mode=primary.active_color_mode,
                limited_by_policy=primary.limited_by_policy)
        deadline = time.monotonic() + max(0.5, timeout)
        pending = list(keys)
        latest: dict[str, _DisplayTarget] = {}
        while True:
            for key in list(pending):
                try:
                    found = _read_target_by_key(key)
                except WindowsHdrError:
                    found = None
                if found is not None:
                    latest[key] = found
                    if found.hdr_enabled == want:
                        pending.remove(key)
            if not pending:
                break
            if time.monotonic() >= deadline:
                break
            time.sleep(0.12)
        if pending:
            states = []
            for key in pending:
                t = latest.get(key)
                states.append("未知" if t is None else ("开启" if t.hdr_enabled else "关闭"))
            raise WindowsHdrError(
                f"Windows HDR 回读校验失败：已下发{'开启' if want else '关闭'}，"
                f"但系统仍报告 {'/'.join(states)}")
        first = latest.get(keys[0]) or primary
        return WindowsHdrState(
            supported=first.hdr_supported, enabled=want,
            display_name=first.name, device_path=first.device_path,
            technology=first.technology,
            active_color_mode=first.active_color_mode,
            limited_by_policy=first.limited_by_policy)


def action_lock() -> threading.RLock:
    """供上层把「Windows HDR 切换 + 等待显示器信号域」串行化。"""
    return _ACTION_LOCK


if __name__ == "__main__":
    import json
    print("sizeof path/target/color2/set:", ctypes.sizeof(_PathInfo),
          ctypes.sizeof(_TargetDeviceName), ctypes.sizeof(_ColorInfoV2),
          ctypes.sizeof(_SetHdrState))
    print(json.dumps(list_displays(), ensure_ascii=False, indent=2))
    print(query())
