"""通用 UI 组件：按 Mac 版 DesignSystem/Components 逐项对齐。

- Card / CardHero：圆角毛玻璃视觉卡片（不透明实色底，避免合成残影）
- ControlSlider：标题 + 数值一行，滑杆独占一行
- ControlPicker / ControlToggle：左标题、右固定宽控件
- SegmentedPicker / OptionButtonRow：等宽分段按钮
- StatusPill / Banner / PageHeader / PairRow
"""

from __future__ import annotations

import time
from typing import Callable, Iterable, Optional

# 用户刚操作过的控件，在保护期内忽略来自设备的旧状态回写，避免拖动时数值回弹
LOCAL_WRITE_PROTECT_SEC = 1.2


def _touch(w: QWidget) -> None:
    w._touched_at = time.monotonic()


def _protected(w: QWidget) -> bool:
    return time.monotonic() - getattr(w, "_touched_at", 0.0) < LOCAL_WRITE_PROTECT_SEC

from PyQt6.QtCore import (
    QEasingCurve, QEvent, QPointF, QRectF, QSize, Qt, QVariantAnimation, pyqtSignal,
)
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QSlider,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)


def _mix(a: QColor, b: QColor, t: float) -> QColor:
    t = max(0.0, min(1.0, t))
    return QColor(
        int(round(a.red() + (b.red() - a.red()) * t)),
        int(round(a.green() + (b.green() - a.green()) * t)),
        int(round(a.blue() + (b.blue() - a.blue()) * t)),
        int(round(a.alpha() + (b.alpha() - a.alpha()) * t)),
    )


_CARD_ICON_RULES: list[tuple[tuple[str, ...], str]] = [
    (("亮度与音量",), "sun"),
    (("显示模式",), "picture"),
    (("标准设置",), "sliders"),
    (("色彩设置", "色彩"), "picture"),
    (("画面优化", "清晰度"), "sparkle"),
    (("信号源",), "port"),
    (("快捷设置",), "zap"),
    (("AI 推荐",), "sparkle"),
    (("场景预设", "预设详情"), "picture"),
    (("模式",), "monitor"),
    (("亮暗与控光",), "contrast"),
    (("基础音频", "音效增强", "均衡器", "声音"), "audio"),
    (("游戏子模式", "游戏"), "game"),
    (("准星",), "target"),
    (("竞技显示",), "zap"),
    (("屏幕辅助",), "overview"),
    (("炫彩灯", "氛围灯", "预览"), "light"),
    (("今日时间线", "定时任务", "自动化"), "automation"),
    (("显示器与连接", "设备"), "monitor"),
    (("外观与启动",), "sparkle"),
    (("运行日志",), "automation"),
    (("配置备份",), "export"),
    (("对比度",), "contrast"),
]


def card_icon_name(title: str) -> str:
    for keys, name in _CARD_ICON_RULES:
        if any(k in title for k in keys):
            return name
    return "sliders"


class CardIcon(QWidget):
    """卡片标题前的小图标块（浅色底 + 强调色线条图标，参考样图卡片标题）。"""

    def __init__(self, name: str, size: int = 22, parent=None):
        super().__init__(parent)
        self._name = name
        self._size = size
        self.setFixedSize(size, size)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_icon(self, name: str) -> None:
        self._name = name
        self.update()

    def paintEvent(self, _event) -> None:
        from .icons import draw_icon
        from .theme import current_palette

        c = current_palette()
        s = self._size
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(c["tile"]))
        p.drawRoundedRect(QRectF(0, 0, s, s), 6.5, 6.5)
        p.save()
        p.translate((s - 14.0) / 2.0, (s - 14.0) / 2.0)
        p.scale(14.0 / 24.0, 14.0 / 24.0)
        draw_icon(p, self._name, c["accent"])
        p.restore()
        p.end()


class Card(QFrame):
    """Mac GlassCard：标题图标 + 标题 + 可选副标题 + 右侧动作 + 内容区。"""

    def __init__(self, title: str = "", subtitle: str = "", hero: bool = False,
                 extra: Optional[QWidget] = None, parent=None,
                 icon: Optional[str] = None):
        super().__init__(parent)
        self.setObjectName("CardHero" if hero else "Card")
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(16, 14, 16, 14)
        self.body.setSpacing(10)
        if title:
            row = QHBoxLayout()
            row.setSpacing(8)
            self.icon_tile = CardIcon(icon or card_icon_name(title), 22)
            row.addWidget(self.icon_tile, 0, Qt.AlignmentFlag.AlignVCenter)
            self.title_label = QLabel(title)
            self.title_label.setObjectName("CardTitle")
            row.addWidget(self.title_label, 0, Qt.AlignmentFlag.AlignVCenter)
            if subtitle:
                s = QLabel(subtitle)
                s.setObjectName("CardSubtitle")
                row.addWidget(s, 0, Qt.AlignmentFlag.AlignVCenter)
            row.addStretch(1)
            if extra is not None:
                row.addWidget(extra, 0, Qt.AlignmentFlag.AlignVCenter)
            self.body.addLayout(row)
            self.header_row = row
        self._finalized = False

    def finalize(self) -> None:
        """所有内容添加完成后调用：把剩余高度吸收到卡片底部，内容靠上对齐。"""
        if not self._finalized:
            self.body.addStretch(1)
            self._finalized = True

    def add(self, w: QWidget) -> QWidget:
        self.body.addWidget(w)
        return w

    def add_layout(self, lay) -> None:
        self.body.addLayout(lay)


