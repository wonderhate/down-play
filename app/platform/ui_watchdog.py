from __future__ import annotations

import faulthandler
from datetime import datetime
from pathlib import Path
from threading import Event, Thread
from time import monotonic

from PySide6.QtCore import QObject, QTimer


class UiWatchdog(QObject):
    def __init__(self, path: Path, parent=None, *, timeout: float = 4):
        super().__init__(parent)
        self._path = path
        self._timeout = timeout
        self._lastBeat = monotonic()
        self._stopped = Event()
        self._timer = QTimer(self, interval=250)
        self._timer.timeout.connect(self._beat)
        self._timer.start()
        Thread(target=self._watch, daemon=True, name="ui-watchdog").start()

    def _beat(self) -> None:
        self._lastBeat = monotonic()

    def _watch(self) -> None:
        recordedBeat = None
        while not self._stopped.wait(min(1, self._timeout / 2)):
            beat = self._lastBeat
            lag = monotonic() - beat
            if lag < self._timeout or beat == recordedBeat:
                continue
            recordedBeat = beat
            try:
                if self._path.exists() and self._path.stat().st_size >= 256 * 1024:
                    self._path.replace(self._path.with_suffix(".1.log"))
                with self._path.open("a", encoding="utf-8") as report:
                    report.write(f"{datetime.now().isoformat(timespec='seconds')} UI stalled for {lag:.1f}s\n")
                    report.flush()
                    faulthandler.dump_traceback(file=report)
                    report.write("\n")
            except OSError:
                pass

    def stop(self) -> None:
        self._timer.stop()
        self._stopped.set()
