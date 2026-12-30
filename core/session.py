"""多显示器会话管理：支持同时连接两台 Redmi G Pro 27U 并同步控制。

连接稳定性设计（对照 Mac 版 ConnectionCoordinator）：
- 客户端空闲心跳（AgentClient）负责保活与发现静默断线；
- 断开或首次连接失败后自动重连，退避 1s / 2s / 4s / 8s / 12s 封顶，持续重试直到连上；
- 连续失败时兜底尝试通过无线 ADB 重新拉起显示器端 Agent 服务；
- 重连成功通过 on_reconnected 通知窗口（刷新状态、补套自动化预设）。
"""

from __future__ import annotations

import os
import random
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from . import provisioning
from .credentials import (
    AgentCredentials, load_devices, load_settings, remove_device, save_credentials,
    save_devices, save_settings,
)
from .errors import (
    DiagnosticErrorDetail, STAGE_IDLE, STAGE_REQUEST, STAGE_TCP_CONNECT, classify_error,
)
from .pipeline import MonitorController
from .protocol import AgentClient, ProtocolError, RequestTimeout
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
    last_error_detail: Optional[DiagnosticErrorDetail] = None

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

    # 退避基线（秒）：与 Mac 版一致 3 / 8 / 20 / 60 / 120，并叠加 ±10% 抖动
    RECONNECT_BACKOFF = (3.0, 8.0, 20.0, 60.0, 120.0)
    RECONNECT_JITTER = 0.10
    # 休眠唤醒后对已连接会话做一次快速探活的超时（秒）
    LIVENESS_TIMEOUT = 1.8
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
                 adb_revive: Optional[Callable[[str], tuple[bool, str]]] = None,
                 agent_auto_upgrade: Optional[bool] = None,
                 agent_apk_provider: Optional[Callable[[], Optional[dict]]] = None,
                 agent_upgrade_state: Optional[Callable[[str, str, str], None]] = None):
        self._lock = threading.RLock()
        self.on_change = on_change
        self.on_log = on_log
        self.on_status = on_status
        self.on_reconnected = on_reconnected
        self.adb_revive = adb_revive
        if agent_auto_upgrade is None:
            # 测试环境可置 GPRO_AGENT_AUTO_UPGRADE=0 避免连接后访问 GitHub
            agent_auto_upgrade = os.environ.get("GPRO_AGENT_AUTO_UPGRADE", "1") != "0"
        self.agent_auto_upgrade = bool(agent_auto_upgrade)
        self.agent_apk_provider = agent_apk_provider
        self.agent_upgrade_state = agent_upgrade_state
        self._upgrade_in_progress: set[str] = set()
        self._failed_upgrades: set[str] = set()
        self.sessions: dict[str, DisplaySession] = {}
        self._reconnect_stop: dict[str, threading.Event] = {}
        self._reconnect_threads: dict[str, threading.Thread] = {}
        self.last_sleep_at: Optional[float] = None
        self.last_wake_at: Optional[float] = None
        s = load_settings()
        self.sync_enabled: bool = bool(s.get("sync_displays", False))
        self.primary_id: Optional[str] = None
        # 远程桌面会话配置冻结：对所有现有及新建立的控制器生效
        self.writes_frozen: bool = False
        self.load()

    def set_writes_frozen(self, frozen: bool) -> None:
        """冻结 / 解冻全部显示器配置写入（远程会话期间使用）。"""
        self.writes_frozen = bool(frozen)
        for sess in self.all_sessions():
            if sess.controller is not None:
                try:
                    sess.controller.set_writes_frozen(self.writes_frozen)
                except Exception:
                    pass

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
        except Exception as exc:
            detail = cli.last_failure_detail or classify_error(exc, STAGE_TCP_CONNECT)
            with self._lock:
                sess.last_error_detail = detail
            try:
                cli.close()
            except Exception:
                pass
            raise
        ctrl = MonitorController(cli)
        ctrl.set_writes_frozen(self.writes_frozen)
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
                sess.last_error_detail = None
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
        # 恢复此前未完成的「关闭显示器网络调试」补偿（升级/卸载中断遗留）
        # 远程会话配置冻结期间跳过，保留补偿标记待解冻后下次连接再执行
        if (not self.writes_frozen
                and provisioning.has_pending_adb_restore(sess.cred.device_id, sess.cred.host)):
            try:
                ctrl.set_setting("adb_enabled", "0")
                provisioning.clear_pending_adb_restore(sess.cred.device_id, sess.cred.host)
                self._log("info", f"已恢复此前未完成的关闭 ADB 设置（{sess.label}）")
            except Exception as exc:
                self._log("warn", f"恢复待关闭的 ADB 设置失败（{sess.label}）：{exc}")
        # 重连/启动连接成功后检查 Agent 是否需要升级（后台执行，不阻塞连接流程）
        if self.agent_auto_upgrade:
            threading.Thread(target=self._maybe_upgrade_agent, args=(sess.key,),
                             daemon=True, name=f"gpro-upgrade-{sess.key[:8]}").start()

    def connect_one(self, key: str, silent: bool = False) -> bool:
        with self._lock:
            sess = self.sessions.get(key)
        if not sess:
            return False
        if sess.connected:
            # 已连接时手动点击重新连接：清除自动升级失败冷却并立即重试检查
            with self._lock:
                self._failed_upgrades = {
                    k for k in self._failed_upgrades if not k.startswith(key + "|")}
            if self.agent_auto_upgrade and key not in self._upgrade_in_progress:
                threading.Thread(target=self._maybe_upgrade_agent, args=(key,),
                                 daemon=True, name=f"gpro-upgrade-{key[:8]}").start()
            return True
        self._cancel_reconnect(key)
        with self._lock:
            # 用户手动重连：清除此前自动升级失败的冷却记录，允许立即再试
            self._failed_upgrades = {
                k for k in self._failed_upgrades if not k.startswith(key + "|")}
        sess.want_connected = True
        sess.reconnect_attempt = 0
        sess.status = "连接中"
        try:
            self._open_session(sess, silent=silent)
            return True
        except Exception as exc:
            detail = sess.last_error_detail or classify_error(exc, STAGE_TCP_CONNECT)
            with self._lock:
                sess.last_error_detail = detail
                if not detail.retryable:
                    # 配对失效 / 身份变化 / 权限被拒等：自动重试无意义，交给用户处理
                    sess.want_connected = False
                    sess.status = f"无法自动重连：{detail.user_message}"
                    sess.hint = detail.user_message
                    sess.hint_short = ""
                else:
                    sess.status = f"连接失败：{exc}"
            self._log(
                "error",
                f"连接 {sess.label} 失败：{exc}（{detail.log_summary}）")
            if sess.want_connected:
                self._schedule_reconnect(key)
            else:
                self._emit_status(
                    f"{sess.label} 无法自动重连：{detail.user_message}，请重新配对或检查设置")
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
    def reconnect_delay(self, attempt: int) -> float:
        """第 attempt 次（从 0 起）重连等待时间：指数退避基线 × ±10% 抖动。"""
        delays = self.RECONNECT_BACKOFF
        base = float(delays[min(max(int(attempt), 0), len(delays) - 1)])
        jitter = 1.0 + random.uniform(-self.RECONNECT_JITTER, self.RECONNECT_JITTER)
        return max(0.0, base * jitter)

    def _on_client_lost(self, key: str, cli: AgentClient, exc: Exception) -> None:
        detail = getattr(cli, "last_failure_detail", None) or classify_error(exc, STAGE_IDLE)
        with self._lock:
            sess = self.sessions.get(key)
            if sess is None or sess.client is not cli:
                return
            sess.client = None
            sess.controller = None
            sess.status = "连接中断，正在自动重连…"
            sess.last_error_detail = detail
            want = sess.want_connected
            label = sess.label
        self._log("warn", f"{label} 连接中断诊断：{detail.log_summary}")
        if not want:
            return
        if not detail.retryable:
            with self._lock:
                sess.want_connected = False
                sess.status = f"无法自动重连：{detail.user_message}"
                sess.hint = detail.user_message
                sess.hint_short = ""
            self._log("error", f"{label} 连接中断且不可自动重试：{detail.user_message}")
            self._emit_status(f"{label} 无法自动重连：{detail.user_message}，请重新配对或检查设置")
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

    def _schedule_reconnect(self, key: str, immediate: bool = False) -> None:
        with self._lock:
            sess = self.sessions.get(key)
            if sess is None or not sess.want_connected or sess.connected:
                return
            old = self._reconnect_stop.pop(key, None)
            if old is not None:
                old.set()
            stop = threading.Event()
            self._reconnect_stop[key] = stop
            th = threading.Thread(target=self._reconnect_loop, args=(key, stop, immediate),
                                  daemon=True, name=f"gpro-reconnect-{key[:8]}")
            self._reconnect_threads[key] = th
        th.start()

    def _reconnect_loop(self, key: str, stop: threading.Event,
                        immediate: bool = False) -> None:
        attempt = 0
        hint_code = ""
        last_hint_at = 0.0
        while not stop.is_set():
            delay = 0.0 if (immediate and attempt == 0) else self.reconnect_delay(attempt)
            if stop.wait(delay):
                return
            with self._lock:
                sess = self.sessions.get(key)
                if sess is None or not sess.want_connected or sess.connected:
                    return
                upgrading = key in self._upgrade_in_progress
            if upgrading:
                # Agent 自动升级期间暂停重连，升级流程会自行重建会话
                if stop.wait(0.5):
                    return
                continue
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
                detail = sess.last_error_detail or classify_error(exc, STAGE_TCP_CONNECT)
                with self._lock:
                    sess.reconnect_attempt = attempt
                    sess.last_error_detail = detail
                    if not detail.retryable:
                        sess.want_connected = False
                        sess.status = f"无法自动重连：{detail.user_message}"
                        sess.hint = detail.user_message
                        sess.hint_short = ""
                    else:
                        sess.status = f"重连中（第 {attempt} 次未成功）"
                if not detail.retryable:
                    self._log(
                        "error",
                        f"自动重连 {sess.label} 已停止：{detail.user_message}"
                        f"（{detail.log_summary}）")
                    self._emit_status(
                        f"{sess.label} 无法自动重连：{detail.user_message}，请重新配对或检查设置")
                    with self._lock:
                        if self._reconnect_stop.get(key) is stop:
                            self._reconnect_stop.pop(key, None)
                            self._reconnect_threads.pop(key, None)
                    return
                if attempt == 1 or attempt % 4 == 0:
                    self._log(
                        "warn",
                        f"自动重连 {sess.label} 暂未成功（第 {attempt} 次）：{exc}"
                        f"（{detail.log_summary}）")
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

    # ── 系统休眠 / 唤醒后的即时探活 ───────────────────────────────────
    def note_system_sleep(self) -> None:
        self.last_sleep_at = time.time()

    def handle_system_wake(self, timeout: Optional[float] = None) -> None:
        """系统从休眠恢复：已连接会话立即 ping 探活，僵死会话拆掉重建；
        正在等待退避重连的会话跳过等待，立即尝试一次。"""
        self.last_wake_at = time.time()
        to = float(self.LIVENESS_TIMEOUT if timeout is None else timeout)
        with self._lock:
            sessions = list(self.sessions.values())
        connected = [s for s in sessions if s.connected]
        pending = [s for s in sessions if s.want_connected and not s.connected]
        self._log(
            "info",
            f"系统唤醒：探活 {len(connected)} 条已连接会话，立即重连 {len(pending)} 条待连接会话")
        for sess in connected:
            threading.Thread(target=self._probe_session_after_wake, args=(sess, to),
                             daemon=True, name=f"gpro-wake-{sess.key[:8]}").start()
        for sess in pending:
            self._cancel_reconnect(sess.key)
            self._schedule_reconnect(sess.key, immediate=True)

    def _probe_session_after_wake(self, sess: DisplaySession, timeout: float) -> bool:
        with self._lock:
            cli = (sess.client
                   if self.sessions.get(sess.key) is sess and sess.connected else None)
        if cli is None:
            return False
        try:
            cli.request("ping", timeout=timeout)
        except Exception as exc:
            detail = classify_error(
                exc, STAGE_REQUEST if isinstance(exc, RequestTimeout) else STAGE_IDLE)
            if not detail.retryable:
                # 唤醒探活失败一律按可重连处理，由后续握手决定是否真的不可恢复
                detail = DiagnosticErrorDetail(
                    category=detail.category, stage=detail.stage,
                    os_error=detail.os_error, detail=detail.detail, retryable=True)
            with self._lock:
                same = self.sessions.get(sess.key) is sess and sess.client is cli
            if same:
                self._log(
                    "warn",
                    f"系统唤醒：{sess.label} 探活失败（{detail.log_summary}），拆掉旧连接并自动重连")
                cli.last_failure_detail = detail
                try:
                    cli.abort(ProtocolError(f"系统唤醒探活失败：{exc}"))
                except Exception:
                    pass
            return False
        with self._lock:
            same = self.sessions.get(sess.key) is sess and sess.client is cli
        if same:
            sess.reconnect_attempt = 0
            ctrl = sess.controller
        else:
            ctrl = None
        self._log("info", f"系统唤醒：{sess.label} 连接探活正常")
        if ctrl is not None:
            ctrl.refresh_async("overview")
        return True

    # ── 显示器端 Agent 自动升级（重连/启动连接后检查）──────────────────
    def _emit_upgrade_state(self, key: str, state: str, message: str = "") -> None:
        cb = self.agent_upgrade_state
        if cb:
            try:
                cb(key, state, message)
            except Exception:
                pass

    def _maybe_upgrade_agent(self, key: str) -> None:
        """检查握手版本与最新 APK 版本，旧版时走 ADB 原地覆盖升级（保留配对凭据）。"""
        if not self.agent_auto_upgrade:
            return
        # 仅做互斥登记，不长期持锁
        with self._lock:
            sess = self.sessions.get(key)
            if sess is None or not sess.connected or key in self._upgrade_in_progress:
                return
            cli = sess.client
            remote = cli.agent_version_code if cli else 0
            self._upgrade_in_progress.add(key)
        try:
            if remote <= 0:
                return  # 旧版 Agent 未上报 versionCode：无法安全比较，跳过自动升级
            provider = self.agent_apk_provider or provisioning.ensure_agent_apk_up_to_date
            try:
                info = provider()
            except Exception as exc:
                self._log("warn", f"检查显示器端 Agent 更新失败：{exc}")
                return
            if not isinstance(info, dict):
                return
            target = info.get("version_code")
            apk_path = info.get("path")
            if not isinstance(target, int) or target <= 0 or not apk_path:
                return
            if remote >= target:
                return
            attempt_key = f"{key}|{sess.cred.host}|{remote}->{target}"
            with self._lock:
                if attempt_key in self._failed_upgrades:
                    return
            target_name = info.get("version_name") or ""
            desc = f"{target_name} ({target})" if target_name else f"versionCode {target}"
            self._log(
                "info",
                f"检测到 {sess.label} 的显示器端 Agent 版本较旧"
                f"（versionCode {remote} < {target}），开始自动升级到 {desc}…",
            )
            self._emit_upgrade_state(key, "upgrading", desc)
            ok, detail = self._perform_agent_upgrade(sess, str(apk_path), target)
            if ok:
                self._log(
                    "info",
                    f"{sess.label} 的显示器端 Agent 已自动升级到 {desc} 并恢复连接",
                )
                self._emit_upgrade_state(key, "succeeded", desc)
            else:
                with self._lock:
                    self._failed_upgrades.add(attempt_key)
                self._log("error", f"{sess.label} 的显示器端 Agent 自动升级失败：{detail}")
                self._emit_upgrade_state(key, "failed", detail)
        except Exception as exc:
            self._log("warn", f"显示器端 Agent 自动升级异常：{exc}")
            self._emit_upgrade_state(key, "failed", str(exc))
        finally:
            with self._lock:
                self._upgrade_in_progress.discard(key)

    def _perform_agent_upgrade(self, sess: DisplaySession, apk_path: str,
                               target_version: int) -> tuple[bool, str]:
        """五步原地升级：快照 adb_enabled → 按需临时开启 → ADB 连接 → 覆盖安装 → 重连并恢复开关。"""
        key = sess.key
        cred = sess.cred
        host = cred.host
        ctrl = sess.controller
        if ctrl is None:
            return False, "当前会话不可用"
        try:
            raw = ctrl.get_settings(["adb_enabled"]).get("adb_enabled", "")
        except Exception as exc:
            return False, f"读取显示器 ADB 开关失败：{exc}"
        was_enabled = str(raw).strip() == "1"
        pending = provisioning.has_pending_adb_restore(cred.device_id, host)
        need_restore = (not was_enabled) or pending
        if not was_enabled:
            # 先持久化补偿义务，再临时开启，避免中途异常丢失关闭义务
            provisioning.mark_pending_adb_restore(cred.device_id, host)
            if not (pending and str(raw).strip() == "1"):
                try:
                    ctrl.set_setting("adb_enabled", "1")
                    self._log("info", f"升级前临时开启 {sess.label} 的网络调试（adb_enabled=1）")
                except Exception as exc:
                    provisioning.clear_pending_adb_restore(cred.device_id, host)
                    return False, f"临时开启 ADB 失败：{exc}"
        ok_adb, attempts, state = provisioning.connect_adb_with_retry(host)
        if not ok_adb:
            restored, detail = self._restore_adb_disabled(sess, need_restore)
            msg = f"ADB 连接超时（尝试 {attempts} 次，{state}）"
            return False, msg if restored else f"{msg}；且未能恢复关闭 ADB（{detail}）"
        try:
            provisioning.upgrade_agent_in_place(host, apk_path)
        except Exception as exc:
            restored, detail = self._restore_adb_disabled(sess, need_restore)
            msg = f"原地覆盖安装失败：{exc}"
            return False, msg if restored else f"{msg}；且未能恢复关闭 ADB（{detail}）"
        # 等待新 Agent 的 TCP 端口就绪，再重建会话
        provisioning.wait_tcp_port(host, cred.port, timeout=5.0)
        try:
            self._open_session(sess, silent=True)
        except Exception as exc:
            restored, detail = self._restore_adb_disabled(sess, need_restore)
            msg = f"升级后重连失败：{exc}"
            return False, msg if restored else f"{msg}；且未能恢复关闭 ADB（{detail}）"
        new_cli = sess.client
        actual = new_cli.agent_version_code if new_cli else 0
        restored, detail = self._restore_adb_disabled(sess, need_restore)
        if target_version and actual and actual < target_version:
            msg = f"升级后版本仍为 {actual}，未达到目标 {target_version}"
            return False, msg if restored else f"{msg}；且未能恢复关闭 ADB（{detail}）"
        if not restored:
            return False, f"Agent 已升级，但未能恢复关闭 ADB：{detail}"
        # 升级完成：取消升级期间被触发的重连任务并通知窗口刷新
        self._cancel_reconnect(key)
        try:
            self._emit_status(f"显示器端 Agent 已升级到 {actual or target_version}（{sess.label}）")
        except Exception:
            pass
        if self.on_reconnected:
            try:
                self.on_reconnected(key)
            except Exception as exc:
                self._log("warn", f"升级后重连回调异常：{exc}")
        return True, f"versionCode {actual or target_version}"

    def _restore_adb_disabled(self, sess: DisplaySession,
                              need_restore: bool) -> tuple[bool, str]:
        """恢复关闭显示器网络调试：优先用当前 v3 会话，失败回退 ADB shell。"""
        if not need_restore:
            return True, ""
        cred = sess.cred
        ctrl = sess.controller
        if ctrl is not None and sess.client is not None and sess.client.is_authenticated:
            try:
                ctrl.set_setting("adb_enabled", "0")
                provisioning.clear_pending_adb_restore(cred.device_id, cred.host)
                self._log("info", f"已恢复关闭 {sess.label} 的网络调试（adb_enabled=0）")
                return True, ""
            except Exception as exc:
                self._log("warn", f"通过会话关闭 {sess.label} 的 ADB 失败：{exc}")
        if provisioning.set_adb_enabled_via_shell(cred.host, False):
            provisioning.clear_pending_adb_restore(cred.device_id, cred.host)
            self._log("info", f"已通过 ADB 命令恢复关闭 {sess.label} 的网络调试（adb_enabled=0）")
            return True, ""
        return False, "v3 会话与 ADB shell 均无法写入 adb_enabled=0"

    # ── 卸载显示器端 Agent（清本机凭据 + ADB 卸载 APK + 清理配对文件）──
    def uninstall_agent(self, key: str) -> tuple[bool, str]:
        """卸载指定显示器的 Agent 并清理本机配对凭据；返回 (是否成功, 说明)。"""
        with self._lock:
            sess = self.sessions.get(key)
            if sess is None:
                return False, "未找到该显示器"
            if key in self._upgrade_in_progress:
                return False, "显示器端 Agent 正在升级，请稍后再试"
            self._upgrade_in_progress.add(key)   # 与自动升级互斥
        try:
            cred = sess.cred
            label = sess.label
            ctrl = sess.controller
            connected = sess.connected and ctrl is not None
            need_restore = False
            if connected:
                try:
                    raw = ctrl.get_settings(["adb_enabled"]).get("adb_enabled", "")
                    adb_now = str(raw).strip()
                except Exception as exc:
                    self._log("warn", f"卸载前读取 ADB 开关失败（{label}）：{exc}")
                    adb_now = ""
                if adb_now != "1":
                    # 先持久化补偿义务，再临时开启网络调试
                    provisioning.mark_pending_adb_restore(cred.device_id, cred.host)
                    need_restore = True
                    self._log("info", f"卸载前临时开启 {label} 的网络调试（adb_enabled=1）")
                    try:
                        ctrl.set_setting("adb_enabled", "1")
                    except Exception as exc:
                        self._log("warn", f"卸载前临时开启网络调试失败：{exc}")
            self._cancel_reconnect(key)
            try:
                provisioning.uninstall_agent_via_adb(cred.host, provisioning.AGENT_PACKAGE)
            except Exception as exc:
                detail = str(exc)
                if need_restore:
                    restored = self._restore_adb_for_uninstall(sess, ctrl)
                    if restored:
                        provisioning.clear_pending_adb_restore(cred.device_id, cred.host)
                        self._log("info", f"卸载失败，已恢复关闭 {label} 的网络调试")
                self._log("error", f"卸载显示器端 Agent 失败（{label}）：{detail}")
                return False, detail
            # 卸载成功：关闭会话、停止重连并清除本机配对凭据
            with self._lock:
                sess.want_connected = False
                self.sessions.pop(key, None)
            sess.close()
            remaining = remove_device(cred.device_id)
            with self._lock:
                if self.primary_id == key or not self.primary_id:
                    remain_keys = [d.device_id.lower() for d in remaining]
                    self.primary_id = next(
                        (k for k in remain_keys if k in self.sessions),
                        next(iter(self.sessions), None))
            if need_restore:
                if provisioning.set_adb_enabled_via_shell(cred.host, False):
                    provisioning.clear_pending_adb_restore(cred.device_id, cred.host)
                    self._log("info", f"已恢复关闭 {label} 的网络调试（adb_enabled=0）")
                else:
                    self._log(
                        "warn",
                        f"Agent 已卸载，但未能自动关闭 {label} 的网络调试；"
                        "可在显示器「设置 → 账号与安全 → ADB 调试」中手动关闭",
                    )
            else:
                provisioning.clear_pending_adb_restore(cred.device_id, cred.host)
            self._cancel_reconnect(key)
            self._log("info", f"已卸载显示器「{label}」上的 Agent 并清理本机配对凭据")
            return True, f"已卸载显示器「{label}」上的 Agent 并清理本机配对凭据"
        finally:
            with self._lock:
                self._upgrade_in_progress.discard(key)

    def _restore_adb_for_uninstall(self, sess: DisplaySession, ctrl) -> bool:
        cred = sess.cred
        if ctrl is not None and sess.controller is not None and sess.client is not None:
            try:
                ctrl.set_setting("adb_enabled", "0")
                return True
            except Exception:
                pass
        return provisioning.set_adb_enabled_via_shell(cred.host, False)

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
