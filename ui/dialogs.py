"""Apple 风格模态弹窗：圆角容器、清晰字段层级与中文操作按钮。"""

from __future__ import annotations

from PyQt6.QtCore import Qt, QPoint, QSize
from PyQt6.QtGui import QColor, QPainter, QPainterPath
from PyQt6.QtWidgets import (
    QDialog, QFormLayout, QFrame, QHBoxLayout, QLabel,
    QPushButton, QVBoxLayout, QWidget,
)

from .icons import IconLabel, make_icon
from .widgets import StyledComboBox


class AppleDialog(QDialog):
    """无边框圆角弹窗，不透明自绘背景，避免 DWM 透明合成残影。"""

    def __init__(self, title: str, subtitle: str = "", parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.WindowType.Dialog | Qt.WindowType.FramelessWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setModal(True)
        self._drag_pos: QPoint | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        shell = QFrame()
        shell.setObjectName("DialogShell")
        inner = QVBoxLayout(shell)
        inner.setContentsMargins(24, 20, 24, 20)
        inner.setSpacing(16)

        head = QHBoxLayout()
        head.setSpacing(10)
        from .theme import current_palette
        c = current_palette()
        icon_box = QFrame()
        icon_box.setObjectName("DialogIcon")
        icon_box.setFixedSize(30, 30)
        ib = QHBoxLayout(icon_box)
        ib.setContentsMargins(0, 0, 0, 0)
        ib.addWidget(IconLabel("monitor", c["accent"], 17), 0, Qt.AlignmentFlag.AlignCenter)
        head.addWidget(icon_box)
        col = QVBoxLayout()
        col.setSpacing(2)
        t = QLabel(title)
        t.setObjectName("DialogTitle")
        col.addWidget(t)
        if subtitle:
            s = QLabel(subtitle)
            s.setObjectName("CardSubtitle")
            col.addWidget(s)
        head.addLayout(col, 1)
        close = QPushButton()
        close.setObjectName("DialogClose")
        close.setFixedSize(28, 28)
        close.setIcon(make_icon("close", c["sub"], 14))
        close.setIconSize(QSize(14, 14))
        close.setToolTip("关闭")
        close.clicked.connect(self.reject)
        head.addWidget(close)
        inner.addLayout(head)

        self.form = QFormLayout()
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.setHorizontalSpacing(16)
        self.form.setVerticalSpacing(10)
        self.form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        inner.addLayout(self.form)

        actions = QHBoxLayout()
        actions.setSpacing(10)
        actions.addStretch(1)
        self.btn_cancel = QPushButton("取消")
        self.btn_cancel.setObjectName("Chip")
        self.btn_cancel.clicked.connect(self.reject)
        self.btn_ok = QPushButton("保存")
        self.btn_ok.setObjectName("Primary")
        self.btn_ok.clicked.connect(self._on_ok)
        actions.addWidget(self.btn_cancel)
        actions.addWidget(self.btn_ok)
        inner.addLayout(actions)
        outer.addWidget(shell)

    def _on_ok(self) -> None:
        if self.validate():
            self.accept()

    def validate(self) -> bool:
        return True

    def add_row(self, label: str, widget: QWidget) -> None:
        lbl = QLabel(label)
        lbl.setObjectName("DialogField")
        self.form.addRow(lbl, widget)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._drag_pos = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag_pos is not None and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_pos)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag_pos = None
        super().mouseReleaseEvent(event)


class ConfirmDialog(AppleDialog):
    """破坏性操作确认：清晰说明影响范围，危险操作使用红色主按钮。"""

    def __init__(self, title: str, message: str, confirm_text: str = "确定",
                 danger: bool = False, parent=None):
        super().__init__(title, "", parent)
        self.setMinimumWidth(380)
        lbl = QLabel(message)
        lbl.setWordWrap(True)
        self.form.addRow(lbl)
        self.btn_ok.setText(confirm_text)
        if danger:
            self.btn_ok.setObjectName("Danger")


def styled_combo(options: list[tuple[str, object]], value=None) -> StyledComboBox:
    combo = StyledComboBox()
    for text, val in options:
        combo.addItem(text, val)
    if value is not None:
        idx = combo.findData(value)
        if idx >= 0:
            combo.setCurrentIndex(idx)
    return combo
