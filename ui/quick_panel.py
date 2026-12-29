"""Apple 风格悬浮球快捷控制（对应 Mac 版 AppMenuBarPanel / DAILY CONTROL）。

- 常驻置顶的悬浮球：鼠标悬停展开控制面板，移开自动收起；可拖动到任意位置
- 面板（参考 DAILY CONTROL 样图）：Windows HDR 置顶、画面模式快捷选择、
  亮度 / 对比度 / 音量 / 信号源 / 打开主窗口，深浅主题一体适配
- 台式机模式：外接显示器亮度 + 对比度 + 音量 + 信号源 + 画面模式
- 笔记本模式：增加「跟随 / 独立」分段与内建屏亮度滑块
"""

from __future__ import annotations

import threading
import time

from PyQt6.QtCore import (
    QEasingCurve, QPoint, QPointF, QPropertyAnimation, QSize, Qt, QTimer, pyqtSignal,
)
from PyQt6.QtGui import (
    QColor, QCursor, QLinearGradient, QPainter, QPen, QRadialGradient,
)
from PyQt6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QPushButton, QSlider,
    QStackedWidget, QVBoxLayout, QWidget,
)

from core import catalog as C
from core import display_mode as DM
from .icons import IconLabel, draw_icon, make_icon, source_icon_name
from .theme import current_palette
from .widgets import DisplayIcon, SegmentedPicker


class CapsuleSlider(QWidget):
    """面板滑杆行：图标 +（可选标签）+ 胶囊滑杆 + 数值。"""

    valueChanged = pyqtSignal(int)
    commitRequested = pyqtSignal(int)

    def __init__(self, icon: str, minimum: int, maximum: int, value: int = 50,
                 unit: str = "%", title: str = "", parent=None):
        super().__init__(parent)
        self.minimum, self.maximum, self.unit = minimum, maximum, unit
        self._updating = False
        self._dragging = False
        lay = QHBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(8)
        self.icon_label = IconLabel(icon, current_palette()["sub"], 15)
        lay.addWidget(self.icon_label)
        self.title_label = None
        if title:
            self.title_label = QLabel(title)
            self.title_label.setObjectName("PanelRowLabel")
            lay.addWidget(self.title_label)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(minimum, maximum)
        self.slider.setValue(value)
        self.slider.setTracking(True)
        lay.addWidget(self.slider, 1)
        self.value_label = QLabel(f"{value}{unit}")
        self.value_label.setObjectName("PanelValue")
        self.value_label.setFixedWidth(38)
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        lay.addWidget(self.value_label)
        self.slider.valueChanged.connect(self._on_change)
        self.slider.sliderPressed.connect(lambda: setattr(self, "_dragging", True))
        self.slider.sliderReleased.connect(self._on_release)

    def _on_change(self, val: int) -> None:
        self.value_label.setText(f"{val}{self.unit}")
        if not self._updating:
            self.valueChanged.emit(val)

    def _on_release(self) -> None:
        self._dragging = False
        if not self._updating:
            self.commitRequested.emit(self.slider.value())

    def set_value(self, val: int | None) -> None:
        if val is None or self._dragging:
            return
        val = max(self.minimum, min(self.maximum, int(val)))
        self._updating = True
        self.slider.setValue(val)
        self.value_label.setText(f"{val}{self.unit}")
        self._updating = False

    def setEnabled(self, enabled: bool) -> None:
        super().setEnabled(enabled)
        self.slider.setEnabled(enabled)
        self.value_label.setEnabled(enabled)
        if self.title_label is not None:
            self.title_label.setEnabled(enabled)


