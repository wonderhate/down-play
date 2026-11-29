from bisect import bisect_right
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from math import copysign, cos, radians
import re
from time import monotonic

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPen

from . import bas
from .blend import BitmapBlender, DanmakuSurface
from .comments import bounded, number
from .layout import Timeline
from .mpv import PortraitFrames, app_root


@lru_cache(maxsize=96)
def font_for(family, size, bold):
    font = QFont(family)
    font.setPixelSize(size)
    font.setBold(bold)
    return font


@lru_cache(maxsize=2048)
def text_metrics(text, family, size, bold):
    metrics = QFontMetricsF(QFont(font_for(family, size, bold)))
    lines = text.replace("\t", "  ").split("\n")[:8]
    widths = [metrics.horizontalAdvance(line) for line in lines]
    pad = max(2, round(size * .11))
    return max(widths, default=0) + 2 * pad, len(lines) * metrics.lineSpacing() + 2 * pad, pad


def measure(text, size, settings):
    return text_metrics(text, settings.font, size, settings.bold)[:2]


@lru_cache(maxsize=512)
def text_outline(text, family, size, bold):
    path = QPainterPath()
    font = QFont(font_for(family, size, bold))
    metrics = QFontMetricsF(font)
    _, _, pad = text_metrics(text, family, size, bold)
    for index, line in enumerate(text.replace("\t", "  ").split("\n")[:8]):
        path.addText(pad, pad + metrics.ascent() + index * metrics.lineSpacing(), font, line)
    return path


def paint_text(painter, text, family, size, bold, color, edge, edge_color=None, edge_width=None):
    paintTextPath(painter, text_outline(text, family, size, bold), size, color, edge, edge_color, edge_width)


