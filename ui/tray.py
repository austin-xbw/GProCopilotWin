"""系统托盘：常驻、快捷菜单、状态图标与气泡通知。"""

from __future__ import annotations

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QAction, QIcon, QPainter, QPen, QColor, QPixmap
from PyQt6.QtWidgets import QMenu, QSystemTrayIcon

from core import catalog as C


def make_icon(connected: bool = False) -> QIcon:
    """绘制简洁的显示器托盘图标。"""
    size = 64
    pix = QPixmap(size, size)
    pix.fill(QColor(0, 0, 0, 0))
    p = QPainter(pix)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    color = QColor("#2F7CF6" if connected else "#8A93A0")
    pen = QPen(color, 5)
    pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    p.setPen(pen)
    p.setBrush(QColor(0, 0, 0, 0))
    p.drawRoundedRect(8, 10, 48, 36, 6, 6)
    p.drawLine(24, 54, 40, 54)
    p.drawLine(32, 46, 32, 54)
    if connected:
        p.setBrush(QColor("#6EDBA8"))
        p.setPen(QPen(QColor("#6EDBA8"), 1))
        p.drawEllipse(48, 8, 9, 9)
    p.end()
    return QIcon(pix)


class TrayIcon(QSystemTrayIcon):
    def __init__(self, window, parent=None):
        super().__init__(make_icon(False), parent)
        self.window = window
        self.setToolTip("GPro Copilot · Redmi G Pro 27U 2026")
        self._build_menu()
        self.activated.connect(self._on_activated)
        self.show()

    def _build_menu(self) -> None:
        menu = QMenu()
        self.act_open = QAction("打开控制面板", menu)
        self.act_open.triggered.connect(self._open)
        menu.addAction(self.act_open)
        self.act_quick = QAction("悬浮球快捷控制", menu)
        self.act_quick.triggered.connect(self._toggle_quick)
        menu.addAction(self.act_quick)
        menu.addSeparator()

        self.act_refresh = QAction("刷新状态", menu)
        self.act_refresh.triggered.connect(self.window.refresh_now)
        menu.addAction(self.act_refresh)

        src_menu = menu.addMenu("切换信号源")
        self.src_actions = {}
        for name, val in C.INPUT_SOURCES:
            act = QAction(name, src_menu)
            act.triggered.connect(
                lambda _=False, v=val: self.window._command(
                    lambda: self.window.manager.broadcast(
                        lambda c, x=v: c.switch_source(x)), "tray_source", 0))
            src_menu.addAction(act)
            self.src_actions[val] = act

        self.act_mute = QAction("静音 / 取消静音", menu)
        self.act_mute.triggered.connect(self._toggle_mute)
        menu.addAction(self.act_mute)
        menu.addSeparator()

        self.act_screen_off = QAction("仅关画面（假熄屏）", menu)
        self.act_screen_off.setCheckable(True)
        self.act_screen_off.setEnabled(False)
        self.act_screen_off.triggered.connect(self._toggle_screen_off)
        menu.addAction(self.act_screen_off)
        menu.addSeparator()

        self.act_quit = QAction("退出", menu)
        self.act_quit.triggered.connect(self._quit)
        menu.addAction(self.act_quit)
        self.setContextMenu(menu)

    def _on_activated(self, reason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            if self.window.isVisible() and not self.window.isMinimized():
                self.window.hide()
            else:
                self._open()
        elif reason == QSystemTrayIcon.ActivationReason.DoubleClick:
            # 双击托盘图标与单击一致：打开 / 还原主窗口，不再切换悬浮球显隐
            self._open()

    def _toggle_quick(self) -> None:
        if hasattr(self.window, "quick_panel"):
            self.window.quick_panel.toggle()

    def _open(self) -> None:
        self.window.showNormal()
        self.window.raise_()
        self.window.activateWindow()

    def _toggle_mute(self) -> None:
        primary = self.window.manager.primary_session()
        snap = primary.controller.snapshot if primary and primary.controller else None
        if snap and snap.muted is not None:
            want = not snap.muted
            self.window._command(
                lambda: self.window.manager.broadcast(
                    lambda c, x=want: c.set_muted(x)), "tray_mute", 0)

    def _toggle_screen_off(self, checked: bool = False) -> None:
        self.window.toggle_screen_off(bool(checked), source="托盘")

    def _quit(self) -> None:
        self.window._tray = None
        self.window.close()
        from PyQt6.QtWidgets import QApplication
        QApplication.quit()

    def set_connected(self, connected: bool) -> None:
        self.setIcon(make_icon(connected))
        self.setToolTip("GPro Copilot · 已连接" if connected else "GPro Copilot · 未连接")

    def show_message(self, title: str, body: str) -> None:
        self.showMessage(title, body, QSystemTrayIcon.MessageIcon.Information, 3000)
