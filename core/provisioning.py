"""显示器发现与首次配对：局域网扫描 + 无线 ADB 部署 Agent + 随机令牌配对。

流程与 silence1422/GProCopilot 的 AdbProvisioner 一致，配对完成后日常仅走 TCP 39876，
可关闭显示器 ADB 调试。
"""

from __future__ import annotations

import hashlib
import ipaddress
import os
import re
import secrets
import socket
import subprocess
import tempfile
import threading
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Callable, Optional

from .credentials import APP_DIR, AgentCredentials, clear_credentials, save_credentials

AGENT_PACKAGE = "com.silencelee.agent"
AGENT_SERVICE = "com.silencelee.agent.AgentService"
PAIRING_ACTION = "com.silencelee.gprocopilot.agent.IMPORT_PAIRING"
PAIRING_RECEIVER = "com.silencelee.agent.PairingReceiver"
AGENT_APK_BASE = "https://github.com/silence1422/GProCopilotAgent/releases/latest/download"
AGENT_APK_RELEASE = f"{AGENT_APK_BASE}/GProCopilotAgent.apk"
AGENT_APK_SHA256 = f"{AGENT_APK_BASE}/GProCopilotAgent.apk.sha256"
ADB_ZIP_URL = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"
ADB_CACHE = APP_DIR / "runtime" / "platform-tools" / "adb.exe"
APK_CACHE = APP_DIR / "runtime" / "GProCopilotAgent.apk"

# 显示器端为 Android 14（API 34）；低于该版本的设备（如老 Android 电视 4.2）装不上 Agent
MONITOR_MIN_SDK = 30

# ADB 兜底诊断码：供重连逻辑区分「显示器离线/休眠」与「ADB 调试开关被重置 / 授权被撤销」，
# 从而在界面上给出可操作提示，而不是笼统的“连不上”。
ADB_REVIVE_OK = "ok"
ADB_REVIVE_NO_TOOL = "no_tool"
ADB_REVIVE_OFF = "adb_off"              # 5555 端口拒连：主机在线但 ADB 调试已关
ADB_REVIVE_UNREACHABLE = "unreachable"  # 主机不可达：关机 / 休眠 / 不在同一 Wi-Fi
ADB_REVIVE_UNAUTHORIZED = "unauthorized"  # 授权被撤销：需在显示器弹窗点允许
ADB_REVIVE_START_FAILED = "start_failed"


class ProvisionError(Exception):
    pass


def local_subnets() -> list[str]:
    """枚举本机 IPv4 网段（/24），用于局域网 5555 端口探测。"""
    subnets = set()
    try:
        for family, _, _, _, sockaddr in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = sockaddr[0]
            if ip.startswith(("127.", "169.254.", "0.")):
                continue
            subnets.add(str(ipaddress.ip_network(f"{ip}/24", strict=False).network_address))
    except Exception:
        pass
    # UDP 拨号获取默认出口 IP，补足多网卡场景
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("223.5.5.5", 80))
        ip = s.getsockname()[0]
        s.close()
        subnets.add(str(ipaddress.ip_network(f"{ip}/24", strict=False).network_address))
    except Exception:
        pass
    return sorted(subnets)


def _port_open(ip: str, port: int, timeout: float = 0.25) -> Optional[str]:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return ip
    except OSError:
        return None


def _describe_adb_host(host: str, port: int, runner: "AdbRunner") -> dict:
    """连接无线 ADB 读取型号/品牌/Android 版本，判断是否为受支持的显示器。"""
    info = {
        "host": host, "model": "", "brand": "", "sdk": 0, "release": "",
        "via": "adbd", "compatible": False, "reason": "",
    }
    target = f"{host}:{port}"
    ok, detail = runner.connect(host, port)
    if not ok:
        info["reason"] = "无线 ADB 连接失败"
        return info
    try:
        out = runner.shell(
            target,
            "getprop ro.product.brand; getprop ro.product.model; "
            "getprop ro.build.version.sdk; getprop ro.build.version.release",
        )
    finally:
        runner.disconnect(target)
    lines = [ln.strip() for ln in out.replace("\r", "\n").split("\n")]
    vals = []
    for ln in lines:
        if "getprop" in ln or ln.startswith("^") or ln == "":
            continue
        vals.append(ln)
    if len(vals) >= 2:
        info["brand"], info["model"] = vals[0], vals[1]
    try:
        info["sdk"] = int(vals[2]) if len(vals) > 2 else 0
    except ValueError:
        info["sdk"] = 0
    info["release"] = vals[3] if len(vals) > 3 else ""
    if info["sdk"] >= MONITOR_MIN_SDK:
        info["compatible"] = True
    else:
        ver = f"Android {info['release']}" if info["release"] else "Android 版本未知"
        info["reason"] = f"{ver}（API {info['sdk'] or '?'}）过旧，装不上 Agent（需 Android 11+）"
    return info


