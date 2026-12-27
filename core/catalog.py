"""Redmi G Pro 27U 2026 固件契约：选项目录、枚举映射与批量读取键集合。

数值直接译自 silence1422/GProCopilot 的 ControlOptionCatalog 与 MonitorHardwareSpec。
"""

from __future__ import annotations

from typing import Iterable

# ── 输入端口 ──────────────────────────────────────────────────────────
INPUT_HDMI1 = 23
INPUT_HDMI2 = 24
INPUT_DP = 29
INPUT_USBC = 30
DISPLAY_PORT_FAMILY = {INPUT_DP, INPUT_USBC}

INPUT_SOURCES = [
    ("HDMI 1", INPUT_HDMI1),
    ("HDMI 2", INPUT_HDMI2),
    ("DP", INPUT_DP),
    ("USB-C", INPUT_USBC),
]

# ── 色温 UI ↔ MTK ─────────────────────────────────────────────────────
COLOR_TEMP_TO_MTK = {0: 1, 1: 2, 2: 3, 3: 0, 4: 4, 5: 5, 8: 6}
COLOR_TEMP_MTK_TO_UI = {1: 0, 2: 1, 3: 2, 0: 3, 4: 4, 5: 5, 6: 8, 8: 8}
COLOR_TEMP_OPTIONS = [("冷色", 0), ("标准", 1), ("暖色", 2), ("原色", 8), ("自定义", 3)]

# ── HDR 色调映射 UI ↔ MTK ─────────────────────────────────────────────
HDR_TONE_TO_MTK = {0: 5, 1: 0, 2: 2, 3: 1}
HDR_TONE_MTK_TO_UI = {5: 0, 0: 1, 2: 2, 1: 3}
HDR_TONE_OPTIONS = [("HGiG", 0), ("层次", 1), ("动态", 2), ("明亮", 3)]

# ── Gamma 偏移 UI(-4..4) ↔ 固件原始值(1..9，非单调) ───────────────────
GAMMA_OFFSET_TO_MTK = {-4: 4, -3: 5, -2: 3, -1: 6, 0: 2, 1: 7, 2: 1, 3: 8, 4: 9}
GAMMA_OFFSET_MTK_TO_UI = {v: k for k, v in GAMMA_OFFSET_TO_MTK.items()}
GAMMA_OFFSET_OPTIONS = [(f"+{v}" if v > 0 else str(v), v) for v in range(-4, 5)]
GAMMA_MODE_OPTIONS = [("2.2", 0), ("BT1886", 1)]

# ── 画面模式 Redmi 场景 ↔ MTK g_video__picture_mode ───────────────────
PICTURE_MODE_TO_MTK = {
    0: 7, 1: 0, 2: 14, 3: 9, 4: 10, 5: 3, 6: 2,
    7: 15, 8: 15, 9: 4, 10: 35, 11: 59, 12: 6, 13: 61,
    14: 55, 15: 16, 16: 19, 17: 17, 18: 5, 19: 13,
    20: 22, 21: 75, 22: 18, 23: 76, 24: 4,
}
PICTURE_MODE_MTK_TO_UI = {
    0: 1, 1: 0, 2: 6, 3: 5, 4: 24, 5: 18, 6: 12, 7: 0, 8: 0,
    9: 3, 10: 4, 11: 0, 12: 0, 13: 19, 14: 2, 15: 7, 16: 15,
    17: 17, 18: 22, 19: 16, 20: 0, 21: 0, 22: 20, 23: 0, 24: 0,
    25: 15, 26: 15, 27: 15, 28: 15, 29: 15,
    30: 22, 31: 22, 32: 22, 33: 22, 34: 22,
    35: 10, 55: 14, 59: 11, 61: 13,
    64: 4, 65: 4, 66: 4, 67: 4, 68: 4,
    69: 2, 70: 2, 71: 2, 72: 2, 73: 2,
    75: 21, 76: 23,
}
HDR_PICTURE_MODES = {7, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20, 22, 23, 24}
GAME_PICTURE_MODES = {4, 15, 19}

