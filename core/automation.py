"""画质预设、定时任务与自动化联动（支持多显示器同步应用）。"""

from __future__ import annotations

import json
import re
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Callable, Optional

from . import catalog as C
from . import windows_hdr as WIN_HDR
from .credentials import APP_DIR, load_settings, save_settings
from .pipeline import MonitorController
from .snapshot import AUDIO_FIELDS, LIGHT_FIELDS, Snapshot, compare_values

PROFILES_FILE = APP_DIR / "profiles.json"
RULES_FILE = APP_DIR / "rules.json"

HHMM_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")


def valid_hhmm(value: str) -> bool:
    return bool(HHMM_RE.fullmatch(value or ""))


def hhmm_to_minutes(value: str) -> int:
    h, m = map(int, (value or "00:00").split(":"))
    return h * 60 + m


def _rule_segments(rule: "ScheduleRule") -> list[tuple[int, int]]:
    """返回规则覆盖的 [start, end) 分钟区间；跨午夜拆成两段。"""
    if not valid_hhmm(rule.start) or not valid_hhmm(rule.end):
        return []
    s, e = hhmm_to_minutes(rule.start), hhmm_to_minutes(rule.end)
    if s < e:
        return [(s, e)]
    if s > e:
        return [(s, 1440), (0, e)]
    return []


def rules_overlap(a: "ScheduleRule", b: "ScheduleRule") -> bool:
    """两条每日时间段规则是否存在重叠（支持跨午夜）。"""
    for s1, e1 in _rule_segments(a):
        for s2, e2 in _rule_segments(b):
            if max(s1, s2) < min(e1, e2):
                return True
    return False


def sort_rules(rules: list["ScheduleRule"]) -> list["ScheduleRule"]:
    """按开始时间（再按结束时间）排序，保证列表与时间线展示一致。"""
    return sorted(
        rules,
        key=lambda r: (hhmm_to_minutes(r.start) if valid_hhmm(r.start) else 1441,
                       hhmm_to_minutes(r.end) if valid_hhmm(r.end) else 1441,
                       r.id),
    )


def find_conflict(candidate: "ScheduleRule", rules: list["ScheduleRule"],
                  exclude_id: Optional[str] = None) -> Optional["ScheduleRule"]:
    """在已有启用规则中查找与 candidate 时间重叠的第一条规则。"""
    if not getattr(candidate, "enabled", True):
        return None
    for rule in sort_rules(list(rules)):
        if exclude_id and rule.id == exclude_id:
            continue
        if rule.id == candidate.id:
            continue
        if not rule.enabled:
            continue
        if rules_overlap(candidate, rule):
            return rule
    return None


def conflict_ids(rules: list["ScheduleRule"]) -> set[str]:
    """返回与其它启用规则时间冲突的规则 id 集合（界面标记与提示用）。"""
    enabled = [r for r in sort_rules(list(rules)) if r.enabled]
    out: set[str] = set()
    for i, a in enumerate(enabled):
        for b in enabled[i + 1:]:
            if rules_overlap(a, b):
                out.add(a.id)
                out.add(b.id)
    return out


@dataclass
class ScheduleRule:
    """每日时间段规则：在 start–end 窗口内应用指定预设，离开窗口恢复原方案。"""
    id: str
    profile_name: str
    start: str = "08:00"
    end: str = "19:00"
    enabled: bool = True


@dataclass
class ScheduleSession:
    rule_id: str
    profile_name: str
    previous_profile_name: Optional[str] = None


def load_rules() -> list[ScheduleRule]:
    if not RULES_FILE.exists():
        return []
    try:
        data = json.loads(RULES_FILE.read_text(encoding="utf-8"))
        return sort_rules([ScheduleRule(**item) for item in data.get("rules", [])])
    except Exception:
        return []


def load_schedule_session() -> Optional[ScheduleSession]:
    if not RULES_FILE.exists():
        return None
    try:
        data = json.loads(RULES_FILE.read_text(encoding="utf-8"))
        sess = data.get("session")
        return ScheduleSession(**sess) if sess else None
    except Exception:
        return None


