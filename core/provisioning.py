"""显示器发现与首次配对：局域网扫描 + 无线 ADB 部署 Agent + 随机令牌配对。

流程与 silence1422/GProCopilot 的 AdbProvisioner 一致，配对完成后日常仅走 TCP 39876，
可关闭显示器 ADB 调试。
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import re
import secrets
import socket
import struct
import subprocess
import tempfile
import threading
import time
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Optional

from .credentials import (
    APP_DIR, AgentCredentials, clear_credentials, load_settings, save_credentials,
    save_settings,
)

AGENT_PACKAGE = "com.silencelee.agent"
AGENT_SERVICE = "com.silencelee.agent.AgentService"
AGENT_PORT = 39876
PAIRING_ACTION = "com.silencelee.gprocopilot.agent.IMPORT_PAIRING"
PAIRING_RECEIVER = "com.silencelee.agent.PairingReceiver"
AGENT_APK_BASE = "https://github.com/silence1422/GProCopilotAgent/releases/latest/download"
AGENT_APK_RELEASE = f"{AGENT_APK_BASE}/GProCopilotAgent.apk"
AGENT_APK_SHA256 = f"{AGENT_APK_BASE}/GProCopilotAgent.apk.sha256"
AGENT_RELEASE_API = "https://api.github.com/repos/silence1422/GProCopilotAgent/releases/latest"
ADB_ZIP_URL = "https://dl.google.com/android/repository/platform-tools-latest-windows.zip"
ADB_CACHE = APP_DIR / "runtime" / "platform-tools" / "adb.exe"
APK_CACHE = APP_DIR / "runtime" / "GProCopilotAgent.apk"
APK_META = APP_DIR / "runtime" / "GProCopilotAgent.meta.json"
AGENT_APK_CHECK_INTERVAL = 24 * 3600.0  # 自动检查最新 APK 的最小间隔（秒）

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


# ── APK 版本解析（二进制 AndroidManifest.xml / AXML）─────────────────────
ANDROID_VERSION_CODE_RES_ID = 0x0101021B
ANDROID_VERSION_NAME_RES_ID = 0x0101021C


def _decode_len8(data: bytes, pos: int) -> tuple[int, int]:
    first = data[pos]
    if first & 0x80:
        return ((first & 0x7F) << 8) | data[pos + 1], pos + 2
    return first, pos + 1


def _decode_len16(data: bytes, pos: int) -> tuple[int, int]:
    first = struct.unpack_from("<H", data, pos)[0]
    if first & 0x8000:
        second = struct.unpack_from("<H", data, pos + 2)[0]
        return ((first & 0x7FFF) << 16) | second, pos + 4
    return first, pos + 2


def _parse_string_pool(chunk: bytes) -> list[str]:
    if len(chunk) < 28:
        return []
    string_count, _style_count, flags, strings_start, _styles_start = struct.unpack_from(
        "<IIIII", chunk, 8)
    if string_count <= 0 or 28 + string_count * 4 > len(chunk):
        return []
    utf8 = bool(flags & 0x100)
    offsets = struct.unpack_from(f"<{string_count}I", chunk, 28)
    out: list[str] = []
    for off in offsets:
        p = strings_start + off
        try:
            if utf8:
                _u16len, p = _decode_len8(chunk, p)
                byte_len, p = _decode_len8(chunk, p)
                out.append(chunk[p:p + byte_len].decode("utf-8", errors="replace"))
            else:
                char_len, p = _decode_len16(chunk, p)
                out.append(chunk[p:p + char_len * 2].decode("utf-16le", errors="replace"))
        except Exception:
            out.append("")
    return out


def parse_apk_version(apk_path: str | Path) -> Optional[tuple[int, str]]:
    """解析 APK 内二进制 AndroidManifest.xml，返回 (versionCode, versionName)。"""
    try:
        with zipfile.ZipFile(apk_path) as zf:
            data = zf.read("AndroidManifest.xml")
    except Exception:
        return None
    try:
        if len(data) < 8 or struct.unpack_from("<H", data, 0)[0] != 0x0003:
            return None
        total = min(struct.unpack_from("<I", data, 4)[0], len(data))
        strings: list[str] = []
        res_ids: list[int] = []
        pos = 8
        while pos + 8 <= total:
            ctype, hsize, csize = struct.unpack_from("<HHI", data, pos)
            if csize < 8 or pos + csize > total:
                break
            chunk = data[pos:pos + csize]
            if ctype == 0x0001:  # XML string pool
                strings = _parse_string_pool(chunk)
            elif ctype == 0x0180:  # XML resource map
                count = max(0, (csize - hsize) // 4)
                res_ids = list(struct.unpack_from(f"<{count}I", data, pos + hsize))
            elif ctype == 0x0102:  # XML start element
                _ns_idx, name_idx = struct.unpack_from("<II", data, pos + 16)
                el_name = strings[name_idx] if 0 <= name_idx < len(strings) else ""
                if el_name == "manifest":
                    attr_start, attr_size, attr_count = struct.unpack_from(
                        "<HHH", data, pos + 24)
                    base = pos + 16 + attr_start
                    version_code = 0
                    version_name = ""
                    for i in range(attr_count):
                        off = base + i * attr_size
                        if attr_size < 20 or off + 20 > total:
                            break
                        _ns, a_name, raw_val = struct.unpack_from("<III", data, off)
                        _t_size, _res0, _dtype, t_data = struct.unpack_from(
                            "<HBBI", data, off + 12)
                        res_id = res_ids[a_name] if 0 <= a_name < len(res_ids) else 0
                        aname = strings[a_name] if 0 <= a_name < len(strings) else ""
                        if (res_id == ANDROID_VERSION_CODE_RES_ID
                                or aname == "versionCode"):
                            if raw_val != 0xFFFFFFFF and 0 <= raw_val < len(strings):
                                try:
                                    version_code = int(strings[raw_val])
                                except ValueError:
                                    version_code = 0
                            if not version_code:
                                version_code = int(t_data)
                        elif (res_id == ANDROID_VERSION_NAME_RES_ID
                                or aname == "versionName"):
                            idx = raw_val if raw_val != 0xFFFFFFFF else t_data
                            if 0 <= idx < len(strings):
                                version_name = strings[idx]
                    return (version_code, version_name) if version_code > 0 else None
            pos += csize
    except Exception:
        return None
    return None


def _apk_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(256 * 1024):
            h.update(chunk)
    return h.hexdigest()


def _load_apk_meta() -> dict[str, Any]:
    try:
        obj = json.loads(APK_META.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else {}
    except Exception:
        return {}


def _save_apk_meta(meta: dict[str, Any]) -> None:
    try:
        APK_META.parent.mkdir(parents=True, exist_ok=True)
        tmp = APK_META.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, APK_META)
    except OSError:
        pass


def cached_agent_apk_info() -> Optional[dict[str, Any]]:
    """返回本地缓存 APK 的版本信息（path / version_code / version_name / sha256 / tag）。"""
    if not APK_CACHE.exists() or APK_CACHE.stat().st_size < 10_000:
        return None
    meta = _load_apk_meta()
    sha = _apk_sha256(APK_CACHE)
    if not (meta.get("version_code") and meta.get("sha256") == sha):
        parsed = parse_apk_version(APK_CACHE)
        if not parsed:
            return None
        meta = {"version_code": int(parsed[0]), "version_name": parsed[1],
                "sha256": sha, "tag": "", "checked_at": 0.0}
        _save_apk_meta(meta)
    info = dict(meta)
    info["path"] = str(APK_CACHE)
    return info


def fetch_latest_agent_release(timeout: float = 8.0) -> Optional[dict[str, str]]:
    """查询 GitHub 最新 release，返回 {tag, url, sha256}；网络不可达返回 None。"""
    try:
        req = urllib.request.Request(
            AGENT_RELEASE_API,
            headers={"User-Agent": "GProCopilotWin",
                     "Accept": "application/vnd.github+json"},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            obj = json.loads(resp.read().decode("utf-8", errors="replace"))
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    tag = str(obj.get("tag_name") or "")
    url = ""
    digest = ""
    for asset in obj.get("assets") or []:
        if isinstance(asset, dict) and asset.get("name") == "GProCopilotAgent.apk":
            url = str(asset.get("browser_download_url") or "")
            digest = str(asset.get("digest") or "")
            break
    if not url:
        url = AGENT_APK_RELEASE
    if digest.lower().startswith("sha256:"):
        digest = digest.split(":", 1)[1].strip().lower()
    else:
        digest = ""
    return {"tag": tag, "url": url, "sha256": digest}


def _download_apk(url: str, tmp: Path, expected_sha256: str = "",
                  progress: Optional[Callable[[str], None]] = None) -> str:
    """下载 APK 到 tmp 并校验 SHA-256，返回实际摘要；失败抛 ProvisionError。"""
    tmp.parent.mkdir(parents=True, exist_ok=True)
    if progress:
        progress("正在下载显示器端 Agent APK…")
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "GProCopilotWin"})
        with urllib.request.urlopen(req, timeout=90) as resp, open(tmp, "wb") as f:
            while chunk := resp.read(256 * 1024):
                f.write(chunk)
        if tmp.stat().st_size < 10_000:
            raise ProvisionError("下载的 Agent APK 异常过小")
        actual = _apk_sha256(tmp)
        expected = (expected_sha256 or "").strip().lower()
        if not expected and url == AGENT_APK_RELEASE:
            # 兼容没有 asset digest 的响应：回退读取 latest 的 .sha256 文件；不可达不阻断
            try:
                sha_req = urllib.request.Request(
                    AGENT_APK_SHA256, headers={"User-Agent": "GProCopilotWin"})
                with urllib.request.urlopen(sha_req, timeout=20) as r:
                    expected = r.read().decode("utf-8").split()[0].lower()
            except Exception:
                expected = ""
        if expected and actual != expected:
            raise ProvisionError(
                f"Agent APK 校验失败：期望 {expected[:12]}…，实际 {actual[:12]}…")
        return actual
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        if isinstance(exc, ProvisionError):
            raise
        raise ProvisionError(f"下载 Agent APK 失败：{exc}") from exc


def download_agent_apk(progress: Optional[Callable[[str], None]] = None) -> str:
    """返回可安装的本地 Agent APK；缓存缺失/无效时下载最新版本。"""
    if cached_agent_apk_info() is not None:
        return str(APK_CACHE)
    tmp = APK_CACHE.with_suffix(".apk.tmp")
    sha = _download_apk(AGENT_APK_RELEASE, tmp, progress=progress)
    os.replace(tmp, APK_CACHE)
    parsed = parse_apk_version(APK_CACHE)
    if parsed:
        _save_apk_meta({"version_code": int(parsed[0]), "version_name": parsed[1],
                        "sha256": sha, "tag": "", "checked_at": time.time()})
    return str(APK_CACHE)


def ensure_agent_apk_up_to_date(progress: Optional[Callable[[str], None]] = None,
                                force: bool = False) -> Optional[dict[str, Any]]:
    """检查最新 release 是否有更新的 Agent APK，返回目标版本信息（离线时回退缓存）。

    - 上次检查在 AGENT_APK_CHECK_INTERVAL 内时直接使用缓存，不访问网络；
    - GitHub 不可达时沿用已有缓存（可能为 None）；
    - 下载并校验成功后原子替换缓存 APK 与 meta。
    """
    cur = cached_agent_apk_info()
    now = time.time()
    if (cur and not force
            and now - float(cur.get("checked_at") or 0.0) < AGENT_APK_CHECK_INTERVAL):
        return cur
    rel = fetch_latest_agent_release()
    if not rel:
        return cur
    tag = rel.get("tag") or ""
    digest = (rel.get("sha256") or "").lower()
    if cur and cur.get("version_code"):
        if (tag and cur.get("tag") == tag) or (digest and cur.get("sha256") == digest):
            updated = dict(cur)
            updated["checked_at"] = now
            _save_apk_meta({k: updated.get(k) for k in
                            ("version_code", "version_name", "sha256", "tag", "checked_at")})
            return updated
    tmp = APK_CACHE.with_suffix(".apk.tmp")
    try:
        sha = _download_apk(rel.get("url") or AGENT_APK_RELEASE, tmp,
                            expected_sha256=digest, progress=progress)
    except Exception:
        return cur
    parsed = parse_apk_version(tmp)
    if not parsed or parsed[0] <= 0:
        tmp.unlink(missing_ok=True)
        return cur
    os.replace(tmp, APK_CACHE)
    meta = {"version_code": int(parsed[0]), "version_name": parsed[1],
            "sha256": sha, "tag": tag, "checked_at": now}
    _save_apk_meta(meta)
    info = dict(meta)
    info["path"] = str(APK_CACHE)
    return info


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
        """连接无线 ADB。服务端残留 offline 记录时先断开重连，仍失败则重启 adb server，
        避免「already connected」但传输已失效、后续 get-state 一直失败。"""
        target = f"{host}:{port}"
        out = ""
        for attempt in range(3):
            code, out = self.run(["connect", target], timeout=8.0)
            low = out.lower()
            if "connected to" in low or "already connected" in low:
                _, state = self.run(["-s", target, "get-state"], timeout=5.0)
                if state.strip() == "device":
                    return True, state
                # 传输无效：清掉残留记录后重试
                self.run(["disconnect", target], timeout=4.0)
            if attempt >= 1:
                # 前两次仍失败：重启 adb server 清掉僵死传输，再试最后一次
                self.run(["kill-server"], timeout=5.0)
            time.sleep(0.4)
        return False, out

    def disconnect(self, serial: str) -> None:
        self.run(["disconnect", serial], timeout=4.0)


_ADB_TRANSPORT_FAILURES = (
    "error: closed", "device offline", "device not found", "cannot connect",
    "connection refused", "broken pipe", "protocol fault", "more than one device",
    "no devices/emulators found",
)


def _adb_transport_failure(text: str) -> bool:
    low = (text or "").lower()
    return any(m in low for m in _ADB_TRANSPORT_FAILURES)


def _tail_summary(text: str, max_len: int = 200) -> str:
    cleaned = " ".join(str(text or "").split())
    return cleaned[-max_len:]


def wait_tcp_port(host: str, port: int = AGENT_PORT, timeout: float = 4.0,
                  interval: float = 0.2) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        try:
            with socket.create_connection((host, port), timeout=1.0):
                return True
        except OSError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(interval)


def connect_adb_with_retry(host: str, port: int = 5555, initial_delay: float = 0.45,
                           retry_interval: float = 0.5, timeout: float = 9.0,
                           runner: Optional["AdbRunner"] = None) -> tuple[bool, int, str]:
    """带退避重试的 adb connect，吸收临时开启 adb_enabled=1 后 adbd 启动竞态。

    返回 (是否连接成功, 尝试次数, 最后状态/输出摘要)。
    """
    if runner is None:
        try:
            runner = AdbRunner(locate_adb())
        except ProvisionError:
            return False, 0, "no_tool"
    target = f"{host}:{port}"
    if initial_delay > 0:
        time.sleep(initial_delay)
    deadline = time.monotonic() + timeout
    attempts = 0
    last_state = "unknown"
    while True:
        attempts += 1
        _, conn_out = runner.run(["connect", target], timeout=5.0)
        _, state_out = runner.run(["-s", target, "get-state"], timeout=3.0)
        state = (state_out or "").strip().lower()
        if state == "device":
            return True, attempts, "device"
        if state:
            last_state = state.splitlines()[0][:80]
        else:
            last_state = _tail_summary(conn_out, 80) or "unknown"
        if time.monotonic() >= deadline:
            break
        time.sleep(retry_interval)
    return False, attempts, last_state


def _is_package_installed(runner: "AdbRunner", serial: str, package: str = AGENT_PACKAGE) -> bool:
    _, out = runner.run(["-s", serial, "shell", f"pm path {package}"], timeout=8.0)
    return (out or "").strip().startswith("package:")


def _package_pids(runner: "AdbRunner", serial: str, package: str = AGENT_PACKAGE) -> list[str]:
    _, out = runner.run(["-s", serial, "shell", f"pidof {package}"], timeout=5.0)
    return [p for p in (out or "").split() if p.isdigit()]


def upgrade_agent_in_place(host: str, apk_path: str, port: int = 5555,
                           package: str = AGENT_PACKAGE,
                           runner: Optional["AdbRunner"] = None) -> None:
    """保留凭据的原地覆盖安装：install -r -d → 恢复权限/保活 → 启动服务并等待监听。

    不执行 pm clear / 卸载 / 重新配对，显示器端 agent_token.json 与 device_id 保持不变。
    失败抛 ProvisionError。
    """
    if runner is None:
        runner = AdbRunner(locate_adb())
    serial = f"{host}:{port}"
    try:
        _, state_out = runner.run(["-s", serial, "get-state"], timeout=5.0)
        state = (state_out or "").strip().lower()
        if state != "device":
            raise ProvisionError(f"ADB 未连接（{state.splitlines()[0] if state else 'unknown'}）")
        if not os.path.exists(apk_path):
            raise ProvisionError("找不到本地 Agent APK")

        ok_install = False
        last_out = ""
        for attempt in range(2):
            code, out = runner.run(["-s", serial, "install", "-r", "-d", apk_path], timeout=120.0)
            last_out = out
            if code == 0 and "success" in (out or "").lower():
                ok_install = True
                break
            if attempt == 0 and _adb_transport_failure(out):
                connect_adb_with_retry(host, port, initial_delay=0.3, retry_interval=0.5,
                                       timeout=6.0, runner=runner)
                time.sleep(1.0)
                continue
            break
        if not ok_install:
            # 兜底：push 到 /data/local/tmp 后 pm install
            remote = "/data/local/tmp/GProCopilotAgent.apk"
            code, out = runner.run(["-s", serial, "push", apk_path, remote], timeout=60.0)
            if code == 0 and not _adb_transport_failure(out):
                code, out = runner.run(
                    ["-s", serial, "shell", f"pm install -r -d {remote}"], timeout=90.0)
                if code == 0 and "success" in (out or "").lower():
                    ok_install = True
                last_out = out
            runner.run(["-s", serial, "shell", f"rm -f {remote}"], timeout=10.0)
        if not ok_install:
            raise ProvisionError("Agent 安装失败：" + (_tail_summary(last_out) or "无响应"))
        if not _is_package_installed(runner, serial, package):
            raise ProvisionError("Agent 安装后未找到应用包")

        runner.shell(serial, f"pm grant {package} android.permission.WRITE_SECURE_SETTINGS")
        runner.shell(serial, f"pm grant {package} android.permission.POST_NOTIFICATIONS")
        _harden_agent_autostart(runner, serial)
        code, out = runner.run(
            ["-s", serial, "shell",
             f"am start-foreground-service -n {package}/{AGENT_SERVICE}"],
            timeout=10.0,
        )
        low = (out or "").lower()
        if code != 0 or "error" in low or "does not exist" in low:
            raise ProvisionError("Agent 启动失败：" + (_tail_summary(out, 120) or "无响应"))
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline:
            if _package_pids(runner, serial, package):
                break
            time.sleep(0.3)
        if not _package_pids(runner, serial, package):
            raise ProvisionError("Agent 未能启动（未检测到进程）")
        if not wait_tcp_port(host, AGENT_PORT, timeout=5.0):
            raise ProvisionError("Agent 启动后未监听 TCP 端口")
    finally:
        try:
            runner.run(["disconnect", serial], timeout=4.0)
        except Exception:
            pass


def set_adb_enabled_via_shell(host: str, enabled: bool, port: int = 5555,
                              runner: Optional["AdbRunner"] = None) -> bool:
    """兜底通过 ADB shell 写入 global adb_enabled（仅在 v3 会话不可用时使用）。"""
    if runner is None:
        try:
            runner = AdbRunner(locate_adb())
        except ProvisionError:
            return False
    serial = f"{host}:{port}"
    try:
        _, state_out = runner.run(["-s", serial, "get-state"], timeout=4.0)
        if (state_out or "").strip().lower() != "device":
            ok, _attempts, _state = connect_adb_with_retry(
                host, port, initial_delay=0.2, retry_interval=0.4, timeout=5.0, runner=runner)
            if not ok:
                return False
        code, out = runner.run(
            ["-s", serial, "shell",
             f"settings put global adb_enabled {'1' if enabled else '0'}"],
            timeout=10.0,
        )
        low = (out or "").lower()
        rejected = ("unauthorized", "permission denial", "securityexception",
                    "security exception", "unknown command", "device not found",
                    "device offline", "cannot connect", "connection refused")
        if any(m in low for m in rejected):
            return False
        if code == 0:
            return True
        if not enabled:
            # 关闭 adb_enabled 会让 adbd 立即退出：连接切断属于预期结果
            drop = ("error: closed", "broken pipe", "connection reset", "transport closed",
                    "connection closed", "adb: closed")
            return any(m in low for m in drop)
        return False
    except Exception:
        return False
    finally:
        try:
            runner.run(["disconnect", serial], timeout=4.0)
        except Exception:
            pass


def uninstall_agent_via_adb(host: str, package: str = AGENT_PACKAGE, port: int = 5555,
                            runner: Optional["AdbRunner"] = None) -> None:
    """通过无线 ADB 卸载显示器端 Agent（停进程 → 卸载 APK → 清理配对文件/残留 APK）。

    需要显示器已开启网络 ADB；失败抛 ProvisionError。
    """
    if runner is None:
        runner = AdbRunner(locate_adb())
    serial = f"{host}:{port}"
    try:
        ok, _attempts, state = connect_adb_with_retry(
            host, port, initial_delay=0.2, retry_interval=0.5, timeout=8.0, runner=runner)
        if not ok:
            raise ProvisionError(f"无法连接到显示器（ADB：{state or 'unknown'}）")
        runner.run(["-s", serial, "shell", f"am force-stop {package}"], timeout=10.0)
        code, out = runner.run(["-s", serial, "uninstall", package], timeout=30.0)
        low = (out or "").lower()
        already_removed = "not installed" in low or "unknown package" in low
        if not (already_removed or (code == 0 and "success" in low)):
            # force-stop 会把包留在 stopped 状态；卸载失败时尽量重启，避免无法直接控制
            try:
                runner.run(
                    ["-s", serial, "shell",
                     f"am start-foreground-service -n {package}/{AGENT_SERVICE}"],
                    timeout=8.0)
            except Exception:
                pass
            raise ProvisionError(
                "卸载显示器端 Agent 失败：" + (_tail_summary(out) or "无响应"))
        runner.run(
            ["-s", serial, "shell",
             f"rm -rf /sdcard/Android/data/{package} /data/local/tmp/GProCopilotAgent.apk"],
            timeout=15.0)
    finally:
        try:
            runner.run(["disconnect", serial], timeout=4.0)
        except Exception:
            pass


def _pending_adb_map() -> dict[str, str]:
    raw = load_settings().get("pending_adb_restore")
    if not isinstance(raw, dict):
        return {}
    return {k: v for k, v in raw.items() if isinstance(k, str) and isinstance(v, str)}


def mark_pending_adb_restore(device_id: str, host: str) -> None:
    """持久化「原 adb_enabled=0，升级/卸载后需恢复关闭」补偿记录。"""
    s = load_settings()
    m = _pending_adb_map()
    m[device_id.lower()] = host
    s["pending_adb_restore"] = m
    save_settings(s)


def has_pending_adb_restore(device_id: str, host: str) -> bool:
    return _pending_adb_map().get((device_id or "").lower()) == host


def clear_pending_adb_restore(device_id: str, host: str) -> None:
    s = load_settings()
    m = _pending_adb_map()
    if m.get((device_id or "").lower()) != host:
        return
    m.pop((device_id or "").lower(), None)
    if m:
        s["pending_adb_restore"] = m
    else:
        s.pop("pending_adb_restore", None)
    save_settings(s)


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
