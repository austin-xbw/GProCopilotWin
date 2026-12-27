"""AI 推荐设置：本地场景语义解析 + 整组画质方案推荐。

输入自然语言场景（如「晚上关灯看 HDR 电影」「白天写代码」「CS2 竞技」），
解析用途 / 时段 / 偏好，生成一套可直接下发的显示器配置与可读推荐理由。
纯本地规则引擎，不依赖网络或 Qt，可独立单测。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Optional

from . import catalog as C


@dataclass
class Recommendation:
    scene: str                              # 规范化场景名，如「夜晚观影」
    summary: str                            # 一行摘要
    values: dict[str, Any]                  # 与该显示器控制管线一致的 UI 域参数
    reasons: list[str] = field(default_factory=list)
    matched: list[str] = field(default_factory=list)
    is_hdr: bool = False
    raw_text: str = ""
    mismatch: Optional[str] = None              # 不支持自动切域时，场景与当前信号冲突
    needs_hdr_switch: bool = False              # 套用前需要切换 Windows HDR 开关
    advice: list[str] = field(default_factory=list)  # 针对场景与本机的使用建议

    def as_config(self) -> dict[str, Any]:
        return {"key": "ai", "name": self.scene, "subtitle": self.summary,
                "values": self.values}

    def chips(self) -> list[tuple[str, str]]:
        """返回用于界面展示的 (名称, 人类可读值) 列表。"""
        v = self.values
        out: list[tuple[str, str]] = []
        if v.get("picture_mode") is not None:
            out.append(("画面模式", C.label(C.SDR_MODES + C.HDR_MODES, v["picture_mode"])))
        if v.get("backlight") is not None:
            out.append(("背光", f"{v['backlight']}%"))
        if v.get("contrast") is not None:
            out.append(("对比度", str(v["contrast"])))
        if v.get("color_temp") is not None:
            out.append(("色温", C.label(C.COLOR_TEMP_OPTIONS, v["color_temp"])))
        if v.get("local_dimming") is not None:
            out.append(("精密控光", C.label(C.LOCAL_DIMMING_OPTIONS, v["local_dimming"])))
        if v.get("hdr_tone_mapping") is not None:
            out.append(("HDR 色调映射",
                        C.label(C.HDR_TONE_OPTIONS, v["hdr_tone_mapping"])))
        if v.get("response_time") is not None:
            out.append(("响应时间", C.label(C.RESPONSE_TIME_OPTIONS, v["response_time"])))
        if v.get("low_blue_light") is not None:
            out.append(("低蓝光", C.label(C.LOW_BLUE_LIGHT_OPTIONS, v["low_blue_light"])))
        if v.get("color_space") is not None:
            out.append(("色域", C.label(C.GAMUT_OPTIONS, v["color_space"])))
        if v.get("mode_320hz") is not None or v.get("freesync") is not None:
            flags = []
            if v.get("mode_320hz"):
                flags.append("320Hz")
            if v.get("freesync"):
                flags.append("FreeSync")
            out.append(("竞技", " + ".join(flags) if flags else "关"))
        if v.get("light_mode") is not None:
            out.append(("氛围灯", C.label(C.LIGHT_MODE_OPTIONS, v["light_mode"])))
        return out


# ── 关键词与场景知识库 ────────────────────────────────────────────────
_PURPOSES: list[tuple[str, tuple[str, ...]]] = [
    ("game_fps", ("fps", "射击", "竞技", "电竞", "电竞级", "csgo", "cs2", "cs", "valorant",
                  "瓦罗兰特", "无畏契约", "吃鸡", "绝地求生", "pubg", "apex", "cod",
                  "使命召唤", "彩虹六号", "r6", "守望先锋", "overwatch", "高刷", "排位",
                  "360hz", "320hz", "240hz")),
    ("game_rpg", ("rpg", "单机", "3a", "3A", "黑神话", "赛博朋克", "原神", "魔兽", "老头环",
                  "艾尔登", "巫师", "开放世界", "剧情", "沉浸")),
    ("game_moba", ("moba", "lol", "英雄联盟", "dota", "dota2", "王者荣耀", "王者", "rts",
                   "即时战略", "星际", "帝国时代")),
    ("movie", ("电影", "观影", "看片", "追剧", "影院", "蓝光", "剧集", "番剧", "movie",
               "film", "cinema", "netflix", "动画", "纪录片")),
    ("design", ("设计", "修图", "调色", "剪辑", "创作", "摄影", "达芬奇", "photoshop",
                "lightroom", "premiere", "渲染", "绘图", "ps", "ae", "建模")),
    ("reading", ("阅读", "看书", "小说", "文字", "文档阅读", "电子书")),
    ("office", ("办公", "文档", "代码", "编程", "写代码", "工作", "学习", "网页", "浏览器",
                "表格", "excel", "word", "ppt", "会议", "日常", "上网")),
]
_NIGHT_WORDS = ("晚上", "夜晚", "夜间", "夜里", "深夜", "睡前", "关灯", "暗室", "昏暗",
                "night", "dark")
_DAY_WORDS = ("白天", "日间", "上午", "下午", "早晨", "早上", "中午", "阳光", "天亮",
              "day", "daytime")
_EYECARE_WORDS = ("护眼", "不刺眼", "舒适", "养眼", "柔和", "眼睛", "疲劳", "久看")
_HDR_WORDS = ("hdr", "高动态", "杜比", "dolby")
_SDR_WORDS = ("sdr", "标准动态")

_PURPOSE_LABEL = {
    "game_fps": "竞技射击",
    "game_rpg": "RPG 沉浸",
    "game_moba": "MOBA 竞技",
    "movie": "观影",
    "design": "设计创作",
    "reading": "护眼阅读",
    "office": "办公日用",
}


def _hits(text: str, words: tuple[str, ...]) -> list[str]:
    low = text.lower()
    return [w for w in words if w and w.lower() in low]


def _detect_purpose(text: str) -> tuple[str, list[str]]:
    """按命中权重选择用途：更具体的长词得分更高，避免「电影」误伤游戏等。"""
    best, best_score, best_words = "", 0.0, []
    for purpose, words in _PURPOSES:
        hits = _hits(text, words)
        if not hits:
            continue
        score = sum(len(h) for h in hits)
        if score > best_score:
            best, best_score, best_words = purpose, score, hits
    return best, best_words


def _base_values(purpose: str, night: bool) -> dict[str, Any]:
    """各用途的基准参数（UI 域，SDR 画面模式值；HDR 信号域在 recommend() 内映射）。"""
    if purpose == "game_fps":
        return {
            "picture_mode": 4, "backlight": 80, "contrast": 55,
            "color_temp": 1, "local_dimming": 1, "response_time": 2,
            "low_blue_light": 0, "color_space": 6,
            "mode_320hz": True, "freesync": True,
            "light_mode": 2, "light_illumination": 8, "light_color_value": 0,
        }
    if purpose == "game_rpg":
        return {
            "picture_mode": 4, "backlight": 75, "contrast": 55,
            "color_temp": 1, "local_dimming": 3, "response_time": 2,
            "low_blue_light": 0, "color_space": 6,
            "mode_320hz": False, "freesync": True,
            "light_mode": 2, "light_illumination": 7, "light_color_value": 4,
        }
    if purpose == "game_moba":
        return {
            "picture_mode": 4, "backlight": 80, "contrast": 55,
            "color_temp": 1, "local_dimming": 1, "response_time": 2,
            "low_blue_light": 0, "color_space": 6,
            "mode_320hz": True, "freesync": True,
            "light_mode": 2, "light_illumination": 7, "light_color_value": 0,
        }
    if purpose == "movie":
        return {
            "picture_mode": 3, "backlight": 35 if night else 55, "contrast": 50,
            "color_temp": 2, "local_dimming": 3, "response_time": 1,
            "low_blue_light": 0, "color_space": 6,
            "mode_320hz": False, "freesync": False,
            "light_mode": 0, "light_illumination": 5, "light_color_temp": 0,
        }
    if purpose == "design":
        return {
            "picture_mode": 2, "backlight": 50, "contrast": 50,
            "color_temp": 1, "local_dimming": 0, "response_time": 1,
            "low_blue_light": 0, "color_space": 3,
            "mode_320hz": False, "freesync": False, "light_mode": 4,
        }
    if purpose == "reading":
        return {
            "picture_mode": 2, "backlight": 45 if not night else 32,
            "contrast": 45, "color_temp": 2, "local_dimming": 0,
            "response_time": 1, "low_blue_light": 2, "color_space": 3,
            "mode_320hz": False, "freesync": False, "light_mode": 4,
        }
    # office / 默认均衡
    return {
        "picture_mode": 2, "backlight": 65 if not night else 48,
        "contrast": 50, "color_temp": 1 if not night else 2,
        "local_dimming": 0, "response_time": 1,
        "low_blue_light": 1 if not night else 2, "color_space": 0,
        "mode_320hz": False, "freesync": False, "light_mode": 4,
    }


def _scene_name(purpose: str, night: bool, eyecare: bool) -> str:
    if purpose == "office":
        base = "夜间办公" if night else "白天办公"
    elif purpose == "movie":
        base = "夜晚观影" if night else "白天观影"
    elif purpose == "design":
        base = "夜间创作" if night else "设计创作"
    elif purpose == "reading":
        base = "睡前阅读" if night else "护眼阅读"
    elif purpose == "game_fps":
        base = "夜间竞技" if night else "竞技射击"
    elif purpose == "game_rpg":
        base = "夜间沉浸" if night else "RPG 沉浸"
    elif purpose == "game_moba":
        base = "夜间排位" if night else "MOBA 竞技"
    else:
        base = "均衡日用"
    if eyecare and not night and purpose in ("office", "reading"):
        base += " · 护眼"
    return base


_HDR_PURPOSES = {"movie", "game_rpg"}
_SDR_PURPOSES = {"game_fps", "game_moba", "office", "design", "reading"}


def _semantic_hdr(purpose: str, hdr_words: list[str],
                  sdr_words: list[str]) -> bool:
    """场景语义期望的信号域：显式 HDR/SDR 优先，其次按用途判断。"""
    if hdr_words and not sdr_words:
        return True
    if sdr_words and not hdr_words:
        return False
    if hdr_words and sdr_words:
        return True
    if purpose in _HDR_PURPOSES:
        return True
    return False


def recommend(scene_text: str, is_hdr: bool = False,
              now_hour: Optional[int] = None,
              auto_hdr: bool = False) -> Recommendation:
    """根据场景描述生成推荐配置。

    - scene_text: 用户输入的自然语言场景（可空，空则给均衡方案）
    - is_hdr: 当前输入信号是否为 HDR，决定画面模式落在哪个信号域
    - now_hour: 未描述时段时的默认小时（用于判断白天/夜晚）
    - auto_hdr: True 表示支持联动切换 Windows HDR：影视/RPG/显式 HDR 场景
      目标为 HDR，办公/竞技/设计/显式 SDR 场景目标为 SDR，套用时再自动切域；
      False 时沿用旧逻辑，仅按当前信号域映射并在跨域时给出 mismatch。
    """
    text = (scene_text or "").strip()
    purpose, purpose_hits = _detect_purpose(text)
    night_hits = _hits(text, _NIGHT_WORDS)
    day_hits = _hits(text, _DAY_WORDS)
    eyecare = bool(_hits(text, _EYECARE_WORDS))
    hdr_words = _hits(text, _HDR_WORDS)
    sdr_words = _hits(text, _SDR_WORDS)

    night = bool(night_hits) and not day_hits
    if not night_hits and not day_hits and now_hour is not None:
        night = now_hour >= 19 or now_hour < 6

    # 未命中用途 → 均衡方案
    if not purpose:
        purpose = "office"
        purpose_hits = []

    values = _base_values(purpose, night)
    reasons: list[str] = []
    matched: list[str] = []

    if purpose_hits:
        matched.append(f"用途：{_PURPOSE_LABEL[purpose]}（{'、'.join(purpose_hits[:3])}）")
        reasons.append(f"识别为「{_PURPOSE_LABEL[purpose]}」场景，按该场景的响应、控光与色彩取向生成参数")
    if night_hits:
        matched.append("时段：夜间")
    elif day_hits:
        matched.append("时段：白天")

    # 夜间/护眼的偏移（只改有意义的项）
    if night and purpose in ("office", "reading", "design", "game_rpg", "game_moba"):
        values["color_temp"] = 2
        values["backlight"] = max(25, int(values["backlight"]) - 8)
        values["low_blue_light"] = min(3, int(values.get("low_blue_light", 0)) + 1)
        reasons.append("夜间使用：背光下调、色温暖色、低蓝光上调，减少暗环境刺眼")
    if eyecare:
        values["low_blue_light"] = min(3, int(values.get("low_blue_light", 0)) + 1)
        values["color_temp"] = 2
        values["contrast"] = max(40, int(values.get("contrast", 50)) - 5)
        reasons.append("命中护眼偏好：低蓝光与暖色温提升，对比度略降")
        matched.append("偏好：护眼")

    # HDR 信号域映射
    mode = int(values["picture_mode"])
    semantic_hdr = _semantic_hdr(purpose, hdr_words, sdr_words)
    target_hdr = semantic_hdr if auto_hdr else bool(is_hdr)
    needs_switch = bool(auto_hdr and target_hdr != bool(is_hdr))
    if target_hdr and not C.is_hdr_mode(mode):
        mapped = C.SDR_TO_HDR_MODE.get(mode)
        if mapped is not None:
            values["picture_mode"] = mapped
            reasons.append(
                f"目标为 HDR 信号域，画面模式落到「{C.label(C.SDR_MODES + C.HDR_MODES, mapped)}」")
    elif not target_hdr and C.is_hdr_mode(mode):
        values["picture_mode"] = {v: k for k, v in C.SDR_TO_HDR_MODE.items()}.get(mode, mode)

    mismatch: Optional[str] = None
    if auto_hdr:
        if hdr_words:
            matched.append("提及 HDR")
        elif sdr_words:
            matched.append("提及 SDR")
        if needs_switch:
            reasons.append(
                f"套用时将自动{'开启' if target_hdr else '关闭'} Windows HDR，"
                f"回读显示器信号域为 {'HDR' if target_hdr else 'SDR'} 后再写入画面模式")
    else:
        if hdr_words and not is_hdr:
            mismatch = ("当前信号为 SDR，无法生成 HDR 画面模式预设；"
                        "请先在 Windows 显示设置中开启 HDR 后重新生成")
            matched.append("提及 HDR")
            reasons.append("当前信号为 SDR：HDR 画面模式需先在 Windows 显示设置中开启 HDR 后再套用")
        elif sdr_words and is_hdr:
            mismatch = ("当前信号为 HDR，无法生成 SDR 画面模式预设；"
                        "请先在 Windows 显示设置中关闭 HDR 后重新生成")
            matched.append("提及 SDR")
            reasons.append("当前信号为 HDR：SDR 画面模式需先在 Windows 显示设置中关闭 HDR 后再套用")

    if target_hdr:
        if purpose == "movie":
            values["hdr_tone_mapping"] = 1      # 层次：保留电影高光细节
        elif purpose == "game_rpg":
            values["hdr_tone_mapping"] = 0      # HGiG：按 PQ 参考曲线，不重复映射

    # 说明画面模式含义
    mode_label = C.label(C.SDR_MODES + C.HDR_MODES, values["picture_mode"])
    reasons.append(
        f"画面模式「{mode_label}」将匹配目标信号域，避免跨 HDR/SDR 写入被固件拒绝"
    )

    # ── 针对本机（Redmi G Pro 27U 2026：1152 分区 Mini LED / HDR1000 / 4K160+FHD320）的建议 ──
    advice: list[str] = []
    if target_hdr:
        advice.append(
            "HDR 只适合 HDR 影视与 3A/RPG 等内容；回到桌面办公、网页、竞技或 SDR 视频时应关闭 Windows HDR"
            + ("（本程序切到 SDR 预设/任务时会自动关闭）" if auto_hdr else "（请手动关闭）"))
        if needs_switch:
            advice.append(
                "套用时会先把 Windows HDR 切为开启并回读显示器信号域为 HDR，再写入画面模式；"
                "切换过程屏幕会短暂黑屏/重协商，属正常现象")
        advice.append(
            "首次使用建议运行 Windows「HDR 校准」并按面板实测设置峰值亮度（约 1000–1600 nits）；"
            "杜比视界在 PC 的 DP 接口上通常只按 HDR10 输出，HDMI 兼容设备体验更完整")
        if purpose == "movie":
            advice.append(
                "电影取向：HDR 电影 + 色调映射「层次」+ 精密控光「高」+ 4K 144/160Hz 10bit；"
                "夜间可看但避免长时间最高亮度，桌面 UI 发灰时请全屏播放")
        elif purpose == "game_rpg":
            advice.append(
                "3A/RPG 取向：HDR 游戏 + HGiG（配合 HDR 校准）+ FreeSync + 精密控光「高」；"
                "Mini LED 在 HDR+VRR 下若亮度闪烁，可把精密控光降到「中」或把刷新率上限设为 120/144Hz")
        advice.append(
            "本机 1152 分区在暗室看字幕/鼠标等小面积高光会有光晕；对光晕敏感可把精密控光降到「中」，"
            "不要选「HDR 艳丽」以免过饱和")
    else:
        if purpose in ("game_fps", "game_moba"):
            advice.append(
                "竞技场景保持 SDR、关闭 Windows HDR：320Hz 为 FHD 1080P 竞技模式，"
                "HDR 在该模式下通常不可用或增加处理延迟；精密控光设为低/关，响应时间「快速」")
            advice.append(
                "不建议对竞技游戏开 Auto HDR；若觉得画面偏暗可把背光提到 80–90，而不是开 HDR")
        elif purpose == "design":
            advice.append(
                "修图/调色/剪辑保持 SDR：Windows HDR 会改变 SDR 内容的亮度映射，影响色彩判断；"
                "网页/一般修图用 sRGB，视频调色可用 DCI-P3，精密控光关闭")
            advice.append(
                "本机 99% DCI-P3/99% AdobeRGB 适合创作，但请避免在 HDR 桌面模式下校色")
        elif purpose == "reading":
            advice.append(
                "阅读/长文档保持 SDR + 低背光 + 低蓝光 + 暖色温，避免 HDR 高亮与分区控光在文字周围的光晕")
            advice.append(
                "夜间建议把背光降到 30 左右；Mini LED 在暗室对白底黑字会产生光晕，精密控光请关闭")
        else:
            advice.append(
                "办公/网页/代码/表格保持 SDR：HDR 下 SDR 白场会发灰或变暗，"
                "Mini LED 分区控光还会在文字、鼠标周围产生光晕")
            advice.append(
                "日常使用建议 sRGB、精密控光关闭、背光 20–40；只有打开 HDR 电影/游戏时才切到 HDR，"
                "不用时关闭 Windows HDR 更省电")
        if purpose == "movie":
            advice.append(
                "当前 Windows 输出为 SDR，若想体验 HDR 电影/游戏，请开启 Windows HDR"
                "（或打开显示页的「自动切换 HDR」）后重新生成")
        if is_hdr:
            advice.append(
                "当前 Windows HDR 仍开启但本场景更适合 SDR：请关闭 Windows HDR，"
                "或在显示页打开「预设与定时任务自动切换 HDR」")
        advice.append(
            "本机为 1152 分区 Mini LED：SDR 下把精密控光关闭或调低，可明显减少文字与鼠标周围的光晕")
    if values.get("mode_320hz") and values.get("freesync"):
        reasons.append("竞技取向：开启 320Hz + FreeSync，响应时间设为快速")
    elif values.get("freesync"):
        reasons.append("开启 FreeSync，兼顾画面流畅与稳定")
    else:
        reasons.append("关闭 320Hz / FreeSync，优先色彩稳定与观感")

    if not matched:
        matched.append("通用均衡")
        reasons.insert(0, "未识别到明确场景，给出日常均衡配置")

    if not purpose_hits and not eyecare and not night_hits and not day_hits:
        scene = "均衡日用"
    else:
        scene = _scene_name(purpose, night, eyecare)
    summary = " · ".join(f"{k} {v}" for k, v in _summary_parts(values, purpose))

    return Recommendation(
        scene=scene,
        summary=summary,
        values=values,
        reasons=reasons,
        matched=matched,
        is_hdr=target_hdr,
        raw_text=text,
        mismatch=mismatch,
        needs_hdr_switch=needs_switch,
        advice=advice,
    )


def _summary_parts(values: dict[str, Any], purpose: str) -> list[tuple[str, str]]:
    ref = Recommendation(scene="", summary="", values=values)
    wanted = ("画面模式", "背光", "色温")
    out = [(k, v) for k, v in ref.chips() if k in wanted]
    return out