def paintTextPath(painter, path, size, color, edge, edgeColor=None, edgeWidth=None):
    fill = QColor.fromRgb(color & 0xffffff)
    shadow = edgeColor or (QColor(238, 238, 238, 235) if fill.lightness() < 45 else QColor(0, 0, 0, 235))
    if edge == "shadow":
        painter.translate(size * .075, size * .075)
        painter.fillPath(path, shadow)
        painter.translate(-size * .075, -size * .075)
    elif edge in ("outline", "heavy"):
        stroke = edgeWidth if edgeWidth is not None else max(1.25, size * (.16 if edge == "heavy" else .095))
        if stroke > 0:
            pen = QPen(shadow, stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.strokePath(path, pen)
    painter.fillPath(path, fill)


@dataclass(frozen=True, slots=True)
class SpriteStyle:
    text: str
    family: str
    size: int
    bold: bool
    color: int
    edge: str
    scale: float


@dataclass(frozen=True, slots=True)
class Sprite:
    image: QImage
    bounds: QRect


@dataclass(frozen=True, slots=True)
class PlacementImage:
    count: int
    width: float
    image: QImage | None
    originY: int
    left: int
    top: int
    right: int
    bottom: int


def buildSprite(style):
    path = QPainterPath(text_outline(style.text, style.family, style.size, style.bold))
    margin = max(2, style.size * .09 + 1)
    ink = path.boundingRect().adjusted(-margin, -margin, margin, margin)
    scale = style.scale
    bounds = QRectF(ink.x() * scale, ink.y() * scale, ink.width() * scale, ink.height() * scale).toAlignedRect()
    if bounds.width() * bounds.height() * 4 > 1024 * 1024:
        return Sprite(QImage(), bounds)
    fill = QColor.fromRgb(style.color & 0xffffff)
    glyphs = QImage(bounds.size(), QImage.Format.Format_ARGB32_Premultiplied)
    glyphs.fill(Qt.GlobalColor.transparent)
    font = QFont(font_for(style.family, style.size, style.bold))
    metrics = QFontMetricsF(font)
    _, _, pad = text_metrics(style.text, style.family, style.size, style.bold)
    painter = QPainter(glyphs)
    painter.translate(-bounds.x(), -bounds.y())
    painter.scale(scale, scale)
    painter.setFont(font)
    painter.setPen(fill)
    for index, line in enumerate(style.text.replace("\t", "  ").split("\n")[:8]):
        painter.drawText(QPointF(pad, pad + metrics.ascent() + index * metrics.lineSpacing()), line)
    painter.end()
    if style.edge == "none":
        return Sprite(glyphs, bounds)

    shadow = QColor(238, 238, 238, 235) if fill.lightness() < 45 else QColor(0, 0, 0, 235)
    edge = glyphs.copy()
    painter = QPainter(edge)
    painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceIn)
    painter.fillRect(edge.rect(), shadow)
    painter.end()

    image = QImage(bounds.size(), QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    painter = QPainter(image)
    if style.edge == "shadow":
        shift = round(style.size * scale * .075)
        painter.drawImage(shift, shift, edge)
    else:
        radius = max(1, round(style.size * scale * (.08 if style.edge == "heavy" else .0475)))
        diagonal = max(1, round(radius * .707))
        for dx, dy in ((-radius, 0), (radius, 0), (0, -radius), (0, radius),
                       (-diagonal, -diagonal), (-diagonal, diagonal), (diagonal, -diagonal), (diagonal, diagonal)):
            painter.drawImage(dx, dy, edge)
    painter.drawImage(0, 0, glyphs)
    painter.end()
    return Sprite(image, bounds)


def buildSprites(styles):
    return [(style, buildSprite(style)) for style in styles]


class SpriteCache:
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="danmaku-glyphs")
        self.job = None
        self.images = OrderedDict()
        self.bytes = 0

    def store(self, style, sprite):
        self.images[style] = sprite
        self.bytes += max(512, sprite.image.sizeInBytes())
        while self.bytes > 24 * 1024 * 1024:
            _, old = self.images.popitem(last=False)
            self.bytes -= max(512, old.image.sizeInBytes())

    def get(self, style):
        sprite = self.images.get(style)
        if sprite is None:
            sprite = buildSprite(style)
            self.store(style, sprite)
        else:
            self.images.move_to_end(style)
        return sprite

    def collect(self):
        if self.job is not None and self.job.done():
            job, self.job = self.job, None
            for style, sprite in job.result():
                if style not in self.images:
                    self.store(style, sprite)

    def preload(self, styles):
        missing = tuple(dict.fromkeys(style for style in styles if style not in self.images))[:8]
        if missing:
            self.job = self.pool.submit(buildSprites, missing)

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)


def position_at(motion, elapsed):
    progress = bounded((elapsed - motion.delay) / max(.001, motion.travel), 0, 1)
    if len(motion.path) >= 2:
        durations = [0.0]
        for start, end in zip(motion.path, motion.path[1:]):
            durations.append(durations[-1] + ((end[0] - start[0]) ** 2 + (end[1] - start[1]) ** 2) ** .5)
        target = durations[-1] * progress
        for index, end in enumerate(durations[1:]):
            if target <= end:
                start = durations[index]
                fraction = (target - start) / max(.000001, end - start)
                first, second = motion.path[index:index + 2]
                return tuple(origin + (destination - origin) * fraction for origin, destination in zip(first, second))
    return (motion.start_x + (motion.end_x - motion.start_x) * progress,
            motion.start_y + (motion.end_y - motion.start_y) * progress)


def rotation_factor(degrees):
    ratio = cos(radians(degrees % 360))
    return copysign(max(.025, abs(ratio)), ratio)


def paint_advanced(painter, place, when, width, height, settings):
    comment = place.comment
    motion = comment.motion
    progress = bounded((when - place.start) / (place.end - place.start), 0, 1)
    x, y = position_at(motion, progress * motion.duration)
    opacity = motion.alpha_from + (motion.alpha_to - motion.alpha_from) * progress
    painter.save()
    painter.translate(x * width, y * height)
    painter.rotate(motion.rotate_z)
    painter.scale(rotation_factor(motion.rotate_y), 1)
    painter.setOpacity(opacity)
    paint_text(painter, comment.text, motion.font or settings.font, place.font_size, settings.bold,
               comment.color, settings.edge if motion.stroke else "none")
    painter.restore()


