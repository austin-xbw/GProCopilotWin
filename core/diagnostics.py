"""脱敏诊断日志：统一脱敏规则 + 单文件三段式日志报告。

- ``LogRedactor``：导出 / 落盘前统一脱敏 Token、deviceId、本机用户目录等敏感信息；
- ``LogExportSnapshot`` + ``collect_snapshot``：采集当前运行环境与连接状态；
- ``LogExportBuilder``：生成「报告头 / 环境 / 最近告警错误 / 运行日志」单文件报告。

报告最终出口统一执行一次脱敏，整份文件可直接发给他人排障。
"""

from __future__ import annotations

import os
import platform
import re
import secrets
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

# 本次进程运行的标识与启动时间（用于报告中的 runId / uptime）
RUN_ID = secrets.token_hex(4)
APP_STARTED_AT = time.time()


class LogRedactor:
    """日志文本统一脱敏规则（写入日志前与导出报告最终出口都会执行）。"""

    PLACEHOLDER = "<redacted>"

    _BEARER_RE = re.compile(r'(?i)(authorization\s*:\s*bearer\s+)([^\s"\',;]+)')
    _CRED_RE = re.compile(
        r'(?i)\b(token|nonce|proof|password|secret)\b'
        r'(["\']?\s*[:=]\s*["\']?)([^\s"\',;}\]]+)')
    _HEX64_RE = re.compile(r'(?<![0-9a-fA-F])[0-9a-fA-F]{64}(?![0-9a-fA-F])')
    _HEX32_RE = re.compile(r'(?<![0-9a-fA-F])[0-9a-fA-F]{32}(?![0-9a-fA-F])')
    _USER_PATH_RE = re.compile(
        r'((?:/Users/)|(?:[A-Za-z]:[\\/]Users[\\/]))([^\\/\s"\'<>]+)',
        re.IGNORECASE)

    @classmethod
    def redact(cls, text: str) -> str:
        """按固定顺序脱敏，可重复调用（幂等）。"""
        result = cls._BEARER_RE.sub(lambda m: m.group(1) + cls.PLACEHOLDER, text)
        result = cls._CRED_RE.sub(
            lambda m: m.group(1) + m.group(2) + cls.PLACEHOLDER, result)
        result = cls._HEX64_RE.sub(cls.PLACEHOLDER, result)
        result = cls._HEX32_RE.sub(lambda m: cls.masked_identifier(m.group(0)), result)
        result = cls._redact_home(result)
        result = cls._USER_PATH_RE.sub(lambda m: m.group(1) + cls.PLACEHOLDER, result)
        return result

    @classmethod
    def _redact_home(cls, text: str) -> str:
        """替换真实用户目录（兼容正反斜杠与不同大小写）。"""
        try:
            home = str(Path.home())
        except Exception:
            return text
        if not home:
            return text
        parent = str(Path(home).parent)
        variants = {home}
        if "\\" in home:
            variants.add(home.replace("\\", "/"))
        for variant in variants:
            sep = "\\" if ("\\" in variant and "/" not in variant) else "/"
            parent_norm = parent if sep == "\\" else parent.replace("\\", "/")
            replacement = parent_norm + sep + cls.PLACEHOLDER
            pattern = re.compile(re.escape(variant) + r'(?=[\\/"\'\s<>]|$)', re.IGNORECASE)
            text = pattern.sub(lambda _m, rep=replacement: rep, text)
        return text

    @classmethod
    def summary(cls, text: str, max_length: int = 200) -> str:
        """单行化并截断前缀（先脱敏再截断，避免截出半个 Token）。"""
        return cls.single_line(cls.redact(text))[:max(0, max_length)]

    @classmethod
    def tail(cls, text: str, max_length: int = 200) -> str:
        """单行化并保留后缀（如命令 stderr），同样先脱敏。"""
        redacted = cls.single_line(cls.redact(text))
        return redacted[-max(0, max_length):] if max_length > 0 else ""

    @classmethod
    def masked_identifier(cls, value: str) -> str:
        """32 位十六进制标识只保留前 8 位 + 省略号；过短直接替换为占位符。"""
        if not value:
            return ""
        if len(value) < 8:
            return cls.PLACEHOLDER
        return value[:8] + "…"

    @staticmethod
    def single_line(text: str) -> str:
        return text.replace("\r", " ").replace("\n", " ")

    @staticmethod
    def truncate_utf8(text: str, max_bytes: int) -> str:
        """按 UTF-8 字节上限截断，只在完整 Unicode 字符边界切分。"""
        if max_bytes <= 0:
            return ""
        out: list[str] = []
        used = 0
        for ch in text:
            size = len(ch.encode("utf-8"))
            if used + size > max_bytes:
                break
            out.append(ch)
            used += size
        return "".join(out)


