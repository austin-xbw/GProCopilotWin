"""统一线条图标：全部用 QPainter 在 24×24 网格自绘，避免各平台字体符号粗细不一。

- draw_icon(painter, name, color)：在已缩放到 24×24 的画布上绘制
- make_icon(name, color, size, active_color, active_name)：生成带选中态的多分辨率 QIcon
- IconLabel：直接嵌入布局的小图标控件（浮窗滑杆、对话框标题等）
"""

from __future__ import annotations

import math

from PyQt6.QtCore import QPointF, QRectF, QSize, Qt
from PyQt6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen, QPixmap, QPolygonF
from PyQt6.QtWidgets import QWidget


def _pen(color: str, width: float = 1.8) -> QPen:
    pen = QPen(QColor(color), width)
    pen.setCapStyle(Qt.PenCapStyle.RoundCap)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return pen


def _stroke(p: QPainter, color: str, width: float = 1.8) -> None:
    p.setPen(_pen(color, width))
    p.setBrush(Qt.BrushStyle.NoBrush)


# 输入源取值（core.catalog.INPUT_HDMI1/HDMI2/DP/USBC）→ 端口图标名
SOURCE_ICON_NAMES = {23: "hdmi", 24: "hdmi", 29: "dp", 30: "usbc"}


def source_icon_name(value: int) -> str:
    """信号源数值 → 端口图标名：HDMI / DP / USB-C 各有独立形状。"""
    return SOURCE_ICON_NAMES.get(value, "port")


