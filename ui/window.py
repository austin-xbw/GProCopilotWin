"""主窗口：按 Mac 版 GPro Copilot 的页面结构、卡片分组与视觉重新实现。

布局要点：
- QStackedWidget 严格单页显示，每页独立 QScrollArea，杜绝页面叠加
- 主窗口不透明自绘渐变背景，杜绝 DWM 透明合成残影与黑条
- 7 个页面：概览 / 显示 / 声音 / 游戏 / 氛围灯 / 自动化 / 设置
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable, Optional

from PyQt6.QtCore import Qt, QSize, QThread, QTime, QTimer, QObject, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPixmap
from PyQt6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QTextEdit,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from core import automation as AUTO
from core import catalog as C
from core import config_io as CFG
from core import provisioning as PROV
from core import recommend as AI_RECO
from core import screen_off as SCREEN_OFF
from core import windows_hdr as WIN_HDR
from core.credentials import AgentCredentials, load_credentials, load_settings, save_settings
from core.logging import LOGGER
from core.pipeline import MonitorController
from core.protocol import AgentClient
from core.session import DisplayManager, DisplaySession
from core.snapshot import AUDIO_FIELDS, LIGHT_FIELDS, Snapshot
from .dialogs import AppleDialog, ConfirmDialog, styled_combo
from .icons import IconLabel, make_icon, source_icon_name
from .quick_panel import QuickPanel
from .raw_input import (LocalInputWatcher, foreground_blocks_raw_input,
                        is_remote_session, remote_session_active,
                        session_connect_state)
from .theme import apply_window_backdrop, build_qss, is_system_dark, paint_app_background, palette
from .widgets import (
    Banner, Card, ClickableFrame, ControlPicker, ControlSlider, ControlSpin, ControlToggle, DisplayIcon,
    Divider, ElidedLabel, GridPicker, Helper, OptionButtonRow, PageHeader, PairRow,
    ScheduleTimeline, SectionLabel, SegmentedPicker, StatusDot, StatusPill, ToggleSwitch,
    VDivider,
)


class UiBridge(QObject):
    """后台线程 → GUI 主线程的信号桥，杜绝跨线程直接操作 QWidget。"""

    snapshot_arrived = pyqtSignal(str, object)
    log_arrived = pyqtSignal(str, str)
    status_arrived = pyqtSignal(str)
    reconnected = pyqtSignal(str)
    preset_applied = pyqtSignal(str)
    hdr_arrived = pyqtSignal(object)
    hdr_busy = pyqtSignal(bool)
    agent_upgrade = pyqtSignal(str, str, str)
    agent_uninstalled = pyqtSignal(str, bool, str)


class ProfileDialog(AppleDialog):
    """修改场景预设的关键参数（Apple 风格表单）。"""

    def __init__(self, profile, parent=None):
        super().__init__(f"修改场景预设 · {profile.name}",
                         "调整此场景预设保存的画面、声音与氛围灯参数", parent)
        self.setMinimumWidth(460)
        self.profile = profile
        v = profile.values
        self._had = set(v.keys())

        self.ed_name = QLineEdit(profile.name)
        self.add_row("预设名称", self.ed_name)
        self.ed_mode = styled_combo(C.SDR_MODES + C.HDR_MODES, v.get("picture_mode"))
        self.add_row("画面模式", self.ed_mode)
        self.ed_hdr_tone = styled_combo(C.HDR_TONE_OPTIONS, v.get("hdr_tone_mapping"))
        self.add_row("HDR 色调映射", self.ed_hdr_tone)
        self.ed_dimming = styled_combo(C.LOCAL_DIMMING_OPTIONS, v.get("local_dimming"))
        self.add_row("精密控光", self.ed_dimming)
        self.ed_color_temp = styled_combo(C.COLOR_TEMP_OPTIONS, v.get("color_temp"))
        self.add_row("色温", self.ed_color_temp)
        self.ed_color_space = styled_combo(C.GAMUT_OPTIONS, v.get("color_space"))
        self.add_row("色域", self.ed_color_space)
        self.ed_response = styled_combo(C.RESPONSE_TIME_OPTIONS, v.get("response_time"))
        self.add_row("响应时间", self.ed_response)
        self.ed_low_blue = styled_combo(C.LOW_BLUE_LIGHT_OPTIONS, v.get("low_blue_light"))
        self.add_row("低蓝光", self.ed_low_blue)
        self.ed_gamma_offset = styled_combo(C.GAMMA_OFFSET_OPTIONS, v.get("gamma_offset"))
        self.add_row("伽马偏移", self.ed_gamma_offset)

        spin_row = QHBoxLayout()
        spin_row.setSpacing(10)
        self.ed_backlight = QSpinBox()
        self.ed_backlight.setRange(1, 100)
        self.ed_backlight.setValue(int(v.get("backlight") or 50))
        self.ed_contrast = QSpinBox()
        self.ed_contrast.setRange(0, 100)
        self.ed_contrast.setValue(int(v.get("contrast") if v.get("contrast") is not None else 50))
        self.ed_saturation = QSpinBox()
        self.ed_saturation.setRange(0, 100)
        self.ed_saturation.setValue(int(v.get("saturation") if v.get("saturation") is not None else 50))
        self.ed_sharpness = QSpinBox()
        self.ed_sharpness.setRange(0, 100)
        self.ed_sharpness.setValue(int(v.get("sharpness") if v.get("sharpness") is not None else 0))
        for lbl, sp in (("背光 %", self.ed_backlight), ("对比度", self.ed_contrast),
                        ("饱和度", self.ed_saturation), ("锐度", self.ed_sharpness)):
            col = QVBoxLayout()
            col.setSpacing(2)
            l = QLabel(lbl)
            l.setObjectName("Helper")
            col.addWidget(l)
            col.addWidget(sp)
            spin_row.addLayout(col)
        self.form.addRow(QLabel("画面数值"), spin_row)

        self.ed_volume = QSpinBox()
        self.ed_volume.setRange(0, 100)
        self.ed_volume.setValue(int(v.get("volume") or 0))
        self.add_row("音量 (%)", self.ed_volume)
        self.ed_sound_mode = styled_combo(C.SOUND_MODE_OPTIONS, v.get("sound_mode"))
        self.add_row("音效模式", self.ed_sound_mode)
        self.ed_light_mode = styled_combo(C.LIGHT_MODE_OPTIONS, v.get("light_mode"))
        self.add_row("氛围灯模式", self.ed_light_mode)
        self.ed_light_bright = QSpinBox()
        self.ed_light_bright.setRange(1, 15)
        self.ed_light_bright.setValue(
            int(v.get("light_illumination") + 1) if v.get("light_illumination") is not None else 8)
        self.add_row("氛围灯亮度 (1–15)", self.ed_light_bright)
        self.ed_light_temp = styled_combo(C.LIGHT_COLOR_TEMP_OPTIONS, v.get("light_color_temp"))
        self.add_row("照明色温", self.ed_light_temp)
        self.ed_light_color = styled_combo(C.LIGHT_COLOR_OPTIONS, v.get("light_color_value"))
        self.add_row("纯色颜色", self.ed_light_color)

        opts = QHBoxLayout()
        opts.setSpacing(16)
        self.ed_audio = ToggleSwitch("应用音量与音效")
        self.ed_audio.setChecked(getattr(profile, "apply_audio", False))
        self.ed_light = ToggleSwitch("应用氛围灯")
        self.ed_light.setChecked(getattr(profile, "apply_light", False))
        opts.addWidget(self.ed_audio)
        opts.addWidget(self.ed_light)
        opts.addStretch(1)
        self.form.addRow(QLabel("套用范围"), opts)

    def validate(self) -> bool:
        if not self.ed_name.text().strip():
            QMessageBox.warning(self, "提示", "预设名称不能为空")
            return False
        return True

    def result_profile(self):
        self.profile.name = self.ed_name.text().strip() or self.profile.name
        for widget, key in ((self.ed_mode, "picture_mode"),
                            (self.ed_hdr_tone, "hdr_tone_mapping"),
                            (self.ed_dimming, "local_dimming"),
                            (self.ed_color_temp, "color_temp"),
                            (self.ed_color_space, "color_space"),
                            (self.ed_response, "response_time"),
                            (self.ed_low_blue, "low_blue_light"),
                            (self.ed_gamma_offset, "gamma_offset"),
                            (self.ed_sound_mode, "sound_mode"),
                            (self.ed_light_mode, "light_mode"),
                            (self.ed_light_temp, "light_color_temp"),
                            (self.ed_light_color, "light_color_value")):
            if key in self._had and widget.currentData() is not None:
                self.profile.values[key] = widget.currentData()
        if "backlight" in self._had:
            self.profile.values["backlight"] = self.ed_backlight.value()
        if "contrast" in self._had:
            self.profile.values["contrast"] = self.ed_contrast.value()
        if "saturation" in self._had:
            self.profile.values["saturation"] = self.ed_saturation.value()
        if "sharpness" in self._had:
            self.profile.values["sharpness"] = self.ed_sharpness.value()
        if "volume" in self._had:
            self.profile.values["volume"] = self.ed_volume.value()
        if "light_illumination" in self._had:
            self.profile.values["light_illumination"] = self.ed_light_bright.value() - 1
        self.profile.apply_audio = self.ed_audio.isChecked()
        self.profile.apply_light = self.ed_light.isChecked()
        return self.profile


class SavePresetDialog(AppleDialog):
    """AI 推荐存为场景预设：命名 + 是否同时保存当前声音 / 氛围灯配置（默认不勾）。"""

    def __init__(self, default_name: str, parent=None):
        super().__init__("存为场景预设",
                         "保存推荐的画面方案，可选是否同时带上当前声音与氛围灯配置", parent)
        self.setMinimumWidth(420)
        self.ed_name = QLineEdit(default_name)
        self.add_row("预设名称", self.ed_name)
        self.chk_audio = ToggleSwitch("同时应用当前声音配置")
        self.chk_audio.setChecked(False)
        self.chk_light = ToggleSwitch("同时应用当前氛围灯配置")
        self.chk_light.setChecked(False)
        self.form.addRow(QLabel("附加配置"), self.chk_audio)
        self.form.addRow(QLabel(""), self.chk_light)
        hint = Helper(
            "不勾选时：预设只包含画面参数，套用时保持当前音量/音效与氛围灯不变。\n"
            "勾选时：将保存此刻显示器上的音量、音效（含均衡器）或氛围灯状态，并随预设一并套用。")
        self.form.addRow(hint)

    def validate(self) -> bool:
        if not self.ed_name.text().strip():
            QMessageBox.warning(self, "提示", "预设名称不能为空")
            return False
        return True

    @property
    def name(self) -> str:
        return self.ed_name.text().strip()

    @property
    def include_audio(self) -> bool:
        return self.chk_audio.isChecked()

    @property
    def include_light(self) -> bool:
        return self.chk_light.isChecked()


class RenameDialog(AppleDialog):
    """重命名显示器：与设置页卡片风格一致的 Apple 弹窗。"""

    def __init__(self, current: str, parent=None):
        super().__init__("重命名显示器", "名称会显示在设置、概览与托盘的设备信息中", parent)
        self.setMinimumWidth(380)
        self.ed_name = QLineEdit(current)
        self.ed_name.setMaxLength(24)
        self.ed_name.setPlaceholderText("例如：主显示器 / 书房大屏")
        self.add_row("显示器名称", self.ed_name)
        self.ed_name.returnPressed.connect(self._on_ok)

    def validate(self) -> bool:
        if not self.ed_name.text().strip():
            QMessageBox.warning(self, "提示", "显示器名称不能为空")
            return False
        return True

    @property
    def name(self) -> str:
        return self.ed_name.text().strip()


class TaskDialog(AppleDialog):
    """新增/编辑定时任务：选择预设 + 每日生效时间段，自动校验冲突与信号域。"""

    def __init__(self, profiles, rule=None, parent=None, existing_rules=None,
                 signal_is_hdr=None, auto_domain_switch: bool = False):
        super().__init__("新增定时任务" if rule is None else "编辑定时任务",
                         "每日在设定时间段内自动切换到目标画质预设", parent)
        self.setMinimumWidth(400)
        self.rule = rule
        self.profiles = list(profiles)
        self._profiles_by_name = {p.name: p for p in self.profiles}
        self.existing_rules = list(existing_rules or [])
        self.signal_is_hdr = signal_is_hdr
        self.auto_domain_switch = bool(auto_domain_switch)
        names = [(p.name, p.name) for p in self.profiles]
        self.ed_profile = styled_combo(names, rule.profile_name if rule else None)
        self.add_row("切换至预设", self.ed_profile)

        self.ed_start = QTimeEdit()
        self.ed_start.setDisplayFormat("HH:mm")
        self.ed_start.setTime(QTime(8, 0) if rule is None else QTime.fromString(rule.start, "HH:mm"))
        self.add_row("开始时间", self.ed_start)

        self.ed_end = QTimeEdit()
        self.ed_end.setDisplayFormat("HH:mm")
        self.ed_end.setTime(QTime(19, 0) if rule is None else QTime.fromString(rule.end, "HH:mm"))
        self.add_row("结束时间", self.ed_end)

        self.ed_enabled = ToggleSwitch("启用此任务")
        self.ed_enabled.setChecked(rule.enabled if rule else True)
        self.form.addRow("", self.ed_enabled)

    def validate(self) -> bool:
        name = self.ed_profile.currentData()
        if not name:
            QMessageBox.warning(self, "提示",
                                "请先选择一个与当前信号域匹配的画质预设")
            return False
        profile = self._profiles_by_name.get(name)
        if (profile is not None and self.signal_is_hdr is not None
                and not self.auto_domain_switch):
            reason = AUTO.profile_domain_mismatch(profile, self.signal_is_hdr)
            if reason:
                QMessageBox.warning(self, "信号模式不匹配",
                                    reason + "，无法添加或保存此定时任务。")
                return False
        if self.ed_start.time() == self.ed_end.time():
            QMessageBox.warning(self, "时间无效", "开始时间与结束时间不能相同。")
            return False
        candidate = self.result_rule()
        conflict = AUTO.find_conflict(
            candidate, self.existing_rules,
            exclude_id=self.rule.id if self.rule else None)
        if conflict:
            QMessageBox.warning(
                self, "时间冲突",
                f"时间段 {candidate.start}–{candidate.end} 与已有任务 "
                f"{conflict.start}–{conflict.end}（{conflict.profile_name or '未选择预设'}）重叠。\n"
                "请调整时间段后再保存。")
            return False
        return True

    def result_rule(self) -> AUTO.ScheduleRule:
        import uuid
        return AUTO.ScheduleRule(
            id=self.rule.id if self.rule else uuid.uuid4().hex[:8],
            profile_name=self.ed_profile.currentData(),
            start=self.ed_start.time().toString("HH:mm"),
            end=self.ed_end.time().toString("HH:mm"),
            enabled=self.ed_enabled.isChecked(),
        )


class Worker(QThread):
    finished_ok = pyqtSignal(object)
    failed = pyqtSignal(str)
    progress = pyqtSignal(str)

    def __init__(self, fn: Callable, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self) -> None:
        try:
            self.finished_ok.emit(self._fn(self.progress.emit))
        except Exception as exc:
            self.failed.emit(str(exc))


PAGES = [
    ("overview", "概览", "快速查看并调整您的显示器设置", True, "overview"),
    ("picture", "场景预设", "管理场景预设、AI 推荐与手动画面调整", True, "picture"),
    ("audio", "声音", "音效模式、声场细节与 5 段均衡器", True, "audio"),
    ("game", "游戏", "独立手动场景：准星、竞技显示与屏幕辅助工具", True, "game"),
    ("light", "氛围灯", "显示器背部炫彩灯模式、亮度与颜色", True, "light"),
    ("automation", "自动化", "定时任务与时间线", False, "automation"),
    ("settings", "设置", "设备连接、外观偏好、配置备份与运行日志", False, "settings"),
]
PAGE_ICONS = {p[0]: p[4] for p in PAGES}

# 主窗口 Esc 关闭键：仅无修饰键（CapsLock / NumLock 等锁键不阻挡）
_ESCAPE_BLOCKING_MODIFIERS = (
    Qt.KeyboardModifier.ControlModifier
    | Qt.KeyboardModifier.AltModifier
    | Qt.KeyboardModifier.ShiftModifier
    | Qt.KeyboardModifier.MetaModifier
)


# Windows 电源广播（WM_POWERBROADCAST）子类型
WM_POWERBROADCAST = 0x0218
PBT_APMSUSPEND = 0x0004
PBT_APMRESUMESUSPEND = 0x0007
PBT_APMRESUMECRITICAL = 0x0011
PBT_APMRESUMEAUTOMATIC = 0x0012


def power_broadcast_action(wparam: int) -> Optional[str]:
    """把 WM_POWERBROADCAST 的 wParam 映射为 suspend / resume / None。"""
    if wparam == PBT_APMSUSPEND:
        return "suspend"
    if wparam in (PBT_APMRESUMESUSPEND, PBT_APMRESUMECRITICAL, PBT_APMRESUMEAUTOMATIC):
        return "resume"
    return None


def escape_should_close(*, key: int, modifiers, has_modal: bool = False,
                        has_popup: bool = False, is_editing_text: bool = False,
                        is_recording_shortcut: bool = False,
                        is_auto_repeat: bool = False) -> bool:
    """主窗口无修饰键 Esc 关闭快捷键的纯判定（对齐上游 MainWindowEscapeShortcut）。

    存在模态弹窗 / 弹出菜单 / 文本编辑 / 快捷键录制或按键连发时，Esc 交给对应
    控件处理，不关闭主窗口。
    """
    if key != Qt.Key.Key_Escape or is_auto_repeat:
        return False
    if modifiers & _ESCAPE_BLOCKING_MODIFIERS:
        return False
    return not (has_modal or has_popup or is_editing_text or is_recording_shortcut)


class MainWindow(QWidget):
    def __init__(self, icon: Optional[QIcon] = None):
        super().__init__()
        self.setWindowTitle("GPro Copilot · Redmi G Pro 27U 2026")
        self.setMinimumSize(1060, 700)
        self.resize(1220, 820)
        self.setWindowIcon(icon or QIcon())

        self.cred: Optional[AgentCredentials] = load_credentials()
        self.client: Optional[AgentClient] = None
        self.controller: Optional[MonitorController] = None
        self._worker: Optional[Worker] = None
        self._pages: dict[str, QScrollArea] = {}
        self._syncing = False
        self._agent_upgrade_states: dict[str, tuple[str, str]] = {}
        self._uninstall_busy = False
        self._hud = None
        self._tray = None
        self._active_preset_name = "未使用预设"
        try:
            _saved_active = str(load_settings().get("active_profile_name") or "").strip()
            if _saved_active and any(
                    p.name == _saved_active for p in AUTO.load_profiles()):
                self._active_preset_name = _saved_active
        except Exception:
            pass
        self._ov_mode_domain: Optional[bool] = None
        self._dark = self._is_dark()
        self._win_hdr_state = None
        self._win_hdr_busy = False
        self._win_hdr_querying = False
        self._selected_profile_name: Optional[str] = None
        # 仅关画面（假熄屏）状态：off 时面板断光但连接保持，本地物理键鼠自动点亮
        self._screen_off = False
        self._screen_off_busy = False
        self._screen_off_worker: Optional[Worker] = None
        self._screen_off_synced_host: Optional[str] = None
        self._screen_off_sync_retries = 0
        self._screen_off_activated_at = 0.0
        self._screen_off_input_base: Optional[int] = None
        self._screen_off_auto_wake = bool(load_settings().get("screen_off_auto_wake", True))
        self._screen_off_ignored_logged = False
        # 自动仅关画面：连续 N 分钟无本地物理键鼠输入后自动进入假熄屏（0 = 关闭）
        try:
            self._screen_off_auto_minutes = max(
                0, min(1440, int(load_settings().get("screen_off_auto_minutes", 10))))
        except (TypeError, ValueError):
            self._screen_off_auto_minutes = 10
        self._last_local_input_at = time.monotonic()
        self._fallback_input_tick: Optional[int] = None
        self._elevated_fallback_logged = False
        self._auto_off_await_connect = True
        # 远程桌面会话模式：活动远程会话期间冻结全部配置写入（含预设 / 定时任务 /
        # 手动调整）并自动关闭画面；退出远程后点亮画面、解冻并恢复原定时预设逻辑
        self._remote_mode = False
        self._remote_mode_logged = False
        self._remote_off_fail_at = 0.0
        self._remote_off_auto_done = False
        self._remote_restore_pending = False
        # 上次检查时会话是否可切换 Windows HDR（交互式本地会话）；用于会话恢复后重试暂缓的预设
        self._last_session_interactive: Optional[bool] = None
        self._deferred_retry_running = False

        # 跨线程 UI 桥与串行命令队列（防抖 + 顺序执行）
        self.bridge = UiBridge()
        self.bridge.snapshot_arrived.connect(self.on_snapshot)
        self.bridge.log_arrived.connect(self._append_log)
        self.bridge.status_arrived.connect(self._on_monitor_status)
        self.bridge.reconnected.connect(self._on_monitor_reconnected)
        self.bridge.preset_applied.connect(self._on_profile_applied)
        self.bridge.hdr_arrived.connect(self._on_windows_hdr_state)
        self.bridge.hdr_busy.connect(self._on_windows_hdr_busy)
        self.bridge.agent_upgrade.connect(self._on_agent_upgrade_state)
        self.bridge.agent_uninstalled.connect(self._on_uninstall_done)
        self._cmd_queue: queue.Queue = queue.Queue()
        self._cmd_timers: dict[str, QTimer] = {}
        self._pending_commands: dict[str, Callable] = {}
        threading.Thread(target=self._cmd_loop, daemon=True, name="gpro-cmd").start()

        self.manager = DisplayManager(
            on_change=lambda k, s: self.bridge.snapshot_arrived.emit(k, s),
            on_log=lambda lv, m: self.log(lv, m),
            on_status=lambda m: self.bridge.status_arrived.emit(m),
            on_reconnected=lambda k: self.bridge.reconnected.emit(k),
            agent_upgrade_state=lambda k, st, m: self.bridge.agent_upgrade.emit(k, st, m),
        )
        self.automation: Optional[AUTO.AutomationEngine] = AUTO.AutomationEngine(
            self.manager, lambda lv, m: self.log(lv, m),
            lambda name: self.bridge.preset_applied.emit(name))
        # 启动时若已处于活动远程会话：先冻结再启动自动化，避免启动预设 / 连接后补套
        # 在远程会话中写入任何配置
        try:
            self._remote_mode = bool(remote_session_active())
        except Exception:
            self._remote_mode = False
        if self._remote_mode:
            self._apply_config_freeze(True)
        self.automation.start()

        self._build_shell()
        self._build_pages()
        self._connect_actions()
        self._refresh_display_mode_hint()
        self.apply_theme()
        apply_window_backdrop(self)
        self.quick_panel = QuickPanel(self)
        self.quick_panel.set_windows_hdr_state(False, False, "检测中…", busy=True)
        self.quick_panel.show_ball()
        self._update_screen_off_ui()

        # 假熄屏期间监听键鼠输入：优先用 Raw Input 只认本地物理键鼠（远程 / 虚拟
        # 键鼠不会点亮），Raw Input 不可用时回退到 GetLastInputInfo 轮询
        self._screen_off_timer = QTimer(self)
        self._screen_off_timer.setInterval(250)
        self._screen_off_timer.timeout.connect(self._poll_screen_off_input)
        self._input_watcher = LocalInputWatcher(self)
        self._input_watcher.inputDetected.connect(self._on_screen_off_input_event)
        self._sync_input_watcher_active()

        # 无本地键鼠输入 N 分钟后自动仅关画面（每 5 秒检查一次）
        self._auto_screen_off_timer = QTimer(self)
        self._auto_screen_off_timer.setInterval(5000)
        self._auto_screen_off_timer.timeout.connect(self._check_auto_screen_off)
        self._auto_screen_off_timer.start()

        # 远程桌面会话状态监听（每秒检查）：进入远程立即冻结配置并关屏，
        # 退出远程立即点亮并恢复原定时预设逻辑
        self._remote_state_timer = QTimer(self)
        self._remote_state_timer.setInterval(1000)
        self._remote_state_timer.timeout.connect(self._check_remote_mode)
        self._remote_state_timer.start()

        # 时间线当前时间指针 / 生效任务每 30s 刷新一次
        self._timeline_timer = QTimer(self)
        self._timeline_timer.setInterval(30000)
        self._timeline_timer.timeout.connect(self._refresh_summary)
        self._timeline_timer.start()

        # Windows HDR 状态轮询（含外部在系统设置中手动切换后的同步）
        self._hdr_timer = QTimer(self)
        self._hdr_timer.setInterval(5000)
        self._hdr_timer.timeout.connect(self._refresh_windows_hdr_async)
        self._hdr_timer.start()
        QTimer.singleShot(120, self._refresh_windows_hdr_async)

        LOGGER.log("info", f"GPro Copilot for Windows 启动，已加载 {len(self.manager.sessions)} 台显示器凭据")
        if self.manager.sessions:
            self.connect_device(silent=True)

    # ── 命令串行队列 + 防抖 ───────────────────────────────────────────
    def _cmd_loop(self) -> None:
        while True:
            item = self._cmd_queue.get()
            if item is None:
                return
            fn = item
            try:
                fn()
            except Exception as exc:
                self.log("error", f"控制失败：{exc}")

    def _command(self, fn: Callable, debounce_key: str = "", delay_ms: int = 90) -> None:
        """把控制命令按 debounce_key 合并后送入串行执行队列。"""
        if not self.manager.targets():
            return
        if debounce_key:
            timer = self._cmd_timers.get(debounce_key)
            if timer is None:
                timer = QTimer(self)
                timer.setSingleShot(True)
                timer.timeout.connect(
                    lambda k=debounce_key: self._flush_command(k))
                self._cmd_timers[debounce_key] = timer
            self._pending_commands[debounce_key] = fn
            timer.start(delay_ms)
        else:
            self._cmd_queue.put(fn)

    def _flush_command(self, key: str) -> None:
        fn = self._pending_commands.pop(key, None)
        if fn is not None:
            self._cmd_queue.put(fn)

    # ── 背景与主题 ────────────────────────────────────────────────────
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        paint_app_background(self, p, getattr(self, "_dark", self._is_dark()))
        p.end()
        super().paintEvent(event)

    def _is_dark(self) -> bool:
        mode = load_settings().get("theme", "system")
        if mode == "dark":
            return True
        if mode == "light":
            return False
        return is_system_dark()

    def apply_theme(self) -> None:
        self._dark = self._is_dark()
        QApplication.instance().setStyleSheet(build_qss(self._dark))
        apply_window_backdrop(self, self._dark)
        from PyQt6.QtGui import QPalette
        qpal = QPalette()
        qpal.setColor(QPalette.ColorRole.Window, QColor(self.palette()["base"]))
        qpal.setColor(QPalette.ColorRole.WindowText, QColor(self.palette()["text"]))
        self.setPalette(qpal)
        if hasattr(self, "side_status_pill"):
            self._update_status_pill()
        if hasattr(self, "light_preview"):
            self._update_light_preview()
        self._update_nav_icons()
        self._apply_theme_icons()
        if hasattr(self, "quick_panel"):
            self.quick_panel.refresh_icons()
        for w in self.findChildren(QWidget):
            w.update()

    def _attach_icon(self, btn: QPushButton, name: str, color_key: str = "text",
                     size: int = 15, active_key: str | None = None) -> None:
        """为按钮挂上统一风格图标，并在切换深浅主题时自动重绘颜色。"""
        if not hasattr(self, "_icon_btns"):
            self._icon_btns: list[tuple[QPushButton, str, str, int, str | None]] = []
        c = self.palette()
        btn.setIconSize(QSize(size, size))
        self._icon_btns.append((btn, name, color_key, size, active_key))
        btn.setIcon(make_icon(name, c[color_key], size,
                              active_color=c[active_key] if active_key else None))

    def _apply_theme_icons(self) -> None:
        c = self.palette()
        alive = []
        for btn, name, color_key, size, active_key in getattr(self, "_icon_btns", []):
            try:
                btn.setIcon(make_icon(name, c[color_key], size,
                                      active_color=c[active_key] if active_key else None))
                alive.append((btn, name, color_key, size, active_key))
            except RuntimeError:
                pass
        self._icon_btns = alive

    def _update_nav_icons(self) -> None:
        c = self.palette()
        for key, btn in getattr(self, "nav_buttons", {}).items():
            name = self._nav_icon_names.get(key, "overview")
            btn.setIcon(make_icon(name, c["sub"], 17, active_color=c["accent"]))
        if hasattr(self, "btn_quick_panel"):
            self.btn_quick_panel.setIcon(make_icon("pip", c["sub"], 15))
            self.btn_refresh_side.setIcon(make_icon("refresh", c["sub"], 15))

    def palette(self) -> dict[str, str]:
        return palette(self._dark)

    # ── 骨架：侧栏 + QStackedWidget ───────────────────────────────────
    def _build_shell(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        side = QFrame()
        side.setObjectName("Sidebar")
        side.setFixedWidth(208)
        self.sidebar = side
        sl = QVBoxLayout(side)
        sl.setContentsMargins(10, 14, 10, 12)
        sl.setSpacing(2)

        # 设备头部（参考样图：实底蓝色图标块 + 型号 + 副标题）
        head = QHBoxLayout()
        head.setContentsMargins(6, 0, 6, 0)
        head.setSpacing(9)
        icon_box = DisplayIcon(32)
        head.addWidget(icon_box)
        brand_col = QVBoxLayout()
        brand_col.setSpacing(0)
        b = QLabel("G Pro 27U 2026")
        b.setObjectName("BrandTitle")
        brand_col.addWidget(b)
        sub = QLabel("4K Mini LED Monitor")
        sub.setObjectName("Helper")
        brand_col.addWidget(sub)
        head.addLayout(brand_col, 1)
        sl.addLayout(head)
        sl.addSpacing(12)

        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons: dict[str, QPushButton] = {}
        self._nav_icon_names: dict[str, str] = {}
        self.side_sections: dict[str, QLabel] = {}
        sections = [
            ("画面", [p for p in PAGES if p[0] in ("overview", "picture", "audio", "game", "light")]),
            ("自动化", [p for p in PAGES if p[0] == "automation"]),
            ("设置", [p for p in PAGES if p[0] == "settings"]),
        ]
        for idx, (section_title, items) in enumerate(sections):
            if idx > 0:
                sl.addSpacing(10)
            sec = QLabel(section_title)
            sec.setObjectName("SideSection")
            self.side_sections[section_title] = sec
            sl.addWidget(sec)
            sl.addSpacing(2)
            for key, title, _, needs_conn, icon in items:
                btn = QPushButton(title)
                btn.setObjectName("Nav")
                btn.setCheckable(True)
                btn.setProperty("key", key)
                btn.setIconSize(QSize(16, 16))
                btn.setCursor(Qt.CursorShape.PointingHandCursor)
                self._nav_icon_names[key] = icon
                self.nav_group.addButton(btn)
                self.nav_buttons[key] = btn
                sl.addWidget(btn)
        sl.addStretch(1)

        # 底部状态卡：连接状态 + 当前显示器 / 显示模式 + 悬浮球 / 刷新
        footer_card = QFrame()
        footer_card.setObjectName("SideFooter")
        fl = QVBoxLayout(footer_card)
        fl.setContentsMargins(2, 8, 2, 0)
        fl.setSpacing(3)
        top = QHBoxLayout()
        top.setSpacing(4)
        self.side_status_pill = ClickableFrame()
        self.side_status_pill.setObjectName("SideStatusArea")
        ss = QHBoxLayout(self.side_status_pill)
        ss.setContentsMargins(4, 3, 4, 3)
        ss.setSpacing(5)
        self._side_status_dot = StatusDot("#8B96A8", 8)
        ss.addWidget(self._side_status_dot)
        self.side_status_label = QLabel("未连接")
        self.side_status_label.setObjectName("SideStatus")
        ss.addWidget(self.side_status_label, 1)
        self.side_status_pill.clicked.connect(
            lambda: self.switch_page("settings"))
        top.addWidget(self.side_status_pill, 1)
        self.btn_quick_panel = QPushButton()
        self.btn_quick_panel.setObjectName("SideIcon")
        self.btn_quick_panel.setFixedSize(28, 28)
        self.btn_quick_panel.setIconSize(QSize(15, 15))
        self.btn_quick_panel.setToolTip("悬浮球（悬停展开快捷控制）")
        self.btn_quick_panel.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_quick_panel.clicked.connect(lambda: self.quick_panel.toggle())
        top.addWidget(self.btn_quick_panel)
        self.btn_refresh_side = QPushButton()
        self.btn_refresh_side.setObjectName("SideIcon")
        self.btn_refresh_side.setFixedSize(28, 28)
        self.btn_refresh_side.setIconSize(QSize(15, 15))
        self.btn_refresh_side.setToolTip("刷新显示器状态")
        self.btn_refresh_side.setCursor(Qt.CursorShape.PointingHandCursor)
        top.addWidget(self.btn_refresh_side)
        fl.addLayout(top)
        self.side_sync_label = ElidedLabel("")
        self.side_sync_label.setObjectName("SideCaption")
        fl.addWidget(self.side_sync_label)
        sl.addWidget(footer_card)
        root.addWidget(side)

        self.stack = QStackedWidget()
        self.stack.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        root.addWidget(self.stack, 1)

    def _new_page(self) -> tuple[QScrollArea, QVBoxLayout]:
        """每页一个独立 QScrollArea，加入 QStackedWidget。"""
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        area.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        area.setFrameShape(QFrame.Shape.NoFrame)
        area.viewport().setObjectName("PageViewport")
        area.viewport().setAutoFillBackground(False)
        host = QWidget()
        host.setObjectName("PageHost")
        host.setAutoFillBackground(False)
        lay = QVBoxLayout(host)
        lay.setContentsMargins(24, 20, 24, 20)
        lay.setSpacing(14)
        lay.addStretch(1)
        area.setWidget(host)
        self.stack.addWidget(area)
        return area, lay

    def _insert(self, lay: QVBoxLayout, w: QWidget) -> QWidget:
        if isinstance(w, Card):
            w.finalize()
        for card in w.findChildren(Card):
            card.finalize()
        lay.insertWidget(lay.count() - 1, w)
        return w

    def _add_page(self, key: str, area: QScrollArea) -> None:
        self._pages[key] = area

    def switch_page(self, key: str) -> None:
        if key not in self._pages:
            return
        self.stack.setCurrentWidget(self._pages[key])
        self.nav_buttons[key].setChecked(True)
        if key in ("picture", "automation"):
            self._refresh_profile_list()
        if key == "settings":
            self._update_status_pill()
            self._refresh_device_rows()
        if key == "automation":
            self._refresh_summary()
        if key == "overview":
            self._refresh_override_bar()

    def _primary_device_session(self):
        """当前主显示器会话（不要求已连接，离线也可重命名 / 查看信息）。"""
        sid = self.manager.primary_id
        if sid and sid in self.manager.sessions:
            return self.manager.sessions[sid]
        return next(iter(self.manager.sessions.values()), None)

    def _update_status_pill(self) -> None:
        conn = self.manager.connected_sessions()
        total = len(self.manager.sessions)
        connected = bool(conn)
        primary = self._primary_device_session()
        hint_sess = None
        hint_text = ""
        if not connected:
            for s in self.manager.all_sessions():
                if getattr(s, "hint", ""):
                    hint_sess = s
                    hint_text = s.hint
                    break
        c = self.palette()
        if connected and total > 1:
            status_text = f"已连接 {len(conn)}/{total}"
        elif connected:
            status_text = "已连接"
        elif hint_sess is not None and getattr(hint_sess, "hint_short", ""):
            status_text = f"未连接 · {hint_sess.hint_short}"
        else:
            status_text = "未连接"
        self.side_status_label.setText(status_text)
        self.side_status_label.setStyleSheet(
            f"color: {c['ok'] if connected else (c['warn'] if hint_text else c['muted'])};")
        self._side_status_dot.set_color(
            c["ok"] if connected else (c["warn"] if hint_text else c["muted"]))
        tip = ("；".join(f"{s.label} ({s.cred.host})" for s in conn)
               or "未连接显示器 · 点击打开设置")
        if hint_text:
            tip = f"{hint_text}\n{tip}"
        self.side_status_pill.setToolTip(tip)
        from core import display_mode as DM
        laptop = DM.resolved_display_mode() == "laptop"
        mode_short = "笔记本模式" if laptop else "台式机模式"
        mode_long = ("笔记本模式 · 外接 + 内置屏" if laptop
                     else "台式机模式 · 仅外接显示器")
        if primary is not None:
            alias = primary.cred.alias or primary.label
            self.side_sync_label.setText(f"{alias} · {mode_short}")
            self.side_sync_label.setToolTip(f"{mode_long}\n{alias} ({primary.cred.host})")
        else:
            self.side_sync_label.setText(mode_long)
            self.side_sync_label.setToolTip(mode_long)
        if hasattr(self, "ov_sync_banner"):
            self.ov_sync_banner.setVisible(False)
        if hasattr(self, "set_status_pill"):
            self.set_status_pill.set_status(
                f"已连接 {len(conn)}/{total}" if connected else "未连接",
                "ok" if connected else "neutral")
        if hasattr(self, "set_status") and not self.set_status.text().startswith("已连接显示器"):
            if connected:
                self.set_status.setText(
                    "；".join(f"{s.label} ({s.cred.host})" for s in conn))

    def _on_monitor_status(self, msg: str) -> None:
        self._update_status_pill()
        if not self.manager.connected_sessions():
            # 连接中断后物理状态未知，按亮屏处理并停止输入轮询；但面板此前处于
            # 仅关画面时，自动化保持暂停直到重连后硬件回读确认，避免断线瞬间误套预设
            self._screen_off_synced_host = None
            self._screen_off_sync_retries = 0
            if self._screen_off:
                self._set_screen_off_state(False, keep_panel_off_pause=True)
        self._update_screen_off_ui()
        if self.manager.connected_sessions():
            # 首次连接 / 重连后从硬件回读面板状态，避免程序重启后误以为亮屏
            self._sync_screen_off_from_hardware()
        self.log("info", msg)

    # ── 仅关画面（假熄屏）：面板断光，Android / Wi‑Fi / Agent 保持在线 ──
    def _primary_connected_host(self) -> Optional[str]:
        conn = self.manager.connected_sessions()
        if not conn:
            return None
        primary = self.manager.primary_session()
        sess = primary if primary is not None and primary in conn else conn[0]
        return sess.cred.host if sess is not None and sess.cred else None

    def _set_screen_off_state(self, off: bool, keep_panel_off_pause: bool = False) -> None:
        self._screen_off = bool(off)
        if self.automation is not None:
            # keep_panel_off_pause：连接中断等场景下界面按亮屏处理，但面板物理上
            # 可能仍处于仅关画面，自动化保持暂停直到重连后硬件回读确认
            self.automation.set_screen_off_online(
                self._screen_off or bool(keep_panel_off_pause))
        if self._screen_off:
            self._screen_off_activated_at = time.monotonic()
            self._screen_off_ignored_logged = False
            if self._input_watcher.available:
                self._input_watcher.reset_ignored()
                self._input_watcher.set_active(True)
            else:
                self._screen_off_input_base = SCREEN_OFF.last_input_tick()
                if hasattr(self, "_screen_off_timer"):
                    self._screen_off_timer.start()
        else:
            # 点亮后重新开始「无本地键鼠 N 分钟」计时，避免立刻再次自动熄屏
            self._last_local_input_at = time.monotonic()
            self._fallback_input_tick = None
            self._screen_off_input_base = None
            if hasattr(self, "_input_watcher"):
                self._sync_input_watcher_active()
            if hasattr(self, "_screen_off_timer"):
                self._screen_off_timer.stop()
            # 面板点亮后：重试此前因非交互式会话无法切换 Windows HDR 而暂缓的预设
            self._schedule_deferred_retry("画面点亮")
        self._update_screen_off_ui()

    def _schedule_deferred_retry(self, reason: str) -> None:
        """会话恢复可交互 / 面板点亮后：异步重试此前暂缓的预设套用。"""
        auto = self.automation
        if auto is None or not auto.has_deferred_domain():
            return
        if self._remote_mode or getattr(self, "_deferred_retry_running", False):
            return
        if auto.screen_off_online or not self._session_can_switch_hdr():
            return
        self._deferred_retry_running = True

        def work():
            try:
                auto.retry_deferred(reason)
            except Exception as exc:
                self.log("warn", f"重试暂缓套用预设失败：{exc}")
            finally:
                self._deferred_retry_running = False

        threading.Thread(target=work, daemon=True, name="gpro-retry-deferred").start()

    def _sync_input_watcher_active(self) -> None:
        """Raw Input 监听在假熄屏期间或启用自动仅关画面计时时保持激活。"""
        watcher = getattr(self, "_input_watcher", None)
        if watcher is None or not watcher.available:
            return
        watcher.set_active(bool(self._screen_off) or self._screen_off_auto_minutes > 0)

    def _sync_screen_off_from_hardware(self) -> None:
        """连接 / 重连后从硬件回读一次面板状态（g_audio__audio only），同步界面。"""
        host = self._primary_connected_host()
        if host is None:
            self._screen_off_synced_host = None
            return
        if self._screen_off_busy or self._screen_off_synced_host == host:
            return
        jar = SCREEN_OFF.find_mtk_tool_jar()
        if jar is None:
            return
        self._screen_off_synced_host = host

        def work(_emit=None):
            return SCREEN_OFF.get_screen_off(host, jar=jar)

        worker = Worker(work, self)
        worker.finished_ok.connect(
            lambda res, h=host: self._on_screen_off_state_read(h, res))
        worker.failed.connect(
            lambda msg, h=host: self._on_screen_off_state_read(h, (False, msg)))
        worker.start()

    def _on_screen_off_state_read(self, host: str, result) -> None:
        if isinstance(result, tuple) and len(result) == 2:
            ok, state = bool(result[0]), str(result[1])
        else:
            ok, state = False, str(result)
        if not ok:
            # 读取失败（例如启动瞬间 TvService 忙）：清掉已同步标记并自动重试
            self.log("debug", f"读取仅关画面硬件状态失败：{state}")
            if host == self._primary_connected_host():
                self._screen_off_synced_host = None
                if self._screen_off_sync_retries < 3:
                    self._screen_off_sync_retries += 1
                    QTimer.singleShot(3000, self._sync_screen_off_from_hardware)
                elif self.automation is not None:
                    # 多次回读失败：释放连接中断时保留的自动化暂停，避免一直卡住
                    self.automation.set_screen_off_online(self._screen_off)
            return
        self._screen_off_sync_retries = 0
        if host != self._primary_connected_host():
            return
        if self._screen_off_busy:
            # 正在切换中，稍后由状态消息重新同步
            self._screen_off_synced_host = None
            return
        off = state.strip() == "0"
        if off != self._screen_off:
            if off:
                self.log(
                    "info",
                    "检测到显示器面板当前处于仅关画面状态，已同步为已息屏（移动本地键鼠或点击「点亮画面」可恢复）")
            else:
                self.log("info", "检测到显示器面板已点亮，已同步为亮屏状态")
            self._set_screen_off_state(off)
        else:
            self.log("info", f"面板状态回读：{'仅关画面（已息屏）' if off else '亮屏'}")
            if self.automation is not None:
                # 回读确认面板确实亮屏 / 关闭：解除连接中断时保留的自动化暂停
                self.automation.set_screen_off_online(self._screen_off)
            if not off:
                self._schedule_deferred_retry("画面点亮")
            self._update_screen_off_ui()

    def _check_elevated_foreground_input(self, now: float) -> bool:
        """前台为更高权限应用（管理员运行的游戏等）时，UIPI 会拦截 Raw Input，
        改用系统最近输入时间兜底，避免把正在玩游戏的本地键鼠误判为无输入。"""
        watcher = getattr(self, "_input_watcher", None)
        if watcher is None or not watcher.available:
            return False
        try:
            blocked, detail = foreground_blocks_raw_input()
        except Exception:
            blocked, detail = False, ""
        if not blocked:
            self._fallback_input_tick = None
            self._elevated_fallback_logged = False
            return False
        tick = SCREEN_OFF.last_input_tick()
        if tick is None:
            return False
        if self._fallback_input_tick is None:
            self._fallback_input_tick = tick
            return False
        if tick == self._fallback_input_tick:
            return False
        self._fallback_input_tick = tick
        if not self._elevated_fallback_logged:
            self._elevated_fallback_logged = True
            self.log(
                "info",
                f"前台应用以更高权限运行（{detail or '管理员权限'}），Raw Input 受系统限制，"
                "临时改用系统键鼠输入时间判定本地输入")
        self._on_screen_off_input_event(True, detail or "管理员权限应用")
        self._last_local_input_at = now
        return True

    def _apply_config_freeze(self, frozen: bool) -> None:
        """远程会话配置冻结开关：显示器写入通道与自动化引擎同时冻结 / 解冻。"""
        try:
            self.manager.set_writes_frozen(bool(frozen))
        except Exception as exc:
            self.log("debug", f"设置显示器写入冻结状态失败：{exc}")
        if self.automation is not None:
            try:
                self.automation.set_frozen(bool(frozen))
            except Exception as exc:
                self.log("debug", f"设置自动化冻结状态失败：{exc}")

    def _enter_remote_mode(self) -> None:
        """活动远程桌面会话：冻结全部配置写入（含预设 / 定时任务 / 手动调整），
        并自动关闭画面；面板已关闭或本次会话已自动关闭过则不再重复操作。"""
        if not self._remote_mode:
            self._remote_mode = True
            self._remote_off_auto_done = False
            self._remote_off_fail_at = 0.0
            self._remote_restore_pending = False
            self._apply_config_freeze(True)
        if not self._remote_mode_logged:
            self._remote_mode_logged = True
            self.log(
                "info",
                "检测到远程桌面会话：已冻结全部配置写入（含预设、定时任务与手动调整），"
                "并自动关闭画面；退出远程后点亮画面并恢复原定时预设逻辑")
        if self._screen_off or self._screen_off_busy or self._remote_off_auto_done:
            return
        if self._primary_connected_host() is None:
            return
        now = time.monotonic()
        if self._remote_off_fail_at and now - self._remote_off_fail_at < 60.0:
            return
        self.toggle_screen_off(True, source="远程会话")

    def _exit_remote_mode(self) -> None:
        """退出远程会话：解除配置冻结，点亮画面，并恢复原定时预设逻辑。"""
        self._remote_mode = False
        self._remote_mode_logged = False
        self._remote_off_auto_done = False
        self._remote_off_fail_at = 0.0
        self._remote_restore_pending = True
        self.log("info", "远程桌面会话已结束：解除配置冻结，点亮画面并恢复原定时预设逻辑")
        self._apply_config_freeze(False)
        self._drive_remote_exit()

    def _drive_remote_exit(self, allow_light: bool = True) -> None:
        """退出远程后的收尾：面板仍关闭则先点亮，点亮完成后恢复自动化预设。

        allow_light=False 用于点亮刚失败的回调：不再立即重试，直接恢复自动化逻辑。
        """
        if not self._remote_restore_pending or self._remote_mode:
            return
        if self._screen_off_busy:
            return
        if self._screen_off and allow_light:
            if self.toggle_screen_off(False, source="退出远程"):
                return
        self._remote_restore_pending = False
        if self.automation is None:
            return
        try:
            self.automation.resume_after_freeze("退出远程")
        except Exception as exc:
            self.log("warn", f"退出远程后恢复自动化预设失败：{exc}")

    def _check_remote_mode(self) -> bool:
        """检测远程桌面会话状态切换，返回当前是否处于活动远程会话模式。

        活动远程会话：冻结全部配置写入（含预设 / 定时任务 / 手动调整）并关闭画面；
        退出远程（会话断开或回到本地会话）：解除冻结、点亮画面并恢复原定时预设逻辑。
        """
        try:
            active = bool(remote_session_active())
        except Exception:
            active = False
        if active:
            self._enter_remote_mode()
            self._last_session_interactive = False
            return True
        if self._remote_mode:
            self._exit_remote_mode()
        elif self._remote_restore_pending:
            self._drive_remote_exit()
        # 会话从「非交互式」（如已断开的远程桌面会话）恢复为本地控制台会话：
        # 此前因无法切换 Windows HDR 而暂缓的预设自动重试
        interactive = self._session_can_switch_hdr()
        if self._last_session_interactive is False and interactive:
            self._schedule_deferred_retry("进入本地控制台会话")
        self._last_session_interactive = interactive
        return False

    @staticmethod
    def _session_can_switch_hdr() -> bool:
        """当前会话是否可切换 Windows HDR（交互式本地控制台会话）。"""
        try:
            if is_remote_session():
                return False
            state = session_connect_state()
            return state is None or state == 0
        except Exception:
            return True

    def _check_auto_screen_off(self) -> None:
        """定时检查：远程会话模式切换；本地时连续 N 分钟无本地物理键鼠输入自动仅关画面。"""
        if self._check_remote_mode():
            return
        minutes = self._screen_off_auto_minutes
        if minutes <= 0 or self._screen_off or self._screen_off_busy:
            # 即使关闭自动熄屏或已处于假熄屏，也要检查管理员权限前台应用的输入兜底
            self._check_elevated_foreground_input(time.monotonic())
            return
        host = self._primary_connected_host()
        now = time.monotonic()
        self._check_elevated_foreground_input(now)
        if host is None:
            self._auto_off_await_connect = True
            return
        if self._auto_off_await_connect:
            # 刚连接上时从当前时刻开始计时，避免启动很久后才连上就立刻熄屏
            self._auto_off_await_connect = False
            self._last_local_input_at = now
        if not self._input_watcher.available:
            # Raw Input 不可用时回退：以系统最近输入时间近似本地输入
            tick = SCREEN_OFF.last_input_tick()
            if tick is not None:
                if self._fallback_input_tick is None:
                    self._fallback_input_tick = tick
                elif tick != self._fallback_input_tick:
                    self._fallback_input_tick = tick
                    self._last_local_input_at = now
        if SCREEN_OFF.find_mtk_tool_jar() is None:
            return
        if now - self._last_local_input_at >= minutes * 60:
            self.log("info", f"已 {minutes} 分钟无本地键鼠输入，自动仅关画面（在线省电）")
            self.toggle_screen_off(True, source="自动省电")

    def toggle_screen_off(self, off: Optional[bool] = None, source: str = "界面") -> bool:
        """切换仅关画面（假熄屏）。off=None 时按当前状态取反。

        返回是否已启动切换（未连接 / 缺少工具 / 忙碌 / 状态未变化时返回 False）。
        """
        if self._screen_off_busy:
            return False
        target = (not self._screen_off) if off is None else bool(off)
        if target == self._screen_off:
            return False
        host = self._primary_connected_host()
        if host is None:
            self.log("warn", "未连接显示器，无法切换仅关画面")
            self._update_screen_off_ui()
            return False
        jar = SCREEN_OFF.find_mtk_tool_jar()
        if jar is None:
            self.log("warn", "缺少 MtkDirectTool.jar，无法使用仅关画面（假熄屏）")
            self._update_screen_off_ui()
            return False
        if not target and self._remote_mode and source != "退出远程":
            # 远程会话中用户手动点亮：本次远程会话不再自动关回，避免与用户操作打架
            self._remote_off_auto_done = True
        self._screen_off_busy = True
        self._update_screen_off_ui()
        self.log("info", f"正在{'关闭画面（假熄屏）' if target else '点亮画面'}…（{source}）")

        def work(_emit=None):
            return SCREEN_OFF.set_screen_off(host, off=target, jar=jar)

        worker = Worker(work, self)
        worker.finished_ok.connect(
            lambda res, t=target: self._on_screen_off_done(t, res))
        worker.failed.connect(
            lambda msg, t=target: self._on_screen_off_done(t, (False, msg)))
        self._screen_off_worker = worker
        worker.start()
        return True

    def _on_screen_off_done(self, target: bool, result) -> None:
        self._screen_off_busy = False
        if isinstance(result, tuple) and len(result) == 2:
            ok, detail = bool(result[0]), str(result[1])
        else:
            ok, detail = False, str(result)
        if ok:
            self._set_screen_off_state(target)
            if target:
                if self._remote_mode:
                    self._remote_off_auto_done = True
                self.log("info", f"已仅关闭画面（假熄屏）：{detail}；移动本地键鼠自动点亮（远程操作不会点亮）")
            else:
                self.log("info", f"画面已点亮：{detail}")
                self.refresh_now()
        else:
            self._remote_off_fail_at = time.monotonic()
            self.log("warn", f"仅关画面{'开启' if target else '关闭'}失败：{detail}")
            # 失败后重置自动熄屏计时，避免每隔几秒反复重试刷日志
            self._last_local_input_at = time.monotonic()
            self._update_screen_off_ui()
        if self._remote_restore_pending:
            self._drive_remote_exit(allow_light=ok)

    def _light_screen_before_exit(self) -> None:
        """退出程序前若面板仍处于仅关画面，先点亮：程序退出后本地键鼠无法再自动唤醒。"""
        if not self._screen_off or self._screen_off_busy:
            return
        host = self._primary_connected_host()
        if host is None:
            return
        try:
            jar = SCREEN_OFF.find_mtk_tool_jar()
            if jar is None:
                return
            ok, detail = SCREEN_OFF.set_screen_off(host, off=False, jar=jar)
            if ok:
                self.log("info", "退出程序前点亮画面（避免退出后键鼠无法唤醒）")
            else:
                self.log("warn", f"退出程序前点亮画面失败：{detail}")
        except Exception as exc:
            self.log("warn", f"退出程序前点亮画面失败：{exc}")

    def _on_screen_off_input_event(self, is_local: bool, device_name: str) -> None:
        """Raw Input 回调：只有本地物理键鼠才自动点亮，远程 / 虚拟键鼠只记录一次。"""
        if is_local:
            # 无论是否处于假熄屏，本地物理键鼠输入都会重置自动熄屏计时
            self._last_local_input_at = time.monotonic()
        if self._remote_mode:
            # 远程会话中画面由远程模式接管：保持关闭，直到退出远程后统一点亮
            return
        if not self._screen_off or self._screen_off_busy:
            return
        if time.monotonic() - self._screen_off_activated_at < 1.0:
            return
        if is_local:
            if not self._screen_off_auto_wake:
                return
            self.log(
                "info",
                f"检测到本地键鼠输入，自动点亮画面（{self._short_device_name(device_name)}）")
            self.toggle_screen_off(False, source="本地键鼠")
            return
        if not self._screen_off_ignored_logged:
            self._screen_off_ignored_logged = True
            self.log(
                "info",
                "已忽略远程 / 虚拟键鼠输入，画面保持关闭；如需点亮请点击「点亮画面」"
                "（可在设置页关闭「仅关画面时键鼠自动点亮」）")

    @staticmethod
    def _short_device_name(name: str) -> str:
        parts = [p for p in (name or "").split("#") if p]
        if len(parts) >= 2:
            return parts[1][:60]
        return (name or "未知设备")[:60]

    def _poll_screen_off_input(self) -> None:
        """回退路径（Raw Input 不可用时）：轮询系统最近输入，自动点亮画面。"""
        if not self._screen_off:
            if hasattr(self, "_screen_off_timer"):
                self._screen_off_timer.stop()
            return
        tick = SCREEN_OFF.last_input_tick()
        if tick is None:
            return
        if self._remote_mode:
            # 远程会话中 GetLastInputInfo 会随远程操作更新，不能当作本地输入唤醒
            self._screen_off_input_base = tick
            return
        if time.monotonic() - self._screen_off_activated_at < 1.0:
            self._screen_off_input_base = tick
            return
        if self._screen_off_input_base is None:
            self._screen_off_input_base = tick
            return
        if tick != self._screen_off_input_base:
            self._screen_off_input_base = tick
            self._last_local_input_at = time.monotonic()
            if not self._screen_off_auto_wake or self._screen_off_busy:
                return
            self.log("info", "检测到键鼠输入，自动点亮画面")
            self.toggle_screen_off(False, source="输入唤醒")

    def _set_screen_off_auto_wake(self, enable: bool) -> None:
        self._screen_off_auto_wake = bool(enable)
        s = load_settings()
        s["screen_off_auto_wake"] = self._screen_off_auto_wake
        save_settings(s)
        self._update_screen_off_ui()

    def _set_screen_off_auto_minutes(self, value) -> None:
        try:
            minutes = max(0, min(1440, int(value)))
        except (TypeError, ValueError):
            minutes = 0
        self._screen_off_auto_minutes = minutes
        s = load_settings()
        s["screen_off_auto_minutes"] = minutes
        save_settings(s)
        widget = getattr(self, "set_screen_off_auto", None)
        if widget is not None:
            widget.set_value(minutes)
        # 修改阈值（或启用）后重新计时
        self._last_local_input_at = time.monotonic()
        self._fallback_input_tick = None
        self._auto_off_await_connect = self._primary_connected_host() is None
        self._sync_input_watcher_active()
        self._update_screen_off_ui()

    def _update_screen_off_ui(self) -> None:
        supported = SCREEN_OFF.find_mtk_tool_jar() is not None
        connected = bool(self.manager.connected_sessions())
        usable = supported and connected
        off = self._screen_off
        busy = self._screen_off_busy
        if busy:
            state_txt = "处理中…"
            btn_txt = "处理中…"
        elif off:
            state_txt = "已息屏 · 在线"
            btn_txt = "点亮画面"
        else:
            state_txt = "亮屏中" if connected else "未连接"
            btn_txt = "仅关画面"
        tip = ("只关闭显示器面板与背光，Android、Wi‑Fi 与 Agent 保持在线；"
               "移动本地鼠标或按本地键盘自动点亮，远程控制与虚拟键鼠不会点亮画面。")
        if self._remote_mode:
            tip += (" 当前为远程桌面会话：全部配置写入已冻结（含预设与定时任务），"
                    "画面保持关闭；退出远程后自动点亮并恢复原定时预设逻辑。")
        if self._screen_off_auto_minutes > 0:
            tip += f" 连续 {self._screen_off_auto_minutes} 分钟无本地键鼠输入会自动仅关画面。"
        if not self._screen_off_auto_wake:
            tip += " 当前已关闭键鼠自动点亮，请点击「点亮画面」手动恢复。"
        if not supported:
            tip = "缺少 MtkDirectTool.jar，仅关画面不可用（详见 README）"
        if hasattr(self, "ov_screen_off_label"):
            self.ov_screen_off_label.setText(state_txt)
            self.btn_screen_off.setText(btn_txt)
            self.btn_screen_off.setEnabled(usable and not busy)
            self.btn_screen_off.setToolTip(tip)
        if hasattr(self, "quick_panel"):
            self.quick_panel.set_screen_off_state(
                off, usable, busy, state_txt)
        act = getattr(self._tray, "act_screen_off", None) if self._tray is not None else None
        if act is not None:
            act.blockSignals(True)
            try:
                act.setChecked(off)
            finally:
                act.blockSignals(False)
            act.setText("点亮画面" if off else "仅关画面（假熄屏）")
            act.setEnabled(usable and not busy)
            act.setToolTip(tip)

    @pyqtSlot(str)
    def _on_monitor_reconnected(self, key: str) -> None:
        """后台自动重连成功：刷新主窗口引用并补套一次自动化预设。"""
        primary = self.manager.primary_session()
        self.cred = primary.cred if primary else None
        self.client = primary.client if primary else None
        self.controller = primary.controller if primary else None
        if primary:
            self.info_port.setText(str(primary.cred.port))
        self._update_status_pill()
        if self._tray:
            self._tray.set_connected(bool(self.manager.connected_sessions()))
        self._refresh_device_rows()
        if hasattr(self, "quick_panel"):
            self.quick_panel.refresh_icons()
        # 重连后不假设面板已亮，统一从硬件回读真实状态（重启程序后也能恢复为「已息屏」）
        self._screen_off_synced_host = None
        self._screen_off_sync_retries = 0
        self._update_screen_off_ui()
        self._sync_screen_off_from_hardware()
        if self.automation is not None:
            def work():
                try:
                    self.automation.notify_connected()
                except Exception as exc:
                    self.log("warn", f"重连后恢复自动化预设失败：{exc}")
            threading.Thread(target=work, daemon=True, name="gpro-reconnect-restore").start()

    # ── 显示器端 Agent 版本 / 自动升级 / 卸载 ───────────────────────────
    @pyqtSlot(str, str, str)
    def _on_agent_upgrade_state(self, key: str, state: str, message: str) -> None:
        self._agent_upgrade_states[key] = (state, message)
        self._refresh_agent_info()

    def _refresh_agent_info(self) -> None:
        """刷新设置页的 Agent 版本 / 升级状态与卸载按钮可用性。"""
        if not hasattr(self, "info_agent_version"):
            return
        primary = self._primary_device_session()
        ver_text = "—"
        upg_text = "—"
        upg_tip = ""
        if primary is not None:
            cli = primary.client if primary.connected else None
            code = int(getattr(cli, "agent_version_code", 0) or 0) if cli else 0
            name = str(getattr(cli, "agent_version_name", "") or "") if cli else ""
            if code > 0:
                ver_text = f"{name} ({code})" if name else f"versionCode {code}"
            elif cli is not None:
                ver_text = "未知版本"
            st = self._agent_upgrade_states.get(primary.key)
            if st:
                state, msg = st
                if state == "upgrading":
                    upg_text = f"升级中 → {msg}" if msg else "升级中…"
                elif state == "succeeded":
                    upg_text = f"已升级到 {msg}" if msg else "已升级"
                elif state == "failed":
                    upg_text = f"失败：{msg[:90]}" if msg else "失败"
                else:
                    upg_text = msg or state
                upg_tip = msg or ""
        self.info_agent_version.setText(ver_text)
        self.info_agent_upgrade.setText(upg_text)
        self.info_agent_upgrade.setToolTip(upg_tip)
        if hasattr(self, "btn_uninstall_agent"):
            self.btn_uninstall_agent.setEnabled(
                primary is not None and not self._uninstall_busy)

    def _uninstall_agent(self, key: Optional[str] = None) -> None:
        """卸载指定（默认主）显示器的 Agent，并清理本机配对凭据。"""
        if self._uninstall_busy:
            return
        if key is None:
            sess = self._primary_device_session()
        else:
            sess = self.manager.sessions.get(key)
        if sess is None:
            QMessageBox.information(self, "提示", "尚未配对显示器，无需卸载")
            return
        label = sess.label
        dlg = ConfirmDialog(
            "卸载显示器端 Agent",
            f"确定卸载「{label}」上的显示器端 Agent 吗？\n\n"
            "将同时清理本机保存的配对凭据；卸载后需重新配对才能继续控制该显示器。\n"
            "过程中会临时开启显示器网络调试，完成后自动恢复关闭。",
            "卸载 Agent", danger=True, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self._uninstall_busy = True
        self._refresh_agent_info()
        self.log("info", f"开始卸载显示器「{label}」上的 Agent…")
        self.set_status.setText(f"正在卸载「{label}」上的 Agent，请勿断电或关闭显示器…")

        def work():
            try:
                ok, msg = self.manager.uninstall_agent(sess.key)
            except Exception as exc:
                ok, msg = False, str(exc)
            self.bridge.agent_uninstalled.emit(sess.key, bool(ok), str(msg or ""))

        threading.Thread(target=work, daemon=True, name="gpro-uninstall-agent").start()

    @pyqtSlot(str, bool, str)
    def _on_uninstall_done(self, key: str, ok: bool, msg: str) -> None:
        self._uninstall_busy = False
        if not ok:
            self.log("error", f"卸载显示器端 Agent 失败：{msg}")
            self.set_status.setText(f"卸载失败：{msg}")
            self._refresh_agent_info()
            QMessageBox.warning(self, "卸载失败", msg or "未知错误")
            return
        self._agent_upgrade_states.pop(key, None)
        primary = self.manager.primary_session()
        self.cred = primary.cred if primary else None
        self.client = primary.client if primary else None
        self.controller = primary.controller if primary else None
        if primary:
            self.info_port.setText(str(primary.cred.port))
        else:
            self.info_port.setText("—")
            if self._screen_off:
                self._set_screen_off_state(False)
        self._update_status_pill()
        if self._tray:
            self._tray.set_connected(bool(self.manager.connected_sessions()))
        self._refresh_device_rows()
        self._refresh_summary()
        self.set_status.setText(msg)
        self.log("info", msg)
        if hasattr(self, "quick_panel"):
            self.quick_panel.refresh_icons()
            self.quick_panel._sync_controls()

    # ── 页面构建 ──────────────────────────────────────────────────────
    def _build_pages(self) -> None:
        self._page_overview()
        self._page_picture()
        self._page_audio()
        self._page_game()
        self._page_light()
        self._page_automation()
        self._page_settings()
        self.switch_page("overview")
        self._refresh_profile_list()
        self._refresh_device_rows()
        self._update_status_pill()

    def _page_overview(self) -> None:
        area, lay = self._new_page()
        self._insert(lay, PageHeader("概览", "快速查看并调整您的显示器设置"))

        self.ov_sync_banner = Banner("双显示器同步", "同步控制已开启", "info")
        self.ov_sync_banner_title = self.ov_sync_banner.title_label
        self.ov_sync_banner.setVisible(False)
        self._insert(lay, self.ov_sync_banner)

        # 临时手动调整提示条：时段内手动调整不回弹，可一键恢复自动化预设
        self.ov_override_bar = QFrame()
        self.ov_override_bar.setObjectName("InnerCard")
        ob = QHBoxLayout(self.ov_override_bar)
        ob.setContentsMargins(14, 9, 14, 9)
        ob.setSpacing(10)
        self.ov_override_label = QLabel("")
        self.ov_override_label.setObjectName("Warn")
        self.ov_override_label.setWordWrap(True)
        ob.addWidget(self.ov_override_label, 1)
        self.btn_restore_override = QPushButton("恢复自动化预设")
        self.btn_restore_override.setObjectName("Chip")
        self.btn_restore_override.clicked.connect(
            lambda _=False: self._restore_active_profile())
        ob.addWidget(self.btn_restore_override)
        self.ov_override_bar.setVisible(False)
        self._insert(lay, self.ov_override_bar)

        # 亮度与音量（hero）
        c = Card("亮度与音量", hero=True)
        cols = QHBoxLayout()
        cols.setSpacing(24)
        left = QVBoxLayout()
        left.setSpacing(14)
        self.ov_backlight = ControlSlider("外接显示器", 1, 100, 50)
        self.ov_volume = ControlSlider("音量", 0, 100, 50)
        self.ov_mute = ControlToggle("静音")
        left.addWidget(self.ov_backlight)
        left.addWidget(self.ov_volume)
        left.addWidget(self.ov_mute)
        cols.addLayout(left, 1)
        cols.addWidget(VDivider())
        right = QVBoxLayout()
        right.setSpacing(14)
        self.ov_contrast = ControlSlider("对比度", 0, 100, 50)
        right.addWidget(self.ov_contrast)
        right.addStretch(1)
        cols.addLayout(right, 1)
        c.add_layout(cols)
        self._insert(lay, c)

        # 显示模式（按 HDR/SDR 信号域切换三档）
        c = Card("显示模式")
        self.ov_sdr_modes = SegmentedPicker(C.SDR_MODES)
        self.ov_hdr_modes = SegmentedPicker(C.HDR_MODES)
        self.ov_mode_stack = QStackedWidget()
        self.ov_mode_stack.setFixedHeight(40)
        self.ov_mode_stack.addWidget(self.ov_sdr_modes)
        self.ov_mode_stack.addWidget(self.ov_hdr_modes)
        c.add(self.ov_mode_stack)
        self.ov_mode_hint = Helper("")
        c.add(self.ov_mode_hint)
        self._insert(lay, c)

        # 标准设置：适用所有场景的全局项（不随场景预设与定时任务改变）
        c = Card("标准设置", "适用所有场景，不随场景预设与定时任务改变")
        self.disp_light_sensor = ControlToggle("自动调整亮度", subtitle="由显示器环境光传感器调整背光")
        c.add(self.disp_light_sensor)
        c.add(Divider())
        self.auto_hdr_link = ControlToggle("随 HDR 状态切换精密控光",
                                           subtitle="亮度跟随：按真实输入信号切换到下方档位")
        self.auto_hdr_level = ControlPicker("HDR 开启时",
                                            [o for o in C.LOCAL_DIMMING_OPTIONS if o[1] != 0])
        self.auto_sdr_level = ControlPicker("非 HDR 时", C.LOCAL_DIMMING_OPTIONS)
        for w in (self.auto_hdr_link, self.auto_hdr_level, self.auto_sdr_level):
            c.add(w)
        c.add(Divider())
        self.disp_usbc_type = ControlPicker("USB-C 传输速率", C.USB_C_TYPE_OPTIONS)
        self.disp_usbc_power = ControlPicker("USB-C 充电设置", C.USB_POWER_OPTIONS)
        c.add(self.disp_usbc_type)
        c.add(self.disp_usbc_power)
        c.add(Helper("亮度跟随开启时，场景预设与定时任务里的「精密控光」由这里的设置接管。"))
        self._insert(lay, c)

        # 色彩设置 | 画面优化
        c_color = Card("色彩设置")
        self.ov_hdr_status = StatusPill("HDR 未开启", "neutral")
        c_color.add(self.ov_hdr_status)
        self.ov_color_temp = ControlPicker("色温", C.COLOR_TEMP_OPTIONS)
        self.ov_gamut = ControlPicker("色域", C.GAMUT_OPTIONS)
        self.ov_local_dimming = ControlPicker("精密控光", C.LOCAL_DIMMING_OPTIONS)
        for w in (self.ov_color_temp, self.ov_gamut, self.ov_local_dimming):
            c_color.add(w)
        c_enhance = Card("画面优化")
        self.ov_sharpness = ControlSlider("锐度", 0, 100, 0)
        self.ov_dynamic = ControlPicker("动态清晰度", C.DYNAMIC_DEFINITION_OPTIONS)
        self.ov_response = ControlPicker("灰阶响应时间", C.RESPONSE_TIME_OPTIONS)
        for w in (self.ov_sharpness, self.ov_dynamic, self.ov_response):
            c_enhance.add(w)
        self._insert(lay, PairRow(c_color, c_enhance))

        # 信号源 | 快捷设置
        c_src = Card("信号源")
        self.ov_source_line = QHBoxLayout()
        self.ov_source_label = QLabel("当前：—")
        self.ov_source_label.setObjectName("ControlLabel")
        self.ov_source_line.addWidget(self.ov_source_label)
        self.ov_source_line.addStretch(1)
        c_src.add_layout(self.ov_source_line)
        self.ov_source = OptionButtonRow(C.INPUT_SOURCES)
        for val, b in self.ov_source.buttons.items():
            self._attach_icon(b, source_icon_name(val), "sub", 15,
                              active_key="accent_text")
        c_src.add(self.ov_source)
        c_quick = Card("快捷设置")
        row1 = QHBoxLayout()
        row1.addWidget(QLabel("当前预设"))
        row1.addStretch(1)
        self.ov_preset_label = QLabel("未使用预设")
        self.ov_preset_label.setObjectName("ControlValue")
        row1.addWidget(self.ov_preset_label)
        btn = QPushButton("管理")
        btn.setObjectName("Link")
        btn.clicked.connect(lambda: self.switch_page("picture"))
        row1.addWidget(btn)
        c_quick.add_layout(row1)
        row2 = QHBoxLayout()
        row2.addWidget(QLabel("自动任务"))
        row2.addStretch(1)
        self.ov_task_label = QLabel("0 个定时任务")
        self.ov_task_label.setObjectName("ControlValue")
        row2.addWidget(self.ov_task_label)
        btn2 = QPushButton("查看")
        btn2.setObjectName("Link")
        btn2.clicked.connect(lambda: self.switch_page("automation"))
        row2.addWidget(btn2)
        c_quick.add_layout(row2)
        row3 = QHBoxLayout()
        row3.addWidget(QLabel("仅关画面（假熄屏）"))
        row3.addStretch(1)
        self.ov_screen_off_label = QLabel("亮屏中")
        self.ov_screen_off_label.setObjectName("ControlValue")
        row3.addWidget(self.ov_screen_off_label)
        self.btn_screen_off = QPushButton("仅关画面")
        self.btn_screen_off.setObjectName("Chip")
        self.btn_screen_off.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_screen_off.clicked.connect(
            lambda _=False: self.toggle_screen_off())
        row3.addWidget(self.btn_screen_off)
        c_quick.add_layout(row3)
        self._insert(lay, PairRow(c_src, c_quick))
        self._insert(lay, Helper("GPro Copilot for Windows · 协议 v3"))
        self._add_page("overview", area)

    def _build_ai_recommend_card(self) -> Card:
        """AI 推荐设置卡片：自然语言场景 → 整组推荐参数 → 一键套用 / 存为预设。"""
        card = Card("AI 推荐设置", "描述使用场景，自动生成整组画质方案")

        row = QHBoxLayout()
        row.setSpacing(8)
        self.ai_scene_input = QLineEdit()
        self.ai_scene_input.setPlaceholderText(
            "例如：晚上关灯看 HDR 电影 / 白天写代码 / CS2 竞技 / 修图调色")
        self.ai_scene_input.returnPressed.connect(
            lambda: self._generate_ai_recommendation())
        row.addWidget(self.ai_scene_input, 1)
        self.btn_ai_generate = QPushButton("生成推荐")
        self.btn_ai_generate.setObjectName("Primary")
        self._attach_icon(self.btn_ai_generate, "sparkle", "accent_text", 15)
        self.btn_ai_generate.clicked.connect(
            lambda _=False: self._generate_ai_recommendation())
        row.addWidget(self.btn_ai_generate)
        card.add_layout(row)

        chips = QHBoxLayout()
        chips.setSpacing(6)
        self._ai_chip_group = QButtonGroup(self)
        self._ai_chip_group.setExclusive(True)
        self._ai_chip_buttons: list[QPushButton] = []
        for label in ("白天办公", "夜晚电影", "竞技射击", "RPG 游戏",
                      "设计修图", "护眼阅读"):
            b = QPushButton(label)
            b.setObjectName("Chip")
            b.setCheckable(True)
            b.clicked.connect(
                lambda _=False, t=label: self._generate_ai_recommendation(t))
            chips.addWidget(b)
            self._ai_chip_group.addButton(b)
            self._ai_chip_buttons.append(b)
        chips.addStretch(1)
        card.add_layout(chips)

        self.ai_result = QFrame()
        self.ai_result.setObjectName("InnerCard")
        rl = QVBoxLayout(self.ai_result)
        rl.setContentsMargins(14, 12, 14, 12)
        rl.setSpacing(10)
        head = QHBoxLayout()
        head.setSpacing(8)
        self.ai_result_title = QLabel("")
        self.ai_result_title.setObjectName("CardTitle")
        head.addWidget(self.ai_result_title)
        head.addStretch(1)
        self.ai_result_pill = StatusPill("", "info")
        head.addWidget(self.ai_result_pill)
        rl.addLayout(head)
        self.ai_result_summary = Helper("")
        rl.addWidget(self.ai_result_summary)
        self.ai_result_grid = QGridLayout()
        self.ai_result_grid.setHorizontalSpacing(10)
        self.ai_result_grid.setVerticalSpacing(8)
        rl.addLayout(self.ai_result_grid)
        self.ai_result_reasons = QLabel("")
        self.ai_result_reasons.setObjectName("Helper")
        self.ai_result_reasons.setWordWrap(True)
        rl.addWidget(self.ai_result_reasons)
        self.ai_result_advice = QLabel("")
        self.ai_result_advice.setObjectName("Helper")
        self.ai_result_advice.setWordWrap(True)
        rl.addWidget(self.ai_result_advice)
        btns = QHBoxLayout()
        btns.setSpacing(8)
        self.btn_ai_apply = QPushButton("一键套用")
        self.btn_ai_apply.setObjectName("Primary")
        self._attach_icon(self.btn_ai_apply, "play", "accent_text", 15)
        self.btn_ai_apply.clicked.connect(
            lambda _=False: self._apply_ai_recommendation())
        btns.addWidget(self.btn_ai_apply)
        self.btn_ai_save = QPushButton("存为画质预设")
        self.btn_ai_save.setObjectName("Chip")
        self._attach_icon(self.btn_ai_save, "plus", "text", 14)
        self.btn_ai_save.clicked.connect(
            lambda _=False: self._save_ai_as_profile())
        btns.addWidget(self.btn_ai_save)
        btns.addStretch(1)
        rl.addLayout(btns)
        card.add(self.ai_result)
        self.ai_result.setVisible(False)
        self._ai_reco = None
        return card

    def _signal_is_hdr_optional(self) -> Optional[bool]:
        """当前信号域；尚未读到状态时返回 None（避免误判为 SDR）。"""
        primary = self.manager.primary_session()
        snap = primary.controller.snapshot if primary and primary.controller else None
        if snap is None:
            return None
        if snap.signal_is_hdr is not None:
            return bool(snap.signal_is_hdr)
        if snap.picture_mode is not None:
            return C.is_hdr_mode(snap.picture_mode)
        return None

    def _signal_is_hdr(self) -> bool:
        return bool(self._signal_is_hdr_optional())

    # ── Windows HDR 开关（系统级，手动 + 预设/定时任务联动） ───────────
    def _windows_hdr_supported(self) -> bool:
        state = getattr(self, "_win_hdr_state", None)
        if state is None:
            try:
                state = WIN_HDR.query()
            except Exception as exc:
                state = WIN_HDR.WindowsHdrState(error=str(exc))
            self._win_hdr_state = state
        return bool(getattr(state, "supported", False)
                    and not getattr(state, "error", None))

    def _auto_hdr_switch_available(self) -> bool:
        if not load_settings().get("auto_switch_windows_hdr", True):
            return False
        return self._windows_hdr_supported()

    def _refresh_windows_hdr_async(self) -> None:
        if getattr(self, "_win_hdr_querying", False):
            return
        self._win_hdr_querying = True

        def work():
            try:
                state = WIN_HDR.query()
            except Exception as exc:
                state = WIN_HDR.WindowsHdrState(error=str(exc))
            finally:
                self._win_hdr_querying = False
            self.bridge.hdr_arrived.emit(state)

        threading.Thread(target=work, daemon=True, name="gpro-hdr-read").start()

    @pyqtSlot(object)
    def _on_windows_hdr_state(self, state) -> None:
        self._win_hdr_state = state
        supported = bool(getattr(state, "supported", False))
        enabled = bool(getattr(state, "enabled", False))
        error = getattr(state, "error", None)
        busy = getattr(self, "_win_hdr_busy", False)
        sig = (supported, enabled, error, bool(busy),
               getattr(state, "display_name", ""))
        if getattr(self, "_last_hdr_ui_sig", None) == sig:
            return
        self._last_hdr_ui_sig = sig
        if hasattr(self, "disp_win_hdr"):
            self.disp_win_hdr.set_value(enabled if supported else False)
            self.disp_win_hdr.setEnabled(supported and not busy)
            self.disp_win_hdr.setToolTip(
                (f"当前显示器：{getattr(state, 'display_name', '') or '—'}")
                if supported else (error or "当前系统或显示器不支持 Windows HDR 切换"))
        if hasattr(self, "disp_win_hdr_status"):
            if supported:
                if busy:
                    self.disp_win_hdr_status.set_status("切换中…", "info")
                else:
                    self.disp_win_hdr_status.set_status(
                        "已开启" if enabled else "已关闭",
                        "ok" if enabled else "neutral")
            else:
                self.disp_win_hdr_status.set_status(
                    "不可用" if error else "不支持", "warn")
                self.disp_win_hdr_status.setToolTip(
                    error or "当前 Windows 版本或显示器不支持系统级 HDR 开关")
        if hasattr(self, "quick_panel"):
            self.quick_panel.set_windows_hdr_state(
                supported, enabled, error, busy=busy)

    @pyqtSlot(bool)
    def _on_windows_hdr_busy(self, busy: bool) -> None:
        self._win_hdr_busy = bool(busy)
        self._last_hdr_ui_sig = None
        state = getattr(self, "_win_hdr_state", None)
        supported = bool(state and getattr(state, "supported", False))
        enabled = bool(state and getattr(state, "enabled", False))
        if hasattr(self, "disp_win_hdr"):
            self.disp_win_hdr.setEnabled(supported and not self._win_hdr_busy)
            if self._win_hdr_busy and hasattr(self, "disp_win_hdr_status"):
                self.disp_win_hdr_status.set_status("切换中…", "info")
        if hasattr(self, "quick_panel"):
            self.quick_panel.set_windows_hdr_state(
                supported, enabled, getattr(state, "error", None),
                busy=self._win_hdr_busy)
        # 切换结束后立即按最新状态重绘（不等下一次周期轮询），
        # 避免显示页/浮窗停留在「切换中…」
        if not self._win_hdr_busy and state is not None:
            self._on_windows_hdr_state(state)

    def _on_windows_hdr_toggled(self, checked: bool) -> None:
        if getattr(self, "_win_hdr_busy", False):
            return
        if self._remote_mode:
            self.log(
                "warn",
                "远程桌面会话中已冻结全部配置写入（含 Windows HDR 切换），"
                "退出远程后恢复原定时预设逻辑")
            state = getattr(self, "_win_hdr_state", None)
            if state is not None:
                self._last_hdr_ui_sig = None
                self._on_windows_hdr_state(state)
            return
        if not self._windows_hdr_supported():
            self._refresh_windows_hdr_async()
            self.log("warn", "当前环境无法切换 Windows HDR：系统不支持或不在交互式桌面会话")
            return
        self.request_windows_hdr(bool(checked), source="显示页")

    def _on_auto_hdr_toggled(self, checked: bool) -> None:
        s = load_settings()
        s["auto_switch_windows_hdr"] = bool(checked)
        save_settings(s)
        self.log("info", "预设与定时任务自动切换 Windows HDR 已"
                 + ("开启" if checked else "关闭"))
        QTimer.singleShot(0, self._refresh_profile_list)

    def request_windows_hdr(self, enabled: bool, source: str = "手动") -> None:
        """手动切换 Windows HDR：异步写入 + 状态回读 + 等待显示器信号域回读。"""
        if getattr(self, "_win_hdr_busy", False):
            return
        if self._remote_mode:
            self.log(
                "warn",
                "远程桌面会话中已冻结全部配置写入（含 Windows HDR 切换），"
                "退出远程后恢复原定时预设逻辑")
            self._refresh_windows_hdr_async()
            return
        state = getattr(self, "_win_hdr_state", None)
        if not state or not getattr(state, "supported", False):
            self._refresh_windows_hdr_async()
            self.log("warn", "Windows HDR 不可用：系统不支持或当前不是交互式桌面会话")
            return
        enabled = bool(enabled)
        self._on_windows_hdr_busy(True)
        self.log("info", f"正在{'开启' if enabled else '关闭'} Windows HDR（{source}）…")

        def work():
            err: Optional[str] = None
            st = WIN_HDR.query()
            try:
                st = WIN_HDR.set_enabled(enabled, wait=True)
            except Exception as exc:
                err = str(exc)
                st = WIN_HDR.query()
            self.bridge.hdr_arrived.emit(st)
            if err:
                self.log("error", f"Windows HDR 切换失败：{err}")
            else:
                targets = self.manager.targets()
                failed: list[str] = []
                for ctrl in targets:
                    if not ctrl.wait_signal_domain(enabled, timeout=5.5):
                        failed.append(ctrl.client.device_id[:8])
                if failed:
                    self.log(
                        "error",
                        f"Windows HDR 已{'开启' if enabled else '关闭'}，但显示器 "
                        f"{', '.join(failed)} 信号域回读仍不是 "
                        f"{'HDR' if enabled else 'SDR'}（请检查信号源或线缆）")
                else:
                    domain = "HDR" if enabled else "SDR"
                    self.log(
                        "info",
                        f"Windows HDR 已{'开启' if enabled else '关闭'}，"
                        f"回读一致（显示器信号：{domain}）")
            self.bridge.hdr_busy.emit(False)

        threading.Thread(target=work, daemon=True, name="gpro-hdr-set").start()

    def _generate_ai_recommendation(self, text=None) -> None:
        if isinstance(text, bool):  # clicked 传来的 checked 不是文本
            text = None
        if isinstance(text, str):
            self.ai_scene_input.setText(text)
            query = text
        else:
            query = self.ai_scene_input.text()
            # 手动输入 / 回车生成时清空快捷场景的选中态
            for b in self._ai_chip_buttons:
                b.setChecked(False)
        rec = AI_RECO.recommend(
            query, is_hdr=self._signal_is_hdr(),
            now_hour=time.localtime().tm_hour,
            auto_hdr=self._auto_hdr_switch_available())
        if rec.mismatch:
            # 信号域不匹配：弹窗提示，不生成结果 / 预设 / 定时任务
            self._ai_reco = None
            if hasattr(self, "ai_result"):
                self.ai_result.setVisible(False)
            self.log("warn", f"AI 推荐未生成：{rec.mismatch}")
            self._show_warning_popup("信号模式不匹配", rec.mismatch,
                                     dedupe_key="ai:" + rec.mismatch)
            return
        self._ai_reco = rec
        self._render_ai_recommendation(rec)
        self.log("info", f"AI 推荐：{query.strip() or '均衡日用'} → {rec.scene}")

    def _render_ai_recommendation(self, rec) -> None:
        self.ai_result_title.setText(rec.scene)
        if getattr(rec, "needs_hdr_switch", False):
            self.ai_result_pill.set_status(
                "套用时自动开启 Windows HDR" if rec.is_hdr
                else "套用时自动关闭 Windows HDR", "info")
        else:
            self.ai_result_pill.set_status(
                "HDR 画面域" if rec.is_hdr else "SDR 画面域",
                "ok" if rec.is_hdr else "neutral")
        self.ai_result_summary.setText(rec.summary)
        grid = self.ai_result_grid
        while grid.count():
            item = grid.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        for i, (k, v) in enumerate(rec.chips()):
            box = QFrame()
            box.setObjectName("InnerCard")
            bl = QHBoxLayout(box)
            bl.setContentsMargins(10, 6, 10, 6)
            bl.setSpacing(6)
            kl = QLabel(k)
            kl.setObjectName("Helper")
            vl = QLabel(v)
            vl.setObjectName("ControlValue")
            bl.addWidget(kl)
            bl.addStretch(1)
            bl.addWidget(vl)
            grid.addWidget(box, i // 2, i % 2)
        self.ai_result_reasons.setText(
            "推荐依据\n" + "\n".join(f"· {r}" for r in rec.reasons))
        advice = list(getattr(rec, "advice", []) or [])
        self.ai_result_advice.setText(
            "使用建议\n" + "\n".join(f"· {a}" for a in advice))
        self.ai_result_advice.setVisible(bool(advice))
        self.ai_result.setVisible(True)

    def _apply_ai_recommendation(self) -> None:
        rec = self._ai_reco
        if rec is None:
            return
        probe = AUTO.Profile(name=rec.scene, values=dict(rec.values))
        auto_ok = self._auto_hdr_switch_available()
        reason = AUTO.profile_domain_mismatch(probe, self._signal_is_hdr_optional())
        if rec.mismatch or (reason and not auto_ok):
            msg = rec.mismatch or (reason + "，且自动切换 Windows HDR 已关闭或不可用")
            self.log("error", f"AI 推荐无法套用：{msg}")
            self._show_warning_popup("信号模式不匹配", msg, dedupe_key="ai-apply")
            return
        self._apply_recommended(rec.as_config(),
                                ensure_profile=probe if auto_ok else None)

    def _save_ai_as_profile(self) -> None:
        rec = self._ai_reco
        if rec is None:
            return
        probe = AUTO.Profile(name=rec.scene, values=dict(rec.values))
        auto_ok = self._auto_hdr_switch_available()
        reason = AUTO.profile_domain_mismatch(probe, self._signal_is_hdr_optional())
        if rec.mismatch or (reason and not auto_ok):
            msg = rec.mismatch or (reason + "，且自动切换 Windows HDR 已关闭或不可用")
            self.log("error", f"AI 推荐无法保存为场景预设：{msg}")
            self._show_warning_popup("信号模式不匹配", msg, dedupe_key="ai-save")
            return
        dlg = SavePresetDialog(rec.scene, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        self._commit_ai_profile(dlg.name, dlg.include_audio, dlg.include_light)

    @staticmethod
    def _compose_ai_profile(name: str, rec, snapshot: Optional[Snapshot],
                            include_audio: bool, include_light: bool) -> AUTO.Profile:
        """组装 AI 推荐保存的场景预设。

        画面参数始终来自推荐；「同时应用当前声音/氛围灯配置」勾选时才从
        显示器当前快照抓取对应字段，未勾选则剥离并关闭对应应用开关。
        """
        values = {k: v for k, v in rec.values.items()
                  if k not in AUDIO_FIELDS and k not in LIGHT_FIELDS and v is not None}
        if include_audio and snapshot is not None:
            for key in AUDIO_FIELDS:
                val = getattr(snapshot, key, None)
                if val is not None:
                    values[key] = val
        if include_light and snapshot is not None:
            for key in LIGHT_FIELDS:
                val = getattr(snapshot, key, None)
                if val is not None:
                    values[key] = val
        return AUTO.Profile(name=name, values=values,
                            apply_audio=bool(include_audio),
                            apply_light=bool(include_light))

    def _commit_ai_profile(self, name: str, include_audio: bool,
                           include_light: bool) -> AUTO.Profile:
        primary = self.manager.primary_session()
        snapshot = primary.controller.snapshot if primary and primary.controller else None
        profile = self._compose_ai_profile(
            name, self._ai_reco, snapshot, include_audio, include_light)
        profiles = [p for p in AUTO.load_profiles() if p.name != name]
        profiles.append(profile)
        AUTO.save_profiles(profiles)
        self._selected_profile_name = name
        self._refresh_profile_list()
        scope = []
        scope.append("画面参数")
        if include_audio:
            scope.append("当前声音配置")
        if include_light:
            scope.append("当前氛围灯配置")
        self.log("info", f"已将 AI 推荐「{self._ai_reco.scene}」保存为场景预设："
                         f"{name}（{' + '.join(scope)}）")
        QMessageBox.information(
            self, "已保存",
            f"已保存为场景预设「{name}」，可在「场景预设」页查看详情，或到「自动化」页设为定时任务。")
        return profile

    def _page_picture(self) -> None:
        area, lay = self._new_page()
        self._insert(lay, PageHeader("场景预设", "管理场景预设、AI 推荐与手动画面调整"))

        bar = QFrame()
        bar.setObjectName("InnerCard")
        bar_lay = QHBoxLayout(bar)
        bar_lay.setContentsMargins(12, 7, 12, 7)
        bar_lay.addWidget(Helper("当前预设"))
        self.pic_preset_name = QLabel("未使用预设")
        self.pic_preset_name.setObjectName("ControlLabel")
        bar_lay.addWidget(self.pic_preset_name)
        bar_lay.addStretch(1)
        reset_btn = QPushButton("还原出厂设置")
        reset_btn.setObjectName("Link")
        reset_btn.setToolTip("调用显示器自身的「按当前画面模式恢复出厂默认」")
        self._attach_icon(reset_btn, "refresh", "accent", 13)
        self.btn_reset_factory = reset_btn
        bar_lay.addWidget(reset_btn)
        self._insert(lay, bar)

        # AI 推荐设置：输入场景 → 自动生成整组画质方案 → 一键套用 / 存为场景预设
        self._insert(lay, self._build_ai_recommend_card())

        # 场景预设管理：左侧列表，右侧详情（选中即展示画面 / 声音 / 氛围灯）
        add_btn = QPushButton("+ 新建预设")
        add_btn.setObjectName("Primary")
        prof_card = Card("场景预设", "保存画面、音量与氛围灯参数", extra=add_btn)
        self.btn_save_profile = add_btn
        self.profile_name = QLineEdit()
        self.profile_name.setPlaceholderText("预设名称，例如：白天办公 / 夜间观影")
        prof_card.add(self.profile_name)
        opts = QHBoxLayout()
        self.profile_include_audio = ToggleSwitch("包含音量与音效")
        self.profile_include_audio.setChecked(True)
        self.profile_include_light = ToggleSwitch("包含氛围灯")
        self.profile_include_light.setChecked(True)
        opts.addWidget(self.profile_include_audio)
        opts.addWidget(self.profile_include_light)
        opts.addStretch(1)
        prof_card.add_layout(opts)
        self.profile_list = QVBoxLayout()
        self.profile_list.setSpacing(8)
        prof_card.add_layout(self.profile_list)
        self.profile_empty = Helper("尚无预设。调好显示器后输入名称并点击「+ 新建预设」。")
        prof_card.add(self.profile_empty)

        detail_card = Card("预设详情", "选中左侧预设即展示画面、声音与氛围灯方案")
        detail_card.add(Helper("切换任务时会按预设自动切换 HDR / SDR 信号域（可在概览的自动切换开关关闭）"))
        self.profile_detail_host = QFrame()
        self.profile_detail_host.setObjectName("InnerCard")
        self.profile_detail_layout = QVBoxLayout(self.profile_detail_host)
        self.profile_detail_layout.setContentsMargins(14, 12, 14, 12)
        self.profile_detail_layout.setSpacing(8)
        detail_card.add(self.profile_detail_host)
        self._insert(lay, PairRow(prof_card, detail_card))

        self._insert(lay, SectionLabel("手动调整 · 仅当前生效，不写入场景预设"))

        # 左列
        left = QVBoxLayout()
        left.setSpacing(18)

        c = Card("模式")
        all_modes = C.SDR_MODES + C.HDR_MODES
        self.disp_picture_mode = ControlPicker("画面模式", all_modes)
        c.add(self.disp_picture_mode)
        self.disp_win_hdr = ControlToggle(
            "Windows HDR 输出",
            subtitle="切换系统 HDR 开关；显示器会自动跟随到 HDR / SDR 信号域")
        self.disp_win_hdr.setEnabled(False)  # 读取到系统支持状态后启用
        c.add(self.disp_win_hdr)
        self.disp_auto_hdr = ControlToggle(
            "预设与定时任务自动切换 HDR",
            checked=bool(load_settings().get("auto_switch_windows_hdr", True)),
            subtitle="套用/定时触发预设时自动开关 Windows HDR，并回读信号域后再写入")
        c.add(self.disp_auto_hdr)
        self.disp_win_hdr_row = QHBoxLayout()
        self.disp_win_hdr_row.addWidget(QLabel("Windows HDR 状态"))
        self.disp_win_hdr_row.addStretch(1)
        self.disp_win_hdr_status = StatusPill("检测中", "neutral")
        self.disp_win_hdr_row.addWidget(self.disp_win_hdr_status)
        c.add_layout(self.disp_win_hdr_row)
        self.disp_hdr_row = QHBoxLayout()
        self.disp_hdr_row.addWidget(QLabel("显示器信号域"))
        self.disp_hdr_row.addStretch(1)
        self.disp_hdr_status = StatusPill("—", "neutral")
        self.disp_hdr_row.addWidget(self.disp_hdr_status)
        c.add_layout(self.disp_hdr_row)
        left.addWidget(c)

        c = Card("亮暗与控光")
        self.disp_backlight = ControlSlider("背光", 1, 100, 50)
        self.disp_black_level = ControlSlider("黑色级别", 0, 100, 50)
        self.disp_contrast = ControlSlider("对比度", 0, 100, 50)
        self.disp_local_dimming = ControlPicker("精密控光", C.LOCAL_DIMMING_OPTIONS)
        c.add(self.disp_backlight)
        c.add(self.disp_black_level)
        c.add(self.disp_contrast)
        c.add(self.disp_local_dimming)
        c.add(Divider())
        self.disp_hdr_tone = ControlPicker("HDR 色调映射", C.HDR_TONE_OPTIONS)
        c.add(self.disp_hdr_tone)
        self.disp_low_blue = ControlPicker("低蓝光", C.LOW_BLUE_LIGHT_OPTIONS)
        c.add(self.disp_low_blue)
        left.addWidget(c)
        left.addStretch(1)

        # 右列
        right = QVBoxLayout()
        right.setSpacing(18)

        c = Card("色彩")
        self.disp_saturation = ControlSlider("饱和度", 0, 100, 50)
        self.disp_hue = ControlSlider("色调", 0, 100, 50)
        self.disp_color_temp = ControlPicker("色温", C.COLOR_TEMP_OPTIONS)
        c.add(self.disp_saturation)
        c.add(self.disp_hue)
        c.add(self.disp_color_temp)
        gain_box = QVBoxLayout()
        gain_box.setSpacing(8)
        self.disp_red = ControlSlider("红色增益", 524, 1524, 1024, unit="")
        self.disp_green = ControlSlider("绿色增益", 524, 1524, 1024, unit="")
        self.disp_blue = ControlSlider("蓝色增益", 524, 1524, 1024, unit="")
        for w in (self.disp_red, self.disp_green, self.disp_blue):
            gain_box.addWidget(w)
        self.disp_gain_box = QWidget()
        self.disp_gain_box.setLayout(gain_box)
        c.add(self.disp_gain_box)
        self.disp_color_space = ControlPicker("色域", C.GAMUT_OPTIONS)
        c.add(self.disp_color_space)
        right.addWidget(c)

        c = Card("清晰度与专业画质")
        self.disp_sharpness = ControlSlider("锐度", 0, 100, 0)
        self.disp_dynamic = ControlPicker("动态清晰度", C.DYNAMIC_DEFINITION_OPTIONS)
        self.disp_response = ControlPicker("灰阶响应时间", C.RESPONSE_TIME_OPTIONS)
        self.disp_gamma = ControlPicker("伽马", C.GAMMA_MODE_OPTIONS)
        self.disp_gamma_offset = ControlPicker("伽马偏移", C.GAMMA_OFFSET_OPTIONS)
        self.disp_black_stretch = ControlPicker("黑色级别延伸", C.BLACK_STRETCH_OPTIONS)
        self.disp_hdmi_range = ControlPicker("HDMI RGB 范围", C.HDMI_RGB_RANGE_OPTIONS)
        for w in (self.disp_sharpness, self.disp_dynamic, self.disp_response,
                  self.disp_gamma, self.disp_gamma_offset, self.disp_black_stretch,
                  self.disp_hdmi_range):
            c.add(w)
        right.addWidget(c)
        right.addStretch(1)

        pair = QWidget()
        pl = QHBoxLayout(pair)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(18)
        pl.addLayout(left, 1)
        pl.addLayout(right, 1)
        self._insert(lay, pair)
        self._add_page("picture", area)

    def _page_audio(self) -> None:
        area, lay = self._new_page()
        self._insert(lay, PageHeader("声音", "音效模式、声场细节与 5 段均衡器"))

        left = QVBoxLayout()
        left.setSpacing(18)
        c = Card("基础音频")
        self.aud_volume = ControlSlider("音量", 0, 100, 50)
        self.aud_mute = ControlToggle("静音")
        self.aud_output = ControlPicker("音频输出", C.AUDIO_OUTPUT_OPTIONS)
        self.aud_mode = ControlPicker("音效模式", C.SOUND_MODE_OPTIONS)
        for w in (self.aud_volume, self.aud_mute, self.aud_output, self.aud_mode):
            c.add(w)
        left.addWidget(c)

        c = Card("音效增强")
        self.aud_surround = ControlSlider("声场展宽", 0, 10, 0, unit="")
        self.aud_dialogue = ControlSlider("人声增强", 0, 10, 0, unit="")
        self.aud_bass = ControlSlider("低音增强", 0, 10, 0, unit="")
        for w in (self.aud_surround, self.aud_dialogue, self.aud_bass):
            c.add(w)
        left.addWidget(c)
        left.addStretch(1)

        reset_eq = QPushButton("重置均衡器")
        reset_eq.setObjectName("Chip")
        c = Card("均衡器", "120 Hz – 10 KHz", extra=reset_eq)
        self.btn_reset_eq = reset_eq
        self.aud_eq: list[ControlSlider] = []
        for freq in C.EQ_FREQUENCIES:
            row = ControlSlider(freq, -10, 10, 0,
                                formatter=lambda v: f"{v:+d} dB" if v else "0 dB")
            self.aud_eq.append(row)
            c.add(row)
        right = QVBoxLayout()
        right.addWidget(c)
        right.addStretch(1)

        pair = QWidget()
        pl = QHBoxLayout(pair)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(18)
        pl.addLayout(left, 1)
        pl.addLayout(right, 1)
        self._insert(lay, pair)
        self._add_page("audio", area)

    def _page_game(self) -> None:
        area, lay = self._new_page()
        self._insert(lay, PageHeader("游戏", "独立手动场景：准星、竞技显示与屏幕辅助工具"))
        self._insert(lay, Helper(
            "游戏调整与概览、悬浮球的手动调整一样属于临时手动层：若与自动化预设冲突，"
            "退出/重启程序或切换定时任务后自动恢复为自动化预设；没有冲突时在自动化时段外一直生效。"))

        c = Card("游戏子模式")
        self.game_preset = GridPicker(C.GAME_PRESETS, columns=3)
        for val, icon_name in ((0, "monitor"), (1, "target"), (2, "sparkle"),
                               (3, "overview"), (4, "game"), (5, "zap")):
            b = self.game_preset.buttons.get(val)
            if b is not None:
                self._attach_icon(b, icon_name, "sub", 15, active_key="accent_text")
        c.add(self.game_preset)

        c_cross = Card("准星")
        self.game_crosshair = ControlPicker("准星样式", C.CROSSHAIR_OPTIONS)
        self.game_dyn_crosshair = ControlPicker("动态准星", C.DYNAMIC_CROSSHAIR_OPTIONS)
        self.game_scope = ControlPicker("狙击镜", C.SCOPE_OPTIONS)
        self.game_scope_night = ControlPicker("狙击镜夜视", C.SCOPE_NIGHT_OPTIONS)
        for w in (self.game_crosshair, self.game_dyn_crosshair,
                  self.game_scope, self.game_scope_night):
            c_cross.add(w)

        c_comp = Card("竞技显示")
        self.game_320 = ControlToggle("320Hz 竞技模式", subtitle="切换 EDID，系统将在数秒内重新识别显示器")
        self.game_freesync = ControlToggle("FreeSync Premium Pro", subtitle="切换后可能短暂黑屏并重新协商链路")
        c_comp.add(self.game_320)
        c_comp.add(self.game_freesync)
        c_comp.add(Divider())
        self.game_sync_vrr = ControlToggle("同步开关 320Hz 与 FreeSync",
                                           subtitle="拨动任一竞技开关时，同步开启或关闭两者")
        c_comp.add(self.game_sync_vrr)

        c_assist = Card("屏幕辅助")
        self.game_fps = ControlPicker("FPS 计数器", C.FPS_COUNTER_OPTIONS)
        self.game_stopwatch = ControlPicker("秒表", C.STOPWATCH_OPTIONS)
        self.game_timer = ControlPicker("定时器", C.TIMER_OPTIONS)
        for w in (self.game_fps, self.game_stopwatch, self.game_timer):
            c_assist.add(w)

        grid = QWidget()
        gl = QGridLayout(grid)
        gl.setContentsMargins(0, 0, 0, 0)
        gl.setSpacing(18)
        gl.addWidget(c, 0, 0)
        gl.addWidget(c_cross, 0, 1)
        gl.addWidget(c_comp, 1, 0)
        gl.addWidget(c_assist, 1, 1)
        self._insert(lay, grid)
        self._add_page("game", area)

    def _page_light(self) -> None:
        area, lay = self._new_page()
        self._insert(lay, PageHeader("氛围灯", "显示器背部炫彩灯模式、亮度与颜色"))

        c = Card("炫彩灯")
        self.light_mode = ControlPicker("模式", C.LIGHT_MODE_OPTIONS)
        self.light_illumination = ControlSlider("亮度挡位", 1, 15, 8, unit="")
        self.light_color_temp = ControlPicker("照明色温", C.LIGHT_COLOR_TEMP_OPTIONS)
        self.light_color = ControlPicker("纯色颜色", C.LIGHT_COLOR_OPTIONS)
        for w in (self.light_mode, self.light_illumination,
                  self.light_color_temp, self.light_color):
            c.add(w)

        prev = Card("预览")
        self.light_preview = QFrame()
        self.light_preview.setObjectName("Preview")
        self.light_preview.setMinimumHeight(190)
        prev.add(self.light_preview)
        pills = QHBoxLayout()
        pills.setSpacing(8)
        self.light_pill_mode = StatusPill("未知模式")
        self.light_pill_bright = StatusPill("亮度 —", "info")
        self.light_pill_color = StatusPill("—")
        pills.addWidget(self.light_pill_mode)
        pills.addWidget(self.light_pill_bright)
        pills.addWidget(self.light_pill_color)
        pills.addStretch(1)
        prev.add_layout(pills)
        self._insert(lay, PairRow(c, prev))
        self._add_page("light", area)

    def _page_automation(self) -> None:
        area, lay = self._new_page()
        self._insert(lay, PageHeader("自动化", "按时间段自动切换场景预设；场景预设与 AI 推荐在「场景预设」页管理。"))

        self.auto_scope_label = Helper("")
        self._insert(lay, self.auto_scope_label)

        # 时间线总览：全部启用任务按 0–24h 时间轴展示（不再截断为 2 条）
        self.auto_timeline_now = QLabel("")
        self.auto_timeline_now.setObjectName("Helper")
        self.auto_timeline = Card("今日时间线", "全部启用任务按时间排列",
                                  extra=self.auto_timeline_now)
        self.auto_timeline_widget = ScheduleTimeline()
        self.auto_timeline.add(self.auto_timeline_widget)
        self.auto_rule_grid = QGridLayout()
        self.auto_rule_grid.setHorizontalSpacing(12)
        self.auto_rule_grid.setVerticalSpacing(10)
        self.auto_timeline.add_layout(self.auto_rule_grid)
        self.auto_timeline_empty = Helper("暂无启用的定时任务。启用后会按时间段显示在时间轴上。")
        self.auto_timeline.add(self.auto_timeline_empty)
        self._insert(lay, self.auto_timeline)

        # 定时任务（场景预设已迁到「场景预设」页，这里保留跳转入口）
        task_btn = QPushButton("+ 新增任务")
        task_btn.setObjectName("Primary")
        manage_btn = QPushButton("管理场景预设")
        manage_btn.setObjectName("Link")
        manage_btn.clicked.connect(lambda _=False: self.switch_page("picture"))
        self.btn_manage_profiles = manage_btn
        actions = QWidget()
        al = QHBoxLayout(actions)
        al.setContentsMargins(0, 0, 0, 0)
        al.setSpacing(8)
        al.addWidget(manage_btn)
        al.addWidget(task_btn)
        c2 = Card("定时任务", "每日按时段自动切换场景预设", extra=actions)
        self.btn_add_task = task_btn
        self.auto_task_status = Helper("暂无自动任务")
        c2.add(self.auto_task_status)
        c2.add(Divider())
        self.task_list = QVBoxLayout()
        self.task_list.setSpacing(8)
        c2.add_layout(self.task_list)
        self.task_empty = Helper("暂无定时任务，点击「+ 新增任务」设置生效时间段。")
        c2.add(self.task_empty)
        self._insert(lay, c2)
        self._add_page("automation", area)

    def _page_settings(self) -> None:
        area, lay = self._new_page()
        self._insert(lay, PageHeader("设置", "设备连接、外观偏好、配置备份与运行日志"))

        # 显示模式：自动识别笔记本（内置屏）/ 台式机（仅外接显示器）
        from core import display_mode as DM
        c_mode = Card("显示模式", "区分有内置屏的笔记本与仅外接显示器的台式机")
        self.set_display_mode = ControlPicker(
            "设备类型",
            [("自动识别", "auto"), ("笔记本（有内置屏）", "laptop"), ("台式机（仅外接）", "desktop")],
            DM.get_display_mode_preference(), width=160)
        c_mode.add(self.set_display_mode)
        self.set_display_mode_hint = Helper("")
        c_mode.add(self.set_display_mode_hint)
        self._insert(lay, c_mode)

        # 左：显示器与连接（含重命名）
        status_pill = StatusPill("未连接", "neutral")
        c = Card("显示器与连接", extra=status_pill)
        self.set_status_pill = status_pill
        self.set_status = Helper("")
        c.add(self.set_status)

        primary = self._primary_device_session()
        alias_now = (primary.cred.alias if primary else "") or (primary.label if primary else "")
        form = QGridLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(10)
        form.setColumnMinimumWidth(0, 68)

        lbl_alias = QLabel("显示器名称")
        lbl_alias.setObjectName("ControlLabel")
        self.set_alias = QLineEdit(alias_now)
        self.set_alias.setMaxLength(24)
        self.set_alias.setPlaceholderText("例如：主显示器 / 书房大屏")
        self.set_alias.setClearButtonEnabled(True)
        self.set_alias.returnPressed.connect(self._apply_alias_rename)
        self.btn_rename_device = QPushButton("重命名")
        self.btn_rename_device.setObjectName("Chip")
        self.btn_rename_device.setToolTip("保存新的显示器名称")
        self.btn_rename_device.clicked.connect(lambda _=False: self._apply_alias_rename())
        self._attach_icon(self.btn_rename_device, "edit", "text", 14)
        form.addWidget(lbl_alias, 0, 0)
        form.addWidget(self.set_alias, 0, 1)
        form.addWidget(self.btn_rename_device, 0, 2)

        lbl_host = QLabel("显示器地址")
        lbl_host.setObjectName("ControlLabel")
        self.set_host = QLineEdit(self.cred.host if self.cred else "")
        self.set_host.setPlaceholderText("192.168.50.xxx")
        form.addWidget(lbl_host, 1, 0)
        form.addWidget(self.set_host, 1, 1, 1, 2)
        c.add_layout(form)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_reconnect = QPushButton("重新连接")
        self.btn_reconnect.setObjectName("Primary")
        self._attach_icon(self.btn_reconnect, "refresh", "accent_text", 15)
        self.btn_scan = QPushButton("搜索显示器")
        self._attach_icon(self.btn_scan, "search", "text", 15)
        btn_row.addWidget(self.btn_reconnect)
        btn_row.addWidget(self.btn_scan)
        btn_row.addStretch(1)
        c.add_layout(btn_row)

        btn_row2 = QHBoxLayout()
        btn_row2.setSpacing(8)
        self.btn_pair = QPushButton("首次配对 / 重新配对")
        self.btn_unpair = QPushButton("清除配对")
        self.btn_unpair.setObjectName("DangerGhost")
        btn_row2.addWidget(self.btn_pair)
        btn_row2.addStretch(1)
        btn_row2.addWidget(self.btn_unpair)
        c.add_layout(btn_row2)

        btn_row3 = QHBoxLayout()
        btn_row3.setSpacing(8)
        self.btn_uninstall_agent = QPushButton("卸载显示器端 Agent")
        self.btn_uninstall_agent.setObjectName("DangerGhost")
        self.btn_uninstall_agent.setToolTip(
            "通过无线 ADB 卸载显示器上的 Agent 并清理本机配对凭据（完成后会恢复关闭 ADB）")
        self.btn_uninstall_agent.setEnabled(False)
        btn_row3.addWidget(self.btn_uninstall_agent)
        btn_row3.addStretch(1)
        c.add_layout(btn_row3)

        c.add(Divider())
        c.add(SectionLabel("设备信息"))
        for label, key, default in (
            ("设备型号", "device_model", "Redmi G Pro 27U 2026"),
            ("Agent TCP 端口", "port", "39876"),
            ("协议版本", "protocol", "v3 · JSON Lines"),
            ("显示器端 Agent", "agent_version", "—"),
            ("Agent 升级状态", "agent_upgrade", "—"),
        ):
            row = QHBoxLayout()
            row.addWidget(QLabel(label))
            row.addStretch(1)
            v = QLabel(default)
            v.setObjectName("ControlValue")
            row.addWidget(v)
            c.add_layout(row)
            setattr(self, f"info_{key}", v)

        # 多台显示器时的已配对列表（单台由上方名称行管理）
        self.device_more = QWidget()
        dml = QVBoxLayout(self.device_more)
        dml.setContentsMargins(0, 0, 0, 0)
        dml.setSpacing(8)
        dml.addWidget(Divider())
        dml.addWidget(SectionLabel("已配对的显示器"))
        self.device_list = QVBoxLayout()
        self.device_list.setSpacing(8)
        dml.addLayout(self.device_list)
        self.device_empty = Helper("尚未配对显示器")
        dml.addWidget(self.device_empty)
        self.device_more.setVisible(False)
        c.add(self.device_more)

        # 右：外观与启动 + 运行日志
        right = QVBoxLayout()
        right.setSpacing(18)
        c2 = Card("外观与启动")
        s = load_settings()
        self.set_theme = ControlPicker("应用主题",
                                       [("跟随系统", "system"), ("浅色", "light"), ("深色", "dark")],
                                       s.get("theme", "system"), width=120)
        self.set_close_behavior = ControlPicker("关闭主窗口时",
                                                [("最小化到托盘", "tray"), ("退出程序", "quit")],
                                                "tray" if s.get("minimize_to_tray", True) else "quit",
                                                width=120)
        self.set_autostart = ControlToggle("开机自启", s.get("autostart", False),
                                           subtitle="写入当前用户的启动项")
        self.set_restore = ControlToggle("连接时恢复上次亮度与音量",
                                         s.get("restore_on_connect", False))
        self.set_screen_off_wake = ControlToggle(
            "仅关画面时键鼠自动点亮", s.get("screen_off_auto_wake", True),
            subtitle="只响应本地物理键鼠；远程控制与虚拟键鼠不会点亮画面")
        try:
            _auto_min = max(0, min(1440, int(s.get("screen_off_auto_minutes", 10))))
        except (TypeError, ValueError):
            _auto_min = 10
        self.set_screen_off_auto = ControlSpin(
            "无本地键鼠自动仅关画面",
            minimum=0, maximum=1440, value=_auto_min,
            suffix=" 分钟", special_zero="关闭",
            subtitle="0 为关闭 · 可自定义 1–1440 分钟")
        for w in (self.set_theme, self.set_close_behavior, self.set_autostart,
                  self.set_restore, self.set_screen_off_wake, self.set_screen_off_auto):
            c2.add(w)
        right.addWidget(c2)

        export_btn = QPushButton("导出日志…")
        export_btn.setObjectName("Chip")
        export_btn.setToolTip("导出单文件脱敏诊断报告（环境 / 最近告警 / 运行日志），可直接发给他人排障")
        self._attach_icon(export_btn, "export", "text", 14)
        c3 = Card("运行日志", extra=export_btn)
        self.btn_export_log = export_btn
        self.log_view = QTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMinimumHeight(180)
        c3.add(self.log_view)
        right.addWidget(c3)
        right.addStretch(1)

        left_col = QVBoxLayout()
        left_col.setSpacing(18)
        left_col.addWidget(c)

        c_cfg = Card("配置备份", "导出 / 导入场景预设、定时任务与偏好设置")
        self.btn_export_config = QPushButton("导出配置…")
        self.btn_export_config.setObjectName("Primary")
        self._attach_icon(self.btn_export_config, "export", "accent_text", 15)
        self.btn_import_config = QPushButton("导入配置…")
        self.btn_import_config.setObjectName("Chip")
        self._attach_icon(self.btn_import_config, "import", "text", 14)
        cfg_row = QHBoxLayout()
        cfg_row.setSpacing(8)
        cfg_row.addWidget(self.btn_export_config)
        cfg_row.addWidget(self.btn_import_config)
        cfg_row.addStretch(1)
        c_cfg.add_layout(cfg_row)
        c_cfg.add(Helper(
            "导出为 JSON：场景预设、定时任务与偏好设置，不含显示器配对凭据与日志。"
            "导入会替换现有场景预设与定时任务并重置调度状态。"))
        left_col.addWidget(c_cfg)
        left_col.addStretch(1)

        pair = QWidget()
        pl = QHBoxLayout(pair)
        pl.setContentsMargins(0, 0, 0, 0)
        pl.setSpacing(18)
        pl.addLayout(left_col, 1)
        pl.addLayout(right, 1)
        self._insert(lay, pair)
        self._add_page("settings", area)

    def _apply_alias_rename(self) -> None:
        """保存设置页中的显示器名称，并同步侧栏、托盘提示与设备列表。"""
        primary = self._primary_device_session()
        if primary is None:
            self.log("warn", "尚未配对显示器，无法重命名")
            return
        name = self.set_alias.text().strip()
        if not name:
            QMessageBox.warning(self, "提示", "显示器名称不能为空")
            self.set_alias.setFocus()
            return
        old = primary.cred.alias
        if name == old:
            self.set_alias.setText(old)
            return
        self.manager.set_alias(primary.key, name)
        self.log("info", f"已重命名显示器：{old or '未命名'} → {name}")
        self._refresh_device_rows()
        self._update_status_pill()
        self._refresh_summary()

    # ── 信号绑定 ──────────────────────────────────────────────────────
    def _connect_actions(self) -> None:
        self.nav_group.idClicked.connect(lambda _: self.switch_page(
            next(k for k, b in self.nav_buttons.items()
                 if b is self.nav_group.checkedButton())
        ))
        self.btn_refresh_side.clicked.connect(self.refresh_now)

        # 概览
        self.ov_backlight.valueChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_backlight(x)), "ov_backlight"))
        self.ov_volume.valueChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_volume(x)), "ov_volume"))
        self.ov_mute.toggled.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_muted(x)), "ov_mute", 0))
        self.ov_contrast.valueChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_picture_setting_field("contrast", x, ["picture_contrast"])),
                "ov_contrast"))
        self.ov_sharpness.valueChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_picture_setting_field("sharpness", x, ["picture_sharpness"])),
                "ov_sharpness"))
        self.ov_sdr_modes.selected.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_picture_mode(x)), "ov_mode", 0))
        self.ov_hdr_modes.selected.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_picture_mode(x)), "ov_mode", 0))
        for w, field, keys in (
            (self.ov_color_temp, "color_temp", ["picture_color_temperature"]),
            (self.ov_gamut, "color_space",
             ["tv_picture_advanced_video_color_space", "tv_picture_video_color_space"]),
            (self.ov_local_dimming, "local_dimming",
             ["picture_local_dimming", "tv_picture_video_local_dimming"]),
            (self.ov_dynamic, "dynamic_definition", ["picture_dynamic_definition"]),
            (self.ov_response, "response_time", ["picture_response_time"]),
        ):
            key = "ov_" + field
            w.currentChanged.connect(lambda v, f=field, k=keys, dk=key: self._command(
                lambda: self.manager.broadcast(
                    lambda c, x=v, f=f, k=k: c.set_picture_jni_field(f, x, k)), dk, 0))
        self.ov_source.selected.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.switch_source(x)), "ov_source", 0))

        # 显示
        self.disp_picture_mode.currentChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_picture_mode(x)), "disp_mode", 0))
        self.disp_win_hdr.toggled.connect(self._on_windows_hdr_toggled)
        self.disp_auto_hdr.toggled.connect(self._on_auto_hdr_toggled)
        self.disp_light_sensor.toggled.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_picture_jni_field("light_sensor", 1 if x else 0)),
                "disp_sensor", 0))
        self.disp_backlight.valueChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_backlight(x)), "disp_backlight"))
        self.disp_black_level.valueChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_picture_setting_field("brightness", x, ["picture_brightness"])),
                "disp_black"))
        self.disp_contrast.valueChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_picture_setting_field("contrast", x, ["picture_contrast"])),
                "disp_contrast"))
        self.disp_saturation.valueChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_picture_setting_field("saturation", x, ["picture_saturation"])),
                "disp_saturation"))
        self.disp_hue.valueChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_picture_setting_field("hue", x, ["picture_hue"])),
                "disp_hue"))
        self.disp_sharpness.valueChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_picture_setting_field("sharpness", x, ["picture_sharpness"])),
                "disp_sharpness"))
        self.disp_local_dimming.currentChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_picture_jni_field(
                    "local_dimming", x, ["picture_local_dimming", "tv_picture_video_local_dimming"])),
                "disp_dimming", 0))
        self.disp_hdr_tone.currentChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_hdr_tone_mapping(x)), "disp_hdr_tone", 0))
        for w, field, keys in (
            (self.disp_dynamic, "dynamic_definition", ["picture_dynamic_definition"]),
            (self.disp_response, "response_time", ["picture_response_time"]),
            (self.disp_color_space, "color_space",
             ["tv_picture_advanced_video_color_space", "tv_picture_video_color_space"]),
            (self.disp_low_blue, "low_blue_light", ["picture_blue_light"]),
            (self.disp_black_stretch, "black_stretch", ["picture_black_stretch"]),
            (self.disp_hdmi_range, "hdmi_rgb_range", ["tv_picture_video_hdmi_rgb_range"]),
        ):
            dk = "disp_" + field
            w.currentChanged.connect(lambda v, f=field, k=keys, d=dk: self._command(
                lambda: self.manager.broadcast(
                    lambda c, x=v, f=f, k=k: c.set_picture_field(f, x, k)), d, 0))
        self.disp_gamma.currentChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_picture_jni_field("gamma", x, ["picture_gamma_mode"])),
                "disp_gamma", 0))
        self.disp_gamma_offset.currentChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_gamma_offset(x)), "disp_gamma_offset", 0))
        self.disp_color_temp.currentChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_color_temp(x)), "disp_color_temp", 0))
        for w in (self.disp_red, self.disp_green, self.disp_blue):
            w.valueChanged.connect(self._on_gain_changed)
        self.disp_usbc_type.currentChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_usbc(usb_c_type=x)), "disp_usbc_type", 0))
        self.disp_usbc_power.currentChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_usbc(usb_power_supply=x)), "disp_usbc_power", 0))
        for w in (self.auto_hdr_link, self.auto_hdr_level, self.auto_sdr_level):
            sig = w.toggled if isinstance(w, ControlToggle) else w.currentChanged
            sig.connect(self._save_automation_settings)

        # 声音
        self.aud_volume.valueChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_volume(x)), "aud_volume"))
        self.aud_mute.toggled.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_muted(x)), "aud_mute", 0))
        self.aud_output.currentChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_audio_output(x)), "aud_output", 0))
        self.aud_mode.currentChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_sound_mode(x)), "aud_mode", 0))
        for w, key in ((self.aud_surround, "dapSurround"),
                       (self.aud_dialogue, "dapDialogueEnhance"),
                       (self.aud_bass, "dapBassEnhance")):
            dk = "aud_" + key
            w.valueChanged.connect(lambda v, k=key, d=dk: self._command(
                lambda: self.manager.broadcast(
                    lambda c, x=v, k=k: c.set_dap_param(k, x)), d))
        for eq in self.aud_eq:
            eq.valueChanged.connect(self._on_eq_changed)
        self.btn_reset_eq.clicked.connect(self._reset_eq)

        # 游戏
        for widget, field in (
            (self.game_crosshair, "crosshair"),
            (self.game_preset, "game_preset"),
            (self.game_dyn_crosshair, "dynamic_crosshair"),
            (self.game_scope, "scope"),
            (self.game_scope_night, "scope_night"),
            (self.game_fps, "fps_counter"),
            (self.game_stopwatch, "stopwatch"),
            (self.game_timer, "timer"),
        ):
            sig = widget.selected if hasattr(widget, "selected") else widget.currentChanged
            sig.connect(lambda v, f=field: self._command(
                lambda: self.manager.broadcast(
                    lambda c, x=v, f=f: c.set_game_preset(x) if f == "game_preset"
                    else c.set_game_feature(f, x)), "game_" + f, 0))
        self.game_320.toggled.connect(lambda _: self._apply_vrr())
        self.game_freesync.toggled.connect(lambda _: self._apply_vrr())
        self.game_sync_vrr.toggled.connect(self._save_vrr_sync)

        # 氛围灯
        self.light_mode.currentChanged.connect(self._on_light_changed)
        self.light_illumination.valueChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_light(illumination=x - 1)), "light_bright"))
        self.light_color_temp.currentChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_light(color_temp=x)), "light_temp", 0))
        self.light_color.currentChanged.connect(
            lambda v: self._command(lambda: self.manager.broadcast(
                lambda c, x=v: c.set_light(color_value=x)), "light_color", 0))

        # 自动化
        self.btn_save_profile.clicked.connect(self._save_current_profile)
        # clicked 会带 checked(bool)，必须包一层，否则会被当成 rule 传入
        self.btn_add_task.clicked.connect(lambda _=False: self._add_scheduled_task())

        # 设置
        self.btn_scan.clicked.connect(self.scan_devices)
        self.btn_pair.clicked.connect(self.pair_device)
        self.btn_reconnect.clicked.connect(lambda: self.connect_device(silent=False))
        self.btn_unpair.clicked.connect(self.unpair_device)
        self.btn_uninstall_agent.clicked.connect(lambda: self._uninstall_agent())
        self.set_theme.currentChanged.connect(self._on_theme_changed)
        self.set_close_behavior.currentChanged.connect(self._on_close_behavior)
        self.set_autostart.toggled.connect(self._set_autostart)
        self.set_restore.toggled.connect(self._set_restore_setting)
        self.set_screen_off_wake.toggled.connect(self._set_screen_off_auto_wake)
        self.set_screen_off_auto.valueChanged.connect(self._set_screen_off_auto_minutes)
        self.btn_export_log.clicked.connect(self._export_log)
        self.btn_export_config.clicked.connect(self._export_config)
        self.btn_import_config.clicked.connect(self._import_config)
        self.set_display_mode.currentChanged.connect(self._on_display_mode_changed)
        self.btn_reset_factory.clicked.connect(self._on_reset_factory)
        self._update_light_controls()  # 初始模式即应用置灰状态

    def _on_display_mode_changed(self, value: str) -> None:
        from core import display_mode as DM
        DM.set_display_mode_preference(value)
        self._refresh_display_mode_hint()
        self._update_status_pill()
        if hasattr(self, "quick_panel"):
            self.quick_panel.refresh_mode()

    def _refresh_display_mode_hint(self) -> None:
        from core import display_mode as DM
        pref = DM.get_display_mode_preference()
        actual = DM.detect_display_mode()
        label = "笔记本（有内置屏）" if actual == "laptop" else "台式机（仅外接显示器）"
        prefix = "自动识别结果" if pref == "auto" else "手动指定"
        self.set_display_mode_hint.setText(f"{prefix}：{label} · 悬浮球快捷控制将按此模式显示")
        self._update_status_pill()

    def _on_reset_factory(self) -> None:
        if self._remote_mode:
            self.log("warn", "远程桌面会话中已冻结全部配置写入，暂不能恢复出厂设置；请退出远程后在本地操作")
            return
        reply = QMessageBox.question(
            self, "恢复出厂设置",
            "将调用显示器自身的「按当前画面模式恢复出厂默认」功能，\n"
            "当前画面模式的自定义参数会被重置。确定继续吗？",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        targets = self.manager.targets()
        if not targets:
            QMessageBox.warning(self, "提示", "请先连接显示器")
            return
        def work():
            for ctrl in targets:
                try:
                    ctrl.reset_factory()
                except Exception as exc:
                    self.log("error", f"恢复出厂设置失败：{exc}")
        threading.Thread(target=work, daemon=True).start()
        self.log("info", "已向显示器下发恢复出厂默认指令")

    def _apply_recommended(self, config: dict, ensure_profile=None) -> None:
        targets = self.manager.targets()
        if not targets:
            QMessageBox.warning(self, "提示", "请先连接显示器")
            return
        def work():
            if ensure_profile is not None:
                ok, reason = self.automation.ensure_profile_domain(ensure_profile, targets)
                if not ok:
                    self.log(
                        "error",
                        f"套用推荐配置「{config['name']}」失败：{reason}")
                    return
            for ctrl in targets:
                try:
                    ctrl.apply_recommended(config)
                except Exception as exc:
                    self.log("error", f"套用推荐配置「{config['name']}」失败：{exc}")
        threading.Thread(target=work, daemon=True).start()
        self.log("info", f"正在套用推荐配置：{config['name']}")

    def _set_restore_setting(self, enable: bool) -> None:
        s = load_settings()
        s["restore_on_connect"] = enable
        save_settings(s)

    def _on_theme_changed(self, value: str) -> None:
        s = load_settings()
        s["theme"] = value
        save_settings(s)
        self.apply_theme()

    def _on_close_behavior(self, value: str) -> None:
        s = load_settings()
        s["minimize_to_tray"] = value == "tray"
        save_settings(s)

    def _on_light_changed(self, _=None) -> None:
        mode = self.light_mode.value()
        if mode is not None:
            self._command(lambda: self.manager.broadcast(
                lambda c, m=mode: c.set_light(mode=m)), "light_mode", 0)
        self._update_light_controls()

    def _update_light_controls(self) -> None:
        mode = self.light_mode.value()
        self.light_illumination.setEnabled(mode in (0, 2))
        self.light_color_temp.setEnabled(mode == 0)
        self.light_color.setEnabled(mode == 2)
        self.light_pill_mode.setText(C.label(C.LIGHT_MODE_OPTIONS, mode))
        self.light_pill_bright.setText(f"亮度 {self.light_illumination.slider.value()}/15"
                                       if mode in (0, 2) else "亮度 —")
        if mode == 0:
            self.light_pill_color.setText(C.label(C.LIGHT_COLOR_TEMP_OPTIONS, self.light_color_temp.value()))
        elif mode == 2:
            self.light_pill_color.setText(C.label(C.LIGHT_COLOR_OPTIONS, self.light_color.value()))
        else:
            self.light_pill_color.setText("—")
        self._update_light_preview()

    def _update_light_preview(self) -> None:
        c = self.palette()
        mode = self.light_mode.value()
        if mode == 4:
            grad = ("#2A303C", "#171B24")
        elif mode == 1:
            grad = (c["accent"], "#7AD9FF")
        elif mode == 3:
            grad = ("#F472B6", "#FBBF24")
        elif mode == 2:
            colors = {0: ("#73C7FF", "#B7E6FF"), 1: ("#FFC257", "#FFE2A8"),
                      2: ("#66DBD1", "#A8F2EC"), 3: ("#70CC75", "#B4EDB7"),
                      4: ("#FF7A5C", "#FFB39E")}
            grad = colors.get(self.light_color.value(), (c["accent"], c["selection"]))
        else:
            temps = {0: ("#FFA859", "#FFD3A8"), 1: ("#FFF4E6", "#FFF9F0"),
                     2: ("#B8DBFF", "#E1F0FF")}
            grad = temps.get(self.light_color_temp.value(), ("#FFD2A8", "#FFE8D2"))
        qss = (f"QFrame#Preview {{ background: qlineargradient(x1:0,y1:0,x2:1,y2:1,"
               f"stop:0 {grad[0]}, stop:1 {grad[1]}); }}")
        if getattr(self, "_light_preview_qss", None) != qss:
            self._light_preview_qss = qss
            self.light_preview.setStyleSheet(qss)

    def _reset_eq(self) -> None:
        for w in self.aud_eq:
            w.set_value(0)
        self._command(lambda: self.manager.broadcast(
            lambda c: c.set_eq_levels([0] * len(self.aud_eq))), "eq", 0)

    def _on_gain_changed(self, _=None) -> None:
        r, g, b = (self.disp_red.slider.value(), self.disp_green.slider.value(),
                   self.disp_blue.slider.value())
        self._command(lambda: self.manager.broadcast(
            lambda c: c.set_color_gains(r, g, b)), "gains", 120)

    def _on_eq_changed(self, _=None) -> None:
        levels = [w.slider.value() for w in self.aud_eq]
        self._command(lambda: self.manager.broadcast(
            lambda c: c.set_eq_levels(levels)), "eq")

    def _apply_vrr(self) -> None:
        m320 = self.game_320.check.isChecked()
        fs = self.game_freesync.check.isChecked()
        linked = load_settings().get("sync_vrr_switches", False)
        if linked:
            m320 = fs = m320 or fs
            self.game_320.set_value(m320)
            self.game_freesync.set_value(fs)
        self._command(lambda: self.manager.broadcast(
            lambda c: c.set_vrr(m320, fs)), "vrr", 0)

    def _save_vrr_sync(self, enable: bool) -> None:
        s = load_settings()
        s["sync_vrr_switches"] = enable
        save_settings(s)

    def _save_automation_settings(self) -> None:
        s = load_settings()
        s["hdr_dimming_link"] = self.auto_hdr_link.check.isChecked()
        s["hdr_dimming_level"] = self.auto_hdr_level.value()
        s["sdr_dimming_level"] = self.auto_sdr_level.value()
        save_settings(s)

    def _set_autostart(self, enable: bool) -> None:
        import winreg
        key_path = r"Software\Microsoft\Windows\CurrentVersion\Run"
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key_path, 0,
                                winreg.KEY_SET_VALUE) as key:
                if enable:
                    import sys, os
                    exe = sys.executable
                    if getattr(sys, "frozen", False):
                        cmd = f'"{exe}"'
                    else:
                        script = os.path.abspath(os.path.join(
                            os.path.dirname(__file__), "..", "main.py"))
                        cmd = f'"{exe}" "{script}"'
                    winreg.SetValueEx(key, "GProCopilotWin", 0, winreg.REG_SZ, cmd)
                else:
                    winreg.DeleteValue(key, "GProCopilotWin")
            s = load_settings()
            s["autostart"] = enable
            save_settings(s)
        except Exception as exc:
            self.log("error", f"设置开机自启失败：{exc}")

    def _export_log(self) -> None:
        """导出单文件脱敏诊断日志报告（环境快照 + 最近告警 + 运行日志）。"""
        from PyQt6.QtWidgets import QFileDialog
        from core import diagnostics as DIAG
        path, _ = QFileDialog.getSaveFileName(
            self, "导出诊断日志报告",
            f"GProCopilot-日志报告-{time.strftime('%Y%m%d-%H%M%S')}.txt",
            "文本文件 (*.txt)")
        if not path:
            return
        try:
            snapshot = DIAG.collect_snapshot(
                self.manager, upgrade_states=self._agent_upgrade_states,
                logger=LOGGER)
            runtime = LOGGER.read_merged_log()
            DIAG.LogExportBuilder.write_report(snapshot, runtime, path)
        except Exception as exc:
            self.log("error", f"导出诊断日志报告失败：{exc}")
            self.set_status.setText(f"导出诊断日志报告失败：{exc}")
            QMessageBox.warning(self, "导出失败", f"导出诊断日志报告失败：\n{exc}")
            return
        self.log("info", f"诊断日志报告已导出：{path}")
        self.set_status.setText(f"诊断日志报告已导出：{path}")

    def log(self, level: str, msg: str) -> None:
        line = LOGGER.log(level, msg)
        self.bridge.log_arrived.emit(level, line)

    def _show_warning_popup(self, title: str, text: str,
                            dedupe_key: str = "") -> None:
        """非阻塞警告弹窗：信号域不匹配等需要用户知晓但不打断控制流程的提示。"""
        now = time.monotonic()
        seen = getattr(self, "_warning_popup_seen", None)
        if seen is None:
            seen = {}
            self._warning_popup_seen = seen
        if dedupe_key:
            if now - seen.get(dedupe_key, 0.0) < 3.0:
                return
            seen[dedupe_key] = now
        box = QMessageBox(QMessageBox.Icon.Warning, title, text,
                          QMessageBox.StandardButton.Ok, self)
        box.setWindowModality(Qt.WindowModality.NonModal)
        box.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose, True)
        box.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, True)
        box.show()

    def _append_log(self, level: str, line: str) -> None:
        if hasattr(self, "log_view"):
            self.log_view.append(line)
        message = line.split("] ", 1)[-1] if "] " in line else line
        if level == "error" and "当前信号为" in message and "无法切换到" in message:
            self._show_warning_popup("信号模式不匹配", message,
                                     dedupe_key="signal:" + message[:96])
        if level == "error" and (
                "Windows HDR 切换失败" in message
                or "Windows HDR 回读校验失败" in message
                or "无法自动切换 Windows HDR" in message
                or "信号域回读仍不是" in message):
            self._show_warning_popup(
                "Windows HDR", message,
                dedupe_key="winhdr:" + message[:96])
        if "Windows HDR" in message or "信号域联动完成" in message:
            QTimer.singleShot(0, self._refresh_windows_hdr_async)
        if ("定时任务进入窗口" in message or "定时任务离开窗口" in message
                or "已应用画质方案" in message or "联动切换" in message):
            QTimer.singleShot(0, self._refresh_profile_list)

    @pyqtSlot(str, object)
    def on_snapshot(self, key: str, snap: Snapshot) -> None:
        primary = self.manager.primary_session()
        if primary and key.lower() != primary.key.lower():
            return
        self._refresh_agent_info()
        # 首次连接 / 重连后（含程序重启后的首次快照）从硬件回读面板状态，
        # 并刷新仅关画面区域的连接状态（静默连接不会发状态消息）
        self._sync_screen_off_from_hardware()
        self._update_screen_off_ui()
        self._syncing = True
        try:
            hdr = snap.is_hdr
            # 信号域变化时刷新自动化页的信号兼容标记与时间线
            if getattr(self, "_last_ui_hdr", "unset") != hdr:
                self._last_ui_hdr = hdr
                if hasattr(self, "auto_timeline_widget"):
                    QTimer.singleShot(0, self._refresh_profile_list)
            # 模式域切换（QStackedWidget 严格单页）
            domain = hdr
            if self._ov_mode_domain != domain:
                self._ov_mode_domain = domain
                self.ov_mode_stack.setCurrentIndex(1 if hdr else 0)
            self.ov_sdr_modes.set_value(snap.picture_mode if not hdr else None)
            self.ov_hdr_modes.set_value(snap.picture_mode if hdr else None)
            mode_text = C.SCENE_LABELS.get(snap.picture_mode, "—")
            self.ov_mode_hint.setText(f"当前：{mode_text}  ·  {C.label(C.INPUT_SOURCES, snap.input_source)}")
            self.disp_picture_mode.set_value(snap.picture_mode)
            self.disp_hdr_status.set_status(
                "HDR 信号" if hdr else "SDR 信号", "ok" if hdr else "neutral")
            self.ov_hdr_status.set_status(
                "HDR 已开启" if hdr else "HDR 未开启", "ok" if hdr else "neutral")

            # 概览
            self.ov_backlight.set_value(snap.backlight)
            self.ov_volume.set_value(snap.effective_volume)
            self.ov_mute.set_value(snap.muted)
            self.ov_contrast.set_value(snap.contrast)
            self.ov_sharpness.set_value(snap.sharpness)
            self.ov_color_temp.set_value(snap.color_temp)
            self.ov_gamut.set_value(snap.color_space)
            self.ov_local_dimming.set_value(snap.local_dimming)
            self.ov_dynamic.set_value(snap.dynamic_definition)
            self.ov_response.set_value(snap.response_time)
            self.ov_source.set_value(snap.input_source)
            self.ov_source_label.setText(
                f"当前：{snap.source_name}" + (" · 桌面" if snap.is_desktop_source else ""))

            # 显示
            self.disp_light_sensor.set_value(snap.light_sensor)
            self.disp_backlight.set_value(snap.backlight)
            self.disp_black_level.set_value(snap.brightness)
            self.disp_contrast.set_value(snap.contrast)
            self.disp_saturation.set_value(snap.saturation)
            self.disp_hue.set_value(snap.hue)
            self.disp_sharpness.set_value(snap.sharpness)
            self.disp_local_dimming.set_value(snap.local_dimming)
            self.disp_hdr_tone.set_value(snap.hdr_tone_mapping)
            self.disp_low_blue.set_value(snap.low_blue_light)
            self.disp_dynamic.set_value(snap.dynamic_definition)
            self.disp_response.set_value(snap.response_time)
            self.disp_color_space.set_value(snap.color_space)
            self.disp_gamma.set_value(snap.gamma)
            self.disp_gamma_offset.set_value(snap.gamma_offset)
            self.disp_black_stretch.set_value(snap.black_stretch)
            self.disp_hdmi_range.set_value(snap.hdmi_rgb_range)
            self.disp_color_temp.set_value(snap.color_temp)
            self.disp_gain_box.setVisible(snap.color_temp == 3)
            for w, v in ((self.disp_red, snap.red_gain), (self.disp_green, snap.green_gain),
                         (self.disp_blue, snap.blue_gain)):
                w.set_value(v)
            self.disp_usbc_type.set_value(snap.usb_c_type)
            self.disp_usbc_power.set_value(snap.usb_power_supply)

            # 声音
            self.aud_volume.set_value(snap.effective_volume)
            self.aud_mute.set_value(snap.muted)
            self.aud_output.set_value(snap.audio_output_device)
            self.aud_mode.set_value(snap.sound_mode)
            for w, v in ((self.aud_surround, snap.dap_surround),
                         (self.aud_dialogue, snap.dap_dialogue_enhance),
                         (self.aud_bass, snap.dap_bass_enhance)):
                w.set_value(v)
            for w, v in zip(self.aud_eq, snap.eq_levels):
                w.set_value(v)

            # 游戏
            self.game_preset.set_value(snap.game_preset)
            for w, v in ((self.game_crosshair, snap.crosshair),
                         (self.game_dyn_crosshair, snap.dynamic_crosshair),
                         (self.game_scope, snap.scope),
                         (self.game_scope_night, snap.scope_night),
                         (self.game_fps, snap.fps_counter),
                         (self.game_stopwatch, snap.stopwatch),
                         (self.game_timer, snap.timer)):
                w.set_value(v)
            self.game_320.set_value(snap.mode_320hz)
            self.game_freesync.set_value(snap.freesync)

            # 氛围灯
            self.light_mode.set_value(snap.light_mode)
            self.light_illumination.set_value(
                snap.light_illumination + 1 if snap.light_illumination is not None else None)
            self.light_color_temp.set_value(snap.light_color_temp)
            self.light_color.set_value(snap.light_color_value)
            self._update_light_controls()
            self._update_profile_match()
            self._refresh_override_bar()
        except Exception as exc:
            self.log("error", f"状态同步异常：{exc}")
        finally:
            self._syncing = False

    # ── 连接与配对 ────────────────────────────────────────────────────
    def _start_worker(self, fn: Callable, on_ok: Callable) -> None:
        if self._worker and self._worker.isRunning():
            return
        self._worker = Worker(fn, self)
        self._worker.progress.connect(lambda m: (self.log("info", m), self.set_status.setText(m)))
        self._worker.finished_ok.connect(on_ok)
        self._worker.failed.connect(
            lambda e: (self.log("error", e), self.set_status.setText(e),
                       QMessageBox.warning(self, "操作失败", e)))
        self._worker.start()

    def connect_device(self, silent: bool = False) -> None:
        if not self.manager.sessions:
            if not silent:
                self.set_status.setText("尚未配对，请先点击「首次配对」")
            return
        def work(_emit):
            return self.manager.connect_all(silent=silent)
        def ok(results):
            primary = self.manager.primary_session()
            self.cred = primary.cred if primary else None
            self.client = primary.client if primary else None
            self.controller = primary.controller if primary else None
            if primary:
                self.info_port.setText(str(primary.cred.port))
            self._update_status_pill()
            if self._tray:
                self._tray.set_connected(bool(self.manager.connected_sessions()))
            self._refresh_device_rows()
            if self.automation and self.manager.connected_sessions():
                QTimer.singleShot(400, self.automation.notify_connected)
        self._start_worker(work, ok)

    def refresh_now(self) -> None:
        self.manager.refresh_all("overview")
        for ctrl in self.manager.targets():
            threading.Thread(target=ctrl.refresh, args=("audio",), daemon=True).start()

    def scan_devices(self) -> None:
        self._start_worker(lambda emit: PROV.scan_monitor_devices(emit), self._on_scan_done)

    @staticmethod
    def _scan_device_label(d: dict) -> str:
        name = " ".join(p for p in (d.get("brand"), d.get("model")) if p)
        if not name:
            return "已安装 Agent 的显示器" if d.get("via") == "agent" else "未知设备"
        if d.get("release"):
            return f"{name} · Android {d['release']} (API {d.get('sdk')})"
        return name

    def _on_scan_done(self, devices: list[dict]) -> None:
        devices = [d for d in (devices or []) if isinstance(d, dict)]
        if not devices:
            self.set_status.setText("未扫描到设备，请确认显示器已连 Wi-Fi 并开启无线 ADB")
            QMessageBox.information(self, "搜索结果", "局域网内未发现开放 5555 / 39876 端口的设备。")
            return
        compatible = [d for d in devices if d.get("compatible")]
        lines = []
        for d in devices:
            label = self._scan_device_label(d)
            if d.get("compatible"):
                hint = "已安装 Agent，可直接连接" if d.get("via") == "agent" and not d.get("model") \
                    else "可配对"
                lines.append(f"{d['host']}  {label} — {hint}")
            else:
                lines.append(f"{d['host']}  {label} — 已忽略：{d.get('reason') or '不兼容'}")
        if not compatible:
            self.set_status.setText("只发现不兼容的设备（如旧 Android 电视），请确认显示器已开启无线 ADB")
            self.log("info", "扫描到不兼容设备：" + "；".join(lines))
            QMessageBox.information(
                self, "搜索结果",
                "没有发现可配对的 Redmi 显示器：\n\n" + "\n".join(lines)
                + "\n\n这些设备系统版本过旧，无法安装 Agent；请确认显示器已连 Wi-Fi 并开启"
                  "「开发者模式 → ADB 调试 → 允许」。")
            return
        best = compatible[0]
        self.set_host.setText(best["host"])
        self.set_status.setText(f"已选择 {best['host']}（{self._scan_device_label(best)}）")
        self.log("info", "扫描到设备：" + "；".join(lines))
        QMessageBox.information(
            self, "搜索结果",
            f"已自动选择：{self._scan_device_label(best)}（{best['host']}）\n"
            f"如有多台设备可手动改「显示器地址」\n\n" + "\n".join(lines))

    def pair_device(self) -> None:
        host = self.set_host.text().strip()
        if not host:
            QMessageBox.warning(self, "提示", "请先填写显示器 IP，或点击「搜索显示器」")
            return
        def work(emit):
            try:
                adb = PROV.locate_adb()
            except PROV.ProvisionError:
                adb = PROV.download_adb(emit)
            return PROV.pair_device(host, emit, adb_path=adb)
        def ok(cred):
            count = len(self.manager.sessions)
            alias = f"显示器 {count + 1}" if count else "主显示器"
            cred.alias = alias
            sess = self.manager.add_device(cred)
            self.set_status.setText(f"配对成功：{alias} ({cred.host})")
            self.log("info", f"配对成功：{alias} ({cred.host})")
            self._refresh_device_rows()
            self._start_worker(
                lambda _e: self.manager.connect_one(sess.key),
                lambda _r: (self._update_status_pill(), self._refresh_device_rows()))
        self._start_worker(work, ok)

    def unpair_device(self) -> None:
        self.manager.close_all()
        PROV.unpair_device()
        from core.credentials import clear_credentials
        clear_credentials()
        self.manager.load()
        self.cred = None
        self.client = None
        self.controller = None
        self._update_status_pill()
        self._refresh_device_rows()
        self.set_status.setText("已清除本机全部配对凭据")
        if self._tray:
            self._tray.set_connected(False)

    def _on_sync_toggled(self, enable: bool) -> None:
        self.manager.set_sync(enable)
        self._update_status_pill()

    def _sync_all_now(self) -> None:
        primary = self.manager.primary_session()
        if not primary or not primary.controller:
            QMessageBox.warning(self, "提示", "请先连接至少一台显示器")
            return
        snap = primary.controller.snapshot
        profile = AUTO.Profile(name="同步当前画面", values=AUTO.capture(snap))
        AUTO.AutomationEngine._apply_one(profile, primary.controller)
        others = [s for s in self.manager.connected_sessions() if s.key != primary.key]
        for s in others:
            try:
                AUTO.AutomationEngine._apply_one(profile, s.controller)
            except Exception as exc:
                self.log("error", f"同步到 {s.label} 失败：{exc}")
        self.log("info", f"已将主显示器当前设置同步到 {len(others)} 台显示器")

    # ── 预设与定时任务 ────────────────────────────────────────────────
    def _refresh_summary(self) -> None:
        profiles = AUTO.load_profiles()
        rules = AUTO.load_rules()
        enabled = [r for r in rules if r.enabled]
        legacy = [p for p in profiles if p.schedule and p.enabled]
        total = len(enabled) + len(legacy)
        conflicts = AUTO.conflict_ids(rules)
        now = time.localtime()
        now_min = now.tm_hour * 60 + now.tm_min
        active = AUTO.active_rule(rules, now_min)
        self.ov_preset_label.setText(self._active_preset_name)
        self.pic_preset_name.setText(self._active_preset_name)
        self.ov_task_label.setText(f"{total} 个定时任务")
        status = (f"已启用 {len(enabled)} 条时间段规则 · 按开始时间排序"
                  if enabled else "暂无启用的时间段规则")
        if conflicts:
            status += f" · 存在 {len(conflicts)} 条时间冲突规则（重叠时段按较早任务生效）"
        self.auto_task_status.setText(status)
        if hasattr(self, "task_empty"):
            self.task_empty.setVisible(total == 0)
        if hasattr(self, "profile_empty"):
            self.profile_empty.setVisible(not profiles)
        if hasattr(self, "auto_scope_label"):
            from core import display_mode as DM
            primary = self._primary_device_session()
            target = (primary.label if primary is not None else "Redmi G Pro 27U 2026")
            self.auto_scope_label.setText(
                f"当前：{DM.resolved_display_mode() == 'laptop' and '笔记本' or '台式机'}模式 · "
                f"预设与定时任务将应用到「{target}」")
        if hasattr(self, "auto_timeline"):
            self.auto_timeline.setVisible(bool(rules))
        if hasattr(self, "auto_timeline_widget"):
            self.auto_timeline_widget.set_rules(
                enabled, active.id if active else None, conflicts, now_min)
        if hasattr(self, "auto_timeline_now"):
            if active:
                self.auto_timeline_now.setText(
                    f"{now.tm_hour:02d}:{now.tm_min:02d} · 生效中：{active.profile_name}")
            else:
                self.auto_timeline_now.setText(
                    f"{now.tm_hour:02d}:{now.tm_min:02d} · 无生效任务")
        if hasattr(self, "auto_timeline_empty"):
            self.auto_timeline_empty.setVisible(not enabled)
        self._refresh_override_bar()

    def _save_current_profile(self) -> None:
        primary = self.manager.primary_session()
        if not primary or not primary.controller:
            QMessageBox.warning(self, "提示", "请先连接显示器")
            return
        name = self.profile_name.text().strip()
        if not name:
            QMessageBox.warning(self, "提示", "请输入预设名称")
            return
        values = AUTO.capture(primary.controller.snapshot)
        if not values:
            QMessageBox.warning(self, "提示", "尚未读到显示器状态，请稍后重试")
            return
        include_audio = self.profile_include_audio.isChecked()
        include_light = self.profile_include_light.isChecked()
        if not include_audio:
            values = {k: v for k, v in values.items() if k not in AUDIO_FIELDS}
        if not include_light:
            values = {k: v for k, v in values.items() if k not in LIGHT_FIELDS}
        reason = AUTO.profile_domain_mismatch(
            AUTO.Profile(name=name, values=values),
            primary.controller.snapshot.signal_is_hdr)
        if reason and not self._auto_hdr_switch_available():
            self.log("error", f"无法保存场景预设：{reason}")
            self._show_warning_popup(
                "信号模式不匹配",
                reason + "，且自动切换 Windows HDR 已关闭或不可用；"
                "请在 Windows 显示设置中切换 HDR/SDR 后重试。",
                dedupe_key="save-profile-mismatch")
            return
        profiles = [p for p in AUTO.load_profiles() if p.name != name]
        existed = len(profiles) != len(AUTO.load_profiles())
        profiles.append(AUTO.Profile(
            name=name, values=values,
            apply_audio=include_audio,
            apply_light=include_light,
        ))
        AUTO.save_profiles(profiles)
        self._selected_profile_name = name
        self.profile_name.clear()
        self._refresh_profile_list()
        self.log("info", f"{'更新' if existed else '保存'}场景预设：{name}")

    def _edit_profile(self, profile) -> None:
        dlg = ProfileDialog(profile, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        updated = dlg.result_profile()
        reason = AUTO.profile_domain_mismatch(updated, self._signal_is_hdr_optional())
        if reason and not self._auto_hdr_switch_available():
            self.log("error", f"无法保存场景预设：{reason}")
            self._show_warning_popup(
                "信号模式不匹配",
                reason + "，且自动切换 Windows HDR 已关闭或不可用；"
                "请在 Windows 显示设置中切换 HDR/SDR 后重试。",
                dedupe_key="edit-profile-mismatch")
            return
        profiles = [p for p in AUTO.load_profiles() if p.name != profile.name]
        if any(p.name == updated.name for p in profiles):
            QMessageBox.warning(self, "提示", f"已存在名为「{updated.name}」的场景预设")
            return
        profiles.append(updated)
        AUTO.save_profiles(profiles)
        self._selected_profile_name = updated.name
        self._refresh_profile_list()
        self.log("info", f"已修改场景预设：{updated.name}")

    def _add_scheduled_task(self, rule=None) -> None:
        if not isinstance(rule, AUTO.ScheduleRule):
            rule = None  # 防止被信号参数(bool)等误当作待编辑规则
        profiles = AUTO.load_profiles()
        if not profiles:
            QMessageBox.information(self, "提示", "请先保存至少一个画质预设")
            return
        hdr = self._signal_is_hdr_optional()
        auto_domain = self._auto_hdr_switch_available()
        compatible = (list(profiles) if auto_domain else
                      [p for p in profiles
                       if AUTO.profile_domain_mismatch(p, hdr) is None])
        if not compatible:
            reason = (AUTO.profile_domain_mismatch(profiles[0], hdr)
                      or "当前没有与信号域一致的画质预设")
            self.log("error", f"无法添加定时任务：{reason}")
            self._show_warning_popup(
                "信号模式不匹配",
                reason + "，无法添加对应定时任务。\n"
                "请先切换 HDR/SDR，或在「显示」页生成与当前信号域一致的预设。",
                dedupe_key="add-task-mismatch")
            return
        existing = AUTO.load_rules()
        dlg = TaskDialog(compatible, rule, self,
                         existing_rules=existing, signal_is_hdr=hdr,
                         auto_domain_switch=auto_domain)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        new_rule = dlg.result_rule()
        target = next((p for p in compatible if p.name == new_rule.profile_name), None)
        if target is None:
            QMessageBox.warning(self, "提示", "所选预设不存在，请重新选择。")
            return
        conflict = AUTO.find_conflict(
            new_rule, existing, exclude_id=rule.id if rule else None)
        if conflict:
            QMessageBox.warning(
                self, "时间冲突",
                f"时间段 {new_rule.start}–{new_rule.end} 与已有任务 "
                f"{conflict.start}–{conflict.end}（{conflict.profile_name or '未选择预设'}）重叠，无法保存。")
            return
        rules = [r for r in existing if r.id != new_rule.id]
        rules.append(new_rule)
        AUTO.save_rules(rules)
        self.automation.reconcile_rules()
        self._refresh_profile_list()
        self.log("info", f"已{'编辑' if rule else '新增'}定时任务："
                          f"{new_rule.start}–{new_rule.end} →「{new_rule.profile_name}」")

    def _on_profile_applied(self, name: str) -> None:
        """后台自动化（定时任务 / 启动恢复 / 重连补套）套用预设后同步「当前预设」。"""
        name = (name or "").strip()
        if not name:
            return
        self._active_preset_name = name
        self._refresh_summary()

    def _apply_profile_now(self, profile) -> None:
        if self._remote_mode:
            self.log(
                "warn",
                "远程桌面会话中已冻结全部配置写入（含预设），暂不能手动应用预设；"
                "退出远程后会自动恢复原定时预设逻辑")
            return
        reason = AUTO.profile_domain_mismatch(profile, self._signal_is_hdr_optional())
        if reason and not self._auto_hdr_switch_available():
            self.log("error", f"无法应用预设「{profile.name}」：{reason}")
            self._show_warning_popup(
                "信号模式不匹配",
                reason + "，且自动切换 Windows HDR 已关闭或不可用。",
                dedupe_key="apply-profile:" + profile.name)
            return
        self._active_preset_name = profile.name
        s = load_settings()
        s["active_profile_name"] = profile.name
        save_settings(s)
        self._refresh_summary()
        def work():
            if self.automation:
                self.automation.apply_profile(profile)
        threading.Thread(target=work, daemon=True).start()

    def _clear_layout(self, lay) -> None:
        while lay.count():
            item = lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
                continue
            sub = item.layout()
            if sub is not None:
                while sub.count():
                    it = sub.takeAt(0)
                    sw = it.widget()
                    if sw is not None:
                        sw.setParent(None)
                        sw.deleteLater()
                    elif it.layout() is not None:
                        self._clear_layout(it.layout())

    def _rule_mode_hint(self, rule, profiles_by_name: dict) -> str:
        p = profiles_by_name.get(rule.profile_name)
        if p is None:
            return "自定义预设"
        mode = p.values.get("picture_mode")
        return (C.SCENE_LABELS.get(int(mode), "自定义") + "模式") if mode is not None else "自定义预设"

    def _refresh_profile_list(self) -> None:
        self._clear_layout(self.profile_list)
        self._clear_layout(self.task_list)
        self._clear_layout(self.auto_rule_grid)
        profiles = AUTO.load_profiles()
        self._refresh_summary()
        rules = AUTO.load_rules()
        by_name = {p.name: p for p in profiles}
        conflicts = AUTO.conflict_ids(rules)
        now = time.localtime()
        now_min = now.tm_hour * 60 + now.tm_min
        active = AUTO.active_rule(rules, now_min)
        hdr = self._signal_is_hdr_optional()
        auto_domain = self._auto_hdr_switch_available()

        # 时间线卡片：显示全部启用规则（不再截断为 2 条）
        enabled = [r for r in rules if r.enabled]
        cols = 3 if len(enabled) >= 3 else max(1, len(enabled))
        for idx, rule in enumerate(enabled):
            is_active = bool(active and rule.id == active.id)
            is_conflict = rule.id in conflicts
            card = QFrame()
            card.setObjectName("TimelineCardDark" if is_active else "TimelineCard")
            row = QHBoxLayout(card)
            row.setContentsMargins(14, 12, 14, 12)
            row.setSpacing(10)
            icon = QLabel("◈" if is_active else ("☀" if idx % 2 == 0 else "☾"))
            icon.setObjectName("TimelineCardDarkTitle" if is_active else "CardTitle")
            row.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
            col = QVBoxLayout()
            col.setSpacing(2)
            t = QLabel(rule.profile_name or "未选择预设")
            t.setObjectName("TimelineCardDarkTitle" if is_active else "CardTitle")
            col.addWidget(t)
            parts = [f"{rule.start} – {rule.end}", self._rule_mode_hint(rule, by_name)]
            if is_active:
                parts.append("生效中")
            if is_conflict:
                parts.append("时间冲突")
            sub = QLabel(" · ".join(parts))
            if is_conflict:
                sub.setObjectName("Warn")
            else:
                sub.setObjectName("TimelineCardDarkSub" if is_active else "Helper")
            col.addWidget(sub)
            row.addLayout(col, 1)
            self.auto_rule_grid.addWidget(card, idx // cols, idx % cols)
        for c in range(cols):
            self.auto_rule_grid.setColumnStretch(c, 1)

        # 场景预设列表（点击选中，右侧详情展示完整参数）
        names = [p.name for p in profiles]
        if self._selected_profile_name not in names:
            self._selected_profile_name = names[0] if names else None
        for profile in profiles:
            selected = profile.name == self._selected_profile_name
            inner = ClickableFrame()
            inner.setObjectName("SelectableRowActive" if selected else "SelectableRow")
            row = QHBoxLayout(inner)
            row.setContentsMargins(12, 9, 12, 9)
            row.setSpacing(8)
            col = QVBoxLayout()
            col.setSpacing(2)
            lbl = QLabel(profile.name)
            lbl.setObjectName("ControlLabel")
            col.addWidget(lbl)
            col.addWidget(Helper(AUTO.profile_summary(profile)))
            row.addLayout(col, 1)
            tag = StatusPill("已选中" if selected else "查看详情",
                             "ok" if selected else "neutral")
            tag.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            row.addWidget(tag)
            inner.clicked.connect(lambda n=profile.name: self._select_profile(n))
            self.profile_list.addWidget(inner)
        self._render_profile_detail(by_name.get(self._selected_profile_name or ""))

        # 时间段规则列表（按开始时间排序）
        for rule in rules:
            tinner = QFrame()
            tinner.setObjectName("InnerCard")
            trow = QHBoxLayout(tinner)
            trow.setContentsMargins(12, 9, 12, 9)
            trow.setSpacing(10)
            chk = ToggleSwitch()
            chk.setChecked(bool(rule.enabled))
            trow.addWidget(chk)
            col = QVBoxLayout()
            col.setSpacing(2)
            rng_row = QHBoxLayout()
            rng_row.setSpacing(6)
            rng = QLabel(f"{rule.start} – {rule.end}")
            rng.setObjectName("ControlLabel")
            rng_row.addWidget(rng)
            if active and rule.id == active.id:
                rng_row.addWidget(StatusPill("生效中", "ok"))
            if rule.id in conflicts:
                pill = StatusPill("时间冲突", "warn")
                pill.setToolTip("与其它启用任务时间段重叠；重叠时段按开始时间较早的任务生效")
                rng_row.addWidget(pill)
            prof = by_name.get(rule.profile_name)
            if rule.enabled and prof is not None:
                reason = AUTO.profile_domain_mismatch(prof, hdr)
                if reason:
                    if auto_domain:
                        want_hdr = AUTO.profile_target_hdr(prof)
                        pill2 = StatusPill(
                            "到点自动开启 HDR" if want_hdr else "到点自动关闭 HDR",
                            "info")
                        pill2.setToolTip(
                            "到点后自动切换 Windows HDR 并回读显示器信号域，再应用预设")
                    else:
                        pill2 = StatusPill("信号不匹配", "warn")
                        pill2.setToolTip(reason + "，该任务在当前信号下不会生效")
                    rng_row.addWidget(pill2)
            rng_row.addStretch(1)
            col.addLayout(rng_row)
            col.addWidget(Helper(rule.profile_name or "未选择预设"))
            trow.addLayout(col, 1)
            edit_btn = QPushButton("编辑")
            edit_btn.setObjectName("Chip")
            edit_btn.clicked.connect(lambda _=False, r=rule: self._add_scheduled_task(r))
            trow.addWidget(edit_btn)
            tdel = QPushButton("删除")
            tdel.setObjectName("DangerLink")
            tdel.setToolTip("删除此定时任务")
            def remove_rule(_=False, rid=rule.id):
                dlg = ConfirmDialog(
                    "删除定时任务",
                    f"确定删除「{rule.start}–{rule.end} → {rule.profile_name or '未选择预设'}」"
                    "这条定时任务吗？", "删除", danger=True, parent=self)
                if dlg.exec() != QDialog.DialogCode.Accepted:
                    return
                AUTO.save_rules([r for r in AUTO.load_rules() if r.id != rid])
                self.automation.reconcile_rules()
                self._refresh_profile_list()
                self.log("info", "已删除定时任务")
            tdel.clicked.connect(remove_rule)
            trow.addWidget(tdel)

            def rule_toggled(checked, rid=rule.id, box=chk):
                if getattr(self, "_task_refresh_guard", False):
                    return
                items = AUTO.load_rules()
                current = next((r for r in items if r.id == rid), None)
                if current is None:
                    return
                if checked:
                    candidate = AUTO.ScheduleRule(
                        id=current.id, profile_name=current.profile_name,
                        start=current.start, end=current.end, enabled=True)
                    conflict = AUTO.find_conflict(candidate, items, exclude_id=current.id)
                    if conflict:
                        self._task_refresh_guard = True
                        box.setChecked(False)
                        self._task_refresh_guard = False
                        self.log("warn",
                                 f"定时任务未启用：{current.start}–{current.end} 与 "
                                 f"{conflict.start}–{conflict.end} 时间冲突")
                        self._show_warning_popup(
                            "时间冲突",
                            f"无法启用该任务：{current.start}–{current.end} 与已有任务 "
                            f"{conflict.start}–{conflict.end}（{conflict.profile_name or '未选择预设'}）重叠。\n"
                            "请先编辑时间段消除冲突。",
                            dedupe_key="toggle-conflict:" + rid)
                        return
                for r in items:
                    if r.id == rid:
                        r.enabled = checked
                AUTO.save_rules(items)
                self.automation.reconcile_rules()
                self._refresh_profile_list()
            chk.toggled.connect(rule_toggled)
            self.task_list.addWidget(tinner)

        # 兼容旧版单点触发预设
        for profile in sorted(profiles, key=lambda p: p.schedule or "99:99"):
            if not profile.schedule:
                continue
            tinner = QFrame()
            tinner.setObjectName("InnerCard")
            trow = QHBoxLayout(tinner)
            trow.setContentsMargins(12, 9, 12, 9)
            trow.setSpacing(10)
            chk = ToggleSwitch()
            chk.setChecked(bool(profile.enabled))
            trow.addWidget(chk)
            te = QTimeEdit()
            te.setDisplayFormat("HH:mm")
            try:
                h, m = map(int, profile.schedule.split(":"))
                te.setTime(QTime(h, m))
            except ValueError:
                te.setTime(QTime(20, 0))
            trow.addWidget(te)
            trow.addWidget(QLabel("切换至"))
            tname = QLabel(profile.name)
            tname.setObjectName("ControlValue")
            trow.addWidget(tname)
            trow.addStretch(1)
            tdel = QPushButton("删除")
            tdel.setObjectName("Link")
            def remove_task(_=False, n=profile.name):
                items = AUTO.load_profiles()
                for it in items:
                    if it.name == n:
                        it.schedule = None
                        it.enabled = False
                AUTO.save_profiles(items)
                self._refresh_profile_list()
                self.log("info", f"已删除定时任务：{n}")
            tdel.clicked.connect(remove_task)
            trow.addWidget(tdel)
            def schedule_changed(_=None, p=profile, t=te, c=chk):
                items = AUTO.load_profiles()
                for it in items:
                    if it.name == p.name:
                        it.schedule = t.time().toString("HH:mm") if c.isChecked() else None
                        it.enabled = c.isChecked()
                AUTO.save_profiles(items)
                self._refresh_summary()
            te.timeChanged.connect(schedule_changed)
            chk.toggled.connect(schedule_changed)
            self.task_list.addWidget(tinner)
        self._refresh_summary()

    # ── 场景预设详情 / 选中 / 删除 ────────────────────────────────────
    _PICTURE_DETAIL_FIELDS = (
        ("picture_mode", "画面模式"), ("hdr_tone_mapping", "HDR 色调映射"),
        ("local_dimming", "精密控光"), ("color_temp", "色温"),
        ("backlight", "背光"), ("contrast", "对比度"), ("brightness", "黑色级别"),
        ("saturation", "饱和度"), ("hue", "色调"), ("sharpness", "锐度"),
        ("color_space", "色域"), ("response_time", "响应时间"),
        ("dynamic_definition", "动态清晰度"), ("low_blue_light", "低蓝光"),
        ("gamma", "伽马"), ("gamma_offset", "伽马偏移"),
        ("black_stretch", "黑色级别延伸"), ("hdmi_rgb_range", "HDMI RGB 范围"),
        ("mode_320hz", "320Hz 竞技模式"), ("freesync", "FreeSync"),
    )
    _AUDIO_DETAIL_FIELDS = (
        ("volume", "音量"), ("muted", "静音"), ("sound_mode", "音效模式"),
        ("audio_output_device", "音频输出"), ("dap_surround", "声场展宽"),
        ("dap_dialogue_enhance", "人声增强"), ("dap_bass_enhance", "低音增强"),
        ("eq_band_120", "均衡器 120 Hz"), ("eq_band_500", "均衡器 500 Hz"),
        ("eq_band_1500", "均衡器 1.5 KHz"), ("eq_band_4500", "均衡器 4.5 KHz"),
        ("eq_band_10000", "均衡器 10 KHz"),
    )

    def _select_profile(self, name: str) -> None:
        if self._selected_profile_name == name:
            return
        self._selected_profile_name = name
        self._refresh_profile_list()

    @staticmethod
    def _add_detail_row(lay, key: str, value: str) -> None:
        row = QHBoxLayout()
        row.setSpacing(8)
        kl = QLabel(key)
        kl.setObjectName("Helper")
        row.addWidget(kl)
        row.addStretch(1)
        vl = QLabel(str(value))
        vl.setObjectName("ControlValue")
        vl.setWordWrap(True)
        vl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(vl, 1)
        lay.addLayout(row)

    def _render_profile_detail(self, profile) -> None:
        lay = self.profile_detail_layout
        self._clear_layout(lay)
        self.preset_match_pill = None
        self.preset_match_note = None
        if profile is None:
            lay.addWidget(Helper("选择左侧场景预设后，这里会展示将调整的画面、声音与氛围灯参数。"))
            return
        head = QHBoxLayout()
        head.setSpacing(8)
        title = QLabel(profile.name)
        title.setObjectName("CardTitle")
        head.addWidget(title)
        head.addStretch(1)
        self.preset_match_pill = StatusPill("未连接", "neutral")
        head.addWidget(self.preset_match_pill)
        lay.addLayout(head)
        self.preset_match_note = Helper("")
        lay.addWidget(self.preset_match_note)

        v = profile.values
        link_on = bool(load_settings().get("hdr_dimming_link"))

        # 画面
        lay.addWidget(SectionLabel("画面"))
        shown = 0
        for key, label in self._PICTURE_DETAIL_FIELDS:
            if v.get(key) is None:
                continue
            self._add_detail_row(lay, label, C.format_value(key, v[key]))
            shown += 1
        if v.get("color_temp") == 3:
            for key, label in (("red_gain", "红色增益"), ("green_gain", "绿色增益"),
                               ("blue_gain", "蓝色增益")):
                if v.get(key) is not None:
                    self._add_detail_row(lay, label, C.format_value(key, v[key]))
                    shown += 1
        if not shown:
            lay.addWidget(Helper("未保存画面参数（套用时保持当前画面）"))
        if link_on and v.get("local_dimming") is not None:
            self._add_detail_row(
                lay, "亮度跟随", "已开启：精密控光由概览「标准设置」接管，预设值暂不生效")

        # 声音
        lay.addWidget(SectionLabel("声音"))
        if not profile.apply_audio or not any(v.get(k) is not None for k in AUDIO_FIELDS):
            lay.addWidget(Helper("不应用 · 套用时保持当前音量与音效"))
        else:
            for key, label in self._AUDIO_DETAIL_FIELDS:
                if v.get(key) is not None:
                    self._add_detail_row(lay, label, C.format_value(key, v[key]))

        # 氛围灯
        lay.addWidget(SectionLabel("氛围灯"))
        if not profile.apply_light or v.get("light_mode") is None:
            lay.addWidget(Helper("不应用 · 套用时保持当前氛围灯"))
        else:
            self._add_detail_row(lay, "模式", C.format_value("light_mode", v["light_mode"]))
            if v.get("light_illumination") is not None:
                self._add_detail_row(lay, "亮度挡位",
                                     C.format_value("light_illumination", v["light_illumination"]))
            if v.get("light_color_temp") is not None:
                self._add_detail_row(lay, "照明色温",
                                     C.format_value("light_color_temp", v["light_color_temp"]))
            if v.get("light_color_value") is not None:
                self._add_detail_row(lay, "纯色颜色",
                                     C.format_value("light_color_value", v["light_color_value"]))

        btns = QHBoxLayout()
        btns.setSpacing(8)
        apply_btn = QPushButton("应用")
        apply_btn.setObjectName("Primary")
        apply_btn.setIcon(make_icon("play", self.palette()["accent_text"], 14))
        apply_btn.setIconSize(QSize(14, 14))
        apply_btn.clicked.connect(lambda _=False, p=profile: self._apply_profile_now(p))
        btns.addWidget(apply_btn)
        edit_btn = QPushButton("修改")
        edit_btn.setObjectName("Chip")
        edit_btn.setIcon(make_icon("edit", self.palette()["text"], 13))
        edit_btn.setIconSize(QSize(13, 13))
        edit_btn.clicked.connect(lambda _=False, p=profile: self._edit_profile(p))
        btns.addWidget(edit_btn)
        del_btn = QPushButton("删除")
        del_btn.setObjectName("DangerLink")
        del_btn.setIcon(make_icon("trash", self.palette()["err"], 13))
        del_btn.setIconSize(QSize(13, 13))
        del_btn.setToolTip("删除此场景预设")
        del_btn.clicked.connect(lambda _=False, n=profile.name: self._delete_profile(n))
        btns.addWidget(del_btn)
        btns.addStretch(1)
        lay.addLayout(btns)
        self._update_profile_match()

    def _update_profile_match(self) -> None:
        pill = getattr(self, "preset_match_pill", None)
        if pill is None:
            return
        profile = {p.name: p for p in AUTO.load_profiles()}.get(self._selected_profile_name or "")
        if profile is None:
            return
        primary = self.manager.primary_session()
        snap = primary.controller.snapshot if primary and primary.controller else None
        note = getattr(self, "preset_match_note", None)
        if snap is None:
            pill.set_status("未连接", "neutral")
            if note is not None:
                note.setText("连接显示器后可对比当前状态")
            return
        items: list[tuple[str, object, object]] = list(AUTO.conflict_items(profile, snap))
        if AUTO.profile_domain_mismatch(profile, snap.signal_is_hdr):
            items.append(("signal_is_hdr", AUTO.profile_target_hdr(profile), snap.signal_is_hdr))
        if not items:
            pill.set_status("与当前一致", "ok")
            if note is not None:
                note.setText("当前显示器状态与该预设一致")
            return
        pill.set_status(f"{len(items)} 项不同", "warn")
        detail = "、".join(
            f"{C.field_label(k)}（期望 {C.format_value(k, w)}，实际 {C.format_value(k, c)}）"
            for k, w, c in items[:4])
        if note is not None:
            note.setText("与当前不同：" + detail + (" 等" if len(items) > 4 else ""))

    def _delete_profile(self, name: str) -> None:
        profiles = AUTO.load_profiles()
        if not any(p.name == name for p in profiles):
            return
        linked = [r for r in AUTO.load_rules() if r.profile_name == name]
        extra = (f"\n\n有 {len(linked)} 个定时任务正在引用它，删除后这些任务将失效。"
                 if linked else "")
        dlg = ConfirmDialog(
            "删除场景预设",
            f"确定删除场景预设「{name}」吗？此操作无法撤销。{extra}",
            "删除", danger=True, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        AUTO.save_profiles([p for p in profiles if p.name != name])
        if linked:
            items = AUTO.load_rules()
            for r in items:
                if r.profile_name == name:
                    r.profile_name = ""
                    r.enabled = False
            AUTO.save_rules(items)
            try:
                self.automation.reconcile_rules()
            except Exception:
                pass
        if self._selected_profile_name == name:
            self._selected_profile_name = None
        self._refresh_profile_list()
        self.log("info", f"已删除场景预设：{name}")

    # ── 临时手动调整提示与恢复 ────────────────────────────────────────
    def _refresh_override_bar(self) -> None:
        if not hasattr(self, "ov_override_bar") or self.automation is None:
            return
        try:
            rule, _profile, items = self.automation.active_override()
        except Exception:
            rule, items = None, []
        if rule is not None and items:
            detail = "、".join(
                f"{C.field_label(k)}（期望 {C.format_value(k, w)}，实际 {C.format_value(k, c)}）"
                for k, w, c in items[:4])
            more = f" 等 {len(items)} 项" if len(items) > 4 else ""
            text = (f"临时手动调整 · 定时任务「{rule.start}–{rule.end} → {rule.profile_name}」："
                    f"{detail}{more}（重启、切换任务或点击右侧按钮后还原）")
            if self.ov_override_label.text() != text:
                self.ov_override_label.setText(text)
            if self.ov_override_bar.isHidden():
                self.ov_override_bar.setVisible(True)
        else:
            if not self.ov_override_bar.isHidden():
                self.ov_override_bar.setVisible(False)

    def _restore_active_profile(self) -> None:
        if self.automation is None:
            return
        if self._remote_mode:
            self.log(
                "warn",
                "远程桌面会话中已冻结全部配置写入，暂不能恢复预设；"
                "退出远程后会自动恢复原定时预设逻辑")
            return
        if not self.manager.targets():
            QMessageBox.warning(self, "提示", "请先连接显示器")
            return
        def work():
            try:
                ok = self.automation.restore_active_if_any("手动恢复自动化预设")
                if not ok:
                    self.log("warn", "当前没有生效中的定时任务，或恢复失败")
            except Exception as exc:
                self.log("error", f"恢复自动化预设失败：{exc}")
        threading.Thread(target=work, daemon=True).start()
        self.log("info", "正在按生效中的定时任务恢复自动化预设…")

    def _restore_active_on_exit(self) -> bool:
        """退出程序前按生效中的定时任务还原一次（退出、重启后优先自动化预设）。"""
        if self.automation is None or not self.manager.targets():
            return False
        try:
            return self.automation.restore_active_if_any("退出程序前恢复自动化预设")
        except Exception as exc:
            self.log("warn", f"退出前恢复自动化预设失败：{exc}")
            return False

    # ── 配置导入导出 ──────────────────────────────────────────────────
    def _export_config(self) -> None:
        from PyQt6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getSaveFileName(
            self, "导出配置", f"GProCopilot-配置-{time.strftime('%Y%m%d-%H%M%S')}.json",
            "配置文件 (*.json)")
        if not path:
            return
        try:
            data = CFG.export_to_file(path)
        except Exception as exc:
            self.log("error", f"导出配置失败：{exc}")
            QMessageBox.warning(self, "导出失败", f"无法导出配置：{exc}")
            return
        self.log("info", f"配置已导出：{path}（{len(data['profiles'])} 个场景预设、"
                         f"{len(data['rules'])} 条定时任务）")
        QMessageBox.information(
            self, "已导出",
            f"配置已导出到：\n{path}\n\n包含 {len(data['profiles'])} 个场景预设、"
            f"{len(data['rules'])} 条定时任务与 {len(data['settings'])} 项偏好设置"
            "（不含显示器配对凭据）。")

    def _import_config(self) -> None:
        from PyQt6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getOpenFileName(self, "导入配置", "", "配置文件 (*.json)")
        if not path:
            return
        try:
            raw = CFG.read_config(path)
        except ValueError as exc:
            self.log("error", f"导入配置失败：{exc}")
            QMessageBox.warning(self, "导入失败", str(exc))
            return
        dlg = ConfirmDialog(
            "导入配置",
            f"将导入 {len(raw.get('profiles', []))} 个场景预设、"
            f"{len(raw.get('rules', []))} 条定时任务，并合并偏好设置。\n"
            "现有场景预设与定时任务会被替换，显示器配对凭据不受影响。确定继续吗？",
            "导入", parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            summary = CFG.apply_import(raw)
        except Exception as exc:
            self.log("error", f"导入配置失败：{exc}")
            QMessageBox.warning(self, "导入失败", f"无法导入配置：{exc}")
            return
        self._selected_profile_name = None
        self._apply_imported_settings_to_ui()
        self._refresh_profile_list()
        self._refresh_summary()
        self._update_status_pill()
        if self.automation:
            try:
                self.automation.reconcile_rules()
            except Exception as exc:
                self.log("warn", f"导入后协调定时任务失败：{exc}")
        msg = (f"已导入 {summary['profiles']} 个场景预设、{summary['rules']} 条定时任务、"
               f"{summary['settings']} 项偏好设置。")
        if summary["skipped"]:
            msg += "\n跳过：" + "；".join(summary["skipped"][:6])
        if summary["dangling_rules"]:
            msg += "\n注意：以下任务引用的预设不存在：" + "；".join(summary["dangling_rules"][:4])
        self.log("info", msg.replace("\n", " "))
        QMessageBox.information(self, "导入完成", msg)

    def _apply_imported_settings_to_ui(self) -> None:
        s = load_settings()
        if hasattr(self, "disp_auto_hdr"):
            self.disp_auto_hdr.set_value(bool(s.get("auto_switch_windows_hdr", True)))
        if hasattr(self, "auto_hdr_link"):
            self.auto_hdr_link.set_value(bool(s.get("hdr_dimming_link", False)))
            if hasattr(self, "auto_hdr_level"):
                self.auto_hdr_level.set_value(int(s.get("hdr_dimming_level", 3)))
                self.auto_sdr_level.set_value(int(s.get("sdr_dimming_level", 2)))
        if hasattr(self, "set_theme"):
            self.set_theme.set_value(s.get("theme", "system"))
            self.apply_theme()
        if hasattr(self, "set_close_behavior"):
            self.set_close_behavior.set_value(
                "tray" if s.get("minimize_to_tray", True) else "quit")
        if hasattr(self, "set_display_mode"):
            self.set_display_mode.set_value(s.get("display_mode", "auto"))
            self._refresh_display_mode_hint()

    # ── 显示器列表 ────────────────────────────────────────────────────
    def _refresh_device_rows(self) -> None:
        if not hasattr(self, "device_list"):
            return
        self._refresh_agent_info()
        self._clear_layout(self.device_list)
        sessions = self.manager.all_sessions()
        primary = self._primary_device_session()
        # 同步设置页的名称输入框与按钮可用状态
        if hasattr(self, "set_alias"):
            if primary is not None:
                alias = primary.cred.alias or primary.label
                if self.set_alias.text() != alias:
                    self.set_alias.setText(alias)
                self.set_alias.setEnabled(True)
                self.btn_rename_device.setEnabled(True)
            else:
                self.set_alias.setText("")
                self.set_alias.setPlaceholderText("尚未配对显示器")
                self.set_alias.setEnabled(False)
                self.btn_rename_device.setEnabled(False)
        # 仅多台显示器时展示列表，单台由上方名称行管理
        self.device_more.setVisible(len(sessions) > 1)
        self.device_empty.setVisible(False)

        for sess in sessions:
            card = QFrame()
            card.setObjectName("InnerCard")
            row = QHBoxLayout(card)
            row.setContentsMargins(12, 8, 12, 8)
            row.setSpacing(6)
            col = QVBoxLayout()
            col.setSpacing(2)
            is_primary = sess.key == self.manager.primary_id
            title = QLabel(f"{sess.label}" + ("  ·  主显示器" if is_primary else ""))
            title.setObjectName("ControlLabel")
            col.addWidget(title)
            col.addWidget(Helper(f"{sess.cred.host}:{sess.cred.port}  ·  {sess.status}"))
            row.addLayout(col, 1)
            if not is_primary:
                pri_btn = QPushButton("设为主显示器")
                pri_btn.setObjectName("Chip")
                def set_primary(_=False, k=sess.key):
                    self.manager.set_primary(k)
                    self._refresh_device_rows()
                    self._update_status_pill()
                    self._start_worker(lambda _e: self.manager.connect_one(k),
                                       lambda _r: (self._refresh_device_rows(),
                                                   self._update_status_pill()))
                pri_btn.clicked.connect(set_primary)
                row.addWidget(pri_btn)
            conn_btn = QPushButton("重连" if not sess.connected else "刷新")
            conn_btn.setObjectName("Chip")
            self._attach_icon(conn_btn, "refresh", "text", 13)
            def reconnect(_=False, k=sess.key):
                self._start_worker(lambda _e: self.manager.connect_one(k),
                                   lambda _r: (self._refresh_device_rows(),
                                               self._update_status_pill()))
            conn_btn.clicked.connect(reconnect)
            row.addWidget(conn_btn)
            rename_btn = QPushButton("重命名")
            rename_btn.setObjectName("Link")
            def rename(_=False, s=sess):
                dlg = RenameDialog(s.cred.alias or s.label, self)
                if dlg.exec() != QDialog.DialogCode.Accepted:
                    return
                new_name = dlg.name
                if new_name == s.cred.alias:
                    return
                old_name = s.cred.alias
                self.manager.set_alias(s.key, new_name)
                self.log("info", f"已重命名显示器：{old_name or s.label} → {new_name}")
                self._refresh_device_rows()
                self._update_status_pill()
                self._refresh_summary()
            rename_btn.clicked.connect(rename)
            row.addWidget(rename_btn)
            rm_btn = QPushButton("移除")
            rm_btn.setObjectName("DangerLink")
            def remove(_=False, s=sess):
                dlg = ConfirmDialog(
                    "移除显示器",
                    f"确定移除「{s.label}」的配对吗？再次使用需要重新配对。",
                    "移除", danger=True, parent=self)
                if dlg.exec() != QDialog.DialogCode.Accepted:
                    return
                self.manager.remove_device(s.key)
                self._refresh_device_rows()
                self._update_status_pill()
                self._refresh_summary()
                self.log("info", f"已移除显示器配对：{s.label}")
            rm_btn.clicked.connect(remove)
            row.addWidget(rm_btn)
            un_btn = QPushButton("卸载 Agent")
            un_btn.setObjectName("DangerLink")
            un_btn.setToolTip("通过无线 ADB 卸载该显示器上的 Agent 并清理本机配对凭据")
            un_btn.setEnabled(not self._uninstall_busy)
            def uninstall(_=False, k=sess.key):
                self._uninstall_agent(k)
            un_btn.clicked.connect(uninstall)
            row.addWidget(un_btn)
            self.device_list.addWidget(card)

    # ── 托盘 / HUD ────────────────────────────────────────────────────
    def attach_tray(self, tray) -> None:
        self._tray = tray
        tray.set_connected(bool(self.manager.connected_sessions()))
        self._update_screen_off_ui()

    def attach_hud(self, hud) -> None:
        self._hud = hud

    def _is_editing_text(self) -> bool:
        """当前焦点是否在文本 / 数值输入控件上（此时 Esc 交给输入控件处理）。"""
        fw = QApplication.focusWidget()
        if fw is None:
            return False
        if isinstance(fw, (QLineEdit, QAbstractSpinBox, QPlainTextEdit, QTextEdit)):
            return True
        return isinstance(fw, QComboBox) and fw.isEditable()

    def _handle_escape_shortcut(self, event) -> bool:
        """主窗口无修饰键 Esc 关闭：有模态弹窗 / 弹出菜单 / 文本编辑时不触发。"""
        if not escape_should_close(
                key=event.key(), modifiers=event.modifiers(),
                has_modal=QApplication.activeModalWidget() is not None,
                has_popup=QApplication.activePopupWidget() is not None,
                is_editing_text=self._is_editing_text(),
                is_recording_shortcut=False,
                is_auto_repeat=event.isAutoRepeat()):
            return False
        event.accept()
        self.close()
        return True

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if self._handle_escape_shortcut(event):
            return
        super().keyPressEvent(event)

    def _handle_power_broadcast(self, wparam: int) -> None:
        """处理 Windows 休眠 / 唤醒广播：唤醒后立即探活并重建僵死连接。"""
        action = power_broadcast_action(int(wparam))
        if action == "suspend":
            try:
                self.manager.note_system_sleep()
            except Exception:
                pass
        elif action == "resume":
            QTimer.singleShot(0, self._on_system_wake)

    def _on_system_wake(self) -> None:
        try:
            self.manager.handle_system_wake()
        except Exception as exc:
            self.log("warn", f"系统唤醒后探活处理异常：{exc}")

    def nativeEvent(self, event_type, message):  # noqa: N802
        # 注意：PyQt6 下不能调用 super().nativeEvent()——会在 winId() 创建原生窗口时
        # 触发 QtCore 访问冲突崩溃；未处理的消息直接返回 (False, 0) 交回 Qt 默认处理。
        try:
            if message is not None and bytes(event_type) in (
                b"windows_generic_MSG", b"windows_dispatcher_MSG"
            ):
                from ctypes import wintypes
                msg = wintypes.MSG.from_address(int(message))
                if msg.message == WM_POWERBROADCAST:
                    self._handle_power_broadcast(int(msg.wParam))
        except Exception:
            pass
        return False, 0

    def closeEvent(self, event) -> None:
        if self._tray and load_settings().get("minimize_to_tray", True):
            event.ignore()
            self.hide()
            self._tray.show_message("GPro Copilot 已驻留托盘", "点击托盘图标可重新打开控制面板")
            return
        # 退出前若面板仍处于仅关画面，先点亮：程序退出后本地键鼠无法再自动唤醒
        self._light_screen_before_exit()
        # 退出前按生效中的自动化预设还原一次（重启后同样会强制套用）
        try:
            self._restore_active_on_exit()
        except Exception:
            pass
        if self.automation:
            self.automation.stop()
        if hasattr(self, "_remote_state_timer"):
            self._remote_state_timer.stop()
        if hasattr(self, "quick_panel"):
            self.quick_panel.hide_all()
        self.manager.close_all()
        self._cmd_queue.put(None)
        event.accept()