def Divider() -> QFrame:
    f = QFrame()
    f.setObjectName("Divider")
    return f


def VDivider() -> QFrame:
    f = QFrame()
    f.setObjectName("VDivider")
    return f


def SectionLabel(text: str) -> QLabel:
    l = QLabel(text)
    l.setObjectName("SectionLabel")
    return l


def Helper(text: str) -> QLabel:
    l = QLabel(text)
    l.setObjectName("Helper")
    l.setWordWrap(True)
    return l


class StatusPill(QFrame):
    """带状态圆点的胶囊标签。"""

    def __init__(self, text: str, level: str = "neutral", parent=None):
        super().__init__(parent)
        self.setObjectName("InnerCard")
        lay = QHBoxLayout(self)
        lay.setContentsMargins(10, 3, 10, 3)
        lay.setSpacing(7)
        self.dot = QLabel("●")
        lay.addWidget(self.dot)
        self.text_label = QLabel(text)
        self.text_label.setObjectName("ControlLabel")
        lay.addWidget(self.text_label)
        self.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Maximum)
        self.set_level(level)

    def set_level(self, level: str) -> None:
        self.dot.setObjectName({"ok": "Ok", "warn": "Warn", "err": "Err",
                                "info": "Info", "neutral": "Helper"}.get(level, "Helper"))

    def set_text(self, text: str) -> None:
        self.text_label.setText(text)

    def setText(self, text: str) -> None:  # 兼容 QLabel 风格调用
        self.text_label.setText(text)

    def set_status(self, text: str, level: str = "neutral") -> None:
        self.set_level(level)
        self.setText(text)


class Banner(QFrame):
    def __init__(self, title: str, message: str = "", level: str = "warn", parent=None):
        super().__init__(parent)
        self.setObjectName("InnerCard")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(4)
        t = QLabel(title)
        t.setObjectName({"warn": "Warn", "err": "Err", "info": "Link", "ok": "Ok"}.get(level, "Warn"))
        t.setStyleSheet("font-weight:600;")
        self.title_label = t
        lay.addWidget(t)
        if message:
            lay.addWidget(Helper(message))


