"""全功能验证：模拟两台显示器 Agent，逐项验证控件、防抖、滚动条、自动化与双屏同步。

运行：python tests/test_full.py
测试使用临时 APPDATA，不触碰用户真实凭据与配置。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import shutil
import socket
import sys
import tempfile
import threading
import time
from pathlib import Path

# 在导入任何 core/ui 模块之前隔离用户数据目录
TMP_HOME = Path(tempfile.mkdtemp(prefix="gpro-test-"))
os.environ["APPDATA"] = str(TMP_HOME)
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from PyQt6.QtWidgets import QApplication

from core import automation as AUTO
from core.credentials import (AgentCredentials, load_devices, load_settings,
                              save_settings)
from core.logging import LOGGER
from core.session import DisplayManager
from core.snapshot import Snapshot
from ui.window import MainWindow


class MockReject(Exception):
    """模拟 Agent 拒绝命令（如 unsupported light mode）。"""


class MockAgent:
    """实现协议 v3 的最小显示器端模拟器，记录收到的全部命令。"""

    def __init__(self, port: int = 0):
        self.device_id = secrets.token_hex(16)
        self.token = secrets.token_hex(32)
        self.commands: list[tuple[str, dict]] = []
        self.lock = threading.Lock()
        self.conns: set = set()
        self.drop_ping = False
        # 握手 caps：默认与旧版 Agent 一致不带 versionCode，升级测试可按需覆写
        self.caps: dict = {"jniRead": True}
        self.srv = socket.socket()
        self.srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.srv.bind(("127.0.0.1", port))
        self.srv.listen(2)
        self.port = self.srv.getsockname()[1]
        self.stop = threading.Event()
        self.state = {"volume": 20, "muted": False, "backlight": 80,
                      "lastNonZeroVolume": 20}
        self.block_source_switch = False
        self.is_hdr = False
        self.jni: dict[str, int] = {}
        self.ignore_jni: set[str] = set()
        self.sound = {"modeId": 0, "outputDevice": 0, "dapSurround": 3,
                      "dapDialogueEnhance": 4, "dapBassEnhance": 5,
                      "eqLevels": [0, 0, 0, 0, 0]}
        self.settings = {
            "picture_mode": "10", "picture_preset_scenario": "64",
            "picture_backlight": "80", "picture_contrast": "50",
            "picture_brightness": "50", "picture_saturation": "50",
            "picture_hue": "50", "picture_sharpness": "20",
            "picture_color_temperature": "2", "picture_local_dimming": "2",
            "mitv.tvplayer.hdmi.last.source": "29",
            "tv_picture_advanced_video_color_space": "6",
            "atmosphere_light_switcher_pm2": "2",
            "atmosphere_light_illumination": "8",
        }
        self.thread = threading.Thread(target=self._accept_loop, daemon=True)
        self.thread.start()

    @property
    def cred(self) -> AgentCredentials:
        return AgentCredentials(host="127.0.0.1", device_id=self.device_id,
                                token=self.token, port=self.port,
                                device_model="Mock G Pro 27U", alias="测试显示器")

    def _accept_loop(self):
        while not self.stop.is_set():
            try:
                self.srv.settimeout(0.5)
                conn, _ = self.srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._session, args=(conn,), daemon=True).start()

    def _session(self, conn):
        conn.settimeout(5)
        nonce = secrets.token_hex(32)
        with self.lock:
            self.conns.add(conn)

        def send(obj):
            conn.sendall((json.dumps(obj, separators=(",", ":")) + "\n").encode())

        try:
            send({"t": "hello", "v": 3, "deviceId": self.device_id,
                  "nonce": nonce, "caps": dict(self.caps)})
            line = b""
            while b"\n" not in line:
                chunk = conn.recv(4096)
                if not chunk:
                    return
                line += chunk
            auth = json.loads(line.split(b"\n")[0])
            expected = hmac.new(bytes.fromhex(self.token), bytes.fromhex(nonce),
                                hashlib.sha256).hexdigest()
            assert auth["proof"] == expected
            send({"t": "auth", "ok": True})
            # 与真实 Agent 一致：认证后读超时为 0（不因空闲关闭连接）
            conn.settimeout(None)
            buf = b""
            while not self.stop.is_set():
                chunk = conn.recv(65536)
                if not chunk:
                    break
                buf += chunk
                while b"\n" in buf:
                    raw, _, buf = buf.partition(b"\n")
                    req = json.loads(raw)
                    if req["cmd"] == "ping" and self.drop_ping:
                        with self.lock:
                            self.commands.append(("ping", {}))
                        continue
                    try:
                        body = self._handle(req["cmd"], req.get("p") or {})
                        send({"t": "res", "id": req["id"], "ok": True, "b": body})
                    except MockReject as exc:
                        send({"t": "res", "id": req["id"], "ok": False, "error": str(exc)})
        except (OSError, ValueError, KeyError, AssertionError):
            pass
        finally:
            conn.close()
            with self.lock:
                self.conns.discard(conn)

    def drop_clients(self) -> None:
        """强制断开所有已建立的客户端连接（模拟显示器端掉线/网络中断）。"""
        with self.lock:
            conns = list(self.conns)
        for conn in conns:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                conn.close()
            except OSError:
                pass

    def _handle(self, cmd, p):
        with self.lock:
            self.commands.append((cmd, dict(p)))
        if cmd == "setting.getBatch":
            return {"values": {k: self.settings.get(k, "2") for k in p.get("keys", [])}}
        if cmd == "ping":
            return {"pong": int(time.time() * 1000)}
        if cmd == "setting.set":
            self.settings[p["key"]] = str(p["value"])
            return {"ok": True}
        if cmd == "jni.batchGet":
            values = {}
            for key in p.get("keys", []):
                if key == "g_disp__disp_back_light":
                    values[key] = str(self.state["backlight"])
                else:
                    values[key] = str(self.jni.get(key, "2"))
            return {"values": values}
        if cmd == "jni.set":
            key = p.get("key", "")
            value = int(p.get("value", 0))
            # 模拟 Agent JniWriteWhitelist 的真实校验
            if key == "g_video__vid_hdr_tone_mapping_mode":
                raise MockReject("jni key not writable")
            if key == "g_video__clr_temp" and not (0 <= value <= 6):
                raise MockReject("g_video__clr_temp value out of range")
            if key not in self.ignore_jni:
                self.jni[key] = value
            return {"ok": True}
        if cmd == "state":
            return dict(self.state)
        if cmd == "volume.set":
            value = int(p["value"])
            if p.get("unmute"):
                self.state["muted"] = False
            self.state["volume"] = value
            # 与 Agent UnmuteRestore.afterExplicitVolumeSet 一致：目标 0 清空记忆
            self.state["lastNonZeroVolume"] = value if value > 0 else 0
            return dict(self.state)
        if cmd == "volume.mute":
            want = bool(p["muted"])
            if want:
                if not self.state.get("muted") and self.state["volume"] > 0:
                    self.state["lastNonZeroVolume"] = self.state["volume"]
                self.state["muted"] = True
                self.state["volume"] = 0
            else:
                self.state["muted"] = False
                # 与固件一致：取消静音后异步恢复静音前音量（首包直接带恢复后的值）
                if self.state["volume"] == 0 and self.state.get("lastNonZeroVolume", 0) > 0:
                    self.state["volume"] = self.state["lastNonZeroVolume"]
            return dict(self.state)
        if cmd == "backlight.set" or cmd == "backlight.ramp":
            self.state["backlight"] = int(p["value"])
            return dict(self.state)
        if cmd == "soundEffectGet":
            return {"state": dict(self.sound)}
        if cmd == "soundEffectSet":
            for key in ("modeId", "outputDevice", "dapSurround",
                        "dapDialogueEnhance", "dapBassEnhance"):
                if key in p:
                    self.sound[key] = int(p[key])
            if isinstance(p.get("eqLevels"), list):
                self.sound["eqLevels"] = [int(v) for v in p["eqLevels"]]
            return {"state": dict(self.sound)}
        if cmd == "source.switch":
            if not self.block_source_switch:
                self.settings["mitv.tvplayer.hdmi.last.source"] = str(p["input"])
            return {"input": p["input"], "started": True}
        if cmd == "light.set":
            # 与 GProCopilotAgent ColorfulLedSpec.resolve 完全一致的校验
            valid_modes = {"off", "ambient", "cycle", "lighting", "solid"}
            if p.get("mode") not in valid_modes:
                raise MockReject("unsupported light mode")
            for key, low, high in (("illumination", 0, 14), ("colorTemp", 0, 2),
                                   ("colorValue", 0, 4)):
                if key in p and not isinstance(p[key], int):
                    raise MockReject(f"invalid {key}")
            self.settings["atmosphere_light_switcher_pm2"] = str(
                {"off": 4, "lighting": 0, "solid": 2, "ambient": 1, "cycle": 3}[p["mode"]]
            )
            for key, skey in (("illumination", "atmosphere_light_illumination"),
                              ("colorTemp", "atmosphere_light_color_temp"),
                              ("colorValue", "atmosphere_light_color_value")):
                if key in p:
                    self.settings[skey] = str(p[key])
            return {"mode": p["mode"], "ok": True}
        if cmd == "video.info":
            return {"isHDR": bool(self.is_hdr)}
        return {"ok": True}

    def count(self, cmd: str) -> int:
        with self.lock:
            return sum(1 for c, _ in self.commands if c == cmd)

    def last(self, cmd: str) -> dict | None:
        with self.lock:
            for c, p in reversed(self.commands):
                if c == cmd:
                    return p
        return None

    def clear(self):
        with self.lock:
            self.commands.clear()

    def close(self):
        self.stop.set()
        self.drop_clients()
        try:
            self.srv.close()
        except OSError:
            pass


def pump(app, seconds: float = 0.4):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        app.processEvents()
        time.sleep(0.02)


def test_coalesced_frames() -> None:
    """验证 TCP 粘包：一行内合并 res + ev 或 auth + ev 都能正确解析。"""
    import hashlib, hmac
    from core.protocol import AgentClient

    did, tok = secrets.token_hex(16), secrets.token_hex(32)
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    events = []

    def serve():
        conn, _ = srv.accept()
        nonce = secrets.token_hex(32)
        conn.sendall((json.dumps({"t": "hello", "v": 3, "deviceId": did,
                                  "nonce": nonce, "caps": {}}) + "\n").encode())
        line = b""
        while b"\n" not in line:
            line += conn.recv(4096)
        auth = json.loads(line.split(b"\n")[0])
        assert auth["proof"] == hmac.new(bytes.fromhex(tok), bytes.fromhex(nonce),
                                         hashlib.sha256).hexdigest()
        ev1 = {"t": "ev", "ev": "state", "b": {"seq": 1, "ts": 1, "source": "osd",
                                               "values": {"volume": 41}}}
        # auth 响应与事件帧粘在同一个 TCP 包
        conn.sendall((json.dumps({"t": "auth", "ok": True}) + "\n"
                      + json.dumps(ev1) + "\n").encode())
        while True:
            chunk = conn.recv(4096)
            if not chunk:
                break
            req = json.loads(chunk.split(b"\n")[0])
            ev2 = {"t": "ev", "ev": "state", "b": {"seq": 2, "ts": 2, "source": "osd",
                                                   "values": {"backlight": 88}}}
            # res 与事件帧粘在同一个 TCP 包
            conn.sendall((json.dumps({"t": "res", "id": req["id"], "ok": True,
                                      "b": {"pong": 1}}) + "\n"
                          + json.dumps(ev2) + "\n").encode())
        conn.close()

    threading.Thread(target=serve, daemon=True).start()
    cli = AgentClient("127.0.0.1", did, tok, port=port)
    cli.set_handlers(event_handler=events.append)
    cli.connect()
    res = cli.request("ping")
    time.sleep(0.2)
    cli.close()
    srv.close()
    assert res.body.get("pong") == 1, "粘包下请求响应丢失"
    assert len(events) == 2, f"粘包下事件丢失: {len(events)}"
    assert events[0].volume == 41 and events[1].backlight == 88, "粘包下事件解析错误"


def main():
    app = QApplication([])
    a, b = MockAgent(), MockAgent()
    errors: list[str] = []

    def check(cond, msg):
        if not cond:
            errors.append(msg)
            print("  [FAIL]", msg)
        else:
            print("  [OK]", msg)

    print("\n=== 1. 凭据持久化与双显示器会话 ===")
    mgr = DisplayManager(on_change=lambda k, s: None, on_log=lambda lv, m: None)
    mgr.add_device(a.cred)
    mgr.add_device(b.cred)
    check(len(load_devices()) == 2, "两台显示器凭据 DPAPI 加密持久化")
    check(mgr.connect_all() == {a.device_id: True, b.device_id: True}, "两台显示器同时连接成功")
    check(len(mgr.connected_sessions()) == 2, "在线会话数为 2")

    print("\n=== 2. 同步开关与广播范围 ===")
    primary_key = mgr.primary_id
    other_key = next(k for k in mgr.sessions if k != primary_key)
    mgr.set_sync(False)
    mgr.broadcast(lambda c: c.set_backlight(66))
    ok_a = a.count("backlight.set")
    ok_b = b.count("backlight.set")
    check((ok_a, ok_b) == ((1, 0) if primary_key == a.device_id else (0, 1)),
          f"同步关闭时仅主显示器收到命令 (a={ok_a}, b={ok_b})")
    mgr.set_sync(True)
    mgr.broadcast(lambda c: c.set_backlight(72))
    check(a.count("backlight.set") == ok_a + 1 and b.count("backlight.set") == ok_b + 1,
          "同步开启时两台显示器都收到命令")

    print("\n=== 3. 主窗口构建、页面切换与滚动条 ===")
    # 避免 MainWindow 构造时重复连接两台模拟器：先清空临时凭据，随后注入同一 manager
    from core.credentials import clear_credentials
    clear_credentials()
    # 测试隔离：默认按「控制台本地会话」运行，必须在构造 MainWindow 之前打桩
    # （窗口初始化时会读取远程会话状态决定是否进入远程配置冻结模式）；
    # 第 27 节单独打桩验证远程会话行为
    import ui.window as _WIN_TEST
    _WIN_TEST.is_remote_session = lambda: False
    _WIN_TEST.remote_session_active = lambda: False
    _WIN_TEST.remote_session_disconnected = lambda: False
    win = MainWindow()
    # 测试隔离：停止真实的 Windows HDR 周期查询，避免后台线程覆盖测试桩状态
    # 或真的切换本机 HDR 开关（各节需要时自行设置 win._win_hdr_state / 打桩）
    win._hdr_timer.stop()
    win._win_hdr_querying = True
    win.resize(1060, 700)
    win.show()
    pump(app, 0.2)
    win.manager.close_all()
    win.manager = mgr
    win.automation.manager = mgr
    win._update_status_pill()
    win._refresh_device_rows()
    a.clear(); b.clear()

    for key in win.nav_buttons:
        win.switch_page(key)
        pump(app, 0.05)
        area = win._pages[key]
        sb = area.verticalScrollBar()
        ok = (sb.maximum() == 0) or sb.isVisible()
        check(ok, f"页面 {key} 滚动条状态正常 (max={sb.maximum()}, visible={sb.isVisible()})")
    win.switch_page("settings")
    pump(app, 0.1)
    check(win._pages["settings"].verticalScrollBar().maximum() > 0,
          f"设置页在小窗口下可滚动 (max={win._pages['settings'].verticalScrollBar().maximum()})")

    print("\n=== 4. 滑块防抖、双屏生效与写入保护 ===")
    win.switch_page("overview")
    pump(app, 0.1)
    a.clear(); b.clear()
    for v in (91, 88, 84, 78):
        win.ov_backlight.slider.setValue(v)
        app.processEvents()
    pump(app, 0.6)
    check(a.count("backlight.set") == 1 and b.count("backlight.set") == 1,
          "连续拖动背光合并为 1 次命令并同步到 2 台")
    check(a.last("backlight.set") == {"value": 78}, "背光最终值正确 (78)")

    # 模拟写入保护期内旧快照推送
    win.on_snapshot(a.device_id, Snapshot(backlight=10, volume=10))
    check(win.ov_backlight.slider.value() == 78, "保护期内旧快照不会把滑块回弹")

    for v in (28, 31, 35):
        win.ov_volume.slider.setValue(v)
        app.processEvents()
    pump(app, 0.6)
    check(a.count("volume.set") == 1 and b.count("volume.set") == 1,
          "音量拖动防抖并同步到 2 台")
    check(a.state["volume"] == 35 and win.ov_volume.slider.value() == 35,
          "音量真机状态与滑块一致 (35)")

    print("\n=== 5. 全控件命令映射（双屏同步） ===")
    a.clear(); b.clear()
    # 概览
    win.ov_mute.check.setChecked(True)
    win.ov_contrast.slider.setValue(60)
    win.ov_sharpness.slider.setValue(33)
    win.ov_sdr_modes.buttons[2].click()
    win.ov_color_temp.combo.setCurrentIndex(1)
    win.ov_source.buttons[30].click()
    # 显示
    win.disp_black_level.slider.setValue(44)
    win.disp_saturation.slider.setValue(55)
    win.disp_hue.slider.setValue(48)
    win.disp_local_dimming.combo.setCurrentIndex(1)
    win.disp_color_temp.combo.setCurrentIndex(2)
    win.disp_gamma_offset.combo.setCurrentIndex(1)
    win.disp_usbc_type.combo.setCurrentIndex(1)
    # 声音
    win.aud_output.combo.setCurrentIndex(1)
    win.aud_mode.combo.setCurrentIndex(1)
    win.aud_surround.slider.setValue(6)
    win.aud_eq[0].slider.setValue(3)
    win.btn_reset_eq.click()
    # 游戏
    win.game_crosshair.set_value(2)
    win.game_crosshair.combo.setCurrentIndex(
        win.game_crosshair.combo.findData(2))
    win.game_fps.combo.setCurrentIndex(1)
    # 氛围灯
    win.light_illumination.slider.setValue(11)
    win.light_color.combo.setCurrentIndex(2)
    pump(app, 2.5)  # 含信号源回读确认（约 0.8s）
    must_have = ["volume.mute", "setting.set", "source.switch", "jni.set",
                 "soundEffectSet", "light.set", "usbCSet"]
    for cmd in must_have:
        check(a.count(cmd) > 0 and b.count(cmd) > 0, f"命令 {cmd} 已同步下发到 2 台")

    print("\n=== 6. 自动化：预设 CRUD、应用与定时任务 ===")
    snap = Snapshot(picture_mode=2, backlight=77, volume=31, local_dimming=2,
                    color_temp=2, contrast=55, light_mode=2, light_illumination=9,
                    sound_mode=0, audio_output_device=0)
    primary = mgr.primary_session()
    primary.controller.snapshot = snap
    win.profile_name.setText("夜间观影")
    win._save_current_profile()
    profiles = AUTO.load_profiles()
    check(len(profiles) == 1 and profiles[0].name == "夜间观影", "保存当前状态为预设")
    check(profiles[0].values.get("backlight") == 77, "预设捕获背光参数")

    a.clear(); b.clear()
    win._apply_profile_now(profiles[0])
    pump(app, 0.6)
    check(a.count("backlight.set") > 0 and b.count("backlight.set") > 0,
          "应用预设同步到 2 台显示器")

    # 定时任务（直接写入验证调度器）
    now = time.localtime()
    hhmm = f"{now.tm_hour:02d}:{now.tm_min:02d}"
    p = AUTO.load_profiles()[0]
    p.schedule = hhmm
    p.enabled = True
    AUTO.save_profiles([p])
    win._refresh_profile_list()
    check(win.task_list.count() == 1, "定时任务列表正确显示")
    mgr.automation_fired = None

    class CaptureLog:
        msgs = []
        def __call__(self, lv, m):
            self.msgs.append(m)
            if "定时任务触发" in m:
                mgr.automation_fired = True
    win.automation.on_log = CaptureLog()
    win.automation._tick()
    pump(app, 0.6)
    check(getattr(mgr, "automation_fired", False) is True, "定时任务在设定时间触发")

    # 删除定时任务与预设
    p = AUTO.load_profiles()[0]
    p.schedule = None
    AUTO.save_profiles([p])
    win._refresh_profile_list()
    check(win.task_list.count() == 0, "删除定时任务")

    print("\n=== 7. 持久化日志 ===")
    log_files = list((TMP_HOME / "GProCopilotWin" / "logs").glob("GProCopilotWin-*.log"))
    check(bool(log_files) and "启动" in log_files[0].read_text(encoding="utf-8"),
          f"磁盘日志已生成 ({log_files[0].name if log_files else '无'})")

    print("\n=== 8. 氛围灯模式映射与整套参数下发 ===")
    ctrl = mgr.primary_session().controller
    target = a if ctrl.client.device_id == a.device_id else b
    a.clear(); b.clear()
    expected_modes = {4: "off", 0: "lighting", 2: "solid", 1: "ambient", 3: "cycle"}
    for ui_mode, proto in expected_modes.items():
        ctrl.set_light(mode=ui_mode)
        sent = target.last("light.set")
        check(sent and sent.get("mode") == proto,
              f"UI 模式 {ui_mode} → Agent 协议名 {proto}")
        check(all(k in sent for k in ("illumination", "colorTemp", "colorValue")),
              f"模式 {ui_mode} 下发整套参数（不重置亮度/颜色）")
    with ctrl._lock:
        ctrl.snapshot.light_mode = 2
        ctrl.snapshot.light_illumination = 8
        ctrl.snapshot.light_color_temp = 1
        ctrl.snapshot.light_color_value = 3
    target.clear()
    ctrl.set_light(illumination=11)
    sent = target.last("light.set")
    check(sent == {"mode": "solid", "illumination": 11, "colorTemp": 1, "colorValue": 3},
          "仅改亮度时保留当前模式与颜色（Agent 不会被默认值重置）")
    try:
        ctrl.set_light(mode=99)
        check(False, "非法模式应被拒绝")
    except ValueError:
        check(True, "非法模式在客户端即被拒绝")

    print("\n=== 9. TCP 粘包（响应 + 事件同帧） ===")
    try:
        test_coalesced_frames()
        check(True, "auth/res 与 ev 粘包下全部正确解析")
    except Exception as exc:
        check(False, f"粘包测试失败：{exc}")

    print("\n=== 10. 氛围灯置灰 / 时间段规则 / 推荐配置 / 出厂还原 / 显示模式与浮窗 ===")
    for m, expect in ((4, (False, False, False)), (0, (True, True, False)),
                      (2, (True, False, True)), (1, (False, False, False)),
                      (3, (False, False, False))):
        win.light_mode.set_value(m)
        win._update_light_controls()
        got = (win.light_illumination.isEnabled(),
               win.light_color_temp.isEnabled(), win.light_color.isEnabled())
        check(got == expect, f"氛围灯模式 {m} 不可用控件已置灰")

    r1 = AUTO.ScheduleRule(id="r1", profile_name="白天办公", start="08:00", end="19:00")
    r2 = AUTO.ScheduleRule(id="r2", profile_name="夜间观影", start="19:00", end="23:30")
    check(AUTO.active_rule([r1, r2], 8 * 60) == r1, "时间段 08:00 命中日间规则")
    check(AUTO.active_rule([r1, r2], 19 * 60) == r2, "时间段 19:00 命中夜间规则")
    check(AUTO.active_rule([r1, r2], 23 * 60 + 30) is None, "时间段结束点自动释放")
    rn = AUTO.ScheduleRule(id="rn", profile_name="深夜", start="23:00", end="02:00")
    check(AUTO.active_rule([rn], 1 * 60) == rn, "跨午夜时间段正确命中")

    from core import catalog as C
    from core.pipeline import MonitorController
    ctrl = mgr.primary_session().controller
    target = a if ctrl.client.device_id == a.device_id else b
    a.clear(); b.clear()
    ctrl.apply_recommended(C.RECOMMENDED_CONFIGS[2])
    cmds = [c for c, _ in target.commands]
    check("backlight.set" in cmds and "light.set" in cmds and "jni.set" in cmds,
          "一键推荐配置下发画面/控光/氛围灯")
    a.clear(); b.clear()
    ctrl.snapshot.signal_is_hdr = True
    ctrl.apply_recommended(C.RECOMMENDED_CONFIGS[2])
    hdr_mode = [p.get("value") for c, p in target.commands
                if c == "jni.set" and p.get("key") == "g_video__picture_mode"]
    check(hdr_mode == [C.PICTURE_MODE_TO_MTK[15]],
          "HDR 信号下推荐配置自动映射到对应 HDR 画面模式")
    ctrl.snapshot.signal_is_hdr = False
    a.clear(); b.clear()
    ctrl.reset_factory()
    reset_ok = any(
        c == "jni.set" and p.get("key") == "g_fusion_picture__pic_reset_def_bypicmode"
        and p.get("value") == 0 and p.get("upd") == 3
        for c, p in target.commands
    )
    check(reset_ok, "一键还原调用显示器出厂默认 JNI 键")

    from core import display_mode as DM
    win.set_display_mode.set_value("laptop")
    win._on_display_mode_changed("laptop")
    pump(app, 0.1)
    check(not win.quick_panel.follow_btn.isHidden()
          and not win.quick_panel.builtin_bright.isHidden(),
          "笔记本模式浮窗显示跟随/独立与内建屏亮度")
    win.set_display_mode.set_value("desktop")
    win._on_display_mode_changed("desktop")
    pump(app, 0.1)
    check(win.quick_panel.follow_btn.isHidden()
          and win.quick_panel.builtin_bright.isHidden(),
          "台式机模式浮窗隐藏笔记本专属控件")

    orig_adb = MonitorController._switch_source_via_adb
    adb_calls = []
    def fake_adb(host, source):
        adb_calls.append((host, source))
        target.settings["mitv.tvplayer.hdmi.last.source"] = str(source)
    MonitorController._switch_source_via_adb = staticmethod(fake_adb)
    target.block_source_switch = True
    target.settings["mitv.tvplayer.hdmi.last.source"] = "29"
    try:
        ctrl.switch_source(30)
        check(adb_calls == [(ctrl.client.host, 30)], "Agent 切源未生效时自动降级 ADB 真实切源")
    finally:
        MonitorController._switch_source_via_adb = orig_adb
        target.block_source_switch = False

    print("\n=== 11. 自动化崩溃修复 / 删除按钮 / AI 推荐设置 ===")
    from PyQt6.QtCore import QTimer, QTime
    from PyQt6.QtWidgets import QPushButton as _QPushButton

    def _walk_buttons(lay):
        out = []
        for i in range(lay.count()):
            it = lay.itemAt(i)
            if it is None:
                continue
            w = it.widget()
            if isinstance(w, _QPushButton):
                out.append(w)
            if w is not None and w.layout() is not None:
                out += _walk_buttons(w.layout())
            elif it.layout() is not None:
                out += _walk_buttons(it.layout())
        return out

    # 一键推荐设置已迁到「显示」页，自动化页不再有推荐配置卡
    check(not hasattr(win, "recommend_row"), "自动化页已移除推荐配置卡")
    check(hasattr(win, "ai_scene_input") and hasattr(win, "btn_ai_generate")
          and hasattr(win, "ai_result"), "显示页包含 AI 推荐设置控件")
    check(win.btn_reset_factory.parent() is not None, "还原出厂设置按钮已挂在显示页")

    # 场景预设详情区的删除按钮（列表行只负责选中，操作按钮在右侧详情）
    AUTO.save_profiles([AUTO.Profile(name="夜间观影", values={"backlight": 60})])
    AUTO.save_rules([])
    win._selected_profile_name = None
    win._refresh_profile_list()
    pump(app, 0.1)
    prof_btns = _walk_buttons(win.profile_detail_layout)
    del_prof_btn = next((b for b in prof_btns if b.text() == "删除"
                         and b.objectName() == "DangerLink"), None)
    check(del_prof_btn is not None, "场景预设详情区有明确的「删除」按钮")

    # 真实按钮点击「+ 新增任务」不再崩溃
    # （clicked 会把 checked=False 传给 _add_scheduled_task，此前被当成待编辑规则）
    def _accept_task_dialog():
        dlg = app.activeModalWidget()
        if dlg is not None and hasattr(dlg, "btn_ok"):
            dlg.ed_start.setTime(QTime(20, 0))
            dlg.ed_end.setTime(QTime(22, 0))
            dlg.btn_ok.click()

    QTimer.singleShot(300, _accept_task_dialog)
    win.btn_add_task.click()
    pump(app, 0.3)
    rules = AUTO.load_rules()
    check(len(rules) == 1 and rules[0].start == "20:00" and rules[0].end == "22:00",
          "点击「+ 新增任务」正常创建时间段规则（不崩溃）")

    task_del = next((b for b in _walk_buttons(win.task_list)
                     if b.text() == "删除" and b.objectName() == "DangerLink"), None)
    check(task_del is not None, "定时任务行有明确的「删除」按钮")

    def _accept_confirm():
        dlg = app.activeModalWidget()
        if dlg is not None and hasattr(dlg, "btn_ok"):
            dlg.btn_ok.click()

    if task_del is not None:
        QTimer.singleShot(250, _accept_confirm)
        task_del.click()
        pump(app, 0.3)
        check(len(AUTO.load_rules()) == 0, "点击「删除」经确认后移除定时任务")

    # 删除预设同样需要确认（按钮位于详情区）
    del_prof_btn = next((b for b in _walk_buttons(win.profile_detail_layout)
                         if b.text() == "删除" and b.objectName() == "DangerLink"), None)
    if del_prof_btn is not None:
        QTimer.singleShot(250, _accept_confirm)
        del_prof_btn.click()
        pump(app, 0.3)
        check(len(AUTO.load_profiles()) == 0, "点击「删除」经确认后移除场景预设")

    # AI 推荐：场景 → 配置 → 一键套用（含 HDR 信号域自适应）
    # 本节验证旧行为（自动切域不可用）：显式关闭 Windows HDR 自动切换能力，
    # 避免测试机真实桌面环境支持 HDR 切换时走「自动切域」分支。
    from core import windows_hdr as WH
    win._win_hdr_state = WH.WindowsHdrState(supported=False, error="测试：关闭自动切域")
    win.switch_page("picture")
    pump(app, 0.1)
    ctrl.snapshot.signal_is_hdr = False
    win.ai_scene_input.setText("晚上关灯看电影")
    win._generate_ai_recommendation()
    pump(app, 0.1)
    rec = win._ai_reco
    check(rec is not None and rec.scene == "夜晚观影"
          and rec.values.get("picture_mode") == 3
          and rec.values.get("backlight") == 35,
          "AI 推荐：夜晚观影生成 SDR 电影模式配置")
    check(not win.ai_result.isHidden() and win.ai_result_grid.count() >= 4,
          "AI 推荐结果区显示参数卡片")

    ctrl.snapshot.signal_is_hdr = True
    win._generate_ai_recommendation("晚上关灯看电影")
    check(win._ai_reco.values.get("picture_mode") == 17,
          "HDR 信号下 AI 推荐自动落到 HDR 电影模式")
    a.clear(); b.clear()
    win._apply_ai_recommendation()
    # 套用经统一通道写入并回读校验（两台显示器依次处理），等待写入落到目标机
    deadline = time.monotonic() + 8.0
    while time.monotonic() < deadline:
        pump(app, 0.1)
        if all(any(c == "jni.set" and p.get("key") == "g_video__picture_mode"
                   for c, p in mock.commands) for mock in (a, b)):
            break
    pump(app, 0.3)
    modes = [p.get("value") for c, p in target.commands
             if c == "jni.set" and p.get("key") == "g_video__picture_mode"]
    check(modes == [C.PICTURE_MODE_TO_MTK[17]], "AI 推荐一键套用下发 HDR 电影模式")
    ctrl.snapshot.signal_is_hdr = False

    # HDR 色调映射：只写 Settings（Agent 白名单不接受该 JNI 写）
    a.clear(); b.clear()
    ctrl.set_hdr_tone_mapping(2)
    jni_hdr = [p for c, p in target.commands
               if c == "jni.set" and p.get("key") == "g_video__vid_hdr_tone_mapping_mode"]
    set_hdr = [p for c, p in target.commands
               if c == "setting.set" and p.get("key") == "settings_display_hdr_color_tone"]
    check(not jni_hdr and len(set_hdr) == 1 and str(set_hdr[0].get("value")) == "2",
          "HDR 色调映射只写 Settings，不再触发 jni key not writable")

    # 色温越界自动收敛到 0..6
    a.clear(); b.clear()
    ctrl.set_color_temp(9)
    clr = [p.get("value") for c, p in target.commands
           if c == "jni.set" and p.get("key") == "g_video__clr_temp"]
    check(bool(clr) and all(0 <= int(v) <= 6 for v in clr),
          "色温越界值自动收敛到 Agent 允许范围")

    # 写入顺序（参考 Mimonitor_Toolbox）：VRR 先于画面模式、参数最后
    ctrl.snapshot.input_source = C.INPUT_DP
    ctrl.snapshot.mode_320hz = False
    ctrl.snapshot.freesync = False
    a.clear(); b.clear()
    ctrl.apply_recommended({"name": "顺序测试", "values": {
        "picture_mode": 4, "mode_320hz": True, "freesync": True, "backlight": 70}})
    jni_keys = [p.get("key") for c, p in target.commands if c == "jni.set"]
    pm_idx = jni_keys.index("g_video__picture_mode") if "g_video__picture_mode" in jni_keys else -1
    vrr_idx = next((i for i, k in enumerate(jni_keys)
                    if k in ("g_video__dp_adaptive_sync", "g_video__freesync_switch",
                             "g_fusion_picture__dp_edid_version",
                             "g_fusion_picture__hdmi_edid_version")), -1)
    check(vrr_idx >= 0 and pm_idx > vrr_idx,
          "推荐配置写入顺序：VRR 先于画面模式，再写其它参数")

    print("\n=== 12. 定时任务轮询还原 / 排序与时间冲突 / 信号域拦截 / 时间线 ===")
    from PyQt6.QtWidgets import QLabel, QMessageBox as _QMB
    from ui.window import TaskDialog as _TaskDialog

    # 自动化轮询单独手动驱动，避免后台线程与断言竞争
    win.automation.stop()
    time.sleep(0.15)

    unsorted = [
        AUTO.ScheduleRule(id="r_night", profile_name="夜晚观影", start="19:00", end="23:00"),
        AUTO.ScheduleRule(id="r_day", profile_name="白天办公", start="08:00", end="19:00"),
        AUTO.ScheduleRule(id="r_game", profile_name="游戏", start="00:00", end="02:00"),
    ]
    AUTO.save_rules(unsorted)
    loaded = AUTO.load_rules()
    check([r.start for r in loaded] == ["00:00", "08:00", "19:00"],
          "定时任务保存/加载自动按开始时间排序")

    overlap = AUTO.find_conflict(
        AUTO.ScheduleRule(id="x", profile_name="X", start="18:00", end="23:00"), loaded)
    check(overlap is not None and overlap.id == "r_day",
          "新增 18:00–23:00 与 08:00–19:00 重叠被识别为冲突")
    no_overlap = AUTO.find_conflict(
        AUTO.ScheduleRule(id="y", profile_name="Y", start="02:00", end="08:00"), loaded)
    check(no_overlap is None, "不重叠的时间段允许保存")
    check(AUTO.rules_overlap(
        AUTO.ScheduleRule(id="m1", profile_name="", start="22:00", end="02:00"),
        AUTO.ScheduleRule(id="m2", profile_name="", start="01:00", end="03:00")),
        "跨午夜重叠时间段可正确检测")
    check(AUTO.conflict_ids(loaded) == set(),
          "首尾相接（08–19 / 19–23）不算冲突")
    conflict_loaded = loaded + [AUTO.ScheduleRule(
        id="r_over", profile_name="重叠", start="18:00", end="23:00")]
    check("r_day" in AUTO.conflict_ids(conflict_loaded)
          and "r_over" in AUTO.conflict_ids(conflict_loaded),
          "冲突规则可被界面标记（r_day / r_over）")

    prof_sdr = AUTO.Profile(name="SDR 办公", values={"picture_mode": 2})
    prof_hdr = AUTO.Profile(name="HDR 电影", values={"picture_mode": 17})
    AUTO.save_profiles([prof_sdr, prof_hdr])

    warnings_seen = []
    orig_warn = _QMB.warning
    _QMB.warning = staticmethod(lambda *a, **k: warnings_seen.append(a))
    try:
        dlg = _TaskDialog([prof_sdr], None, win, existing_rules=loaded,
                          signal_is_hdr=False)
        dlg.ed_profile.setCurrentIndex(0)
        dlg.ed_start.setTime(QTime(18, 30))
        dlg.ed_end.setTime(QTime(20, 0))
        ok_conflict = dlg.validate()
        check(ok_conflict is False and bool(warnings_seen),
              "定时任务弹窗拒绝重叠时间段保存")

        dlg2 = _TaskDialog([prof_hdr], None, win, existing_rules=[],
                           signal_is_hdr=False)
        warnings_seen.clear()
        ok_domain = dlg2.validate()
        check(ok_domain is False and any("信号" in str(w[1]) for w in warnings_seen),
              "定时任务弹窗拒绝与当前信号域不匹配的预设")
        dlg.deleteLater(); dlg2.deleteLater()
    finally:
        _QMB.warning = orig_warn

    ctrl.snapshot.signal_is_hdr = False
    check(AUTO.profile_domain_mismatch(prof_hdr, False) is not None
          and AUTO.profile_domain_mismatch(prof_sdr, False) is None,
          "预设信号域兼容性判定正确")

    win._win_hdr_state = WH.WindowsHdrState(supported=False, error="测试：关闭自动切域")
    win.switch_page("picture")
    win._ai_reco = "stale"
    win.ai_scene_input.setText("HDR 电影")
    win._generate_ai_recommendation()
    pump(app, 0.1)
    check(win._ai_reco is None and win.ai_result.isHidden(),
          "SDR 信号下请求 HDR 场景：弹窗提示且不生成推荐/预设")

    target.clear()
    win._apply_profile_now(prof_hdr)
    pump(app, 0.2)
    check(target.count("jni.set") == 0, "与当前信号不匹配的预设无法应用")

    win.switch_page("automation")
    win._refresh_profile_list()
    pump(app, 0.1)
    check(len(win.auto_timeline_widget.rules) == 3,
          "时间线组件包含全部 3 条启用任务（不再只显示 2 条）")
    check(win.auto_rule_grid.count() == 3,
          "时间线卡片区展示全部 3 条任务")
    card_text = " ".join(lb.text() for lb in win.auto_timeline.findChildren(QLabel))
    check("00:00 – 02:00" in card_text and "08:00 – 19:00" in card_text
          and "19:00 – 23:00" in card_text,
          "时间线卡片写明完整起止时间")
    check("白天办公" in card_text, "时间线卡片包含预设名")
    check(not hasattr(win.auto_timeline_widget, "legend_texts"),
          "时间线内不再绘制内嵌标签，任务信息回到下方独立卡片")
    check(win.auto_timeline_widget.height() == 54,
          "时间线按泳道紧凑收缩高度（单泳道 54px，条下仅留 6px 空白）")

    now_dt = time.localtime()
    now_m = now_dt.tm_hour * 60 + now_dt.tm_min
    def _fmt(m):
        m %= 1440
        return f"{m // 60:02d}:{m % 60:02d}"
    prof_poll = AUTO.Profile(name="轮询还原", values={
        "picture_mode": 2, "backlight": 70, "contrast": 60, "color_temp": 1})
    AUTO.save_profiles([prof_sdr, prof_hdr, prof_poll])
    AUTO.save_rules([AUTO.ScheduleRule(
        id="poll", profile_name="轮询还原",
        start=_fmt(now_m - 60), end=_fmt(now_m + 60), enabled=True)])
    ctrl.snapshot.is_desktop_source = False
    ctrl.snapshot.input_source = C.INPUT_DP
    target.clear()
    CaptureLog.msgs.clear()
    win.automation.enforce_active_rule()
    pump(app, 0.3)
    backs = [p.get("value") for c, p in target.commands if c == "backlight.set"]
    check(not backs, "时段内手动调整不再 3 秒自动回弹（保持一次性临时调整）")
    check(any("临时手动调整" in m for m in CaptureLog.msgs),
          "轮询检测到偏差并记录为临时手动调整")
    win._restore_active_profile()
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        pump(app, 0.15)
        if any(c == "backlight.set" for c, _ in target.commands):
            break
    backs = [p.get("value") for c, p in target.commands if c == "backlight.set"]
    check(bool(backs) and backs[-1] == 70,
          f"点击恢复后按生效任务还原背光 (sent={backs}, logs={CaptureLog.msgs[-4:]})")
    check(any("正在还原为定时任务预设" in m or "重新套用" in m for m in CaptureLog.msgs),
          "恢复动作写入日志")

    AUTO.save_rules([])
    AUTO.save_profiles([])
    win.automation.reconcile_rules()
    win._refresh_profile_list()
    for w in app.topLevelWidgets():
        if isinstance(w, _QMB):
            w.close()

    print("\n=== 13. Windows HDR 开关 / 场景建议 / AI 与定时任务联动 / 回读校验 ===")
    import ctypes as _ct
    from core import windows_hdr as WH
    from core.recommend import recommend as _recommend

    # 13.1 结构尺寸与目标选择（只读逻辑，不调用真实系统开关）
    check(_ct.sizeof(WH._PathInfo) == 72
          and _ct.sizeof(WH._TargetDeviceName) == 420
          and _ct.sizeof(WH._ColorInfoV2) == 36
          and _ct.sizeof(WH._SetHdrState) == 24,
          "DisplayConfig 结构体尺寸与 Windows SDK / 参考实现一致")

    def _mk_target(name, path, tech, hdr_sup, hdr_on, avail=True):
        return WH._DisplayTarget(
            name=name, device_path=path, manufacturer=0x1E93, product=0x27A1,
            connector=1, technology=tech, adapter_low=1, adapter_high=0,
            target_id=2, hdr_supported=hdr_sup, hdr_enabled=hdr_on,
            active_color_mode=1 if hdr_on else 0, limited_by_policy=False,
            available=avail)

    fake_targets = [
        _mk_target("MuMu Virtual Display", r"\\?\DISPLAY#VDD#virtual", 0x80000000, True, False),
        _mk_target("Mi Monitor", r"\\?\DISPLAY#XMI27A1#DP", 10, True, False),
    ]
    _orig_user32 = WH._user32
    _orig_enum = WH._enumerate_targets

    class _FakeUser32:
        def __init__(self, tgt, ret=0, apply=True):
            self.tgt = tgt
            self.ret = ret
            self.apply = apply
            self.calls = 0

        def DisplayConfigSetDeviceInfo(self, ptr):
            self.calls += 1
            pkt = _ct.cast(ptr, _ct.POINTER(WH._SetHdrState)).contents
            if self.ret == 0 and self.apply:
                self.tgt.hdr_enabled = bool(pkt.enable)
            return self.ret

    fake32 = _FakeUser32(fake_targets[1])
    WH._user32 = fake32
    WH._enumerate_targets = lambda: list(fake_targets)
    try:
        st = WH.query()
        check(st.supported and not st.enabled and st.display_name == "Mi Monitor",
              "Windows HDR 查询：选中物理 Mi Monitor，忽略虚拟显示器")
        st2 = WH.set_enabled(True, wait=True, timeout=0.5)
        check(fake32.calls == 1 and st2.enabled and fake_targets[1].hdr_enabled,
              "Windows HDR 写入后回读一致（开启）")
        st3 = WH.set_enabled(True, wait=True, timeout=0.5)
        check(fake32.calls == 1 and st3.enabled,
              "Windows HDR 状态已一致时不重复写入")
        st4 = WH.set_enabled(False, wait=True, timeout=0.5)
        check(st4.enabled is False and fake_targets[1].hdr_enabled is False,
              "Windows HDR 关闭并回读一致")
        # 写入失败
        fake32.ret = 87
        try:
            WH.set_enabled(True, wait=True, timeout=0.5)
            fail_written = False
        except WH.WindowsHdrError as exc:
            fail_written = "不支持" in str(exc) or "失败" in str(exc)
        check(fail_written, "Windows HDR 写入被系统拒绝时抛出明确错误")
        fake32.ret = 0
        # 回读不一致（系统接受写入但状态未变）
        fake32.apply = False
        try:
            WH.set_enabled(True, wait=True, timeout=0.35)
            fail_readback = False
        except WH.WindowsHdrError as exc:
            fail_readback = "回读校验失败" in str(exc)
        check(fail_readback, "Windows HDR 回读校验失败会报错（不允许假成功）")

        # 远程桌面会话：Windows 仅暴露 Default_Monitor 虚拟路径，不能误选为物理显示器
        remote_tgt = _mk_target(
            "",
            r"\\?\DISPLAY#Default_Monitor#1&c528b8a&0&UID256#{e6f07b5f-ee97-4a90-b076-33f57bf4eaa7}",
            0xFFFFFFFF, True, False)
        WH._enumerate_targets = lambda: [remote_tgt]
        st_remote = WH.query()
        check(not st_remote.supported and "远程桌面" in (st_remote.error or ""),
              "远程桌面 Default_Monitor 不当作可控物理显示器（查询返回明确原因）")
        try:
            WH.set_enabled(True, wait=True, timeout=0.1)
            remote_err = ""
        except WH.WindowsHdrError as exc:
            remote_err = str(exc)
        check("远程桌面" in remote_err and "code=31" not in remote_err,
              "远程桌面会话下切换 Windows HDR 直接给出明确原因而非 code=31")
        WH._enumerate_targets = lambda: [remote_tgt, fake_targets[1]]
        check([t.name for t in WH._select_targets(WH._enumerate_targets())] == ["Mi Monitor"],
              "远程虚拟显示器与物理显示器并存时只选物理显示器")
        # 远程桌面下应用 SDR 预设：返回明确原因，不再误报「Windows HDR 已关闭，但信号域仍是 HDR」
        WH._enumerate_targets = lambda: [remote_tgt]
        _ctrl_hdr13 = mgr.primary_session().controller
        _sig13 = _ctrl_hdr13.snapshot.signal_is_hdr
        _ctrl_hdr13.snapshot.signal_is_hdr = True
        try:
            _okr13, _reason13 = win.automation.ensure_profile_domain(
                AUTO.Profile(name="远程SDR", values={"picture_mode": 2}), [_ctrl_hdr13])
            check(not _okr13 and "远程桌面" in (_reason13 or ""),
                  "远程桌面会话切换 SDR 预设返回明确的远程会话原因")
        finally:
            _ctrl_hdr13.snapshot.signal_is_hdr = _sig13
    finally:
        WH._user32 = _orig_user32
        WH._enumerate_targets = _orig_enum

    # 13.2 AI 场景推荐：HDR 适用场景 + 本机建议
    r_sdr = _recommend("晚上关灯看电影", is_hdr=False, auto_hdr=True)
    check(r_sdr.scene == "夜晚观影" and r_sdr.values.get("picture_mode") == 17
          and r_sdr.is_hdr and r_sdr.needs_hdr_switch and r_sdr.mismatch is None,
          "自动切域开启：SDR 下「晚上关灯看电影」推荐 HDR 电影（17）并标记需开启 HDR")
    check(r_sdr.values.get("hdr_tone_mapping") == 1
          and r_sdr.values.get("local_dimming") == 3,
          "HDR 电影推荐：色调映射「层次」+ 精密控光「高」")
    advise_all = " ".join(r_sdr.advice)
    check("Windows HDR" in advise_all and "1152 分区" in advise_all
          and "HDR 校准" in advise_all and "杜比视界" in advise_all,
          "HDR 电影建议包含：仅 HDR 内容开启、HDR 校准、杜比视界限制与 1152 分区光晕")
    r_game = _recommend("RPG 游戏", is_hdr=False, auto_hdr=True)
    check(r_game.values.get("picture_mode") == 15
          and r_game.values.get("hdr_tone_mapping") == 0
          and "HGiG" in " ".join(r_game.advice),
          "RPG 推荐 HDR 游戏 + HGiG 建议")
    r_fps = _recommend("CS2 竞技", is_hdr=True, auto_hdr=True)
    check(r_fps.values.get("picture_mode") == 4 and not r_fps.is_hdr
          and r_fps.needs_hdr_switch and r_fps.values.get("local_dimming") == 1
          and "320Hz" in " ".join(r_fps.advice),
          "竞技场景推荐 SDR（关闭 HDR），精密控光低，并说明 320Hz 不适合 HDR")
    r_office = _recommend("白天办公", is_hdr=True, auto_hdr=True)
    check(not r_office.is_hdr and r_office.needs_hdr_switch
          and "发灰" in " ".join(r_office.advice) and "光晕" in " ".join(r_office.advice),
          "办公场景推荐 SDR，并说明 HDR 下发灰与文字光晕")
    r_design = _recommend("设计修图", is_hdr=True, auto_hdr=True)
    check(not r_design.is_hdr and "sRGB" in " ".join(r_design.advice),
          "设计修图推荐保持 SDR，避免 HDR 影响色彩判断")
    r_old = _recommend("HDR 电影", is_hdr=False, auto_hdr=False)
    check(r_old.mismatch is not None and r_old.values.get("picture_mode") == 3,
          "关闭自动切域时保留旧行为：SDR 下 HDR 场景给出不匹配提示")

    # 13.3 界面手动开关 + AI 推荐套用自动切域 + 定时任务联动
    mgr.set_sync(False)
    primary = mgr.primary_session()
    ctrl = primary.controller
    main_mock = a if ctrl.client.device_id == a.device_id else b
    hdr_env = {"supported": True, "enabled": False, "writes": []}

    def fake_query():
        return WH.WindowsHdrState(
            supported=True, enabled=hdr_env["enabled"],
            display_name="Mi Monitor", device_path="test://mi")

    def fake_set(enabled, wait=True, timeout=3.5, target_key=None):
        hdr_env["writes"].append(bool(enabled))
        hdr_env["enabled"] = bool(enabled)
        main_mock.is_hdr = bool(enabled)
        return fake_query()

    _orig_q, _orig_s = WH.query, WH.set_enabled
    WH.query, WH.set_enabled = fake_query, fake_set
    win._win_hdr_state = fake_query()
    for sh in mgr.connected_sessions():
        sh.controller.snapshot.signal_is_hdr = False
    main_mock.is_hdr = False
    try:
        # 手动开启（显示页 / 浮窗共用同一入口）
        target.clear(); hdr_env["writes"].clear()
        win.request_windows_hdr(True, source="标题显示页")
        pump(app, 1.7)
        check(hdr_env["enabled"] and hdr_env["writes"] == [True]
              and main_mock.is_hdr and ctrl.snapshot.signal_is_hdr is True,
              "手动开启 Windows HDR：写入并等待显示器信号回读为 HDR")
        check(win.disp_win_hdr.check.isChecked()
              and win.disp_win_hdr_status.text_label.text() == "已开启"
              and win.quick_panel.hdr_btn.text() == "HDR 开"
              and win.quick_panel.hdr_btn.isChecked(),
              "显示页与浮窗 HDR 开关状态同步回读结果")
        pump(app, 0.1)
        check("回读一致" in win.log_view.toPlainText(),
              "手动切换成功写入回读一致日志")
        # 浮窗关闭
        win.quick_panel.hdr_btn.click()
        pump(app, 1.7)
        check(not hdr_env["enabled"] and main_mock.is_hdr is False
              and win.disp_win_hdr_status.text_label.text() == "已关闭"
              and win.quick_panel.hdr_btn.text() == "HDR 关",
              "浮窗点击关闭 Windows HDR 并回读同步显示页")
        # AI 推荐：SDR 下电影 → 自动开启 HDR 并写入 HDR 电影
        win.switch_page("picture")
        win.ai_scene_input.setText("晚上关灯看电影")
        win._generate_ai_recommendation()
        pump(app, 0.1)
        rec_ui = win._ai_reco
        check(rec_ui is not None and rec_ui.values.get("picture_mode") == 17
              and rec_ui.needs_hdr_switch,
              "界面 AI 推荐：自动切域可用时点击 HDR 场景不再被拦截")
        check("使用建议" in win.ai_result_advice.text()
              and "1152 分区" in win.ai_result_advice.text(),
              "AI 结果区展示使用建议（含本机 1152 分区提示）")
        target.clear(); hdr_env["writes"].clear()
        win._apply_ai_recommendation()
        pump(app, 2.0)
        modes = [p.get("value") for c, p in target.commands
                 if c == "jni.set" and p.get("key") == "g_video__picture_mode"]
        check(hdr_env["writes"] == [True] and main_mock.is_hdr
              and C.PICTURE_MODE_TO_MTK[17] in modes,
              "AI 套用 HDR 电影：先切 Windows HDR + 回读信号域，再生效画面模式 17")
        check(any("信号域联动完成" in m for m in CaptureLog.msgs),
              "AI 联动切换写入回读完成日志")
        # AI 推荐：HDR 下竞技 → 自动关闭 HDR 并写 SDR 游戏
        win.ai_scene_input.setText("CS2 竞技")
        win._generate_ai_recommendation()
        pump(app, 0.1)
        target.clear(); hdr_env["writes"].clear()
        win._apply_ai_recommendation()
        pump(app, 2.0)
        modes2 = [p.get("value") for c, p in target.commands
                  if c == "jni.set" and p.get("key") == "g_video__picture_mode"]
        check(hdr_env["writes"] == [False] and main_mock.is_hdr is False
              and C.PICTURE_MODE_TO_MTK[4] in modes2,
              "AI 套用竞技场景：先关闭 Windows HDR 回读 SDR，再写 SDR 游戏模式")
        # 定时任务弹窗：自动切域可用时允许选择与当前信号域不同的预设
        prof_hdr_now = AUTO.Profile(name="HDR 电影", values={"picture_mode": 17})
        prof_sdr_now = AUTO.Profile(name="SDR 办公", values={"picture_mode": 2})
        dlg_auto = _TaskDialog([prof_hdr_now, prof_sdr_now], None, win,
                               existing_rules=[], signal_is_hdr=False,
                               auto_domain_switch=True)
        check(dlg_auto.validate() is True,
              "自动切域可用时定时任务允许选择 HDR 预设（不再拦截）")
        dlg_auto.deleteLater()
        # 定时任务应用 + 轮询还原：当前 SDR，规则要求 HDR 电影
        AUTO.save_profiles([prof_hdr_now, prof_sdr_now])
        target.clear(); hdr_env["writes"].clear()
        win.automation.apply_profile(prof_hdr_now)
        pump(app, 1.2)
        check(hdr_env["writes"] == [True] and main_mock.is_hdr,
              "定时任务应用 HDR 预设：自动切换 Windows HDR 并回读")
        # 模拟用户手动关掉 Windows HDR，轮询应自动切回并还原预设
        hdr_env["enabled"] = False
        main_mock.is_hdr = False
        ctrl.snapshot.signal_is_hdr = False
        target.clear(); hdr_env["writes"].clear()
        now_dt = time.localtime()
        now_m = now_dt.tm_hour * 60 + now_dt.tm_min
        def _fmt2(m):
            m %= 1440
            return f"{m // 60:02d}:{m % 60:02d}"
        AUTO.save_rules([AUTO.ScheduleRule(
            id="hdrpoll", profile_name="HDR 电影",
            start=_fmt2(now_m - 30), end=_fmt2(now_m + 30), enabled=True)])
        mark = len(CaptureLog.msgs)
        win.automation.enforce_active_rule()
        pump(app, 1.0)
        back_modes = [p.get("value") for c, p in target.commands
                      if c == "jni.set" and p.get("key") == "g_video__picture_mode"]
        check(hdr_env["writes"] == [] and main_mock.is_hdr is False and not back_modes,
              "时段内手动关闭 Windows HDR 属于临时调整，不自动回弹")
        check(any("临时手动调整" in m for m in CaptureLog.msgs[mark:]),
              "手动关闭 HDR 被记录为临时手动调整")
        win.automation.restore_active_if_any("测试恢复")
        pump(app, 2.2)
        back_modes = [p.get("value") for c, p in target.commands
                      if c == "jni.set" and p.get("key") == "g_video__picture_mode"]
        check(hdr_env["writes"] == [True] and main_mock.is_hdr
              and C.PICTURE_MODE_TO_MTK[17] in back_modes,
              "恢复自动化预设：自动切回 HDR 并还原画面模式 17")
    finally:
        WH.query, WH.set_enabled = _orig_q, _orig_s
        AUTO.save_rules([])
        AUTO.save_profiles([])
        win._win_hdr_state = WH.WindowsHdrState(supported=False, error="测试环境未启用")
        win.automation.reconcile_rules()
        win._refresh_profile_list()

    print("\n=== 14. 回读校验 / 数值域映射 / 场景预设详情 / 标准设置 / 临时手动层 / 导入导出 ===")
    from core import config_io as CFG_IO
    from ui.window import SavePresetDialog as _SavePresetDialog

    # 14.1 数值域修复：色温、伽马偏移、色调映射、零值回读
    main_mock.is_hdr = False
    ctrl.snapshot.signal_is_hdr = False
    target.clear()
    ctrl.set_color_temp(2)
    clr_jni = [p.get("value") for c, p in target.commands
               if c == "jni.set" and p.get("key") == "g_video__clr_temp"]
    clr_set = [str(p.get("value")) for c, p in target.commands
               if c == "setting.set" and p.get("key") == "picture_color_temperature"]
    check(clr_jni == [C.COLOR_TEMP_TO_MTK[2]] and clr_set == [str(C.COLOR_TEMP_TO_MTK[2])],
          "色温固定写入 MTK 值域（暖色→3），Settings 与 JNI 一致")
    ctrl.refresh("overview", wait=True)
    check(ctrl.snapshot.color_temp == 2, "色温回读正确（暖色，不再被 Settings 旧域值带偏）")

    target.clear()
    ctrl.set_gamma_offset(1)
    go_jni = [p.get("value") for c, p in target.commands
              if c == "jni.set" and p.get("key") == "g_disp__disp_gamma"]
    go_set = [str(p.get("value")) for c, p in target.commands
              if c == "setting.set" and p.get("key") == "picture_gamma"]
    check(go_jni == [C.GAMMA_OFFSET_TO_MTK[1]] and go_set == [str(C.GAMMA_OFFSET_TO_MTK[1])],
          "伽马偏移写入固件值域（+1→7）并镜像到 Settings")
    ctrl.refresh("overview", wait=True)
    check(ctrl.snapshot.gamma_offset == 1, "伽马偏移回读正确（+1）")

    ctrl.set_hdr_tone_mapping(0)
    ctrl.refresh("overview", wait=True)
    check(ctrl.snapshot.hdr_tone_mapping == 0,
          "HDR 色调映射回读以 Settings 为准（HGiG 0 不被旧 JNI 值覆盖）")

    target.clear()
    ctrl.set_picture_jni_field("local_dimming", 0,
                               ["picture_local_dimming", "tv_picture_video_local_dimming"])
    ctrl.set_picture_setting_field("color_space", 0,
                                   ["tv_picture_advanced_video_color_space",
                                    "tv_picture_video_color_space"])
    # 真机上色域设置会同步到硬件 JNI；模拟器默认返回 "2"，这里同步为 0
    main_mock.jni["g_video__vid_gamut_mapping_mode"] = 0
    ctrl.refresh("overview", wait=True)
    check(ctrl.snapshot.local_dimming == 0 and ctrl.snapshot.color_space == 0,
          "精密控光 / 色域的 0 档可正确回读（不再被当成空值跳过）")

    # 14.2 统一写入通道 + 回读逐项核对 + 未对齐自动重试一次
    ctrl.set_color_temp(0)
    ctrl.refresh("overview", wait=True)
    main_mock.ignore_jni.add("g_video__clr_temp")
    target.clear()
    CaptureLog.msgs.clear()
    _prev_ctrl_log = ctrl.on_log
    ctrl.on_log = CaptureLog()
    try:
        mism = ctrl.apply_config({"color_temp": 2, "backlight": 66}, name="回读测试")
    finally:
        ctrl.on_log = _prev_ctrl_log
    main_mock.ignore_jni.discard("g_video__clr_temp")
    check([k for k, _, _ in mism] == ["color_temp"],
          "回读核对发现未对齐字段（色温），已对齐的背光不计入")
    retry_clr = [p for c, p in target.commands
                 if c == "jni.set" and p.get("key") == "g_video__clr_temp"]
    check(len(retry_clr) == 2, "回读未对齐自动补写重试一次（色温写入 2 次）")
    pump(app, 0.2)
    check(any("回读测试" in m and "回读校验未对齐" in m and "色温" in m
              and "实际" in m for m in CaptureLog.msgs),
          f"回读未对齐写入日志（含字段、期望值与实际值）{CaptureLog.msgs[-2:]}")
    target.clear()
    CaptureLog.msgs.clear()
    _prev_ctrl_log = ctrl.on_log
    ctrl.on_log = CaptureLog()
    try:
        mism2 = ctrl.apply_config({"color_temp": 2, "backlight": 66}, name="对齐测试")
    finally:
        ctrl.on_log = _prev_ctrl_log
    check(not mism2, "修正后再次套用回读全部对齐")
    pump(app, 0.2)
    check(any("对齐测试" in m and "全部对齐" in m for m in CaptureLog.msgs),
          f"回读全部对齐写入日志 {CaptureLog.msgs[-2:]}")

    # 14.3 AI 存为场景预设：两个复选框默认不勾，勾选才抓取当前声音/氛围灯
    spd = _SavePresetDialog("夜晚观影", win)
    check(not spd.include_audio and not spd.include_light,
          "存为场景预设弹窗两个复选框默认不勾选")
    spd.deleteLater()
    snap_demo = Snapshot(volume=42, muted=False, sound_mode=1, audio_output_device=0,
                         light_mode=2, light_illumination=7, light_color_value=3)
    rec_demo = _recommend("白天办公", is_hdr=False, auto_hdr=True)
    p0 = win._compose_ai_profile("纯画面", rec_demo, snap_demo, False, False)
    check(not p0.apply_audio and not p0.apply_light
          and not any(k in p0.values for k in ("volume", "sound_mode", "light_mode"))
          and p0.values.get("picture_mode") == 2,
          "不勾选：预设只保存画面参数，不含声音/氛围灯字段与应用开关")
    p1 = win._compose_ai_profile("带声音灯光", rec_demo, snap_demo, True, True)
    check(p1.apply_audio and p1.apply_light and p1.values.get("volume") == 42
          and p1.values.get("sound_mode") == 1 and p1.values.get("light_mode") == 2
          and p1.values.get("light_color_value") == 3,
          "勾选后抓取当前显示器声音与氛围灯配置一并保存")
    AUTO.save_profiles([p1])
    win._selected_profile_name = "带声音灯光"
    win._refresh_profile_list()
    target.clear()
    win.automation.apply_profile(p1)
    pump(app, 0.8)
    vol_set = [p.get("value") for c, p in target.commands if c == "volume.set"]
    light_set = [p for c, p in target.commands if c == "light.set"]
    check(vol_set == [42] and bool(light_set) and light_set[-1].get("mode") == "solid",
          "勾选声音/氛围灯的预设套用时同时写入音量与氛围灯")

    # 14.4 页面调整：场景预设页 / 标准设置 / 自动化页
    check("场景预设" in win.nav_buttons["picture"].text(), "「显示」菜单已更名为「场景预设」")
    ov_host = win._pages["overview"].widget()
    pic_host = win._pages["picture"].widget()
    aut_host = win._pages["automation"].widget()
    check(ov_host.isAncestorOf(win.auto_hdr_link) and ov_host.isAncestorOf(win.disp_usbc_type)
          and ov_host.isAncestorOf(win.disp_light_sensor),
          "亮度跟随、USB-C 与自动调整亮度已迁到概览「标准设置」")
    check(pic_host.isAncestorOf(win.profile_name) and pic_host.isAncestorOf(win.profile_detail_host),
          "场景预设列表与预设详情位于「场景预设」页")
    check(aut_host.isAncestorOf(win.btn_add_task) and aut_host.isAncestorOf(win.auto_timeline),
          "自动化页保留时间线与定时任务")
    check(aut_host.isAncestorOf(win.btn_manage_profiles), "自动化页保留「管理场景预设」入口")
    game_host = win._pages["game"].widget()
    check(game_host.isAncestorOf(win.game_crosshair) and game_host.isAncestorOf(win.game_320),
          "游戏页保留独立手动场景控件")

    # 14.5 预设详情：选中即展示画面/声音/氛围灯，标注不应用，展示与当前差异
    pA = AUTO.Profile(name="电影A", values={"picture_mode": 3, "backlight": 35, "color_temp": 2},
                      apply_audio=False, apply_light=False)
    pB = AUTO.Profile(name="办公B", values={"picture_mode": 2, "backlight": 60, "volume": 30,
                                           "sound_mode": 0, "light_mode": 4},
                      apply_audio=True, apply_light=True)
    AUTO.save_profiles([pA, pB])
    AUTO.save_rules([], None)
    win._selected_profile_name = "电影A"
    win._refresh_profile_list()
    pump(app, 0.1)
    joined = " ".join(lb.text() for lb in win.profile_detail_host.findChildren(QLabel))
    check("电影A" in joined and "画面模式" in joined and "背光" in joined
          and "不应用 · 套用时保持当前音量与音效" in joined
          and "不应用 · 套用时保持当前氛围灯" in joined,
          "选中预设即展示详情，未包含的声音/氛围灯标注不应用")
    check(any(b.text() == "修改" for b in _walk_buttons(win.profile_detail_layout)),
          "详情区提供应用 / 修改 / 删除按钮")
    win._select_profile("办公B")
    pump(app, 0.1)
    joined_b = " ".join(lb.text() for lb in win.profile_detail_host.findChildren(QLabel))
    check(win._selected_profile_name == "办公B" and "音量" in joined_b and "30%" in joined_b
          and "氛围灯模式" in joined_b,
          "切换选中预设后详情展示声音与氛围灯配置")
    ctrl.snapshot.signal_is_hdr = False
    for k, v in (("picture_mode", 2), ("backlight", 60), ("volume", 30),
                 ("sound_mode", 0), ("light_mode", 4)):
        setattr(ctrl.snapshot, k, v)
    win._update_profile_match()
    check(win.preset_match_pill.text_label.text() == "与当前一致",
          "预设详情显示「与当前一致」")
    ctrl.snapshot.backlight = 80
    win._update_profile_match()
    check("1 项不同" in win.preset_match_pill.text_label.text()
          and "背光" in win.preset_match_note.text(),
          "预设详情显示与当前不同的项数与具体字段")

    # 亮度跟随开启时精密控光由标准设置接管
    s_obj = load_settings()
    s_obj["hdr_dimming_link"] = True
    save_settings(s_obj)
    try:
        check("local_dimming" not in AUTO.conflict_fields(
            AUTO.Profile(name="x", values={"local_dimming": 3}), ctrl.snapshot),
            "亮度跟随开启时预设里的精密控光不参与冲突判断")
        ctrl.snapshot.local_dimming = 1
        target.clear()
        ctrl.apply_config({"local_dimming": 3, "backlight": 60}, name="接管测试")
        dim_jni = [p for c, p in target.commands
                   if c == "jni.set" and p.get("key") == "g_video__vid_local_dimming"]
        check(not dim_jni, "亮度跟随开启时套用预设跳过精密控光写入")
    finally:
        s_obj = load_settings()
        s_obj["hdr_dimming_link"] = False
        save_settings(s_obj)

    # 14.6 临时手动层：不自动回弹、一键恢复、退出/重启/重连恢复、时段外保持
    _now = time.localtime()
    _now_m = _now.tm_hour * 60 + _now.tm_min
    _fmt3 = lambda m: f"{(m % 1440) // 60:02d}:{(m % 1440) % 60:02d}"
    p_auto = AUTO.Profile(name="自动化办公",
                          values={"picture_mode": 2, "backlight": 55, "contrast": 48},
                          apply_audio=False, apply_light=False)
    AUTO.save_profiles([p_auto])
    AUTO.save_rules([AUTO.ScheduleRule(id="auto1", profile_name="自动化办公",
                                       start=_fmt3(_now_m - 60), end=_fmt3(_now_m + 60),
                                       enabled=True)])
    ctrl.snapshot.signal_is_hdr = False
    win._selected_profile_name = "自动化办公"
    win._refresh_profile_list()
    win.automation.restore_active_if_any("测试初始套用")
    pump(app, 0.6)
    ctrl.set_backlight(80)
    ctrl.snapshot.backlight = 80
    target.clear()
    CaptureLog.msgs.clear()
    win.automation.enforce_active_rule()
    check(not any(c == "backlight.set" for c, _ in target.commands),
          "时段内手动改背光后轮询不再自动回弹")
    check(any("临时手动调整" in m for m in CaptureLog.msgs),
          "偏差记录为临时手动调整（含期望/实际值）")
    win.switch_page("overview")
    pump(app, 0.1)
    win._refresh_override_bar()
    check(win.ov_override_bar.isVisible() and "临时手动调整" in win.ov_override_label.text()
          and "背光" in win.ov_override_label.text(),
          "概览顶部显示临时手动调整提示条与差异项")
    win._restore_active_profile()
    deadline = time.monotonic() + 10.0
    while time.monotonic() < deadline:
        pump(app, 0.15)
        if any(c == "backlight.set" for c, _ in target.commands):
            break
    backs = [p.get("value") for c, p in target.commands if c == "backlight.set"]
    check(bool(backs) and backs[-1] == 55, "点击「恢复自动化预设」按任务还原背光 (55)")
    win._refresh_override_bar()
    check(not win.ov_override_bar.isVisible(), "恢复后提示条自动隐藏")

    ctrl.set_backlight(80)
    ctrl.snapshot.backlight = 80
    target.clear()
    ok_exit = win._restore_active_on_exit()
    pump(app, 0.6)
    backs = [p.get("value") for c, p in target.commands if c == "backlight.set"]
    check(ok_exit and bool(backs) and backs[-1] == 55, "退出程序前按生效任务还原一次")

    ctrl.set_backlight(80)
    ctrl.snapshot.backlight = 80
    eng_new = AUTO.AutomationEngine(mgr, lambda lv, m: None)
    target.clear()
    eng_new._tick()
    pump(app, 0.6)
    backs = [p.get("value") for c, p in target.commands if c == "backlight.set"]
    check(eng_new._bootstrapped and bool(backs) and backs[-1] == 55,
          "重启后新调度引擎强制重新套用当前生效任务（清除临时调整）")

    ctrl.set_backlight(80)
    ctrl.snapshot.backlight = 80
    target.clear()
    eng_new.notify_connected()
    pump(app, 0.6)
    backs = [p.get("value") for c, p in target.commands if c == "backlight.set"]
    check(bool(backs) and backs[-1] == 55, "显示器重连后补套一次当前生效的自动化预设")

    AUTO.save_rules([], None)
    eng_new.reconcile_rules()
    ctrl.set_backlight(77)
    ctrl.snapshot.backlight = 77
    target.clear()
    win.automation.enforce_active_rule()
    eng_new.enforce_active_rule()
    check(not any(c == "backlight.set" for c, _ in target.commands),
          "自动化时段外手动调整一直生效")
    win._refresh_override_bar()
    check(not win.ov_override_bar.isVisible(), "无生效任务时隐藏临时调整提示条")

    # 14.7 配置导入导出（不含配对凭据）
    AUTO.save_profiles([AUTO.Profile(name="导出预设",
                                     values={"picture_mode": 2, "backlight": 42},
                                     apply_audio=True, apply_light=False)])
    AUTO.save_rules([AUTO.ScheduleRule(id="exp1", profile_name="导出预设",
                                       start="09:00", end="12:00", enabled=True)])
    s_obj = load_settings()
    s_obj["theme"] = "dark"
    s_obj["auto_switch_windows_hdr"] = False
    save_settings(s_obj)
    cfg_path = TMP_HOME / "backup-config.json"
    data = CFG_IO.export_to_file(cfg_path)
    dumped = json.dumps(data, ensure_ascii=False)
    check(cfg_path.exists() and data.get("kind") == "gpro-copilot-config"
          and len(data.get("profiles", [])) == 1 and len(data.get("rules", [])) == 1
          and data.get("settings", {}).get("auto_switch_windows_hdr") is False
          and "device_id" not in dumped and "token" not in dumped,
          "导出配置包含场景预设、定时任务与偏好设置，不含配对凭据")
    AUTO.save_profiles([])
    AUTO.save_rules([], None)
    s_obj = load_settings()
    s_obj["auto_switch_windows_hdr"] = True
    save_settings(s_obj)
    raw_cfg = CFG_IO.read_config(cfg_path)
    summary = CFG_IO.apply_import(raw_cfg)
    imp_profiles = AUTO.load_profiles()
    imp_rules = AUTO.load_rules()
    check(summary["profiles"] == 1 and summary["rules"] == 1
          and imp_profiles[0].name == "导出预设"
          and imp_profiles[0].values.get("backlight") == 42
          and imp_rules[0].start == "09:00" and imp_rules[0].end == "12:00"
          and load_settings().get("auto_switch_windows_hdr") is False
          and AUTO.load_schedule_session() is None,
          "导入配置恢复场景预设、定时任务与偏好设置并重置调度会话")
    bad_path = TMP_HOME / "bad-config.json"
    bad_path.write_text('{"kind": "other"}', encoding="utf-8")
    try:
        CFG_IO.read_config(bad_path)
        bad_rejected = False
    except ValueError as exc:
        bad_rejected = "配置" in str(exc)
    check(bad_rejected, "导入非法配置文件给出明确中文错误")
    check(hasattr(win, "btn_export_config") and hasattr(win, "btn_import_config"),
          "设置页提供导出配置 / 导入配置入口")
    # 15. 界面优化：侧栏底部 / 显示器重命名 / 开关与下拉 / 主题背景
    print("\n=== 15. 界面组件与布局优化 ===")
    from PyQt6.QtCore import QPoint, QRect
    from PyQt6.QtWidgets import QCheckBox, QLabel, QMessageBox
    from ui.icons import make_icon
    from ui.widgets import ControlPicker, ElidedLabel, StyledComboBox, ToggleSwitch
    from ui.window import RenameDialog as _RenameDialog

    win.switch_page("settings")
    pump(app, 0.15)
    check(all(not b.icon().isNull() for b in win.nav_buttons.values()),
          "侧栏导航项使用统一自绘图标")
    check(not any(l.objectName() == "SectionLabel" and l.text() in ("自动化", "设置")
                  for l in win.sidebar.findChildren(QLabel)),
          "侧栏分组改用小号分组标题（不使用旧 SectionLabel）")
    check(set(win.side_sections) == {"画面", "自动化", "设置"}
          and all(s.objectName() == "SideSection" for s in win.side_sections.values()),
          "侧栏按画面 / 自动化 / 设置分组显示参考样图式小标题")
    check(isinstance(win.side_sync_label, ElidedLabel),
          "侧栏底部说明文字超宽时自动省略")

    side = win.sidebar
    in_bounds = True
    for w in (win.btn_quick_panel, win.btn_refresh_side, win.side_status_pill,
              win.side_sync_label):
        geo = QRect(w.mapTo(side, QPoint(0, 0)), w.size())
        if geo.left() < 0 or geo.right() > side.width():
            in_bounds = False
    check(in_bounds, "侧栏底部状态卡、浮窗与刷新按钮完整位于侧栏宽度内")
    check(win.btn_quick_panel.text() == "" and win.btn_refresh_side.text() == ""
          and not win.btn_quick_panel.icon().isNull(),
          "侧栏底部操作按钮改为图标按钮")
    status_fm = win.side_status_label.fontMetrics()
    check(status_fm.horizontalAdvance(win.side_status_label.text())
          <= win.side_status_label.width() + 1,
          f"底部连接状态文字完整显示（{win.side_status_label.text()}）")
    check(not win.device_more.isHidden() and win.device_list.count() == 2,
          "多台显示器时设置页显示已配对列表")

    # 15.2 设置页显示器重命名
    prim = win._primary_device_session()
    old_alias = prim.cred.alias if prim else ""
    check(prim is not None and win.set_alias.isEnabled()
          and win.set_alias.text() == (prim.cred.alias or prim.label),
          "设置页显示器名称输入框已回填当前名称")
    win.set_alias.setText("书房大屏")
    win._apply_alias_rename()
    pump(app, 0.15)
    check(prim.cred.alias == "书房大屏", "设置页重命名保存到当前显示器")
    check("书房大屏" in win.side_sync_label.full_text(),
          "重命名后侧栏底部同步显示新名称")
    check(any(d.alias == "书房大屏" for d in load_devices()),
          "重命名持久化到凭据文件")
    check("已重命名显示器" in win.log_view.toPlainText(),
          "重命名写入运行日志")
    win.set_alias.setText("书房超长名称测试显示器大屏")
    win._apply_alias_rename()
    pump(app, 0.15)
    check("…" in win.side_sync_label.text()
          and win.side_sync_label.toolTip().startswith("台式机模式")
          or "…" in win.side_sync_label.text(),
          "超长显示器名称在侧栏自动省略而不撑破布局")

    orig_warn = QMessageBox.warning
    QMessageBox.warning = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Ok)
    try:
        rdlg = _RenameDialog("书房大屏", win)
        rdlg.ed_name.setText("   ")
        empty_rejected = rdlg.validate() is False
        rdlg.ed_name.setText("客厅大屏")
        ok_valid = rdlg.validate() is True and rdlg.name == "客厅大屏"
        rdlg.deleteLater()
        check(empty_rejected and ok_valid, "重命名弹窗校验空名称并返回新名称")
        win.set_alias.setText("   ")
        win._apply_alias_rename()
        check(prim.cred.alias == "书房超长名称测试显示器大屏",
              "设置页空名称不会覆盖现有显示器名称")
    finally:
        QMessageBox.warning = orig_warn
    win.manager.set_alias(prim.key, old_alias)
    win._refresh_device_rows()
    win._update_status_pill()
    pump(app, 0.1)

    # 15.3 自绘开关与下拉框
    sw = win.profile_include_audio
    check(isinstance(sw, ToggleSwitch) and isinstance(sw, QCheckBox),
          "开关为自绘滑钮并保留 QCheckBox 接口")
    sw.setChecked(False)
    check(sw.isChecked() is False and sw._offset == 0.0,
          "开关同步关闭时滑块立即到位")
    sw.setChecked(True)
    check(sw.isChecked() is True and sw._offset == 1.0,
          "开关同步开启时滑块立即到位")
    cp = win.set_close_behavior
    check(isinstance(cp.combo, StyledComboBox), "下拉框使用自绘箭头样式")
    text_w = cp.combo.fontMetrics().horizontalAdvance("最小化到托盘")
    check(cp.combo.width() >= text_w + 40,
          f"下拉框宽度按最长选项自适应（宽 {cp.combo.width()}，文字 {text_w}）")
    narrow = []
    for picker in win.findChildren(ControlPicker):
        cb = picker.combo
        fm = cb.fontMetrics()
        longest = max((fm.horizontalAdvance(cb.itemText(i))
                       for i in range(cb.count())), default=0)
        if cb.width() < longest + 34:
            narrow.append((picker.title_label.text(), cb.width(), longest))
    check(not narrow, f"所有下拉框均不截断最长选项 {narrow[:3]}")

    # 15.4 深浅主题切换：图标重绘 + 页面透明透出自绘渐变
    s_now = load_settings()
    orig_theme = s_now.get("theme", "system")
    s_now["theme"] = "dark"
    save_settings(s_now)
    win.apply_theme()
    pump(app, 0.15)
    check(win._dark is True and all(not b.icon().isNull() for b in win.nav_buttons.values()),
          "切换深色主题后导航图标重新着色")
    check(win._pages["overview"].viewport().autoFillBackground() is False
          and win._pages["overview"].widget().autoFillBackground() is False,
          "页面视口与宿主透明（深浅主题均透出自绘渐变背景）")
    shot = win.grab().toImage()
    px = shot.pixelColor(win.sidebar.width() + 26, 18)
    check(px.lightness() < 130,
          f"深色主题内容区背景为深色渐变而非系统浅灰 (lightness={px.lightness()})")
    s_now["theme"] = "system"
    save_settings(s_now)
    win.apply_theme()
    pump(app, 0.1)
    check(win._dark is win._is_dark(), "主题恢复为跟随系统")

    print("\n=== 16. 悬浮球悬停展开、对比度与画面模式快捷选择 ===")
    from PyQt6.QtCore import Qt, QPoint
    qp = win.quick_panel
    ctrl = win.manager.primary_session().controller
    target_agent = a if ctrl.client.device_id == a.device_id else b

    check(qp.ball.isVisible() and not qp.isVisible(),
          "启动后显示悬浮球且快捷面板默认收起")
    check(bool(qp.ball.windowFlags() & Qt.WindowType.WindowStaysOnTopHint)
          and qp.ball.toolTip() != "", "悬浮球置顶且带操作提示")
    qp._on_ball_hovered()
    pump(app, 0.45)
    avail = app.primaryScreen().availableGeometry()
    check(qp.isVisible(), "鼠标悬停悬浮球后展开快捷面板")
    check(avail.contains(qp.geometry()), "展开的面板完整位于屏幕可用区域内")
    check(abs(qp.geometry().center().y() - qp.ball.geometry().center().y()) < 40,
          "面板纵向对齐悬浮球展开")

    # 16.1 面板布局与参考样图：HDR 置顶、对比度快捷控制、画面模式按钮完整样式
    hdr_y = qp.hdr_card.mapTo(qp, QPoint(0, 0)).y()
    mode_y = qp.mode_card.mapTo(qp, QPoint(0, 0)).y()
    check(hdr_y < mode_y, "Windows HDR 开关位于快捷面板最上方（画面模式之上）")
    check(hasattr(qp, "contrast") and qp.contrast.objectName() != "",
          "快捷面板提供对比度控制")
    target_agent.clear()
    ctrl.snapshot.signal_is_hdr = False
    ctrl.snapshot.picture_mode = 2
    ctrl.snapshot.contrast = 50
    qp._sync_controls()
    check(qp.contrast.value_label.text() == "50%" and qp.contrast.slider.value() == 50,
          "对比度滑块同步当前回读值")
    qp.contrast.slider.setValue(64)   # 触发 valueChanged → _on_contrast
    deadline = time.time() + 2.0
    while time.time() < deadline and not any(
            c == "setting.set" and p.get("key") == "picture_contrast"
            for c, p in target_agent.commands):
        pump(app, 0.05)
    contrast_cmds = [p for c, p in target_agent.commands
                     if c == "setting.set" and p.get("key") == "picture_contrast"]
    check(any(str(p.get("value")) == "64" for p in contrast_cmds),
          f"拖动对比度滑块下发 picture_contrast=64 (got={contrast_cmds[:2]})")
    qp.contrast.set_value(50)
    qp._sync_controls()
    check(all(b.objectName() == "PanelSegment" for b in
              list(qp.mode_sdr.buttons.values()) + list(qp.mode_hdr.buttons.values())),
          "画面模式按钮使用完整的 PanelSegment 样式（选中/悬停/禁用态齐备）")
    app_qss = app.styleSheet()
    check(all(sel in app_qss for sel in (
        "QPushButton#PanelSegment:hover", "QPushButton#PanelSegment:pressed",
        "QPushButton#PanelSegment:checked", "QPushButton#PanelSegment:disabled")),
        "全局样式表包含画面模式按钮的悬停/按压/选中/禁用完整状态")
    qp.mode_sdr.set_value(3)
    pump(app, 0.05)
    checked_img = qp.mode_sdr.buttons[3].grab().toImage()
    cpx = checked_img.pixelColor(checked_img.width() // 2, max(3, checked_img.height() // 8))
    check(cpx.blue() > cpx.red() + 40,
          f"画面模式选中按钮实际渲染为强调色底（rgb={cpx.red()},{cpx.green()},{cpx.blue()}）")
    ctrl.snapshot.picture_mode = 2
    qp._sync_controls()
    pump(app, 0.2)

    # 画面模式快捷选择：SDR 域
    target_agent.clear()
    ctrl.snapshot.signal_is_hdr = False
    ctrl.snapshot.picture_mode = 2
    qp._sync_controls()
    check(qp.mode_stack.currentIndex() == 0 and qp.mode_sdr.value() == 2
          and qp.mode_hint.text() == "标准",
          "SDR 信号下悬浮球面板显示三档画面模式并选中当前模式")
    check(qp.ball._connected is True, "连接后悬浮球状态点为已连接")
    target_agent.clear()
    qp.mode_sdr.buttons[3].click()
    deadline = time.time() + 2.0
    while time.time() < deadline and not any(
            c == "jni.set" and p.get("key") == "g_video__picture_mode"
            for c, p in target_agent.commands):
        pump(app, 0.05)
    vals = [p.get("value") for c, p in target_agent.commands
            if c == "jni.set" and p.get("key") == "g_video__picture_mode"]
    check(vals == [C.PICTURE_MODE_TO_MTK[3]],
          f"悬浮球面板点击「电影」下发固件画面模式 (got={vals})")

    # 画面模式快捷选择：HDR 域
    ctrl.snapshot.signal_is_hdr = True
    ctrl.snapshot.picture_mode = 22
    qp._sync_controls()
    check(qp.mode_stack.currentIndex() == 1 and qp.mode_hdr.value() == 22,
          "HDR 信号下悬浮球面板切换到 HDR 三档")
    target_agent.clear()
    qp.mode_hdr.buttons[15].click()
    deadline = time.time() + 2.0
    while time.time() < deadline and not any(
            c == "jni.set" and p.get("key") == "g_video__picture_mode"
            for c, p in target_agent.commands):
        pump(app, 0.05)
    vals = [p.get("value") for c, p in target_agent.commands
            if c == "jni.set" and p.get("key") == "g_video__picture_mode"]
    check(vals == [C.PICTURE_MODE_TO_MTK[15]],
          f"悬浮球面板点击「HDR 游戏」下发固件画面模式 (got={vals})")
    ctrl.snapshot.signal_is_hdr = False
    ctrl.snapshot.picture_mode = 2
    qp._sync_controls()
    pump(app, 0.3)

    # 鼠标移开自动收起
    qp._cursor_inside = lambda: False
    qp._outside_since = time.monotonic() - 1.0
    qp._tick()
    check(not qp.isVisible() and qp.ball.isVisible(),
          f"鼠标移出后面板自动收起并保留悬浮球 (vis={qp.isVisible()} ball={qp.ball.isVisible()} sticky={qp._sticky} menu={qp._menu_open} drag={qp.ball.is_dragging()} btns={QApplication.mouseButtons()} popup={QApplication.activePopupWidget()})")
    del qp._cursor_inside

    # 固定打开
    qp._set_sticky(True)
    pump(app, 0.25)
    check(qp.isVisible() and qp._sticky, "选择固定打开后重新展开面板")
    qp._cursor_inside = lambda: False
    qp._outside_since = time.monotonic() - 1.0
    qp._tick()
    check(qp.isVisible(), "固定打开时鼠标移开不自动收起")
    qp._set_sticky(False)
    qp._outside_since = time.monotonic() - 1.0
    qp._tick()
    check(not qp.isVisible(), "取消固定打开后鼠标在外自动收起")
    del qp._cursor_inside

    # 托盘 / 侧栏入口
    qp.toggle()
    pump(app, 0.25)
    check(not qp.ball.isVisible() and not qp.isVisible(),
          "点击入口再次触发时隐藏悬浮球与面板")
    qp.toggle()
    pump(app, 0.25)
    check(qp.ball.isVisible() and qp.isVisible(),
          "点击入口显示悬浮球并展开快捷面板")

    # 拖动约束在屏幕可用区域内
    off = qp.ball.clamp_to_screen(QPoint(-400, -400))
    check(off.x() >= avail.left() and off.y() >= avail.top(),
          "悬浮球拖动位置被约束在屏幕可用区域内")
    qp.hide_all()

    print("\n=== 17. 准星下拉框 + 信号源/胶囊按钮统一样式 ===")
    from PyQt6.QtWidgets import QPushButton
    from ui.icons import source_icon_name
    from ui.widgets import ControlPicker as _CP
    # 17.1 准星样式改为下拉框
    check(isinstance(win.game_crosshair, _CP)
          and win.game_crosshair.combo.count() == len(C.CROSSHAIR_OPTIONS),
          "准星样式改为下拉框并包含全部准星选项")
    check(not hasattr(win.game_crosshair, "buttons")
          and win.game_crosshair.combo.currentText() in [t for t, _ in C.CROSSHAIR_OPTIONS],
          "准星样式不再使用网格按钮")
    # 17.2 信号源按钮：等宽胶囊 + 每种端口独立图标
    win.switch_page("overview")
    win.show()
    pump(app, 0.25)
    src_btns = [win.ov_source.buttons[v] for _, v in C.INPUT_SOURCES]
    widths = {b.width() for b in src_btns}
    heights = {b.height() for b in src_btns}
    check(max(widths) - min(widths) <= 1 and len(heights) == 1
          and next(iter(heights)) >= 34,
          f"主窗口信号源按钮等宽等高 (widths={sorted(widths)}, heights={sorted(heights)})")
    check(all(not b.icon().isNull() for b in src_btns),
          "主窗口信号源按钮全部带端口图标")
    icon_names = [n for b, n, *_ in win._icon_btns if b in src_btns]
    check(icon_names == [source_icon_name(v) for _, v in C.INPUT_SOURCES]
          and len({source_icon_name(v) for _, v in C.INPUT_SOURCES}) == 3,
          f"信号源图标按端口区分 HDMI / DP / USB-C (got={icon_names})")
    check(all(b.property("srcIcon") is not None for b in qp.source_buttons.values()),
          "悬浮窗信号源按钮同样按端口挂载图标")
    p_btns = [qp.source_buttons[v] for _, v in C.INPUT_SOURCES]
    pw = {b.width() for b in p_btns}
    ph = {b.height() for b in p_btns}
    check(max(pw) - min(pw) <= 1 and len(ph) == 1,
          f"悬浮窗信号源按钮等宽等高 (widths={sorted(pw)}, heights={sorted(ph)})")
    check(all(b.objectName() == "PanelSource" and not b.icon().isNull() for b in p_btns),
          "悬浮窗信号源按钮使用统一胶囊样式且图标非空")
    # 选中态：强调色底 + 图标换白色
    win.ov_source.set_value(C.INPUT_USBC)
    pump(app, 0.1)
    sel_img = win.ov_source.buttons[C.INPUT_USBC].grab().toImage()
    spx = sel_img.pixelColor(6, sel_img.height() // 2)
    check(spx.blue() > spx.red() + 40,
          f"信号源选中按钮渲染为强调色实底 (rgb={spx.red()},{spx.green()},{spx.blue()})")
    # 画面模式/游戏子模式等分段按钮共用同一套胶囊规范
    seg_btns = list(win.ov_sdr_modes.buttons.values()) + list(win.game_preset.buttons.values())
    check(all(b.objectName() == "Segment" for b in seg_btns),
          "概览画面模式与游戏子模式按钮共用 Segment 胶囊样式")
    qss_now = app.styleSheet()
    check("border-radius: 12px" in qss_now and "QPushButton#Segment:checked:hover" in qss_now
          and "QPushButton#PanelSource:checked:hover" in qss_now,
          "全局样式表包含胶囊圆角与选中悬停态")
    check(len({b.width() for b in win.game_preset.buttons.values()}) <= 2,
          "游戏子模式按钮列宽对齐")

    print("\n=== 18. 连接保活 / 断线自动重连 / 心跳超时 / ADB 兜底 / 通知去重 ===")
    from core import protocol as _PROTO
    _old_hb = (_PROTO.HEARTBEAT_INTERVAL, _PROTO.HEARTBEAT_TIMEOUT)
    _old_backoff = DisplayManager.RECONNECT_BACKOFF
    _PROTO.HEARTBEAT_INTERVAL, _PROTO.HEARTBEAT_TIMEOUT = 0.25, 0.6
    DisplayManager.RECONNECT_BACKOFF = (0.15, 0.2, 0.25, 0.3, 0.3)
    c = None
    mgr2 = None
    mgr3 = None
    c3 = None
    c4 = None
    try:
        c = MockAgent()
        statuses: list[str] = []
        reconnected: list[str] = []
        revives: list[str] = []
        logs2: list[str] = []
        mgr2 = DisplayManager(
            on_change=lambda k, s: None,
            on_log=lambda lv, m: logs2.append(m),
            on_status=statuses.append,
            on_reconnected=reconnected.append,
            adb_revive=lambda h: (revives.append(h) or True, "ADB 测试拉起 Agent 服务"),
        )
        mgr2.sessions.clear()
        mgr2.primary_id = None
        s2 = mgr2.add_device(c.cred)
        check(mgr2.connect_all() == {c.device_id: True}, "重连测试会话初始连接成功")

        # 18.1 空闲心跳
        time.sleep(0.9)
        check(c.count("ping") >= 2,
              f"连接空闲时按间隔发送心跳 ping（0.9s 内 {c.count('ping')} 次）")

        # 18.2 显示器端断开（FIN）→ 自动重连 + 回调 + 业务恢复
        old_client = s2.client
        c.drop_clients()
        deadline = time.monotonic() + 6.0
        while time.monotonic() < deadline and not (s2.connected and reconnected):
            time.sleep(0.05)
        check(s2.connected and s2.client is not old_client,
              "显示器端主动断开后自动重连成功")
        check(bool(reconnected) and reconnected[-1] == s2.key
              and any("已重新连接" in m for m in statuses),
              "重连成功发出状态提示并触发 on_reconnected 回调")
        check(not revives, "首次 TCP 重连成功时不触发 ADB 兜底")
        c.clear()
        s2.controller.set_backlight(57)
        check(c.last("backlight.set") == {"value": 57}, "重连后控制命令恢复正常")

        # 18.3 快照去重：状态未变化的周期回读不重复通知界面
        ctrl2 = s2.controller
        orig_change = ctrl2.on_change
        notif: list[int] = []
        ctrl2.on_change = lambda snap: notif.append(1)
        time.sleep(0.3)
        ctrl2._last_notify_sig = None   # 模拟首帧通知后再次周期回读
        ctrl2.refresh("overview", wait=True)
        n_after_first = len(notif)
        ctrl2.refresh("overview", wait=True)
        check(n_after_first == 1 and len(notif) == 1,
              f"状态未变化时重复刷新不重复通知界面 (first={n_after_first}, total={len(notif)})")
        ctrl2.on_change = orig_change

        # 18.4 静默断线（心跳不回包）+ TCP 不可达 → ADB 兜底拉起 Agent
        c.srv.close()
        c.drop_ping = True
        deadline = time.monotonic() + 10.0
        while time.monotonic() < deadline and not revives:
            time.sleep(0.05)
        joined = logs2 + statuses
        check(any("心跳超时" in m for m in joined),
              "静默断线由心跳超时检测并进入自动重连")
        check(bool(revives) and revives[0] == s2.cred.host,
              "连续 TCP 重连失败后调用 ADB 兜底拉起显示器端 Agent")

        # 18.5 ADB 兜底诊断：端口探测 / 自启动加固命令 / 未开 ADB 时给出可操作提示并在重连后清除
        from core import provisioning as P
        _probe_srv = socket.socket()
        _probe_srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        _probe_srv.bind(("127.0.0.1", 0))
        _probe_srv.listen(1)
        _probe_port = _probe_srv.getsockname()[1]
        try:
            check(P._probe_adb_port("127.0.0.1", _probe_port, 0.5) == "open",
                  "5555 端口探测：监听中识别为 open")
        finally:
            try:
                _probe_srv.close()
            except OSError:
                pass
        check(P._classify_probe_error(ConnectionRefusedError(10061, "refused")) == "refused"
              and P._classify_probe_error(TimeoutError("timed out")) == "unreachable",
              "5555 端口探测：拒连与超时分别归类为 refused / unreachable")

        _hint_off = ("显示器在线但无线 ADB 未开启：请在显示器「设置 → 账号与安全 → ADB 调试」"
                     "重新设为「允许」")
        _old_locate, _old_probe = P.locate_adb, P._probe_adb_port
        P.locate_adb = lambda: "adb"
        P._probe_adb_port = lambda host, port=5555, timeout=1.2: "refused"
        try:
            _ok, _code, _detail = P.revive_agent_via_adb("127.0.0.1")
        finally:
            P.locate_adb, P._probe_adb_port = _old_locate, _old_probe
        check(not _ok and _code == P.ADB_REVIVE_OFF and "ADB 调试" in _detail,
              f"ADB 兜底区分「ADB 调试被重置」并给出操作指引 (code={_code})")

        class _FakeAdbRunner:
            def __init__(self):
                self.shells: list[str] = []
            def shell(self, serial, cmd, timeout=15.0):
                self.shells.append(cmd)
                if "query-receivers" in cmd:
                    return "com.silencelee.agent/.BootReceiver\ncom.other.app/.Boot\n"
                return ""

        _fr = _FakeAdbRunner()
        P._harden_agent_autostart(_fr, "10.0.0.9:5555")
        _joined = "\n".join(_fr.shells)
        check("pm enable com.silencelee.agent" in _joined
              and "cmd deviceidle whitelist +com.silencelee.agent" in _joined
              and "START_FOREGROUND allow" in _joined
              and "AUTO_START allow" in _joined
              and "pm enable com.silencelee.agent/.BootReceiver" in _joined
              and "com.other.app" not in _joined,
              "配对 / ADB 兜底加固 Agent 自启动（白名单、前台启动、HyperOS 自启动、BOOT_COMPLETED 接收器）")

        c3 = MockAgent()
        statuses3: list[str] = []
        mgr3 = DisplayManager(
            on_change=lambda k, s: None,
            on_log=lambda lv, m: None,
            on_status=statuses3.append,
            adb_revive=lambda h: (False, P.ADB_REVIVE_OFF, _hint_off),
        )
        mgr3.sessions.clear()
        mgr3.primary_id = None
        s3 = mgr3.add_device(c3.cred)
        check(mgr3.connect_one(s3.key) and s3.connected, "提示测试会话初始连接成功")
        _port3 = c3.port
        c3.srv.close()
        c3.drop_clients()
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and not s3.hint_short:
            time.sleep(0.05)
        check(s3.hint_short == "需重开 ADB" and s3.hint == _hint_off
              and any("需要处理" in m and "ADB 调试" in m for m in statuses3),
              f"ADB 未开启时重连给出可操作提示 (hint_short={s3.hint_short!r})")

        class _PillMgr:
            def __init__(self, sess):
                self.sessions = {sess.key: sess}
                self.primary_id = sess.key
            def connected_sessions(self):
                return []
            def all_sessions(self):
                return list(self.sessions.values())

        _old_mgr = win.manager
        try:
            win.manager = _PillMgr(s3)
            win._update_status_pill()
            check("未连接 · 需重开 ADB" == win.side_status_label.text()
                  and _hint_off in win.side_status_pill.toolTip(),
                  f"状态胶囊显示操作提示与完整 tooltip (text={win.side_status_label.text()!r})")
        finally:
            win.manager = _old_mgr
            win._update_status_pill()

        # 恢复显示器在线（同端口、同凭据）→ 自动重连成功并清除提示
        c4 = MockAgent(port=_port3)
        c4.device_id, c4.token = c3.device_id, c3.token
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline and not s3.connected:
            time.sleep(0.05)
        check(s3.connected and s3.hint == "" and s3.hint_short == "",
              "显示器恢复在线后自动重连成功并清除 ADB 提示")
    finally:
        if mgr3 is not None:
            mgr3.close_all()
        if c4 is not None:
            c4.close()
        if c3 is not None:
            c3.close()
        if mgr2 is not None:
            mgr2.close_all()
        if c is not None:
            c.close()
        _PROTO.HEARTBEAT_INTERVAL, _PROTO.HEARTBEAT_TIMEOUT = _old_hb
        DisplayManager.RECONNECT_BACKOFF = _old_backoff

    print("\n=== 19. 仅关画面（假熄屏）：面板断光、Android / Wi‑Fi / Agent 保持在线 ===")
    from core import screen_off as SCOFF
    from ui.tray import TrayIcon

    # 19.1 脚本 / TvService 命令 / logcat 解析
    _script = SCOFF._SCRIPT_BODY.format(
        jar=SCOFF.REMOTE_JAR_CACHE, key=SCOFF.AUDIO_ONLY_KEY)
    check("\r" not in _script
          and 'MtkDirectTool set "g_audio__audio only" 0 3' in _script
          and 'MtkDirectTool set "g_audio__audio only" 1 3' in _script
          and 'MtkDirectTool get "g_audio__audio only"' in _script,
          "仅关画面脚本使用 LF 换行并通过 MtkDirectTool 读写 g_audio__audio only")
    _cmd_off = SCOFF._tv_sh("off")
    check("service call TvService 3 s16" in _cmd_off
          and "${IFS}off" in _cmd_off and SCOFF.REMOTE_SCRIPT in _cmd_off,
          "仅关画面经 TvService app_process 执行（命令体不含裸空格）")
    check(SCOFF._GET_RE.search("GET g_audio__audio only = 0").group(1) == "0"
          and SCOFF._SET_RE.search(
              "SET g_audio__audio only to 0 (isUpdate=3), return: 0").groups() == ("0", "0"),
          "仅关画面 logcat 结果解析正确（GET / SET 回读）")

    # 19.2 set/get 流程：推送工具与脚本、写硬件、回读校验（注入 ADB 替身，不触碰真机）
    _jar = Path(tempfile.NamedTemporaryFile(suffix=".jar", delete=False).name)
    _jar.write_bytes(b"PK" + b"\0" * 2048)

    class _FakeTvAdb:
        def __init__(self):
            self.value = 1
            self.last = ""
            self.scripts: list[bytes] = []
            self.cmds: list[str] = []

        def connect(self, host, port=5555):
            self.host = f"{host}:{port}"
            return True, "connected"

        def run(self, args, timeout=20.0):
            self.cmds.append(" ".join(args))
            if "push" in args and args[-1].endswith(".sh"):
                self.scripts.append(Path(args[-2]).read_bytes())
            return 0, ""

        def shell(self, serial, cmd, timeout=15.0):
            self.cmds.append(cmd)
            if "logcat -c" in cmd:
                self.last = ""
            elif "TvService" in cmd and "gpro_screen_off.sh" in cmd:
                if "${IFS}off" in cmd:
                    self.value = 0
                    self.last = (f"MtkDirectTool: RESULT: SET {SCOFF.AUDIO_ONLY_KEY} "
                                 f"to 0 (isUpdate=3), return: 0")
                elif "${IFS}on" in cmd:
                    self.value = 1
                    self.last = (f"MtkDirectTool: RESULT: SET {SCOFF.AUDIO_ONLY_KEY} "
                                 f"to 1 (isUpdate=3), return: 0")
                else:
                    self.last = (f"MtkDirectTool: RESULT: GET {SCOFF.AUDIO_ONLY_KEY} "
                                 f"= {self.value}")
            elif "logcat -d" in cmd:
                return self.last
            return ""

    SCOFF.reset_cache()
    _fr = _FakeTvAdb()
    _ok, _st = SCOFF.get_screen_off("10.0.0.9", runner=_fr, jar=_jar)
    check(_ok and _st == "1", f"仅关画面初始状态读取为亮屏 (got=({_ok}, {_st!r}))")
    _ok, _msg = SCOFF.set_screen_off("10.0.0.9", True, runner=_fr, jar=_jar)
    check(_ok and _fr.value == 0 and "仅关画面" in _msg,
          f"仅关画面开启成功并回读硬件为 0 (got=({_ok}, {_msg!r}))")
    check(len(_fr.scripts) == 1 and b"\r" not in _fr.scripts[0]
          and any(" push " in f" {c} " and SCOFF.REMOTE_JAR_SD in c for c in _fr.cmds)
          and any("TvService" in c and "cp" in c
                  and SCOFF.REMOTE_JAR_SD in c and SCOFF.REMOTE_JAR_CACHE in c
                  for c in _fr.cmds),
          "首次开启时推送 MtkDirectTool.jar 与 LF 脚本到显示器并复制到 mitv.service 缓存")
    _ok, _msg = SCOFF.set_screen_off("10.0.0.9", False, runner=_fr, jar=_jar)
    check(_ok and _fr.value == 1 and "点亮" in _msg,
          f"仅关画面关闭后面板点亮并回读硬件为 1 (got=({_ok}, {_msg!r}))")
    check(sum(1 for c in _fr.cmds if " push " in f" {c} ") == 2,
          "同一进程内同一显示器只推送一次工具与脚本（jar + sh 各一次）")

    class _FailTvAdb(_FakeTvAdb):
        def shell(self, serial, cmd, timeout=15.0):
            _out = super().shell(serial, cmd, timeout)
            if "TvService" in cmd and "${IFS}off" in cmd:
                self.last = (f"MtkDirectTool: RESULT: SET {SCOFF.AUDIO_ONLY_KEY} "
                             f"to 0 (isUpdate=3), return: -1")
            return _out

    SCOFF.reset_cache()
    _ok, _msg = SCOFF.set_screen_off("10.0.0.7", True, runner=_FailTvAdb(), jar=_jar)
    check(not _ok and "失败" in _msg,
          f"硬件写入返回非 0 时上报失败 (got=({_ok}, {_msg!r}))")
    _old_find = SCOFF.find_mtk_tool_jar
    try:
        SCOFF.find_mtk_tool_jar = lambda: None
        _ok, _msg = SCOFF.set_screen_off("10.0.0.9", True, runner=_fr)
        check(not _ok and "MtkDirectTool.jar" in _msg,
              f"缺少 MtkDirectTool.jar 时拒绝执行并提示 (got=({_ok}, {_msg!r}))")
    finally:
        SCOFF.find_mtk_tool_jar = _old_find

    # 19.3 自动化暂停：假熄屏期间定时套用 / 回读不执行
    _now = time.localtime()
    _hhmm = f"{_now.tm_hour:02d}:{_now.tm_min:02d}"
    _p = AUTO.Profile(name="仅关画面暂停测试", schedule=_hhmm, enabled=True,
                      values={"backlight": 50})
    AUTO.save_profiles([_p])
    _fired: list[str] = []
    _orig_apply = win.automation.apply_profile
    try:
        win.automation.apply_profile = lambda prof, *a, **k: _fired.append(prof.name)
        win.automation._last_fired.clear()
        win.automation.set_screen_off_online(True)
        win.automation._tick()
        _paused_ok = not _fired and not win.automation._last_fired
        win.automation.set_screen_off_online(False)
        win.automation._tick()
        _dl = time.monotonic() + 1.0
        while time.monotonic() < _dl and not _fired:
            time.sleep(0.02)
        check(_paused_ok and bool(_fired),
              f"仅关画面期间定时任务暂停，点亮后恢复触发 (fired={_fired})")
    finally:
        win.automation.apply_profile = _orig_apply
        win.automation.set_screen_off_online(False)

    # 19.4 界面接线：概览 / 悬浮球 / 托盘三入口 + 键鼠自动点亮 + 断线复位
    _calls: list[tuple[str, bool]] = []
    _logs_so: list[str] = []

    def _fake_set_so(host, off, *, runner=None, jar=None):
        _calls.append((host, bool(off)))
        if off:
            return True, "面板已关闭（仅关画面），Android / Wi‑Fi / Agent 保持在线"
        return True, "面板已点亮"

    _o_find, _o_set, _o_tick = (SCOFF.find_mtk_tool_jar, SCOFF.set_screen_off,
                                SCOFF.last_input_tick)
    _o_log = win.log
    _tray_so = None

    def _wait_so(cond, timeout=3.0):
        _d = time.monotonic() + timeout
        while time.monotonic() < _d and not cond():
            pump(app, 0.05)

    try:
        SCOFF.find_mtk_tool_jar = lambda: _jar
        SCOFF.set_screen_off = _fake_set_so
        SCOFF.last_input_tick = lambda: 111
        win.log = lambda lv, m: (_logs_so.append(m), _o_log(lv, m))[1]
        win._update_screen_off_ui()
        pump(app, 0.05)
        check(win.btn_screen_off.isEnabled() and win.ov_screen_off_label.text() == "亮屏中"
              and win.btn_screen_off.text() == "仅关画面",
              "连接后概览页仅关画面按钮可用并显示亮屏中")
        check(qp.screen_off_btn.isEnabled() and qp.screen_off_state.text() == "亮屏中"
              and not qp.screen_off_btn.isChecked(),
              "悬浮球面板同步仅关画面可用状态")

        _tray_so = TrayIcon(win)
        win.attach_tray(_tray_so)
        check(_tray_so.act_screen_off.isCheckable() and _tray_so.act_screen_off.isEnabled()
              and _tray_so.act_screen_off.text() == "仅关画面（假熄屏）",
              "托盘菜单提供仅关画面（假熄屏）可勾选入口")

        # 托盘开启假熄屏
        _tray_so.act_screen_off.trigger()
        _wait_so(lambda: win._screen_off and not win._screen_off_busy)
        check(win._screen_off and _calls and _calls[-1][1] is True,
              f"托盘点击仅关画面调用硬件关闭并进入假熄屏 (calls={_calls})")
        check(win.ov_screen_off_label.text() == "已息屏 · 在线"
              and win.btn_screen_off.text() == "点亮画面"
              and win.automation.screen_off_online
              and (win._screen_off_timer.isActive()
                   or (win._input_watcher.available and win._input_watcher._active)),
              "进入假熄屏后概览状态、自动化暂停与输入监听同步开启")
        check(qp.screen_off_btn.text() == "点亮画面" and qp.screen_off_btn.isChecked()
              and qp.screen_off_state.text() == "已息屏 · 在线"
              and _tray_so.act_screen_off.isChecked()
              and _tray_so.act_screen_off.text() == "点亮画面",
              "假熄屏状态同步到悬浮球面板与托盘菜单（勾选态 / 文案）")

        # 键鼠输入自动点亮
        win._screen_off_activated_at = time.monotonic() - 5.0
        win._screen_off_input_base = 111
        SCOFF.last_input_tick = lambda: 222
        win._poll_screen_off_input()
        _wait_so(lambda: not win._screen_off and not win._screen_off_busy)
        check(not win._screen_off and _calls[-1][1] is False
              and win.ov_screen_off_label.text() == "亮屏中"
              and not win._screen_off_timer.isActive()
              and not win.automation.screen_off_online
              and "自动点亮" in " ".join(_logs_so),
              "假熄屏期间检测到键鼠输入自动点亮并恢复自动化")

        # 悬浮球开启、概览按钮点亮
        SCOFF.last_input_tick = lambda: 333
        qp.screen_off_btn.click()
        _wait_so(lambda: win._screen_off and not win._screen_off_busy)
        check(win._screen_off and _calls[-1][1] is True,
              "悬浮球面板点击仅关画面可进入假熄屏")
        win.btn_screen_off.click()
        _wait_so(lambda: not win._screen_off and not win._screen_off_busy)
        check(not win._screen_off and _calls[-1][1] is False
              and win.ov_screen_off_label.text() == "亮屏中",
              "概览页点击点亮画面退出假熄屏")

        # 处理中：三入口统一禁用并忽略重复点击
        win._screen_off_busy = True
        win._update_screen_off_ui()
        check(not win.btn_screen_off.isEnabled() and win.btn_screen_off.text() == "处理中…"
              and qp.screen_off_btn.text() == "处理中…" and not qp.screen_off_btn.isEnabled()
              and not _tray_so.act_screen_off.isEnabled(),
              "切换处理中时概览、悬浮球与托盘入口统一禁用并提示处理中")
        _n_calls = len(_calls)
        win.toggle_screen_off()
        check(len(_calls) == _n_calls, "处理中重复点击被忽略")
        win._screen_off_busy = False
        win._update_screen_off_ui()

        # 失败分支：保持亮屏并记录警告
        def _fail_set_so(host, off, *, runner=None, jar=None):
            _calls.append((host, bool(off)))
            return False, "模拟硬件写入失败"

        SCOFF.set_screen_off = _fail_set_so
        win.toggle_screen_off(True)
        _wait_so(lambda: not win._screen_off_busy)
        pump(app, 0.1)
        check(not win._screen_off and win.ov_screen_off_label.text() == "亮屏中"
              and any("仅关画面开启失败" in m and "模拟硬件写入失败" in m for m in _logs_so),
              "仅关画面失败时保持亮屏状态并记录警告")

        # 缺少 jar：三入口禁用
        SCOFF.find_mtk_tool_jar = lambda: None
        win._update_screen_off_ui()
        check(not win.btn_screen_off.isEnabled()
              and "MtkDirectTool.jar" in win.btn_screen_off.toolTip()
              and not qp.screen_off_btn.isEnabled()
              and not _tray_so.act_screen_off.isEnabled(),
              "缺少 MtkDirectTool.jar 时仅关画面三个入口全部禁用并给出提示")
        SCOFF.find_mtk_tool_jar = lambda: _jar

        # 连接中断：复位界面假熄屏状态、停止输入监听；面板物理上可能仍关闭，
        # 自动化保持暂停直到重连后硬件回读确认（避免断线瞬间误套预设）
        win._set_screen_off_state(True)
        _orig_conn = win.manager.connected_sessions
        win.manager.connected_sessions = lambda: []
        try:
            win._on_monitor_status("连接中断")
        finally:
            win.manager.connected_sessions = _orig_conn
        check(not win._screen_off and not win._screen_off_timer.isActive()
              and win.automation.screen_off_online
              and win.ov_screen_off_label.text() == "未连接",
              "连接中断时复位界面假熄屏状态并停止输入监听，自动化保持暂停等待重连回读")
        win._set_screen_off_state(False)

        # 19.5 Raw Input：只认本地物理键鼠，远程控制（VHF / RDP 等虚拟键鼠）不点亮
        from ui.raw_input import classify_device_name
        check(classify_device_name(
                  r"\\?\HID#VID_046D&PID_C547&MI_01&Col01#9&36951ce5&0&0000") is True
              and classify_device_name(
                  r"\\?\HID#VID_046D&PID_C338&MI_00#8&5057e5e&0&0000") is True
              and classify_device_name(
                  r"\\?\BTHENUM\{00001124-0000-1000-8000-00805f9b34fb}_VID&00010000") is True,
              "Raw Input 将本地物理 USB / 蓝牙键鼠识别为本地输入")
        check(classify_device_name(
                  r"\\?\HID#HID_DEVICE_SYSTEM_VHF&Col01#2&2de3a716&0&0000") is False
              and classify_device_name(
                  r"\\?\HID#HID_DEVICE_SYSTEM_VHF&Col03#2&2de3a716&0&0002") is False
              and classify_device_name(
                  r"\\?\HID#EDGEONEVIRTUALBUS&Col03#1&29e199d8&0&0002") is False
              and classify_device_name(r"\\?\RDP_KBD") is False
              and classify_device_name(r"\\?\ROOT#TODESK_VIRTUAL_MOUSE") is False
              and classify_device_name("") is False,
              "Raw Input 将 VHF / RDP / 虚拟总线 / 远控软件键鼠识别为远程输入")

        _orig_avail = win._input_watcher.available
        _orig_auto = win._screen_off_auto_wake
        try:
            win._input_watcher.available = True
            SCOFF.set_screen_off = _fake_set_so
            SCOFF.last_input_tick = lambda: 444
            win._set_screen_off_state(True)
            check(win._screen_off and not win._screen_off_timer.isActive()
                  and win._input_watcher._active,
                  "Raw Input 可用时改为事件驱动监听（不启动轮询定时器）")
            # 开启后 1 秒保护期内的输入不点亮
            win._on_screen_off_input_event(
                True, r"\\?\HID#VID_046D&PID_C547&MI_00#9&1ed190a0&0&0000")
            pump(app, 0.05)
            check(win._screen_off, "假熄屏开启 1 秒保护期内忽略键鼠输入")
            win._screen_off_activated_at = time.monotonic() - 5.0
            _logs_before = len(_logs_so)
            _vhf = r"\\?\HID#HID_DEVICE_SYSTEM_VHF&Col03#2&2de3a716&0&0002"
            win._on_screen_off_input_event(False, _vhf)
            win._on_screen_off_input_event(False, _vhf)
            pump(app, 0.1)
            check(win._screen_off
                  and sum("已忽略远程 / 虚拟键鼠输入" in m
                          for m in _logs_so[_logs_before:]) == 1,
                  f"远程控制 / 虚拟键鼠（VHF）不点亮画面且只提示一次 (off={win._screen_off} busy={win._screen_off_busy} remote={win._remote_mode} ign={win._screen_off_ignored_logged} logs={_logs_so[_logs_before:]})")
            win._on_screen_off_input_event(
                True, r"\\?\HID#VID_046D&PID_C547&MI_00#9&1ed190a0&0&0000")
            _wait_so(lambda: not win._screen_off and not win._screen_off_busy)
            check(not win._screen_off and _calls[-1][1] is False
                  and any("检测到本地键鼠输入" in m for m in _logs_so),
                  "本地物理键鼠 Raw Input 自动点亮画面并恢复自动化")

            # 设置页关闭「仅关画面时键鼠自动点亮」：本地输入不点亮，手动仍可点亮
            win._set_screen_off_auto_wake(False)
            check(load_settings().get("screen_off_auto_wake") is False,
                  "设置页可关闭「仅关画面时键鼠自动点亮」并持久化")
            win._set_screen_off_state(True)
            win._screen_off_activated_at = time.monotonic() - 5.0
            win._on_screen_off_input_event(
                True, r"\\?\HID#VID_046D&PID_C547&MI_00#9&1ed190a0&0&0000")
            pump(app, 0.1)
            check(win._screen_off, "关闭键鼠自动点亮后本地输入不会点亮画面")
            win.btn_screen_off.click()
            _wait_so(lambda: not win._screen_off and not win._screen_off_busy)
            check(not win._screen_off, "关闭键鼠自动点亮后仍可点击「点亮画面」手动恢复")
        finally:
            win._input_watcher.available = _orig_avail
            SCOFF.set_screen_off = _fake_set_so
            win._set_screen_off_auto_wake(_orig_auto)
            win._set_screen_off_state(False)
    finally:
        SCOFF.find_mtk_tool_jar, SCOFF.set_screen_off, SCOFF.last_input_tick = (
            _o_find, _o_set, _o_tick)
        win.log = _o_log
        win.automation.set_screen_off_online(False)
        win._screen_off_busy = False
        win._set_screen_off_state(False)
        if _tray_so is not None:
            _tray_so.hide()
        win._tray = None
        win._update_screen_off_ui()
        try:
            _jar.unlink()
        except OSError:
            pass

    # 19.6 无本地键鼠 N 分钟后自动仅关画面
    _auto_calls: list[tuple[str, bool]] = []
    _auto_logs: list[str] = []
    _o_find2, _o_set2, _o_tick2 = (SCOFF.find_mtk_tool_jar, SCOFF.set_screen_off,
                                   SCOFF.last_input_tick)
    _o_log2 = win.log
    _o_minutes = win._screen_off_auto_minutes
    _o_last_in = win._last_local_input_at
    _o_avail2 = win._input_watcher.available

    def _fake_set_auto(host, off, *, runner=None, jar=None):
        _auto_calls.append((host, bool(off)))
        if off:
            return True, "面板已关闭（仅关画面），Android / Wi‑Fi / Agent 保持在线"
        return True, "面板已点亮"

    try:
        SCOFF.find_mtk_tool_jar = lambda: _jar
        SCOFF.set_screen_off = _fake_set_auto
        SCOFF.last_input_tick = lambda: 100
        win.log = lambda lv, m: (_auto_logs.append(m), _o_log2(lv, m))[1]
        win._input_watcher.available = True
        win._set_screen_off_state(False)
        win._set_screen_off_auto_minutes(10)
        pump(app, 0.05)
        check(win._screen_off_auto_minutes == 10
              and load_settings().get("screen_off_auto_minutes") == 10
              and win._input_watcher._active
              and win.set_screen_off_auto.title_label.text() == "无本地键鼠自动仅关画面",
              "可配置无本地键鼠自动仅关画面分钟数并持久化，空闲监听保持激活")
        # 自定义时间：直接输入任意分钟、步进按钮、0 显示「关闭」
        win.set_screen_off_auto.spin.setValue(7)
        pump(app, 0.05)
        check(win._screen_off_auto_minutes == 7
              and load_settings().get("screen_off_auto_minutes") == 7
              and win.set_screen_off_auto.spin.suffix() == " 分钟"
              and win.set_screen_off_auto.spin.text() == "7 分钟",
              "息屏时间可自定义任意分钟数并持久化")
        win.set_screen_off_auto.btn_plus.click()
        pump(app, 0.05)
        check(win._screen_off_auto_minutes == 8
              and load_settings().get("screen_off_auto_minutes") == 8,
              "步进按钮可增加自定义息屏时间")
        win.set_screen_off_auto.btn_minus.click()
        win.set_screen_off_auto.btn_minus.click()
        pump(app, 0.05)
        check(win._screen_off_auto_minutes == 6
              and win.set_screen_off_auto.btn_minus.isEnabled(),
              "步进按钮可减少自定义息屏时间")
        win.set_screen_off_auto.spin.setValue(0)
        pump(app, 0.05)
        check(win._screen_off_auto_minutes == 0
              and win.set_screen_off_auto.spin.text() == "关闭"
              and not win.set_screen_off_auto.btn_minus.isEnabled(),
              "自定义息屏时间为 0 时显示关闭且不能再减")
        win.set_screen_off_auto.spin.setValue(10)
        pump(app, 0.05)
        # 未达到阈值：不触发
        win._auto_off_await_connect = False
        win._last_local_input_at = time.monotonic()
        win._check_auto_screen_off()
        pump(app, 0.05)
        check(not win._screen_off and not _auto_calls,
              "未达到无本地键鼠时长不会自动仅关画面")
        # 远程 / 虚拟键鼠不重置计时，本地物理键鼠重置计时
        win._last_local_input_at = time.monotonic() - 11 * 60
        win._on_screen_off_input_event(False, r"\\?\HID#HID_DEVICE_SYSTEM_VHF&Col03#1")
        check(time.monotonic() - win._last_local_input_at > 10 * 60,
              "远程 / 虚拟键鼠输入不重置自动熄屏计时")
        win._on_screen_off_input_event(True, r"\\?\HID#VID_046D&PID_C547&MI_00#9&1")
        check(time.monotonic() - win._last_local_input_at < 2.0,
              "本地物理键鼠输入会重置自动熄屏计时")
        # 达到阈值：自动进入假熄屏并暂停自动化
        win._last_local_input_at = time.monotonic() - 11 * 60
        win._check_auto_screen_off()
        _wait_so(lambda: win._screen_off and not win._screen_off_busy)
        check(win._screen_off and _auto_calls and _auto_calls[-1][1] is True
              and win.automation.screen_off_online
              and any("自动仅关画面" in m for m in _auto_logs),
              "连续 N 分钟无本地键鼠输入后自动进入仅关画面")
        check(win._input_watcher._active, "自动进入假熄屏后空闲监听继续激活")
        # 点亮后重新计时：刚点亮不会立刻再次熄屏
        win._set_screen_off_state(False)
        win._check_auto_screen_off()
        pump(app, 0.05)
        check(not win._screen_off, "点亮后从当前时刻重新计时，不会立刻再次熄屏")
        # 关闭自动（0）：不再监听也不触发
        win._set_screen_off_auto_minutes(0)
        pump(app, 0.05)
        win._last_local_input_at = time.monotonic() - 999 * 60
        win._check_auto_screen_off()
        check(not win._screen_off and not win._input_watcher._active
              and load_settings().get("screen_off_auto_minutes") == 0,
              "自动仅关画面设为关闭后不触发且停止空闲监听")
        # 显示器未连接：不触发
        win._set_screen_off_auto_minutes(5)
        _oc2 = win.manager.connected_sessions
        win.manager.connected_sessions = lambda: []
        try:
            win._last_local_input_at = time.monotonic() - 60 * 60
            win._check_auto_screen_off()
            pump(app, 0.05)
            check(not win._screen_off, "显示器未连接时不会自动仅关画面")
        finally:
            win.manager.connected_sessions = _oc2
        win._auto_off_await_connect = False
        # 失败后重置计时，避免短时间反复重试
        def _fail_auto(host, off, *, runner=None, jar=None):
            _auto_calls.append((host, bool(off)))
            return False, "模拟自动写入失败"

        SCOFF.set_screen_off = _fail_auto
        win._last_local_input_at = time.monotonic() - 11 * 60
        win._check_auto_screen_off()
        _wait_so(lambda: not win._screen_off_busy)
        pump(app, 0.1)
        check(not win._screen_off
              and time.monotonic() - win._last_local_input_at < 2.0
              and any("仅关画面开启失败" in m for m in _auto_logs),
              "自动仅关画面失败后保持亮屏并重置计时")
    finally:
        SCOFF.find_mtk_tool_jar, SCOFF.set_screen_off, SCOFF.last_input_tick = (
            _o_find2, _o_set2, _o_tick2)
        win.log = _o_log2
        win._input_watcher.available = _o_avail2
        win._set_screen_off_state(False)
        win._set_screen_off_auto_minutes(_o_minutes)
        win._last_local_input_at = _o_last_in

    # 19.7 启动 / 重连回读硬件状态：程序重启后也能识别面板处于仅关画面
    _orig_get_so = SCOFF.get_screen_off
    _sync_logs: list[str] = []
    _o_log3 = win.log
    win.log = lambda lv, m: (_sync_logs.append(m), _o_log3(lv, m))[1]
    try:
        win._set_screen_off_state(False)
        win._screen_off_synced_host = None
        SCOFF.find_mtk_tool_jar = lambda: _jar
        SCOFF.get_screen_off = lambda host, *, runner=None, jar=None: (True, "0")
        win._sync_screen_off_from_hardware()
        _wait_so(lambda: win._screen_off and not win._screen_off_busy)
        pump(app, 0.05)
        check(win._screen_off
              and win.ov_screen_off_label.text() == "已息屏 · 在线"
              and win.btn_screen_off.text() == "点亮画面"
              and any("已同步为已息屏" in m for m in _sync_logs),
              "连接后回读硬件状态为 0 时同步为已息屏，界面可点亮")
        # 同一台显示器同一连接只回读一次
        _get_calls: list[str] = []
        SCOFF.get_screen_off = lambda host, *, runner=None, jar=None: (
            _get_calls.append(host), (True, "0"))[1]
        win._sync_screen_off_from_hardware()
        pump(app, 0.1)
        check(not _get_calls, "同一台显示器在同一连接内只回读一次硬件状态")
        # 硬件回读为 1：同步为亮屏
        win._screen_off_synced_host = None
        SCOFF.get_screen_off = lambda host, *, runner=None, jar=None: (True, "1")
        win._sync_screen_off_from_hardware()
        _wait_so(lambda: not win._screen_off)
        pump(app, 0.05)
        check(not win._screen_off and win.ov_screen_off_label.text() == "亮屏中",
              "硬件回读为 1 时同步为亮屏状态")
        # 同状态回读也刷新界面（修复静默连接后仅关画面区域停在「未连接」）
        _host7 = win._primary_connected_host()
        win.ov_screen_off_label.setText("未连接")
        win._on_screen_off_state_read(_host7, (True, "1"))
        pump(app, 0.05)
        check(win.ov_screen_off_label.text() == "亮屏中"
              and win.btn_screen_off.isEnabled()
              and any("面板状态回读：亮屏" in m for m in _sync_logs),
              "回读结果与当前一致时同样刷新界面并记录回读日志")
        # 回读失败：清掉已同步标记，下次可重试
        win._screen_off_synced_host = _host7
        win._screen_off_sync_retries = 3
        win._on_screen_off_state_read(_host7, (False, "模拟 TvService 忙"))
        check(win._screen_off_synced_host is None,
              "回读失败时清掉同步标记以便后续重试")
        win._screen_off_sync_retries = 0
        # 显示器未连接时不发起回读
        _oc3 = win.manager.connected_sessions
        win.manager.connected_sessions = lambda: []
        try:
            win._screen_off_synced_host = None
            _get_calls.clear()
            win._sync_screen_off_from_hardware()
            pump(app, 0.1)
            check(not _get_calls and win._screen_off_synced_host is None,
                  "显示器未连接时不回读硬件状态")
        finally:
            win.manager.connected_sessions = _oc3
    finally:
        SCOFF.get_screen_off = _orig_get_so
        win.log = _o_log3
        win._screen_off_synced_host = None
        win._screen_off_sync_retries = 0
        win._set_screen_off_state(False)

    # 19.8 悬浮球不随主窗口最小化 / 隐藏而消失；托盘双击只打开主窗口
    from PyQt6.QtWidgets import QSystemTrayIcon
    qp.show_ball()
    pump(app, 0.1)
    check(qp.ball.parent() is None and qp.ball.isVisible(),
          "悬浮球为独立顶层窗口（无 parent）且正常显示")
    win.showMinimized()
    pump(app, 0.1)
    check(qp.ball.isVisible(), "主窗口最小化时悬浮球保持显示")
    win.showNormal()
    pump(app, 0.1)
    win.hide()
    pump(app, 0.1)
    check(qp.ball.isVisible(), "主窗口隐藏到托盘时悬浮球保持显示")
    win.show()
    pump(app, 0.1)

    _tray_act = TrayIcon(win)
    _orig_toggle_qp = qp.toggle
    _orig_show_normal = win.showNormal
    _orig_raise = win.raise_
    _orig_activate = win.activateWindow
    _qp_toggled: list[bool] = []
    _main_shown: list[bool] = []
    try:
        qp.toggle = lambda: _qp_toggled.append(True)
        win.showNormal = lambda: _main_shown.append(True)
        win.raise_ = lambda: None
        win.activateWindow = lambda: None
        _tray_act._on_activated(QSystemTrayIcon.ActivationReason.DoubleClick)
        check(bool(_main_shown) and not _qp_toggled,
              "托盘双击只打开 / 还原主窗口，不再切换悬浮球显隐")
        # 托盘菜单「悬浮球快捷控制」仍可切换
        qp.toggle = _orig_toggle_qp
        _ball_before = qp.ball.isVisible()
        _tray_act._toggle_quick()
        pump(app, 0.05)
        check(qp.ball.isVisible() != _ball_before,
              "托盘菜单仍可手动切换悬浮球显隐")
        qp.show_ball()
        pump(app, 0.05)
    finally:
        qp.toggle = _orig_toggle_qp
        win.showNormal = _orig_show_normal
        win.raise_ = _orig_raise
        win.activateWindow = _orig_activate
        _tray_act.hide()

    # 19.9 定时任务 / 启动恢复套用预设后，「当前预设」标签同步更新（修复显示未使用预设）
    _now4 = time.localtime()
    _now4_m = _now4.tm_hour * 60 + _now4.tm_min
    _fmt4 = lambda m: f"{(m % 1440) // 60:02d}:{(m % 1440) % 60:02d}"
    _p_sched = AUTO.Profile(name="定时生效预设",
                            values={"picture_mode": 2, "backlight": 55},
                            apply_audio=False, apply_light=False)
    AUTO.save_profiles([_p_sched])
    AUTO.save_rules([AUTO.ScheduleRule(id="sched-sync", profile_name="定时生效预设",
                                       start=_fmt4(_now4_m - 30), end=_fmt4(_now4_m + 30),
                                       enabled=True)])
    ctrl.snapshot.signal_is_hdr = False
    win._active_preset_name = "未使用预设"
    win._refresh_summary()
    check(win.ov_preset_label.text() == "未使用预设"
          and win.pic_preset_name.text() == "未使用预设",
          "初始未套用预设时显示未使用预设")
    _o_log_ps = win.log
    _logs_ps: list[str] = []
    try:
        win.log = lambda lv, m: (_logs_ps.append(m), _o_log_ps(lv, m))[1]
        win.automation.reconcile_rules()
        _d4 = time.monotonic() + 6.0
        while time.monotonic() < _d4 and win.ov_preset_label.text() != "定时生效预设":
            pump(app, 0.1)
        check(win.ov_preset_label.text() == "定时生效预设"
              and win.pic_preset_name.text() == "定时生效预设"
              and load_settings().get("active_profile_name") == "定时生效预设",
              f"定时任务套用预设后概览与画面页「当前预设」同步更新 (ov={win.ov_preset_label.text()!r})")
    finally:
        win.log = _o_log_ps
    AUTO.save_rules([], None)
    AUTO.save_profiles([])

    # 20. 静音前音量记忆 / 静音态调音量带 unmute / 取消静音零闪烁
    print("\n=== 20. 静音前音量记忆与静音态调音量 ===")
    from core.protocol import StateEvent
    from core.snapshot import effective_volume, reconcile_last_non_zero_volume

    check(reconcile_last_non_zero_volume(None, 24, False) == 24,
          "未静音非零音量记录为静音前记忆 (24)")
    check(reconcile_last_non_zero_volume(24, 0, True, None) == 24,
          "旧 Agent 静音回报 volume=0/muted=true 且无上报时保留记忆")
    check(reconcile_last_non_zero_volume(None, 0, True, 24) == 24,
          "新 Agent 上报的 lastNonZeroVolume 可补充本地记忆")
    check(reconcile_last_non_zero_volume(24, 0, False, 24) is None,
          "未静音且音量归零时清空记忆")
    check(reconcile_last_non_zero_volume(24, 0, False, None, volume_confirmed=False) == 24,
          "仅 muted 变化（音量未确认）时不误清空记忆")
    check(effective_volume(0, True, 24) == 24
          and effective_volume(0, False, 24) == 24
          and effective_volume(30, False, 24) == 30
          and effective_volume(0, False, None) == 0,
          "有效音量：静音或取消静音恢复中优先使用记忆，其余用设备真值")

    prim20 = win.manager.primary_session()
    ctrl20 = prim20.controller
    agent20 = a if prim20.key == a.device_id else b
    agent20.state = {"volume": 30, "muted": False, "backlight": 80,
                     "lastNonZeroVolume": 30}
    ctrl20.refresh("audio", wait=True)
    check(ctrl20.snapshot.last_non_zero_volume == 30,
          "回读状态记录静音前音量记忆 (30)")

    ctrl20.set_muted(True)
    win.ov_volume._touched_at = 0
    win.on_snapshot(agent20.device_id, ctrl20.snapshot)
    check(ctrl20.snapshot.muted is True and ctrl20.snapshot.volume == 0
          and ctrl20.snapshot.last_non_zero_volume == 30,
          "静音后设备真值归零且保留静音前记忆 (30)")
    check(win.ov_volume.slider.value() == 30 and win.ov_mute.check.isChecked(),
          "静音时概览滑块显示记忆音量 (30) 且静音开关开启")

    agent20.clear()
    win.ov_volume.slider.setValue(42)
    _d20 = time.monotonic() + 2.5
    while time.monotonic() < _d20 and (agent20.count("volume.set") == 0
                                       or ctrl20.snapshot.muted is not False):
        pump(app, 0.05)
    _vset20 = agent20.last("volume.set") or {}
    check(_vset20.get("value") == 42 and _vset20.get("unmute") is True,
          "静音态调音量发送 volume.set(value=42, unmute=true)")
    check(agent20.state["volume"] == 42 and agent20.state["muted"] is False
          and ctrl20.snapshot.volume == 42 and ctrl20.snapshot.muted is False
          and ctrl20.snapshot.last_non_zero_volume == 42,
          "静音态调音量后设备与快照均解除静音且记忆更新为 42")
    win.on_snapshot(agent20.device_id, ctrl20.snapshot)
    check(not win.ov_mute.check.isChecked() and win.ov_volume.slider.value() == 42,
          "解除静音后界面静音开关关闭、滑块为 42")

    # 取消静音响应只含 muted（旧 Agent / 恢复中）：不把旧 volume=0 当确认值误清记忆
    ctrl20.set_muted(True)
    check(ctrl20.snapshot.volume == 0 and ctrl20.snapshot.muted is True
          and ctrl20.snapshot.last_non_zero_volume == 42,
          "再次静音恢复 volume=0 并保留记忆 (42)")
    with ctrl20._lock:
        ctrl20._apply_state_locked({"muted": False})
    snap20 = ctrl20.snapshot
    check(snap20.muted is False and snap20.volume == 0
          and snap20.last_non_zero_volume == 42 and snap20.effective_volume == 42,
          "取消静音响应缺 volume 时不清空记忆，有效音量保持 42")
    win.ov_volume._touched_at = 0
    win.on_snapshot(agent20.device_id, snap20)
    check(win.ov_volume.slider.value() == 42,
          "取消静音恢复中界面滑块保持记忆值 42（零闪烁）")

    ctrl20.set_muted(False)
    check(ctrl20.snapshot.muted is False and ctrl20.snapshot.volume == 42,
          "新 Agent 取消静音首包带恢复后的音量 (42)")

    ctrl20.set_volume(0)
    check(ctrl20.snapshot.volume == 0 and ctrl20.snapshot.last_non_zero_volume is None
          and ctrl20.snapshot.effective_volume == 0,
          "显式把音量写到 0 清空静音前记忆")

    ctrl20._on_state_event(StateEvent(seq=1, ts=1, source="agent", volume=25))
    check(ctrl20.snapshot.last_non_zero_volume == 25,
          "状态事件仅更新 volume 时记录记忆 (25)")
    ctrl20._on_state_event(StateEvent(seq=2, ts=2, source="agent", volume=0, muted=True))
    check(ctrl20.snapshot.last_non_zero_volume == 25
          and ctrl20.snapshot.effective_volume == 25,
          "静音事件 volume=0/muted=true 保留记忆且有效音量为 25")
    ctrl20._on_state_event(StateEvent(seq=3, ts=3, source="agent", volume=0, muted=False))
    check(ctrl20.snapshot.last_non_zero_volume is None,
          "未静音状态事件 volume=0 清空记忆")
    ctrl20._on_state_event(StateEvent(seq=4, ts=4, source="agent", volume=20, muted=False))

    # 恢复 MockAgent 初始状态，避免影响后续清理流程
    agent20.state = {"volume": 20, "muted": False, "backlight": 80,
                     "lastNonZeroVolume": 20}
    ctrl20.refresh("overview", wait=True)

    # 21. 重连时显示器端 Agent 自动升级（版本协商 / 五步流程 / 恢复 ADB / 失败冷却）
    print("\n=== 21. 重连时显示器端 Agent 自动升级 ===")
    from core import provisioning as P21
    from core.protocol import AgentClient as _AgentClient21

    _c21v = MockAgent()
    try:
        _c21v.caps = {"jniRead": True, "versionCode": 12, "versionName": "2.0.0"}
        _cli21 = _AgentClient21("127.0.0.1", _c21v.device_id, _c21v.token, port=_c21v.port)
        _cli21.connect()
        check(_cli21.agent_version_code == 12 and _cli21.agent_version_name == "2.0.0",
              "握手 caps.versionCode / versionName 解析为 12 / 2.0.0")
        _cli21.close()
        _c21v.caps = {"jniRead": True}
        _cli21 = _AgentClient21("127.0.0.1", _c21v.device_id, _c21v.token, port=_c21v.port)
        _cli21.connect()
        check(_cli21.agent_version_code == 0 and _cli21.agent_version_name == "",
              "旧版 Agent 未上报 versionCode 时为 0（不参与自动升级）")
        _cli21.close()
    finally:
        _c21v.close()

    _orig_connect21 = P21.connect_adb_with_retry
    _orig_upgrade21 = P21.upgrade_agent_in_place
    _orig_wait21 = P21.wait_tcp_port
    _orig_shell21 = P21.set_adb_enabled_via_shell
    c21 = c22 = c23 = c24 = None
    mgr21 = mgr22 = mgr23 = mgr24 = None
    try:
        c21 = MockAgent()
        c21.caps = {"jniRead": True, "versionCode": 12, "versionName": "2.0.0"}
        c21.settings["adb_enabled"] = "0"
        states21: list[tuple[str, str, str]] = []
        logs21: list[str] = []
        reconn21: list[str] = []
        adb_conn21: list[str] = []
        upg_calls21: list[tuple[str, str]] = []
        shell_calls21: list[tuple[str, bool]] = []
        provider_calls21: list[int] = []

        def _p21_provider():
            provider_calls21.append(1)
            return {"version_code": 13, "version_name": "2.0.1",
                    "path": str(TMP_HOME / "fake-agent.apk")}

        def _p21_connect(host, port=5555, **kw):
            adb_conn21.append(host)
            return True, 1, "connected"

        def _p21_upgrade(host, apk_path, port=5555, **kw):
            upg_calls21.append((host, apk_path))
            c21.caps = {"jniRead": True, "versionCode": 13, "versionName": "2.0.1"}

        def _p21_wait(host, port=P21.AGENT_PORT, **kw):
            return True

        def _p21_shell(host, enabled, port=5555, **kw):
            shell_calls21.append((host, enabled))
            return True

        P21.connect_adb_with_retry = _p21_connect
        P21.upgrade_agent_in_place = _p21_upgrade
        P21.wait_tcp_port = _p21_wait
        P21.set_adb_enabled_via_shell = _p21_shell

        mgr21 = DisplayManager(
            on_change=lambda k, s: None,
            on_log=lambda lv, m: logs21.append(m),
            on_status=logs21.append,
            on_reconnected=reconn21.append,
            agent_auto_upgrade=True,
            agent_apk_provider=_p21_provider,
            agent_upgrade_state=lambda k, st, m: states21.append((k, st, m)),
        )
        mgr21.sessions.clear()
        mgr21.primary_id = None
        s21 = mgr21.add_device(c21.cred)
        check(mgr21.connect_all() == {c21.device_id: True}, "自动升级场景会话初始连接成功")
        _d21 = time.monotonic() + 8.0
        while time.monotonic() < _d21 and not any(
                st == "succeeded" for _, st, _ in states21):
            pump(app, 0.05)
        check(any(st == "upgrading" for _, st, _ in states21)
              and any(st == "succeeded" for _, st, _ in states21),
              "检测到旧版 Agent 后先上报 upgrading，再上报 succeeded")
        check(upg_calls21 == [(c21.cred.host, str(TMP_HOME / "fake-agent.apk"))],
              "通过 ADB 原地覆盖安装目标 APK")
        check(adb_conn21 == [c21.cred.host] and len(provider_calls21) == 1,
              "升级前检查 APK 版本并用 ADB 连接重试")
        _adb_cmds21 = [p.get("value") for cmd, p in c21.commands
                       if cmd == "setting.set" and p.get("key") == "adb_enabled"]
        check(_adb_cmds21[:1] == ["1"] and _adb_cmds21[-1:] == ["0"]
              and c21.settings.get("adb_enabled") == "0",
              f"升级前临时开启 ADB，完成后恢复关闭 (写入序列={_adb_cmds21})")
        check(s21.connected and s21.client is not None
              and s21.client.agent_version_code == 13,
              "升级后重建 v3 会话并校验版本达到 13")
        check(reconn21 == [s21.key], "升级完成后触发重连回调刷新界面")
        check(not P21.has_pending_adb_restore(c21.device_id, c21.cred.host),
              "升级成功后清除待关闭 ADB 补偿记录")
        check(not shell_calls21, "v3 会话恢复 ADB 成功时无需回退 ADB shell")
        check(any("自动升级" in m for m in logs21), "自动升级过程写入运行日志")

        # 失败冷却与手动重试
        c22 = MockAgent()
        c22.caps = {"jniRead": True, "versionCode": 12, "versionName": "2.0.0"}
        c22.settings["adb_enabled"] = "0"
        states22: list[tuple[str, str, str]] = []
        fail22 = [True]
        fail_upg22: list[int] = []

        def _p22_upgrade(host, apk_path, port=5555, **kw):
            fail_upg22.append(1)
            if fail22[0]:
                raise P21.ProvisionError("安装失败（模拟）")
            c22.caps = {"jniRead": True, "versionCode": 13, "versionName": "2.0.1"}

        P21.upgrade_agent_in_place = _p22_upgrade
        mgr22 = DisplayManager(
            on_change=lambda k, s: None,
            on_log=lambda lv, m: None,
            agent_auto_upgrade=True,
            agent_apk_provider=_p21_provider,
            agent_upgrade_state=lambda k, st, m: states22.append((k, st, m)),
        )
        mgr22.sessions.clear()
        mgr22.primary_id = None
        s22 = mgr22.add_device(c22.cred)
        mgr22.connect_all()
        _d22 = time.monotonic() + 8.0
        while time.monotonic() < _d22 and not any(st == "failed" for _, st, _ in states22):
            pump(app, 0.05)
        check(any(st == "failed" and "安装失败" in m for _, st, m in states22),
              "原地安装失败时上报 failed 及原因")
        check(c22.settings.get("adb_enabled") == "0"
              and not P21.has_pending_adb_restore(c22.device_id, c22.cred.host),
              "升级失败后仍恢复关闭 ADB 并清除补偿记录")
        _n22 = len(fail_upg22)
        mgr22._maybe_upgrade_agent(s22.key)   # 模拟再次重连时的自动检查
        time.sleep(0.4)
        check(len(fail_upg22) == _n22, "失败后同一设备/版本进入冷却，重连不重复尝试升级")
        fail22[0] = False
        mgr22.connect_one(s22.key)            # 手动重连：清冷却并允许立即重试
        _d22b = time.monotonic() + 8.0
        while time.monotonic() < _d22b and not any(st == "succeeded" for _, st, _ in states22):
            pump(app, 0.05)
        check(any(st == "succeeded" for _, st, _ in states22)
              and len(fail_upg22) > _n22
              and s22.client is not None and s22.client.agent_version_code == 13,
              "手动重连清除失败冷却并允许重试升级成功")

        # 旧版 Agent 不上报 versionCode：跳过且不检查/下载 APK
        c23 = MockAgent()
        c23.caps = {"jniRead": True}
        calls23: list[int] = []
        mgr23 = DisplayManager(
            on_change=lambda k, s: None,
            on_log=lambda lv, m: None,
            agent_auto_upgrade=True,
            agent_apk_provider=lambda: (calls23.append(1), {
                "version_code": 13, "version_name": "2.0.1", "path": "x"})[1],
        )
        mgr23.sessions.clear()
        mgr23.primary_id = None
        mgr23.add_device(c23.cred)
        mgr23.connect_all()
        time.sleep(0.4)
        check(not calls23, "旧版 Agent 未上报 versionCode 时跳过自动升级且不检查 APK")

        # 中断遗留补偿：存在待关闭 ADB 记录时，重连后自动写回 adb_enabled=0 并清除
        c24 = MockAgent()
        c24.caps = {"jniRead": True, "versionCode": 13, "versionName": "2.0.1"}
        c24.settings["adb_enabled"] = "1"
        mgr24 = DisplayManager(on_change=lambda k, s: None, on_log=lambda lv, m: None,
                               agent_auto_upgrade=False)
        mgr24.sessions.clear()
        mgr24.primary_id = None
        P21.mark_pending_adb_restore(c24.device_id, c24.cred.host)
        mgr24.add_device(c24.cred)
        mgr24.connect_all()
        time.sleep(0.3)
        check(c24.settings.get("adb_enabled") == "0"
              and not P21.has_pending_adb_restore(c24.device_id, c24.cred.host),
              "升级/卸载中断遗留的关闭 ADB 补偿在重连后自动完成")
    finally:
        P21.connect_adb_with_retry = _orig_connect21
        P21.upgrade_agent_in_place = _orig_upgrade21
        P21.wait_tcp_port = _orig_wait21
        P21.set_adb_enabled_via_shell = _orig_shell21
        for _m in (mgr21, mgr22, mgr23, mgr24):
            if _m is not None:
                _m.close_all()
                for _s in list(_m.sessions.values()):
                    _m.remove_device(_s.key)
        for _ag in (c21, c22, c23, c24):
            if _ag is not None:
                _ag.close()

    # 22. 卸载显示器端 Agent（ADB 卸载 + 清理本机凭据 + 恢复 ADB + 界面状态）
    print("\n=== 22. 卸载显示器端 Agent ===")
    from core import provisioning as P22
    from PyQt6.QtWidgets import QDialog as _QD22, QMessageBox as _QMB22
    import ui.window as _W22

    _orig_un22 = P22.uninstall_agent_via_adb
    _orig_sh22 = P22.set_adb_enabled_via_shell
    c30 = c31 = c32 = c33 = None
    mgr30 = mgr31 = mgr32 = mgr33 = None
    try:
        # 22.1 在线且 ADB 关闭：临时开启 → 卸载 → 清凭据 → 经 ADB shell 恢复关闭
        c30 = MockAgent()
        c30.caps = {"jniRead": True, "versionCode": 13, "versionName": "2.0.1"}
        c30.settings["adb_enabled"] = "0"
        un30: list[tuple[str, str, str]] = []
        sh30: list[tuple[str, bool]] = []
        logs30: list[str] = []

        def _un30(host, package=P22.AGENT_PACKAGE, port=5555, **kw):
            un30.append((host, package, c30.settings.get("adb_enabled")))

        def _sh30(host, enabled, port=5555, **kw):
            sh30.append((host, enabled))
            c30.settings["adb_enabled"] = "1" if enabled else "0"
            return True

        P22.uninstall_agent_via_adb = _un30
        P22.set_adb_enabled_via_shell = _sh30
        mgr30 = DisplayManager(on_change=lambda k, s: None,
                               on_log=lambda lv, m: logs30.append(m),
                               agent_auto_upgrade=False)
        mgr30.sessions.clear()
        mgr30.primary_id = None
        s30 = mgr30.add_device(c30.cred)
        check(mgr30.connect_all() == {c30.device_id: True}, "卸载测试会话初始连接成功")
        ok30, detail30 = mgr30.uninstall_agent(s30.key)
        check(ok30, f"在线卸载 Agent 成功 ({detail30})")
        check(un30 == [(c30.cred.host, P22.AGENT_PACKAGE, "1")],
              "卸载前临时开启 ADB，并在 ADB 开启状态下执行卸载")
        check(sh30 == [(c30.cred.host, False)] and c30.settings.get("adb_enabled") == "0",
              "卸载完成后通过 ADB shell 恢复关闭网络调试")
        check(not P22.has_pending_adb_restore(c30.device_id, c30.cred.host),
              "卸载成功后清除待关闭 ADB 补偿记录")
        check(not mgr30.sessions and mgr30.primary_id is None,
              "卸载后移除本机会话与主显示器引用")
        check(all(d.device_id != c30.device_id for d in load_devices()),
              "卸载后清理本机配对凭据")
        check(any("已卸载显示器" in m for m in logs30), "卸载成功写入运行日志")

        # 22.2 卸载失败：保留会话/凭据，回滚恢复关闭 ADB 并清除补偿
        c31 = MockAgent()
        c31.caps = {"jniRead": True, "versionCode": 13, "versionName": "2.0.1"}
        c31.settings["adb_enabled"] = "0"
        sh31: list[tuple[str, bool]] = []

        def _un31(host, package=P22.AGENT_PACKAGE, port=5555, **kw):
            raise P22.ProvisionError("ADB 连接失败（模拟）")

        def _sh31(host, enabled, port=5555, **kw):
            sh31.append((host, enabled))
            return True

        P22.uninstall_agent_via_adb = _un31
        P22.set_adb_enabled_via_shell = _sh31
        mgr31 = DisplayManager(on_change=lambda k, s: None, on_log=lambda lv, m: None,
                               agent_auto_upgrade=False)
        mgr31.sessions.clear()
        mgr31.primary_id = None
        s31 = mgr31.add_device(c31.cred)
        mgr31.connect_all()
        ok31, detail31 = mgr31.uninstall_agent(s31.key)
        check(not ok31 and "ADB 连接失败" in detail31, "卸载失败返回错误说明")
        check(s31.connected and s31.key in mgr31.sessions
              and any(d.device_id == c31.device_id for d in load_devices()),
              "卸载失败时保留会话连接与本机配对凭据")
        check(c31.settings.get("adb_enabled") == "0" and not sh31,
              "卸载失败时经当前会话恢复关闭 ADB，无需回退 ADB shell")
        check(not P22.has_pending_adb_restore(c31.device_id, c31.cred.host),
              "卸载失败恢复 ADB 后清除补偿记录")

        # 22.3 ADB 原本已开启：不临时改动、不恢复
        c32 = MockAgent()
        c32.caps = {"jniRead": True, "versionCode": 13, "versionName": "2.0.1"}
        c32.settings["adb_enabled"] = "1"
        un32: list[str] = []
        sh32: list[tuple[str, bool]] = []

        def _un32(host, package=P22.AGENT_PACKAGE, port=5555, **kw):
            un32.append(c32.settings.get("adb_enabled"))

        def _sh32(host, enabled, port=5555, **kw):
            sh32.append((host, enabled))
            return True

        P22.uninstall_agent_via_adb = _un32
        P22.set_adb_enabled_via_shell = _sh32
        mgr32 = DisplayManager(on_change=lambda k, s: None, on_log=lambda lv, m: None,
                               agent_auto_upgrade=False)
        mgr32.sessions.clear()
        mgr32.primary_id = None
        s32 = mgr32.add_device(c32.cred)
        mgr32.connect_all()
        ok32, _ = mgr32.uninstall_agent(s32.key)
        check(ok32 and un32 == ["1"] and not sh32
              and not P22.has_pending_adb_restore(c32.device_id, c32.cred.host),
              "ADB 原本开启时卸载不修改也不恢复 adb_enabled")

        # 22.4 离线卸载：直接走 ADB，不触碰 adb_enabled
        c33 = MockAgent()
        c33.caps = {"jniRead": True, "versionCode": 13, "versionName": "2.0.1"}
        un33: list[str] = []

        def _un33(host, package=P22.AGENT_PACKAGE, port=5555, **kw):
            un33.append(host)

        P22.uninstall_agent_via_adb = _un33
        P22.set_adb_enabled_via_shell = _sh32
        mgr33 = DisplayManager(on_change=lambda k, s: None, on_log=lambda lv, m: None,
                               agent_auto_upgrade=False)
        mgr33.sessions.clear()
        mgr33.primary_id = None
        s33 = mgr33.add_device(c33.cred)
        ok33, _ = mgr33.uninstall_agent(s33.key)
        check(ok33 and un33 == [c33.cred.host] and not mgr33.sessions
              and all(d.device_id != c33.device_id for d in load_devices()),
              "未连接状态也可通过 ADB 卸载并清理凭据")

        # 22.5 升级进行中互斥
        mgr34 = DisplayManager(on_change=lambda k, s: None, on_log=lambda lv, m: None,
                               agent_auto_upgrade=False)
        s34 = mgr34.add_device(c31.cred)   # 复用 c31 凭据（已在线？）仅测试互斥，不真正连接
        with mgr34._lock:
            mgr34._upgrade_in_progress.add(s34.key)
        ok34, detail34 = mgr34.uninstall_agent(s34.key)
        check(not ok34 and "升级" in detail34, "Agent 升级进行中时拒绝卸载")
        with mgr34._lock:
            mgr34._upgrade_in_progress.discard(s34.key)
        mgr34.remove_device(s34.key)

        # 22.6 主窗口界面：版本/升级状态显示、按钮可用性与确认/后台/结果流程
        _prim_ui = win.manager.primary_session()
        _saved_caps_ui = dict(_prim_ui.client.server_caps)
        _o_confirm_ui = _W22.ConfirmDialog
        _o_warn_ui = _QMB22.warning
        _o_un_win = win.manager.uninstall_agent
        _confirm_calls: list[tuple] = []
        _un_calls_win: list[str] = []
        _un_result = [True, "已卸载显示器「测试」上的 Agent 并清理本机配对凭据"]
        _warns_ui: list[tuple] = []

        class _FakeConfirmUI:
            accept = True

            def __init__(self, title, message, confirm_text="确定", danger=False, parent=None):
                _confirm_calls.append((title, message, confirm_text, danger))

            def exec(self):
                return (_QD22.DialogCode.Accepted if _FakeConfirmUI.accept
                        else _QD22.DialogCode.Rejected)

        def _fake_un_win(k):
            _un_calls_win.append(k)
            return _un_result[0], _un_result[1]

        try:
            _W22.ConfirmDialog = _FakeConfirmUI
            _QMB22.warning = staticmethod(
                lambda *a, **k: (_warns_ui.append(a), _QMB22.StandardButton.Ok)[1])
            win.manager.uninstall_agent = _fake_un_win

            _prim_ui.client.server_caps["versionCode"] = 12
            _prim_ui.client.server_caps["versionName"] = "2.0.0"
            win._refresh_agent_info()
            check(win.info_agent_version.text() == "2.0.0 (12)",
                  f"设置页显示当前 Agent 版本 (text={win.info_agent_version.text()!r})")
            _prim_ui.client.server_caps.clear()
            win._refresh_agent_info()
            check(win.info_agent_version.text() == "未知版本",
                  "旧版 Agent 未上报 versionCode 时显示「未知版本」")

            win._on_agent_upgrade_state(_prim_ui.key, "upgrading", "2.0.1 (13)")
            check(win.info_agent_upgrade.text() == "升级中 → 2.0.1 (13)",
                  f"设置页显示升级中状态 (text={win.info_agent_upgrade.text()!r})")
            win._on_agent_upgrade_state(_prim_ui.key, "failed", "安装失败（模拟）")
            check(win.info_agent_upgrade.text().startswith("失败：安装失败"),
                  "设置页显示升级失败原因")
            win._on_agent_upgrade_state(_prim_ui.key, "succeeded", "2.0.1 (13)")
            check(win.info_agent_upgrade.text() == "已升级到 2.0.1 (13)",
                  "设置页显示已升级目标版本")

            check(win.btn_uninstall_agent.isEnabled(), "已配对显示器时卸载按钮可用")
            win._uninstall_busy = True
            win._refresh_agent_info()
            check(not win.btn_uninstall_agent.isEnabled(), "卸载进行中禁用卸载按钮防重入")
            win._uninstall_busy = False
            win._refresh_agent_info()

            _FakeConfirmUI.accept = False
            win._uninstall_agent()
            pump(app, 0.2)
            check(len(_confirm_calls) == 1 and not _un_calls_win and not win._uninstall_busy,
                  "取消确认对话框时不执行卸载")
            check(_confirm_calls[0][3] is True, "卸载确认使用危险操作样式")

            _FakeConfirmUI.accept = True
            win._uninstall_agent()
            _d22ui = time.monotonic() + 3.0
            while time.monotonic() < _d22ui and (not _un_calls_win or win._uninstall_busy):
                pump(app, 0.03)
            check(_un_calls_win == [_prim_ui.key] and not win._uninstall_busy,
                  "确认后在后台调用卸载并在完成后解锁界面")
            check(win.info_agent_upgrade.text() == "—"
                  and win._uninstall_busy is False,
                  "卸载完成后清空该设备的升级状态显示")

            _un_result[0], _un_result[1] = False, "ADB 连接失败（模拟）"
            win._uninstall_agent()
            _d22ui2 = time.monotonic() + 3.0
            while time.monotonic() < _d22ui2 and (not _warns_ui or win._uninstall_busy):
                pump(app, 0.03)
            check(bool(_warns_ui) and not win._uninstall_busy
                  and "卸载失败" in win.set_status.text(),
                  "卸载失败时弹窗告警、更新状态栏并解锁按钮")
        finally:
            win.manager.uninstall_agent = _o_un_win
            _W22.ConfirmDialog = _o_confirm_ui
            _QMB22.warning = _o_warn_ui
            _prim_ui.client.server_caps.clear()
            _prim_ui.client.server_caps.update(_saved_caps_ui)
            win._uninstall_busy = False
            win._agent_upgrade_states.pop(_prim_ui.key, None)
            win._refresh_agent_info()
    finally:
        P22.uninstall_agent_via_adb = _orig_un22
        P22.set_adb_enabled_via_shell = _orig_sh22
        for _m in (mgr30, mgr31, mgr32, mgr33):
            if _m is not None:
                _m.close_all()
                for _s in list(_m.sessions.values()):
                    _m.remove_device(_s.key)
        for _ag in (c30, c31, c32, c33):
            if _ag is not None:
                _ag.close()

    # 23. 主窗口 Esc 关闭快捷键
    print("\n=== 23. 主窗口 Esc 关闭快捷键 ===")
    from PyQt6.QtCore import Qt as _Qt23, QEvent as _QEvent23
    from PyQt6.QtGui import QKeyEvent as _QKeyEvent23
    from ui.window import escape_should_close as _esc23

    _E23 = _Qt23.Key.Key_Escape
    _NM23 = _Qt23.KeyboardModifier.NoModifier
    check(_esc23(key=_E23, modifiers=_NM23)
          and _esc23(key=_E23, modifiers=_Qt23.KeyboardModifier.KeypadModifier),
          "无修饰键 Esc（含数字小键盘修饰）允许关闭主窗口")
    check(all(not _esc23(key=_E23, modifiers=_m) for _m in (
              _Qt23.KeyboardModifier.ControlModifier, _Qt23.KeyboardModifier.AltModifier,
              _Qt23.KeyboardModifier.ShiftModifier, _Qt23.KeyboardModifier.MetaModifier)),
          "Ctrl/Alt/Shift/Meta + Esc 不触发关闭")
    check(not _esc23(key=_Qt23.Key.Key_Return, modifiers=_NM23),
          "非 Esc 按键不触发关闭")
    check(not _esc23(key=_E23, modifiers=_NM23, has_modal=True)
          and not _esc23(key=_E23, modifiers=_NM23, has_popup=True),
          "存在模态弹窗或弹出菜单时不关闭主窗口")
    check(not _esc23(key=_E23, modifiers=_NM23, is_editing_text=True)
          and not _esc23(key=_E23, modifiers=_NM23, is_recording_shortcut=True)
          and not _esc23(key=_E23, modifiers=_NM23, is_auto_repeat=True),
          "文本编辑、快捷键录制或按键连发时不关闭主窗口")

    _closed23: list[int] = []
    _o_fw23 = QApplication.focusWidget
    _o_modal23 = QApplication.activeModalWidget
    _o_popup23 = QApplication.activePopupWidget
    win.close = lambda *a, **k: _closed23.append(1)
    try:
        def _ev23(key=_E23, mod=_NM23, auto=False):
            return _QKeyEvent23(_QEvent23.Type.KeyPress, key, mod, "", auto)

        _e23 = _ev23()
        win.keyPressEvent(_e23)
        check(_closed23 == [1] and _e23.isAccepted(), "主窗口无修饰键 Esc 触发关闭")
        win.keyPressEvent(_ev23(mod=_Qt23.KeyboardModifier.ControlModifier))
        win.keyPressEvent(_ev23(mod=_Qt23.KeyboardModifier.ShiftModifier))
        win.keyPressEvent(_ev23(key=_Qt23.Key.Key_Return))
        win.keyPressEvent(_ev23(auto=True))
        check(len(_closed23) == 1, "带修饰键 / 非 Esc / 连发按键不关闭主窗口")
        QApplication.focusWidget = staticmethod(lambda: win.set_host)
        check(win._is_editing_text(), "焦点在地址输入框时识别为文本编辑")
        win.keyPressEvent(_ev23())
        check(len(_closed23) == 1, "文本编辑中 Esc 交给输入控件，不关闭主窗口")
        QApplication.focusWidget = staticmethod(lambda: None)
        QApplication.activeModalWidget = staticmethod(lambda: win)
        win.keyPressEvent(_ev23())
        QApplication.activeModalWidget = _o_modal23
        QApplication.activePopupWidget = staticmethod(lambda: win)
        win.keyPressEvent(_ev23())
        QApplication.activePopupWidget = _o_popup23
        check(len(_closed23) == 1, "模态弹窗 / 弹出菜单打开时 Esc 不关闭主窗口")
        win.keyPressEvent(_ev23())
        check(len(_closed23) == 2, "弹窗关闭后 Esc 恢复关闭主窗口")
    finally:
        win.__dict__.pop("close", None)
        QApplication.focusWidget = _o_fw23
        QApplication.activeModalWidget = _o_modal23
        QApplication.activePopupWidget = _o_popup23

    # 24. 单文件脱敏诊断日志导出
    print("\n=== 24. 单文件脱敏诊断日志导出 ===")
    from core import diagnostics as DIAG
    from core.version import APP_VERSION as _APP_VER24
    from datetime import datetime as _dt24, timedelta as _td24, timezone as _timezone24

    _tok24 = "ab" * 32          # 64 位十六进制 Token
    _dev24 = "cd" * 16          # 32 位十六进制 deviceId
    _raw24 = (
        f"token={_tok24} nonce=deadbeef proof:feedface password=hunter2 secret=s3cr3t\n"
        f'{{"token":"{_tok24}","deviceId":"{_dev24}"}}\n'
        "Authorization: Bearer top-secret-value\n"
    )
    _red24 = DIAG.LogRedactor.redact(_raw24)
    check(all(x not in _red24 for x in (
              _tok24, "deadbeef", "feedface", "hunter2", "s3cr3t", "top-secret-value")),
          "脱敏：Token / nonce / proof / password / secret / Bearer 值均被替换")
    check("token=<redacted>" in _red24 and "password=<redacted>" in _red24
          and "Authorization: Bearer <redacted>" in _red24
          and '"token":"<redacted>"' in _red24,
          "脱敏：保留键名，仅替换敏感值")
    _red3224 = DIAG.LogRedactor.redact(f"deviceId={_dev24} connected")
    check(_dev24 not in _red3224 and "deviceId=cdcdcdcd…" in _red3224
          and "connected" in _red3224,
          "32 位十六进制标识仅保留前 8 位 + 省略号")
    _home24 = str(Path.home())
    _path24 = (f"path={_home24}\\AppData\\Roaming\\GProCopilotWin\\logs\\a.log\n"
               "win=C:\\Users\\alice\\Desktop\\x.txt\n"
               "mac=/Users/bob/Library/Logs/runtime.log\n"
               "host=192.168.1.42 port=39876 model=G Pro 27U 2026")
    _redp24 = DIAG.LogRedactor.redact(_path24)
    check(_home24.lower() not in _redp24.lower()
          and "C:\\Users\\alice" not in _redp24 and "/Users/bob" not in _redp24,
          "脱敏：本机用户目录与 Windows / macOS 用户路径均被替换")
    check("C:\\Users\\<redacted>\\AppData" in _redp24
          and "C:\\Users\\<redacted>\\Desktop" in _redp24
          and "/Users/<redacted>/Library" in _redp24,
          "脱敏：保留目录层级结构，仅隐藏用户名")
    check(all(k in _redp24 for k in ("192.168.1.42", "39876", "G Pro 27U 2026")),
          "脱敏：保留 IP / 端口 / 显示器型号等排障信息")
    check(DIAG.LogRedactor.masked_identifier(_dev24) == "cdcdcdcd…"
          and DIAG.LogRedactor.masked_identifier("short") == "<redacted>"
          and DIAG.LogRedactor.masked_identifier("") == "",
          "标识掩码：正常 / 过短 / 空值")
    _once24 = DIAG.LogRedactor.redact(f"token={_tok24} {_home24}\\x {_dev24}")
    check(DIAG.LogRedactor.redact(_once24) == _once24, "脱敏幂等：重复导出不会破坏内容")
    _sum24 = DIAG.LogRedactor.summary(f"line1 token={_tok24}\nline2", max_length=20)
    check("\n" not in _sum24 and len(_sum24) <= 20 and _tok24 not in _sum24,
          "summary() 单行化、脱敏并截断前缀")
    _tail24 = DIAG.LogRedactor.tail(f"line1 token={_tok24}\nline2 😀😀", max_length=8)
    check("\n" not in _tail24 and len(_tail24) <= 8 and _tail24.endswith("😀"),
          "tail() 单行化、脱敏并按字符边界保留后缀")
    check(DIAG.LogRedactor.truncate_utf8("a😀b", 3) == "a"
          and len(DIAG.LogRedactor.truncate_utf8("😀😀", 8).encode("utf-8")) == 8,
          "UTF-8 字节截断不破坏多字节字符")

    _tz24 = _timezone24(_td24(hours=8))
    _fixed24 = _dt24(2026, 12, 23, 12, 26, 40, tzinfo=_tz24).timestamp()
    _snap24 = DIAG.LogExportSnapshot(
        exported_at=_fixed24, app_version=_APP_VER24, app_build="1",
        run_id="0123abcd", app_started_at=_fixed24 - 3600,
        app_path=f"{_home24}\\GProCopilotWin.exe",
        os_version="Windows-11", architecture="AMD64", model="Intel64",
        saved_monitor_host="192.168.1.42", saved_monitor_port=39876,
        saved_monitor_model="G Pro 27U 2026", saved_device_id=_dev24,
        agent_version_code=12, agent_version_name="2.0.0",
        agent_capability_summary="jniRead", bundled_agent_version_code=13,
        agent_upgrade_state="idle", agent_uninstall_state="idle",
        connection_status="已连接", reconnect_attempt=2,
        pending_adb_restore=False,
        last_failure_detail=f"token={_tok24} {_home24}\\secret",
        autostart_status="已开启", sync_enabled=True, restore_on_connect=False,
        screen_off_auto_wake=True, screen_off_auto_minutes=10, theme="system",
        logger_lines=42, logger_disk_bytes=2048)
    _rt24_lines = ["[00:00:00] [info] 普通信息"]
    for _i24 in range(35):
        _lvl24 = "warn" if _i24 % 2 == 0 else "error"
        _rt24_lines.append(f"[00:00:{_i24:02d}] [{_lvl24}] 事件 {_i24}")
    _rt24_lines.append(f"[00:01:00] [info] 尾部 token={_tok24} deviceId={_dev24}")
    _rt24 = "\n".join(_rt24_lines) + "\n"
    _rep24 = DIAG.LogExportBuilder.build(_snap24, _rt24, tz=_tz24)
    check(_rep24.startswith("=== GPro Copilot Log Report ===\nExportedAt: ")
          and "\n=== Environment ===\n" in _rep24
          and "\n=== Recent Warnings & Errors (Latest 30) ===\n" in _rep24
          and "\n=== Runtime Log ===\n" in _rep24,
          "报告为报告头 / 环境 / 最近告警 / 运行日志三段式结构")
    check("ExportedAt: 2026-12-23T12:26:40+08:00" in _rep24,
          "报告时间带本地时区偏移")
    _env24 = _rep24.split("=== Environment ===\n", 1)[1].split(
        "\n=== Recent Warnings & Errors (Latest 30) ===\n", 1)[0]
    check(all(p in _env24 for p in (
              "App: ", "System: Windows-11 | AMD64 | Intel64", "Monitor: ",
              "Agent: version=12", "Connection: status=已连接", "LastFailure: ",
              "Preferences: autostart=已开启", "Logger: lines=42 | diskBytes=2048")),
          "环境段包含 App / System / Monitor / Agent / Connection / LastFailure / Preferences / Logger")
    check("deviceId=cdcdcdcd…" in _env24 and "runId=0123abcd" in _env24
          and "uptime=3600s" in _env24 and "reconnectAttempt=2" in _env24,
          "环境段包含 deviceId 掩码 / runId / uptime / reconnectAttempt")
    _recent24 = _rep24.split("=== Recent Warnings & Errors (Latest 30) ===\n", 1)[1].split(
        "\n=== Runtime Log ===\n", 1)[0]
    _recent_lines24 = _recent24.splitlines()
    check(len(_recent_lines24) == 30 and "事件 5" in _recent_lines24[0]
          and "事件 34" in _recent_lines24[-1] and "普通信息" not in _recent24,
          "最近告警段仅保留最后 30 条 WARN/ERROR（含小写级别）")
    check(_tok24 not in _rep24 and _home24 not in _rep24
          and "hunter2" not in _rep24 and _dev24 not in _rep24,
          "整份报告最终出口统一脱敏（含环境段与运行日志）")
    check(_rep24.endswith("\n")
          and "尾部 token=<redacted> deviceId=cdcdcdcd…" in _rep24,
          "运行日志段完整保留并对行内敏感值脱敏")

    _out24 = TMP_HOME / "report" / "diag-report.txt"
    DIAG.LogExportBuilder.write(f"raw token={_tok24} {_home24}\\x\n", _out24)
    _out_txt24 = _out24.read_text(encoding="utf-8") if _out24.exists() else ""
    check(_out24.exists() and _tok24 not in _out_txt24
          and _home24 not in _out_txt24,
          "write() 对原始文本兜底脱敏并写入文件")
    check(not _out24.with_name(_out24.name + ".tmp").exists(),
          "原子写入后不残留 .tmp 文件")
    DIAG.LogExportBuilder.write_report(_snap24, _rt24, _out24, tz=_tz24)
    check(_out24.read_text(encoding="utf-8").startswith("=== GPro Copilot Log Report ==="),
          "write_report() 落盘完整诊断报告")

    _snap_ui24 = DIAG.collect_snapshot(
        win.manager, upgrade_states=win._agent_upgrade_states, logger=LOGGER)
    _prim24 = win.manager.primary_session()
    check(_snap_ui24.app_version == _APP_VER24 and _snap_ui24.os_version != "unknown"
          and _snap_ui24.saved_monitor_host == _prim24.cred.host
          and _snap_ui24.saved_device_id == _prim24.cred.device_id
          and _snap_ui24.agent_version_code == _prim24.client.agent_version_code
          and _snap_ui24.logger_lines > 0 and _snap_ui24.agent_upgrade_state == "idle",
          "collect_snapshot() 采集版本 / 系统 / 当前显示器 / Agent / 日志统计")

    from PyQt6.QtWidgets import QFileDialog as _QFD24, QMessageBox as _QMB24
    _o_save24 = _QFD24.getSaveFileName
    _o_warn24 = _QMB24.warning
    _out_ui24 = TMP_HOME / "ui-export-report.txt"
    _QFD24.getSaveFileName = staticmethod(
        lambda *a, **k: (str(_out_ui24), "文本文件 (*.txt)"))
    _QMB24.warning = staticmethod(lambda *a, **k: _QMB24.StandardButton.Ok)
    try:
        win.log("info", f"敏感测试 token={_tok24} deviceId={_dev24} {_home24}\\secret.txt")
        win._export_log()
    finally:
        _QFD24.getSaveFileName = _o_save24
        _QMB24.warning = _o_warn24
    _txt24 = _out_ui24.read_text(encoding="utf-8") if _out_ui24.exists() else ""
    check(_out_ui24.exists() and _txt24.startswith("=== GPro Copilot Log Report ===")
          and "=== Environment ===" in _txt24
          and "=== Recent Warnings & Errors (Latest 30) ===" in _txt24
          and "=== Runtime Log ===" in _txt24,
          "设置页「导出日志…」生成三段式单文件诊断报告")
    check(_tok24 not in _txt24 and _dev24 not in _txt24 and _home24 not in _txt24
          and "敏感测试" in _txt24,
          "界面导出报告对日志中的 Token / deviceId / 用户目录脱敏")
    check("已导出" in win.set_status.text(),
          f"导出成功更新状态栏 (text={win.set_status.text()!r})")

    # 25. 连接加固：结构化错误 / 退避抖动 / 休眠唤醒探活 / 非重试错误停止重连
    print("\n=== 25. 连接加固：结构化错误 / 退避抖动 / 休眠唤醒探活 ===")
    from core.errors import (
        classify_error as _cls25, STAGE_TCP_CONNECT as _TC25, STAGE_HELLO as _HL25,
        STAGE_AUTH as _AU25, STAGE_REQUEST as _RQ25, STAGE_IDLE as _ID25)
    from core.protocol import (
        AgentClient as _AC25, RequestTimeout as _RT25, AuthenticationFailed as _AF25,
        DeviceIdentityChanged as _DIC25, HandshakeTimeout as _HT25, ConnectionClosed as _CC25,
        ProtocolError as _PE25, RequestRejected as _RR25)

    _d_ref = _cls25(ConnectionRefusedError(10061, "refused"), _TC25)
    check(_d_ref.category == "refused" and _d_ref.stage == "tcpConnect"
          and _d_ref.retryable and _d_ref.log_summary.startswith(
              "category=refused stage=tcpConnect"),
          "错误分类：TCP 连接被拒 → refused / tcpConnect / 可重试")
    check(_cls25(TimeoutError("timed out"), _TC25).category == "connectTimeout"
          and _cls25(TimeoutError("timed out"), _HL25).category == "handshakeTimeout"
          and _cls25(TimeoutError("timed out"), _AU25).category == "handshakeTimeout"
          and _cls25(TimeoutError("timed out"), _RQ25).category == "requestTimeout",
          "错误分类：不同阶段超时 → connectTimeout / handshakeTimeout / requestTimeout")
    check(_cls25(_AF25("显示器端拒绝了配对令牌")).category == "authFailed"
          and not _cls25(_AF25("显示器端拒绝了配对令牌")).retryable
          and _cls25(_AF25("显示器端 Agent 尚未配对")).category == "serverUnpaired"
          and not _cls25(_AF25("显示器端 Agent 尚未配对")).retryable,
          "错误分类：令牌被拒 → authFailed；未配对 → serverUnpaired，均不可自动重试")
    check(_cls25(_DIC25("显示器身份与已保存凭据不一致")).category == "identityChanged"
          and not _cls25(_DIC25("x")).retryable,
          "错误分类：显示器身份变化 → identityChanged 且不可重试")
    check(_cls25(PermissionError("denied"), _TC25).category == "permissionDenied"
          and not _cls25(PermissionError("denied"), _TC25).retryable,
          "错误分类：权限被拒 → permissionDenied 且不可重试")

    class _WsaNetUnreach25(OSError):
        winerror = 10051

    class _WsaHostUnreach25(OSError):
        winerror = 10065

    check(_cls25(_WsaNetUnreach25("net unreachable"), _TC25).category == "noRoute"
          and _cls25(_WsaHostUnreach25("host unreachable"), _TC25).category == "unreachable"
          and _cls25(OSError(0, "reset"), _ID25).category in ("other", "connectionClosed", "unreachable"),
          "错误分类：WSAENETUNREACH → noRoute；WSAEHOSTUNREACH → unreachable")
    check(_cls25(_RT25("命令 ping 超时")).category == "requestTimeout"
          and _cls25(_RT25("命令 ping 超时")).stage == "request"
          and _cls25(_RT25("命令 ping 超时")).retryable,
          "错误分类：请求超时 → requestTimeout / request / 可重试")
    check(_cls25(_RR25("unsupported light mode")).category == "requestRejected"
          and not _cls25(_RR25("x")).retryable
          and _cls25(_CC25("显示器端已断开连接")).category == "connectionClosed"
          and _cls25(_PE25("响应不是合法 JSON")).category == "malformedResponse"
          and _cls25(_PE25("响应不是合法 JSON")).retryable,
          "错误分类：请求被拒不可重试；连接关闭 / 非法响应可重试")
    _tok25 = "ab" * 32
    _sum25 = _cls25(_CC25(f"closed token={_tok25}")).log_summary
    check(_tok25 not in _sum25 and "category=connectionClosed" in _sum25
          and "retryable=true" in _sum25 and "\n" not in _sum25,
          "结构化错误摘要单行且自动脱敏 Token")
    check("重新配对" in _cls25(_AF25("显示器端拒绝了配对令牌")).user_message
          and "休眠" in _cls25(TimeoutError("x"), _TC25).user_message,
          "错误分类提供面向用户的中文说明")

    # 25.1 协议层按真实失败阶段生成结构化诊断
    _srv_probe25 = socket.socket()
    _srv_probe25.bind(("127.0.0.1", 0))
    _free_port25 = _srv_probe25.getsockname()[1]
    _srv_probe25.close()
    _cli25a = _AC25("127.0.0.1", "aa" * 16, _tok25, port=_free_port25, handshake_timeout=0.5)
    try:
        _cli25a.connect()
        _refused25 = False
    except Exception:
        _refused25 = True
    check(_refused25 and _cli25a.last_failure_detail is not None
          and _cli25a.last_failure_detail.category in ("refused", "connectTimeout")
          and _cli25a.last_failure_detail.stage == "tcpConnect",
          f"协议层：连接未监听端口 → refused / connectTimeout · tcpConnect "
          f"({_cli25a.last_failure_detail})")

    # 服务器接受连接但不发 hello → 握手（hello 阶段）超时
    _srv_hs25 = socket.socket()
    _srv_hs25.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    _srv_hs25.bind(("127.0.0.1", 0))
    _srv_hs25.listen(1)
    _hs_port25 = _srv_hs25.getsockname()[1]
    _hs_conns25 = []
    def _hs_serve25():
        try:
            _srv_hs25.settimeout(3)
            _c, _ = _srv_hs25.accept()
            _hs_conns25.append(_c)
            time.sleep(1.0)
        except Exception:
            pass
        finally:
            try:
                _srv_hs25.close()
            except OSError:
                pass
    threading.Thread(target=_hs_serve25, daemon=True).start()
    _cli25b = _AC25("127.0.0.1", "ab" * 16, _tok25, port=_hs_port25, handshake_timeout=0.3)
    try:
        _cli25b.connect()
        _hs_failed25 = False
    except Exception:
        _hs_failed25 = True
    check(_hs_failed25 and _cli25b.last_failure_detail is not None
          and _cli25b.last_failure_detail.category == "handshakeTimeout"
          and _cli25b.last_failure_detail.stage == "hello",
          "协议层：服务端不发送 hello → handshakeTimeout / hello")
    for _c in _hs_conns25:
        try:
            _c.close()
        except OSError:
            pass

    # 认证被拒 / 未配对 / 身份变化 / 握手超时阶段分类
    def _run_hello_script25(dev_id, hello_obj, reply_mode=None, hold=0.0):
        srv = socket.socket()
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]

        def serve():
            try:
                srv.settimeout(3)
                conn, _ = srv.accept()
                try:
                    conn.settimeout(2)
                    if hello_obj is not None:
                        conn.sendall((json.dumps(hello_obj, separators=(",", ":")) + "\n").encode())
                    if reply_mode is not None:
                        buf = b""
                        while b"\n" not in buf:
                            chunk = conn.recv(4096)
                            if not chunk:
                                break
                            buf += chunk
                        if reply_mode == "ok":
                            conn.sendall(b'{"t":"auth","ok":true}\n')
                        elif reply_mode == "reject":
                            conn.sendall(b'{"t":"auth","ok":false}\n')
                    if hold:
                        time.sleep(hold)
                finally:
                    conn.close()
            except Exception:
                pass
            finally:
                try:
                    srv.close()
                except OSError:
                    pass
        threading.Thread(target=serve, daemon=True).start()
        return port

    _dev25 = "ef" * 16
    _nonce25 = "12" * 32
    _p_rej25 = _run_hello_script25(
        _dev25, {"t": "hello", "v": 3, "deviceId": _dev25, "nonce": _nonce25, "caps": {}}, "reject")
    _cli25c = _AC25("127.0.0.1", _dev25, "cd" * 32, port=_p_rej25, handshake_timeout=1.0)
    try:
        _cli25c.connect()
        _rej25 = False
    except _AF25:
        _rej25 = True
    except Exception:
        _rej25 = False
    check(_rej25 and _cli25c.last_failure_detail is not None
          and _cli25c.last_failure_detail.category == "authFailed"
          and _cli25c.last_failure_detail.stage == "auth"
          and not _cli25c.last_failure_detail.retryable,
          "协议层：auth 被拒 → authFailed / auth / 不可重试")

    _p_unp25 = _run_hello_script25(_dev25, {"error": "unpaired"})
    _cli25d = _AC25("127.0.0.1", _dev25, "cd" * 32, port=_p_unp25, handshake_timeout=1.0)
    try:
        _cli25d.connect()
        _unp25 = False
    except _AF25:
        _unp25 = True
    except Exception:
        _unp25 = False
    check(_unp25 and _cli25d.last_failure_detail is not None
          and _cli25d.last_failure_detail.category == "serverUnpaired"
          and not _cli25d.last_failure_detail.retryable,
          "协议层：显示器端未配对 → serverUnpaired / 不可重试")

    _p_id25 = _run_hello_script25(
        _dev25, {"t": "hello", "v": 3, "deviceId": "99" * 16, "nonce": _nonce25, "caps": {}})
    _cli25e = _AC25("127.0.0.1", _dev25, "cd" * 32, port=_p_id25, handshake_timeout=1.0)
    try:
        _cli25e.connect()
        _idc25 = False
    except _DIC25:
        _idc25 = True
    except Exception:
        _idc25 = False
    check(_idc25 and _cli25e.last_failure_detail is not None
          and _cli25e.last_failure_detail.category == "identityChanged"
          and _cli25e.last_failure_detail.stage == "hello"
          and not _cli25e.last_failure_detail.retryable,
          "协议层：deviceId 不一致 → identityChanged / hello / 不可重试")

    # 25.2 退避基线 + ±10% 抖动
    _orig_backoff25 = DisplayManager.RECONNECT_BACKOFF
    _mgr_j25 = None
    _mgr_r25 = None
    _mgr_w25 = None
    _c25 = None
    try:
        _mgr_j25 = DisplayManager(on_change=lambda k, s: None, on_log=lambda lv, m: None,
                                  agent_auto_upgrade=False)
        check(tuple(DisplayManager.RECONNECT_BACKOFF) == (3.0, 8.0, 20.0, 60.0, 120.0),
              "重连退避基线对齐上游 3 / 8 / 20 / 60 / 120 秒")
        _samp25 = [_mgr_j25.reconnect_delay(0) for _ in range(80)]
        check(all(3.0 * 0.9 <= s <= 3.0 * 1.1 for s in _samp25)
              and len({round(s, 4) for s in _samp25}) > 5,
              "退避等待叠加 ±10% 随机抖动且不越界")
        check(all(120.0 * 0.9 <= _mgr_j25.reconnect_delay(i) <= 120.0 * 1.1
                  for i in (4, 9, 50)),
              "超过封顶次数后退避保持 120 秒封顶（含抖动）")

        # 25.3 非重试错误（authFailed）停止自动重连
        _p_rej_m25 = _run_hello_script25(
            _dev25, {"t": "hello", "v": 3, "deviceId": _dev25, "nonce": _nonce25, "caps": {}},
            "reject", hold=0.5)
        _rlogs25: list[str] = []
        _rstat25: list[str] = []
        _mgr_r25 = DisplayManager(
            on_change=lambda k, s: None,
            on_log=lambda lv, m: _rlogs25.append(m),
            on_status=_rstat25.append,
            agent_auto_upgrade=False)
        _mgr_r25.sessions.clear()
        _mgr_r25.primary_id = None
        _cred25 = AgentCredentials(host="127.0.0.1", device_id=_dev25,
                                   token="cd" * 32, port=_p_rej_m25,
                                   device_model="Mock G Pro 27U", alias="坏凭据显示器")
        _s_r25 = _mgr_r25.add_device(_cred25)
        _ok_r25 = _mgr_r25.connect_one(_s_r25.key)
        time.sleep(0.5)
        check(not _ok_r25 and not _s_r25.want_connected and not _s_r25.connected,
              "认证被拒后停止自动重连（不进入后台重试）")
        check(_s_r25.last_error_detail is not None
              and _s_r25.last_error_detail.category == "authFailed"
              and _s_r25.status.startswith("无法自动重连"),
              "认证被拒后会话保留结构化错误与不可重连状态")
        check(_s_r25.key not in _mgr_r25._reconnect_stop
              and any("category=authFailed" in m for m in _rlogs25)
              and any("无法自动重连" in m and "重新配对" in m for m in _rstat25),
              "非重试错误写入诊断日志与状态提示，不再调度重连线程")
        _mgr_r25.remove_device(_s_r25.key)

        # 25.4 休眠唤醒：健康探活成功；僵死连接拆掉重建；待重连会话立即尝试
        DisplayManager.RECONNECT_BACKOFF = (0.15, 0.2, 0.25, 0.3, 0.3)
        _c25 = MockAgent()
        _c25.caps = {"jniRead": True, "versionCode": 13, "versionName": "2.0.1"}
        _wlogs25: list[str] = []
        _mgr_w25 = DisplayManager(
            on_change=lambda k, s: None,
            on_log=lambda lv, m: _wlogs25.append(m),
            agent_auto_upgrade=False)
        _mgr_w25.sessions.clear()
        _mgr_w25.primary_id = None
        _s_w25 = _mgr_w25.add_device(_c25.cred)
        check(_mgr_w25.connect_all() == {_c25.device_id: True}, "唤醒探活测试会话初始连接成功")
        _cli_w25 = _s_w25.client
        _mgr_w25.handle_system_wake(timeout=1.0)
        _dw25 = time.monotonic() + 2.0
        while time.monotonic() < _dw25 and not any("探活正常" in m for m in _wlogs25):
            time.sleep(0.03)
        check(any("系统唤醒：探活 1 条已连接会话" in m for m in _wlogs25)
              and any("探活正常" in m for m in _wlogs25)
              and _s_w25.connected and _s_w25.client is _cli_w25
              and _mgr_w25.last_wake_at is not None,
              "唤醒后对健康连接 ping 探活成功且不断开连接")

        # 僵死连接：显示器端不回应 ping → 探活超时 → 拆掉旧连接并自动重连
        _c25.drop_ping = True
        _mgr_w25.handle_system_wake(timeout=0.25)
        _dw25 = time.monotonic() + 3.0
        while time.monotonic() < _dw25 and not any("探活失败" in m for m in _wlogs25):
            time.sleep(0.03)
        check(any("探活失败" in m and "category=requestTimeout" in m for m in _wlogs25),
              "僵死后唤醒：ping 超时归类 requestTimeout 并记录探活失败")
        _dw25 = time.monotonic() + 5.0
        while time.monotonic() < _dw25 and not (
                _s_w25.connected and _s_w25.client is not _cli_w25):
            time.sleep(0.05)
        check(_s_w25.connected and _s_w25.client is not _cli_w25
              and _s_w25.last_error_detail is None,
              "僵死连接被拆除后自动重建会话")
        _c25.drop_ping = False

        # 已断开、正在退避等待的会话：唤醒后跳过等待立即重连
        DisplayManager.RECONNECT_BACKOFF = (5.0, 8.0, 20.0, 60.0, 120.0)
        _wlogs25.clear()
        _c25.drop_clients()
        _dw25 = time.monotonic() + 3.0
        while time.monotonic() < _dw25 and (_s_w25.connected or not _s_w25.last_error_detail):
            pump(app, 0.03)
        check(not _s_w25.connected and any("连接中断诊断" in m for m in _wlogs25),
              "物理断开后记录连接中断诊断并进入退避等待")
        _t0_25 = time.monotonic()
        _mgr_w25.handle_system_wake(timeout=0.3)
        _dw25 = time.monotonic() + 3.0
        while time.monotonic() < _dw25 and not _s_w25.connected:
            time.sleep(0.03)
        check(_s_w25.connected and (time.monotonic() - _t0_25) < 2.5
              and any("立即重连 1 条待连接会话" in m for m in _wlogs25),
              "休眠唤醒跳过退避等待，立即重连待连接会话 (<2.5s)")

        # Windows 电源广播映射与主窗口处理
        from ui.window import power_broadcast_action as _pba25
        check(_pba25(0x0004) == "suspend" and _pba25(0x0007) == "resume"
              and _pba25(0x0011) == "resume" and _pba25(0x0012) == "resume"
              and _pba25(0x1234) is None,
              "WM_POWERBROADCAST 子类型映射：suspend / resume / 忽略其它")
        _calls25: list[str] = []
        _o_sleep25 = win.manager.note_system_sleep
        _o_wake25 = win.manager.handle_system_wake
        win.manager.note_system_sleep = lambda: _calls25.append("sleep")
        win.manager.handle_system_wake = lambda *a, **k: _calls25.append("wake")
        try:
            win._handle_power_broadcast(0x0004)
            check(_calls25 == ["sleep"], "主窗口收到挂起广播 → 记录休眠时间")
            win._handle_power_broadcast(0x0012)
            pump(app, 0.2)
            check(_calls25 == ["sleep", "wake"], "主窗口收到恢复广播 → 触发唤醒探活")
            win._handle_power_broadcast(0x9999)
            pump(app, 0.1)
            check(_calls25 == ["sleep", "wake"], "无关电源广播不触发探活")
            # 原生事件入口：PyQt6 下不可调用 super().nativeEvent()（会导致 QtCore 崩溃），
            # 未处理消息直接返回 (False, 0)，命中电源广播时转交 _handle_power_broadcast。
            import ctypes
            from ctypes import wintypes
            from PyQt6 import sip
            from PyQt6.QtCore import QByteArray
            _msg25 = wintypes.MSG()
            _msg25.message = 0x0218
            _msg25.wParam = 0x0004
            _ret25 = win.nativeEvent(
                QByteArray(b"windows_generic_MSG"),
                sip.voidptr(ctypes.addressof(_msg25)),
            )
            pump(app, 0.2)
            check(tuple(_ret25) == (False, 0), "nativeEvent 命中电源广播仍返回 (False, 0)")
            check(_calls25 == ["sleep", "wake", "sleep"], "nativeEvent 电源广播转交休眠处理")
            check(
                win.nativeEvent(QByteArray(b"other_event"), None) == (False, 0),
                "nativeEvent 无关／空消息安全返回 (False, 0)",
            )
        finally:
            win.manager.note_system_sleep = _o_sleep25
            win.manager.handle_system_wake = _o_wake25
    finally:
        DisplayManager.RECONNECT_BACKOFF = _orig_backoff25
        for _m25 in (_mgr_j25, _mgr_r25, _mgr_w25):
            if _m25 is not None:
                _m25.close_all()
                for _s25 in list(_m25.sessions.values()):
                    _m25.remove_device(_s25.key)
        if _c25 is not None:
            _c25.close()

    # 26. 前台为管理员权限应用（游戏）时 Raw Input 受 UIPI 限制 → 系统输入时间兜底
    import ui.window as _W26
    from ui import raw_input as _RI26
    _own_il26 = _RI26._token_integrity_rid(os.getpid())
    check(isinstance(_own_il26, int) and _own_il26 >= 0x1000,
          "可读取当前进程令牌完整性级别")
    _fg_probe26 = _RI26.foreground_blocks_raw_input()
    check(isinstance(_fg_probe26, tuple) and len(_fg_probe26) == 2
          and isinstance(_fg_probe26[0], bool) and isinstance(_fg_probe26[1], str),
          "前台受限检测返回 (是否受限, 说明)")
    _tick26 = [5000]
    _blocked26 = [True]
    _fb_calls26: list[int] = []
    _logs26: list[str] = []
    _so_calls26: list[tuple[str, bool]] = []
    _o_fg26 = _W26.foreground_blocks_raw_input
    _o_tick26 = SCOFF.last_input_tick
    _o_find26 = SCOFF.find_mtk_tool_jar
    _o_set26 = SCOFF.set_screen_off
    _o_log26 = win.log
    _o_avail26 = win._input_watcher.available
    _o_minutes26 = win._screen_off_auto_minutes
    _o_lastin26 = win._last_local_input_at
    _o_wake26 = win._screen_off_auto_wake
    _o_await26 = win._auto_off_await_connect

    def _fake_fg26():
        _fb_calls26.append(1)
        return (_blocked26[0], "pid=51724 siyou_client.exe" if _blocked26[0] else "")

    def _fake_set26(host, off, *, runner=None, jar=None):
        _so_calls26.append((host, bool(off)))
        return True, ("面板已关闭（仅关画面）" if off else "面板已点亮")

    def _wait26(cond, timeout=3.0):
        _d = time.monotonic() + timeout
        while time.monotonic() < _d and not cond():
            pump(app, 0.05)

    try:
        _W26.foreground_blocks_raw_input = _fake_fg26
        SCOFF.last_input_tick = lambda: _tick26[0]
        SCOFF.find_mtk_tool_jar = lambda: "MtkDirectTool.jar"
        SCOFF.set_screen_off = _fake_set26
        win.log = lambda lv, m: (_logs26.append(m), _o_log26(lv, m))[1]
        win._input_watcher.available = True
        win._set_screen_off_auto_wake(True)
        win._set_screen_off_state(False)
        win._screen_off_auto_minutes = 10
        win._auto_off_await_connect = False
        # 首次检测：只记录当前系统输入 tick 作为基线，不冒充新输入
        win._last_local_input_at = time.monotonic() - 300
        win._check_auto_screen_off()
        check(win._fallback_input_tick == 5000 and _fb_calls26
              and time.monotonic() - win._last_local_input_at >= 290,
              "管理员权限前台：首次检测只记录系统输入基线，不误判为新输入")
        # 模拟全屏游戏中（游戏以管理员权限运行）：系统输入 tick 持续前进 → 重置计时
        win._last_local_input_at = time.monotonic() - 11 * 60
        _tick26[0] = 6500
        win._check_auto_screen_off()
        pump(app, 0.05)
        check(time.monotonic() - win._last_local_input_at < 2.0
              and not win._screen_off and not _so_calls26,
              "全屏游戏（管理员权限前台）操作键鼠时重置自动熄屏计时，不会误熄屏")
        check(any("Raw Input 受系统限制" in m and "siyou_client.exe" in m for m in _logs26),
              "管理员权限前台触发兜底时记录一次原因日志")
        # 继续操作：不重复刷日志，仍重置计时
        _tick26[0] = 7000
        win._last_local_input_at = time.monotonic() - 11 * 60
        win._check_auto_screen_off()
        check(sum(1 for m in _logs26 if "Raw Input 受系统限制" in m) == 1
              and time.monotonic() - win._last_local_input_at < 2.0,
              "管理员权限前台兜底日志只记录一次且持续重置计时")
        # 若已经处于仅关画面：管理员权限前台下的键鼠输入也能自动点亮
        win._set_screen_off_state(True)
        win._screen_off_activated_at = time.monotonic() - 5.0
        _tick26[0] = 8000
        win._check_auto_screen_off()
        _wait26(lambda: not win._screen_off and not win._screen_off_busy)
        check(not win._screen_off and _so_calls26
              and _so_calls26[-1][1] is False
              and any("自动点亮" in m for m in _logs26),
              "仅关画面期间管理员权限前台有键鼠输入时自动点亮")
        # 离开管理员权限前台：恢复 Raw Input 判定，兜底状态清零
        _blocked26[0] = False
        win._last_local_input_at = time.monotonic() - 300
        _tick26[0] = 9000
        win._check_auto_screen_off()
        check(win._fallback_input_tick is None
              and not win._elevated_fallback_logged
              and time.monotonic() - win._last_local_input_at >= 290,
              "回到普通前台应用后恢复 Raw Input 判定，不再用系统 tick 重置计时")
        # 再次进入管理员权限前台：重新建立基线，不把旧 tick 当输入
        _blocked26[0] = True
        _tick26[0] = 10000
        win._check_auto_screen_off()
        check(win._fallback_input_tick == 10000
              and time.monotonic() - win._last_local_input_at >= 290,
              "重新进入管理员权限前台时重建输入基线")
    finally:
        _W26.foreground_blocks_raw_input = _o_fg26
        SCOFF.last_input_tick = _o_tick26
        SCOFF.find_mtk_tool_jar = _o_find26
        SCOFF.set_screen_off = _o_set26
        win.log = _o_log26
        win._input_watcher.available = _o_avail26
        win._set_screen_off_state(False)
        win._set_screen_off_auto_wake(_o_wake26)
        win._screen_off_auto_minutes = _o_minutes26
        win._last_local_input_at = _o_lastin26
        win._auto_off_await_connect = _o_await26
        win._fallback_input_tick = None
        win._elevated_fallback_logged = False

    print("\n=== 27. 色域 JNI 写入 / 重连保持手动调整 / 远程会话冻结配置·关屏·退出恢复 ===")
    import ui.window as _W27
    from ui import raw_input as _RI27
    _o_remote27 = _W27.is_remote_session
    _o_remactive27 = _W27.remote_session_active
    _o_remdisc27 = _W27.remote_session_disconnected
    _o_connstate27 = _W27.session_connect_state
    _HDR27 = AUTO.WIN_HDR
    _o_blocks27 = _HDR27.session_blocks_hdr_switch
    _o_find27 = SCOFF.find_mtk_tool_jar
    _o_set27 = SCOFF.set_screen_off
    _o_tickfn27 = SCOFF.last_input_tick
    _o_log27 = win.log
    _o_minutes27 = win._screen_off_auto_minutes
    _o_lastin27 = win._last_local_input_at
    _o_wake27 = win._screen_off_auto_wake
    _o_await27 = win._auto_off_await_connect
    _ctrl27 = mgr.primary_session().controller
    _t27 = a if _ctrl27.client.device_id == a.device_id else b
    _calls27: list[tuple[str, bool]] = []
    _logs27: list[str] = []
    _eng27 = None

    def _fake_set27(host, off, *, runner=None, jar=None):
        _calls27.append((host, bool(off)))
        return True, ("面板已关闭（仅关画面）" if off else "面板已点亮")

    try:
        # 27.1 预设里的色域等 JNI 字段必须同时写 JNI，避免只写 Settings 回读仍停在旧值
        _ctrl27.snapshot.signal_is_hdr = False
        _t27.is_hdr = False
        _t27.settings["tv_picture_advanced_video_color_space"] = "0"
        _t27.settings["tv_picture_video_color_space"] = "0"
        _t27.jni["g_video__vid_gamut_mapping_mode"] = 0
        _t27.clear()
        _ctrl27.refresh("overview", wait=True)
        check(_ctrl27.snapshot.color_space == 0, "色域回读初始为自动")
        _mism27 = _ctrl27.apply_config({"color_space": 6}, name="色域写入测试")
        _jni_gamut27 = [p.get("value") for c, p in _t27.commands
                        if c == "jni.set" and p.get("key") == "g_video__vid_gamut_mapping_mode"]
        _set_gamut27 = [str(p.get("value")) for c, p in _t27.commands
                        if c == "setting.set"
                        and p.get("key") == "tv_picture_advanced_video_color_space"]
        check(_jni_gamut27 == [6] and _set_gamut27 == ["6"] and not _mism27
              and _ctrl27.snapshot.color_space == 6,
              "预设写入色域 DCI-P3 同时写 JNI 与 Settings，回读一致不再误报未对齐")
        _t27.clear()
        _ctrl27.set_picture_field("contrast", 47, ["picture_contrast"])
        _ctrl27.set_picture_field("response_time", 1, ["picture_response_time"])
        _has_jni_contrast27 = any(c == "jni.set" and p.get("key") == "g_video__clr_contrast"
                                  for c, p in _t27.commands)
        _has_jni_resp27 = any(c == "jni.set" and p.get("key") == "g_video__vid_od_response_time"
                              and int(p.get("value", 0)) == 1 for c, p in _t27.commands)
        check(_has_jni_resp27 and not _has_jni_contrast27,
              "set_picture_field：响应时间写 JNI，对比度仅写 Settings")
        _ctrl27.refresh("overview", wait=True)

        # 27.2 重连时若已有临时手动调整，不再自动套用预设覆盖
        _now27 = time.localtime()
        _now27_m = _now27.tm_hour * 60 + _now27.tm_min
        _fmt27 = lambda m: f"{(m % 1440) // 60:02d}:{(m % 1440) % 60:02d}"
        _p27 = AUTO.Profile(name="重连保持测试",
                            values={"picture_mode": 2, "backlight": 55},
                            apply_audio=False, apply_light=False)
        AUTO.save_profiles([_p27])
        AUTO.save_rules([AUTO.ScheduleRule(id="reconn27", profile_name="重连保持测试",
                                           start=_fmt27(_now27_m - 60),
                                           end=_fmt27(_now27_m + 60), enabled=True)])
        _ctrl27.snapshot.signal_is_hdr = False
        _eng27 = AUTO.AutomationEngine(mgr, lambda lv, m: _logs27.append(m))
        _eng27._bootstrapped = True
        _eng27.restore_active_if_any("测试初始套用")
        _ctrl27.refresh("overview", wait=True)
        check(_ctrl27.snapshot.backlight == 55, "重连测试：初始已套用预设背光 55")
        _ctrl27.set_backlight(80)
        _ctrl27.refresh("overview", wait=True)
        _eng27.enforce_active_rule()
        check(_eng27._override_logged is not None, "手动改背光后识别为临时手动调整")
        _t27.clear()
        _eng27.notify_connected()
        _backs27 = [p.get("value") for c, p in _t27.commands if c == "backlight.set"]
        check(not _backs27 and any("保持当前临时手动调整" in m for m in _logs27),
              "重连时保持临时手动调整，不重新套用预设覆盖用户设置")
        _t27.clear()
        _ok27 = _eng27.restore_active_if_any("手动恢复")
        _backs27 = [p.get("value") for c, p in _t27.commands if c == "backlight.set"]
        check(_ok27 and _backs27 and _backs27[-1] == 55 and _eng27._override_logged is None,
              "点击恢复自动化预设仍可套用回预设值")
        _eng27._override_logged = None
        _eng27.set_screen_off_online(True)
        _t27.clear()
        _eng27.notify_connected()
        check(not any(c == "backlight.set" for c, _ in _t27.commands),
              "仅关画面期间重连暂不重新套用预设")
        _eng27.set_screen_off_online(False)
        AUTO.save_rules([], None)
        AUTO.save_profiles([])

        # 27.3 远程桌面会话：冻结全部配置写入（含预设 / 定时任务 / 手动调整）并关闭画面；
        #      退出远程后点亮画面、解除冻结并恢复原定时预设逻辑；退出程序前点亮
        _W27.is_remote_session = lambda: True
        _W27.remote_session_active = lambda: True
        _W27.remote_session_disconnected = lambda: False
        SCOFF.find_mtk_tool_jar = lambda: "MtkDirectTool.jar"
        SCOFF.set_screen_off = _fake_set27
        win.log = lambda lv, m: (_logs27.append(m), _o_log27(lv, m))[1]
        win._set_screen_off_auto_wake(True)
        win._set_screen_off_state(False)
        win._screen_off_auto_minutes = 10
        win._auto_off_await_connect = False
        win._remote_mode = False
        win._remote_mode_logged = False
        win._remote_off_auto_done = False
        win._remote_off_fail_at = 0.0
        win._remote_restore_pending = False
        win._apply_config_freeze(False)
        _now27b = time.localtime()
        _now27b_m = _now27b.tm_hour * 60 + _now27b.tm_min
        _p27b = AUTO.Profile(name="远程恢复测试",
                             values={"picture_mode": 2, "backlight": 66},
                             apply_audio=False, apply_light=False)
        AUTO.save_profiles([_p27b])
        AUTO.save_rules([AUTO.ScheduleRule(id="remote27", profile_name="远程恢复测试",
                                           start=_fmt27(_now27b_m - 60),
                                           end=_fmt27(_now27b_m + 60), enabled=True)])
        _eng_win27 = win.automation
        _eng_win27.manager = mgr
        _o_eng_log27 = _eng_win27.on_log
        _o_ctrl_log27 = _ctrl27.on_log
        _eng_win27.on_log = lambda lv, m: _logs27.append(m)
        _ctrl27.on_log = lambda lv, m: _logs27.append(m)
        _eng_win27._bootstrapped = True
        _eng_win27._override_logged = None
        _ctrl27.snapshot.signal_is_hdr = False
        _t27.is_hdr = False
        _host27 = win._primary_connected_host()

        # 进入活动远程会话：冻结 + 自动关闭画面
        _t27.clear(); _logs27.clear(); _calls27.clear()
        win._check_auto_screen_off()
        _deadline27 = time.monotonic() + 3.0
        while time.monotonic() < _deadline27 and win._screen_off_busy:
            pump(app, 0.05)
        check(win._remote_mode and _ctrl27.writes_frozen and _eng_win27.frozen
              and win._screen_off and _calls27
              and _calls27[-1] == (_host27, True)
              and any("检测到远程桌面会话" in m and "冻结" in m for m in _logs27),
              "活动远程会话：冻结全部配置写入（含预设 / 定时任务）并自动关闭画面")

        # 冻结期间：手动调整、预设套用、重连补套、定时任务协调全部不写入
        _t27.clear(); _logs27.clear()
        _back_before27 = _ctrl27.snapshot.backlight
        _ctrl27.set_backlight(33)
        _ctrl27.set_picture_field("color_space", 6, ["tv_picture_advanced_video_color_space"])
        _mism27b = _ctrl27.apply_config({"backlight": 44}, verify=False, name="冻结写入测试")
        _eng_win27.apply_profile(_p27b)
        _eng_win27.notify_connected()
        _eng_win27.reconcile_rules()
        check(not _t27.commands and _mism27b == []
              and _ctrl27.snapshot.backlight == _back_before27
              and any("冻结全部配置写入" in m and "忽略" in m for m in _logs27)
              and any("跳过应用画质方案" in m for m in _logs27)
              and any("跳过重新套用预设" in m for m in _logs27),
              "远程会话中控制器与自动化均拒绝写入：手动调整、预设套用、重连补套全部冻结")

        # 远程会话中远程键鼠输入（回退轮询路径）不会触发自动点亮
        _tick_box27 = [100]
        SCOFF.last_input_tick = lambda: _tick_box27[0]
        win._screen_off_activated_at = time.monotonic() - 5.0
        win._screen_off_input_base = 100
        _tick_box27[0] = 200
        _calls27.clear()
        win._poll_screen_off_input()
        check(not _calls27 and win._screen_off,
              "远程会话中远程键鼠输入不会触发自动点亮（回退轮询路径）")
        SCOFF.last_input_tick = _o_tickfn27

        # 退出远程：解除冻结、点亮画面，并按当前定时任务重新套用原预设
        _W27.remote_session_active = lambda: False
        _t27.clear(); _logs27.clear(); _calls27.clear()
        win._check_auto_screen_off()
        _deadline27 = time.monotonic() + 6.0
        while time.monotonic() < _deadline27 and (
                win._screen_off or win._screen_off_busy or win._remote_restore_pending):
            pump(app, 0.05)
        _backs27b = [p.get("value") for c, p in _t27.commands if c == "backlight.set"]
        check(not win._remote_mode and not _ctrl27.writes_frozen and not _eng_win27.frozen
              and not win._screen_off and _calls27
              and _calls27[-1] == (_host27, False)
              and _backs27b and _backs27b[-1] == 66
              and any("远程桌面会话已结束" in m for m in _logs27)
              and any("退出远程：按定时任务" in m for m in _logs27),
              "退出远程：解除冻结、点亮画面，并按当前定时任务重新套用原预设（恢复原设定逻辑）")

        # 解冻后恢复手动写入能力
        _t27.clear()
        _ctrl27.set_backlight(71)
        check(any(c == "backlight.set" and int(p.get("value", 0)) == 71
                  for c, p in _t27.commands),
              "退出远程后恢复配置写入能力")

        # 退出程序前面板仍仅关画面时先点亮
        win._set_screen_off_state(True)
        _calls27.clear(); _logs27.clear()
        win._light_screen_before_exit()
        check(_calls27 and _calls27[-1][1] is False
              and any("退出程序前点亮画面" in m for m in _logs27),
              "退出程序前面板仍仅关画面时先点亮")
        check(isinstance(_RI27.remote_session_active(), bool)
              and isinstance(_RI27.remote_session_disconnected(), bool)
              and (_RI27.session_connect_state() is None
                   or isinstance(_RI27.session_connect_state(), int)),
              "会话连接状态查询返回 int/None，远程活动 / 断开判定返回 bool")

        # 27.4 非交互式会话（已断开的远程会话）暂缓 Windows HDR 切换：不报错、不误记手动调整，
        #      进入本地控制台会话后自动重试；断线重连期间自动化保持暂停；仅关画面写入以回读为准
        _W27.is_remote_session = lambda: True
        _W27.session_connect_state = lambda: 4
        _W27.remote_session_active = lambda: False
        win._remote_mode = False
        win._remote_restore_pending = False
        win._apply_config_freeze(False)
        win._set_screen_off_state(False)
        _ctrl27.snapshot.signal_is_hdr = True
        _t27.is_hdr = True
        _p27c = AUTO.Profile(name="暂缓套用测试",
                             values={"picture_mode": 2, "backlight": 61},
                             apply_audio=False, apply_light=False)
        AUTO.save_profiles([_p27c])
        _now27c = time.localtime()
        _now27c_m = _now27c.tm_hour * 60 + _now27c.tm_min
        AUTO.save_rules([AUTO.ScheduleRule(id="defer27", profile_name="暂缓套用测试",
                                           start=_fmt27(_now27c_m - 60),
                                           end=_fmt27(_now27c_m + 60), enabled=True)])
        _HDR27.session_blocks_hdr_switch = lambda: True
        _s27c = load_settings()
        _s27c["auto_switch_windows_hdr"] = True
        save_settings(_s27c)
        _eng_win27._bootstrapped = True
        _eng_win27._override_logged = None
        _eng_win27._domain_pending = None
        _eng_win27._domain_pending_key = None
        _t27.clear(); _logs27.clear()
        _ok27c = _eng_win27.restore_active_if_any("非交互测试")
        check(not _ok27c and not any(c == "backlight.set" for c, _ in _t27.commands)
              and _eng_win27._domain_pending == "暂缓套用测试"
              and any("暂缓套用「暂缓套用测试」" in m for m in _logs27)
              and not any("应用方案 暂缓套用测试 失败" in m for m in _logs27),
              "非交互式会话无法切换 Windows HDR 时暂缓套用预设（不写入、不报错误）")
        _logs27.clear()
        _eng_win27.enforce_active_rule()
        check(not any("检测到临时手动调整" in m for m in _logs27),
              "暂缓套用期间不把信号域不一致误判为临时手动调整")
        _t27.clear(); _logs27.clear()
        _eng_win27.notify_connected()
        check(not any(c == "backlight.set" for c, _ in _t27.commands)
              and any("继续暂缓套用「暂缓套用测试」" in m for m in _logs27),
              "暂缓套用期间重连不重复报错，继续暂缓")
        # 会话恢复可交互（Windows HDR 已切换为 SDR）后自动重试
        _HDR27.session_blocks_hdr_switch = lambda: False
        _ctrl27.snapshot.signal_is_hdr = False
        _t27.is_hdr = False
        _t27.clear(); _logs27.clear()
        _ok27d = _eng_win27.retry_deferred("进入本地控制台会话")
        _backs27c = [p.get("value") for c, p in _t27.commands if c == "backlight.set"]
        check(_ok27d and _backs27c and _backs27c[-1] == 61
              and _eng_win27._domain_pending is None
              and any("进入本地控制台会话：按定时任务" in m for m in _logs27),
              "进入本地控制台会话后自动重试此前暂缓的预设套用")
        # 窗口状态机：会话由非交互式恢复为本地控制台会话时触发重试
        win._set_screen_off_state(False)
        _ctrl27.snapshot.signal_is_hdr = False
        _t27.is_hdr = False
        _eng_win27._domain_pending = "暂缓套用测试"
        _eng_win27._domain_pending_key = "defer27|测试"
        win._last_session_interactive = None
        _W27.is_remote_session = lambda: True
        _W27.session_connect_state = lambda: 4
        win._check_remote_mode()
        check(win._last_session_interactive is False
              and not win._session_can_switch_hdr(),
              "已断开的远程桌面会话判定为不可切换 Windows HDR")
        _t27.clear(); _logs27.clear()
        _W27.is_remote_session = lambda: False
        _W27.session_connect_state = lambda: 0
        win._check_remote_mode()
        _deadline27c = time.monotonic() + 3.0
        while time.monotonic() < _deadline27c and _eng_win27._domain_pending:
            pump(app, 0.05)
        check(win._last_session_interactive is True
              and _eng_win27._domain_pending is None
              and any("进入本地控制台会话：按定时任务" in m for m in _logs27),
              "窗口检测到会话恢复为本地控制台会话后自动重试暂缓的预设")
        # 断线重连期间：面板仍可能处于仅关画面，自动化保持暂停直到回读确认
        _host27d = win._primary_connected_host()
        win._set_screen_off_state(True)
        _oc27 = win.manager.connected_sessions
        win.manager.connected_sessions = lambda: []
        try:
            win._on_monitor_status("连接中断")
        finally:
            win.manager.connected_sessions = _oc27
        _paused_on_disc = (not win._screen_off and win.automation.screen_off_online)
        win._on_screen_off_state_read(_host27d, (True, "1"))
        _released_on_read = not win.automation.screen_off_online
        win._set_screen_off_state(True)
        win.manager.connected_sessions = lambda: []
        try:
            win._on_monitor_status("连接中断")
        finally:
            win.manager.connected_sessions = _oc27
        win._screen_off_sync_retries = 3
        win._on_screen_off_state_read(_host27d, (False, "模拟 TvService 忙"))
        check(_paused_on_disc and _released_on_read and not win.automation.screen_off_online,
              "断线期间保持自动化暂停，回读确认亮屏或多次失败后释放暂停")
        # 面板点亮后自动重试此前因非交互式会话暂缓的预设
        _eng_win27._domain_pending = "暂缓套用测试"
        _eng_win27._domain_pending_key = "defer27|点亮"
        _t27.clear(); _logs27.clear()
        win._set_screen_off_state(False)
        _deadline27d = time.monotonic() + 3.0
        while time.monotonic() < _deadline27d and _eng_win27._domain_pending:
            pump(app, 0.05)
        check(_eng_win27._domain_pending is None
              and any("画面点亮：按定时任务" in m for m in _logs27),
              "面板点亮后自动重试此前因非交互式会话暂缓的预设套用")
        # 仅关画面：写入结果行被旧日志干扰 / 面板切换异步生效时，以回读为准判定成功
        class _StaleLogTvAdb:
            def __init__(self):
                self.value = 1
                self.last = ""

            def connect(self, host, port=5555):
                return True, "connected"

            def run(self, args, timeout=20.0):
                return 0, ""

            def shell(self, serial, cmd, timeout=15.0):
                if "logcat -c" in cmd:
                    return ""
                if "TvService" in cmd and "gpro_screen_off.sh" in cmd:
                    if "${IFS}off" in cmd:
                        self.value = 0
                        self.last = f"MtkDirectTool: RESULT: GET {SCOFF.AUDIO_ONLY_KEY} = 1"
                    elif "${IFS}on" in cmd:
                        self.value = 1
                        self.last = (f"MtkDirectTool: RESULT: SET {SCOFF.AUDIO_ONLY_KEY} "
                                     f"to 1 (isUpdate=3), return: 0")
                    else:
                        self.last = (f"MtkDirectTool: RESULT: GET {SCOFF.AUDIO_ONLY_KEY} "
                                     f"= {self.value}")
                elif "logcat -d" in cmd:
                    return self.last
                return ""

        class _SlowTvAdb(_StaleLogTvAdb):
            def __init__(self):
                super().__init__()
                self.pending = 0

            def shell(self, serial, cmd, timeout=15.0):
                if "TvService" in cmd and "gpro_screen_off.sh" in cmd and "${IFS}off" in cmd:
                    self.pending = 2      # 前两次回读仍是旧值
                    self.last = (f"MtkDirectTool: RESULT: SET {SCOFF.AUDIO_ONLY_KEY} "
                                 f"to 0 (isUpdate=3), return: 0")
                    return ""
                if "TvService" in cmd and "gpro_screen_off.sh" in cmd and "${IFS}get" in cmd:
                    if self.pending > 0:
                        self.pending -= 1
                        val = 1 if self.pending > 0 else 0
                        self.value = val
                    else:
                        val = self.value
                    self.last = f"MtkDirectTool: RESULT: GET {SCOFF.AUDIO_ONLY_KEY} = {val}"
                    return ""
                return super().shell(serial, cmd, timeout)

        SCOFF.reset_cache()
        _ok_stale, _msg_stale = SCOFF.set_screen_off(
            "10.0.0.21", True, runner=_StaleLogTvAdb(), jar=_jar)
        check(_ok_stale and "仅关画面" in _msg_stale,
              f"写入结果行被旧日志干扰时以硬件回读为准判定成功 (got=({_ok_stale}, {_msg_stale!r}))")
        SCOFF.reset_cache()
        _ok_slow, _msg_slow = SCOFF.set_screen_off(
            "10.0.0.22", True, runner=_SlowTvAdb(), jar=_jar)
        check(_ok_slow and "仅关画面" in _msg_slow,
              f"面板切换异步生效时轮询回读直到目标值 (got=({_ok_slow}, {_msg_slow!r}))")
    finally:
        _W27.is_remote_session = _o_remote27
        _W27.remote_session_active = _o_remactive27
        _W27.remote_session_disconnected = _o_remdisc27
        _W27.session_connect_state = _o_connstate27
        _HDR27.session_blocks_hdr_switch = _o_blocks27
        SCOFF.find_mtk_tool_jar = _o_find27
        SCOFF.set_screen_off = _o_set27
        SCOFF.last_input_tick = _o_tickfn27
        win.log = _o_log27
        win._set_screen_off_state(False)
        win._apply_config_freeze(False)
        win._remote_mode = False
        win._remote_mode_logged = False
        win._remote_off_auto_done = False
        win._remote_off_fail_at = 0.0
        win._remote_restore_pending = False
        win._last_session_interactive = None
        win._set_screen_off_auto_wake(_o_wake27)
        win._screen_off_auto_minutes = _o_minutes27
        win._last_local_input_at = _o_lastin27
        win._auto_off_await_connect = _o_await27
        if _eng27 is not None:
            _eng27.set_screen_off_online(False)
            _eng27.stop()
        try:
            win.automation.set_frozen(False)
            win.automation._override_logged = None
            win.automation._domain_pending = None
            win.automation._domain_pending_key = None
            if "_o_eng_log27" in locals():
                win.automation.on_log = _o_eng_log27
            if "_o_ctrl_log27" in locals():
                _ctrl27.on_log = _o_ctrl_log27
        except Exception:
            pass
        AUTO.save_rules([], None)
        AUTO.save_profiles([])

    # 还原默认设置并清理
    s_obj = load_settings()
    s_obj["theme"] = "system"
    s_obj["auto_switch_windows_hdr"] = True
    save_settings(s_obj)
    AUTO.save_rules([], None)
    AUTO.save_profiles([])
    win._selected_profile_name = None
    win._refresh_profile_list()

    for w in app.topLevelWidgets():
        if isinstance(w, _QMB):
            w.close()

    win.automation.stop()
    win.close()
    mgr.close_all()
    a.close(); b.close()
    shutil.rmtree(TMP_HOME, ignore_errors=True)

    print("\n" + "=" * 56)
    if errors:
        print(f"验证结束：{len(errors)} 项失败")
        for e in errors:
            print("  -", e)
        sys.exit(1)
    print("全部验证通过：协议 / 双屏同步 / 控件映射 / 防抖 / 滚动条 / 自动化 / 日志")


if __name__ == "__main__":
    main()