# 本机时区（带固定偏移，避免依赖系统 tz 数据库）
_LOCAL_TZ = datetime.now().astimezone().tzinfo or timezone.utc


def _format_date(ts: Optional[float], tz) -> str:
    if ts is None:
        return "None"
    tz = tz or _LOCAL_TZ
    return datetime.fromtimestamp(ts, tz).isoformat(timespec="seconds")


def _format_time(ts: Optional[float], tz) -> str:
    if ts is None:
        return "None"
    tz = tz or _LOCAL_TZ
    return datetime.fromtimestamp(ts, tz).strftime("%Y-%m-%d %H:%M:%S")


def _format_bool(value: Optional[bool]) -> str:
    if value is None:
        return "unknown"
    return "true" if value else "false"


@dataclass
class LogExportSnapshot:
    """同步采集的轻量环境快照，仅用于生成单份纯文本诊断报告。"""

    exported_at: float = field(default_factory=time.time)
    app_version: str = "unknown"
    app_build: str = "0"
    run_id: str = RUN_ID
    app_started_at: float = APP_STARTED_AT
    app_path: str = ""
    os_version: str = "unknown"
    architecture: str = "unknown"
    model: str = "unknown"

    saved_monitor_host: Optional[str] = None
    saved_monitor_port: Optional[int] = None
    saved_monitor_model: Optional[str] = None
    saved_device_id: Optional[str] = None

    agent_version_code: int = 0
    agent_version_name: str = ""
    agent_capability_summary: str = ""
    bundled_agent_version_code: Optional[int] = None
    agent_upgrade_state: str = "idle"
    agent_uninstall_state: str = "idle"

    connection_status: str = "disconnected"
    reconnect_attempt: int = 0
    last_sleep_at: Optional[float] = None
    last_wake_at: Optional[float] = None
    last_connected_at: Optional[float] = None
    last_disconnected_at: Optional[float] = None
    pending_adb_restore: bool = False
    last_failure_detail: str = ""

    autostart_status: str = ""
    sync_enabled: bool = False
    restore_on_connect: bool = False
    screen_off_auto_wake: bool = True
    screen_off_auto_minutes: int = 0
    theme: str = "system"

    logger_lines: int = 0
    logger_disk_bytes: int = 0


def describe_upgrade_state(state: Optional[tuple[str, str]]) -> str:
    if not state:
        return "idle"
    name, message = state
    if name == "failed":
        return f"failed:{LogRedactor.summary(message or '', 160)}"
    if name in ("upgrading", "succeeded"):
        return name
    return name or "idle"


def _capability_summary(caps: dict[str, Any]) -> str:
    enabled = sorted(
        str(k) for k, v in (caps or {}).items()
        if isinstance(v, bool) and v and k not in ("versionCode", "versionName"))
    return ",".join(enabled) if enabled else "none"


