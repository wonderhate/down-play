from __future__ import annotations

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication

from app.platform.clipboard import ClipboardReader


class ClipboardListener(QObject):
    urlsDetected = Signal(list)
    textReady = Signal(str)

    def __init__(self, matchPassive, parent=None):
        super().__init__(parent)
        self._matchPassive = matchPassive
        self._clipboard = None
        self._enabled = False
        self._selfCopied = False
        self._shouldDetect = False
        self._lastUrls: tuple[str, ...] = ()
        self._reader = ClipboardReader(self)
        self._reader.textReady.connect(self._onTextReady)

    def setUrls(self, urls: list[str]) -> None:
        if self._enabled:
            self._selfCopied = True
        QApplication.clipboard().setText("\n".join(urls))

    def setEnabled(self, enabled: bool) -> None:
        if self._clipboard is None:
            self._clipboard = QApplication.clipboard()

        if enabled and not self._enabled:
            self._clipboard.dataChanged.connect(self._onDataChanged)
        elif not enabled and self._enabled:
            self._clipboard.dataChanged.disconnect(self._onDataChanged)
            self._shouldDetect = False
        self._enabled = enabled

    def requestText(self) -> None:
        self._reader.request(self._clipboard or QApplication.clipboard())

    def _onDataChanged(self) -> None:
        if self._selfCopied:
            self._selfCopied = False
            self._shouldDetect = False
            return

        self._shouldDetect = True
        self.requestText()

    def _onTextReady(self, text: str) -> None:
        shouldDetect = self._enabled and self._shouldDetect
        self._shouldDetect = False
        self.textReady.emit(text)
        if not shouldDetect:
            return
        urls = [url for line in text.splitlines()
                if (url := line.strip()) and self._matchPassive(url)]
        if not urls:
            return

        if QApplication.platformName() == "wayland":
            snapshot = tuple(urls)
            if snapshot == self._lastUrls:
                return
            self._lastUrls = snapshot

        self.urlsDetected.emit(urls)