SCENE_LABELS = {
    0: "标准", 1: "用户", 2: "标准", 3: "电影", 4: "游戏",
    5: "艳丽", 6: "运动", 7: "HDR 标准", 10: "HDR10+",
    11: "杜比视界明亮", 12: "杜比视界柔和", 13: "杜比视界自定义",
    14: "HLG", 15: "HDR 游戏", 16: "HDR 艳丽", 17: "HDR 电影",
    18: "杜比视界 IQ", 19: "杜比视界游戏", 20: "IMAX",
    21: "FILMMAKER MODE", 22: "HDR 标准", 23: "HDR FILMMAKER MODE",
    24: "杜比视界 FILMMAKER MODE", 44: "HDR VIVID",
}
SDR_MODES = [("标准", 2), ("电影", 3), ("游戏", 4)]
HDR_MODES = [("HDR 标准", 22), ("HDR 电影", 17), ("HDR 游戏", 15)]
# 推荐配置按信号域自动选模式：HDR 信号下用对应 HDR 模式，避免固件拒绝跨域写入
SDR_TO_HDR_MODE = {2: 22, 3: 17, 4: 15}

# ── 游戏子场景 ────────────────────────────────────────────────────────
GAME_PRESETS = [("个人设定", 0), ("FPS", 1), ("RPG", 2), ("RTS", 3), ("MOBA", 4), ("SPT", 5)]

def game_preset_mtk(index: int, is_hdr: bool) -> int:
    sdr = [10, 64, 65, 66, 67, 68]
    hdr = [16, 25, 26, 27, 28, 29]
    return (hdr if is_hdr else sdr)[index]

def game_preset_from_mtk(raw: int) -> int | None:
    mapping = {10: 0, 16: 0, 64: 1, 65: 2, 66: 3, 67: 4, 68: 5,
               25: 1, 26: 2, 27: 3, 28: 4, 29: 5}
    return mapping.get(raw)


# ── 其他选项目录 ──────────────────────────────────────────────────────
LOCAL_DIMMING_OPTIONS = [("关", 0), ("低", 1), ("中", 2), ("高", 3)]
DYNAMIC_DEFINITION_OPTIONS = [("关", 0), ("低", 1), ("中", 2), ("高", 3)]
RESPONSE_TIME_OPTIONS = [("普通", 1), ("快速", 2), ("高速", 3)]
GAMUT_OPTIONS = [("自动", 0), ("sRGB", 3), ("DCI-P3", 6), ("AdobeRGB", 4),
                 ("BT2020", 5), ("BT709", 7)]
LOW_BLUE_LIGHT_OPTIONS = [("关", 0), ("低", 1), ("中", 2), ("高", 3)]
BLACK_STRETCH_OPTIONS = [("关", 0), ("开", 1)]
HDMI_RGB_RANGE_OPTIONS = [("自动", 0), ("有限", 1), ("全范围", 2)]

CROSSHAIR_OPTIONS = [("关", 0), ("准星一", 1), ("准星二", 2), ("准星三", 3),
                     ("准星四", 4), ("准星五", 5)]
DYNAMIC_CROSSHAIR_OPTIONS = [("关", 0), ("开", 1)]
SCOPE_OPTIONS = [("关", 0), ("1.1x", 1), ("1.3x", 3), ("1.5x", 5),
                 ("1.7x", 7), ("2.0x", 10)]
SCOPE_NIGHT_OPTIONS = [("关", 0), ("开", 1)]
FPS_COUNTER_OPTIONS = [("关", 0), ("刷新率", 1), ("柱状图", 2)]
STOPWATCH_OPTIONS = [("关", 0), ("开", 1)]
TIMER_OPTIONS = [("关", 0), ("1分钟", 60), ("5分钟", 300),
                 ("30分钟", 1800), ("60分钟", 3600)]

LIGHT_MODE_OPTIONS = [("关闭", 4), ("照明", 0), ("纯色", 2),
                      ("屏幕同色", 1), ("七彩梦境", 3)]
LIGHT_COLOR_TEMP_OPTIONS = [("2700K", 0), ("4000K", 1), ("6500K", 2)]
LIGHT_COLOR_OPTIONS = [("冰蓝", 0), ("流金", 1), ("天青", 2), ("草地", 3), ("日落", 4)]

SOUND_MODE_OPTIONS = [("标准", 0), ("影院", 1), ("新闻", 2), ("音乐", 3),
                      ("戏曲", 4), ("自定义", 100)]
