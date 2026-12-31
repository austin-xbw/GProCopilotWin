"""仅关画面（假熄屏）：只关闭显示器面板与背光，Android / Wi‑Fi / Agent 保持在线。

实现路径与 Mimonitor_Toolbox 一致：经无线 ADB 把第三方工具 MtkDirectTool.jar 放到
显示器，再通过 TvService 执行 app_process 读写 MTK 配置键 ``g_audio__audio only``
（0 = 仅关画面 / 音响模式，1 = 正常亮屏）。该工具不随本仓库分发，缺失时功能自动禁用；
本地可把 MtkDirectTool.jar 放到 ``assets/runtime/``（打包时一并带上）或设置环境变量
``GPRO_MTK_TOOL_JAR``。

注意：Settings.Global 里的 ``power_picture_off`` 只是固件写入的镜像，直接改它不会
驱动硬件，因此本模块只走 MTK 配置键。
"""
from __future__ import annotations

import os
import re
import sys
import tempfile
import time
from pathlib import Path
from typing import Optional

from .provisioning import AdbRunner, ProvisionError, locate_adb

AUDIO_ONLY_KEY = "g_audio__audio only"
MTK_TOOL_JAR_NAME = "MtkDirectTool.jar"
REMOTE_DIR = "/sdcard/Download/GProCopilotWin"
REMOTE_JAR_SD = f"{REMOTE_DIR}/{MTK_TOOL_JAR_NAME}"
REMOTE_JAR_CACHE = f"/data/data/mitv.service/cache/{MTK_TOOL_JAR_NAME}"
REMOTE_SCRIPT = f"{REMOTE_DIR}/gpro_screen_off.sh"

_SCRIPT_BODY = """#!/system/bin/sh
export CLASSPATH={jar}
cd /data/data/mitv.service/cache 2>/dev/null
MODE="$1"
if [ "$MODE" = "get" ]; then
  exec /system/bin/app_process /data/data/mitv.service/cache MtkDirectTool get "{key}"
elif [ "$MODE" = "off" ]; then
  exec /system/bin/app_process /data/data/mitv.service/cache MtkDirectTool set "{key}" 0 3
elif [ "$MODE" = "on" ]; then
  exec /system/bin/app_process /data/data/mitv.service/cache MtkDirectTool set "{key}" 1 3
fi
"""

_RESULT_RE = re.compile(r"MtkDirectTool: RESULT: (.+)")
_GET_RE = re.compile(r"GET .*? = (-?\d+)")
_SET_RE = re.compile(r"SET .*? to (-?\d+).*?return: (-?\d+)")

_prepared_hosts: set[str] = set()


def find_mtk_tool_jar() -> Optional[Path]:
    """定位 MtkDirectTool.jar：环境变量 → 打包资源 → 工作区兄弟目录 → 运行目录。"""
    candidates: list[Path] = []
    env = os.environ.get("GPRO_MTK_TOOL_JAR", "").strip()
    if env:
        candidates.append(Path(env))
    roots: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        roots.append(Path(meipass))
    here = Path(__file__).resolve().parent
    roots.extend([here.parent, here.parent.parent, here.parent.parent.parent])
    if getattr(sys, "frozen", False):
        exe_dir = Path(sys.executable).resolve().parent
        roots.extend([exe_dir, exe_dir.parent, exe_dir.parent.parent])
    for root in roots:
        candidates.append(root / "assets" / "runtime" / MTK_TOOL_JAR_NAME)
        candidates.append(root / MTK_TOOL_JAR_NAME)
        candidates.append(root / "Mimonitor_Toolbox" / "assets" / "runtime" / MTK_TOOL_JAR_NAME)
    appdata = os.environ.get("APPDATA", "").strip()
    if appdata:
        candidates.append(Path(appdata) / "GProCopilotWin" / "runtime" / MTK_TOOL_JAR_NAME)
    for path in candidates:
        try:
            if path.is_file() and path.stat().st_size > 1000:
                return path
        except OSError:
            continue
    return None