_KEEP_SESSION = object()


def save_rules(rules: list[ScheduleRule],
               session: Optional[ScheduleSession] = _KEEP_SESSION) -> None:
    """保存定时任务；session 省略时沿用已有会话，显式传 None 则重置会话。"""
    APP_DIR.mkdir(parents=True, exist_ok=True)
    if session is _KEEP_SESSION:
        try:
            session = load_schedule_session() if RULES_FILE.exists() else None
        except Exception:
            session = None
    payload = {
        "rules": [asdict(r) for r in sort_rules(list(rules))],
        "session": asdict(session) if session else None,
    }
    tmp = RULES_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    import os
    os.replace(tmp, RULES_FILE)


def active_rule(rules: list[ScheduleRule], now_minute: int) -> Optional[ScheduleRule]:
    """按当前分钟返回命中的启用规则；支持跨午夜窗口。"""
    for rule in sort_rules(list(rules)):
        if not rule.enabled or not valid_hhmm(rule.start) or not valid_hhmm(rule.end):
            continue
        s, e = hhmm_to_minutes(rule.start), hhmm_to_minutes(rule.end)
        if s < e:
            hit = s <= now_minute < e
        elif s > e:
            hit = now_minute >= s or now_minute < e
        else:
            hit = False
        if hit:
            return rule
    return None


@dataclass
class Profile:
    name: str
    schedule: Optional[str] = None          # "HH:MM"，每日触发
    enabled: bool = True
    values: dict[str, object] = field(default_factory=dict)
    apply_audio: bool = True
    apply_light: bool = True


def load_profiles() -> list[Profile]:
    if not PROFILES_FILE.exists():
        return []
    try:
        data = json.loads(PROFILES_FILE.read_text(encoding="utf-8"))
        return [Profile(**item) for item in data]
    except Exception:
        return []