AUDIO_OUTPUT_OPTIONS = [("自带扬声器", 0), ("耳机", 5), ("HDMI (eARC)", 8)]
EQ_FREQUENCIES = ["120 Hz", "500 Hz", "1.5 KHz", "4.5 KHz", "10 KHz"]

USB_C_TYPE_OPTIONS = [("视频画质优先", 3), ("外设数据优先", 4)]
USB_POWER_OPTIONS = [("90W", 5), ("65W", 6), ("仅数据传输", 7)]


# ── 字段 → MTK JNI 键 ─────────────────────────────────────────────────
JNI_KEY_FOR_FIELD = {
    "backlight": "g_disp__disp_back_light",
    "light_sensor": "g_video__light_sensor_switch",
    "color_temp": "g_video__clr_temp",
    "red_gain": "g_video__clr_gain_r",
    "green_gain": "g_video__clr_gain_g",
    "blue_gain": "g_video__clr_gain_b",
    "local_dimming": "g_video__vid_local_dimming",
    "hdr_tone_mapping": "g_video__vid_hdr_tone_mapping_mode",
    "dynamic_definition": "g_video__vid_insert_black",
    "response_time": "g_video__vid_od_response_time",
    "color_space": "g_video__vid_gamut_mapping_mode",
    "low_blue_light": "g_video__vid_blue_light",
    "gamma": "g_video__vid_gamma_mode",
    "gamma_offset": "g_disp__disp_gamma",
    "black_stretch": "g_video__vid_black_stretch",
    "hdmi_rgb_range": "g_fusion_picture__hdmi_rgb_range",
    "picture_mode": "g_video__picture_mode",
    "preset_scenario": "g_video__preset_picture_mode",
}

PICTURE_SETTINGS_KEYS = [
    "picture_mode", "picture_backlight", "xiaomi_picture_backlight",
    "picture_preset_scenario", "picture_brightness", "picture_contrast",
    "picture_saturation", "picture_hue", "picture_sharpness",
    "picture_color_temperature", "picture_red_gain", "picture_green_gain",
    "picture_blue_gain", "picture_local_dimming",
    "tv_picture_video_local_dimming", "picture_hdr_tone_mapping",
    "settings_display_hdr_color_tone", "picture_dynamic_definition",
    "picture_response_time", "tv_picture_advanced_video_color_space",
    "tv_picture_video_color_space", "tv_picture_light_sensor",
    "picture_blue_light", "picture_gamma", "picture_gamma_mode",
    "picture_black_stretch", "tv_picture_video_hdmi_rgb_range",
]
PICTURE_JNI_KEYS = [
    "g_disp__disp_back_light", "g_video__vid_gamut_mapping_mode",
    "g_video__clr_temp", "g_video__vid_local_dimming",
    "g_video__vid_hdr_tone_mapping_mode", "g_video__vid_od_response_time",
    "g_video__light_sensor_switch", "g_video__vid_blue_light",
    "g_video__vid_gamma_mode", "g_disp__disp_gamma",
    "g_video__vid_black_stretch", "g_video__picture_mode",
    "g_video__preset_picture_mode", "g_fusion_picture__hdmi_rgb_range",
]
GAME_SETTINGS_KEYS = [
    "picture_mode", "picture_preset_scenario", "front_sight_index",
    "mt_game_dynamic_ft", "mt_game_scope", "mt_game_scope_night",
    "monitor_menu_fps_counter", "monitor_menu_stopwatch",
    "monitor_menu_timer", "mitv.tvplayer.hdmi.last.source",
]
SOURCE_SETTINGS_KEYS = ["mitv.tvplayer.hdmi.last.source"]
SOURCE_SYSTEM_SETTINGS_KEYS = ["current_usb_c_type", "current_usb_power_supply"]
LIGHT_SETTINGS_KEYS = [
    "atmosphere_light_switcher_pm2", "atmosphere_light_illumination",
    "atmosphere_light_color_temp", "atmosphere_light_color_value",
]

SCOPE_BY_NAME = {
    "overview": PICTURE_SETTINGS_KEYS + SOURCE_SETTINGS_KEYS,
    "picture": PICTURE_SETTINGS_KEYS,
    "game": GAME_SETTINGS_KEYS,
    "source": SOURCE_SETTINGS_KEYS,
    "light": LIGHT_SETTINGS_KEYS,
    "audio": [],
}
JNI_SCOPE_BY_NAME = {
    "overview": PICTURE_JNI_KEYS,
    "picture": PICTURE_JNI_KEYS,
    "game": [], "source": [], "light": [], "audio": [],
}