class PageHeader(QWidget):
    def __init__(self, title: str, subtitle: str = "", extra: Optional[QWidget] = None,
                 parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(16)
        left = QVBoxLayout()
        left.setSpacing(3)
        t = QLabel(title)
        t.setObjectName("PageTitle")
        left.addWidget(t)
        if subtitle:
            s = QLabel(subtitle)
            s.setObjectName("PageSubtitle")
            left.addWidget(s)
        lay.addLayout(left)
        lay.addStretch(1)
        if extra is not None:
            lay.addWidget(extra, 0, Qt.AlignmentFlag.AlignTop)


class ControlSlider(QWidget):
    """Mac ControlSlider：上方「标题 + 数值」，下方滑杆。"""

    valueChanged = pyqtSignal(int)
    commitRequested = pyqtSignal(int)

    def __init__(self, title: str, minimum: int, maximum: int, value: int = 0,
                 unit: str = "%", formatter: Optional[Callable[[int], str]] = None,
                 parent=None):
        super().__init__(parent)
        self.minimum, self.maximum = minimum, maximum
        self.unit, self.formatter = unit, formatter
        self._updating = False
        self._dragging = False
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        top = QHBoxLayout()
        top.setSpacing(8)
        t = QLabel(title)
        t.setObjectName("ControlLabel")
        self.title_label = t
        top.addWidget(t)
        top.addStretch(1)
        self.value_label = QLabel(self._fmt(value))
        self.value_label.setObjectName("ControlValue")
        self.value_label.setMinimumWidth(56)
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        top.addWidget(self.value_label)
        lay.addLayout(top)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(minimum, maximum)
        self.slider.setValue(value)
        self.slider.setTracking(True)
        lay.addWidget(self.slider)
        self.slider.valueChanged.connect(self._on_change)
        self.slider.sliderPressed.connect(lambda: setattr(self, "_dragging", True))
        self.slider.sliderReleased.connect(self._on_release)

    def _fmt(self, val: int) -> str:
        if self.formatter:
            return self.formatter(val)
        return f"{val}{self.unit}"

    def _on_change(self, val: int) -> None:
        self.value_label.setText(self._fmt(val))
        if not self._updating:
            _touch(self)
            self.valueChanged.emit(val)

    def _on_release(self) -> None:
        self._dragging = False
        if not self._updating:
            _touch(self)
            self.commitRequested.emit(self.slider.value())

    def set_value(self, val: int | None) -> None:
        if val is None or self._dragging or _protected(self):
            return
        val = max(self.minimum, min(self.maximum, int(val)))
        self._updating = True
        self.slider.setValue(val)
        self.value_label.setText(self._fmt(val))
        self._updating = False

    def setEnabled(self, enabled: bool) -> None:
        super().setEnabled(enabled)
        self.title_label.setEnabled(enabled)
        self.value_label.setEnabled(enabled)
        self.slider.setEnabled(enabled)


class StyledComboBox(QComboBox):
    """自绘右侧 V 形箭头的下拉框（无图片资源依赖，深浅色同步）。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMaxVisibleItems(14)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        from .theme import current_palette

        c = current_palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        pen = QPen(QColor(c["sub"] if self.isEnabled() else c["muted"]), 1.6)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        cx = self.width() - 15.0
        cy = self.height() / 2.0
        p.drawLine(QPointF(cx - 4.0, cy - 2.0), QPointF(cx, cy + 2.1))
        p.drawLine(QPointF(cx, cy + 2.1), QPointF(cx + 4.0, cy - 2.0))
        p.end()


class ToggleSwitch(QCheckBox):
    """iOS 风格开关：自绘轨道 + 滑块，点击时 140ms OutCubic 滑动，程序同步直接到位。"""

    def __init__(self, text: str = "", parent=None):
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._track_w, self._track_h = 38, 22
        self._offset = 1.0 if self.isChecked() else 0.0
        self._prog = False
        self._by_mouse = False
        self._anim = QVariantAnimation(self)
        self._anim.setDuration(140)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim.valueChanged.connect(self._on_anim)
        self.toggled.connect(self._on_toggled)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        if not text:
            self.setFixedSize(self._track_w, self._track_h)

    def sizeHint(self) -> QSize:
        if self.text():
            return QSize(
                self._track_w + 8 + self.fontMetrics().horizontalAdvance(self.text()) + 2,
                max(self._track_h, self.fontMetrics().height()),
            )
        return QSize(self._track_w, self._track_h)

    def minimumSizeHint(self) -> QSize:
        return self.sizeHint()

    def setChecked(self, checked: bool) -> None:  # noqa: N802 - Qt 命名
        self._prog = True
        try:
            super().setChecked(checked)
        finally:
            self._prog = False
        self._snap()

    def _snap(self) -> None:
        self._anim.stop()
        self._offset = 1.0 if self.isChecked() else 0.0
        self.update()

    def mousePressEvent(self, event) -> None:  # noqa: N802
        self._by_mouse = True
        super().mousePressEvent(event)

    def keyPressEvent(self, event) -> None:  # noqa: N802
        self._by_mouse = False
        super().keyPressEvent(event)

    def _on_toggled(self, checked: bool) -> None:
        if self._prog:
            return
        target = 1.0 if checked else 0.0
        # 键盘触发的切换不做滑动动画；仅可见时的鼠标点击保留 140ms 过渡
        if not self.isVisible() or not self._by_mouse:
            self._anim.stop()
            self._offset = target
            self.update()
            return
        self._anim.stop()
        self._anim.setStartValue(float(self._offset))
        self._anim.setEndValue(target)
        self._anim.start()

    def _on_anim(self, value) -> None:
        self._offset = float(value)
        self.update()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._snap()

    def hitButton(self, pos) -> bool:  # noqa: N802
        return self.rect().contains(pos)

    def paintEvent(self, _event) -> None:  # noqa: N802
        from .theme import current_palette

        c = current_palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        w, h = self._track_w, self._track_h
        y = (self.height() - h) / 2.0
        t = max(0.0, min(1.0, float(self._offset)))
        track_off = QColor(c["track"])
        track_on = QColor(c["accent"])
        if not self.isEnabled():
            disabled_on = QColor(c["accent"])
            disabled_on.setAlpha(110)
            col = _mix(QColor(c["subtle"]), disabled_on, t)
            knob = QColor(c["muted"])
        else:
            col = _mix(track_off, track_on, t)
            knob = QColor("#FFFFFF")
            if self.underMouse():
                col = col.darker(104)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(col)
        p.drawRoundedRect(QRectF(0.5, y + 0.5, w - 1, h - 1), (h - 1) / 2, (h - 1) / 2)
        d = h - 4
        kx = 2 + (w - 4 - d) * t
        p.setBrush(QColor(0, 0, 0, 34))
        p.drawEllipse(QRectF(kx, y + 3.2, d, d))
        p.setBrush(knob)
        p.drawEllipse(QRectF(kx, y + 2, d, d))
        if self.hasFocus():
            p.setPen(QPen(QColor(c["accent"]), 1.2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(QRectF(0.5, y + 0.5, w - 1, h - 1), (h - 1) / 2, (h - 1) / 2)
        if self.text():
            p.setPen(QColor(c["text"] if self.isEnabled() else c["muted"]))
            tx = w + 8
            p.drawText(QRectF(tx, 0, max(0, self.width() - tx), self.height()),
                       Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text())
        p.end()


class StatusDot(QWidget):
    """状态圆点：固定 12×12 区域中绘制 8px 圆点，颜色可动态更新。"""

    def __init__(self, color: str = "#8B96A8", size: int = 8, parent=None):
        super().__init__(parent)
        self._color = QColor(color)
        self._dot = size
        self.setFixedSize(size + 4, size + 4)

    def set_color(self, color: str) -> None:
        self._color = QColor(color)
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(self._color)
        p.drawEllipse(QRectF(2, 2, self._dot, self._dot))
        p.end()


class ElidedLabel(QLabel):
    """超出宽度自动省略号截断的标签，完整文案放在 tooltip。"""

    def __init__(self, text: str = "", parent=None):
        super().__init__(parent)
        self._full = ""
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.setText(text)

    def setText(self, text: str) -> None:  # noqa: N802
        self._full = text or ""
        self.setToolTip(self._full)
        self._apply_elide()

    def full_text(self) -> str:
        return self._full

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._apply_elide()

    def changeEvent(self, event) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.FontChange:
            self._apply_elide()

    def _apply_elide(self) -> None:
        width = max(10, self.width())
        elided = self.fontMetrics().elidedText(
            self._full, Qt.TextElideMode.ElideRight, width)
        super().setText(elided)


class ControlPicker(QWidget):
    """Mac ControlPicker：左侧标题，右侧固定宽下拉（自动保证最长选项不被截断）。"""

    currentChanged = pyqtSignal(object)

    def __init__(self, title: str, options: Iterable[tuple[str, int]],
                 value: int | None = None, width: int = 146, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        t = QLabel(title)
        t.setObjectName("ControlLabel")
        self.title_label = t
        lay.addWidget(t, 1)
        self.combo = StyledComboBox()
        self.options = list(options)
        for text, val in self.options:
            self.combo.addItem(text, val)
        fm = self.combo.fontMetrics()
        # QSS 字号在建页时尚未 polish，这里同时用字符估算兜底，避免中文选项被截断
        need = max(
            [fm.horizontalAdvance(text) + 64 for text, _ in self.options]
            + [sum(15 if ord(ch) > 127 else 8 for ch in text) + 72
               for text, _ in self.options]
            + [126]
        )
        self.combo.setFixedWidth(max(width, need))
        self.combo.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        if value is not None:
            self.set_value(value)
        lay.addWidget(self.combo)
        self.combo.currentIndexChanged.connect(
            lambda _: (_touch(self),
                       self.currentChanged.emit(self.combo.currentData())
                       if self.combo.currentData() is not None else None)
        )

    def set_value(self, val: object) -> None:
        if val is None or _protected(self):
            return
        self.combo.blockSignals(True)
        try:
            idx = self.combo.findData(val)
            if idx >= 0:
                if self.combo.currentIndex() != idx:
                    self.combo.setCurrentIndex(idx)
            else:
                self.combo.addItem(f"固件值 ({val})", val)
                self.combo.setCurrentIndex(self.combo.count() - 1)
        finally:
            self.combo.blockSignals(False)

    def value(self) -> int | None:
        return self.combo.currentData()

    def setEnabled(self, enabled: bool) -> None:
        super().setEnabled(enabled)
        self.title_label.setEnabled(enabled)
        self.combo.setEnabled(enabled)


class ControlSpin(QWidget):
    """Mac 风步进控件：左侧标题（可带副标题），右侧胶囊步进器「− 数值 ＋」，支持直接输入。"""

    valueChanged = pyqtSignal(int)

    def __init__(self, title: str, minimum: int = 0, maximum: int = 1440,
                 value: int = 0, suffix: str = " 分钟", special_zero: str = "",
                 subtitle: str = "", parent=None):
        super().__init__(parent)
        self.minimum, self.maximum = minimum, maximum
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        left = QVBoxLayout()
        left.setSpacing(2)
        t = QLabel(title)
        t.setObjectName("ControlLabel")
        self.title_label = t
        left.addWidget(t)
        if subtitle:
            left.addWidget(Helper(subtitle))
        lay.addLayout(left, 1)

        # 胶囊步进器：− 数值 ＋ 共用一块圆角底，视觉上是一个整体
        self.stepper = QFrame()
        self.stepper.setObjectName("Stepper")
        self.stepper.setFixedHeight(34)
        row = QHBoxLayout(self.stepper)
        row.setContentsMargins(2, 2, 2, 2)
        row.setSpacing(0)
        self.btn_minus = QPushButton("−")
        self.btn_plus = QPushButton("+")
        for b in (self.btn_minus, self.btn_plus):
            b.setObjectName("StepperBtn")
            b.setFixedSize(30, 30)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            b.setAutoRepeat(True)
            b.setAutoRepeatDelay(400)
            b.setAutoRepeatInterval(60)
        self.btn_minus.setToolTip("减少 1 分钟")
        self.btn_plus.setToolTip("增加 1 分钟")
        self.spin = QSpinBox()
        self.spin.setObjectName("StepperSpin")
        self.spin.setRange(minimum, maximum)
        self.spin.setValue(max(minimum, min(maximum, int(value))))
        self.spin.setButtonSymbols(QSpinBox.ButtonSymbols.NoButtons)
        self.spin.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.spin.setFixedWidth(96)
        if suffix:
            self.spin.setSuffix(suffix)
        if special_zero and minimum == 0:
            self.spin.setSpecialValueText(special_zero)
        self.spin.installEventFilter(self)
        row.addWidget(self.btn_minus)
        row.addWidget(self.spin)
        row.addWidget(self.btn_plus)
        lay.addWidget(self.stepper, 0, Qt.AlignmentFlag.AlignVCenter)
        self.spin.valueChanged.connect(self._on_changed)
        self.btn_minus.clicked.connect(lambda: self.spin.setValue(self.spin.value() - 1))
        self.btn_plus.clicked.connect(lambda: self.spin.setValue(self.spin.value() + 1))
        self._sync_buttons()

    def eventFilter(self, obj, event) -> bool:
        # 输入框获得 / 失去焦点时，给整个胶囊切换蓝色描边
        if obj is self.spin and event.type() in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
            focused = event.type() == QEvent.Type.FocusIn
            self.stepper.setProperty("focused", focused)
            self.stepper.style().unpolish(self.stepper)
            self.stepper.style().polish(self.stepper)
        return super().eventFilter(obj, event)

    def _on_changed(self, val: int) -> None:
        self._sync_buttons()
        _touch(self)
        self.valueChanged.emit(val)

    def _sync_buttons(self) -> None:
        v = self.spin.value()
        self.btn_minus.setEnabled(v > self.minimum)
        self.btn_plus.setEnabled(v < self.maximum)

    def value(self) -> int:
        return int(self.spin.value())

    def set_value(self, val: int | None) -> None:
        if val is None:
            return
        v = max(self.minimum, min(self.maximum, int(val)))
        if self.spin.value() == v:
            self._sync_buttons()
            return
        self.spin.blockSignals(True)
        self.spin.setValue(v)
        self.spin.blockSignals(False)
        self._sync_buttons()

    def setEnabled(self, enabled: bool) -> None:
        super().setEnabled(enabled)
        self.title_label.setEnabled(enabled)
        self.spin.setEnabled(enabled)
        self.btn_minus.setEnabled(enabled and self.spin.value() > self.minimum)
        self.btn_plus.setEnabled(enabled and self.spin.value() < self.maximum)


class ControlToggle(QWidget):
    """Mac ControlToggle：左侧标题（可带副标题），右侧开关。"""

    toggled = pyqtSignal(bool)

    def __init__(self, title: str, checked: bool = False, subtitle: str = "", parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(12)
        left = QVBoxLayout()
        left.setSpacing(2)
        t = QLabel(title)
        t.setObjectName("ControlLabel")
        left.addWidget(t)
        if subtitle:
            left.addWidget(Helper(subtitle))
        lay.addLayout(left, 1)
        self.check = ToggleSwitch()
        self.check.setChecked(checked)
        lay.addWidget(self.check)
        self.check.toggled.connect(lambda v: (_touch(self), self.toggled.emit(v)))

    def set_value(self, val: bool | None) -> None:
        if val is None or _protected(self):
            return
        self.check.blockSignals(True)
        self.check.setChecked(bool(val))
        self.check.blockSignals(False)


class SegmentedPicker(QWidget):
    """Mac SegmentedModePicker：等宽胶囊按钮（参考信号源样图），选中蓝底白字白图标。"""

    selected = pyqtSignal(int)

    def __init__(self, options: Iterable[tuple[str, int]], value: int | None = None,
                 parent=None):
        super().__init__(parent)
        self.options = list(options)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[int, QPushButton] = {}
        for text, val in self.options:
            b = QPushButton(text)
            b.setObjectName("Segment")
            b.setCheckable(True)
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setMinimumHeight(36)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            self.group.addButton(b)
            self.buttons[val] = b
            lay.addWidget(b, 1)
            b.clicked.connect(lambda _=False, v=val: (_touch(self), self.selected.emit(v)))
        if value is not None:
            self.set_value(value)

    def set_value(self, val: int | None) -> None:
        if _protected(self):
            return
        b = self.buttons.get(val)
        if b:
            b.setChecked(True)
        else:
            for x in self.buttons.values():
                x.setChecked(False)

    def _equalize_widths(self) -> None:
        """按容器可用宽度均分给每个胶囊按钮（余数给前几个），保证严格等宽。"""
        if not self.buttons or getattr(self, "_equalizing", False):
            return
        width = self.width()
        if width <= 0:
            return
        self._equalizing = True
        try:
            lay = self.layout()
            spacing = lay.spacing() if lay is not None else 0
            btns = list(self.buttons.values())
            n = len(btns)
            usable = max(0, width - spacing * (n - 1))
            base, rem = divmod(usable, n)
            for i, b in enumerate(btns):
                b.setFixedWidth(max(1, base + (1 if i < rem else 0)))
        finally:
            self._equalizing = False

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._equalize_widths()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._equalize_widths()

    def value(self) -> int | None:
        c = self.group.checkedButton()
        return next((v for v, b in self.buttons.items() if b is c), None)


class OptionButtonRow(SegmentedPicker):
    """Mac OptionButtonRow：与 SegmentedPicker 同视觉，用于信号源平铺（等宽胶囊）。"""

    def __init__(self, options: Iterable[tuple[str, int]], value: int | None = None,
                 parent=None):
        super().__init__(options, value, parent)


class GridPicker(QWidget):
    """Mac LazyVGrid 风格的多行等宽胶囊按钮网格（游戏子模式），所有按钮等宽等高。"""

    selected = pyqtSignal(int)

    def __init__(self, options: Iterable[tuple[str, int]], value: int | None = None,
                 columns: int = 3, parent=None):
        super().__init__(parent)
        self.options = list(options)
        self.columns = columns
        lay = QGridLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(6)
        for col in range(columns):
            lay.setColumnStretch(col, 1)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[int, QPushButton] = {}
        for i, (text, val) in enumerate(self.options):
            b = QPushButton(text)
            b.setObjectName("Segment")
            b.setCheckable(True)
            b.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            b.setMinimumHeight(36)
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            self.group.addButton(b)
            self.buttons[val] = b
            lay.addWidget(b, i // columns, i % columns)
            b.clicked.connect(lambda _=False, v=val: (_touch(self), self.selected.emit(v)))
        if value is not None:
            self.set_value(value)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def set_value(self, val: int | None) -> None:
        if _protected(self):
            return
        b = self.buttons.get(val)
        if b:
            b.setChecked(True)
        else:
            for x in self.buttons.values():
                x.setChecked(False)

    def value(self) -> int | None:
        c = self.group.checkedButton()
        return next((v for v, b in self.buttons.items() if b is c), None)

    def _equalize_widths(self) -> None:
        """按网格列均分宽度：同一列等宽、不同列最多差 1px。"""
        if not self.buttons or getattr(self, "_equalizing", False):
            return
        width = self.width()
        if width <= 0:
            return
        self._equalizing = True
        try:
            lay = self.layout()
            spacing = lay.spacing() if lay is not None else 0
            cols = max(1, self.columns)
            usable = max(0, width - spacing * (cols - 1))
            base, rem = divmod(usable, cols)
            col_w = [max(1, base + (1 if c < rem else 0)) for c in range(cols)]
            for i, (val, b) in enumerate(self.buttons.items()):
                b.setFixedWidth(col_w[i % cols])
        finally:
            self._equalizing = False

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._equalize_widths()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._equalize_widths()


class ClickableFrame(QFrame):
    """可点击选中的卡片行（场景预设列表）：左键释放发出 clicked 信号。"""

    clicked = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class PairRow(QWidget):
    """Mac OverviewPair：宽窗口双列，窄窗口单列。"""

    def __init__(self, left: QWidget, right: QWidget, parent=None):
        super().__init__(parent)
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(18)
        lay.addWidget(left, 1)
        lay.addWidget(right, 1)


def page_header(title: str, subtitle: str = "") -> PageHeader:
    return PageHeader(title, subtitle)


class DisplayIcon(QLabel):
    """圆角显示器图标（自绘，零外部图片依赖）。

    solid=True：强调色实底 + 浅色图标（侧栏应用图标，参考样图侧栏顶部）；
    solid=False：淡蓝底 + 强调色图标（快捷面板头部，参考 DAILY CONTROL 样图）。
    """

    def __init__(self, size: int = 36, solid: bool = True, parent=None):
        super().__init__(parent)
        self._icon_size = size
        self._solid = solid
        self.setFixedSize(size, size)

    def paintEvent(self, _event) -> None:
        from PyQt6.QtCore import QPointF, QRectF
        from PyQt6.QtGui import QColor, QLinearGradient, QPainter, QPen
        from .theme import current_palette

        c = current_palette()
        s = self._icon_size
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        if self._solid:
            grad = QLinearGradient(0, 0, s, s)
            grad.setColorAt(0.0, QColor(c["accent_hover"]))
            grad.setColorAt(1.0, QColor(c["accent"]))
            p.setBrush(grad)
            glyph = QColor(c["accent_text"])
        else:
            p.setBrush(QColor(c["tile"]))
            glyph = QColor(c["accent"])
        p.drawRoundedRect(QRectF(0, 0, s, s), s * 0.30, s * 0.30)
        pen = QPen(glyph, max(1.5, s * 0.052))
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap
                        )
        p.setPen(pen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(QRectF(s * 0.20, s * 0.24, s * 0.60, s * 0.41), s * 0.075, s * 0.075)
        p.drawLine(QPointF(s * 0.5, s * 0.65), QPointF(s * 0.5, s * 0.75))
        p.drawLine(QPointF(s * 0.35, s * 0.76), QPointF(s * 0.65, s * 0.76))
        p.end()


class TimelineStrip(QWidget):
    """Mac Smart Automation 时间轴：0–24h 轨道 + 规则触发点。"""

    def __init__(self, marks: Optional[list[int]] = None, parent=None):
        super().__init__(parent)
        self.marks: list[int] = list(marks or [])
        self.setFixedHeight(24)

    def set_marks(self, marks: list[int]) -> None:
        self.marks = list(marks)
        self.update()

    def paintEvent(self, _event) -> None:
        from PyQt6.QtCore import QRectF
        from PyQt6.QtGui import QColor, QPainter
        from .theme import current_palette

        c = current_palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        y = self.height() / 2
        x0, x1 = 10.0, self.width() - 10.0
        track = QColor(c["accent"])
        track.setAlpha(90)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(track)
        p.drawRoundedRect(QRectF(x0, y - 2.5, x1 - x0, 5), 2.5, 2.5)
        p.setBrush(QColor(c["accent"]))
        for minute in self.marks:
            x = x0 + (x1 - x0) * max(0, min(1440, minute)) / 1440
            p.drawEllipse(QRectF(x - 6, y - 6, 12, 12))

def _hhmm_min(value: str) -> int:
    try:
        h, m = map(int, str(value).split(":"))
        return h * 60 + m
    except (TypeError, ValueError):
        return 0


def _span_segments(start_min: int, end_min: int) -> list[tuple[int, int]]:
    if start_min < end_min:
        return [(start_min, end_min)]
    if start_min > end_min:
        return [(start_min, 1440), (0, end_min)]
    return []


class ScheduleTimeline(QWidget):
    """0–24h 时间线总览：小时刻度 + 全部启用任务条 + 当前时间指针 + 冲突高亮。

    跨午夜任务自动拆成两段；重叠任务自动分泳道，避免互相遮盖。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.rules: list = []
        self.active_id: Optional[str] = None
        self.conflict_ids: set[str] = set()
        self.now_minute: Optional[int] = None
        self._lanes: dict[str, int] = {}
        self._lane_count = 1
        self.TOP = 22
        self.LANE_H = 32
        self.BAR_H = 26
        self.BOTTOM_PAD = 6
        self.setMinimumHeight(self.TOP + self.LANE_H)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_rules(self, rules, active_id=None, conflict_ids=None,
                  now_minute=None) -> None:
        self.rules = list(rules or [])
        self.active_id = active_id
        self.conflict_ids = set(conflict_ids or [])
        self.now_minute = now_minute
        self._assign_lanes()
        lanes = max(1, self._lane_count)
        # 紧凑高度：仅容纳刻度文字 + 泳道 + 底部留白，不保留多余的空白轨道区
        self.setFixedHeight(self.TOP + lanes * self.LANE_H - (self.LANE_H - self.BAR_H)
                            + self.BOTTOM_PAD)
        self.update()

    def set_now(self, now_minute: Optional[int]) -> None:
        self.now_minute = now_minute
        self.update()

    def _assign_lanes(self) -> None:
        self._lanes = {}
        lane_segments: list[list[tuple[int, int]]] = []
        for rule in sorted(self.rules, key=lambda r: _hhmm_min(r.start)):
            segs = _span_segments(_hhmm_min(rule.start), _hhmm_min(rule.end))
            placed = False
            for idx, used in enumerate(lane_segments):
                if not any(a < d and c < b for a, b in segs for c, d in used):
                    used.extend(segs)
                    self._lanes[rule.id] = idx
                    placed = True
                    break
            if not placed:
                lane_segments.append(list(segs))
                self._lanes[rule.id] = len(lane_segments) - 1
        self._lane_count = max(1, len(lane_segments))

    def paintEvent(self, _event) -> None:
        from PyQt6.QtCore import QPointF, QRectF
        from PyQt6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen
        from .theme import current_palette

        c = current_palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = self.width(), self.height()
        x0, x1 = 16.0, max(17.0, w - 16.0)
        span = max(1.0, x1 - x0)

        font = QFont(self.font())
        font.setPointSizeF(8.5)
        p.setFont(font)
        fm = QFontMetrics(font)
        for hh in (0, 6, 12, 18, 24):
            x = x0 + span * hh / 24.0
            p.setPen(QPen(QColor(c["border"]), 1))
            p.drawLine(QPointF(x, 16), QPointF(x, h - 4))
            p.setPen(QColor(c["muted"]))
            label = f"{hh:02d}:00"
            tw = fm.horizontalAdvance(label)
            tx = x0 if hh == 0 else (x1 - tw if hh == 24 else x - tw / 2)
            p.drawText(QPointF(tx, 12), label)

        bar_font = QFont(self.font())
        bar_font.setPointSizeF(9.0)
        bar_font.setBold(True)
        p.setFont(bar_font)
        bfm = QFontMetrics(bar_font)
        for rule in sorted(self.rules, key=lambda r: _hhmm_min(r.start)):
            segs = _span_segments(_hhmm_min(rule.start), _hhmm_min(rule.end))
            lane = self._lanes.get(rule.id, 0)
            y = self.TOP + lane * self.LANE_H
            active = rule.id == self.active_id
            conflict = rule.id in self.conflict_ids
            for s_min, e_min in segs:
                xa = x0 + span * s_min / 1440.0
                xb = x0 + span * e_min / 1440.0
                rect = QRectF(xa + 1.5, y, max(6.0, xb - xa - 3), self.BAR_H)
                if conflict:
                    fill = QColor(c["err"])
                    fill.setAlpha(70 if active else 45)
                    pen = QPen(QColor(c["err"]), 1.6)
                elif active:
                    fill = QColor(c["accent"])
                    pen = QPen(fill, 1.0)
                else:
                    fill = QColor(c["accent"])
                    fill.setAlpha(46)
                    edge = QColor(c["accent"])
                    edge.setAlpha(120)
                    pen = QPen(edge, 1.0)
                p.setPen(pen)
                p.setBrush(fill)
                p.drawRoundedRect(rect, 8, 8)
                if rect.width() >= 44:
                    if s_min == _hhmm_min(rule.start) and e_min == 1440 and _hhmm_min(rule.end) != 1440:
                        time_text = f"{rule.start}–24:00"
                    elif s_min == 0 and e_min == _hhmm_min(rule.end) and _hhmm_min(rule.start) > _hhmm_min(rule.end):
                        time_text = f"00:00–{rule.end}"
                    else:
                        time_text = f"{rule.start}–{rule.end}"
                    available = int(rect.width() - 12)
                    full_label = f"{rule.profile_name}  {time_text}"
                    if conflict:
                        full_label += " ⚠"
                    name_label = rule.profile_name or ""
                    if bfm.horizontalAdvance(full_label) <= available:
                        text = full_label
                    elif bfm.horizontalAdvance(name_label) <= available:
                        # 时间段太窄（如 00:00–02:00）时至少完整显示预设名，避免怪异的截断
                        text = name_label
                    else:
                        text = ""
                    if conflict:
                        p.setPen(QColor(c["err"]))
                    elif active:
                        p.setPen(QColor(c["accent_text"]))
                    else:
                        p.setPen(QColor(c["text"]))
                    if text:
                        p.drawText(rect.adjusted(6, 0, -6, 0),
                                   Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)

        if self.now_minute is not None:
            x = x0 + span * (self.now_minute % 1440) / 1440.0
            p.setPen(QPen(QColor(c["warn"]), 1.8))
            p.drawLine(QPointF(x, 16), QPointF(x, h - 6))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(c["warn"]))
            p.drawEllipse(QRectF(x - 4, h - 11, 8, 8))
        p.end()
