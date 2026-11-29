from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QPoint, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QAbstractItemView, QListWidget, QStyle, QStyledItemDelegate

from .controls import clock
from .mpv import Mpv, MpvError
from .theme import COLORS, make_icon, title_lines

THUMB_WIDTH = 104
THUMB_HEIGHT = 58
ROW_HEIGHT = 76
PREVIEW_CACHE_LIMIT = 96
PREVIEW_FILTER = "scale=240:136:force_original_aspect_ratio=decrease:force_divisible_by=2:flags=fast_bilinear"


@dataclass
class Preview:
    image: QImage = field(default_factory=QImage)
    duration: float = 0
    isMissing: bool = False


def loadPreview(path: Path) -> Preview:
    decoder = None
    try:
        if not path.is_file():
            return Preview(isMissing=True)
        decoder = Mpv(None, frame_filter=PREVIEW_FILTER)
        decoder.command("loadfile", str(path), "replace", 0, "start=5%")
        if decoder.waitForFrame():
            duration = decoder.get("duration", 0) or 0
            image = decoder.screenshot(240, 136, Qt.AspectRatioMode.KeepAspectRatio)
            return Preview(image, duration)
    except (MpvError, OSError):
        pass
    finally:
        if decoder is not None:
            decoder.close()
    return Preview()


class QueueDelegate(QStyledItemDelegate):
    def __init__(self, queue):
        super().__init__(queue)
        self.queue = queue
        self.placeholder = make_icon("screen", 23, "muted")

    def sizeHint(self, option, index):
        return QSize(0, ROW_HEIGHT)

    def paint(self, painter, option, index):
        path = index.data(Qt.ItemDataRole.UserRole)
        preview = self.queue.previews.get(path)
        isPlaying = path == self.queue.playingPath
        row = QRectF(option.rect).adjusted(0, 2, 0, -2)
        state = option.state
        painter.save()
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        painter.setPen(Qt.PenStyle.NoPen)
        if isPlaying or state & (QStyle.StateFlag.State_MouseOver | QStyle.StateFlag.State_Selected):
            painter.setBrush(QColor(COLORS["selection" if isPlaying else "field"]))
            painter.drawRoundedRect(row, 7, 7)
        if state & QStyle.StateFlag.State_HasFocus and self.queue.hasFocus():
            painter.setPen(QPen(QColor(COLORS["accent"]), 1))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(row.adjusted(.5, .5, -.5, -.5), 7, 7)

        thumbnail = QRectF(row.left() + 7, row.center().y() - THUMB_HEIGHT / 2, THUMB_WIDTH, THUMB_HEIGHT)
        self._drawPreview(painter, thumbnail, preview, option.font)

        name = str(index.data(Qt.ItemDataRole.DisplayRole)).replace("\n", " ")
        left = thumbnail.right() + 11
        width = max(0, round(row.right() - left - 9))
        nameFont = QFont(option.font)
        nameFont.setWeight(QFont.Weight.DemiBold)
        nameFont.setPixelSize(13)
        painter.setFont(nameFont)
        painter.setPen(QColor(COLORS["accent" if isPlaying else "text"]))
        lines = title_lines(name, nameFont, width, wrap=True)
        for offset, line in enumerate(lines):
            painter.drawText(QRectF(left, thumbnail.top() + 2 + offset * 17, width, 17),
                             Qt.AlignmentFlag.AlignVCenter, line)

        if preview is not None and preview.isMissing:
            caption = self.tr("文件已移动或删除")
        elif isPlaying:
            caption = self.tr("当前视频")
        else:
            caption = Path(path).suffix.lstrip(".").upper()
        self._drawCaption(painter, QRectF(left, thumbnail.bottom() - 17, width, 17), caption, option.font)
        painter.restore()

    def _drawPreview(self, painter, rect, preview, font):
        clip = QPainterPath()
        clip.addRoundedRect(rect, 5, 5)
        painter.save()
        painter.setClipPath(clip)
        painter.fillRect(rect, QColor(COLORS["field"]))
        if preview is None or preview.image.isNull():
            icon = rect.toAlignedRect()
            icon.setSize(QSize(23, 23))
            icon.moveCenter(rect.center().toPoint())
            self.placeholder.paint(painter, icon)
        else:
            image = preview.image
            scale = max(rect.width() / image.width(), rect.height() / image.height())
            source = QRectF(0, 0, rect.width() / scale, rect.height() / scale)
            source.moveCenter(QRectF(image.rect()).center())
            painter.drawImage(rect, image, source)
        if preview is not None and preview.duration > 0:
            timestamp = clock(preview.duration)
            small = QFont(font)
            small.setPixelSize(11)
            small.setWeight(QFont.Weight.DemiBold)
            painter.setFont(small)
            width = QFontMetrics(small).horizontalAdvance(timestamp) + 9
            badge = QRectF(rect.left() + 4, rect.bottom() - 19, width, 15)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(0, 0, 0, 193))
            painter.drawRoundedRect(badge, 3, 3)
            painter.setPen(QColor(COLORS["text"]))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, timestamp)
        painter.restore()

    def _drawCaption(self, painter, rect, caption, font):
        small = QFont(font)
        small.setPixelSize(11)
        painter.setFont(small)
        painter.setPen(QColor(COLORS["muted"]))
        text = QFontMetrics(small).elidedText(caption, Qt.TextElideMode.ElideRight, round(rect.width()))
        painter.drawText(rect, Qt.AlignmentFlag.AlignVCenter, text)


class QueueView(QListWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.playingPath = ""
        self.previews = OrderedDict()
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="video-preview")
        self._job = None
        self._isClosed = False
        self._previewTimer = QTimer(self, interval=90, singleShot=True)
        self._previewTimer.timeout.connect(self._loadVisible)
        self.setObjectName("queue")
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setItemDelegate(QueueDelegate(self))
        self.verticalScrollBar().valueChanged.connect(self.refreshPreviews)

    def setPlaying(self, path):
        self.playingPath = str(path) if path is not None else ""
        self.viewport().update()

    def invalidatePreview(self, path):
        key = str(path)
        preview = self.previews.get(key)
        if preview is not None and (preview.isMissing or preview.image.isNull()):
            self.previews.pop(key)
            self.refreshPreviews()

    def refreshPreviews(self):
        if not self._isClosed and self.isVisible() and not self._previewTimer.isActive():
            self._previewTimer.start()

    def showEvent(self, event):
        super().showEvent(event)
        self.refreshPreviews()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.refreshPreviews()

    def _loadVisible(self):
        if self._job is not None:
            path, job = self._job
            if not job.done():
                self.refreshPreviews()
                return
            self._job = None
            self.previews[path] = job.result()
            if len(self.previews) > PREVIEW_CACHE_LIMIT:
                self.previews.popitem(last=False)
            self.viewport().update()

        if not self.isVisible():
            return
        first = self.indexAt(QPoint(3, 0))
        if not first.isValid():
            return
        stop = min(self.count(), first.row() + self.viewport().height() // ROW_HEIGHT + 2)
        for row in range(first.row(), stop):
            path = self.item(row).data(Qt.ItemDataRole.UserRole)
            if path in self.previews:
                self.previews.move_to_end(path)
            else:
                self._job = path, self._pool.submit(loadPreview, Path(path))
                self.refreshPreviews()
                return

    def shutdown(self):
        self._isClosed = True
        self._previewTimer.stop()
        self._pool.shutdown(wait=False, cancel_futures=True)
