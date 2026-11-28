from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from math import copysign, cos, radians
import re
from time import monotonic

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPen

from . import bas
from .comments import bounded, number
from .layout import Timeline
from .mpv import app_root


@lru_cache(maxsize=96)
def font_for(family, size, bold):
    font = QFont(family)
    font.setPixelSize(size)
    font.setBold(bold)
    return font


@lru_cache(maxsize=2048)
def text_metrics(text, family, size, bold):
    metrics = QFontMetricsF(font_for(family, size, bold))
    lines = text.replace("\t", "  ").split("\n")[:8]
    widths = [metrics.horizontalAdvance(line) for line in lines]
    pad = max(2, round(size * .11))
    return max(widths, default=0) + 2 * pad, len(lines) * metrics.lineSpacing() + 2 * pad, pad


def measure(text, size, settings):
    return text_metrics(text, settings.font, size, settings.bold)[:2]


@lru_cache(maxsize=512)
def text_outline(text, family, size, bold):
    path = QPainterPath()
    font = font_for(family, size, bold)
    metrics = QFontMetricsF(font)
    _, _, pad = text_metrics(text, family, size, bold)
    for index, line in enumerate(text.replace("\t", "  ").split("\n")[:8]):
        path.addText(pad, pad + metrics.ascent() + index * metrics.lineSpacing(), font, line)
    return path


def paint_text(painter, text, family, size, bold, color, edge, edge_color=None, edge_width=None):
    path = text_outline(text, family, size, bold)
    fill = QColor.fromRgb(color & 0xffffff)
    shadow = edge_color or (QColor(238, 238, 238, 235) if fill.lightness() < 45 else QColor(0, 0, 0, 235))
    if edge == "shadow":
        painter.translate(size * .075, size * .075)
        painter.fillPath(path, shadow)
        painter.translate(-size * .075, -size * .075)
    elif edge in ("outline", "heavy"):
        stroke = edge_width if edge_width is not None else max(1.25, size * (.16 if edge == "heavy" else .095))
        if stroke > 0:
            pen = QPen(shadow, stroke, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
            painter.strokePath(path, pen)
    painter.fillPath(path, fill)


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


class PortraitMask:
    def __init__(self):
        self.pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="portrait")
        self.future = None
        self.session = None
        self.mask = QImage()
        self.generation = 0
        self.next_at = 0
        self.position = None
        self.error = ""
        self.ready = False

    def reset(self):
        self.generation += 1
        self.mask = QImage()
        self.position = None
        self.next_at = 0
        self.error = ""
        self.ready = False

    def infer(self, mpv, generation):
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
        frame = mpv.screenshot(192, 192)
        if frame.isNull():
            return generation, None
        data = np.frombuffer(frame.constBits(), dtype=np.uint8).reshape(192, 192, 4)
        tensor = np.ascontiguousarray(data[:, :, :3].astype(np.float32).transpose(2, 0, 1)[None] / 127.5 - 1)
        scores = self.session.run(None, {self.session.get_inputs()[0].name: tensor})[0]
        alpha = np.ascontiguousarray(np.where(scores[0, 1] > scores[0, 0], 255, 0), dtype=np.uint8)
        mask = QImage(alpha.tobytes(), 192, 192, 192, QImage.Format.Format_Alpha8)
        return generation, mask.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)

    def update(self, mpv, time, paused):
        if self.future and self.future.done():
            try:
                generation, mask = self.future.result()
                if generation == self.generation and mask is not None:
                    self.mask = mask
                    self.ready = True
            except Exception as error:
                self.error = str(error)
            self.future = None
        now = monotonic()
        if not self.future and not self.error and now >= self.next_at and (time != self.position or not self.ready):
            self.position = time
            self.next_at = now + (.15 if not paused else .35)
            self.future = self.pool.submit(self.infer, mpv, self.generation)
        return self.mask

    def close(self):
        self.pool.shutdown(wait=True, cancel_futures=True)