def _tv_sh(mode: str) -> str:
    """经 TvService 执行显示器上的脚本（命令体不使用真实空格，靠 ${IFS} 分隔）。"""
    return (
        'service call TvService 3 s16 "sh -c eval'
        f'\\${{IFS}}sh\\${{IFS}}{REMOTE_SCRIPT}\\${{IFS}}{mode}"'
    )


def _tv_cp(src: str, dst: str) -> str:
    return (
        'service call TvService 3 s16 "sh -c eval'
        f'\\${{IFS}}cp\\${{IFS}}{src}\\${{IFS}}{dst}"'
    )


def _parse_result(text: str) -> str:
    m = _RESULT_RE.search(text or "")
    return m.group(1).strip() if m else ""


def _run_script(runner: AdbRunner, serial: str, mode: str,
                timeout: float = 10.0, settle: float = 3.0) -> str:
    """执行一次脚本模式（get/off/on），返回 MtkDirectTool 的 RESULT 文本。"""
    runner.shell(serial, "logcat -c", timeout=6.0)
    runner.shell(serial, _tv_sh(mode), timeout=timeout)
    deadline = time.monotonic() + settle
    while time.monotonic() < deadline:
        time.sleep(0.3)
        out = runner.shell(
            serial, "logcat -d | grep 'MtkDirectTool: RESULT' | tail -1", timeout=6.0)
        result = _parse_result(out)
        if result:
            return result
    return ""


def _prepare(runner: AdbRunner, serial: str, host: str, jar: Path) -> tuple[bool, str]:
    """首次使用时把工具与脚本放到显示器；同一进程内按 host 只做一次。"""
    if host in _prepared_hosts:
        return True, ""
    try:
        runner.shell(serial, f"mkdir -p {REMOTE_DIR}", timeout=8.0)
        pushed_jar = runner.run(["-s", serial, "push", str(jar), REMOTE_JAR_SD], timeout=30.0)
        if pushed_jar[0] != 0:
            return False, f"推送 {MTK_TOOL_JAR_NAME} 失败：{(pushed_jar[1] or '')[-120:]}"
        script_text = _SCRIPT_BODY.format(
            jar=REMOTE_JAR_CACHE, key=AUDIO_ONLY_KEY)
        tmp = Path(tempfile.gettempdir()) / f"gpro_screen_off_{os.getpid()}.sh"
        # 必须用 LF 换行：Windows 的文本模式会写成 CRLF，Android sh 无法解析
        tmp.write_bytes(script_text.encode("utf-8"))
        try:
            pushed_sh = runner.run(["-s", serial, "push", str(tmp), REMOTE_SCRIPT], timeout=20.0)
        finally:
            try:
                tmp.unlink()
            except OSError:
                pass
        if pushed_sh[0] != 0:
            return False, f"推送脚本失败：{(pushed_sh[1] or '')[-120:]}"
        runner.shell(serial, _tv_cp(REMOTE_JAR_SD, REMOTE_JAR_CACHE), timeout=12.0)
        # 用一次 GET 验证工具已就位、TvService 可执行
        probe = _run_script(runner, serial, "get")
        m = _GET_RE.search(probe)
        if not m:
            return False, "MtkDirectTool 未能在显示器上运行（需要鸿蒙/小米电视 TvService 环境）"
    except Exception as exc:
        return False, f"准备仅关画面工具失败：{exc}"
    _prepared_hosts.add(host)
    return True, ""


def _connect(runner: AdbRunner, host: str) -> tuple[bool, str, str]:
    try:
        ok, out = runner.connect(host)
    except Exception as exc:
        return False, "", f"无线 ADB 连接异常：{exc}"
    if not ok:
        detail = " ".join(str(out or "").split())[-160:]
        suffix = f"（{detail}）" if detail else ""
        return (False, "",
                "无法连接无线 ADB：请确认显示器已开机且「设置 → 账号与安全 → ADB 调试」为允许"
                + suffix)
    return True, f"{host}:5555", ""