def collect_snapshot(manager: Any = None, *,
                     upgrade_states: Optional[dict[str, tuple[str, str]]] = None,
                     settings: Optional[dict[str, Any]] = None,
                     logger: Any = None,
                     now: Optional[float] = None) -> LogExportSnapshot:
    """从当前运行状态采集诊断快照（不修改任何业务状态）。"""
    from . import provisioning
    from .credentials import load_credentials, load_devices, load_settings
    from .version import APP_BUILD, APP_VERSION

    settings = settings if isinstance(settings, dict) else load_settings()
    exported_at = now if now is not None else time.time()
    snap = LogExportSnapshot(
        exported_at=exported_at,
        app_version=APP_VERSION,
        app_build=APP_BUILD,
        app_path=(sys.executable if getattr(sys, "frozen", False)
                  else str(Path(__file__).resolve().parent.parent)),
        os_version=platform.platform(),
        architecture=platform.machine() or "unknown",
        model=platform.processor() or platform.machine() or "unknown",
    )

    primary = None
    if manager is not None:
        try:
            primary = manager.primary_session()
        except Exception:
            primary = None
        try:
            snap.sync_enabled = bool(manager.sync_enabled)
            snap.last_sleep_at = getattr(manager, "last_sleep_at", None)
            snap.last_wake_at = getattr(manager, "last_wake_at", None)
        except Exception:
            pass
    # 未连接时也展示主显示器会话的最近状态 / 错误诊断
    view = primary
    if view is None and manager is not None:
        try:
            sessions = getattr(manager, "sessions", {}) or {}
            view = (sessions.get(getattr(manager, "primary_id", None) or "")
                    or next(iter(sessions.values()), None))
        except Exception:
            view = None
    cred = view.cred if view is not None else None
    if cred is None:
        try:
            devices = load_devices()
            cred = devices[0] if devices else load_credentials()
        except Exception:
            cred = None
    if cred is not None:
        snap.saved_monitor_host = cred.host
        snap.saved_monitor_port = cred.port
        snap.saved_monitor_model = cred.device_model or None
        snap.saved_device_id = cred.device_id

    # 连接状态
    if view is not None:
        snap.connection_status = view.status or "unknown"
        try:
            snap.reconnect_attempt = int(view.reconnect_attempt or 0)
        except (TypeError, ValueError):
            snap.reconnect_attempt = 0
        cli = view.client if view.connected else None
        if cli is not None:
            try:
                snap.agent_version_code = int(cli.agent_version_code or 0)
                snap.agent_version_name = str(cli.agent_version_name or "")
                snap.agent_capability_summary = _capability_summary(
                    getattr(cli, "server_caps", {}) or {})
            except Exception:
                pass
        if upgrade_states:
            snap.agent_upgrade_state = describe_upgrade_state(upgrade_states.get(view.key))
        err_detail = getattr(view, "last_error_detail", None)
        if err_detail is not None:
            snap.last_failure_detail = str(
                getattr(err_detail, "log_summary", err_detail) or "")
        elif view.status and ("中断" in view.status or "失败" in view.status):
            snap.last_failure_detail = str(view.hint or view.status or "")
        try:
            snap.last_connected_at = getattr(view, "connected_at", None)
            snap.last_disconnected_at = getattr(view, "disconnected_at", None)
        except Exception:
            pass

    # 本地缓存 APK 版本（自动升级目标）
    try:
        info = provisioning.cached_agent_apk_info()
        if isinstance(info, dict) and info.get("version_code"):
            snap.bundled_agent_version_code = int(info["version_code"])
    except Exception:
        pass
    if cred is not None:
        try:
            snap.pending_adb_restore = provisioning.has_pending_adb_restore(
                cred.device_id, cred.host)
        except Exception:
            pass

    # 偏好设置
    snap.autostart_status = "已开启" if settings.get("autostart") else "未开启"
    snap.restore_on_connect = bool(settings.get("restore_on_connect", False))
    snap.screen_off_auto_wake = bool(settings.get("screen_off_auto_wake", True))
    try:
        snap.screen_off_auto_minutes = max(
            0, min(1440, int(settings.get("screen_off_auto_minutes", 0))))
    except (TypeError, ValueError):
        snap.screen_off_auto_minutes = 0
    snap.theme = str(settings.get("theme", "system"))

    # 日志统计
    if logger is not None:
        try:
            snap.logger_lines = len(logger.lines())
            log_dir = getattr(logger, "dir", None)
            if log_dir is not None:
                snap.logger_disk_bytes = sum(
                    p.stat().st_size for p in Path(log_dir).glob("*.log") if p.is_file())
        except Exception:
            pass
    return snap