def scan_monitor_devices(
    progress: Optional[Callable[[str], None]] = None,
) -> list[dict]:
    """扫描局域网并识别 5555 / 39876 主机，返回带型号与兼容性判断的设备列表。

    兼容设备排在前面（优先小米/Redmi、Android 版本高的），不兼容的电视等排在后面以便解释。
    """
    hosts: list[str] = []
    for subnet in local_subnets():
        net = ipaddress.ip_network(f"{subnet}/24")
        hosts.extend(str(ip) for ip in net.hosts())
    hosts = list(dict.fromkeys(hosts))
    adb_hosts: set[str] = set()
    agent_hosts: set[str] = set()
    if progress:
        progress(f"正在扫描 {len(hosts)} 个局域网地址…")
    with ThreadPoolExecutor(max_workers=96) as pool:
        futures = {pool.submit(_port_open, ip, 5555): ip for ip in hosts}
        for fut in as_completed(futures):
            ip = fut.result()
            if ip:
                adb_hosts.add(ip)
    # 已配对 Agent 但关闭了 ADB 的显示器不会出现在 5555，单独扫 39876
    with ThreadPoolExecutor(max_workers=96) as pool:
        futures = {pool.submit(_port_open, ip, 39876, 0.2): ip for ip in hosts
                   if ip not in adb_hosts}
        for fut in as_completed(futures):
            ip = fut.result()
            if ip:
                agent_hosts.add(ip)

    devices: list[dict] = []
    if adb_hosts:
        if progress:
            progress(f"发现 {len(adb_hosts)} 个无线 ADB 端口，正在识别设备型号…")
        try:
            runner = AdbRunner(locate_adb())
        except ProvisionError:
            runner = None
        if runner is not None:
            with ThreadPoolExecutor(max_workers=6) as pool:
                futs = {pool.submit(_describe_adb_host, ip, 5555, runner): ip for ip in adb_hosts}
                for fut in as_completed(futs):
                    try:
                        devices.append(fut.result())
                    except Exception as exc:
                        devices.append({
                            "host": futs[fut], "model": "", "brand": "", "sdk": 0,
                            "release": "", "via": "adbd", "compatible": False,
                            "reason": f"识别失败：{exc}",
                        })
        else:
            for ip in adb_hosts:
                devices.append({
                    "host": ip, "model": "", "brand": "", "sdk": 0, "release": "",
                    "via": "adbd", "compatible": True, "reason": "",
                })
    for ip in agent_hosts:
        devices.append({
            "host": ip, "model": "", "brand": "", "sdk": 0, "release": "",
            "via": "agent", "compatible": True, "reason": "",
        })

    def rank(d: dict):
        brand = (d.get("brand") or "").lower()
        model = (d.get("model") or "").lower()
        is_xiaomi = brand in ("xiaomi", "redmi") or "mitv" in model or "redmi" in model
        return (
            0 if d.get("compatible") else 1,
            0 if d.get("via") == "agent" else 1,
            0 if is_xiaomi else 1,
            -(d.get("sdk") or 0),
            ipaddress.ip_address(d["host"]),
        )

    devices.sort(key=rank)
    return devices


def scan_monitors(progress: Optional[Callable[[str], None]] = None) -> list[str]:
    """兼容旧接口：返回开放 5555 / 39876 的主机地址列表。"""
    return [d["host"] for d in scan_monitor_devices(progress)]