def get_screen_off(host: str, *, runner: Optional[AdbRunner] = None,
                   jar: Optional[Path] = None) -> tuple[bool, str]:
    """读取当前状态：返回 (True, "0"/"1")，0 = 仅关画面，1 = 亮屏。"""
    jar_path = jar or find_mtk_tool_jar()
    if jar_path is None:
        return False, "缺少 MtkDirectTool.jar，无法读取仅关画面状态"
    try:
        runner = runner or AdbRunner(locate_adb())
    except ProvisionError as exc:
        return False, str(exc)
    ok, serial, err = _connect(runner, host)
    if not ok:
        return False, err
    ok, err = _prepare(runner, serial, host, jar_path)
    if not ok:
        return False, err
    result = _run_script(runner, serial, "get")
    m = _GET_RE.search(result)
    if not m:
        return False, f"读取仅关画面状态失败（{result or '无响应'}）"
    return True, m.group(1)


def set_screen_off(host: str, off: bool, *, runner: Optional[AdbRunner] = None,
                   jar: Optional[Path] = None) -> tuple[bool, str]:
    """开启 / 关闭「仅关画面」。成功返回 (True, 说明)。"""
    jar_path = jar or find_mtk_tool_jar()
    if jar_path is None:
        return False, "缺少 MtkDirectTool.jar，无法使用仅关画面"
    try:
        runner = runner or AdbRunner(locate_adb())
    except ProvisionError as exc:
        return False, str(exc)
    ok, serial, err = _connect(runner, host)
    if not ok:
        return False, err
    ok, err = _prepare(runner, serial, host, jar_path)
    if not ok:
        return False, err
    mode = "off" if off else "on"
    want = 0 if off else 1
    last_result = ""

    def _write_once() -> tuple[bool, bool]:
        """执行一次写入，返回 (返回码是否成功, 结果行是否可靠解析)。"""
        nonlocal last_result
        last_result = _run_script(runner, serial, mode)
        m = _SET_RE.search(last_result)
        if m:
            return int(m.group(2)) == 0, True
        return False, False

    def _read_state() -> Optional[int]:
        verify = _run_script(runner, serial, "get")
        vm = _GET_RE.search(verify)
        return int(vm.group(1)) if vm else None

    def _wait_state(timeout: float) -> Optional[int]:
        """轮询硬件回读：面板切换可能异步生效（需数秒），直到读到目标值或超时。"""
        deadline = time.monotonic() + timeout
        actual: Optional[int] = None
        while True:
            actual = _read_state()
            if actual == want or time.monotonic() >= deadline:
                return actual
            time.sleep(0.8)

    def _ok_message() -> str:
        if off:
            return "面板已关闭（仅关画面），Android / Wi‑Fi / Agent 保持在线"
        return "面板已点亮"

    ok_code, parsed = _write_once()
    if parsed and not ok_code:
        # 工具明确返回失败：再写一次，仍失败才上报
        ok_code, parsed = _write_once()
        if parsed and not ok_code:
            return False, f"写入 {AUDIO_ONLY_KEY}={want} 失败（{last_result or '无响应'}）"
    actual = _wait_state(6.0)
    if actual == want:
        return True, _ok_message()
    if not parsed:
        # 结果行不可靠（例如被旧日志干扰或日志缓冲未清）：再写一次并用回读判定
        ok_code, parsed = _write_once()
        if parsed and not ok_code:
            return False, f"写入 {AUDIO_ONLY_KEY}={want} 失败（{last_result or '无响应'}）"
        actual = _wait_state(4.0)
        if actual == want:
            return True, _ok_message()
        if not parsed:
            return False, f"写入 {AUDIO_ONLY_KEY}={want} 失败（{last_result or '无响应'}）"
    return False, f"硬件回读不一致（期望 {want}，实际 {actual if actual is not None else '无响应'}）"


def last_input_tick() -> Optional[int]:
    """Windows 最近一次键鼠输入的 tick（毫秒）；用于假熄屏时检测用户回来了。"""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        class _LastInputInfo(ctypes.Structure):
            _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]

        info = _LastInputInfo()
        info.cbSize = ctypes.sizeof(_LastInputInfo)
        if ctypes.windll.user32.GetLastInputInfo(ctypes.byref(info)):
            return int(info.dwTime)
    except Exception:
        return None
    return None


def reset_cache() -> None:
    """测试用：清空“已向显示器推送过工具”的缓存。"""
    _prepared_hosts.clear()
