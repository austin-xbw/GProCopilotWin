"""GPro Copilot for Windows —— 入口。"""

from __future__ import annotations

import os
import socket
import sys
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from ui.hud import CapsuleHUD
from ui.tray import TrayIcon
from ui.window import MainWindow


def _single_instance() -> socket.socket | None:
    """单实例锁，重复启动直接退出。"""
    lock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        lock.bind(("127.0.0.1", 39879))
        lock.listen(1)
        return lock
    except OSError:
        return None


def main() -> int:
    lock = _single_instance()
    if lock is None:
        return 0

    QApplication.setHighDpiScaleFactorRoundingPolicy(
        Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QApplication(sys.argv)
    app.setApplicationName("GPro Copilot")
    app.setQuitOnLastWindowClosed(False)

    icon_path = ROOT / "assets" / "icon.ico"
    from PyQt6.QtGui import QIcon
    icon = QIcon(str(icon_path)) if icon_path.exists() else QIcon()

    win = MainWindow(icon)
    tray = TrayIcon(win)
    hud = CapsuleHUD()
    win.attach_tray(tray)
    win.attach_hud(hud)
    tray.show_message("GPro Copilot 已启动", "点击托盘图标打开显示器控制面板")
    win.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
