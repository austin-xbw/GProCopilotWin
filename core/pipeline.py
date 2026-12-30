"""显示器控制管线：刷新快照、字段写入、联动与预设。

所有网络请求在后台线程执行，通过 on_change / on_log 回调通知 UI。
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable, Optional

from . import catalog as C
from .credentials import load_settings
from .protocol import AgentClient, StateEvent
from .snapshot import (
    AUDIO_FIELDS, LIGHT_FIELDS, Snapshot, compare_values,
    reconcile_last_non_zero_volume,
)


class ControllerError(Exception):
    pass


class MonitorController:
    def __init__(self, client: AgentClient):
        self.client = client
        self.snapshot = Snapshot()
        self.on_change: Optional[Callable[[Snapshot], None]] = None
        self.on_log: Optional[Callable[[str, str], None]] = None
        self.on_disconnect: Optional[Callable[[Exception], None]] = None
        self._lock = threading.RLock()
        self._refresh_lock = threading.Lock()
        self._subscribed = False
        self._capabilities: dict[str, Any] = {}
        self._last_notify_sig: Optional[tuple] = None
        self._volume_epoch = 0          # 音量/静音写入代次：防止慢回读覆盖较新写入
        # 远程桌面会话配置冻结：冻结期间所有配置写入（预设 / 定时任务 / 手动调整）
        # 一律忽略，只保留回读；退出远程后由上层解冻并恢复原定时预设逻辑
        self._writes_frozen = False
        self._freeze_logged = False

        self.client.set_handlers(
            event_handler=self._on_state_event,
            failure_handler=self._on_failure,
            log=self._log,
        )

    # ── 回调 ──────────────────────────────────────────────────────────
    def set_writes_frozen(self, frozen: bool) -> None:
        """远程桌面会话期间冻结 / 解冻全部配置写入。"""
        frozen = bool(frozen)
        if frozen and not self._writes_frozen:
            self._freeze_logged = False
        self._writes_frozen = frozen

    @property
    def writes_frozen(self) -> bool:
        return self._writes_frozen

    def _writes_blocked(self, action: str) -> bool:
        """配置写入被远程会话冻结时返回 True，并记录一次日志。"""
        if not self._writes_frozen:
            return False
        if not self._freeze_logged:
            self._freeze_logged = True
            self._log(
                "info",
                f"远程桌面会话中已冻结全部配置写入，忽略「{action}」"
                "（退出远程后恢复原设定逻辑）")
        else:
            self._log("debug", f"远程会话配置冻结中，忽略写入：{action}")
        return True

    def _log(self, level: str, msg: str) -> None:
        if self.on_log:
            try:
                self.on_log(level, msg)
            except Exception:
                pass

    def _notify(self) -> None:
        """快照确有变化时才通知 UI，避免周期回读相同数据导致界面反复刷新。"""
        with self._lock:
            sig = tuple(vars(self.snapshot).values())
        if sig == self._last_notify_sig:
            return
        self._last_notify_sig = sig
        if self.on_change:
            try:
                self.on_change(self.snapshot)
            except Exception:
                pass

    def _on_state_event(self, ev: StateEvent) -> None:
        if (ev.volume is None and ev.muted is None and ev.backlight is None
                and ev.last_non_zero_volume is None):
            return
        with self._lock:
            snap = self.snapshot
            if ev.volume is not None:
                snap.volume = ev.volume
            if ev.muted is not None:
                snap.muted = ev.muted
            if ev.backlight is not None:
                snap.backlight = ev.backlight
            # 仅 volume 随事件到达才算确认；只更新 muted 时不能拿旧 volume=0 误清记忆
            snap.last_non_zero_volume = reconcile_last_non_zero_volume(
                snap.last_non_zero_volume, snap.volume, snap.muted,
                reported=ev.last_non_zero_volume, volume_confirmed=ev.volume is not None)
        self._notify()

    def _on_failure(self, exc: Exception) -> None:
        self._subscribed = False
        with self._lock:
            # 断连后清空静音前记忆，防止重连到另一台显示器时串扰
            self.snapshot.last_non_zero_volume = None
        self._log("error", f"与显示器的连接中断：{exc}")
        if self.on_disconnect:
            try:
                self.on_disconnect(exc)
            except Exception:
                pass

    # ── 基础请求封装 ──────────────────────────────────────────────────
    def _req(self, cmd: str, params: Optional[dict[str, Any]] = None,
             timeout: float = 4.0) -> dict[str, Any]:
        return self.client.request(cmd, params, timeout=timeout).body

    def get_settings(self, keys: list[str], ns: str = "global") -> dict[str, str]:
        body = self._req("setting.getBatch", {"ns": ns, "keys": keys})
        vals = body.get("values") or {}
        return {str(k): str(v) for k, v in vals.items()}

    def set_setting(self, key: str, value: Any, ns: str = "global") -> None:
        if self._writes_blocked(f"setting.set {key}"):
            return
        self._req("setting.set", {"ns": ns, "key": key, "value": str(value)})

    def jni_batch_get(self, keys: list[str]) -> dict[str, str]:
        body = self._req("jni.batchGet", {"keys": keys})
        vals = body.get("values") or {}
        return {str(k): str(v) for k, v in vals.items()}

    def jni_set(self, key: str, value: int, upd: int = 3) -> None:
        if self._writes_blocked(f"jni.set {key}"):
            return
        self._req("jni.set", {"key": key, "value": int(value), "upd": upd})

    def refresh_pq(self) -> None:
        try:
            self._req("pq.refresh", timeout=3.0)
        except Exception:
            pass

    def subscribe(self) -> None:
        try:
            self._req("subscribe", {}, timeout=6.0)
            self._subscribed = True
        except Exception as exc:
            self._log("warn", f"订阅状态推送失败（不影响主动刷新）：{exc}")

    def fetch_state(self) -> dict[str, Any]:
        return self._req("state")

    # ── 刷新 ──────────────────────────────────────────────────────────
    def refresh(self, scope: str = "overview", wait: bool = False) -> None:
        if not self.client.is_authenticated:
            return
        # wait=True：定时任务轮询需要拿到最新回读；短暂等待正在进行的刷新完成
        acquired = (self._refresh_lock.acquire(timeout=1.5) if wait
                    else self._refresh_lock.acquire(blocking=False))
        if not acquired:
            return
        try:
            if scope in ("overview", "picture", "game", "source", "light"):
                raw = self.get_settings(C.SCOPE_BY_NAME[scope])
                with self._lock:
                    self.snapshot.merge_settings(raw)

                jni_keys = C.JNI_SCOPE_BY_NAME.get(scope, [])
                if scope == "game" and self.snapshot.input_source is not None:
                    jni_keys = [
                        C.mode320_key(self.snapshot.input_source),
                        C.freesync_jni_key(self.snapshot.input_source),
                        "g_video__preset_picture_mode",
                    ]
                if jni_keys:
                    try:
                        jni_raw = self.jni_batch_get(jni_keys)
                        with self._lock:
                            self.snapshot.merge_jni(jni_raw, self.snapshot.input_source)
                    except Exception as exc:
                        self._log("warn", f"JNI 回读失败：{exc}")

                if scope in ("overview", "picture"):
                    try:
                        sys_raw = self.get_settings(C.SOURCE_SYSTEM_SETTINGS_KEYS, "system")
                        with self._lock:
                            self.snapshot.merge_settings(sys_raw, "system")
                    except Exception:
                        pass

                if scope in ("overview", "picture", "game"):
                    try:
                        info = self._req("video.info", timeout=3.0)
                        if isinstance(info.get("isHDR"), bool):
                            with self._lock:
                                self.snapshot.signal_is_hdr = info["isHDR"]
                    except Exception:
                        pass

            if scope in ("overview", "audio"):
                try:
                    vol_epoch = self._volume_epoch
                    st = self.fetch_state()
                    with self._lock:
                        # 状态回读可能是慢响应：期间若已有新的音量/静音写入，丢弃旧值
                        if vol_epoch == self._volume_epoch:
                            self._apply_state_locked(st)
                except Exception as exc:
                    self._log("warn", f"状态读取失败：{exc}")

            if scope == "audio":
                try:
                    sound = self._req("soundEffectGet", timeout=6.0)
                    self._apply_sound_state(sound)
                except Exception as exc:
                    self._log("warn", f"音效读取失败：{exc}")

            # 一次刷新内先合并 Settings/JNI/系统/状态，最后统一通知一次，
            # 避免中间态（Settings 镜像与 JNI 回读不一致）造成界面反复刷新
            self._notify()
        finally:
            self._refresh_lock.release()

    def refresh_async(self, scope: str = "overview") -> None:
        threading.Thread(target=self.refresh, args=(scope,), daemon=True).start()

    def wait_signal_domain(self, want_hdr: bool, timeout: float = 6.0,
                           interval: float = 0.25) -> bool:
        """在 Windows HDR 切换后轮询 `video.info`，回读显示器真实信号域。"""
        want_hdr = bool(want_hdr)
        deadline = time.monotonic() + max(0.3, timeout)
        while True:
            try:
                info = self._req("video.info", timeout=2.5)
                if isinstance(info.get("isHDR"), bool):
                    with self._lock:
                        self.snapshot.signal_is_hdr = info["isHDR"]
                    self._notify()
                    if info["isHDR"] == want_hdr:
                        # 顺带刷新 overview，更新画面模式到新信号域后的默认值
                        try:
                            self.refresh("overview", wait=True)
                        except Exception:
                            pass
                        return True
            except Exception:
                pass
            if time.monotonic() >= deadline:
                return False
            time.sleep(interval)

    def _apply_sound_state(self, body: dict[str, Any]) -> None:
        state = body.get("state") if isinstance(body.get("state"), dict) else body
        updates: dict[str, Any] = {}
        mapping = {
            "modeId": "sound_mode",
            "outputDevice": "audio_output_device",
            "dapSurround": "dap_surround",
            "dapDialogueEnhance": "dap_dialogue_enhance",
            "dapBassEnhance": "dap_bass_enhance",
        }
        for k, attr in mapping.items():
            v = state.get(k)
            if isinstance(v, int) and not isinstance(v, bool):
                updates[attr] = v
        eq = state.get("eqLevels")
        if isinstance(eq, list) and len(eq) >= 5:
            for i, attr in enumerate(("eq_band_120", "eq_band_500", "eq_band_1500",
                                      "eq_band_4500", "eq_band_10000")):
                v = eq[i]
                if isinstance(v, int) and not isinstance(v, bool):
                    updates[attr] = v
        if updates:
            with self._lock:
                self.snapshot.update(updates)
            self._notify()

    # ── 快捷控制 ──────────────────────────────────────────────────────
    def set_backlight(self, value: int, ramp: bool = False) -> dict[str, Any]:
        if self._writes_blocked("背光调节"):
            return {}
        value = max(1, min(100, int(value)))
        cmd = "backlight.ramp" if ramp else "backlight.set"
        params = {"value": value} if not ramp else {"value": value, "durationMs": 220}
        body = self._req(cmd, params)
        with self._lock:
            self.snapshot.backlight = value
        self._notify()
        return body

    @staticmethod
    def _is_int(value: Any) -> bool:
        return isinstance(value, int) and not isinstance(value, bool)

    def _apply_state_locked(self, body: dict[str, Any], *,
                            explicit_zero: bool = False) -> None:
        """在已持锁状态下把设备状态体合入快照并维护静音前音量记忆。"""
        snap = self.snapshot
        has_volume = self._is_int(body.get("volume"))
        if has_volume:
            snap.volume = body["volume"]
        if isinstance(body.get("muted"), bool):
            snap.muted = body["muted"]
        if self._is_int(body.get("backlight")):
            snap.backlight = body["backlight"]
        if explicit_zero:
            # 显式把音量写到 0 并成功：清空记忆（即使设备同时回报 muted=true）
            snap.last_non_zero_volume = None
        else:
            snap.last_non_zero_volume = reconcile_last_non_zero_volume(
                snap.last_non_zero_volume, snap.volume, snap.muted,
                reported=body.get("lastNonZeroVolume"),
                volume_confirmed=has_volume)

    def _apply_state_body(self, body: dict[str, Any], *,
                          explicit_zero: bool = False) -> dict[str, Any]:
        with self._lock:
            self._apply_state_locked(body, explicit_zero=explicit_zero)
        self._notify()
        return body

    def set_volume(self, value: int, unmute: Optional[bool] = None) -> dict[str, Any]:
        """设置音量。静音状态下调音量自动携带 unmute=true（拖动音量即取消静音）。"""
        if self._writes_blocked("音量调节"):
            return {}
        value = max(0, min(100, int(value)))
        with self._lock:
            was_muted = self.snapshot.muted is True
        if unmute is None:
            unmute = was_muted
        body = dict(self._req("volume.set", {"value": value, "unmute": bool(unmute)}))
        # 响应缺字段时用请求意图补齐本地快照，避免界面回落到旧值
        if not self._is_int(body.get("volume")):
            body["volume"] = value
        if unmute and not isinstance(body.get("muted"), bool):
            body["muted"] = False
        with self._lock:
            self._volume_epoch += 1
        return self._apply_state_body(body, explicit_zero=(value == 0))

    def set_muted(self, muted: bool) -> dict[str, Any]:
        if self._writes_blocked("静音切换"):
            return {}
        body = dict(self._req("volume.mute", {"muted": bool(muted)}))
        if not isinstance(body.get("muted"), bool):
            body["muted"] = bool(muted)
        with self._lock:
            self._volume_epoch += 1
        result = self._apply_state_body(body)
        if not muted:
            # 旧版 Agent 取消静音后音量可能异步恢复：稍后回读一次真实状态（不阻塞调用方）
            threading.Timer(0.25, self._refresh_volume_state).start()
        return result

    def _refresh_volume_state(self) -> None:
        if not self.client.is_authenticated:
            return
        with self._lock:
            epoch = self._volume_epoch
        try:
            state = self.fetch_state()
        except Exception:
            return
        with self._lock:
            if epoch != self._volume_epoch or not isinstance(state, dict):
                return
            self._apply_state_locked(state)
        self._notify()

    def _read_input_source(self) -> Optional[int]:
        try:
            raw = self.get_settings(["mitv.tvplayer.hdmi.last.source"])
            val = int(str(raw.get("mitv.tvplayer.hdmi.last.source", "")).strip())
            return val if val in (C.INPUT_HDMI1, C.INPUT_HDMI2, C.INPUT_DP, C.INPUT_USBC) else None
        except Exception:
            return None

    @staticmethod
    def _switch_source_via_adb(host: str, source: int) -> None:
        import subprocess
        from .provisioning import locate_adb

        adb = locate_adb()
        serial = f"{host}:5555"
        subprocess.run([adb, "connect", serial], capture_output=True, timeout=8)
        action = ("am start -n com.xiaomi.mitv.tvplayer/.ExternalSourceActivity "
                  f"--ei input {source}")
        proc = subprocess.run(
            [adb, "-s", serial, "shell", action],
            capture_output=True, text=True, timeout=12,
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        if proc.returncode != 0 or "Starting:" not in out:
            raise ControllerError(f"ADB 切源失败：{out.strip() or '无响应'}")

    def switch_source(self, source: int) -> None:
        """真实切换信号源：先走 Agent 快路径，回读未生效则自动降级 ADB，最后以回读为准。"""
        if self._writes_blocked("切换信号源"):
            return
        if source not in (C.INPUT_HDMI1, C.INPUT_HDMI2, C.INPUT_DP, C.INPUT_USBC):
            raise ControllerError("不支持的信号源")
        label = C.label(C.INPUT_SOURCES, source)
        try:
            self._req("source.switch", {"input": source}, timeout=4.0)
        except Exception as exc:
            self._log("warn", f"Agent 切源命令失败（尝试 ADB 备用通道）：{exc}")
        time.sleep(0.8)
        actual = self._read_input_source()
        if actual != source:
            self._log("info", f"Agent 后台启动被拦截，改用 ADB 切换到 {label}")
            try:
                self._switch_source_via_adb(self.client.host, source)
            except Exception as exc:
                self._log("error", f"信号源切换失败：{exc}")
                raise ControllerError(f"信号源切换失败：{exc}") from exc
            time.sleep(0.8)
            actual = self._read_input_source()
        if actual != source:
            now = C.label(C.INPUT_SOURCES, actual) if actual else "未知"
            msg = f"信号源切换未生效（显示器仍为 {now}）"
            self._log("error", msg)
            raise ControllerError(msg)
        with self._lock:
            self.snapshot.input_source = source
            self.snapshot.is_desktop_source = False
        self._notify()
        self._log("info", f"信号源已切换为 {label}")
        threading.Timer(1.0, self.refresh_async, args=("overview",)).start()

    # ── 画质 ──────────────────────────────────────────────────────────
    def set_picture_mode(self, mode: int) -> None:
        if self._writes_blocked("切换画面模式"):
            return
        mtk = C.PICTURE_MODE_TO_MTK.get(mode)
        if mtk is None:
            raise ControllerError("不支持的画面模式")
        if self.snapshot.signal_is_hdr is not None and self.snapshot.signal_is_hdr != C.is_hdr_mode(mode):
            raise ControllerError(
                f"当前信号为 {'HDR' if self.snapshot.signal_is_hdr else 'SDR'}，"
                f"无法切换到 {'HDR' if C.is_hdr_mode(mode) else 'SDR'} 模式"
            )
        self.jni_set("g_video__picture_mode", mtk)
        try:
            self.set_setting("picture_mode", mtk)
        except Exception:
            pass
        self.refresh_pq()
        with self._lock:
            self.snapshot.picture_mode = mode
        self._notify()
        threading.Timer(0.8, self.refresh_async, args=("picture",)).start()

    def set_game_preset(self, preset: int) -> None:
        if self._writes_blocked("游戏预设"):
            return
        raw = C.game_preset_mtk(preset, self.snapshot.is_hdr)
        self.jni_set("g_video__preset_picture_mode", raw)
        try:
            self.set_setting("picture_preset_scenario", raw)
        except Exception:
            pass
        self.refresh_pq()
        with self._lock:
            self.snapshot.game_preset_raw = raw
        self._notify()

    def set_picture_jni_field(self, field: str, value: int,
                              settings_keys: Optional[list[str]] = None,
                              mtk_value: Optional[int] = None) -> None:
        if self._writes_blocked(f"画质字段 {field}"):
            return
        key = C.JNI_KEY_FOR_FIELD.get(field)
        # Settings 镜像与 JNI 使用同一固件值域（如色温 冷0→1、伽马偏移 1..9），
        # 快照回读会按 MTK→UI 映射，写 UI 值会导致回读错档。
        raw = mtk_value if mtk_value is not None else value
        if key:
            self.jni_set(key, raw)
        for skey in settings_keys or []:
            try:
                self.set_setting(skey, raw)
            except Exception:
                pass
        self.refresh_pq()
        with self._lock:
            setattr(self.snapshot, field, value)
        self._notify()

    def set_picture_setting_field(self, field: str, value: int,
                                  settings_keys: list[str]) -> None:
        if self._writes_blocked(f"画质字段 {field}"):
            return
        for skey in settings_keys:
            self.set_setting(skey, value)
        self.refresh_pq()
        with self._lock:
            setattr(self.snapshot, field, value)
        self._notify()

    def set_picture_field(self, field: str, value: int,
                          settings_keys: Optional[list[str]] = None) -> None:
        """按字段是否有固件 JNI 键选择写入通道。

        有 JNI 键的字段（色域 / 响应时间 / 动态清晰度 / 低蓝光 / 黑色级别延伸 /
        HDMI RGB 范围）必须同时写 JNI 与 Settings 镜像：快照回读时 JNI 会覆盖
        Settings，只写 Settings 时若固件未同步，回读会一直停在旧值（例如预设里的
        「色域 DCI-P3」永远回读为「自动」）。
        """
        if field in C.JNI_KEY_FOR_FIELD:
            self.set_picture_jni_field(field, int(value), settings_keys or [])
        else:
            self.set_picture_setting_field(field, int(value), settings_keys or [])

    def set_color_temp(self, ui_value: int) -> None:
        if self._writes_blocked("色温调节"):
            return
        ui_value = int(ui_value)
        mtk = C.COLOR_TEMP_TO_MTK.get(ui_value)
        if mtk is None:
            # 未知 UI 值（例如固件回读的非常规值）收敛到 Agent 允许的 0–6
            mtk = max(0, min(6, ui_value))
            self._log("warn", f"色温值 {ui_value} 超出映射，已收敛为 MTK {mtk}")
        self.set_picture_jni_field(
            "color_temp", ui_value,
            settings_keys=["picture_color_temperature"],
            mtk_value=mtk,
        )

    def set_hdr_tone_mapping(self, ui_value: int) -> None:
        """与 Mac 版一致：HDR 色调映射只写 Settings，不写 JNI
        （Agent JNI 写白名单不包含 g_video__vid_hdr_tone_mapping_mode）。"""
        if self._writes_blocked("HDR 色调映射"):
            return
        mtk = C.HDR_TONE_TO_MTK.get(ui_value, ui_value)
        for k, v in (("settings_display_hdr_color_tone", ui_value),
                     ("picture_hdr_tone_mapping", mtk)):
            try:
                self.set_setting(k, v)
            except Exception:
                pass
        self.refresh_pq()
        with self._lock:
            self.snapshot.hdr_tone_mapping = ui_value
        self._notify()

    def set_color_gains(self, red: int, green: int, blue: int) -> None:
        if self._writes_blocked("RGB 增益调节"):
            return
        r, g, b = (max(524, min(1524, v)) for v in (red, green, blue))
        self._req("jni.colorGains", {"red": r, "green": g, "blue": b})
        for k, v in (("picture_red_gain", r), ("picture_green_gain", g),
                     ("picture_blue_gain", b)):
            try:
                self.set_setting(k, v)
            except Exception:
                pass
        self.refresh_pq()
        with self._lock:
            self.snapshot.color_temp = 3
            self.snapshot.red_gain, self.snapshot.green_gain, self.snapshot.blue_gain = r, g, b
        self._notify()

    def set_gamma_offset(self, ui_value: int) -> None:
        if self._writes_blocked("伽马偏移调节"):
            return
        mtk = C.GAMMA_OFFSET_TO_MTK.get(ui_value, 2)
        self.set_picture_jni_field(
            "gamma_offset", ui_value,
            settings_keys=["picture_gamma"],
            mtk_value=mtk,
        )

    # ── 音频 ──────────────────────────────────────────────────────────
    def sound_effect_set(self, params: dict[str, Any]) -> dict[str, Any]:
        if self._writes_blocked("音效设置"):
            return {}
        body = self._req("soundEffectSet", params, timeout=8.0)
        self._apply_sound_state(body)
        return body

    def set_sound_mode(self, mode: int) -> None:
        self.sound_effect_set({"modeId": mode})

    def set_audio_output(self, device: int) -> None:
        self.sound_effect_set({"outputDevice": device})

    def set_dap_param(self, key: str, value: int) -> None:
        self.sound_effect_set({key: max(0, min(10, int(value)))})

    def set_eq_levels(self, levels: list[int]) -> None:
        self.sound_effect_set({"eqLevels": [max(-10, min(10, int(v))) for v in levels]})

    # ── 游戏 ──────────────────────────────────────────────────────────
    GAME_SETTINGS_MAP = {
        "crosshair": "front_sight_index",
        "dynamic_crosshair": "mt_game_dynamic_ft",
        "scope": "mt_game_scope",
        "scope_night": "mt_game_scope_night",
        "fps_counter": "monitor_menu_fps_counter",
        "stopwatch": "monitor_menu_stopwatch",
        "timer": "monitor_menu_timer",
    }

    def set_game_feature(self, field: str, value: int) -> None:
        if self._writes_blocked(f"游戏辅助 {field}"):
            return
        key = self.GAME_SETTINGS_MAP[field]
        self.set_setting(key, value)
        self.refresh_pq()
        with self._lock:
            setattr(self.snapshot, field, value)
        self._notify()
        if field == "crosshair":
            try:
                self._req("frontsight.refresh", timeout=3.0)
            except Exception:
                pass

    def set_vrr(self, mode320: bool, freesync: bool) -> None:
        if self._writes_blocked("切换 320Hz / FreeSync"):
            return
        source = self.snapshot.input_source
        target = C.vrr_target(mode320, freesync, source)
        if target is None:
            raise ControllerError("未知当前输入源，无法切换 320Hz / FreeSync")
        edid, fs_raw = target
        # HDMI 上先关 FS 落到 (1,0)，再补写 EDID 5，避免固件联动到 HDR 不安全的 EDID 6
        if C.is_hdmi(source) and mode320 and not freesync:
            try:
                self.jni_set(C.freesync_jni_key(source), 0)
            except Exception:
                pass
        self.jni_set(C.mode320_key(source), edid)
        self.jni_set(C.freesync_jni_key(source), fs_raw)
        with self._lock:
            self.snapshot.mode_320hz = mode320
            self.snapshot.freesync = freesync
        self._notify()
        threading.Timer(1.0, self.refresh_async, args=("game",)).start()

    def reset_factory(self) -> None:
        """调用显示器自身的「按当前画面模式恢复出厂默认」OSD 功能。"""
        if self._writes_blocked("恢复出厂默认"):
            return
        self.jni_set("g_fusion_picture__pic_reset_def_bypicmode", 0, upd=3)
        self._log("info", "已触发显示器恢复出厂默认设置（当前画面模式）")
        self.refresh_async("picture")
        threading.Timer(0.8, self.refresh_async, args=("overview",)).start()

    # ── 统一套用通道（场景预设 / AI 推荐共用）+ 回读核对 ──────────────
    _SETTING_FIELD_KEYS = (
        ("color_space", ["tv_picture_advanced_video_color_space",
                         "tv_picture_video_color_space"]),
        ("response_time", ["picture_response_time"]),
        ("dynamic_definition", ["picture_dynamic_definition"]),
        ("low_blue_light", ["picture_blue_light"]),
        ("black_stretch", ["picture_black_stretch"]),
        ("hdmi_rgb_range", ["tv_picture_video_hdmi_rgb_range"]),
        ("contrast", ["picture_contrast"]),
        ("brightness", ["picture_brightness"]),
        ("saturation", ["picture_saturation"]),
        ("sharpness", ["picture_sharpness"]),
        ("hue", ["picture_hue"]),
    )
    _DAP_PARAM_KEYS = (
        ("dap_surround", "dapSurround"),
        ("dap_dialogue_enhance", "dapDialogueEnhance"),
        ("dap_bass_enhance", "dapBassEnhance"),
    )

    def _write_values(self, v: dict[str, Any], apply_audio: bool, apply_light: bool) -> None:
        """按安全顺序写入一组 UI 域参数。

        参考 Mimonitor_Toolbox 真机经验：VRR 会改 EDID 触发链路重协商，最先写；
        画面模式会重载该模式整组默认值，紧随其后；其余参数最后写。
        """
        if v.get("mode_320hz") is not None or v.get("freesync") is not None:
            want_320 = (bool(v["mode_320hz"]) if v.get("mode_320hz") is not None
                        else bool(self.snapshot.mode_320hz))
            want_fs = (bool(v["freesync"]) if v.get("freesync") is not None
                       else bool(self.snapshot.freesync))
            if (self.snapshot.mode_320hz, self.snapshot.freesync) != (want_320, want_fs):
                try:
                    self.set_vrr(want_320, want_fs)
                except ControllerError as exc:
                    self._log("warn", f"跳过 320Hz / FreeSync：{exc}")
        if v.get("picture_mode") is not None:
            try:
                self.set_picture_mode(int(v["picture_mode"]))
            except ControllerError as exc:
                self._log("warn", f"跳过画面模式切换：{exc}")
        if v.get("local_dimming") is not None:
            self.set_picture_jni_field(
                "local_dimming", int(v["local_dimming"]),
                settings_keys=["picture_local_dimming", "tv_picture_video_local_dimming"],
            )
        if v.get("color_temp") is not None:
            self.set_color_temp(int(v["color_temp"]))
        if all(v.get(k) is not None for k in ("red_gain", "green_gain", "blue_gain")):
            if v.get("color_temp") == 3:
                self.set_color_gains(int(v["red_gain"]), int(v["green_gain"]),
                                     int(v["blue_gain"]))
        for field, keys in self._SETTING_FIELD_KEYS:
            if v.get(field) is not None:
                self.set_picture_field(field, int(v[field]), keys)
        if v.get("hdr_tone_mapping") is not None:
            self.set_hdr_tone_mapping(int(v["hdr_tone_mapping"]))
        if v.get("gamma") is not None:
            self.set_picture_jni_field("gamma", int(v["gamma"]), ["picture_gamma_mode"])
        if v.get("gamma_offset") is not None:
            self.set_gamma_offset(int(v["gamma_offset"]))
        if v.get("backlight") is not None:
            self.set_backlight(int(v["backlight"]))
        if apply_audio:
            if v.get("volume") is not None:
                self.set_volume(int(v["volume"]))
            if v.get("muted") is not None:
                self.set_muted(bool(v["muted"]))
            if v.get("sound_mode") is not None:
                self.set_sound_mode(int(v["sound_mode"]))
            if v.get("audio_output_device") is not None:
                self.set_audio_output(int(v["audio_output_device"]))
            eq = [v.get(k) for k in ("eq_band_120", "eq_band_500", "eq_band_1500",
                                     "eq_band_4500", "eq_band_10000")]
            if all(x is not None for x in eq):
                self.set_eq_levels([int(x) for x in eq])
            else:
                for field, param in self._DAP_PARAM_KEYS:
                    if v.get(field) is not None:
                        self.set_dap_param(param, int(v[field]))
        if apply_light and v.get("light_mode") is not None:
            self.set_light(
                mode=int(v["light_mode"]),
                illumination=v.get("light_illumination"),
                color_temp=v.get("light_color_temp"),
                color_value=v.get("light_color_value"),
            )

    @staticmethod
    def normalize_domain_values(values: dict[str, Any],
                                signal_is_hdr: Optional[bool]) -> dict[str, Any]:
        """按当前信号域把画面模式映射到对应域的等效模式，返回值副本。"""
        v = {k: val for k, val in dict(values or {}).items() if val is not None}
        mode = v.get("picture_mode")
        if mode is not None and signal_is_hdr is not None:
            mode = int(mode)
            if signal_is_hdr and not C.is_hdr_mode(mode):
                v["picture_mode"] = C.SDR_TO_HDR_MODE.get(mode, mode)
            elif not signal_is_hdr and C.is_hdr_mode(mode):
                v["picture_mode"] = {hv: sv for sv, hv in C.SDR_TO_HDR_MODE.items()}.get(mode, mode)
        return v

    @staticmethod
    def _count_checked(v: dict[str, Any], apply_audio: bool, apply_light: bool) -> int:
        n = 0
        for key, want in v.items():
            if want is None:
                continue
            if key in AUDIO_FIELDS and not apply_audio:
                continue
            if key in LIGHT_FIELDS and not apply_light:
                continue
            if (key in ("red_gain", "green_gain", "blue_gain")
                    and v.get("color_temp") != 3):
                continue
            n += 1
        return n

    def _verify_applied(self, v: dict[str, Any], apply_audio: bool, apply_light: bool,
                        label: str) -> list[tuple[str, Any, Any]]:
        """写入后等待回读并逐项核对；未对齐时自动补写重试一次。"""
        skip = ("local_dimming",) if load_settings().get("hdr_dimming_link") else ()
        mismatches: list[tuple[str, Any, Any]] = []
        for attempt in range(2):
            time.sleep(0.45 if attempt == 0 else 0.6)
            try:
                self.refresh("overview", wait=True)
                if any(v.get(k) is not None for k in ("mode_320hz", "freesync")):
                    self.refresh("game", wait=True)
                if apply_light and any(v.get(k) is not None for k in LIGHT_FIELDS):
                    self.refresh("light", wait=True)
                if apply_audio and any(v.get(k) is not None for k in AUDIO_FIELDS):
                    self.refresh("audio", wait=True)
            except Exception as exc:
                self._log("warn", f"回读刷新失败：{exc}")
            mismatches = compare_values(self.snapshot, v, apply_audio, apply_light, skip=skip)
            if not mismatches:
                break
            if attempt == 0:
                retry_v = {k: v[k] for k, _, _ in mismatches}
                try:
                    self._write_values(retry_v, apply_audio, apply_light)
                except Exception as exc:
                    self._log("warn", f"回读未对齐字段重试写入失败：{exc}")
                    break
        if mismatches:
            detail = "、".join(
                f"{C.field_label(k)}（期望 {C.format_value(k, w)}，"
                f"实际 {C.format_value(k, c)}）" for k, w, c in mismatches)
            self._log("warn", f"「{label}」回读校验未对齐 {len(mismatches)} 项：{detail}")
        else:
            count = self._count_checked(v, apply_audio, apply_light)
            self._log("info", f"「{label}」回读校验通过：{count} 项全部对齐")
        return mismatches

    def apply_config(self, values: dict[str, Any], apply_audio: bool = False,
                     apply_light: bool = False, verify: bool = True,
                     name: str = "配置") -> list[tuple[str, Any, Any]]:
        """统一套用通道（场景预设与 AI 推荐共用）。

        写入前按当前信号域归一画面模式；亮度跟随开启时精密控光由标准设置
        接管、不参与写入；写入后回读逐项核对并返回未对齐项。
        远程桌面会话配置冻结期间不写入任何参数，直接返回空列表。
        """
        if self._writes_blocked(f"套用配置「{name}」"):
            return []
        v = self.normalize_domain_values(values, self.snapshot.signal_is_hdr)
        if not v:
            return []
        if load_settings().get("hdr_dimming_link"):
            v.pop("local_dimming", None)
        self._write_values(v, apply_audio, apply_light)
        if not verify:
            self.refresh_async("overview")
            return []
        return self._verify_applied(v, apply_audio, apply_light, name)

    def apply_recommended(self, config: dict[str, Any]) -> None:
        """套用推荐配置（AI 场景推荐 / 推荐方案），走统一写入与回读校验通道。"""
        if self._writes_blocked("套用推荐配置"):
            return
        values = dict(config.get("values") or {})
        apply_audio = any(values.get(k) is not None for k in AUDIO_FIELDS)
        apply_light = any(values.get(k) is not None for k in LIGHT_FIELDS)
        name = str(config.get("name") or "推荐配置")
        self.apply_config(values, apply_audio=apply_audio, apply_light=apply_light,
                          verify=True, name=name)
        self._log("info", f"已套用推荐配置：{name}")

    # ── 氛围灯 ────────────────────────────────────────────────────────
    # 与 Mac 版 ControlPipeline.lightProtocolMode / Agent ColorfulLedSpec 一致
    LIGHT_MODE_PROTOCOL = {
        4: "off", 0: "lighting", 2: "solid", 1: "ambient", 3: "cycle",
    }

    def set_light(self, mode: Optional[int] = None, illumination: Optional[int] = None,
                  color_temp: Optional[int] = None, color_value: Optional[int] = None) -> None:
        if self._writes_blocked("氛围灯设置"):
            return
        # HIDL 每次写入的是整套 mode/color，未变更的字段必须用当前已确认值补齐，
        # 否则切换模式会把亮度/色温/颜色重置为 Agent 默认值。
        with self._lock:
            snap = self.snapshot
            cur_mode = snap.light_mode
            cur_illum = snap.light_illumination if snap.light_illumination is not None else 9
            cur_temp = snap.light_color_temp if snap.light_color_temp is not None else 1
            cur_color = snap.light_color_value if snap.light_color_value is not None else 0

        if mode is not None:
            if mode not in self.LIGHT_MODE_PROTOCOL:
                raise ValueError(f"不支持的氛围灯模式：{mode}")
            proto_mode = self.LIGHT_MODE_PROTOCOL[mode]
        else:
            effective = cur_mode
            if effective is None or effective == 4:
                effective = 2 if color_value is not None and color_temp is None else 0
            proto_mode = self.LIGHT_MODE_PROTOCOL.get(effective, "lighting")

        params: dict[str, Any] = {
            "mode": proto_mode,
            "illumination": max(0, min(14, int(illumination if illumination is not None else cur_illum))),
            "colorTemp": max(0, min(2, int(color_temp if color_temp is not None else cur_temp))),
            "colorValue": max(0, min(4, int(color_value if color_value is not None else cur_color))),
        }
        self._req("light.set", params, timeout=12.0)
        for key, val in (("atmosphere_light_switcher_pm2", mode),
                         ("atmosphere_light_illumination", illumination),
                         ("atmosphere_light_color_temp", color_temp),
                         ("atmosphere_light_color_value", color_value)):
            if val is not None:
                try:
                    self.set_setting(key, val)
                except Exception:
                    pass
        with self._lock:
            for attr, val in (("light_mode", mode), ("light_illumination", illumination),
                              ("light_color_temp", color_temp), ("light_color_value", color_value)):
                if val is not None:
                    setattr(self.snapshot, attr, val)
        self._notify()

    # ── USB-C ─────────────────────────────────────────────────────────
    def set_usbc(self, usb_c_type: Optional[int] = None,
                 usb_power_supply: Optional[int] = None) -> None:
        if self._writes_blocked("USB-C 设置"):
            return
        params: dict[str, Any] = {}
        if usb_c_type is not None:
            params["usbCType"] = int(usb_c_type)
        if usb_power_supply is not None:
            params["usbPowerSupply"] = int(usb_power_supply)
        self._req("usbCSet", params, timeout=10.0)
        with self._lock:
            if usb_c_type is not None:
                self.snapshot.usb_c_type = usb_c_type
            if usb_power_supply is not None:
                self.snapshot.usb_power_supply = usb_power_supply
        self._notify()