PATH_TOKEN = re.compile(r"[A-Za-z]|[-+]?(?:\d*\.\d+|\d+)")
PATH_OPERANDS = {"M": 2, "L": 2, "H": 1, "V": 1, "Q": 4, "C": 6}


@lru_cache(maxsize=64)
def simple_path(source):
    path = QPainterPath()
    tokens = PATH_TOKEN.findall(source[:16384])
    index = 0
    mode = ""
    while index < len(tokens):
        if tokens[index].isalpha():
            mode = tokens[index]
            index += 1
        if mode.upper() == "Z":
            path.closeSubpath()
            mode = ""
            continue
        count = PATH_OPERANDS.get(mode.upper(), 0)
        args = tokens[index:index + count]
        if not count or len(args) != count or any(arg.isalpha() for arg in args):
            break
        values = list(map(number, args))
        index += count
        relative = mode.islower()
        current = path.currentPosition()
        command = mode.upper()
        if command == "H":
            path.lineTo(values[0] + (current.x() if relative else 0), current.y())
        elif command == "V":
            path.lineTo(current.x(), values[0] + (current.y() if relative else 0))
        else:
            if relative:
                values = [coordinate + (current.x() if offset % 2 == 0 else current.y())
                          for offset, coordinate in enumerate(values)]
            if command == "M":
                path.moveTo(*values)
                mode = "l" if relative else "L"
            elif command == "L":
                path.lineTo(*values)
            elif command == "Q":
                path.quadTo(*values)
            else:
                path.cubicTo(*values)
    return path


def paint_bas(painter, place, when, width, height, settings):
    local_scale = place.font_size / max(1, place.comment.size)
    elapsed = (when - place.start) * 30 / (place.end - place.start)
    scene = sorted(bas.scene(place.comment.bas, elapsed, width, height),
                   key=lambda element: number(element[1]["zIndex"]))
    for kind, props in scene:
        painter.save()
        painter.translate(bas.dimension(props["x"], width), bas.dimension(props["y"], height))
        scale = bounded(number(props["scale"], 1), -10, 10)
        painter.rotate(number(props["rotateZ"]) % 360)
        painter.scale(scale * rotation_factor(number(props["rotateY"])),
                      scale * rotation_factor(number(props["rotateX"])))
        painter.setOpacity(bounded(number(props["alpha"], 1), 0, 1))
        if kind == "path":
            path = simple_path(str(props.get("d", "")))
            painter.fillPath(path, QColor.fromRgb(int(number(props.get("fillColor"), 0xffffff)) & 0xffffff))
            if number(props.get("borderWidth")) > 0:
                painter.strokePath(path, QPen(QColor.fromRgb(int(number(props.get("borderColor"))) & 0xffffff),
                                              bounded(number(props["borderWidth"]), 0, 50)))
        else:
            text = str(props.get("content", props.get("text", "")))[:4096]
            family = str(props.get("fontFamily", settings.font))
            size = round(bounded(bas.dimension(props["fontSize"], height, 25) * local_scale, 8, 180))
            bold = bool(props.get("bold", settings.bold))
            rect_width, rect_height, _ = text_metrics(text, family, size, bold)
            painter.translate(-bas.dimension(props.get("anchorX"), 1) * rect_width,
                              -bas.dimension(props.get("anchorY"), 1) * rect_height)
            color = int(number(props["color"], 0xffffff))
            edge_color = QColor.fromRgb(int(number(props["strokeColor"])) & 0xffffff) if "strokeColor" in props else None
            paint_text(painter, text, family, size, bold, color, settings.edge, edge_color,
                       bounded(number(props["strokeWidth"]), 0, 50) if "strokeWidth" in props else None)
        painter.restore()