def draw_icon(p: QPainter, name: str, color: str) -> None:
    """在 24×24 逻辑画布上绘制名为 name 的图标。"""
    p.save()
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    _stroke(p, color)
    if name == "overview":
        for x, y in ((3.5, 3.5), (13.6, 3.5), (3.5, 13.6), (13.6, 13.6)):
            p.drawRoundedRect(QRectF(x, y, 6.9, 6.9), 2.0, 2.0)
    elif name == "picture":
        for y, kx in ((6.0, 8.5), (12.0, 15.5), (18.0, 7.5)):
            p.drawLine(QPointF(4.0, y), QPointF(kx - 2.7, y))
            p.drawLine(QPointF(kx + 2.7, y), QPointF(20.0, y))
            p.drawEllipse(QPointF(kx, y), 2.1, 2.1)
    elif name == "audio":
        path = QPainterPath()
        path.moveTo(3.6, 9.4)
        path.lineTo(7.2, 9.4)
        path.lineTo(11.4, 5.9)
        path.lineTo(11.4, 18.1)
        path.lineTo(7.2, 14.6)
        path.lineTo(3.6, 14.6)
        path.closeSubpath()
        p.drawPath(path)
        p.drawArc(QRectF(12.2, 8.4, 5.4, 7.2), -55 * 16, 110 * 16)
        p.drawArc(QRectF(13.6, 5.4, 9.4, 13.2), -50 * 16, 100 * 16)
    elif name == "game":
        p.drawRoundedRect(QRectF(2.6, 7.6, 18.8, 10.8), 5.2, 5.2)
        p.drawLine(QPointF(7.2, 11.1), QPointF(7.2, 14.9))
        p.drawLine(QPointF(5.3, 13.0), QPointF(9.1, 13.0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        p.drawEllipse(QPointF(15.6, 11.4), 1.15, 1.15)
        p.drawEllipse(QPointF(17.8, 13.6), 1.15, 1.15)
    elif name == "light":
        p.drawEllipse(QPointF(12.0, 12.0), 4.0, 4.0)
        for i in range(8):
            a = math.radians(i * 45)
            p.drawLine(
                QPointF(12 + math.cos(a) * 6.6, 12 - math.sin(a) * 6.6),
                QPointF(12 + math.cos(a) * 9.2, 12 - math.sin(a) * 9.2),
            )
    elif name == "automation":
        p.drawEllipse(QPointF(12.0, 12.0), 8.4, 8.4)
        path = QPainterPath()
        path.moveTo(12.0, 7.0)
        path.lineTo(12.0, 12.2)
        path.lineTo(15.6, 14.2)
        p.drawPath(path)
    elif name == "settings":
        p.setPen(_pen(color, 2.7))
        for i in range(8):
            a = math.radians(i * 45 + 22.5)
            p.drawLine(
                QPointF(12 + math.cos(a) * 6.2, 12 - math.sin(a) * 6.2),
                QPointF(12 + math.cos(a) * 8.8, 12 - math.sin(a) * 8.8),
            )
        _stroke(p, color, 1.8)
        p.drawEllipse(QPointF(12.0, 12.0), 5.9, 5.9)
        p.drawEllipse(QPointF(12.0, 12.0), 2.1, 2.1)
    elif name == "pip":
        p.drawRoundedRect(QRectF(3.0, 4.5, 18.0, 15.0), 3.2, 3.2)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        p.drawRoundedRect(QRectF(11.6, 11.2, 7.4, 5.6), 1.6, 1.6)
    elif name in ("refresh", "reset"):
        rect = QRectF(4.8, 4.8, 14.4, 14.4)
        path = QPainterPath()
        path.arcMoveTo(rect, -20)
        path.arcTo(rect, -20, -268)
        p.drawPath(path)
        tip = path.currentPosition()
        p.drawLine(tip, QPointF(tip.x() - 3.6, tip.y() - 2.1))
        p.drawLine(tip, QPointF(tip.x() - 0.9, tip.y() - 3.9))
    elif name == "search":
        p.drawEllipse(QPointF(10.8, 10.8), 6.4, 6.4)
        p.drawLine(QPointF(15.5, 15.5), QPointF(20.2, 20.2))
    elif name == "edit":
        path = QPainterPath()
        path.moveTo(4.2, 19.8)
        path.lineTo(5.0, 15.8)
        path.lineTo(15.8, 5.0)
        path.lineTo(19.0, 8.2)
        path.lineTo(8.2, 19.0)
        path.closeSubpath()
        p.drawPath(path)
        p.drawLine(QPointF(13.6, 7.2), QPointF(16.8, 10.4))
    elif name == "trash":
        p.drawLine(QPointF(4.0, 7.0), QPointF(20.0, 7.0))
        p.drawLine(QPointF(9.5, 7.0), QPointF(9.5, 4.6))
        p.drawLine(QPointF(9.5, 4.6), QPointF(14.5, 4.6))
        p.drawLine(QPointF(14.5, 4.6), QPointF(14.5, 7.0))
        p.drawLine(QPointF(6.3, 7.0), QPointF(7.2, 19.4))
        p.drawLine(QPointF(17.7, 7.0), QPointF(16.8, 19.4))
        p.drawLine(QPointF(7.2, 19.4), QPointF(16.8, 19.4))
        p.drawLine(QPointF(10.3, 10.5), QPointF(10.6, 16.0))
        p.drawLine(QPointF(13.7, 10.5), QPointF(13.4, 16.0))
    elif name == "export":
        p.drawLine(QPointF(4.2, 13.6), QPointF(4.2, 19.2))
        p.drawLine(QPointF(4.2, 19.2), QPointF(19.8, 19.2))
        p.drawLine(QPointF(19.8, 19.2), QPointF(19.8, 13.6))
        p.drawLine(QPointF(12.0, 4.2), QPointF(12.0, 15.0))
        p.drawLine(QPointF(7.8, 8.4), QPointF(12.0, 4.2))
        p.drawLine(QPointF(16.2, 8.4), QPointF(12.0, 4.2))
    elif name == "import":
        p.drawLine(QPointF(4.2, 13.6), QPointF(4.2, 19.2))
        p.drawLine(QPointF(4.2, 19.2), QPointF(19.8, 19.2))
        p.drawLine(QPointF(19.8, 19.2), QPointF(19.8, 13.6))
        p.drawLine(QPointF(12.0, 4.2), QPointF(12.0, 15.0))
        p.drawLine(QPointF(7.8, 10.8), QPointF(12.0, 15.0))
        p.drawLine(QPointF(16.2, 10.8), QPointF(12.0, 15.0))
    elif name == "plus":
        p.drawLine(QPointF(12.0, 5.2), QPointF(12.0, 18.8))
        p.drawLine(QPointF(5.2, 12.0), QPointF(18.8, 12.0))
    elif name == "monitor":
        p.drawRoundedRect(QRectF(2.8, 4.6, 18.4, 12.2), 2.6, 2.6)
        p.drawLine(QPointF(12.0, 16.8), QPointF(12.0, 20.0))
        p.drawLine(QPointF(8.2, 20.2), QPointF(15.8, 20.2))
    elif name == "laptop":
        p.drawRoundedRect(QRectF(4.6, 5.2, 14.8, 10.2), 2.2, 2.2)
        p.drawLine(QPointF(2.4, 18.8), QPointF(21.6, 18.8))
    elif name == "play":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        p.drawPolygon(QPolygonF([QPointF(8.0, 5.4), QPointF(18.6, 12.0), QPointF(8.0, 18.6)]))
    elif name == "sparkle":
        path = QPainterPath()
        path.moveTo(12.0, 2.8)
        path.cubicTo(12.7, 8.0, 16.0, 11.3, 21.2, 12.0)
        path.cubicTo(16.0, 12.7, 12.7, 16.0, 12.0, 21.2)
        path.cubicTo(11.3, 16.0, 8.0, 12.7, 2.8, 12.0)
        path.cubicTo(8.0, 11.3, 11.3, 8.0, 12.0, 2.8)
        path.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        p.drawPath(path)
    elif name == "more":
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        for x in (6.0, 12.0, 18.0):
            p.drawEllipse(QPointF(x, 12.0), 1.6, 1.6)
    elif name == "close":
        p.drawLine(QPointF(6.5, 6.5), QPointF(17.5, 17.5))
        p.drawLine(QPointF(17.5, 6.5), QPointF(6.5, 17.5))
    elif name == "check":
        path = QPainterPath()
        path.moveTo(4.6, 12.6)
        path.lineTo(9.8, 17.6)
        path.lineTo(19.4, 6.8)
        p.drawPath(path)
    elif name == "chevron-down":
        path = QPainterPath()
        path.moveTo(6.4, 9.2)
        path.lineTo(12.0, 14.8)
        path.lineTo(17.6, 9.2)
        p.drawPath(path)
    elif name == "sun":
        p.drawEllipse(QPointF(12.0, 12.0), 3.7, 3.7)
        for i in range(8):
            a = math.radians(i * 45)
            p.drawLine(
                QPointF(12 + math.cos(a) * 6.4, 12 - math.sin(a) * 6.4),
                QPointF(12 + math.cos(a) * 8.8, 12 - math.sin(a) * 8.8),
            )
    elif name == "contrast":
        p.drawEllipse(QPointF(12.0, 12.0), 8.0, 8.0)
        path = QPainterPath()
        path.moveTo(12.0, 4.0)
        path.arcTo(QRectF(4.0, 4.0, 16.0, 16.0), 90, -180)
        path.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        p.drawPath(path)
    elif name == "hdmi":
        # HDMI 接口：上宽下窄的梯形外壳 + 内部触点横线
        path = QPainterPath()
        path.moveTo(3.6, 6.4)
        path.lineTo(20.4, 6.4)
        path.lineTo(18.4, 17.4)
        path.lineTo(5.6, 17.4)
        path.closeSubpath()
        p.drawPath(path)
        p.setPen(_pen(color, 2.4))
        p.drawLine(QPointF(8.8, 12.2), QPointF(15.2, 12.2))
    elif name == "dp":
        # DisplayPort 接口：右上角切角的矩形 + 内部触点横线
        path = QPainterPath()
        path.moveTo(4.4, 6.6)
        path.lineTo(14.6, 6.6)
        path.lineTo(20.8, 10.4)
        path.lineTo(20.8, 17.4)
        path.lineTo(3.2, 17.4)
        path.lineTo(3.2, 7.8)
        path.closeSubpath()
        p.drawPath(path)
        p.setPen(_pen(color, 2.4))
        p.drawLine(QPointF(8.6, 12.2), QPointF(15.4, 12.2))
    elif name == "usbc":
        # USB-C 接口：跑道形轮廓 + 内部触点横线
        p.drawRoundedRect(QRectF(2.6, 7.0, 18.8, 10.0), 5.0, 5.0)
        p.setPen(_pen(color, 2.4))
        p.drawLine(QPointF(8.8, 12.0), QPointF(15.2, 12.0))
    elif name == "port":
        p.drawRoundedRect(QRectF(3.0, 7.0, 18.0, 9.2), 2.2, 2.2)
        p.drawLine(QPointF(7.4, 10.4), QPointF(16.6, 10.4))
        p.drawLine(QPointF(9.2, 16.2), QPointF(9.2, 18.6))
        p.drawLine(QPointF(14.8, 16.2), QPointF(14.8, 18.6))
    elif name == "target":
        p.drawEllipse(QPointF(12.0, 12.0), 7.2, 7.2)
        p.drawEllipse(QPointF(12.0, 12.0), 2.2, 2.2)
        p.drawLine(QPointF(12.0, 2.8), QPointF(12.0, 7.2))
        p.drawLine(QPointF(12.0, 16.8), QPointF(12.0, 21.2))
        p.drawLine(QPointF(2.8, 12.0), QPointF(7.2, 12.0))
        p.drawLine(QPointF(16.8, 12.0), QPointF(21.2, 12.0))
    elif name == "zap":
        path = QPainterPath()
        path.moveTo(13.4, 2.6)
        path.lineTo(5.6, 13.4)
        path.lineTo(11.2, 13.4)
        path.lineTo(10.4, 21.4)
        path.lineTo(18.4, 10.2)
        path.lineTo(12.8, 10.2)
        path.closeSubpath()
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(color))
        p.drawPath(path)
    elif name == "sliders":
        for y, kx in ((6.4, 9.2), (12.0, 15.6), (17.6, 7.4)):
            p.drawLine(QPointF(3.6, y), QPointF(kx - 2.6, y))
            p.drawLine(QPointF(kx + 2.6, y), QPointF(20.4, y))
            p.drawEllipse(QPointF(kx, y), 2.2, 2.2)
    p.restore()


def icon_pixmap(name: str, color: str, size: int = 16, dpr: float = 2.0) -> QPixmap:
    px = QPixmap(int(round(size * dpr)), int(round(size * dpr)))
    px.setDevicePixelRatio(dpr)
    px.fill(Qt.GlobalColor.transparent)
    p = QPainter(px)
    p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
    p.scale(size / 24.0, size / 24.0)
    draw_icon(p, name, color)
    p.end()
    return px


def make_icon(name: str, color: str, size: int = 16,
              active_color: str | None = None, active_name: str | None = None) -> QIcon:
    """生成带普通 / 选中（On）两态颜色的 QIcon。"""
    ic = QIcon()
    ac = active_color or color
    an = active_name or name
    ic.addPixmap(icon_pixmap(name, color, size), QIcon.Mode.Normal, QIcon.State.Off)
    ic.addPixmap(icon_pixmap(an, ac, size), QIcon.Mode.Normal, QIcon.State.On)
    ic.addPixmap(icon_pixmap(name, color, size), QIcon.Mode.Active, QIcon.State.Off)
    ic.addPixmap(icon_pixmap(an, ac, size), QIcon.Mode.Active, QIcon.State.On)
    ic.addPixmap(icon_pixmap(name, color, size), QIcon.Mode.Selected, QIcon.State.Off)
    ic.addPixmap(icon_pixmap(an, ac, size), QIcon.Mode.Selected, QIcon.State.On)
    return ic


class IconLabel(QWidget):
    """固定尺寸的自绘图标，用于按钮之外的图标位（浮窗滑杆、对话框图标等）。"""

    def __init__(self, name: str, color: str = "#8B96A8", size: int = 16, parent=None):
        super().__init__(parent)
        self._name = name
        self._color = color
        self._size = size
        self.setFixedSize(QSize(size, size))
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_color(self, color: str) -> None:
        if color != self._color:
            self._color = color
            self.update()

    def set_icon(self, name: str) -> None:
        if name != self._name:
            self._name = name
            self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.scale(self._size / 24.0, self._size / 24.0)
        draw_icon(p, self._name, self._color)
        p.end()