# ── 字段显示名与人类可读值（预设详情 / 回读核对文案） ───────────────
FIELD_LABELS = {
    "picture_mode": "画面模式", "preset_scenario": "游戏子模式", "backlight": "背光",
    "brightness": "黑色级别", "contrast": "对比度", "saturation": "饱和度",
    "hue": "色调", "sharpness": "锐度", "color_temp": "色温",
    "red_gain": "红色增益", "green_gain": "绿色增益", "blue_gain": "蓝色增益",
    "local_dimming": "精密控光", "hdr_tone_mapping": "HDR 色调映射",
    "dynamic_definition": "动态清晰度", "response_time": "响应时间",
    "color_space": "色域", "low_blue_light": "低蓝光", "gamma": "伽马",
    "gamma_offset": "伽马偏移", "black_stretch": "黑色级别延伸",
    "hdmi_rgb_range": "HDMI RGB 范围", "mode_320hz": "320Hz 竞技模式",
    "freesync": "FreeSync", "volume": "音量", "muted": "静音",
    "sound_mode": "音效模式", "audio_output_device": "音频输出",
    "dap_surround": "声场展宽", "dap_dialogue_enhance": "人声增强",
    "dap_bass_enhance": "低音增强",
    "eq_band_120": "均衡器 120 Hz", "eq_band_500": "均衡器 500 Hz",
    "eq_band_1500": "均衡器 1.5 KHz", "eq_band_4500": "均衡器 4.5 KHz",
    "eq_band_10000": "均衡器 10 KHz",
    "light_mode": "氛围灯模式", "light_illumination": "氛围灯亮度",
    "light_color_temp": "照明色温", "light_color_value": "纯色颜色",
    "signal_is_hdr": "显示器信号域",
}

_OPTION_FIELDS = {
    "color_temp": COLOR_TEMP_OPTIONS,
    "local_dimming": LOCAL_DIMMING_OPTIONS,
    "hdr_tone_mapping": HDR_TONE_OPTIONS,
    "response_time": RESPONSE_TIME_OPTIONS,
    "dynamic_definition": DYNAMIC_DEFINITION_OPTIONS,
    "color_space": GAMUT_OPTIONS,
    "low_blue_light": LOW_BLUE_LIGHT_OPTIONS,
    "black_stretch": BLACK_STRETCH_OPTIONS,
    "hdmi_rgb_range": HDMI_RGB_RANGE_OPTIONS,
    "gamma": GAMMA_MODE_OPTIONS,
    "gamma_offset": GAMMA_OFFSET_OPTIONS,
    "sound_mode": SOUND_MODE_OPTIONS,
    "audio_output_device": AUDIO_OUTPUT_OPTIONS,
    "light_mode": LIGHT_MODE_OPTIONS,
    "light_color_temp": LIGHT_COLOR_TEMP_OPTIONS,
    "light_color_value": LIGHT_COLOR_OPTIONS,
}

_ALL_PICTURE_MODES = SDR_MODES + HDR_MODES


def field_label(field: str) -> str:
    return FIELD_LABELS.get(field, field)


def format_value(field: str, value) -> str:
    """把 UI 域字段值格式化为界面与日志可读文本。"""
    if value is None:
        return "—"
    if field == "picture_mode":
        try:
            v = int(value)
        except (TypeError, ValueError):
            return str(value)
        if any(v == opt for _, opt in _ALL_PICTURE_MODES):
            return label(_ALL_PICTURE_MODES, v)
        return SCENE_LABELS.get(v, f"模式 {v}")
    if field == "preset_scenario":
        try:
            idx = game_preset_from_mtk(int(value))
        except (TypeError, ValueError):
            idx = None
        return label(GAME_PRESETS, idx) if idx is not None else str(value)
    if field in _OPTION_FIELDS:
        try:
            return label(_OPTION_FIELDS[field], int(value))
        except (TypeError, ValueError):
            return str(value)
    if field in ("mode_320hz", "freesync", "muted", "signal_is_hdr"):
        return ("HDR" if value else "SDR") if field == "signal_is_hdr" else ("开" if value else "关")
    if field == "backlight":
        return f"{value}%"
    if field == "light_illumination":
        try:
            return f"{int(value) + 1}/15"
        except (TypeError, ValueError):
            return str(value)
    if field == "volume":
        return f"{value}%"
    if field == "gamma_offset":
        return str(value)
    if isinstance(value, bool):
        return "开" if value else "关"
    return str(value)