def locate_adb() -> str:
    if ADB_CACHE.exists():
        return str(ADB_CACHE)
    for candidate in (
        os.environ.get("ADB_PATH", ""),
        "adb",
        str(Path.home() / "AppData" / "Local" / "Android" / "Sdk" / "platform-tools" / "adb.exe"),
        r"C:\Program Files\Android\Android Studio\jbr\bin\adb.exe",
    ):
        if not candidate:
            continue
        try:
            r = subprocess.run([candidate, "version"], capture_output=True, timeout=5)
            if r.returncode == 0:
                return candidate
        except Exception:
            continue
    raise ProvisionError("未找到 adb，请先安装 Android Platform-Tools 或在设置中自动下载")


def download_adb(progress: Optional[Callable[[str], None]] = None) -> str:
    if ADB_CACHE.exists():
        return str(ADB_CACHE)
    ADB_CACHE.parent.mkdir(parents=True, exist_ok=True)
    tmp = APP_DIR / "runtime" / "platform-tools.zip"
    if progress:
        progress("正在下载 Android Platform-Tools（adb）…")
    try:
        req = urllib.request.Request(ADB_ZIP_URL, headers={"User-Agent": "GProCopilotWin"})
        with urllib.request.urlopen(req, timeout=90) as resp, open(tmp, "wb") as f:
            while chunk := resp.read(256 * 1024):
                f.write(chunk)
        with zipfile.ZipFile(tmp) as z:
            for name in z.namelist():
                if name.endswith(("adb.exe", "AdbWinApi.dll", "AdbWinUsbApi.dll")):
                    target = ADB_CACHE.parent / Path(name).name
                    with z.open(name) as src, open(target, "wb") as dst:
                        dst.write(src.read())
        tmp.unlink(missing_ok=True)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        raise ProvisionError(f"下载 adb 失败：{exc}") from exc
    if not ADB_CACHE.exists():
        raise ProvisionError("解压后未找到 adb.exe")
    return str(ADB_CACHE)


def download_agent_apk(progress: Optional[Callable[[str], None]] = None) -> str:
    if APK_CACHE.exists() and APK_CACHE.stat().st_size > 10_000:
        return str(APK_CACHE)
    APK_CACHE.parent.mkdir(parents=True, exist_ok=True)
    tmp = APK_CACHE.with_suffix(".apk.tmp")
    if progress:
        progress("正在下载显示器端 Agent APK…")
    try:
        req = urllib.request.Request(AGENT_APK_RELEASE, headers={"User-Agent": "GProCopilotWin"})
        with urllib.request.urlopen(req, timeout=90) as resp, open(tmp, "wb") as f:
            while chunk := resp.read(256 * 1024):
                f.write(chunk)
        if tmp.stat().st_size < 10_000:
            raise ProvisionError("下载的 Agent APK 异常过小")
        # 校验官方 SHA-256，防止下载损坏或被替换
        try:
            sha_req = urllib.request.Request(AGENT_APK_SHA256, headers={"User-Agent": "GProCopilotWin"})
            with urllib.request.urlopen(sha_req, timeout=20) as r:
                expected = r.read().decode("utf-8").split()[0].lower()
            digest = hashlib.sha256(tmp.read_bytes()).hexdigest().lower()
            if digest != expected:
                raise ProvisionError(f"Agent APK 校验失败：期望 {expected[:12]}…，实际 {digest[:12]}…")
        except ProvisionError:
            raise
        except Exception:
            pass  # 校验文件不可达时仍允许安装，但保留体积检查
        os.replace(tmp, APK_CACHE)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        raise ProvisionError(f"下载 Agent APK 失败：{exc}") from exc
    return str(APK_CACHE)