def save_profiles(profiles: list[Profile]) -> None:
    APP_DIR.mkdir(parents=True, exist_ok=True)
    tmp = PROFILES_FILE.with_suffix(".tmp")
    tmp.write_text(
        json.dumps([asdict(p) for p in profiles], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    import os
    os.replace(tmp, PROFILES_FILE)


CAPTURE_FIELDS = [
    "picture_mode", "local_dimming", "hdr_tone_mapping", "color_temp",
    "red_gain", "green_gain", "blue_gain", "color_space", "response_time",
    "contrast", "brightness", "saturation", "sharpness", "hue",
    "dynamic_definition", "low_blue_light", "gamma", "gamma_offset",
    "black_stretch", "hdmi_rgb_range", "backlight", "volume", "muted",
    "light_mode", "light_illumination", "light_color_temp", "light_color_value",
    "sound_mode", "audio_output_device",
    "dap_surround", "dap_dialogue_enhance", "dap_bass_enhance",
    "eq_band_120", "eq_band_500", "eq_band_1500", "eq_band_4500", "eq_band_10000",
]


def capture(snapshot: Snapshot) -> dict[str, object]:
    return {k: getattr(snapshot, k) for k in CAPTURE_FIELDS if getattr(snapshot, k) is not None}


def profile_summary(profile: Profile) -> str:
    from . import catalog as C

    v = profile.values
    parts = []
    if v.get("picture_mode") is not None:
        parts.append(C.SCENE_LABELS.get(int(v["picture_mode"]), str(v["picture_mode"])))
    if v.get("contrast") is not None:
        parts.append(f"对比度 {v['contrast']}")
    if v.get("backlight") is not None:
        parts.append(f"背光 {v['backlight']}")
    if v.get("color_temp") is not None:
        parts.append(f"色温 {C.label(C.COLOR_TEMP_OPTIONS, v['color_temp'])}")
    if v.get("local_dimming") is not None:
        parts.append(f"精密控光 {C.label(C.LOCAL_DIMMING_OPTIONS, v['local_dimming'])}")
    if v.get("volume") is not None:
        parts.append(f"音量 {v['volume']}")
    return " · ".join(parts) or f"{len(v)} 项参数"


def profile_domain_mismatch(profile: Profile,
                            signal_is_hdr: Optional[bool]) -> Optional[str]:
    """预设画面模式与当前 HDR/SDR 信号域不一致时返回中文原因，否则 None。"""
    if signal_is_hdr is None:
        return None
    mode = profile.values.get("picture_mode")
    if mode is None:
        return None
    try:
        mode = int(mode)
    except (TypeError, ValueError):
        return None
    want_hdr = C.is_hdr_mode(mode)
    if want_hdr == bool(signal_is_hdr):
        return None
    return (f"当前信号为 {'HDR' if signal_is_hdr else 'SDR'}，"
            f"预设「{profile.name}」为 {'HDR' if want_hdr else 'SDR'} 画面模式")


def profile_target_hdr(profile: Profile) -> Optional[bool]:
    """预设期望的 Windows HDR 信号域；未指定画面模式时返回 None。"""
    mode = profile.values.get("picture_mode")
    if mode is None:
        return None
    try:
        return C.is_hdr_mode(int(mode))
    except (TypeError, ValueError):
        return None


def auto_hdr_switch_enabled() -> bool:
    """是否允许套用预设/定时任务时自动切换 Windows HDR（默认开启）。"""
    try:
        return bool(load_settings().get("auto_switch_windows_hdr", True))
    except Exception:
        return True


_AUDIO_FIELDS = AUDIO_FIELDS
_LIGHT_FIELDS = LIGHT_FIELDS


def conflict_items(profile: Profile, snapshot: Snapshot) -> list[tuple[str, object, object]]:
    """比较当前状态与预设目标值，返回不一致的 (字段, 期望, 实际) 列表。

    亮度跟随（hdr_dimming_link）开启时，精密控光由「标准设置」接管，
    场景预设里的 local_dimming 不参与冲突判断。
    """
    skip = ("local_dimming",) if load_settings().get("hdr_dimming_link") else ()
    return compare_values(snapshot, profile.values, profile.apply_audio,
                          profile.apply_light, skip=skip)


def conflict_fields(profile: Profile, snapshot: Snapshot) -> list[str]:
    """比较当前状态与预设目标值，返回不一致且可回读校验的字段列表。"""
    return [key for key, _, _ in conflict_items(profile, snapshot)]


class AutomationEngine:
    """定时任务调度 + HDR 精密控光联动，按 DisplayManager 同步范围执行。"""

    # 偏差回读检查间隔：界面上的手动调整会通过快照回调即时反映到提示条，
    # 这里只需低频回读设备以发现 OSD/遥控器等外部改动，避免每 3 秒轮询导致界面反复刷新
    ENFORCE_INTERVAL = 12.0

    def __init__(self, manager, on_log: Optional[Callable[[str, str], None]] = None,
                 on_profile_applied: Optional[Callable[[str], None]] = None):
        self.manager = manager
        self.on_log = on_log
        self.on_profile_applied = on_profile_applied
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._last_fired: dict[str, str] = {}
        self._last_link_want: dict[str, int] = {}
        self._domain_lock = threading.RLock()
        self._bootstrapped = False          # 启动后是否已完成首次规则协调
        self._override_logged: Optional[str] = None
        self._last_enforce_at = 0.0
        # 仅关画面（假熄屏）期间暂停自动套用与回读：面板已断光，避免无意义的写入与状态误判
        self.screen_off_online = False
        # 远程桌面会话配置冻结：冻结期间不套用预设、不协调定时任务、不做 HDR / 精密控光联动
        self._frozen = False
        # 当前会话暂时无法切换 Windows HDR（已断开的远程会话 / 非交互式会话）时暂缓的预设名
        self._domain_pending: Optional[str] = None
        self._domain_pending_key: Optional[str] = None
        self._domain_deferred = False

    def set_screen_off_online(self, on: bool) -> None:
        self.screen_off_online = bool(on)

    def set_frozen(self, frozen: bool) -> None:
        """远程桌面会话期间冻结 / 解冻自动化（预设、定时任务、HDR 与精密控光联动）。"""
        self._frozen = bool(frozen)

    @property
    def frozen(self) -> bool:
        return self._frozen

    def resume_after_freeze(self, reason: str = "退出远程") -> None:
        """解除远程会话冻结后恢复原自动化逻辑：按当前生效的定时任务重新套用预设。"""
        self._frozen = False
        if self.screen_off_online:
            return
        if not self._bootstrapped:
            self.reconcile_rules()
            return
        if self.restore_active_if_any(reason):
            return
        try:
            self.enforce_active_rule()
        except Exception as exc:
            self._log("warn", f"退出远程后恢复自动化逻辑异常：{exc}")

    def _log(self, level: str, msg: str) -> None:
        if self.on_log:
            try:
                self.on_log(level, msg)
            except Exception:
                pass

    def _notify_profile_applied(self, name: str) -> None:
        """预设套用成功后通知界面（手动 / 定时 / 启动恢复 / 重连共用）。"""
        if self.on_profile_applied:
            try:
                self.on_profile_applied(name)
            except Exception:
                pass

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="gpro-automation")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.wait(3.0):
            try:
                self._tick()
            except Exception as exc:
                self._log("warn", f"定时任务异常：{exc}")

    def _tick(self) -> None:
        if self.screen_off_online or self._frozen:
            return
        now = time.localtime()
        hhmm = f"{now.tm_hour:02d}:{now.tm_min:02d}"
        # 兼容旧版单点触发预设
        for profile in load_profiles():
            if not profile.enabled or not profile.schedule:
                continue
            if profile.schedule == hhmm and self._last_fired.get(profile.name) != hhmm:
                self._last_fired[profile.name] = hhmm
                self._log("info", f"定时任务触发：{profile.name} ({hhmm})")
                threading.Thread(
                    target=self.apply_profile, args=(profile,), daemon=True
                ).start()

        # 新版时间段规则（与 Mac 版 ProfileScheduleWindow 一致）
        try:
            self.reconcile_rules()
        except Exception as exc:
            self._log("warn", f"时间段规则检查异常：{exc}")

        # 检测与生效任务的偏差：只标记为「临时手动调整」，不自动回弹。
        # 设备回读按 ENFORCE_INTERVAL 节流，避免每 3 秒整组刷新导致界面抖动。
        now_mono = time.monotonic()
        if now_mono - self._last_enforce_at >= self.ENFORCE_INTERVAL:
            self._last_enforce_at = now_mono
            try:
                self.enforce_active_rule()
            except Exception as exc:
                self._log("warn", f"定时任务偏差检测异常：{exc}")

        # HDR / SDR 精密控光联动
        settings = load_settings()
        if not settings.get("hdr_dimming_link", False):
            return
        target = int(settings.get("hdr_dimming_level", 3))
        sdr_target = int(settings.get("sdr_dimming_level", 2))
        for ctrl in self.manager.targets():
            snap = ctrl.snapshot
            if snap.signal_is_hdr is None or snap.local_dimming is None:
                continue
            want = target if snap.signal_is_hdr else sdr_target
            key = ctrl.client.device_id.lower()
            if self._last_link_want.get(key) == want and snap.local_dimming == want:
                continue
            if snap.local_dimming != want:
                try:
                    self._apply_dimming(ctrl, want)
                    self._last_link_want[key] = want
                    self._log("info", f"信号域联动 {'HDR' if snap.signal_is_hdr else 'SDR'} → 精密控光 {want}")
                except Exception as exc:
                    self._log("warn", f"精密控光联动失败：{exc}")

    @staticmethod
    def _apply_dimming(ctrl: MonitorController, want: int) -> None:
        ctrl.set_picture_jni_field(
            "local_dimming", want,
            settings_keys=["picture_local_dimming", "tv_picture_video_local_dimming"],
        )

    def reconcile_rules(self) -> None:
        """协调时间段规则：进入窗口应用目标预设，离开全部窗口恢复原方案。

        启动（或首次连上显示器）时即使上次会话已记录同一生效任务，也会
        强制重新套用一次，确保退出/重启后的临时手动调整被清除。
        """
        if self._frozen:
            self._log("debug", "远程桌面会话配置冻结中：跳过定时任务协调")
            return
        now = time.localtime()
        now_min = now.tm_hour * 60 + now.tm_min
        rules = load_rules()
        wanted = active_rule(rules, now_min)
        sess = load_schedule_session()
        startup = not self._bootstrapped
        profiles = {p.name: p for p in load_profiles()}
        settings = load_settings()
        targets = self.manager.targets()

        if wanted:
            target = profiles.get(wanted.profile_name)
            if target is None:
                self._log("warn", f"定时任务目标预设不存在：{wanted.profile_name}")
                self._bootstrapped = True
                return
            same = bool(sess and sess.rule_id == wanted.id
                        and sess.profile_name == wanted.profile_name)
            if same and not startup:
                return
            if same and startup and not targets:
                # 启动时尚未连接显示器：保留状态，等连接后由启动恢复套用
                return
            prev = sess.previous_profile_name if sess else settings.get("active_profile_name")
            if not same:
                save_rules(rules, ScheduleSession(wanted.id, wanted.profile_name, prev))
                settings["active_profile_name"] = wanted.profile_name
                save_settings(settings)
            self._bootstrapped = True
            self._override_logged = None
            self.apply_profile(target)
            if same:
                self._log("info", f"启动时恢复定时任务预设：{wanted.profile_name}")
            else:
                self._log("info", f"定时任务进入窗口：{wanted.start}–{wanted.end} → {wanted.profile_name}")
            return

        self._bootstrapped = True
        if sess is None:
            return
        save_rules(rules, None)
        prev = sess.previous_profile_name
        if prev and prev in profiles:
            self.apply_profile(profiles[prev])
            settings["active_profile_name"] = prev
            save_settings(settings)
            self._log("info", f"定时任务离开窗口，恢复原方案：{prev}")

    def notify_connected(self) -> None:
        """显示器连接 / 重连后：首次连接时补套生效预设；已存在临时手动调整时
        保持用户设置，不因短暂断线重连而把手动调整覆盖回预设。远程会话配置
        冻结期间不做任何套用。"""
        try:
            if self._frozen:
                self._log("info", "显示器已连接：远程桌面会话中已冻结全部配置，跳过重新套用预设")
                return
            if not self._bootstrapped:
                self.reconcile_rules()
                return
            if self.screen_off_online:
                self._log("info", "显示器已连接：面板处于仅关画面，暂不重新套用预设")
                return
            if self._domain_pending:
                self._log(
                    "info",
                    f"显示器已连接：当前会话暂无法切换 Windows HDR，"
                    f"继续暂缓套用「{self._domain_pending}」")
                return
            now = time.localtime()
            wanted = active_rule(load_rules(), now.tm_hour * 60 + now.tm_min)
            if wanted is not None and self._override_logged:
                profile = {p.name: p for p in load_profiles()}.get(wanted.profile_name)
                name = profile.name if profile else wanted.profile_name
                self._log(
                    "info",
                    f"显示器已连接：保持当前临时手动调整，不重新套用「{name}」"
                    "（点击「恢复自动化预设」可还原）")
                return
            self.restore_active_if_any("显示器已连接")
        except Exception as exc:
            self._log("warn", f"连接后恢复自动化预设失败：{exc}")

    def restore_active_if_any(self, reason: str = "恢复自动化预设") -> bool:
        """按当前生效中的定时任务重新套用一次预设（按钮 / 退出 / 重连共用）。"""
        if self._frozen:
            self._log("info", "远程桌面会话中已冻结全部配置，跳过恢复自动化预设")
            return False
        now = time.localtime()
        wanted = active_rule(load_rules(), now.tm_hour * 60 + now.tm_min)
        if wanted is None:
            return False
        profile = {p.name: p for p in load_profiles()}.get(wanted.profile_name)
        if profile is None:
            self._log("warn", f"定时任务目标预设不存在：{wanted.profile_name}")
            return False
        self._log(
            "info",
            f"{reason}：按定时任务「{wanted.start}–{wanted.end} → {profile.name}」重新套用预设")
        results = self.apply_profile(profile)
        self._override_logged = None
        return bool(results) and all(v is None for v in results.values())

    def has_deferred_domain(self) -> bool:
        """是否存在因当前会话无法切换 Windows HDR 而暂缓的预设套用。"""
        return bool(self._domain_pending)

    def retry_deferred(self, reason: str = "进入本地控制台会话") -> bool:
        """会话恢复可交互后，重新套用此前因无法切换 Windows HDR 而暂缓的预设。"""
        if self._frozen or self.screen_off_online or not self._domain_pending:
            return False
        now = time.localtime()
        if active_rule(load_rules(), now.tm_hour * 60 + now.tm_min) is None:
            # 没有生效中的定时任务：暂缓项已无意义
            self._domain_pending = None
            self._domain_pending_key = None
            return False
        if self.restore_active_if_any(reason):
            self._domain_pending = None
            self._domain_pending_key = None
            return True
        return False

    def active_override(self) -> tuple[Optional[ScheduleRule], Optional[Profile],
                                       list[tuple[str, object, object]]]:
        """返回生效任务与当前状态的偏差（临时手动调整项）；无偏差时列表为空。"""
        now = time.localtime()
        wanted = active_rule(load_rules(), now.tm_hour * 60 + now.tm_min)
        if wanted is None:
            return None, None, []
        profile = {p.name: p for p in load_profiles()}.get(wanted.profile_name)
        if profile is None:
            return wanted, None, []
        targets = self.manager.targets()
        if not targets:
            return wanted, profile, []
        snap = targets[0].snapshot
        items: list[tuple[str, object, object]] = list(conflict_items(profile, snap))
        if profile_domain_mismatch(profile, snap.signal_is_hdr):
            items.append(("signal_is_hdr", profile_target_hdr(profile), snap.signal_is_hdr))
        return wanted, profile, items

    @staticmethod
    def _refresh_for_profile(ctrl: MonitorController, profile: Profile) -> None:
        """在比对冲突前回读所需作用域，避免用旧快照误判。"""
        vals = profile.values
        try:
            ctrl.refresh("overview", wait=True)
        except Exception:
            pass
        if any(vals.get(k) is not None for k in ("mode_320hz", "freesync")):
            try:
                ctrl.refresh("game", wait=True)
            except Exception:
                pass
        if profile.apply_light and any(vals.get(k) is not None for k in _LIGHT_FIELDS):
            try:
                ctrl.refresh("light", wait=True)
            except Exception:
                pass
        if profile.apply_audio and any(
                vals.get(k) is not None for k in _AUDIO_FIELDS):
            try:
                ctrl.refresh("audio", wait=True)
            except Exception:
                pass

    def ensure_profile_domain(self, profile: Profile,
                              targets: Optional[list[MonitorController]] = None
                              ) -> tuple[bool, Optional[str]]:
        """保证系统输出信号域与预设的画面模式一致，并回读校验。

        返回 (ok, reason)。当信号域已经一致时直接成功；
        不一致且允许自动切换时调用 Windows HDR 开关，并等待显示器
        `video.info.isHDR` 回读为新域；不支持或失败则返回中文原因，调用方
        不得继续写入跨域画面模式。
        """
        want_hdr = profile_target_hdr(profile)
        if want_hdr is None:
            return True, None
        self._domain_deferred = False
        if self._frozen:
            return False, "远程桌面会话中已冻结全部配置写入，暂不能切换信号域"
        ctrls = list(targets if targets is not None else self.manager.targets())
        if not ctrls:
            return True, None
        with self._domain_lock:
            signals = [c.snapshot.signal_is_hdr for c in ctrls]
            if any(s is None for s in signals):
                for c in ctrls:
                    c.wait_signal_domain(want_hdr, timeout=1.2, interval=0.15)
                signals = [c.snapshot.signal_is_hdr for c in ctrls]
            if all(s == want_hdr for s in signals):
                return True, None
            if not auto_hdr_switch_enabled():
                return False, ("当前显示器信号域与预设不一致，且已关闭"
                               "「自动切换 Windows HDR」；请手动切换信号域")
            if WIN_HDR.session_blocks_hdr_switch():
                # 已断开的远程桌面会话 / 非交互式会话：DisplayConfig 不可用，
                # 不是永久失败，进入本地控制台会话后由 retry_deferred 自动补套
                self._domain_deferred = True
                return False, WIN_HDR.NON_INTERACTIVE_SESSION_ERROR
            state = WIN_HDR.query()
            if not state.supported:
                detail = state.error or "当前显示器或系统不支持 Windows HDR 切换"
                if self._hdr_switch_deferred(detail):
                    self._domain_deferred = True
                    return False, f"暂无法切换 Windows HDR：{detail}"
                return False, f"无法自动切换 Windows HDR：{detail}"
            domain_text = "HDR" if want_hdr else "SDR"
            with WIN_HDR.action_lock():
                state = WIN_HDR.query()
                if not state.supported:
                    detail = state.error or "当前显示器不支持"
                    if self._hdr_switch_deferred(detail):
                        self._domain_deferred = True
                        return False, f"暂无法切换 Windows HDR：{detail}"
                    return False, f"无法自动切换 Windows HDR：{detail}"
                if state.enabled != want_hdr:
                    self._log(
                        "info",
                        f"联动切换：为匹配预设「{profile.name}」，正在"
                        f"{'开启' if want_hdr else '关闭'} Windows HDR")
                else:
                    self._log(
                        "info",
                        f"Windows HDR 已为{'开启' if want_hdr else '关闭'}，"
                        "校验并等待显示器信号域回读一致")
                try:
                    state = WIN_HDR.set_enabled(want_hdr, wait=True)
                except Exception as exc:
                    if self._hdr_switch_deferred(str(exc)):
                        self._domain_deferred = True
                        return False, f"暂无法切换 Windows HDR：{exc}"
                    return False, f"切换 Windows HDR 失败：{exc}"
                if bool(state.enabled) != want_hdr:
                    return False, (
                        f"Windows HDR 回读校验失败：期望{'开启' if want_hdr else '关闭'}，"
                        f"系统报告{'开启' if state.enabled else '关闭'}")
                failed: list[str] = []
                for c in ctrls:
                    if not c.wait_signal_domain(want_hdr, timeout=6.0):
                        failed.append(c.client.device_id[:8])
                if failed:
                    return (
                        False,
                        f"Windows HDR 已{'开启' if want_hdr else '关闭'}，但显示器 "
                        f"{', '.join(failed)} 信号域回读仍不是 {domain_text}")
                self._log(
                    "info",
                    f"信号域联动完成：Windows HDR {'开启' if want_hdr else '关闭'}，"
                    f"显示器信号回读为 {domain_text}")
                return True, None

    @staticmethod
    def _hdr_switch_deferred(detail: str) -> bool:
        """错误是否属于「当前会话暂时无法切换 Windows HDR」（非交互式 / 远程会话）。"""
        low = str(detail or "").lower()
        return any(k in low for k in (
            "交互式", "没有权限访问当前桌面会话", "远程桌面会话",
            "code=5", "access is denied"))

    def enforce_active_rule(self) -> None:
        """检测与生效定时任务不一致的临时手动调整，只记录日志不自动回弹。

        规则：概览 / 浮窗 / 游戏页 / 显示页的手动调整在时段内允许生效并
        保留为一次性临时调整；退出、重启、切换任务或点击「恢复自动化预设」
        时再还原为自动化预设。
        """
        if self._frozen:
            return
        if self._domain_pending:
            # 信号域切换被暂缓（非交互式会话）：此时的不一致不是用户手动调整，不提示
            return
        now = time.localtime()
        wanted = active_rule(load_rules(), now.tm_hour * 60 + now.tm_min)
        if wanted is None:
            self._override_logged = None
            return
        profile = {p.name: p for p in load_profiles()}.get(wanted.profile_name)
        if profile is None:
            return
        for ctrl in self.manager.targets():
            try:
                self._refresh_for_profile(ctrl, profile)
            except Exception:
                pass
        _, _, items = self.active_override()
        if not items:
            self._override_logged = None
            return
        key = f"{wanted.id}:{wanted.profile_name}:" + ",".join(k for k, _, _ in items)
        if key == self._override_logged:
            return
        self._override_logged = key
        detail = "、".join(
            f"{C.field_label(k)}（期望 {C.format_value(k, w)}，实际 {C.format_value(k, c)}）"
            for k, w, c in items[:5])
        more = f" 等 {len(items)} 项" if len(items) > 5 else ""
        self._log(
            "info",
            f"检测到临时手动调整，与定时任务「{wanted.start}–{wanted.end} → {profile.name}」"
            f"不一致（{detail}{more}）；当前保持手动设置，重启、切换任务或点击"
            "「恢复自动化预设」后还原")

    def apply_profile(self, profile: Profile) -> dict[str, Optional[str]]:
        """同步应用到当前同步范围内的所有显示器（必要时先联动 Windows HDR）。"""
        results: dict[str, Optional[str]] = {}
        if self._frozen:
            self._log(
                "info",
                f"远程桌面会话中已冻结全部配置，跳过应用画质方案「{profile.name}」")
            return results
        targets = self.manager.targets()
        ok, reason = self.ensure_profile_domain(profile, targets)
        if not ok:
            if self._domain_deferred:
                # 当前会话无法切换 Windows HDR：暂缓套用（不是失败，也不是手动调整），
                # 进入本地控制台会话后由 retry_deferred 自动补套
                self._domain_deferred = False
                mark = f"{profile.name}|{reason}"
                first = self._domain_pending_key != mark
                self._domain_pending = profile.name
                self._domain_pending_key = mark
                if first:
                    self._log(
                        "info",
                        f"暂缓套用「{profile.name}」：{reason}；进入本地控制台会话后自动套用")
                return results
            self._domain_pending = None
            self._domain_pending_key = None
            for ctrl in targets:
                results[ctrl.client.device_id.lower()] = reason or "信号域不匹配"
            self._log("error", f"应用方案 {profile.name} 失败：{reason}")
            return results
        for ctrl in targets:
            key = ctrl.client.device_id.lower()
            try:
                self._apply_one(profile, ctrl)
                results[key] = None
            except Exception as exc:
                results[key] = str(exc)
                self._log("error", f"应用方案 {profile.name} 失败：{exc}")
        if results and all(v is None for v in results.values()):
            self._domain_pending = None
            self._domain_pending_key = None
            scope = "全部显示器" if len(results) > 1 else "显示器"
            self._log("info", f"已应用画质方案「{profile.name}」到 {scope}")
            try:
                settings = load_settings()
                if settings.get("active_profile_name") != profile.name:
                    settings["active_profile_name"] = profile.name
                    save_settings(settings)
            except Exception:
                pass
            self._notify_profile_applied(profile.name)
        return results

    @staticmethod
    def _apply_one(profile: Profile, ctrl: MonitorController) -> None:
        # 与 AI 推荐共用统一写入通道：安全顺序写入 + 回读逐项核对
        ctrl.apply_config(
            profile.values,
            apply_audio=profile.apply_audio,
            apply_light=profile.apply_light,
            verify=True,
            name=profile.name,
        )
