"""线程安全的应用日志：内存缓冲 + 按天轮转的磁盘文件。"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from pathlib import Path

from .credentials import APP_DIR
from .diagnostics import LogRedactor

LOG_DIR = APP_DIR / "logs"
MAX_MEMORY_LINES = 1000
KEEP_DAYS = 7


class AppLogger:
    def __init__(self, directory: Path = LOG_DIR):
        self.dir = Path(directory)
        self.dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._buffer: deque[str] = deque(maxlen=MAX_MEMORY_LINES)
        self._cleanup()

    def _cleanup(self) -> None:
        cutoff = time.time() - KEEP_DAYS * 86400
        try:
            for p in self.dir.glob("GProCopilotWin-*.log"):
                if p.stat().st_mtime < cutoff:
                    p.unlink(missing_ok=True)
        except OSError:
            pass

    def _path(self) -> Path:
        return self.dir / f"GProCopilotWin-{time.strftime('%Y%m%d')}.log"

    def log(self, level: str, msg: str) -> str:
        # 写入前统一脱敏：Token、deviceId、本机用户目录不落盘
        msg = LogRedactor.redact(str(msg))
        line = f"{time.strftime('%H:%M:%S')} [{level}] {msg}"
        with self._lock:
            self._buffer.append(line)
            try:
                with open(self._path(), "a", encoding="utf-8") as f:
                    f.write(line + "\n")
            except OSError:
                pass
        return line

    def lines(self, n: int | None = None) -> list[str]:
        with self._lock:
            items = list(self._buffer)
        return items[-n:] if n else items

    def text(self, n: int | None = None) -> str:
        return "\n".join(self.lines(n))

    def export_to(self, path: str | Path) -> None:
        with self._lock:
            content = "\n".join(self._buffer) + "\n"
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)

    def read_merged_log(self, keep_lines: int = 2000) -> str:
        """按时间顺序合并最近两天的磁盘日志，返回原始文本（未脱敏）。

        磁盘不可用或为空时回退内存缓冲；导出链路在最终出口统一脱敏。
        """
        chunks: list[str] = []
        try:
            files = sorted(self.dir.glob("GProCopilotWin-*.log"), key=lambda p: p.name)[-2:]
        except OSError:
            files = []
        for p in files:
            try:
                chunks.append(p.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                continue
        lines = [ln for ln in "".join(chunks).splitlines() if ln.strip()]
        if not lines:
            with self._lock:
                lines = list(self._buffer)
        lines = [ln for ln in lines if ln.strip()][-max(1, keep_lines):]
        return ("\n".join(lines) + "\n") if lines else ""


LOGGER = AppLogger()
