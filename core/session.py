"""多显示器会话管理：支持同时连接两台 Redmi G Pro 27U 并同步控制。"""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import Callable, Optional

from .credentials import (
    AgentCredentials, load_devices, load_settings, remove_device, save_credentials,
    save_devices, save_settings, set_primary_device,
)
from .pipeline import MonitorController
from .protocol import AgentClient
from .snapshot import Snapshot


@dataclass
class DisplaySession:
    cred: AgentCredentials
    client: Optional[AgentClient] = None
    controller: Optional[MonitorController] = None
    status: str = "未连接"

    @property
    def key(self) -> str:
        return self.cred.device_id.lower()

    @property
    def label(self) -> str:
        return self.cred.alias or self.cred.device_model or self.cred.host

    @property
    def connected(self) -> bool:
        return bool(self.client and self.client.is_authenticated and self.controller)

    def close(self) -> None:
        if self.client:
            try:
                self.client.close()
            except Exception:
                pass
        self.client = None
        self.controller = None
        self.status = "未连接"


class DisplayManager:
    """管理多个显示器端 Agent 连接及同步广播。"""

    def __init__(self, on_change: Callable[[str, Snapshot], None],
                 on_log: Callable[[str, str], None]):
        self._lock = threading.RLock()
        self.on_change = on_change
        self.on_log = on_log
        self.sessions: dict[str, DisplaySession] = {}
        s = load_settings()
        self.sync_enabled: bool = bool(s.get("sync_displays", False))
        self.primary_id: Optional[str] = None
        self.load()

    # ── 凭据与会话 ────────────────────────────────────────────────────
    def load(self) -> None:
        devices = load_devices()
        with self._lock:
            for s in self.sessions.values():
                s.close()
            self.sessions = {d.device_id.lower(): DisplaySession(d) for d in devices}
            self.primary_id = devices[0].device_id.lower() if devices else None
        if len(devices) > 1:
            self._log("info", f"已加载 {len(devices)} 台显示器凭据")

    def _log(self, level: str, msg: str) -> None:
        if self.on_log:
            try:
                self.on_log(level, msg)
            except Exception:
                pass

    def add_device(self, cred: AgentCredentials) -> DisplaySession:
        cred.validate()
        save_credentials(cred)
        with self._lock:
            sess = DisplaySession(cred)
            self.sessions[sess.key] = sess
            self.primary_id = sess.key
        return sess

    def remove_device(self, key: str) -> None:
        with self._lock:
            sess = self.sessions.pop(key, None)
            if sess:
                sess.close()
            remaining = remove_device(key)
            if self.primary_id == key:
                self.primary_id = remaining[0].device_id.lower() if remaining else None

    def set_primary(self, key: str) -> None:
        with self._lock:
            if key not in self.sessions:
                return
            self.primary_id = key
            ordered = [self.sessions[key]] + [s for k, s in self.sessions.items() if k != key]
            save_devices([s.cred for s in ordered])

    def set_alias(self, key: str, alias: str) -> None:
        with self._lock:
            sess = self.sessions.get(key)
            if not sess:
                return
            sess.cred.alias = alias.strip()
            self._save_all_creds()

    def set_sync(self, enabled: bool) -> None:
        self.sync_enabled = bool(enabled)
        s = load_settings()
        s["sync_displays"] = self.sync_enabled
        save_settings(s)
        self._log("info", "双显示器同步已" + ("开启" if self.sync_enabled else "关闭"))

    def _save_all_creds(self) -> None:
        with self._lock:
            save_devices([s.cred for s in self.sessions.values()])

    # ── 连接 ──────────────────────────────────────────────────────────
    def connect_one(self, key: str, silent: bool = False) -> bool:
        with self._lock:
            sess = self.sessions.get(key)
        if not sess:
            return False
        if sess.connected:
            return True
        sess.status = "连接中"
        try:
            cli = AgentClient(sess.cred.host, sess.cred.device_id, sess.cred.token,
                              port=sess.cred.port)
            cli.connect()
            ctrl = MonitorController(cli)
            ctrl.on_change = lambda snap, k=key: self.on_change(k, snap)
            ctrl.on_log = self.on_log
            with self._lock:
                sess.client = cli
                sess.controller = ctrl
                sess.status = "已连接"
            ctrl.refresh_async("overview")
            threading.Thread(target=ctrl.subscribe, daemon=True).start()
            threading.Thread(target=ctrl.refresh, args=("audio",), daemon=True).start()
            if not silent:
                self._log("info", f"已连接 {sess.label} ({sess.cred.host})")
            return True
        except Exception as exc:
            sess.status = f"连接失败：{exc}"
            self._log("error", f"连接 {sess.label} 失败：{exc}")
            return False

    def connect_all(self, silent: bool = False) -> dict[str, bool]:
        with self._lock:
            keys = list(self.sessions.keys())
        return {k: self.connect_one(k, silent=silent) for k in keys}

    def close_all(self) -> None:
        with self._lock:
            for sess in self.sessions.values():
                sess.close()

    def refresh_all(self, scope: str = "overview") -> None:
        for ctrl in self.targets():
            ctrl.refresh_async(scope)

    # ── 目标选择与广播 ────────────────────────────────────────────────
    def all_sessions(self) -> list[DisplaySession]:
        with self._lock:
            return list(self.sessions.values())

    def connected_sessions(self) -> list[DisplaySession]:
        with self._lock:
            return [s for s in self.sessions.values() if s.connected]

    def primary_session(self) -> Optional[DisplaySession]:
        with self._lock:
            sess = self.sessions.get(self.primary_id or "")
            if sess and sess.connected:
                return sess
            return next((s for s in self.sessions.values() if s.connected), None)

    def targets(self) -> list[MonitorController]:
        """返回本次控制命令的目标：同步开启时全部已连接显示器，否则仅主显示器。"""
        if self.sync_enabled:
            return [s.controller for s in self.connected_sessions() if s.controller]
        p = self.primary_session()
        return [p.controller] if p and p.controller else []

    def broadcast(self, fn: Callable[[MonitorController], None]) -> dict[str, Optional[str]]:
        """对目标显示器执行命令，返回各设备的错误（None 表示成功）。"""
        results: dict[str, Optional[str]] = {}
        for ctrl in self.targets():
            key = ctrl.client.device_id.lower()
            try:
                fn(ctrl)
                results[key] = None
            except Exception as exc:
                results[key] = str(exc)
                self._log("error", f"同步控制 {key[:8]} 失败：{exc}")
        return results
