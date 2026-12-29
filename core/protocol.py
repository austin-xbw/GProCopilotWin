"""协议 v3 客户端：JSON Lines over TCP + HMAC-SHA256 挑战响应认证。

与 silence1422/GProCopilotAgent 完全兼容：
- 服务端先发 hello（v=3, deviceId, nonce, caps）
- 客户端回 {"t":"auth","proof":HMAC-SHA256(token, nonce).hex()}
- 认证后使用 req/res/ev 帧，单行上限 1 MiB
"""

from __future__ import annotations

import hashlib
import hmac
import json
import queue
import re
import socket
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .errors import (
    CAT_REQUEST_TIMEOUT, DiagnosticErrorDetail, STAGE_AUTH, STAGE_HELLO, STAGE_IDLE,
    STAGE_REQUEST, STAGE_TCP_CONNECT, classify_error,
)

AGENT_PORT = 39876
DEBUG_PORT = 39877
MAX_LINE_BYTES = 1024 * 1024
HANDSHAKE_TIMEOUT = 5.0
REQUEST_TIMEOUT = 2.0
WRITE_TIMEOUT = 5.0
# 空闲时每 8 秒发一次 ping：既防止 Wi-Fi / 路由器回收空闲连接，也能及时发现静默断线
HEARTBEAT_INTERVAL = 8.0
HEARTBEAT_TIMEOUT = 3.5
CMD_RE = re.compile(r"^[a-z][A-Za-z0-9.]*$")


class ProtocolError(Exception):
    """协议或传输错误。"""


class NotAuthenticated(ProtocolError):
    pass


class HandshakeTimeout(ProtocolError):
    pass


class AuthenticationFailed(ProtocolError):
    pass


class DeviceIdentityChanged(ProtocolError):
    pass


class RequestRejected(ProtocolError):
    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class RequestTimeout(ProtocolError):
    pass


class ConnectionClosed(ProtocolError):
    pass


@dataclass
class StateEvent:
    seq: int
    ts: int
    source: str
    volume: Optional[int] = None
    muted: Optional[bool] = None
    backlight: Optional[int] = None
    last_non_zero_volume: Optional[int] = None

    @classmethod
    def from_json(cls, body: dict[str, Any]) -> Optional["StateEvent"]:
        seq, ts, source = body.get("seq"), body.get("ts"), body.get("source")
        if not isinstance(seq, int) or isinstance(seq, bool) or seq < 0:
            return None
        if not isinstance(ts, int) or isinstance(ts, bool) or ts < 0:
            return None
        if not isinstance(source, str) or not source:
            return None
        values = body.get("values")
        if not isinstance(values, dict):
            values = {}
        vol = values.get("volume")
        muted = values.get("muted")
        bl = values.get("backlight")
        lnz = values.get("lastNonZeroVolume")
        return cls(
            seq=seq,
            ts=ts,
            source=source,
            volume=vol if isinstance(vol, int) and not isinstance(vol, bool) else None,
            muted=muted if isinstance(muted, bool) else None,
            backlight=bl if isinstance(bl, int) and not isinstance(bl, bool) else None,
            last_non_zero_volume=lnz if isinstance(lnz, int) and not isinstance(lnz, bool) else None,
        )


@dataclass
class Response:
    body: dict[str, Any] = field(default_factory=dict)


