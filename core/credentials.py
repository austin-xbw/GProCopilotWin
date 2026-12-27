"""凭据存储：使用 Windows DPAPI 加密 pairing token，仅当前用户可解密。

支持多台显示器：devices.dat 保存凭据列表（第一项为主显示器），
旧版单设备 credentials.dat 自动迁移，保持向后兼容。
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, asdict
from pathlib import Path

import win32crypt

APP_DIR = Path(os.environ.get("APPDATA", Path.home())) / "GProCopilotWin"
CRED_FILE = APP_DIR / "credentials.dat"
DEVICES_FILE = APP_DIR / "devices.dat"
SETTINGS_FILE = APP_DIR / "settings.json"


@dataclass
class AgentCredentials:
    host: str
    device_id: str
    token: str
    port: int = 39876
    device_model: str = ""
    paired_at: float = 0.0
    alias: str = ""

    def validate(self) -> None:
        if not self.host or not re.fullmatch(r"[0-9a-f]{32}", self.device_id.lower()):
            raise ValueError("凭据中的设备标识无效")
        if not re.fullmatch(r"[0-9a-f]{64}", self.token.lower()):
            raise ValueError("凭据中的配对令牌无效")
        if not 1 <= self.port <= 65535:
            raise ValueError("凭据中的端口无效")


def _decrypt(path: Path):
    raw = win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 0)[1]
    return json.loads(raw.decode("utf-8"))


def _encrypt(obj) -> bytes:
    plain = json.dumps(obj, ensure_ascii=False).encode("utf-8")
    return win32crypt.CryptProtectData(plain, "GProCopilotWin", None, None, None, 0)


def _atomic_write(path: Path, data: bytes) -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def load_devices() -> list[AgentCredentials]:
    if DEVICES_FILE.exists():
        try:
            data = _decrypt(DEVICES_FILE)
            items = data if isinstance(data, list) else [data]
            result = []
            for item in items:
                cred = AgentCredentials(**item)
                cred.validate()
                result.append(cred)
            return result
        except Exception:
            return []
    # 从旧版单设备凭据迁移
    if CRED_FILE.exists():
        try:
            cred = AgentCredentials(**_decrypt(CRED_FILE))
            cred.validate()
            save_devices([cred])
            return [cred]
        except Exception:
            return []
    return []


def save_devices(devices: list[AgentCredentials]) -> None:
    seen = set()
    cleaned = []
    for d in devices:
        d.validate()
        if d.device_id.lower() not in seen:
            seen.add(d.device_id.lower())
            cleaned.append(d)
    _atomic_write(DEVICES_FILE, _encrypt([asdict(d) for d in cleaned]))


def load_credentials() -> AgentCredentials | None:
    devices = load_devices()
    return devices[0] if devices else None


def save_credentials(cred: AgentCredentials) -> None:
    cred.validate()
    devices = [d for d in load_devices() if d.device_id.lower() != cred.device_id.lower()]
    devices.insert(0, cred)
    save_devices(devices)
    # 兼容旧版读取路径，移除旧文件避免双份不同步
    if CRED_FILE.exists():
        CRED_FILE.unlink(missing_ok=True)


def remove_device(device_id: str) -> list[AgentCredentials]:
    devices = [d for d in load_devices() if d.device_id.lower() != device_id.lower()]
    save_devices(devices)
    return devices


def set_primary_device(device_id: str) -> list[AgentCredentials]:
    devices = load_devices()
    idx = next((i for i, d in enumerate(devices)
                if d.device_id.lower() == device_id.lower()), None)
    if idx is not None and idx > 0:
        devices.insert(0, devices.pop(idx))
        save_devices(devices)
    return devices


def clear_credentials() -> None:
    for p in (CRED_FILE, DEVICES_FILE):
        if p.exists():
            p.unlink()


def load_settings() -> dict:
    if not SETTINGS_FILE.exists():
        return {}
    try:
        return json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def save_settings(data: dict) -> None:
    _atomic_write(SETTINGS_FILE, json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))
