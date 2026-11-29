from PySide6.QtCore import QTimer, Qt, Signal
from PySide6.QtWidgets import QApplication, QWidget


class VideoSurface(QWidget):
    clicked = Signal()
    doubleClicked = Signal()
    menuRequested = Signal(object, object)
    wheelMoved = Signal(int)
    visibilityChanged = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("canvas")
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.customContextMenuRequested.connect(
            lambda pos: self.menuRequested.emit(pos, self.mapToGlobal(pos))
        )
        self.clickTimer = QTimer(self)
        self.clickTimer.setSingleShot(True)
        self.clickTimer.timeout.connect(self.clicked.emit)

    def showEvent(self, event):
        super().showEvent(event)
        self.visibilityChanged.emit()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clickTimer.start(QApplication.doubleClickInterval())
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clickTimer.stop()
            self.doubleClicked.emit()
            event.accept()
        else:
            super().mouseDoubleClickEvent(event)

    def wheelEvent(self, event):
        steps = int(event.angleDelta().y() / 120)
        if steps:
            self.wheelMoved.emit(steps)
            event.accept()
        else:
            super().wheelEvent(event)