def composeBitmap(bitmap, left, top, draws, mask, videoSize, when, scale, settings):
    bitmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(bitmap)
    painter.translate(-left, -top)
    for drawable, x, y in draws:
        if isinstance(drawable, QImage):
            painter.drawImage(x, y, drawable)
            continue
        place = drawable
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(x, y)
        painter.scale(scale, scale)
        width, height = videoSize.width() / scale, videoSize.height() / scale
        if place.comment.motion:
            paint_advanced(painter, place, when, width, height, settings)
        elif place.comment.kind == "bas":
            paint_bas(painter, place, when, width, height, settings)
        else:
            paint_text(painter, place.text, settings.font, place.font_size, settings.bold,
                       place.comment.color, settings.edge)
        painter.restore()
    bounds = QRect(left, top, bitmap.width(), bitmap.height())
    if not mask.isNull():
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
        if mask.size() == videoSize:
            painter.drawImage(bounds.topLeft(), mask, bounds)
        else:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(QRectF(0, 0, videoSize.width(), videoSize.height()), mask)
    if settings.opacity < 100:
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
        painter.fillRect(bounds, QColor(255, 255, 255, round(settings.opacity * 255 / 100)))
    painter.end()


class PortraitMask:
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="portrait")
        self.future = None
        self.session = None
        self.frames = PortraitFrames()
        self.mask = QImage()
        self.videoSize = QSize()
        self.generation = 0
        self.next_at = 0
        self.position = None
        self.error = ""
        self.ready = False
        self.isSampling = False
        self.isPaused = True

    def reset(self):
        self.suspend()
        self.generation += 1
        self.mask = QImage()
        self.videoSize = QSize()
        self.position = None
        self.next_at = 0
        self.error = ""
        self.ready = False

    def suspend(self):
        if self.isSampling:
            self.isSampling = False
            self.pool.submit(self.frames.setPaused, True)

    def infer(self, path, time, rate, paused, generation, videoSize):
        import numpy as np
        import onnxruntime as ort

        if self.session is None:
            options = ort.SessionOptions()
            options.intra_op_num_threads = 2
            options.inter_op_num_threads = 1
            options.log_severity_level = 3
            model = app_root() / "runtime" / "human_segmentation_pphumanseg_2023mar.onnx"
            if not model.is_file():
                raise FileNotFoundError("人像识别模型缺失，请使用完整的 Down Play 安装包或便携版。")
            self.session = ort.InferenceSession(str(model), sess_options=options, providers=["CPUExecutionProvider"])
        frame = self.frames.capture(path, time, rate, paused)
        if frame.isNull():
            return generation, None
        data = np.frombuffer(frame.constBits(), dtype=np.uint8).reshape(192, 192, 4)
        tensor = np.ascontiguousarray(data[:, :, :3].astype(np.float32).transpose(2, 0, 1)[None] / 127.5 - 1)
        scores = self.session.run(None, {self.session.get_inputs()[0].name: tensor})[0]
        alpha = np.ascontiguousarray(np.where(scores[0, 1] > scores[0, 0], 255, 0), dtype=np.uint8)
        mask = QImage(alpha.tobytes(), 192, 192, 192, QImage.Format.Format_Alpha8)
        mask = mask.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        return generation, mask.scaled(videoSize, Qt.AspectRatioMode.IgnoreAspectRatio,
                                       Qt.TransformationMode.SmoothTransformation)

    def update(self, path, time, rate, paused, videoSize):
        if self.future and self.future.done():
            try:
                generation, mask = self.future.result()
                if generation == self.generation and mask is not None:
                    self.mask = mask
                    self.ready = True
            except Exception as error:
                self.error = str(error)
                self.suspend()
            self.future = None
        now = monotonic()
        if (not self.future and not self.error and now >= self.next_at
                and (time != self.position or not self.ready or videoSize != self.videoSize
                     or paused != self.isPaused or not self.isSampling)):
            self.isSampling = True
            self.isPaused = paused
            self.position = time
            self.videoSize = videoSize
            self.next_at = now + (.15 if not paused else .35)
            self.future = self.pool.submit(self.infer, path, time, rate, paused, self.generation, videoSize)
        return self.mask

    def close(self):
        self.isSampling = False
        self.pool.shutdown(wait=True, cancel_futures=True)
        self.frames.close()


