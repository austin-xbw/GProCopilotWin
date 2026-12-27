"""多显示器会话管理：支持同时连接两台 Redmi G Pro 27U 并同步控制。

连接稳定性设计（对照 Mac 版 ConnectionCoordinator）：
- 客户端空闲心跳（AgentClient）负责保活与发现静默断线；
- 断开或首次连接失败后自动重连，退避 1s / 2s / 4s / 8s / 12s 封顶，持续重试直到连上；
- 连续失败时兜底尝试通过无线 ADB 重新拉起显示器端 Agent 服务；
- 重连成功通过 on_reconnected 通知窗口（刷新状态、补套自动化预设）。
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from .credentials import (
    AgentCredentials, load_devices, load_settings, remove_device, save_credentials,
    save_devices, save_settings,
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
    want_connected: bool = False
    reconnect_attempt: int = 0
    hint: str = ""          # ADB 兜底给出的可操作提示（完整文案，展示在 tooltip / 日志）
    hint_short: str = ""    # 状态胶囊上的短标签，如「需重开 ADB」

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
        self.want_connected = False
        cli, self.client = self.client, None
        self.controller = None
        self.status = "未连接"
        self.hint = ""
        self.hint_short = ""
        if cli:
            try:
                cli.close()
            except Exception:
                pass


class DisplayManager:
    """管理多个显示器端 Agent 连接及同步广播。"""

    RECONNECT_BACKOFF = (1.0, 2.0, 4.0, 8.0, 12.0)
    # ADB 兜底诊断码 → 状态胶囊上的短标签（仅对用户可操作的原因显示）
    ADB_HINT_SHORT = {
        "adb_off": "需重开 ADB",
        "unauthorized": "待授权 ADB",
    }
    HINT_REPEAT_INTERVAL = 30.0

    def __init__(self, on_change: Callable[[str, Snapshot], None],
                 on_log: Callable[[str, str], None],
                 on_status: Optional[Callable[[str], None]] = None,
                 on_reconnected: Optional[Callable[[str], None]] = None,
                 adb_revive: Optional[Callable[[str], tuple[bool, str]]] = None):
        self._lock = threading.RLock()
        self.on_change = on_change
        self.on_log = on_log
        self.on_status = on_status
        self.on_reconnected = on_reconnected
        self.adb_revive = adb_revive
        self.sessions: dict[str, DisplaySession] = {}
        self._reconnect_stop: dict[str, threading.Event] = {}
        self._reconnect_threads: dict[str, threading.Thread] = {}
        s = load_settings()
        self.sync_enabled: bool = bool(s.get("sync_displays", False))
        self.primary_id: Optional[str] = None
        self.load()

    # ── 凭据与会话 ────────────────────────────────────────────────────
    def load(self) -> None:
        devices = load_devices()
        self._cancel_all_reconnects()
        with self._lock:
            old = list(self.sessions.values())
            self.sessions = {d.device_id.lower(): DisplaySession(d) for d in devices}
            self.primary_id = devices[0].device_id.lower() if devices else None
        for s in old:
            s.close()
        if len(devices) > 1:
            self._log("info", f"已加载 {len(devices)} 台显示器凭据")

    def _log(self, level: str, msg: str) -> None:
        if self.on_log:
            try:
                self.on_log(level, msg)
            except Exception:
                pass

    def _emit_status(self, msg: str) -> None:
        if self.on_status:
            try:
                self.on_status(msg)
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
        self._cancel_reconnect(key)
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
    def _open_session(self, sess: DisplaySession, silent: bool = False) -> None:
        """建立一条新的已认证连接并装入会话；失败抛异常，由调用方决定重试。"""
        cli = AgentClient(sess.cred.host, sess.cred.device_id, sess.cred.token,
                          port=sess.cred.port)
        try:
            cli.connect()
        except Exception:
            try:
                cli.close()
            except Exception:
                pass
            raise
        ctrl = MonitorController(cli)
        ctrl.on_change = lambda snap, k=sess.key: self.on_change(k, snap)
        ctrl.on_log = self.on_log
        ctrl.on_disconnect = lambda exc, k=sess.key, c=cli: self._on_client_lost(k, c, exc)
        with self._lock:
            attached = self.sessions.get(sess.key) is sess and sess.want_connected
            old = sess.client
            if attached:
                sess.client = cli
                sess.controller = ctrl
                sess.status = "已连接"
                sess.reconnect_attempt = 0
                sess.hint = ""
                sess.hint_short = ""
        if not attached:
            ctrl.on_disconnect = None
            try:
                cli.close()
            except Exception:
                pass
            raise RuntimeError("会话已关闭")
        if old is not None and old is not cli:
            try:
                old.close()
            except Exception:
                pass
        if not silent:
            self._log("info", f"已连接 {sess.label} ({sess.cred.host})")
        ctrl.refresh_async("overview")
        threading.Thread(target=ctrl.subscribe, daemon=True).start()
        threading.Thread(target=ctrl.refresh, args=("audio",), daemon=True).start()

    def connect_one(self, key: str, silent: bool = False) -> bool:
        with self._lock:
            sess = self.sessions.get(key)
        if not sess:
            return False
        if sess.connected:
            return True
        self._cancel_reconnect(key)
        sess.want_connected = True
        sess.reconnect_attempt = 0
        sess.status = "连接中"
        try:
            self._open_session(sess, silent=silent)
            return True
        except Exception as exc:
            sess.status = f"连接失败：{exc}"
            self._log("error", f"连接 {sess.label} 失败：{exc}")
            if sess.want_connected:
                self._schedule_reconnect(key)
            return False

    def connect_all(self, silent: bool = False) -> dict[str, bool]:
        with self._lock:
            keys = list(self.sessions.keys())
        return {k: self.connect_one(k, silent=silent) for k in keys}

    def close_all(self) -> None:
        self._cancel_all_reconnects()
        with self._lock:
            sessions = list(self.sessions.values())
        for sess in sessions:
            sess.want_connected = False
        for sess in sessions:
            sess.close()

    def refresh_all(self, scope: str = "overview") -> None:
        for ctrl in self.targets():
            ctrl.refresh_async(scope)

    # ── 断开与自动重连 ────────────────────────────────────────────────
    def _on_client_lost(self, key: str, cli: AgentClient, exc: Exception) -> None:
        with self._lock:
            sess = self.sessions.get(key)
            if sess is None or sess.client is not cli:
                return
            sess.client = None
            sess.controller = None
            sess.status = "连接中断，正在自动重连…"
            want = sess.want_connected
            label = sess.label
        if not want:
            return
        self._emit_status(f"{label} 连接中断（{exc}），正在自动重连…")
        self._schedule_reconnect(key)

    def _cancel_reconnect(self, key: str) -> None:
        with self._lock:
            ev = self._reconnect_stop.pop(key, None)
            self._reconnect_threads.pop(key, None)
        if ev is not None:
            ev.set()

    def _cancel_all_reconnects(self) -> None:
        with self._lock:
            evs = list(self._reconnect_stop.values())
            self._reconnect_stop.clear()
            self._reconnect_threads.clear()
        for ev in evs:
            ev.set()

    def _schedule_reconnect(self, key: str) -> None:
        with self._lock:
            sess = self.sessions.get(key)
            if sess is None or not sess.want_connected or sess.connected:
                return
            old = self._reconnect_stop.pop(key, None)
            if old is not None:
                old.set()
            stop = threading.Event()
            self._reconnect_stop[key] = stop
            th = threading.Thread(target=self._reconnect_loop, args=(key, stop),
                                  daemon=True, name=f"gpro-reconnect-{key[:8]}")
            self._reconnect_threads[key] = th
        th.start()

    def _reconnect_loop(self, key: str, stop: threading.Event) -> None:
        delays = self.RECONNECT_BACKOFF
        attempt = 0
        hint_code = ""
        last_hint_at = 0.0
        while not stop.is_set():
            delay = delays[min(attempt, len(delays) - 1)]
            if stop.wait(delay):
                return
            with self._lock:
                sess = self.sessions.get(key)
                if sess is None or not sess.want_connected or sess.connected:
                    return
            attempt += 1
            # 连续失败后尝试用 ADB 拉起显示器端 Agent（等同手动重开 ADB，自动完成）
            if attempt >= 2 and (attempt == 2 or attempt % 4 == 0):
                ok_adb, adb_code, detail = self._adb_revive_once(sess.cred.host)
                if stop.is_set():
                    return
                if ok_adb:
                    hint_code = ""
                    self._log("info", f"{sess.label} TCP 重连未成功，{detail}")
                else:
                    now = time.monotonic()
                    short = self.ADB_HINT_SHORT.get(adb_code, "")
                    if adb_code != hint_code or now - last_hint_at >= self.HINT_REPEAT_INTERVAL:
                        hint_code = adb_code
                        last_hint_at = now
                        self._log(
                            "info",
                            f"自动重连 {sess.label}：ADB 兜底未生效（{detail}），继续重试 TCP",
                        )
                        with self._lock:
                            sess.hint = detail
                            sess.hint_short = short
                        if short:
                            self._emit_status(f"{sess.label} 需要处理：{detail}")
            try:
                self._open_session(sess, silent=True)
            except Exception as exc:
                with self._lock:
                    sess.reconnect_attempt = attempt
                    sess.status = f"重连中（第 {attempt} 次未成功）"
                if attempt == 1 or attempt % 4 == 0:
                    self._log("warn", f"自动重连 {sess.label} 暂未成功（第 {attempt} 次）：{exc}")
                continue
            with self._lock:
                if self._reconnect_stop.get(key) is stop:
                    self._reconnect_stop.pop(key, None)
                    self._reconnect_threads.pop(key, None)
                sess.hint = ""
                sess.hint_short = ""
            self._log("info", f"已重新连接 {sess.label} ({sess.cred.host})")
            self._emit_status(f"已重新连接 {sess.label} ({sess.cred.host})")
            if self.on_reconnected:
                try:
                    self.on_reconnected(key)
                except Exception as exc:
                    self._log("warn", f"重连回调异常：{exc}")
            return

    def _adb_revive_once(self, host: str) -> tuple[bool, str, str]:
        """执行一次 ADB 兜底，兼容返回 (ok, detail)、(ok, code, detail) 或 bool 的注入实现。"""
        fn = self.adb_revive
        if fn is None:
            def fn(h: str) -> tuple[bool, str, str]:
                from . import provisioning
                return provisioning.revive_agent_via_adb(h)
        try:
            result = fn(host)
            if isinstance(result, tuple):
                if len(result) >= 3:
                    return bool(result[0]), str(result[1]), str(result[2])
                if len(result) == 2:
                    ok = bool(result[0])
                    return ok, ("ok" if ok else "failed"), str(result[1])
            ok = bool(result)
            if ok:
                return True, "ok", "已通过 ADB 拉起显示器端 Agent 服务"
            return False, "failed", "ADB 未生效"
        except Exception as exc:
            return False, "failed", str(exc)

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