class LogExportBuilder:
    """生成单文件三段式诊断报告，并在最终出口统一脱敏。"""

    REPORT_HEADER = "=== GPro Copilot Log Report ==="
    ENVIRONMENT_HEADER = "=== Environment ==="
    RECENT_HEADER = "=== Recent Warnings & Errors (Latest 30) ==="
    RUNTIME_HEADER = "=== Runtime Log ==="
    MAX_RECENT = 30

    @classmethod
    def build(cls, snapshot: LogExportSnapshot, runtime_log: str, *,
              tz=None) -> str:
        tz = tz or _LOCAL_TZ
        all_lines = [ln for ln in (runtime_log or "").splitlines() if ln.strip()]
        warnings = [
            ln for ln in all_lines
            if "[WARN]" in ln.upper() or "[ERROR]" in ln.upper()
        ]
        recent_text = ("\n".join(warnings[-cls.MAX_RECENT:])
                       if warnings else "None")

        lines: list[str] = [
            cls.REPORT_HEADER,
            f"ExportedAt: {_format_date(snapshot.exported_at, tz)}",
            "",
            cls.ENVIRONMENT_HEADER,
            *cls._environment_lines(snapshot, tz),
            "",
            cls.RECENT_HEADER,
            recent_text,
            "",
            cls.RUNTIME_HEADER,
        ]
        normalized = (runtime_log or "")
        if normalized.endswith("\n"):
            normalized = normalized[:-1]
        if normalized:
            lines.append(normalized)
        return LogRedactor.redact("\n".join(lines) + "\n")

    @classmethod
    def _environment_lines(cls, s: LogExportSnapshot, tz) -> list[str]:
        saved_monitor = (f"{s.saved_monitor_host}:{s.saved_monitor_port or 0}"
                         if s.saved_monitor_host else "None")
        device_id = (LogRedactor.masked_identifier(s.saved_device_id)
                     if s.saved_device_id else "None")
        agent_name = s.agent_version_name or "None"
        capabilities = s.agent_capability_summary or "none"
        autostart = s.autostart_status or "None"
        uptime = max(0, int(s.exported_at - s.app_started_at))

        app = (f"App: {s.app_version} (build {s.app_build})"
               f" | runId={s.run_id} | uptime={uptime}s"
               f" | path={s.app_path or 'unknown'}")
        system = f"System: {s.os_version} | {s.architecture} | {s.model}"
        monitor = (f"Monitor: saved={saved_monitor}"
                   f" | model={s.saved_monitor_model or 'None'}"
                   f" | deviceId={device_id}")
        agent = (f"Agent: version={s.agent_version_code}"
                 f" | name={agent_name}"
                 f" | capabilities={capabilities}"
                 f" | bundledVersionCode="
                 f"{s.bundled_agent_version_code if s.bundled_agent_version_code is not None else 'None'}"
                 f" | upgrade={s.agent_upgrade_state}"
                 f" | uninstall={s.agent_uninstall_state}")
        connection = (
            f"Connection: status={s.connection_status}"
            f" | reconnectAttempt={s.reconnect_attempt}"
            f" | connected={_format_date(s.last_connected_at, tz)}"
            f" | disconnected={_format_date(s.last_disconnected_at, tz)}"
            f" | wake={_format_date(s.last_wake_at, tz)}"
            f" | sleep={_format_date(s.last_sleep_at, tz)}"
            f" | pendingAdbRestore={_format_bool(s.pending_adb_restore)}")
        last_failure = f"LastFailure: {s.last_failure_detail or 'None'}"
        preferences = (
            f"Preferences: autostart={autostart}"
            f" | sync={_format_bool(s.sync_enabled)}"
            f" | restore={_format_bool(s.restore_on_connect)}"
            f" | screenOffAutoWake={_format_bool(s.screen_off_auto_wake)}"
            f" | screenOffAutoMinutes={s.screen_off_auto_minutes}"
            f" | theme={s.theme}")
        logger = (f"Logger: lines={s.logger_lines}"
                  f" | diskBytes={s.logger_disk_bytes}")
        return [app, system, monitor, agent, connection, last_failure,
                preferences, logger]

    @classmethod
    def write(cls, report: str, path: str | Path) -> None:
        """对原始文本兜底脱敏后原子写入。"""
        cls._write_redacted(LogRedactor.redact(report), path)

    @classmethod
    def write_report(cls, snapshot: LogExportSnapshot, runtime_log: str,
                     path: str | Path, *, tz=None) -> None:
        report = cls.build(snapshot, runtime_log, tz=tz)
        cls._write_redacted(report, path)

    @staticmethod
    def _write_redacted(report: str, path: str | Path) -> None:
        p = Path(path)
        if p.parent and not p.parent.exists():
            p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_name(p.name + ".tmp")
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(report)
        os.replace(tmp, p)
