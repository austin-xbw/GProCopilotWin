"""显示器状态快照与 Settings/JNI 原始值编解码。

译自 silence1422/GProCopilot 的 MonitorSnapshot 与 MonitorCodec。
硬件权威值（jni.batchGet）覆盖 Settings 镜像值。
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from typing import Any

from . import catalog as C


def _parse_int(raw: Any) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return raw
    text = str(raw).strip()
    if not text or text in ("null", "N/A"):
        return None
    try:
        return int(text)
    except ValueError:
        return None


def normalize_non_zero_volume(value: Any) -> int | None:
    """规范化设备/持久化上报的静音前音量：仅正数有效，其余视为未知。"""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def reconcile_last_non_zero_volume(current: int | None, volume: int | None,
                                   muted: bool | None, reported: Any = None,
                                   volume_confirmed: bool = True) -> int | None:
    """按最新设备状态计算新的静音前音量记忆（对照 Mac VolumeMemory.reconcile）。

    - volume > 0 记录；
    - muted == True && volume == 0 保留（设备上报有效时可由 reported 补充）；
    - muted == False && volume == 0 且音量已被确认时清空；
    - volume_confirmed == False（本批只更新了 muted，音量仍是旧快照）或字段不完整时
      保留本地记忆，绝不用旧值误清空。
    """
    reported_value = normalize_non_zero_volume(reported)
    if isinstance(volume, int) and not isinstance(volume, bool) and volume > 0:
        return volume
    if volume_confirmed and muted is False and volume == 0:
        return None
    if muted is True:
        return reported_value if reported_value is not None else current
    return reported_value if reported_value is not None else current


def effective_volume(volume: int | None, muted: bool | None,
                     remembered: int | None) -> int | None:
    """静音态有效显示值：优先静音前记忆；取消静音后音量尚未恢复时也用记忆兜底防闪 0。"""
    if muted is True:
        return remembered if remembered is not None else volume
    if muted is False and volume == 0 and remembered:
        return remembered
    return volume


AUDIO_FIELDS = {
    "volume", "muted", "sound_mode", "audio_output_device",
    "dap_surround", "dap_dialogue_enhance", "dap_bass_enhance",
    "eq_band_120", "eq_band_500", "eq_band_1500", "eq_band_4500", "eq_band_10000",
}
LIGHT_FIELDS = {"light_mode", "light_illumination", "light_color_temp", "light_color_value"}


def _first_int(raw: dict[str, str], *keys: str) -> int | None:
    """按顺序取第一个可解析为整数的键；0 是合法值，不能用 `or` 误判为空。"""
    for key in keys:
        v = _parse_int(raw.get(key))
        if v is not None:
            return v
    return None


def _matches(cur: Any, want: Any) -> bool:
    if isinstance(cur, bool) or isinstance(want, bool):
        return bool(cur) == bool(want)
    try:
        return int(cur) == int(want)
    except (TypeError, ValueError):
        return str(cur) == str(want)


def compare_values(snapshot: "Snapshot", values: dict[str, Any],
                   apply_audio: bool = True, apply_light: bool = True,
                   skip: tuple[str, ...] = ()) -> list[tuple[str, Any, Any]]:
    """比较预设/推荐值与当前快照，返回 [(字段, 期望值, 实际值), ...]。

    仅比较快照中已读到（非 None）的字段；跳过未启用的声音/氛围灯字段、
    非自定义色温下的 RGB 增益，以及显式 skip（如亮度跟随接管精密控光）。
    """
    out: list[tuple[str, Any, Any]] = []
    skip_set = set(skip)
    for key, want in values.items():
        if want is None or key in skip_set:
            continue
        if key in AUDIO_FIELDS and not apply_audio:
            continue
        if key in LIGHT_FIELDS and not apply_light:
            continue
        if key in ("red_gain", "green_gain", "blue_gain") and values.get("color_temp") != 3:
            continue
        if not hasattr(snapshot, key):
            continue
        cur = getattr(snapshot, key)
        if cur is None:
            continue
        if not _matches(cur, want):
            out.append((key, want, cur))
    return out


@dataclass
class Snapshot:
    # 画质
    picture_mode: int | None = None          # Redmi 场景 UI 域
    preset_scenario: int | None = None       # MTK 原始值
    game_preset_raw: int | None = None       # MTK 原始值
    backlight: int | None = None
    brightness: int | None = None
    contrast: int | None = None
    saturation: int | None = None
    hue: int | None = None
    sharpness: int | None = None
    color_temp: int | None = None            # UI 域
    red_gain: int | None = None
    green_gain: int | None = None
    blue_gain: int | None = None
    local_dimming: int | None = None
    hdr_tone_mapping: int | None = None      # UI 域
    dynamic_definition: int | None = None
    response_time: int | None = None
    color_space: int | None = None
    light_sensor: bool | None = None
    low_blue_light: int | None = None
    gamma: int | None = None
    gamma_offset: int | None = None          # UI 域 (-4..4)
    black_stretch: int | None = None
    hdmi_rgb_range: int | None = None

    # 音频
    volume: int | None = None
    muted: bool | None = None
    last_non_zero_volume: int | None = None
    sound_mode: int | None = None
    audio_output_device: int | None = None
    dap_surround: int | None = None
    dap_dialogue_enhance: int | None = None
    dap_bass_enhance: int | None = None
    eq_band_120: int | None = None
    eq_band_500: int | None = None
    eq_band_1500: int | None = None
    eq_band_4500: int | None = None
    eq_band_10000: int | None = None

    # 游戏
    crosshair: int | None = None
    dynamic_crosshair: int | None = None
    scope: int | None = None
    scope_night: int | None = None
    fps_counter: int | None = None
    stopwatch: int | None = None
    timer: int | None = None
    mode_320hz: bool | None = None
    freesync: bool | None = None

    # 连接器
    input_source: int | None = None
    usb_c_type: int | None = None
    usb_power_supply: int | None = None
    is_desktop_source: bool | None = None
    signal_is_hdr: bool | None = None

    # 氛围灯
    light_mode: int | None = None
    light_illumination: int | None = None
    light_color_temp: int | None = None
    light_color_value: int | None = None

    @property
    def is_hdr(self) -> bool:
        if self.signal_is_hdr is not None:
            return self.signal_is_hdr
        return C.is_hdr_mode(self.picture_mode)

    @property
    def is_game(self) -> bool:
        if self.picture_mode is not None:
            return C.is_game_mode(self.picture_mode)
        if self.preset_scenario is not None:
            return C.is_game_mode(C.ui_picture_mode(self.preset_scenario))
        return False

    @property
    def game_preset(self) -> int | None:
        if not self.is_game:
            return None
        raw = self.game_preset_raw if self.game_preset_raw is not None else self.preset_scenario
        return C.game_preset_from_mtk(raw) if raw is not None else None

    @property
    def effective_volume(self) -> int | None:
        """界面/步进使用的有效音量：静音或取消静音恢复中优先使用静音前记忆。"""
        return effective_volume(self.volume, self.muted, self.last_non_zero_volume)

    @property
    def eq_levels(self) -> list[int | None]:
        return [self.eq_band_120, self.eq_band_500, self.eq_band_1500,
                self.eq_band_4500, self.eq_band_10000]

    @property
    def source_name(self) -> str:
        if self.is_desktop_source:
            return "桌面"
        return C.label(C.INPUT_SOURCES, self.input_source)

    def update(self, fields: dict[str, Any]) -> None:
        for key, value in fields.items():
            if hasattr(self, key):
                setattr(self, key, value)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def merge_settings(self, raw: dict[str, str], namespace: str = "global") -> None:
        if namespace == "system":
            v = _parse_int(raw.get("current_usb_c_type"))
            if v is not None:
                self.usb_c_type = v
            v = _parse_int(raw.get("current_usb_power_supply"))
            if v is not None:
                self.usb_power_supply = v
            return

        if (v := _parse_int(raw.get("picture_mode"))) is not None:
            self.picture_mode = C.ui_picture_mode(v)
        if (v := _parse_int(raw.get("picture_preset_scenario"))) is not None:
            self.preset_scenario = v
            self.game_preset_raw = v
        if (v := _parse_int(raw.get("picture_backlight")) or
                _parse_int(raw.get("xiaomi_picture_backlight"))) is not None and 1 <= v <= 100:
            self.backlight = v
        for key, attr in (
            ("picture_brightness", "brightness"),
            ("picture_contrast", "contrast"),
            ("picture_saturation", "saturation"),
            ("picture_hue", "hue"),
            ("picture_sharpness", "sharpness"),
            ("picture_red_gain", "red_gain"),
            ("picture_green_gain", "green_gain"),
            ("picture_blue_gain", "blue_gain"),
            ("picture_dynamic_definition", "dynamic_definition"),
            ("picture_response_time", "response_time"),
            ("picture_blue_light", "low_blue_light"),
            ("picture_black_stretch", "black_stretch"),
            ("tv_picture_video_hdmi_rgb_range", "hdmi_rgb_range"),
            ("front_sight_index", "crosshair"),
            ("mt_game_dynamic_ft", "dynamic_crosshair"),
            ("mt_game_scope", "scope"),
            ("mt_game_scope_night", "scope_night"),
            ("monitor_menu_fps_counter", "fps_counter"),
            ("monitor_menu_stopwatch", "stopwatch"),
            ("monitor_menu_timer", "timer"),
            ("mitv.tvplayer.hdmi.last.source", "input_source"),
            ("atmosphere_light_switcher_pm2", "light_mode"),
            ("atmosphere_light_illumination", "light_illumination"),
            ("atmosphere_light_color_temp", "light_color_temp"),
            ("atmosphere_light_color_value", "light_color_value"),
        ):
            if (v := _parse_int(raw.get(key))) is not None:
                setattr(self, attr, v)

        # HDR 色调映射只能写 Settings（Agent JNI 白名单拒绝写该键），
        # 因此以 Settings 为准，避免旧的 JNI 值回读覆盖新值。
        tone_ui = _parse_int(raw.get("settings_display_hdr_color_tone"))
        if tone_ui is not None:
            self.hdr_tone_mapping = tone_ui
        else:
            tone_mtk = _parse_int(raw.get("picture_hdr_tone_mapping"))
            if tone_mtk is not None and tone_mtk in C.HDR_TONE_MTK_TO_UI:
                self.hdr_tone_mapping = C.HDR_TONE_MTK_TO_UI[tone_mtk]

        if (v := _parse_int(raw.get("picture_color_temperature"))) is not None:
            if v in C.COLOR_TEMP_MTK_TO_UI:
                self.color_temp = C.COLOR_TEMP_MTK_TO_UI[v]
        # 0 是合法档位（关 / 自动），不能用 `or` 跳过
        if (v := _first_int(raw, "picture_local_dimming",
                            "tv_picture_video_local_dimming")) is not None:
            self.local_dimming = v
        if (v := _first_int(raw, "tv_picture_advanced_video_color_space",
                            "tv_picture_video_color_space")) is not None:
            self.color_space = v
        if (v := _parse_int(raw.get("tv_picture_light_sensor"))) is not None:
            self.light_sensor = v == 1
        if (v := _parse_int(raw.get("picture_gamma_mode"))) is not None:
            self.gamma = v & 0xFF
        if (v := _parse_int(raw.get("picture_gamma"))) is not None:
            if v in C.GAMMA_OFFSET_MTK_TO_UI:
                self.gamma_offset = C.GAMMA_OFFSET_MTK_TO_UI[v]

    def merge_jni(self, raw: dict[str, str], source: int | None = None) -> None:
        if (v := _parse_int(raw.get("g_video__picture_mode"))) is not None:
            self.picture_mode = C.ui_picture_mode(v)
        if (v := _parse_int(raw.get("g_video__preset_picture_mode"))) is not None:
            self.preset_scenario = v
            self.game_preset_raw = v
        if (v := _parse_int(raw.get("g_disp__disp_back_light"))) is not None and 1 <= v <= 100:
            self.backlight = v
        if (v := _parse_int(raw.get("g_video__clr_temp"))) is not None:
            if v in C.COLOR_TEMP_MTK_TO_UI:
                self.color_temp = C.COLOR_TEMP_MTK_TO_UI[v]
        for key, attr in (
            ("g_video__vid_local_dimming", "local_dimming"),
            ("g_video__vid_gamut_mapping_mode", "color_space"),
            ("g_video__vid_od_response_time", "response_time"),
            ("g_video__vid_blue_light", "low_blue_light"),
            ("g_video__vid_black_stretch", "black_stretch"),
            ("g_fusion_picture__hdmi_rgb_range", "hdmi_rgb_range"),
            ("g_video__clr_gain_r", "red_gain"),
            ("g_video__clr_gain_g", "green_gain"),
            ("g_video__clr_gain_b", "blue_gain"),
        ):
            if (v := _parse_int(raw.get(key))) is not None:
                setattr(self, attr, v)
        # 注：g_video__vid_hdr_tone_mapping_mode 不参与回读（Agent 不允许写该 JNI 键，
        # 其值可能长期停留在旧档位；HDR 色调映射以 Settings 值为准，见 merge_settings）。
        if (v := _parse_int(raw.get("g_video__light_sensor_switch"))) is not None:
            self.light_sensor = v == 1
        if (v := _parse_int(raw.get("g_video__vid_gamma_mode"))) is not None:
            self.gamma = v & 0xFF
        if (v := _parse_int(raw.get("g_disp__disp_gamma"))) is not None:
            if v in C.GAMMA_OFFSET_MTK_TO_UI:
                self.gamma_offset = C.GAMMA_OFFSET_MTK_TO_UI[v]

        if source is not None:
            v = _parse_int(raw.get(C.mode320_key(source)))
            on320 = C.mode320_is_on(v, source)
            if on320 is not None:
                self.mode_320hz = on320
            v = _parse_int(raw.get(C.freesync_jni_key(source)))
            on_fs = C.freesync_is_on(v, source)
            if on_fs is not None:
                self.freesync = on_fs
