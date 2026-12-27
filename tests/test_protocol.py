"""协议兼容性与控制管线自测：本地模拟 GProCopilotAgent v3 服务端。"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import socket
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.pipeline import MonitorController
from core.protocol import AgentClient

DEVICE_ID = secrets.token_hex(16)
TOKEN = secrets.token_hex(32)


def run_mock_agent(sock: socket.socket, stop: threading.Event) -> None:
    conn, _ = sock.accept()
    conn.settimeout(5)
    nonce = secrets.token_hex(32)
    buf = b""
    def send(obj):
        conn.sendall((json.dumps(obj, separators=(",", ":")) + "\n").encode())

    send({"t": "hello", "v": 3, "deviceId": DEVICE_ID, "nonce": nonce, "caps": {"jniRead": True}})
    line = b""
    while b"\n" not in line:
        line += conn.recv(4096)
    auth = json.loads(line.split(b"\n")[0])
    expected = hmac.new(bytes.fromhex(TOKEN), bytes.fromhex(nonce), hashlib.sha256).hexdigest()
    assert auth["t"] == "auth" and auth["proof"] == expected, "HMAC 握手失败"
    send({"t": "auth", "ok": True})

    while not stop.is_set():
        try:
            chunk = conn.recv(65536)
        except socket.timeout:
            continue
        if not chunk:
            break
        buf += chunk
        while b"\n" in buf:
            raw, _, buf = buf.partition(b"\n")
            req = json.loads(raw)
            assert req["t"] == "req"
            cmd, params, rid = req["cmd"], req["p"], req["id"]
            if cmd == "setting.getBatch":
                body = {"values": {k: "50" for k in params["keys"]}}
                body["values"]["picture_mode"] = "14"
                body["values"]["picture_preset_scenario"] = "64"
                body["values"]["mitv.tvplayer.hdmi.last.source"] = "29"
            elif cmd == "jni.batchGet":
                vals = {k: "2" for k in params["keys"]}
                vals.update({
                    "g_video__picture_mode": "10",
                    "g_video__preset_picture_mode": "64",
                    "g_disp__disp_back_light": "68",
                })
                body = {"values": {k: v for k, v in vals.items() if k in params["keys"]}}
            elif cmd == "state":
                body = {"volume": 42, "muted": False, "backlight": 68}
            elif cmd == "volume.set":
                body = {"volume": params["value"], "muted": False, "backlight": 68}
            elif cmd == "backlight.ramp":
                body = {"backlight": params["value"]}
            elif cmd == "subscribe":
                body = {"subscribed": ["volume", "backlight"]}
                send({"t": "ev", "ev": "state", "b": {
                    "seq": 1, "ts": int(time.time() * 1000), "source": "osd",
                    "values": {"volume": 55, "muted": False, "backlight": 71},
                }})
            else:
                body = {"ok": True}
            send({"t": "res", "id": rid, "ok": True, "b": body})
    conn.close()


def main() -> None:
    srv = socket.socket()
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    port = srv.getsockname()[1]
    stop = threading.Event()
    t = threading.Thread(target=run_mock_agent, args=(srv, stop), daemon=True)
    t.start()

    events = []
    client = AgentClient("127.0.0.1", DEVICE_ID, TOKEN, port=port)
    ctrl = MonitorController(client)
    ctrl.on_change = lambda snap: events.append(snap.to_dict())
    client.connect()
    ctrl.subscribe()
    time.sleep(0.1)
    assert ctrl.snapshot.volume == 55, f"事件推送未生效: {ctrl.snapshot.volume}"
    assert ctrl.snapshot.backlight == 71, "背光事件未生效"

    ctrl.refresh("overview")
    assert ctrl.snapshot.picture_mode == 4, f"画面模式解码错误: {ctrl.snapshot.picture_mode}"
    assert ctrl.snapshot.game_preset == 1, f"游戏预设解码错误: {ctrl.snapshot.game_preset}"
    assert ctrl.snapshot.input_source == 29, "信号源解码错误"

    ctrl.set_backlight(80)
    assert ctrl.snapshot.backlight == 80, "背光写入失败"
    ctrl.set_volume(33)
    assert ctrl.snapshot.volume == 33, "音量写入失败"

    client.close()
    stop.set()
    srv.close()
    print("协议握手 / HMAC 认证 / req-res / ev 推送 / 快照编解码 / 控制写入：全部通过")
    print(f"共触发 {len(events)} 次状态同步")


if __name__ == "__main__":
    main()