class QuickBall(QWidget):
    """常驻置顶的悬浮球：悬停展开面板，可拖动，右键显示更多操作。"""

    hovered = pyqtSignal()
    left = pyqtSignal()
    clicked = pyqtSignal()
    moved = pyqtSignal()
    dropped = pyqtSignal()
    menuRequested = pyqtSignal(QPoint)

    SIZE = 64          # 含阴影留白
    RADIUS = 24.0      # 球体半径（悬停时 +1.5）

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFixedSize(self.SIZE, self.SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("悬停展开快捷控制 · 点击展开/收起 · 拖动移动 · 右键更多")
        self._hover = False
        self._connected = False
        self._press_global: QPoint | None = None
        self._drag_offset = QPoint()
        self._dragging = False

    # ── 状态 ──────────────────────────────────────────────────────────
    def is_dragging(self) -> bool:
        return self._dragging

    def set_connected(self, connected: bool) -> None:
        connected = bool(connected)
        if self._connected != connected:
            self._connected = connected
            self.update()

    def clamp_to_screen(self, pos: QPoint) -> QPoint:
        """把悬浮球约束在所在屏幕的可用区域内（不含任务栏）。"""
        center = pos + QPoint(self.width() // 2, self.height() // 2)
        screen = QApplication.screenAt(center) or QApplication.primaryScreen()
        if screen is None:
            return pos
        avail = screen.availableGeometry()
        x = max(avail.left(), min(pos.x(), avail.right() - self.width() + 1))
        y = max(avail.top(), min(pos.y(), avail.bottom() - self.height() + 1))
        return QPoint(x, y)

    # ── 绘制 ──────────────────────────────────────────────────────────
    def paintEvent(self, _event) -> None:
        c = current_palette()
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        r = self.RADIUS + (1.5 if self._hover else 0.0)

        # 柔和投影
        shadow = QRadialGradient(cx, cy + 3.0, r + 8.0)
        shadow.setColorAt(0.0, QColor(15, 30, 60, 72))
        shadow.setColorAt(0.72, QColor(15, 30, 60, 34))
        shadow.setColorAt(1.0, QColor(15, 30, 60, 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(shadow)
        p.drawEllipse(QPointF(cx, cy + 3.0), r + 8.0, r + 8.0)

        # 悬停光环
        if self._hover:
            ring = QColor(c["accent"])
            ring.setAlpha(80)
            p.setPen(QPen(ring, 3.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(cx, cy), r + 3.2, r + 3.2)

        # 球体渐变
        grad = QLinearGradient(cx - r, cy - r, cx + r, cy + r)
        grad.setColorAt(0.0, QColor(c["accent_hover"]))
        grad.setColorAt(1.0, QColor(c["accent"]))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(grad)
        p.drawEllipse(QPointF(cx, cy), r, r)

        # 顶部高光
        hl = QRadialGradient(cx - r * 0.35, cy - r * 0.45, r * 1.15)
        hl.setColorAt(0.0, QColor(255, 255, 255, 74))
        hl.setColorAt(1.0, QColor(255, 255, 255, 0))
        p.setBrush(hl)
        p.drawEllipse(QPointF(cx, cy), r, r)

        # 显示器图标
        p.save()
        p.translate(cx - 12.0, cy - 12.0)
        draw_icon(p, "monitor", "#FFFFFF")
        p.restore()

        # 连接状态点（右下）
        dot = QColor(c["ok"] if self._connected else c["muted"])
        dx, dy = cx + r * 0.62, cy + r * 0.62
        p.setPen(QPen(QColor(255, 255, 255, 220), 1.6))
        p.setBrush(dot)
        p.drawEllipse(QPointF(dx, dy), 3.6, 3.6)
        p.end()

    # ── 交互 ──────────────────────────────────────────────────────────
    def enterEvent(self, event):
        self._hover = True
        self.update()
        if not self._dragging:
            self.hovered.emit()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        if not self._dragging:
            self.left.emit()
        super().leaveEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._press_global = event.globalPosition().toPoint()
            self._drag_offset = self._press_global - self.frameGeometry().topLeft()
            self._dragging = False
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._press_global is not None and event.buttons() & Qt.MouseButton.LeftButton:
            gp = event.globalPosition().toPoint()
            if not self._dragging and (gp - self._press_global).manhattanLength() >= 5:
                self._dragging = True
                self._hover = False
                self.update()
            if self._dragging:
                self.move(self.clamp_to_screen(gp - self._drag_offset))
                self.moved.emit()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and self._press_global is not None:
            was_drag = self._dragging
            self._press_global = None
            self._dragging = False
            if was_drag:
                self.dropped.emit()
                # 拖动结束后若指针仍停留在球上，恢复悬停态
                self._hover = self.frameGeometry().contains(QCursor.pos())
                self.update()
            else:
                self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event):
        self.menuRequested.emit(event.globalPos())
        event.accept()


class QuickPanel(QWidget):
    """由悬浮球悬停展开的快捷控制面板（可置顶、自动收起）。"""

    HOVER_DELAY_MS = 160
    HIDE_GRACE_S = 0.26

    def __init__(self, main_win, parent=None):
        super().__init__(parent)
        self.main_win = main_win
        self.setWindowFlags(Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.WindowStaysOnTopHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFixedWidth(380)
        self._sticky = False          # 固定打开：不随鼠标移开自动收起
        self._menu_open = False
        self._outside_since: float | None = None
        self._brightness_follow = True
        self._builtin_level = 60
        self._syncing = False
        self._so_off = False
        self._so_enabled = False
        self._so_busy = False
        self._so_text = "未连接"
        self._build()

        # 悬浮球：独立顶层窗口（不设 parent），避免主窗口最小化 / 隐藏到托盘时被系统一并隐藏
        self.ball = QuickBall()
        self.ball.hovered.connect(self._on_ball_hovered)
        self.ball.left.connect(self._hover_timer_stop)
        self.ball.clicked.connect(self._on_ball_clicked)
        self.ball.moved.connect(self._on_ball_moved)
        self.ball.dropped.connect(self._on_ball_dropped)
        self.ball.menuRequested.connect(lambda pos: self._show_menu(pos))

        self._hover_timer = QTimer(self)
        self._hover_timer.setSingleShot(True)
        self._hover_timer.setInterval(self.HOVER_DELAY_MS)
        self._hover_timer.timeout.connect(self._expand)

        self._watch_timer = QTimer(self)
        self._watch_timer.setInterval(90)
        self._watch_timer.timeout.connect(self._tick)

        self.refresh_icons()
        self.refresh_mode()
        main_win.bridge.snapshot_arrived.connect(self._on_snapshot)
        main_win.bridge.status_arrived.connect(self._on_status)

    @staticmethod
    def _card() -> tuple[QFrame, QVBoxLayout]:
        card = QFrame()
        card.setObjectName("PanelCard")
        lay = QVBoxLayout(card)
        lay.setContentsMargins(12, 10, 12, 10)
        lay.setSpacing(8)
        return card, lay

    def _build(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(10, 10, 10, 10)
        shell = QFrame()
        shell.setObjectName("PanelShell")
        sl = QVBoxLayout(shell)
        sl.setContentsMargins(14, 12, 14, 12)
        sl.setSpacing(8)

        # 头部：淡蓝底显示器图标 + 型号 + 连接状态 + ⋯ 菜单
        head = QHBoxLayout()
        head.setSpacing(9)
        ic = DisplayIcon(34, solid=False)
        head.addWidget(ic)
        col = QVBoxLayout()
        col.setSpacing(1)
        self.title = QLabel("G Pro 27U 2026")
        self.title.setObjectName("PanelTitle")
        col.addWidget(self.title)
        self.status = QLabel("未连接")
        self.status.setObjectName("PanelStatus")
        col.addWidget(self.status)
        head.addLayout(col, 1)
        self.btn_more = QPushButton()
        self.btn_more.setObjectName("PanelMore")
        self.btn_more.setFixedSize(26, 26)
        self.btn_more.setIconSize(QSize(16, 16))
        self.btn_more.setToolTip("更多操作")
        self.btn_more.setCursor(Qt.CursorShape.PointingHandCursor)
        self.btn_more.clicked.connect(lambda: self._show_menu())
        head.addWidget(self.btn_more)
        sl.addLayout(head)

        # Windows HDR：置顶快捷开关（系统级开关，与显示页/自动化联动同一状态）
        self.hdr_card, hcl = self._card()
        hcl.setContentsMargins(12, 8, 12, 8)
        hl = QHBoxLayout()
        hl.setContentsMargins(0, 0, 0, 0)
        hl.setSpacing(8)
        hcol = QVBoxLayout()
        hcol.setSpacing(1)
        hlbl = QLabel("Windows HDR")
        hlbl.setObjectName("PanelLabel")
        hcol.addWidget(hlbl)
        self.hdr_state = QLabel("检测中…")
        self.hdr_state.setObjectName("PanelStatus")
        hcol.addWidget(self.hdr_state)
        hl.addLayout(hcol, 1)
        self.hdr_btn = QPushButton("HDR 关")
        self.hdr_btn.setObjectName("PanelHdrBtn")
        self.hdr_btn.setCheckable(True)
        self.hdr_btn.setEnabled(False)
        self.hdr_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hdr_btn.setToolTip("切换 Windows 系统 HDR 输出；显示器会自动跟随到 HDR / SDR 信号域")
        self.hdr_btn.clicked.connect(self._on_hdr_clicked)
        hl.addWidget(self.hdr_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        hcl.addLayout(hl)
        sl.addWidget(self.hdr_card)

        # 仅关画面（假熄屏）：只关背光，Android / Wi‑Fi / Agent 保持在线
        self.screen_off_card, sol = self._card()
        sol.setContentsMargins(12, 8, 12, 8)
        so_row = QHBoxLayout()
        so_row.setContentsMargins(0, 0, 0, 0)
        so_row.setSpacing(8)
        so_col = QVBoxLayout()
        so_col.setSpacing(1)
        so_lbl = QLabel("仅关画面（假熄屏）")
        so_lbl.setObjectName("PanelLabel")
        so_col.addWidget(so_lbl)
        self.screen_off_state = QLabel("未连接")
        self.screen_off_state.setObjectName("PanelStatus")
        so_col.addWidget(self.screen_off_state)
        so_row.addLayout(so_col, 1)
        self.screen_off_btn = QPushButton("仅关画面")
        self.screen_off_btn.setObjectName("PanelHdrBtn")
        self.screen_off_btn.setCheckable(True)
        self.screen_off_btn.setEnabled(False)
        self.screen_off_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.screen_off_btn.setToolTip(
            "只关闭显示器面板与背光，Android、Wi‑Fi 与 Agent 保持在线；"
            "本地键鼠输入自动点亮，远程控制与虚拟键鼠不会点亮画面。")
        self.screen_off_btn.clicked.connect(self._on_screen_off_clicked)
        so_row.addWidget(self.screen_off_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        sol.addLayout(so_row)
        sl.addWidget(self.screen_off_card)

        # 画面模式卡（按当前信号域切换 SDR / HDR 三档快捷模式）
        self.mode_card, ml = self._card()
        mh = QHBoxLayout()
        mh.setSpacing(6)
        mlbl = QLabel("画面模式")
        mlbl.setObjectName("PanelLabel")
        mh.addWidget(mlbl)
        mh.addStretch(1)
        self.mode_hint = QLabel("—")
        self.mode_hint.setObjectName("PanelValue")
        mh.addWidget(self.mode_hint)
        ml.addLayout(mh)
        self.mode_sdr = SegmentedPicker(C.SDR_MODES)
        self.mode_hdr = SegmentedPicker(C.HDR_MODES)
        for picker in (self.mode_sdr, self.mode_hdr):
            picker.layout().setSpacing(5)
            for b in picker.buttons.values():
                b.setObjectName("PanelSegment")
                b.setMinimumHeight(36)
                b.setCursor(Qt.CursorShape.PointingHandCursor)
            picker.selected.connect(self._on_mode_selected)
        self.mode_stack = QStackedWidget()
        self.mode_stack.setFixedHeight(36)
        self.mode_stack.addWidget(self.mode_sdr)
        self.mode_stack.addWidget(self.mode_hdr)
        ml.addWidget(self.mode_stack)
        sl.addWidget(self.mode_card)

        # 亮度卡（笔记本模式才显示跟随/独立与内建屏滑块）
        self.bright_card, bl = self._card()
        bh = QHBoxLayout()
        bh.setSpacing(6)
        lbl = QLabel("亮度")
        lbl.setObjectName("PanelLabel")
        bh.addWidget(lbl)
        bh.addStretch(1)
        self.follow_btn = QPushButton("跟随")
        self.follow_btn.setObjectName("PanelPill")
        self.follow_btn.setCheckable(True)
        self.follow_btn.setChecked(True)
        self.follow_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.follow_btn.clicked.connect(lambda: self._set_follow(True))
        self.indep_btn = QPushButton("独立")
        self.indep_btn.setObjectName("PanelPill")
        self.indep_btn.setCheckable(True)
        self.indep_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.indep_btn.clicked.connect(lambda: self._set_follow(False))
        self.follow_box = QFrame()
        self.follow_box.setObjectName("PanelPillTrack")
        fbl = QHBoxLayout(self.follow_box)
        fbl.setContentsMargins(2, 2, 2, 2)
        fbl.setSpacing(0)
        self.follow_row = QHBoxLayout()
        self.follow_row.setSpacing(2)
        self.follow_row.addWidget(self.follow_btn)
        self.follow_row.addWidget(self.indep_btn)
        fbl.addLayout(self.follow_row)
        bh.addWidget(self.follow_box)
        bl.addLayout(bh)
        self.ext_bright = CapsuleSlider("monitor", 1, 100, 50)
        self.ext_bright.valueChanged.connect(self._on_ext_bright)
        bl.addWidget(self.ext_bright)
        self.builtin_row = QHBoxLayout()
        self.builtin_row.setContentsMargins(0, 0, 0, 0)
        self.builtin_bright = CapsuleSlider("laptop", 0, 100, 60)
        self.builtin_bright.valueChanged.connect(self._on_builtin_bright)
        self.builtin_row.addWidget(self.builtin_bright)
        bl.addLayout(self.builtin_row)
        sl.addWidget(self.bright_card)

        # 对比度卡
        self.contrast_card, cl = self._card()
        cl.setContentsMargins(12, 8, 12, 8)
        self.contrast = CapsuleSlider("contrast", 0, 100, 50, title="对比度")
        self.contrast.setObjectName("PanelContrast")
        self.contrast.valueChanged.connect(self._on_contrast)
        cl.addWidget(self.contrast)
        sl.addWidget(self.contrast_card)

        # 音量卡
        self.vol_card, vl = self._card()
        vh = QHBoxLayout()
        vh.setSpacing(6)
        vlbl = QLabel("音量")
        vlbl.setObjectName("PanelLabel")
        vh.addWidget(vlbl)
        vh.addStretch(1)
        self.mute_btn = QPushButton("静音")
        self.mute_btn.setObjectName("PanelLink")
        self.mute_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.mute_btn.clicked.connect(self._toggle_mute)
        vh.addWidget(self.mute_btn)
        vl.addLayout(vh)
        self.volume = CapsuleSlider("audio", 0, 100, 20)
        self.volume.valueChanged.connect(self._on_volume)
        vl.addWidget(self.volume)
        sl.addWidget(self.vol_card)

        # 信号源卡（带端口小图标的胶囊按钮）
        self.src_card, scl = self._card()
        src_lbl = QLabel("信号源")
        src_lbl.setObjectName("PanelLabel")
        scl.addWidget(src_lbl)
        row = QHBoxLayout()
        row.setSpacing(5)
        self.source_row = row
        self.source_buttons: dict[int, QPushButton] = {}
        for name, val in C.INPUT_SOURCES:
            b = QPushButton(name)
            b.setObjectName("PanelSource")
            b.setCheckable(True)
            b.setIconSize(QSize(14, 14))
            b.setProperty("srcIcon", source_icon_name(val))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.toggled.connect(lambda _on, btn=b: self._update_source_icon(btn))
            b.clicked.connect(lambda _=False, x=val: self._switch_source(x))
            self.source_buttons[val] = b
            row.addWidget(b, 1)
        scl.addLayout(row)
        sl.addWidget(self.src_card)

        self.open_btn = QPushButton("打开主窗口")
        self.open_btn.setObjectName("PanelLink")
        self.open_btn.setIconSize(QSize(14, 14))
        self.open_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.open_btn.clicked.connect(self._open_main)
        sl.addWidget(self.open_btn, 0, Qt.AlignmentFlag.AlignCenter)
        outer.addWidget(shell)

    # ── 悬浮球 / 面板显隐 ─────────────────────────────────────────────
    def show_ball(self) -> None:
        """显示悬浮球；首次显示时放到主窗口所在屏幕的右下侧。"""
        if not self.ball.property("placed"):
            self.ball.setProperty("placed", True)
            self._place_ball_default()
        self.ball.show()
        self.ball.raise_()

    def _place_ball_default(self) -> None:
        screen = QApplication.screenAt(self.main_win.frameGeometry().center())
        screen = screen or QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        x = avail.right() - self.ball.width() - 4
        y = avail.top() + int(avail.height() * 0.62)
        self.ball.move(self.ball.clamp_to_screen(QPoint(x, y)))

    def _place_panel(self) -> None:
        """把面板贴近悬浮球展开，并保持在屏幕可用区域内。"""
        self.adjustSize()
        w, h = self.width(), self.height()
        ball_rect = self.ball.frameGeometry()
        screen = QApplication.screenAt(ball_rect.center()) or QApplication.primaryScreen()
        if screen is None:
            return
        avail = screen.availableGeometry()
        gap = 6
        if ball_rect.center().x() > avail.center().x():
            x = ball_rect.left() - w + 14 - gap
        else:
            x = ball_rect.right() - 14 + gap
        y = ball_rect.center().y() - h // 2
        x = max(avail.left(), min(x, avail.right() - w + 1))
        y = max(avail.top(), min(y, avail.bottom() - h + 1))
        self.move(x, y)

    def _hover_timer_stop(self) -> None:
        self._hover_timer.stop()

    def _on_ball_hovered(self) -> None:
        if not self.isVisible():
            self._hover_timer.start()

    def _on_ball_clicked(self) -> None:
        self._hover_timer.stop()
        if self.isVisible():
            self.collapse()
        else:
            self._expand()

    def _on_ball_moved(self) -> None:
        if self.isVisible():
            self._place_panel()

    def _on_ball_dropped(self) -> None:
        if self.ball.frameGeometry().contains(QCursor.pos()):
            self._on_ball_hovered()
        else:
            self._outside_since = time.monotonic()

    def _expand(self) -> None:
        self._hover_timer.stop()
        if not self.ball.isVisible():
            return
        if not self.isVisible():
            self._sync_controls()
            self.main_win._refresh_windows_hdr_async()
            self._place_panel()
            self.show()
            self.raise_()
            # 悬停/点击展开使用 120ms ease-out 淡入
            self.setWindowOpacity(0.0)
            anim = QPropertyAnimation(self, b"windowOpacity", self)
            anim.setDuration(120)
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
            anim.setEasingCurve(QEasingCurve.Type.OutCubic)
            anim.start()
        self._outside_since = None
        self._watch_timer.start()

    def collapse(self) -> None:
        """收起面板，仅保留悬浮球。"""
        self._hover_timer.stop()
        self._watch_timer.stop()
        self._outside_since = None
        if self.isVisible():
            QWidget.hide(self)

    def hide_all(self) -> None:
        """同时隐藏面板与悬浮球。"""
        self.collapse()
        self.ball.hide()

    def _cursor_inside(self) -> bool:
        pos = QCursor.pos()
        if self.isVisible() and self.frameGeometry().contains(pos):
            return True
        if self.ball.isVisible() and self.ball.frameGeometry().contains(pos):
            return True
        return False

    def _tick(self) -> None:
        if not self.isVisible():
            self._watch_timer.stop()
            return
        if (self._sticky or self._menu_open or self.ball.is_dragging()
                or QApplication.mouseButtons() != Qt.MouseButton.NoButton
                or QApplication.activePopupWidget() is not None):
            self._outside_since = None
            return
        if self._cursor_inside():
            self._outside_since = None
            return
        now = time.monotonic()
        if self._outside_since is None:
            self._outside_since = now
        elif now - self._outside_since >= self.HIDE_GRACE_S:
            self.collapse()

    def _update_source_icon(self, btn: QPushButton) -> None:
        c = current_palette()
        name = btn.property("srcIcon") or "port"
        color = c["accent_text"] if btn.isChecked() else c["sub"]
        btn.setIcon(make_icon(name, color, 14))

    def _equalize_source_widths(self) -> None:
        """信号源四个胶囊按钮按卡片可用宽度均分，保证等宽。"""
        btns = list(self.source_buttons.values())
        if not btns or getattr(self, "_eq_src", False):
            return
        w = self.src_card.width()
        if w <= 0:
            return
        self._eq_src = True
        try:
            lay = self.source_row
            spacing = lay.spacing() if lay is not None else 5
            margins = self.src_card.layout().contentsMargins()
            avail = w - margins.left() - margins.right()
            usable = max(0, avail - spacing * (len(btns) - 1))
            base, rem = divmod(usable, len(btns))
            for i, b in enumerate(btns):
                b.setFixedWidth(max(1, base + (1 if i < rem else 0)))
        finally:
            self._eq_src = False

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        QTimer.singleShot(0, self._equalize_source_widths)

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._equalize_source_widths()

    def refresh_icons(self) -> None:
        c = current_palette()
        for slider in (self.ext_bright, self.builtin_bright, self.contrast, self.volume):
            slider.icon_label.set_color(c["sub"])
        self.btn_more.setIcon(make_icon("more", c["sub"], 16))
        self.open_btn.setIcon(make_icon("pip", c["sub"], 14))
        for b in self.source_buttons.values():
            self._update_source_icon(b)
        self.ball.update()

    @staticmethod
    def _set_layout_visible(lay, visible: bool) -> None:
        for i in range(lay.count()):
            item = lay.itemAt(i)
            if item.widget():
                item.widget().setVisible(visible)
            elif item.layout():
                QuickPanel._set_layout_visible(item.layout(), visible)

    def refresh_mode(self) -> None:
        laptop = DM.resolved_display_mode() == "laptop"
        self._set_layout_visible(self.follow_row, laptop)
        self.follow_box.setVisible(laptop)
        self._set_layout_visible(self.builtin_row, laptop)
        self._sync_controls()
        if laptop:
            self._set_follow(self._brightness_follow)
        if self.isVisible():
            self._place_panel()

    def _set_follow(self, follow: bool) -> None:
        self._brightness_follow = follow
        self.follow_btn.setChecked(follow)
        self.indep_btn.setChecked(not follow)
        self.builtin_bright.setEnabled(follow)

    def _sync_controls(self) -> None:
        c = current_palette()
        primary = self.main_win.manager.primary_session()
        snap = primary.controller.snapshot if primary and primary.controller else None
        if snap is None:
            hint_sess = next(
                (s for s in self.main_win.manager.all_sessions()
                 if not s.connected and getattr(s, "hint_short", "")),
                None,
            )
            self.status.setText(
                f"未连接 · {hint_sess.hint_short}" if hint_sess else "未连接")
            self.status.setStyleSheet(f"color: {c['muted']};")
            self.ball.set_connected(False)
            if not self._so_busy:
                self._so_enabled = False
                self._so_text = "未连接"
                self._apply_screen_off()
            self._syncing = True
            try:
                self.mode_sdr.set_value(None)
                self.mode_hdr.set_value(None)
                self.mode_hint.setText("—")
            finally:
                self._syncing = False
            return
        self._syncing = True
        try:
            self.status.setText(f"● 已连接 · {snap.source_name}")
            self.status.setStyleSheet(f"color: {c['ok']}; font-weight: 600;")
            self.ball.set_connected(True)
            hdr = bool(snap.is_hdr)
            self.mode_stack.setCurrentIndex(1 if hdr else 0)
            self.mode_sdr.set_value(snap.picture_mode if not hdr else None)
            self.mode_hdr.set_value(snap.picture_mode if hdr else None)
            self.mode_hint.setText(C.SCENE_LABELS.get(snap.picture_mode, "—"))
            self.ext_bright.set_value(snap.backlight)
            self.contrast.set_value(snap.contrast)
            self.volume.set_value(snap.effective_volume)
            self.mute_btn.setText("取消静音" if snap.muted else "静音")
            if DM.resolved_display_mode() == "laptop":
                self.builtin_bright.set_value(self._builtin_level)
            if snap.input_source is not None:
                for val, btn in self.source_buttons.items():
                    btn.setChecked(val == snap.input_source)
        finally:
            self._syncing = False

    def set_windows_hdr_state(self, supported: bool, enabled: bool,
                              error: str | None = None,
                              busy: bool = False) -> None:
        """由主窗口同步 Windows HDR 状态（跨线程经信号回到 UI 线程）。"""
        self.hdr_btn.blockSignals(True)
        try:
            self.hdr_btn.setChecked(bool(enabled))
        finally:
            self.hdr_btn.blockSignals(False)
        if busy:
            self.hdr_state.setText("切换中…")
            self.hdr_btn.setText("切换中…")
            self.hdr_btn.setEnabled(False)
            self.hdr_btn.setToolTip("正在切换 Windows HDR 并等待显示器信号域回读")
            return
        self.hdr_btn.setEnabled(bool(supported))
        if supported:
            self.hdr_state.setText("已开启" if enabled else "已关闭")
            self.hdr_btn.setText("HDR 开" if enabled else "HDR 关")
            self.hdr_btn.setToolTip("点击" + ("关闭" if enabled else "开启") + " Windows HDR")
        else:
            self.hdr_state.setText("不可用" if error else "不支持")
            self.hdr_btn.setText("HDR")
            self.hdr_btn.setToolTip(error or "当前系统或显示器不支持 Windows HDR 切换")

    def _on_hdr_clicked(self, checked: bool) -> None:
        self.main_win.request_windows_hdr(bool(checked), source="悬浮球")

    def set_screen_off_state(self, off: bool, enabled: bool, busy: bool,
                             state_text: str) -> None:
        """由主窗口同步仅关画面（假熄屏）状态。"""
        self._so_off = bool(off)
        self._so_enabled = bool(enabled)
        self._so_busy = bool(busy)
        self._so_text = str(state_text)
        self._apply_screen_off()

    def _apply_screen_off(self) -> None:
        btn = self.screen_off_btn
        btn.blockSignals(True)
        try:
            btn.setChecked(self._so_off)
        finally:
            btn.blockSignals(False)
        if self._so_busy:
            btn.setText("处理中…")
            btn.setEnabled(False)
        else:
            btn.setText("点亮画面" if self._so_off else "仅关画面")
            btn.setEnabled(self._so_enabled)
        self.screen_off_state.setText(self._so_text)

    def _on_screen_off_clicked(self, checked: bool) -> None:
        self.main_win.toggle_screen_off(bool(checked), source="悬浮球")

    def _on_mode_selected(self, value: int) -> None:
        if self._syncing:
            return
        self.main_win._command(
            lambda: self.main_win.manager.broadcast(
                lambda c, x=value: c.set_picture_mode(x)),
            "panel_mode", 0)

    def _on_snapshot(self, _key: str, _snap) -> None:
        self._sync_controls()

    def _on_status(self, _text: str) -> None:
        self._sync_controls()

    def _on_ext_bright(self, value: int) -> None:
        if self._syncing:
            return
        self.main_win._command(
            lambda: self.main_win.manager.broadcast(lambda c, x=value: c.set_backlight(x)),
            "panel_bright", 60)
        if self._brightness_follow and DM.resolved_display_mode() == "laptop":
            self._builtin_level = value
            self.builtin_bright.set_value(value)
            self._set_builtin_brightness(value)

    def _on_contrast(self, value: int) -> None:
        if self._syncing:
            return
        self.main_win._command(
            lambda: self.main_win.manager.broadcast(
                lambda c, x=value: c.set_picture_setting_field(
                    "contrast", x, ["picture_contrast"])),
            "panel_contrast", 60)

    def _on_builtin_bright(self, value: int) -> None:
        if self._syncing:
            return
        self._builtin_level = value
        self._set_builtin_brightness(value)

    @staticmethod
    def _set_builtin_brightness(value: int) -> None:
        """通过 WMI 调整笔记本内建屏亮度（不支持时静默跳过）。"""
        import subprocess
        ps = (f"$m = Get-CimInstance -Namespace root/wmi -ClassName WmiMonitorBrightnessMethods "
              f"-ErrorAction SilentlyContinue; "
              f"if ($m) {{ $m | ForEach-Object {{ $_.WmiSetBrightness(1, {value}) }} }}")
        threading.Thread(
            target=lambda: subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True, timeout=4,
            ), daemon=True,
        ).start()

    def _on_volume(self, value: int) -> None:
        if self._syncing:
            return
        self.main_win._command(
            lambda: self.main_win.manager.broadcast(lambda c, x=value: c.set_volume(x)),
            "panel_volume", 60)

    def _toggle_mute(self) -> None:
        primary = self.main_win.manager.primary_session()
        snap = primary.controller.snapshot if primary and primary.controller else None
        if snap and snap.muted is not None:
            want = not snap.muted
            self.main_win._command(
                lambda: self.main_win.manager.broadcast(lambda c, x=want: c.set_muted(x)),
                "panel_mute", 0)

    def _switch_source(self, source: int) -> None:
        self.main_win._command(
            lambda: self.main_win.manager.broadcast(lambda c, x=source: c.switch_source(x)),
            "panel_source", 0)

    def _open_main(self) -> None:
        self.main_win.showNormal()
        self.main_win.raise_()
        self.main_win.activateWindow()

    def _show_menu(self, global_pos: QPoint | None = None) -> None:
        from PyQt6.QtWidgets import QMenu
        menu = QMenu(self)
        act_sticky = menu.addAction("固定打开（鼠标移开不收起）")
        act_sticky.setCheckable(True)
        act_sticky.setChecked(self._sticky)
        act_sticky.triggered.connect(self._set_sticky)
        act_main = menu.addAction("打开主窗口")
        act_main.triggered.connect(self._open_main)
        act_settings = menu.addAction("打开设备设置")
        act_settings.triggered.connect(self._open_settings)
        menu.addSeparator()
        act_close = menu.addAction("隐藏悬浮球")
        act_close.triggered.connect(self.hide_all)
        self._menu_open = True
        try:
            if global_pos is None:
                global_pos = self.mapToGlobal(QPoint(self.width() - 36, 42))
            menu.exec(global_pos)
        finally:
            self._menu_open = False
            self._outside_since = None

    def _set_sticky(self, checked: bool) -> None:
        self._sticky = bool(checked)
        if self._sticky and self.ball.isVisible():
            self._expand()

    def _open_settings(self) -> None:
        self._open_main()
        self.main_win.switch_page("settings")

    def toggle(self) -> None:
        """托盘 / 侧栏入口：显示悬浮球并展开面板；再次点击则全部隐藏。"""
        if not self.ball.isVisible():
            self.show_ball()
            QTimer.singleShot(0, self._expand)
        else:
            self.hide_all()