def label(options: Iterable[tuple[str, int]], value: int | None) -> str:
    if value is None:
        return "—"
    for text, v in options:
        if v == value:
            return text
    return f"固件值 ({value})"


def ui_picture_mode(mtk: int) -> int:
    return PICTURE_MODE_MTK_TO_UI.get(mtk, mtk)


def is_hdr_mode(mode: int | None) -> bool:
    return mode in HDR_PICTURE_MODES


def is_game_mode(mode: int | None) -> bool:
    return mode in GAME_PICTURE_MODES


def freesync_jni_key(source: int | None) -> str:
    return "g_video__dp_adaptive_sync" if source in DISPLAY_PORT_FAMILY else "g_video__freesync_switch"


def freesync_enable_value(source: int | None) -> int:
    return 1 if source in DISPLAY_PORT_FAMILY else 3


def mode320_key(source: int | None) -> str:
    return ("g_fusion_picture__dp_edid_version" if source in DISPLAY_PORT_FAMILY
            else "g_fusion_picture__hdmi_edid_version")


def is_display_port(source: int | None) -> bool:
    return source in DISPLAY_PORT_FAMILY


def is_hdmi(source: int | None) -> bool:
    return source in (INPUT_HDMI1, INPUT_HDMI2)


def mode320_is_on(raw: int | None, source: int | None) -> bool | None:
    if is_hdmi(source):
        if raw in (5, 6):
            return True
        if raw in (1, 3):
            return False
        return None
    if is_display_port(source):
        if raw == 3:
            return True
        if raw == 2:
            return False
    return None


def freesync_is_on(raw: int | None, source: int | None) -> bool | None:
    if is_hdmi(source):
        if raw in (1, 3):
            return True
        if raw in (0, 2):
            return False
        return None
    if is_display_port(source):
        if raw == 1:
            return True
        if raw == 0:
            return False
    return None


def vrr_target(mode320: bool, freesync: bool, source: int | None) -> tuple[int, int] | None:
    """返回 (EDID raw, FreeSync raw)；HDMI 写 FS 会联动 EDID，故按组合下发。"""
    if is_hdmi(source):
        return {
            (False, False): (1, 0), (False, True): (3, 1),
            (True, False): (5, 0), (True, True): (5, 3),
        }[(mode320, freesync)]
    if is_display_port(source):
        return {
            (False, False): (2, 0), (False, True): (2, 1),
            (True, False): (3, 0), (True, True): (3, 1),
        }[(mode320, freesync)]
    return None


# ── 推荐配置（一键套用） ──────────────────────────────────────────────
RECOMMENDED_CONFIGS = [
    {
        "key": "standard",
        "name": "标准",
        "icon": "☀",
        "subtitle": "日常办公 · 色彩准确 · 柔和护眼",
        "values": {
            "picture_mode": 2, "backlight": 65, "contrast": 50,
            "color_temp": 1, "local_dimming": 0, "response_time": 1,
            "low_blue_light": 0, "light_mode": 4,
            "mode_320hz": False, "freesync": False,
        },
    },
    {
        "key": "movie",
        "name": "电影",
        "icon": "☾",
        "subtitle": "暗室观影 · 暖色调 · 氛围灯同步",
        "values": {
            "picture_mode": 3, "backlight": 35, "contrast": 50,
            "color_temp": 2, "local_dimming": 1, "response_time": 1,
            "low_blue_light": 0, "light_mode": 0,
            "light_illumination": 5, "light_color_temp": 0,
            "mode_320hz": False, "freesync": False,
        },
    },
    {
        "key": "game",
        "name": "游戏",
        "icon": "◈",
        "subtitle": "竞技响应 · 高对比 · 320Hz + FreeSync",
        "values": {
            "picture_mode": 4, "backlight": 80, "contrast": 50,
            "color_temp": 1, "local_dimming": 3, "response_time": 2,
            "low_blue_light": 0, "light_mode": 2,
            "light_illumination": 8, "light_color_value": 0,
            "mode_320hz": True, "freesync": True,
        },
    },
]
