"""顶部胶囊提示：调节背光/音量时短暂显示当前值。"""

from __future__ import annotations

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QWidget


class CapsuleHUD(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setObjectName("Hud")
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.hide)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(22, 12, 22, 12)
        self.icon = QLabel("☀")
        self.icon.setStyleSheet("font-size: 18px;")
        self.text = QLabel("")
        font = QFont("Microsoft YaHei UI", 14)
        font.setBold(True)
        self.text.setFont(font)
        lay.addWidget(self.icon)
        lay.addWidget(self.text)

    def show_notice(self, text: str, icon: str = "!", ms: int = 2600) -> None:
        """显示简短的错误/状态提示（例如信号域不匹配）。"""
        self.icon.setText(icon)
        self.text.setText(text)
        font = QFont("Microsoft YaHei UI", 12)
        font.setBold(False)
        self.text.setFont(font)
        self.adjustSize()
        screen = QApplication.primaryScreen()
        if screen:
            geo = screen.availableGeometry()
            self.move(geo.center().x() - self.width() // 2, geo.top() + 24)
        self.show()
        self.raise_()
        self.timer.start(ms)

    def show_value(self, kind: str, value: int) -> None:
        font = QFont("Microsoft YaHei UI", 14)
        font.setBold(True)
        self.text.setFont(font)
        self.icon.setText({"backlight": "☀", "volume": "♪", "mute": "✕"}.get(kind, "●"))
        self.text.setText(f"{value}%" if kind != "mute" else "已静音")
        self.adjustSize()
        screen = QApplication.primaryScreen()
        if screen:
            geo = screen.availableGeometry()
            self.move(geo.center().x() - self.width() // 2, geo.top() + 24)
        self.show()
        self.raise_()
        self.timer.start(1400)
