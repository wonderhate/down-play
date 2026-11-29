from __future__ import annotations

import sys
from threading import Thread

from PySide6.QtCore import QObject, Qt, Signal, Slot

if sys.platform == "win32":
    import ctypes as c
    from ctypes import wintypes
    from time import sleep

    user32 = c.WinDLL("user32", use_last_error=True)
    kernel32 = c.WinDLL("kernel32", use_last_error=True)
    user32.GetClipboardSequenceNumber.restype = wintypes.DWORD
    user32.OpenClipboard.argtypes = [wintypes.HWND]
    user32.OpenClipboard.restype = wintypes.BOOL
    user32.CloseClipboard.restype = wintypes.BOOL
    user32.GetClipboardData.argtypes = [wintypes.UINT]
    user32.GetClipboardData.restype = wintypes.HANDLE
    kernel32.GlobalLock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalLock.restype = c.c_void_p
    kernel32.GlobalUnlock.argtypes = [wintypes.HANDLE]
    kernel32.GlobalUnlock.restype = wintypes.BOOL
    kernel32.GlobalSize.argtypes = [wintypes.HANDLE]
    kernel32.GlobalSize.restype = c.c_size_t
    CF_UNICODETEXT = 13

    def readWindowsText() -> str:
        for _ in range(4):
            if user32.OpenClipboard(None):
                break
            sleep(.03)
        else:
            return ""
        try:
            memory = user32.GetClipboardData(CF_UNICODETEXT)
            if not memory or not (address := kernel32.GlobalLock(memory)):
                return ""
            try:
                data = c.string_at(address, kernel32.GlobalSize(memory))
                return data.decode("utf-16-le", errors="replace").partition("\0")[0]
            finally:
                kernel32.GlobalUnlock(memory)
        finally:
            user32.CloseClipboard()


class ClipboardReader(QObject):
    textReady = Signal(str)
    _readReady = Signal(object, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._reading = False
        self._readReady.connect(self._onReadReady, Qt.ConnectionType.QueuedConnection)

    def request(self, clipboard) -> None:
        if sys.platform != "win32":
            self.textReady.emit(clipboard.text())
        elif not self._reading:
            self._reading = True
            sequence = user32.GetClipboardSequenceNumber()
            Thread(target=self._read, args=(sequence,), daemon=True, name="clipboard-reader").start()

    def _read(self, sequence: int) -> None:
        try:
            text = readWindowsText()
        except (OSError, ValueError):
            text = ""
        try:
            self._readReady.emit(sequence, text)
        except RuntimeError:
            pass

    @Slot(object, str)
    def _onReadReady(self, sequence: int, text: str) -> None:
        self._reading = False
        if sequence == user32.GetClipboardSequenceNumber():
            self.textReady.emit(text)
        else:
            self.request(None)
