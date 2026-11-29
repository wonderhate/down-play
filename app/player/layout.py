from bisect import bisect_left
from dataclasses import dataclass, field

from .comments import Comment, Filter, Rule, bounded, normalized


@dataclass(slots=True)
class Settings:
    enabled: bool = True
    opacity: int = 75
    size: int = 100
    speed: int = 100
    area: int = 50
    lanes: int = 8
    gap: int = 8
    vertical: int = 0
    density: int = 0
    density_mode: str = "normal"
    subtitle_safe: bool = True
    safe_percent: int = 16
    portrait: bool = False
    merge: bool = False
    sync_size: bool = True
    sync_speed: bool = True
    bold: bool = True
    font: str = "Microsoft YaHei UI"
    edge: str = "outline"
    offset: float = 0.0
    quality: int = 0
    hidden_types: list[str] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)

    def layout_key(self):
        return (
            self.size, self.speed, self.area, self.lanes, self.gap, self.vertical, self.density,
            self.density_mode,
            self.subtitle_safe, self.safe_percent, self.merge, self.sync_size, self.sync_speed,
            self.font, self.bold, self.edge, self.quality, tuple(self.hidden_types), tuple(self.rules),
        )


@dataclass(eq=False, slots=True)
class Placement:
    comment: Comment
    y: float
    width: float
    height: float
    font_size: int
    start: float
    end: float
    x_from: float
    x_to: float
    count: int = 1

    def x_at(self, when):
        return self.x_from + (self.x_to - self.x_from) * (when - self.start) / (self.end - self.start)

    @property
    def text(self):
        return self.comment.text if self.count == 1 else f"{self.comment.text}  ×{self.count}"


def collide(current, previous, gap=12):
    if current.y >= previous.y + previous.height or previous.y >= current.y + current.height:
        return False
    start = max(current.start, previous.start)
    end = min(current.end, previous.end)
    if start >= end:
        return False
    start_delta = current.x_at(start) - previous.x_at(start)
    end_delta = current.x_at(end) - previous.x_at(end)
    return min(start_delta, end_delta) < previous.width + gap and max(start_delta, end_delta) > -current.width - gap


class Timeline:
    def __init__(self, measure):
        self.measure = measure
        self.replace([])

    def replace(self, comments):
        self.comments = comments
        self.times = [comment.time for comment in comments]
        self.key = None
        self.when = None
        self.current = []
        self.recent = {}
        self.index = 0

    def band(self, height, settings):
        inset = max(4, round(height * .015))
        reserved = round(height * settings.safe_percent / 100) if settings.subtitle_safe else 0
        available = max(0, height - reserved - 2 * inset)
        wanted = round(height * settings.area / 100) if settings.area in (25, 50, 75) else available
        depth = min(wanted, available)
        origin = inset + min(round(height * settings.vertical / 100), max(0, available - depth))
        return origin, depth

    def entries(self, when, width, height, rate, settings):
        motion_rate = 1 if settings.sync_speed else max(.25, rate)
        key = width, height, motion_rate, settings.layout_key()
        if key != self.key or self.when is None or when < self.when - .001 or when > self.when + .8:
            self.key = key
            self.current = []
            self.recent = {}
            self.filter = Filter(settings)
            self.band_y, self.band_height = self.band(height, settings)
            self.base_size = 25 * settings.size / 100 * (height / 540 if settings.sync_size else 1)
            self.base_size = bounded(self.base_size, 9, 150)
            replay = 30 * motion_rate / min(1, settings.speed / 100)
            self.index = bisect_left(self.times, when - 2 * max(32, replay))
        if self.when == when and self.index >= len(self.comments) and not self.current:
            return self.current
        self.when = when
        while self.index < len(self.comments) and self.times[self.index] <= when + .002:
            comment = self.comments[self.index]
            self.index += 1
            if self.filter.allows(comment):
                self.add(comment, width, height, motion_rate, settings)
        self.current = [place for place in self.current if place.end > when]
        if settings.merge:
            self.recent = {key: place for key, place in self.recent.items() if place.end > when}
        return self.current

    def fontSize(self, comment, height):
        return round(bounded(self.base_size * comment.size / 25, 9, min(180, height)))

    def add(self, comment, width, height, rate, settings):
        self.current = [place for place in self.current if place.end > comment.time]
        if comment.kind == "script":
            return
        special = comment.kind in ("advanced", "bas")
        key = (comment.kind, normalized(comment.text)) if settings.merge and not special else None
        previous = self.recent.get(key)
        if previous and previous.end > comment.time:
            previous.count += 1
            return
        if len(self.current) >= (settings.density or (80 if settings.density_mode == "normal" else 300)):
            return
        font_size = self.fontSize(comment, height)
        if special:
            seconds = comment.duration or 30
            self.current.append(Placement(comment, 0, 0, 0, font_size, comment.time,
                                          comment.time + seconds * rate, 0, 0))
            return
        text_for_measure = comment.text + "  ×9999" if settings.merge else comment.text
        text_width, text_height = self.measure(text_for_measure, font_size, settings)
        stride = max(1, round(self.base_size * 1.17 + settings.gap))
        scroll = comment.kind in ("scroll", "reverse")
        duration = (comment.duration or (8 if scroll else 4)) * rate
        if scroll:
            duration /= max(.1, settings.speed / 100)
        start_x, end_x = (width, -text_width) if comment.kind == "scroll" else (-text_width, width)
        if not scroll:
            start_x = end_x = (width - text_width) / 2
        place = Placement(comment, 0, text_width, text_height, font_size, comment.time,
                          comment.time + duration, start_x, end_x)
        max_lanes = max(0, 1 + int((self.band_height - text_height) // stride))
        lanes = min(settings.lanes or max_lanes, max_lanes)
        if not lanes:
            return
        fallback = []
        separation = 12 if settings.density_mode == "normal" else 2
        for lane in range(lanes):
            if comment.kind == "bottom":
                place.y = self.band_y + self.band_height - text_height - lane * stride
            else:
                place.y = self.band_y + lane * stride
            conflicts = [other for other in self.current if other.height and collide(place, other, separation)]
            if not conflicts:
                break
            fallback.append((len(conflicts), max(other.end for other in conflicts), lane, place.y))
        else:
            if settings.density_mode != "overlap":
                return
            place.y = min(fallback)[-1]
        self.current.append(place)
        if key:
            self.recent[key] = place