class Overlay:
    def __init__(self, mpv, windowId):
        self.mpv = mpv
        self.timeline = Timeline(measure)
        self.portrait = PortraitMask()
        self.sprites = SpriteCache()
        self.blender = BitmapBlender()
        self.surface = DanmakuSurface(self.blender.library, windowId)
        self.placementImages = {}
        self.spriteScale = None
        self.region = None
        self.hitMask = QImage()
        self.hit_boxes = []
        self.last_render = None

    def replace(self, comments):
        self.timeline.replace(comments)
        self.last_render = None

    def invalidate(self):
        self.last_render = None

    def clear(self):
        self.portrait.suspend()
        self.region = None
        self.hitMask = QImage()
        self.hit_boxes.clear()
        self.last_render = None
        self.placementImages.clear()
        self.surface.clear()
        self.mpv.clear_bitmap()

    def detach(self):
        self.clear()
        self.surface.close()

    def close(self):
        self.blender.close()
        self.sprites.close()
        self.portrait.close()

    def hit(self, position, surface):
        if self.region is None:
            return None
        left, top, width, height, osdWidth, osdHeight = self.region
        x = position.x() * osdWidth / max(1, surface.width()) - left
        y = position.y() * osdHeight / max(1, surface.height()) - top
        if not self.hitMask.isNull() and 0 <= x < width and 0 <= y < height:
            maskX = int(x * self.hitMask.width() / width)
            maskY = int(y * self.hitMask.height() / height)
            if self.hitMask.pixelColor(maskX, maskY).alpha() >= 128:
                return None
        return next((comment for x1, y1, x2, y2, comment in reversed(self.hit_boxes)
                     if x1 <= x < x2 and y1 <= y < y2), None)

    def preload(self, when, height, scale, settings):
        start = bisect_right(self.timeline.times, when)
        end = bisect_right(self.timeline.times, when + .75, lo=start)
        self.sprites.preload(
            SpriteStyle(comment.text, settings.font, self.timeline.fontSize(comment, height),
                        settings.bold, comment.color, settings.edge, scale)
            for comment in self.timeline.comments[start:min(end, start + 48)]
            if comment.kind in ("scroll", "reverse", "top", "bottom") and comment.kind not in settings.hidden_types
        )

    def buildPlacementImage(self, place, scale, settings):
        text = place.text
        width = text_metrics(text, settings.font, place.font_size, settings.bold)[0]
        style = SpriteStyle(text, settings.font, place.font_size, settings.bold,
                            place.comment.color, settings.edge, scale)
        sprite = self.sprites.get(style)
        originY = round(place.y * scale)
        left, top, spriteWidth, spriteHeight = sprite.bounds.getRect()
        return PlacementImage(place.count, width, sprite.image if not sprite.image.isNull() else None,
                              originY, left, top + originY, left + spriteWidth, top + originY + spriteHeight)

    def render(self, path, time, rate, paused, settings, scale):
        if not settings.enabled or settings.opacity <= 0 or not self.timeline.comments:
            self.clear()
            return
        if not self.surface.handle and not self.mpv.canSubmitBitmap():
            return
        dims = self.mpv.properties.get("osd-dimensions") or {}
        outer_w, outer_h = dims.get("w", 0), dims.get("h", 0)
        left, top = max(0, dims.get("ml", 0)), max(0, dims.get("mt", 0))
        output_w = outer_w - left - max(0, dims.get("mr", 0))
        output_h = outer_h - top - max(0, dims.get("mb", 0))
        if min(output_w, output_h) < 16:
            self.clear()
            return
        width, height = output_w / scale, output_h / scale
        when = time - settings.offset
        videoSize = QSize(output_w, output_h)
        mask = self.portrait.update(path, time, rate, paused, videoSize) if settings.portrait else QImage()
        key = (when, rate, scale, left, top, outer_w, outer_h, output_w, output_h, settings.opacity,
               settings.layout_key(), mask.cacheKey())
        if key == self.last_render:
            return
        self.last_render = key
        points = self.timeline.entries(when, width, height, rate, settings)
        self.sprites.collect()
        if not paused and self.sprites.job is None:
            self.preload(when, height, scale, settings)
        if self.spriteScale != scale:
            self.placementImages.clear()
            self.spriteScale = scale
        previousImages, self.placementImages = self.placementImages, {}
        self.hit_boxes.clear()
        visibleHeight = round(output_h * (1 - settings.safe_percent / 100)) if settings.subtitle_safe else output_h
        inkLeft, inkTop, inkRight, inkBottom = output_w, visibleHeight, 0, 0
        draws = []
        hasVectors = False
        paintedPixels = 0
        for place in points:
            if place.start > when:
                continue
            if place.comment.motion or place.comment.kind == "bas":
                inkLeft, inkTop, inkRight, inkBottom = 0, 0, output_w, visibleHeight
                draws.append((place, 0, 0))
                hasVectors = True
                continue
            prepared = previousImages.get(place)
            if prepared is None or prepared.count != place.count:
                prepared = self.buildPlacementImage(place, scale, settings)
            self.placementImages[place] = prepared
            x = place.x_at(when)
            if place.x_from == place.x_to:
                x += (place.width - prepared.width) / 2
            originX = round(x * scale)
            drawLeft = originX + prepared.left
            xMin, xMax = max(0, drawLeft), min(output_w, originX + prepared.right)
            yMin, yMax = max(0, prepared.top), min(visibleHeight, prepared.bottom)
            if xMin >= xMax or yMin >= yMax:
                continue
            inkLeft, inkRight = min(inkLeft, xMin), max(inkRight, xMax)
            inkTop, inkBottom = min(inkTop, yMin), max(inkBottom, yMax)
            if prepared.image is not None:
                draws.append((prepared.image, drawLeft, prepared.top))
                paintedPixels += (xMax - xMin) * (yMax - yMin)
            else:
                draws.append((place, originX, prepared.originY))
                hasVectors = True
            self.hit_boxes.append((xMin, yMin, xMax, yMax, place.comment))
        if not draws:
            self.region = None
            self.surface.clear()
            self.mpv.clear_bitmap()
            return
        self.region = (left, top, output_w, output_h, outer_w, outer_h)
        self.hitMask = mask
        if self.surface.handle and not hasVectors and (mask.isNull() or mask.size() == videoSize):
            firstRow = max(0, min(inkTop, round(self.timeline.band_y * scale) - 4))
            lastRow = min(visibleHeight, max(inkBottom, round((self.timeline.band_y + self.timeline.band_height)
                                                             * scale) + 4))
            drawn = self.surface.render(left, top, output_w, lastRow - firstRow, firstRow,
                                        draws, mask, settings.opacity)
            if drawn is not None:
                if drawn:
                    self.mpv.clear_bitmap()
                else:
                    self.invalidate()
                return
        self.surface.clear()
        if not self.mpv.canSubmitBitmap():
            self.invalidate()
            return
        bitmapLeft, bitmapTop = inkLeft // 32 * 32, inkTop // 16 * 16
        bitmapRight = min(output_w, (inkRight + 31) // 32 * 32)
        bitmapBottom = min(visibleHeight, (inkBottom + 15) // 16 * 16)
        bounds = QRect(bitmapLeft, bitmapTop, bitmapRight - bitmapLeft, bitmapBottom - bitmapTop)
        bitmap = self.mpv.createBitmap(bounds.size())
        if bitmap.isNull():
            self.invalidate()
            return
        if (self.blender.blend is not None and not hasVectors and paintedPixels > 2_000_000
                and bounds.height() >= 96 and (mask.isNull() or mask.size() == videoSize)):
            self.blender.compose(bitmap, bitmapLeft, bitmapTop, draws, mask, settings.opacity)
        else:
            composeBitmap(bitmap, bitmapLeft, bitmapTop, draws, mask, videoSize, when, scale, settings)
        if not self.mpv.bitmap(bitmap, left + bitmapLeft, top + bitmapTop):
            self.invalidate()
