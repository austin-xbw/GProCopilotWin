"""Windows 版设计系统：对齐 Mac 版 AppColors / AppBackgroundView / GlassCard 视觉。

关键：窗口背景不透明自绘（不使用 WA_TranslucentBackground），
彻底避免 Windows DWM 透明合成导致的黑条、残影与页面叠加。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from PyQt6.QtCore import Qt, QRectF
from PyQt6.QtGui import QColor, QPainter, QRadialGradient

DWMWA_SYSTEMBACKDROP_TYPE = 38
DWMWA_USE_IMMERSIVE_DARK_MODE = 20
BACKDROP_MICA = 2

_dwmapi = ctypes.windll.dwmapi


def _set_dwm_attr(hwnd: int, attr: int, value: int) -> None:
    val = wintypes.DWORD(value)
    _dwmapi.DwmSetWindowAttribute(
        wintypes.HWND(hwnd), attr, ctypes.byref(val), ctypes.sizeof(val)
    )


def apply_window_backdrop(window, dark: bool | None = None) -> None:
    """只同步标题栏深浅色与圆角材质，不开启透明窗口。"""
    try:
        hwnd = int(window.winId())
        if dark is None:
            dark = is_system_dark()
        _set_dwm_attr(hwnd, DWMWA_USE_IMMERSIVE_DARK_MODE, 1 if dark else 0)
        _set_dwm_attr(hwnd, DWMWA_SYSTEMBACKDROP_TYPE, BACKDROP_MICA)
        # 显式关闭透明背景：Qt 自行绘制完整底色，消除合成残影
        window.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, False)
        window.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, False)
    except Exception:
        pass


def is_system_dark() -> bool:
    try:
        import winreg
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        )
        val, _ = winreg.QueryValueEx(key, "AppsUseLightTheme")
        winreg.CloseKey(key)
        return val == 0
    except Exception:
        return False


PALETTE = {
    "light": {
        "base": "#EDF1F8",
        "top_glow": "#D6E7FF",
        "bottom_glow": "#A4D0FF",
        "sidebar": "#E8EDF6",
        "card": "#FFFFFF",
        "card_hero": "#FFFFFF",
        "inner": "#F4F6FA",
        "panel_shell": "#F1F4F9",
        "panel_inner": "#FFFFFF",
        "panel_border": "#E4E9F2",
        "pill_track": "#E8ECF3",
        "pill_active": "#FFFFFF",
        "tile": "#E1EFFF",
        "border": "#E2E8F2",
        "subtle": "#E9EEF5",
        "control": "#F0F3F8",
        "control_hover": "#E4EAF4",
        "text": "#17202E",
        "sub": "#5B6679",
        "muted": "#8B96A9",
        "accent": "#0B7CFF",
        "accent_hover": "#2B8EFF",
        "accent_pressed": "#0063D6",
        "accent_text": "#FFFFFF",
        "selection": "#DCEBFF",
        "ok": "#1FAE72",
        "warn": "#D98B1F",
        "err": "#E04B4B",
        "err_soft": "#FCECEC",
        "err_pressed": "#C43C3C",
        "info": "#0B7CFF",
        "track": "#E2E8F1",
        "shadow": "rgba(20, 40, 80, 0.06)",
    },
    "dark": {
        "base": "#12161F",
        "top_glow": "#18294A",
        "bottom_glow": "#0D2D5C",
        "sidebar": "#181C26",
        "card": "#202531",
        "card_hero": "#232936",
        "inner": "#272D3A",
        "panel_shell": "#242934",
        "panel_inner": "#2E3441",
        "panel_border": "#3A4252",
        "pill_track": "#262C37",
        "pill_active": "#3B4354",
        "tile": "#1E3152",
        "border": "#2C3342",
        "subtle": "#2A3140",
        "control": "#29303D",
        "control_hover": "#333B4C",
        "text": "#F2F5FA",
        "sub": "#A8B2C4",
        "muted": "#768196",
        "accent": "#3B8CFF",
        "accent_hover": "#58A1FF",
        "accent_pressed": "#2B79EB",
        "accent_text": "#FFFFFF",
        "selection": "#223A61",
        "ok": "#3ACD85",
        "warn": "#F2B755",
        "err": "#FF6E6E",
        "err_soft": "#3A2529",
        "err_pressed": "#E25C5C",
        "info": "#3B8CFF",
        "track": "#394150",
        "shadow": "rgba(0, 0, 0, 0.35)",
    },
}


def palette(dark: bool) -> dict[str, str]:
    return PALETTE["dark" if dark else "light"]


def paint_app_background(widget, painter: QPainter, dark: bool) -> None:
    """绘制冷蓝色相径向光晕的深浅主题背景。"""
    c = palette(dark)
    rect = widget.rect()
    painter.fillRect(rect, QColor(c["base"]))

    top = QRadialGradient(QRectF(rect).topLeft(), max(rect.width(), rect.height()) * 0.95)
    top.setColorAt(0.0, QColor(c["top_glow"]))
    top_color = QColor(c["top_glow"])
    top_color.setAlpha(0)
    top.setColorAt(1.0, top_color)
    painter.fillRect(rect, top)

    bottom = QRadialGradient(QRectF(rect).bottomRight(), max(rect.width(), rect.height()) * 0.85)
    bottom.setColorAt(0.0, QColor(c["bottom_glow"]))
    bottom_color = QColor(c["bottom_glow"])
    bottom_color.setAlpha(0)
    bottom.setColorAt(1.0, bottom_color)
    painter.fillRect(rect, bottom)


def build_qss(dark: bool) -> str:
    c = palette(dark)
    return f"""
    QWidget {{
        color: {c['text']};
        font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif;
        font-size: 13px;
        selection-background-color: {c['selection']};
    }}
    QFrame#Sidebar {{
        background: {c['sidebar']};
        border: none;
        border-right: 1px solid {c['border']};
    }}
    QLabel#SideSection {{
        color: {c['muted']};
        font-size: 11px;
        font-weight: 600;
        padding: 0 10px;
    }}
    QLabel#BrandTitle {{
        color: {c['text']};
        font-size: 13px;
        font-weight: 700;
    }}
    QFrame#SideFooter {{
        background: transparent;
        border: none;
        border-top: 1px solid {c['border']};
        border-radius: 0;
    }}
    QFrame#SideStatusArea {{
        background: transparent;
        border: none;
        border-radius: 8px;
    }}
    QFrame#SideStatusArea:hover {{
        background: {c['control']};
    }}
    QLabel#SideStatus {{
        font-size: 12px;
        font-weight: 600;
    }}
    QLabel#SideCaption {{
        color: {c['muted']};
        font-size: 11px;
    }}
    QFrame#Card {{
        background: {c['card']};
        border: 1px solid {c['border']};
        border-radius: 16px;
    }}
    QFrame#CardHero {{
        background: {c['card_hero']};
        border: 1px solid {c['border']};
        border-radius: 16px;
    }}
    QFrame#InnerCard {{
        background: {c['inner']};
        border: 1px solid transparent;
        border-radius: 12px;
    }}
    QFrame#SelectableRow {{
        background: {c['inner']};
        border: 1px solid transparent;
        border-radius: 12px;
    }}
    QFrame#SelectableRow:hover {{
        border-color: {c['accent']};
    }}
    QFrame#SelectableRowActive {{
        background: {c['selection']};
        border: 1px solid {c['accent']};
        border-radius: 12px;
    }}
    QFrame#Preview {{
        border-radius: 14px;
        border: 1px solid {c['border']};
    }}
    QFrame#Divider {{
        background: {c['subtle']};
        max-height: 1px;
        min-height: 1px;
        border: none;
    }}
    QFrame#VDivider {{
        background: {c['subtle']};
        max-width: 1px;
        min-width: 1px;
        border: none;
    }}

    QLabel#PageTitle {{ color: {c['text']}; font-size: 22px; font-weight: 700; }}
    QLabel#PageSubtitle {{ color: {c['muted']}; font-size: 11px; }}
    QLabel#SectionLabel {{ color: {c['muted']}; font-size: 11px; font-weight: 600; }}
    QLabel#CardTitle {{ color: {c['text']}; font-size: 14px; font-weight: 600; }}
    QLabel#CardSubtitle {{ color: {c['muted']}; font-size: 11px; font-weight: 500; }}
    QLabel#ControlLabel {{ color: {c['text']}; font-size: 13px; }}
    QLabel#ControlValue {{ color: {c['sub']}; font-size: 12px; font-weight: 600; }}
    QLabel#Helper {{ color: {c['muted']}; font-size: 11px; }}
    QLabel#Ok {{ color: {c['ok']}; font-weight: 600; }}
    QLabel#Warn {{ color: {c['warn']}; font-weight: 600; }}
    QLabel#Err {{ color: {c['err']}; font-weight: 600; }}
    QLabel#Info {{ color: {c['info']}; font-weight: 600; }}
    QLabel#Link {{ color: {c['accent']}; }}

    QPushButton {{
        background: {c['control']};
        border: 1px solid transparent;
        border-radius: 9px;
        padding: 5px 12px;
        min-height: 20px;
        color: {c['text']};
        font-size: 12px;
        icon-size: 14px;
    }}
    QPushButton:hover {{ background: {c['control_hover']}; }}
    QPushButton:pressed {{ background: {c['selection']}; }}
    QPushButton:focus {{ outline: none; }}
    QPushButton#Primary {{
        background: {c['accent']};
        color: {c['accent_text']};
        border: 1px solid {c['accent']};
        font-weight: 600;
        padding: 6px 14px;
    }}
    QPushButton#Primary:hover {{
        background: {c['accent_hover']};
        border-color: {c['accent_hover']};
    }}
    QPushButton#Primary:pressed {{
        background: {c['accent_pressed']};
        border-color: {c['accent_pressed']};
    }}
    QPushButton#Primary:disabled {{
        background: {c['control']};
        border-color: {c['subtle']};
        color: {c['muted']};
    }}
    QPushButton#Danger {{
        background: {c['err']};
        color: #FFFFFF;
        border: none;
        border-radius: 9px;
        padding: 6px 14px;
        font-weight: 600;
    }}
    QPushButton#Danger:hover {{ background: {c['err_pressed']}; }}
    QPushButton#Danger:pressed {{ background: {c['err_pressed']}; }}
    QPushButton#DangerLink {{
        background: transparent;
        border: none;
        padding: 3px 8px;
        color: {c['err']};
        font-size: 12px;
    }}
    QPushButton#DangerLink:hover {{ background: {c['err_soft']}; }}
    QPushButton#DangerLink:pressed {{ background: {c['err_soft']}; }}
    QPushButton#DangerGhost {{
        background: transparent;
        border: 1px solid {c['border']};
        color: {c['err']};
        border-radius: 9px;
        padding: 5px 12px;
    }}
    QPushButton#DangerGhost:hover {{
        background: {c['err_soft']};
        border-color: {c['err']};
    }}
    QPushButton#DangerGhost:pressed {{ background: {c['err_soft']}; }}
    QPushButton#Nav {{
        background: transparent;
        border: none;
        border-radius: 8px;
        text-align: left;
        padding: 7px 10px;
        font-size: 13px;
        color: {c['sub']};
        icon-size: 16px;
    }}
    QPushButton#Nav:hover {{ background: {c['control']}; color: {c['text']}; }}
    QPushButton#Nav:pressed {{ background: {c['control_hover']}; }}
    QPushButton#Nav:checked {{
        background: {c['selection']};
        color: {c['accent']};
        font-weight: 600;
    }}
    QPushButton#Nav:disabled {{ color: {c['muted']}; }}
    QPushButton#SideIcon {{
        background: transparent;
        border: none;
        border-radius: 7px;
        padding: 0;
        min-height: 0;
        icon-size: 15px;
    }}
    QPushButton#SideIcon:hover {{ background: {c['control_hover']}; }}
    QPushButton#SideIcon:pressed {{ background: {c['selection']}; }}
    QPushButton#Segment {{
        background: {c['control']};
        border: 1px solid transparent;
        border-radius: 12px;
        padding: 7px 12px;
        min-height: 20px;
        color: {c['text']};
        font-size: 12px;
        font-weight: 500;
        icon-size: 15px;
    }}
    QPushButton#Segment:hover {{ background: {c['control_hover']}; }}
    QPushButton#Segment:pressed {{ background: {c['selection']}; }}
    QPushButton#Segment:checked {{
        background: {c['accent']};
        color: {c['accent_text']};
        border-color: {c['accent']};
        font-weight: 600;
    }}
    QPushButton#Segment:checked:hover {{ background: {c['accent_hover']}; border-color: {c['accent_hover']}; }}
    QPushButton#Segment:checked:pressed {{ background: {c['accent_pressed']}; border-color: {c['accent_pressed']}; }}
    QPushButton#Segment:disabled {{
        background: {c['subtle']};
        border-color: {c['subtle']};
        color: {c['muted']};
    }}
    QPushButton#Chip:disabled, QPushButton#DangerGhost:disabled {{
        background: {c['subtle']};
        border-color: {c['subtle']};
        color: {c['muted']};
    }}
    QPushButton#Chip {{
        background: {c['control']};
        border: 1px solid transparent;
        border-radius: 11px;
        padding: 6px 12px;
        min-height: 16px;
        font-size: 12px;
        icon-size: 14px;
    }}
    QPushButton#Chip:hover {{ background: {c['control_hover']}; }}
    QPushButton#Chip:pressed {{ background: {c['selection']}; }}
    QPushButton#Chip:checked {{
        background: {c['accent']};
        border-color: {c['accent']};
        color: {c['accent_text']};
        font-weight: 600;
    }}
    QPushButton#Link {{
        background: transparent;
        border: none;
        padding: 4px 8px;
        color: {c['accent']};
        font-size: 12px;
        font-weight: 500;
    }}
    QPushButton#Link:hover {{ background: {c['selection']}; }}
    QPushButton#Link:pressed {{ background: {c['selection']}; }}

    QComboBox, QLineEdit, QTimeEdit, QSpinBox {{
        background: {c['control']};
        border: 1px solid transparent;
        border-radius: 8px;
        padding: 4px 10px;
        min-height: 24px;
        font-size: 12px;
        selection-background-color: {c['selection']};
        selection-color: {c['text']};
    }}
    QComboBox:hover, QLineEdit:hover, QTimeEdit:hover, QSpinBox:hover {{
        background: {c['control_hover']};
    }}
    QComboBox {{ padding-right: 26px; }}
    QComboBox:focus, QLineEdit:focus, QTimeEdit:focus, QSpinBox:focus {{
        border-color: {c['accent']};
        background: {c['control']};
    }}
    QComboBox::drop-down {{ border: none; width: 24px; }}
    QComboBox::down-arrow {{ width: 0; height: 0; image: none; }}
    QComboBox QAbstractItemView {{
        background: {c['card']};
        color: {c['text']};
        border: 1px solid {c['border']};
        outline: 0;
        padding: 4px;
        selection-background-color: {c['selection']};
        selection-color: {c['text']};
    }}
    QComboBox QAbstractItemView::item {{
        min-height: 26px;
        padding: 3px 8px;
        border-radius: 6px;
    }}
    QComboBox:disabled, QLineEdit:disabled, QTimeEdit:disabled, QSpinBox:disabled {{
        background: {c['subtle']};
        border-color: {c['subtle']};
        color: {c['muted']};
    }}
    /* ── 胶囊步进器（ControlSpin） ─────────────────────────────────── */
    QFrame#Stepper {{
        background: {c['control']};
        border: 1px solid transparent;
        border-radius: 17px;
    }}
    QFrame#Stepper[focused="true"] {{
        border-color: {c['accent']};
    }}
    QFrame#Stepper:disabled {{
        background: {c['subtle']};
    }}
    QPushButton#StepperBtn {{
        background: transparent;
        border: none;
        border-radius: 15px;
        padding: 0;
        min-height: 0;
        min-width: 0;
        color: {c['sub']};
        font-family: "Segoe UI", sans-serif;
        font-size: 16px;
        font-weight: 600;
    }}
    QPushButton#StepperBtn:hover {{
        background: {c['control_hover']};
        color: {c['text']};
    }}
    QPushButton#StepperBtn:pressed {{
        background: {c['selection']};
        color: {c['accent']};
    }}
    QPushButton#StepperBtn:disabled {{
        background: transparent;
        color: {c['muted']};
    }}
    QSpinBox#StepperSpin {{
        background: transparent;
        border: none;
        border-radius: 0;
        padding: 0;
        min-height: 0;
        color: {c['text']};
        font-size: 13px;
        font-weight: 600;
        selection-background-color: {c['accent']};
        selection-color: {c['accent_text']};
    }}
    QSpinBox#StepperSpin:hover, QSpinBox#StepperSpin:focus {{
        background: transparent;
        border: none;
    }}
    QSpinBox#StepperSpin:disabled {{
        background: transparent;
        color: {c['muted']};
    }}
    QPushButton:disabled {{
        background: {c['subtle']};
        border-color: {c['subtle']};
        color: {c['muted']};
    }}
    QLabel#ControlLabel:disabled, QLabel#ControlValue:disabled, QCheckBox:disabled {{
        color: {c['muted']};
    }}

    QSlider::groove:horizontal {{
        height: 6px; background: {c['track']}; border-radius: 3px;
    }}
    QSlider::sub-page:horizontal {{ background: {c['accent']}; border-radius: 3px; }}
    QSlider::handle:horizontal {{
        width: 16px; height: 16px; margin: -5px 0;
        background: #FFFFFF; border: 1px solid {c['border']}; border-radius: 8px;
    }}
    QSlider::handle:horizontal:hover {{ border: 1px solid {c['accent']}; }}
    QSlider::groove:horizontal:disabled {{ background: {c['subtle']}; }}
    QSlider::sub-page:horizontal:disabled {{ background: {c['muted']}; }}
    QSlider::handle:horizontal:disabled {{
        background: {c['subtle']}; border-color: {c['muted']};
    }}

    QCheckBox {{
        spacing: 8px;
        color: {c['text']};
    }}

    QScrollArea {{ border: none; background: transparent; }}
    QScrollArea > QWidget#PageViewport, QWidget#PageHost, QStackedWidget {{
        background: transparent;
    }}
    QScrollBar:vertical {{
        background: transparent;
        width: 8px;
        margin: 2px 1px 2px 1px;
        border-radius: 4px;
    }}
    QScrollBar::handle:vertical {{
        background: {c['track']};
        border-radius: 4px;
        min-height: 36px;
    }}
    QScrollBar::handle:vertical:hover {{ background: {c['muted']}; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
    QScrollBar:horizontal {{ height: 0; }}
    QFrame#DialogShell {{
        background: {c['card']};
        border: 1px solid {c['border']};
        border-radius: 18px;
    }}
    QFrame#TimelineCard {{
        background: {c['card']};
        border: 1px solid {c['border']};
        border-radius: 16px;
    }}
    QFrame#TimelineCardDark {{
        background: #1B2A40;
        border: 1px solid #263950;
        border-radius: 16px;
    }}
    QLabel#TimelineCardDarkTitle {{ color: #FFFFFF; font-size: 15px; font-weight: 700; }}
    QLabel#TimelineCardDarkSub {{ color: #A8BBD2; font-size: 12px; }}
    QLabel#DialogTitle {{ color: {c['text']}; font-size: 16px; font-weight: 700; }}
    QLabel#DialogField {{ font-size: 13px; font-weight: 600; color: {c['sub']}; }}
    QFrame#DialogIcon {{
        background: {c['tile']};
        border: none;
        border-radius: 9px;
    }}
    QPushButton#DialogClose {{
        background: transparent; border: none; border-radius: 8px;
        padding: 0; min-height: 0; icon-size: 14px;
    }}
    QPushButton#DialogClose:hover {{ background: {c['control']}; }}
    QPushButton#DialogClose:pressed {{ background: {c['selection']}; }}
    QSpinBox::up-button, QSpinBox::down-button,
    QTimeEdit::up-button, QTimeEdit::down-button {{ width: 0; height: 0; border: none; }}
    QTextEdit {{
        background: {c['control']};
        border: 1px solid transparent;
        border-radius: 10px;
    }}
    QMenu {{
        background: {c['card']};
        border: 1px solid {c['border']};
        border-radius: 10px;
        padding: 5px;
    }}
    QMenu::item {{
        padding: 6px 18px 6px 12px;
        border-radius: 6px;
    }}
    QMenu::item:selected {{ background: {c['selection']}; color: {c['text']}; }}
    QMenu::separator {{
        height: 1px; background: {c['subtle']}; margin: 4px 8px;
    }}
    QToolTip {{
        background: {c['card']};
        color: {c['text']};
        border: 1px solid {c['border']};
        border-radius: 6px;
        padding: 5px 8px;
    }}

    /* ── 悬浮球快捷面板（参考 DAILY CONTROL 样图） ─────────────────── */
    QFrame#PanelShell {{
        background: {c['panel_shell']};
        border: 1px solid {c['panel_border']};
        border-radius: 22px;
    }}
    QFrame#PanelCard {{
        background: {c['panel_inner']};
        border: 1px solid transparent;
        border-radius: 14px;
    }}
    QFrame#PanelDivider {{
        background: {c['panel_border']};
        max-height: 1px;
        min-height: 1px;
        border: none;
    }}
    QLabel#PanelTitle {{ color: {c['text']}; font-size: 15px; font-weight: 700; }}
    QLabel#PanelStatus {{ color: {c['sub']}; font-size: 11px; }}
    QLabel#PanelLabel {{ color: {c['text']}; font-size: 13px; font-weight: 600; }}
    QLabel#PanelValue {{ color: {c['sub']}; font-size: 11px; font-weight: 600; }}
    QLabel#PanelRowLabel {{ color: {c['text']}; font-size: 12px; font-weight: 500; }}
    QPushButton#PanelMore {{
        background: transparent; border: none; border-radius: 8px;
        padding: 0; min-height: 0; icon-size: 16px;
    }}
    QPushButton#PanelMore:hover {{ background: {c['control_hover']}; }}
    QPushButton#PanelSegment {{
        background: {c['pill_track']};
        border: 1px solid transparent;
        border-radius: 12px;
        padding: 7px 6px;
        color: {c['text']};
        font-size: 12px;
        font-weight: 500;
        min-height: 20px;
        icon-size: 15px;
    }}
    QPushButton#PanelSegment:hover {{ background: {c['control_hover']}; }}
    QPushButton#PanelSegment:pressed {{ background: {c['selection']}; }}
    QPushButton#PanelSegment:checked {{
        background: {c['accent']};
        border-color: {c['accent']};
        color: #FFFFFF;
        font-weight: 600;
    }}
    QPushButton#PanelSegment:checked:hover {{ background: {c['accent_hover']}; border-color: {c['accent_hover']}; }}
    QPushButton#PanelSegment:checked:pressed {{ background: {c['accent_pressed']}; border-color: {c['accent_pressed']}; }}
    QPushButton#PanelSegment:disabled {{
        background: {c['subtle']};
        color: {c['muted']};
    }}
    QPushButton#PanelPill {{
        background: transparent;
        border: none;
        border-radius: 8px;
        padding: 3px 10px;
        color: {c['sub']};
        font-size: 11px;
        font-weight: 600;
        min-height: 16px;
    }}
    QPushButton#PanelPill:hover {{ color: {c['text']}; }}
    QPushButton#PanelPill:checked {{
        background: {c['pill_active']};
        color: {c['text']};
    }}
    QFrame#PanelPillTrack {{
        background: {c['pill_track']};
        border: none;
        border-radius: 10px;
    }}
    QPushButton#PanelHdrBtn {{
        background: {c['control']};
        border: 1px solid {c['border']};
        border-radius: 12px;
        padding: 6px 14px;
        color: {c['text']};
        font-size: 12px;
        font-weight: 600;
        min-height: 20px;
        icon-size: 14px;
    }}
    QPushButton#PanelHdrBtn:hover {{ border-color: {c['accent']}; }}
    QPushButton#PanelHdrBtn:checked {{
        background: {c['accent']};
        border-color: {c['accent']};
        color: #FFFFFF;
    }}
    QPushButton#PanelHdrBtn:disabled {{
        background: {c['subtle']};
        border-color: transparent;
        color: {c['muted']};
    }}
    QPushButton#PanelSource {{
        background: {c['pill_track']};
        border: 1px solid transparent;
        border-radius: 12px;
        padding: 7px 4px;
        color: {c['text']};
        font-size: 12px;
        font-weight: 500;
        min-height: 20px;
        icon-size: 14px;
    }}
    QPushButton#PanelSource:hover {{ background: {c['control_hover']}; }}
    QPushButton#PanelSource:pressed {{ background: {c['selection']}; }}
    QPushButton#PanelSource:checked {{
        background: {c['accent']};
        border-color: {c['accent']};
        color: #FFFFFF;
        font-weight: 600;
    }}
    QPushButton#PanelSource:checked:hover {{ background: {c['accent_hover']}; border-color: {c['accent_hover']}; }}
    QPushButton#PanelSource:disabled {{
        background: {c['subtle']};
        color: {c['muted']};
    }}
    QPushButton#PanelLink {{
        background: transparent;
        border: none;
        padding: 5px 12px;
        color: {c['sub']};
        font-size: 12px;
        font-weight: 600;
        border-radius: 8px;
        icon-size: 14px;
    }}
    QPushButton#PanelLink:hover {{ background: {c['control_hover']}; color: {c['text']}; }}
    """


# 兼容旧引用
COLORS = {
    "dark": {"text": PALETTE["dark"]["text"], "sub": PALETTE["dark"]["sub"],
             "card": PALETTE["dark"]["card"], "border": PALETTE["dark"]["border"],
             "accent": PALETTE["dark"]["accent"]},
    "light": {"text": PALETTE["light"]["text"], "sub": PALETTE["light"]["sub"],
              "card": PALETTE["light"]["card"], "border": PALETTE["light"]["border"],
              "accent": PALETTE["light"]["accent"]},
}


def current_palette() -> dict:
    """按当前应用主题偏好返回配色。"""
    from core.credentials import load_settings

    mode = load_settings().get("theme", "system")
    dark = mode == "dark" or (mode == "system" and is_system_dark())
    return palette(dark)


def apply_mica(window, dark: bool | None = None, backdrop: int = BACKDROP_MICA) -> None:
    """别名：只同步标题栏深浅色，不启用窗口透明。"""
    apply_window_backdrop(window, dark)