class AdbRunner:
    def __init__(self, adb_path: str, server_port: int = 5039):
        self.adb = adb_path
        self.env = dict(os.environ)
        self.env["ANDROID_ADB_SERVER_PORT"] = str(server_port)

    def run(self, args: list[str], timeout: float = 20.0) -> tuple[int, str]:
        try:
            r = subprocess.run(
                [self.adb] + args, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=timeout, env=self.env,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            return r.returncode, (r.stdout + "\n" + r.stderr).strip()
        except subprocess.TimeoutExpired:
            return -1, "ADB 命令超时"
        except Exception as exc:
            return -1, str(exc)

    def shell(self, serial: str, cmd: str, timeout: float = 15.0) -> str:
        return self.run(["-s", serial, "shell", cmd], timeout)[1]

    def connect(self, host: str, port: int = 5555) -> tuple[bool, str]:
        target = f"{host}:{port}"
        for _ in range(3):
            code, out = self.run(["connect", target], timeout=8.0)
            low = out.lower()
            if "connected to" in low or "already connected" in low:
                _, state = self.run(["-s", target, "get-state"], timeout=5.0)
                if state.strip() == "device":
                    return True, state
            time.sleep(0.4)
        return False, out

    def disconnect(self, serial: str) -> None:
        self.run(["disconnect", serial], timeout=4.0)


def _harden_agent_autostart(runner: "AdbRunner", serial: str) -> None:
    """尽力加固 Agent 的后台保活与开机自启（纯 best-effort，任何失败都静默忽略）。

    - 白名单：Doze 电池优化白名单 + 后台运行 / 前台服务启动 AppOps；
    - 小米 / HyperOS 专有自启动 op（AUTO_START），支持时生效；
    - 显式 pm enable BOOT_COMPLETED 接收器组件，避免被系统置为 disabled。
    """
    try:
        runner.shell(serial, f"pm enable {AGENT_PACKAGE}", timeout=8.0)
    except Exception:
        pass
    try:
        runner.shell(
            serial,
            f"cmd deviceidle whitelist +{AGENT_PACKAGE}; "
            f"cmd appops set {AGENT_PACKAGE} RUN_IN_BACKGROUND allow; "
            f"cmd appops set {AGENT_PACKAGE} RUN_ANY_IN_BACKGROUND allow; "
            f"cmd appops set {AGENT_PACKAGE} START_FOREGROUND allow; "
            f"cmd appops set {AGENT_PACKAGE} AUTO_START allow",
            timeout=10.0,
        )
    except Exception:
        pass
    try:
        out = runner.shell(
            serial,
            "cmd package query-receivers --components -a android.intent.action.BOOT_COMPLETED",
            timeout=8.0,
        )
        comps = [ln.strip() for ln in out.splitlines()
                 if ln.strip().startswith(AGENT_PACKAGE + "/")]
        if not comps:
            comps = [f"{AGENT_PACKAGE}/.BootReceiver"]
        for comp in comps[:4]:
            runner.shell(serial, f"pm enable {comp}", timeout=5.0)
    except Exception:
        pass


def pair_device(
    host: str,
    progress: Optional[Callable[[str], None]] = None,
    adb_path: Optional[str] = None,
    apk_path: Optional[str] = None,
    port: int = 5555,
) -> AgentCredentials:
    """完成一次完整的首次配对，返回可持久化凭据。"""
    def say(msg: str) -> None:
        if progress:
            progress(msg)

    adb = adb_path or locate_adb()
    runner = AdbRunner(adb)
    serial = f"{host}:{port}"

    say("正在连接显示器无线 ADB…")
    ok, detail = runner.connect(host, port)
    if not ok:
        raise ProvisionError(
            f"无法连接 {serial}。请确认显示器已连 Wi-Fi、已开启开发者模式与「ADB 调试 → 允许」，"
            f"并在显示器弹出的授权框中点「允许 / 始终允许」。\nADB 返回：{detail}"
        )
    try:
        # 安装前先核对设备身份，避免把 Agent 装到旧 Android 电视/机顶盒上
        brand = runner.shell(serial, "getprop ro.product.brand").strip()
        model = runner.shell(serial, "getprop ro.product.model").strip()
        release = runner.shell(serial, "getprop ro.build.version.release").strip()
        sdk_raw = runner.shell(serial, "getprop ro.build.version.sdk").strip()
        try:
            sdk = int(sdk_raw)
        except ValueError:
            sdk = 0
        label = " ".join(p for p in (brand, model) if p) or "未知设备"
        ver = f"Android {release}（API {sdk}）" if release else f"API {sdk}"
        if sdk and sdk < MONITOR_MIN_SDK:
            raise ProvisionError(
                f"{serial} 是 {label}，系统为 {ver}，不是受支持的 Redmi 显示器"
                f"（Agent 需要 Android 11+，本显示器为 Android 14）。已取消安装，"
                f"请重新点击「搜索显示器」，选择型号为 MiTV / Redmi 的设备。"
            )
        say(f"已连接 {label} · {ver}")
        apk = apk_path or download_agent_apk(say)
        say("正在安装显示器端 Agent…")
        code, out = runner.run(
            ["-s", serial, "install", "-r", "-d", apk], timeout=90.0
        )
        if code != 0 or "success" not in out.lower():
            if "INSTALL_FAILED_OLDER_SDK" in out:
                raise ProvisionError(
                    f"{label}（{ver}）系统版本过低，装不上 Agent；"
                    f"请确认连接的是显示器而不是电视/机顶盒。"
                )
            raise ProvisionError(f"Agent 安装失败：{out[-300:]}")

        say("正在授予 Agent 权限…")
        runner.shell(serial, f"pm grant {AGENT_PACKAGE} android.permission.WRITE_SECURE_SETTINGS")
        runner.shell(serial, f"pm grant {AGENT_PACKAGE} android.permission.POST_NOTIFICATIONS")
        _harden_agent_autostart(runner, serial)

        say("正在启动 Agent 服务…")
        runner.shell(serial, f"am start-foreground-service -n {AGENT_PACKAGE}/{AGENT_SERVICE}")
        started = False
        for _ in range(15):
            pid = runner.shell(serial, f"pidof {AGENT_PACKAGE}").strip()
            if pid:
                started = True
                break
            time.sleep(0.3)
        if not started:
            raise ProvisionError("Agent 服务未能启动，请重启显示器后重试")

        token = secrets.token_hex(32)
        remote_dir = f"/sdcard/Android/data/{AGENT_PACKAGE}/files"
        runner.shell(serial, f"mkdir -p {remote_dir}")
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as f:
            f.write('{"token":"' + token + '"}\n')
            local_path = f.name
        try:
            code, out = runner.run(
                ["-s", serial, "push", local_path, f"{remote_dir}/pairing.json.tmp"], timeout=30
            )
            if code != 0:
                raise ProvisionError(f"写入配对文件失败：{out[-200:]}")
            runner.shell(serial, f"mv {remote_dir}/pairing.json.tmp {remote_dir}/pairing.json")
        finally:
            os.unlink(local_path)

        say("正在交换配对密钥…")
        code, out = runner.run([
            "-s", serial, "shell",
            f"am broadcast -a {PAIRING_ACTION} -n {AGENT_PACKAGE}/{PAIRING_RECEIVER}",
        ], timeout=20.0)
        m = re.search(r'result=1,\s*data="?OK:([0-9a-f]{32})"?', out)
        if not m:
            raise ProvisionError(f"显示器未确认配对：{out[-250:]}")
        device_id = m.group(1)

        runner.shell(serial, f"am force-stop {AGENT_PACKAGE}")
        time.sleep(0.4)
        runner.shell(serial, f"am start-foreground-service -n {AGENT_PACKAGE}/{AGENT_SERVICE}")

        model = runner.shell(serial, "getprop ro.product.model").strip()
        cred = AgentCredentials(
            host=host, device_id=device_id, token=token, port=39876,
            device_model=model, paired_at=time.time(),
        )
        save_credentials(cred)
        say("配对完成，日常控制不再需要 ADB")
        return cred
    finally:
        runner.disconnect(serial)


def _classify_probe_error(exc: OSError) -> str:
    """把 TCP 预检异常归类为 refused（端口拒连）或 unreachable（超时/不可达）。"""
    if isinstance(exc, ConnectionRefusedError):
        return "refused"
    if getattr(exc, "winerror", None) == 10061 or getattr(exc, "errno", None) in (61, 111):
        return "refused"
    return "unreachable"


def _probe_adb_port(host: str, port: int = 5555, timeout: float = 1.2) -> str:
    """TCP 预检 5555 端口，区分「主机在线但 ADB 未开」与「主机不可达」。"""
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return "open"
    except OSError as exc:
        return _classify_probe_error(exc)


def revive_agent_via_adb(host: str) -> tuple[bool, str, str]:
    """重连连续失败时的 ADB 兜底：连接无线 ADB 并拉起显示器端 Agent 服务。

    返回 ``(是否成功, 诊断码, 中文详情)``，诊断码见 ``ADB_REVIVE_*``：
    - ``adb_off``：显示器在线但 5555 未监听 → 需在显示器上重新打开「ADB 调试」；
    - ``unauthorized``：5555 可达但授权被撤销 → 需在显示器弹窗点「允许」；
    - ``unreachable``：显示器关机 / 休眠 / 不在同一 Wi-Fi；
    - ``start_failed``：ADB 已连上但拉起服务失败或进程未出现。

    等价于手动「重新打开 ADB」：显示器端 Agent 服务被系统杀掉或
    TCP 端口不再监听时，通过 ADB 重启前台服务后由调用方继续 TCP 重连。
    """
    try:
        adb = locate_adb()
    except ProvisionError as exc:
        return False, ADB_REVIVE_NO_TOOL, str(exc)

    port_state = _probe_adb_port(host)
    if port_state == "refused":
        return (False, ADB_REVIVE_OFF,
                "显示器在线但无线 ADB 未开启：请在显示器「设置 → 账号与安全 → ADB 调试」重新设为「允许」")

    serial = f"{host}:5555"
    runner = AdbRunner(adb)
    auth_msg = "显示器尚未授权本机 ADB：请在显示器弹出的授权框点「允许」并勾选「始终允许」"
    try:
        _, out = runner.run(["connect", serial], timeout=6.0)
        low = (out or "").lower()
        if "unauthorized" in low or "unauthenticated" in low or "authenticate" in low:
            return False, ADB_REVIVE_UNAUTHORIZED, auth_msg
        if "refused" in low or "10061" in low or "actively refused" in low:
            return (False, ADB_REVIVE_OFF,
                    "显示器在线但无线 ADB 未开启：请在显示器「设置 → 账号与安全 → ADB 调试」重新设为「允许」")
        if "connected to" not in low and "already connected" not in low:
            return (False, ADB_REVIVE_UNREACHABLE,
                    "连不上显示器网络：显示器可能已关机、休眠或不在同一 Wi-Fi")
        _, state = runner.run(["-s", serial, "get-state"], timeout=5.0)
        st = (state or "").strip().lower()
        if "unauthorized" in st or "authenticate" in st:
            return False, ADB_REVIVE_UNAUTHORIZED, auth_msg
        if st != "device":
            first = st.splitlines()[0] if st else "未知"
            return False, ADB_REVIVE_UNREACHABLE, f"无线 ADB 设备暂不可用（状态：{first}）"

        _harden_agent_autostart(runner, serial)
        code, out2 = runner.run(
            ["-s", serial, "shell",
             f"am start-foreground-service -n {AGENT_PACKAGE}/{AGENT_SERVICE}"],
            timeout=8.0,
        )
        detail = (out2 or "").strip()[-120:]
        if code != 0 or "error" in detail.lower():
            return False, ADB_REVIVE_START_FAILED, f"ADB 拉起 Agent 服务失败：{detail or '无响应'}"
        for _ in range(4):
            _, pid = runner.run(["-s", serial, "shell", f"pidof {AGENT_PACKAGE}"], timeout=4.0)
            if (pid or "").strip():
                return True, ADB_REVIVE_OK, "已通过 ADB 拉起显示器端 Agent 服务"
            time.sleep(0.25)
        return (False, ADB_REVIVE_START_FAILED,
                "ADB 已发出启动指令但 Agent 进程未出现（可能被显示器系统拦截，请在设置中允许 Agent 自启动）")
    except subprocess.TimeoutExpired:
        return False, ADB_REVIVE_UNREACHABLE, "ADB 命令超时，显示器可能已休眠或掉线"
    except Exception as exc:
        return False, ADB_REVIVE_START_FAILED, f"ADB 操作异常：{exc}"
    finally:
        try:
            runner.run(["disconnect", serial], timeout=4.0)
        except Exception:
            pass


def unpair_device() -> None:
    clear_credentials()