class Overlay:
    def __init__(self, mpv):
        self.mpv = mpv
        self.timeline = Timeline(measure)
        self.portrait = PortraitMask()
        self.bitmap = QImage()
        self.region = None
        self.hit_boxes = []
        self.last_render = None

    def replace(self, comments):
        self.timeline.replace(comments)
        self.last_render = None

    def invalidate(self):
        self.last_render = None

    def clear(self):
        self.hit_boxes.clear()
        self.last_render = None
        self.mpv.clear_bitmap()

    def hit(self, position, surface):
        if self.region is None:
            return None
        rect, width, height, osd_width, osd_height = self.region
        x = (position.x() * osd_width / max(1, surface.width()) - rect.x()) * width / rect.width()
        y = (position.y() * osd_height / max(1, surface.height()) - rect.y()) * height / rect.height()
        if self.portrait.ready and not self.portrait.mask.isNull() and 0 <= x < width and 0 <= y < height:
            mask_x, mask_y = int(x * 192 / width), int(y * 192 / height)
            if self.portrait.mask.pixelColor(mask_x, mask_y).alpha() >= 128:
                return None
        return next((comment for box, comment in reversed(self.hit_boxes) if box.contains(x, y)), None)

    def render(self, time, rate, paused, settings):
        if not settings.enabled or settings.opacity <= 0 or not self.timeline.comments:
            self.clear()
            return
        dims = self.mpv.get("osd-dimensions", {})
        outer_w, outer_h = dims.get("w", 0), dims.get("h", 0)
        left, top = max(0, dims.get("ml", 0)), max(0, dims.get("mt", 0))
        output_w = outer_w - left - max(0, dims.get("mr", 0))
        output_h = outer_h - top - max(0, dims.get("mb", 0))
        if min(output_w, output_h) < 16:
            self.clear()
            return
        resolution = min(1, 1600 / output_w, 1000 / output_h)
        width, height = max(1, round(output_w * resolution)), max(1, round(output_h * resolution))
        when = time - settings.offset
        mask = self.portrait.update(self.mpv, time, paused) if settings.portrait else QImage()
        key = (when, rate, width, height, left, top, output_w, output_h, settings.opacity,
               settings.layout_key(), mask.cacheKey())
        if key == self.last_render:
            return
        self.last_render = key
        points = self.timeline.entries(when, width, height, rate, settings)
        self.hit_boxes.clear()
        if not points:
            self.mpv.clear_bitmap()
            return
        self.region = (QRectF(left, top, output_w, output_h), width, height, outer_w, outer_h)
        if (self.bitmap.width(), self.bitmap.height()) != (width, height):
            self.bitmap = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        self.bitmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(self.bitmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        visible_height = height * (1 - settings.safe_percent / 100) if settings.subtitle_safe else height
        painter.setClipRect(QRectF(0, 0, width, visible_height))
        for place in points:
            if place.start > when:
                continue
            if place.comment.motion:
                paint_advanced(painter, place, when, width, height, settings)
            elif place.comment.kind == "bas":
                paint_bas(painter, place, when, width, height, settings)
            else:
                x = place.x_at(when)
                actual_width = text_metrics(place.text, settings.font, place.font_size, settings.bold)[0]
                if place.comment.kind in ("top", "bottom"):
                    x += (place.width - actual_width) / 2
                painter.save()
                painter.translate(QPointF(x, place.y))
                paint_text(painter, place.text, settings.font, place.font_size, settings.bold,
                           place.comment.color, settings.edge)
                painter.restore()
                self.hit_boxes.append((QRectF(x, place.y, actual_width, place.height), place.comment))
        if not mask.isNull():
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
            painter.drawImage(QRectF(0, 0, width, height), mask)
        if settings.opacity < 100:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            painter.fillRect(self.bitmap.rect(), QColor(255, 255, 255, round(settings.opacity * 255 / 100)))
        painter.end()
        self.mpv.bitmap(self.bitmap, left, top, output_w, output_h)