class AgentClient:
    """线程安全的协议 v3 客户端。

    每次 request 分配自增 id，通过独立 reader 线程把 res 分发到等待队列，
    ev 帧触发 event_handler；异常断开触发 failure_handler。
    """

    def __init__(
        self,
        host: str,
        device_id: str,
        token_hex: str,
        port: int = AGENT_PORT,
        handshake_timeout: float = HANDSHAKE_TIMEOUT,
        request_timeout: float = REQUEST_TIMEOUT,
    ):
        self.host = host
        self.port = port
        self.device_id = device_id.lower()
        try:
            self.token = bytes.fromhex(token_hex)
        except ValueError as exc:
            raise ValueError("配对令牌格式错误") from exc
        if len(self.token) != 32:
            raise ValueError("配对令牌长度必须为 32 字节")
        self.handshake_timeout = handshake_timeout
        self.request_timeout = request_timeout
        self.server_caps: dict[str, Any] = {}
        # 结构化失败诊断：最近一次连接 / 断线失败发生的阶段与分类
        self._stage = STAGE_IDLE
        self.last_failure_detail: Optional[DiagnosticErrorDetail] = None

        self._sock: Optional[socket.socket] = None
        self._recv_buf = bytearray()      # 跨 _recv_line 保留未消费的粘包字节
        self._send_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._next_id = 1
        self._pending: dict[int, queue.Queue] = {}
        self._authenticated = False
        self._closing = False
        self._reader: Optional[threading.Thread] = None
        self._event_handler: Optional[Callable[[StateEvent], None]] = None
        self._failure_handler: Optional[Callable[[Exception], None]] = None
        self._log: Optional[Callable[[str, str], None]] = None
        # 心跳（连接存活检测）：模块级常量在实例初始化时读取，便于测试调整
        self._heartbeat_interval = float(HEARTBEAT_INTERVAL)
        self._heartbeat_timeout = float(HEARTBEAT_TIMEOUT)
        self._hb_stop = threading.Event()
        self._heartbeat_thread: Optional[threading.Thread] = None
        self._last_rx = time.monotonic()

    def set_handlers(
        self,
        event_handler: Optional[Callable[[StateEvent], None]] = None,
        failure_handler: Optional[Callable[[Exception], None]] = None,
        log: Optional[Callable[[str, str], None]] = None,
    ) -> None:
        self._event_handler = event_handler
        self._failure_handler = failure_handler
        self._log = log

    @property
    def is_authenticated(self) -> bool:
        with self._state_lock:
            return self._authenticated and not self._closing

    @property
    def agent_version_code(self) -> int:
        """握手 caps.versionCode；旧版 Agent 未上报时返回 0（不参与自动升级判断）。"""
        value = self.server_caps.get("versionCode")
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
        return 0

    @property
    def agent_version_name(self) -> str:
        value = self.server_caps.get("versionName")
        return value if isinstance(value, str) else ""

    def _emit_log(self, level: str, msg: str) -> None:
        if self._log:
            try:
                self._log(level, msg)
            except Exception:
                pass

    def connect(self) -> None:
        with self._state_lock:
            if self._authenticated or self._reader and self._reader.is_alive():
                raise ProtocolError("连接已建立")
            self._closing = False
            self._pending.clear()
        self._hb_stop.clear()
        self._last_rx = time.monotonic()
        self.last_failure_detail = None
        self._stage = STAGE_TCP_CONNECT

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.settimeout(self.handshake_timeout)
        # TCP 保活 + 禁用 Nagle：让系统更快发现断线、减少小帧延迟
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            if hasattr(socket, "SIO_KEEPALIVE_VALS"):
                sock.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 10_000, 3_000))
        except OSError:
            pass
        try:
            sock.connect((self.host, self.port))
            self._sock = sock
            self._recv_buf.clear()
            self._handshake()
        except Exception as exc:
            self.last_failure_detail = classify_error(exc, self._stage)
            sock.close()
            self._sock = None
            raise

        with self._state_lock:
            self._authenticated = True
        self._stage = STAGE_IDLE
        self.last_failure_detail = None
        sock.settimeout(None)
        self._reader = threading.Thread(target=self._read_loop, daemon=True, name="gpro-agent-reader")
        self._reader.start()
        if self._heartbeat_interval > 0:
            self._heartbeat_thread = threading.Thread(
                target=self._heartbeat_loop, daemon=True, name="gpro-agent-heartbeat")
            self._heartbeat_thread.start()

    def _heartbeat_loop(self) -> None:
        """空闲心跳：仅在无在途业务请求时发 ping，连续失败且无任何接收才判定断线。"""
        while not self._hb_stop.wait(self._heartbeat_interval):
            if self._closing or not self.is_authenticated:
                return
            with self._state_lock:
                if self._pending:
                    continue
            failures = 0
            rx_before = self._last_rx
            while failures < 2 and not self._closing and self.is_authenticated:
                try:
                    self.request("ping", timeout=self._heartbeat_timeout)
                    failures = 0
                    break
                except RequestTimeout:
                    failures += 1
                    if self._last_rx != rx_before:
                        break  # 期间收到其它响应，连接仍存活
                    with self._state_lock:
                        if self._pending:
                            break  # 有业务请求在途，交给其自身超时判断
                except Exception as exc:
                    if not self._closing:
                        self.abort(exc)
                    return
            if (failures >= 2 and not self._closing and self.is_authenticated
                    and self._last_rx == rx_before):
                with self._state_lock:
                    busy = bool(self._pending)
                if not busy:
                    msg = "心跳超时：显示器端无响应"
                    self.last_failure_detail = DiagnosticErrorDetail(
                        category=CAT_REQUEST_TIMEOUT, stage=STAGE_IDLE,
                        detail=msg, retryable=True)
                    self.abort(ProtocolError(msg))
                    return

    def abort(self, failure: Optional[Exception] = None) -> None:
        """主动判定连接不可用：触发 failure_handler 并关闭套接字。"""
        err = failure or ConnectionClosed("连接已中止")
        if self.last_failure_detail is None:
            self.last_failure_detail = classify_error(err, STAGE_IDLE)
        self._shutdown(err)

    def _recv_line(self) -> str:
        assert self._sock is not None
        while True:
            if b"\n" in self._recv_buf:
                raw, _, rest = bytes(self._recv_buf).partition(b"\n")
                self._recv_buf = bytearray(rest)
                if len(raw) > MAX_LINE_BYTES:
                    raise ProtocolError("响应行超过 1 MiB 上限")
                raw = raw.rstrip(b"\r")
                try:
                    return raw.decode("utf-8")
                except UnicodeDecodeError as exc:
                    raise ProtocolError("响应包含非法 UTF-8") from exc
            chunk = self._sock.recv(65536)
            if not chunk:
                raise ConnectionClosed("显示器端已断开连接")
            self._recv_buf.extend(chunk)

    def _send_line(self, line: str) -> None:
        assert self._sock is not None
        if "\n" in line or "\r" in line:
            raise ValueError("帧内容不允许换行")
        self._sock.sendall((line + "\n").encode("utf-8"))

    def _handshake(self) -> None:
        self._stage = STAGE_HELLO
        hello = self._recv_json()
        if hello.get("error") == "unpaired":
            raise AuthenticationFailed("显示器端 Agent 尚未配对")
        if hello.get("t") != "hello" or hello.get("v") != 3:
            raise ProtocolError("不支持的服务端握手协议")
        device_id = hello.get("deviceId")
        nonce_hex = hello.get("nonce")
        if not isinstance(device_id, str) or not re.fullmatch(r"[0-9a-f]{32}", device_id):
            raise ProtocolError("hello.deviceId 无效")
        if not hmac.compare_digest(device_id, self.device_id):
            raise DeviceIdentityChanged("显示器身份与已保存凭据不一致")
        if not isinstance(nonce_hex, str) or not re.fullmatch(r"[0-9a-f]{64}", nonce_hex):
            raise ProtocolError("hello.nonce 无效")
        self.server_caps = hello.get("caps") if isinstance(hello.get("caps"), dict) else {}

        self._stage = STAGE_AUTH
        proof = hmac.new(self.token, bytes.fromhex(nonce_hex), hashlib.sha256).hexdigest()
        self._send_line(json.dumps({"t": "auth", "proof": proof}, separators=(",", ":")))

        auth = self._recv_json()
        if auth.get("t") != "auth" or auth.get("ok") is not True:
            raise AuthenticationFailed("显示器端拒绝了配对令牌")

    def _recv_json(self) -> dict[str, Any]:
        line = self._recv_line()
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ProtocolError("响应不是合法 JSON") from exc
        if not isinstance(obj, dict):
            raise ProtocolError("响应不是 JSON 对象")
        return obj

    def request(self, cmd: str, params: Optional[dict[str, Any]] = None,
                timeout: Optional[float] = None) -> Response:
        if not isinstance(cmd, str) or not CMD_RE.fullmatch(cmd) or len(cmd.encode()) > 64:
            raise ValueError(f"非法命令名: {cmd}")
        params = params or {}

        with self._send_lock:
            with self._state_lock:
                if not self._authenticated or self._closing:
                    raise NotAuthenticated("未连接到显示器")
                req_id = self._next_id
                self._next_id += 1
                wait_q: queue.Queue = queue.Queue(maxsize=1)
                self._pending[req_id] = wait_q
            frame = json.dumps(
                {"t": "req", "id": req_id, "cmd": cmd, "p": params},
                separators=(",", ":"), ensure_ascii=False,
            )
            try:
                self._send_line(frame)
            except Exception as exc:
                with self._state_lock:
                    self._pending.pop(req_id, None)
                if self.last_failure_detail is None:
                    self.last_failure_detail = classify_error(exc, STAGE_REQUEST)
                self._shutdown(exc)
                raise

        try:
            res = wait_q.get(timeout=timeout or self.request_timeout)
        except queue.Empty:
            with self._state_lock:
                self._pending.pop(req_id, None)
            raise RequestTimeout(f"命令 {cmd} 超时")
        if isinstance(res, Exception):
            raise res
        return res

    def _read_loop(self) -> None:
        failure: Optional[Exception] = None
        try:
            while not self._closing:
                frame = self._recv_json()
                self._last_rx = time.monotonic()
                kind = frame.get("t")
                if kind == "res":
                    self._handle_response(frame)
                elif kind == "ev":
                    self._handle_event(frame)
        except Exception as exc:
            if not self._closing:
                failure = exc
                with self._state_lock:
                    busy = bool(self._pending)
                if self.last_failure_detail is None:
                    self.last_failure_detail = classify_error(
                        exc, STAGE_REQUEST if busy else STAGE_IDLE)
        finally:
            self._shutdown(failure)

    def _handle_response(self, frame: dict[str, Any]) -> None:
        req_id = frame.get("id")
        ok = frame.get("ok")
        if not isinstance(req_id, int) or isinstance(req_id, bool) or not isinstance(ok, bool):
            raise ProtocolError("响应帧缺少 id/ok")
        with self._state_lock:
            wait_q = self._pending.pop(req_id, None)
        if wait_q is None:
            self._emit_log("warn", f"迟到响应 id={req_id} 已丢弃")
            return
        if ok:
            body = frame.get("b")
            wait_q.put(Response(body if isinstance(body, dict) else {}))
        else:
            wait_q.put(RequestRejected(str(frame.get("error") or "请求被拒绝")))

    def _handle_event(self, frame: dict[str, Any]) -> None:
        if frame.get("ev") != "state":
            return
        event = StateEvent.from_json(frame.get("b") if isinstance(frame.get("b"), dict) else {})
        if event and self._event_handler:
            try:
                self._event_handler(event)
            except Exception as exc:
                self._emit_log("warn", f"事件回调异常: {exc}")

    def _shutdown(self, failure: Optional[Exception]) -> None:
        with self._state_lock:
            was_authenticated = self._authenticated
            self._closing = True
            self._authenticated = False
            waiters = list(self._pending.values())
            self._pending.clear()
            sock, self._sock = self._sock, None
        self._hb_stop.set()
        err = failure or ConnectionClosed("连接已关闭")
        for wait_q in waiters:
            try:
                wait_q.put_nowait(err)
            except queue.Full:
                pass
        self._recv_buf.clear()
        if sock:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                sock.close()
            except OSError:
                pass
        if failure and was_authenticated and self._failure_handler:
            try:
                self._failure_handler(failure)
            except Exception:
                pass

    def close(self) -> None:
        with self._state_lock:
            was_connected = self._authenticated or self._sock is not None
        if was_connected:
            self._shutdown(None)
        else:
            with self._state_lock:
                self._closing = True
                self._authenticated = False
            self._hb_stop.set()
