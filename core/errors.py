"""结构化连接错误诊断：分类 / 发生阶段 / 是否可重试 / 紧凑日志摘要。"""

from __future__ import annotations

import errno
import socket
from dataclasses import dataclass
from typing import Optional

from .diagnostics import LogRedactor

# 连接阶段
STAGE_TCP_CONNECT = "tcpConnect"
STAGE_HELLO = "hello"
STAGE_AUTH = "auth"
STAGE_REQUEST = "request"
STAGE_IDLE = "idle"

# 错误分类（与 Mac 版 DiagnosticErrorDetail.Category 对齐）
CAT_CONNECT_TIMEOUT = "connectTimeout"
CAT_REFUSED = "refused"
CAT_UNREACHABLE = "unreachable"
CAT_NO_ROUTE = "noRoute"
CAT_PERMISSION_DENIED = "permissionDenied"
CAT_HANDSHAKE_TIMEOUT = "handshakeTimeout"
CAT_AUTH_FAILED = "authFailed"
CAT_IDENTITY_CHANGED = "identityChanged"
CAT_SERVER_UNPAIRED = "serverUnpaired"
CAT_CONNECTION_CLOSED = "connectionClosed"
CAT_REQUEST_TIMEOUT = "requestTimeout"
CAT_MALFORMED_RESPONSE = "malformedResponse"
CAT_REQUEST_REJECTED = "requestRejected"
CAT_OTHER = "other"

_USER_MESSAGES = {
    CAT_CONNECT_TIMEOUT: "连接超时（显示器可能休眠或网络不通）",
    CAT_REFUSED: "连接被拒绝（显示器端 Agent 可能未运行）",
    CAT_UNREACHABLE: "显示器不可达（可能已关机、休眠或不在同一 Wi-Fi）",
    CAT_NO_ROUTE: "网络不可达（请检查电脑与显示器是否在同一网络）",
    CAT_PERMISSION_DENIED: "系统阻止了网络连接（请检查防火墙 / 安全软件）",
    CAT_HANDSHAKE_TIMEOUT: "握手超时（显示器响应过慢）",
    CAT_AUTH_FAILED: "配对令牌被拒绝，需要重新配对",
    CAT_IDENTITY_CHANGED: "显示器身份与已保存凭据不一致，需要重新配对",
    CAT_SERVER_UNPAIRED: "显示器端 Agent 尚未配对，需要重新配对",
    CAT_CONNECTION_CLOSED: "连接被显示器端或网络关闭",
    CAT_REQUEST_TIMEOUT: "显示器响应超时",
    CAT_MALFORMED_RESPONSE: "显示器返回了无法解析的数据",
    CAT_REQUEST_REJECTED: "请求被显示器端拒绝",
    CAT_OTHER: "连接异常",
}


@dataclass(frozen=True)
class DiagnosticErrorDetail:
    category: str = CAT_OTHER
    stage: str = STAGE_IDLE
    os_error: Optional[int] = None
    detail: str = ""
    retryable: bool = True

    @property
    def log_summary(self) -> str:
        """紧凑单行摘要（用于日志与诊断报告，敏感内容自动脱敏）。"""
        parts = [f"category={self.category}", f"stage={self.stage}"]
        if self.os_error is not None:
            parts.append(f"osError={self.os_error}")
        if self.detail:
            parts.append(f"detail={self.detail}")
        parts.append(f"retryable={'true' if self.retryable else 'false'}")
        return LogRedactor.summary(" ".join(parts), 240)

    @property
    def user_message(self) -> str:
        return _USER_MESSAGES.get(self.category, _USER_MESSAGES[CAT_OTHER])


def classify_error(exc: BaseException, stage: str = STAGE_IDLE) -> DiagnosticErrorDetail:
    """把连接 / 握手 / 请求异常归类为结构化的诊断详情。"""
    name = type(exc).__name__
    text = str(exc) or ""
    winerror = getattr(exc, "winerror", None)
    err = getattr(exc, "errno", None)
    os_error: Optional[int] = None
    if isinstance(winerror, int) and not isinstance(winerror, bool):
        os_error = winerror
    elif isinstance(err, int) and not isinstance(err, bool):
        os_error = err

    category = CAT_OTHER
    retryable = True
    if name == "RequestTimeout":
        category = CAT_REQUEST_TIMEOUT
        stage = STAGE_REQUEST
    elif name == "HandshakeTimeout":
        category = CAT_HANDSHAKE_TIMEOUT
        if stage not in (STAGE_HELLO, STAGE_AUTH):
            stage = STAGE_HELLO
    elif name == "AuthenticationFailed":
        category = CAT_SERVER_UNPAIRED if "尚未配对" in text else CAT_AUTH_FAILED
        retryable = False
        stage = STAGE_AUTH
    elif name == "DeviceIdentityChanged":
        category = CAT_IDENTITY_CHANGED
        retryable = False
        stage = STAGE_HELLO
    elif name == "ConnectionClosed":
        category = CAT_CONNECTION_CLOSED
    elif name == "RequestRejected":
        category = CAT_REQUEST_REJECTED
        retryable = False
        stage = STAGE_REQUEST
    elif name == "NotAuthenticated":
        category = CAT_OTHER
        retryable = False
    elif name == "ProtocolError":
        category = CAT_MALFORMED_RESPONSE
    elif isinstance(exc, (TimeoutError, socket.timeout)):
        if stage in (STAGE_HELLO, STAGE_AUTH):
            category = CAT_HANDSHAKE_TIMEOUT
        elif stage == STAGE_REQUEST:
            category = CAT_REQUEST_TIMEOUT
        else:
            category = CAT_CONNECT_TIMEOUT
            stage = STAGE_TCP_CONNECT
    elif (isinstance(exc, ConnectionRefusedError) or winerror == 10061
          or err == errno.ECONNREFUSED):
        category = CAT_REFUSED
    elif (isinstance(exc, PermissionError) or winerror == 10013
          or err in (errno.EACCES, errno.EPERM)):
        category = CAT_PERMISSION_DENIED
        retryable = False
    elif winerror in (10051,) or err == errno.ENETUNREACH:
        category = CAT_NO_ROUTE
    elif winerror in (10064, 10065, 1231, 1232) or err in (
            errno.EHOSTUNREACH, getattr(errno, "EHOSTDOWN", errno.EHOSTUNREACH),
            errno.ENETDOWN):
        category = CAT_UNREACHABLE
    elif isinstance(exc, socket.gaierror):
        category = CAT_UNREACHABLE
    elif winerror == 10060:
        category = CAT_CONNECT_TIMEOUT
    elif (winerror in (10053, 10054, 10058)
          or err in (errno.ECONNRESET, errno.ECONNABORTED, errno.EPIPE)):
        category = CAT_CONNECTION_CLOSED
    elif isinstance(exc, OSError):
        category = CAT_UNREACHABLE if stage == STAGE_TCP_CONNECT else CAT_OTHER

    return DiagnosticErrorDetail(
        category=category, stage=stage, os_error=os_error,
        detail=text, retryable=retryable)
