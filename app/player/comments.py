from dataclasses import dataclass
from pathlib import Path
import json
import math
import re
import unicodedata

from defusedxml import ElementTree
import regex


MODES = {
    1: "scroll", 2: "scroll", 3: "scroll", 4: "bottom", 5: "top", 6: "reverse",
    7: "advanced", 8: "script", 9: "bas",
}
TYPE_LABELS = {
    "scroll": "滚动", "reverse": "逆向", "top": "顶部", "bottom": "底部",
    "advanced": "高级", "bas": "BAS", "script": "旧版代码",
}
DM_EXTENSIONS = {".xml", ".ass", ".ssa", ".json", ".bin", ".pb"}
SUB_EXTENSIONS = {".ass", ".ssa", ".srt", ".vtt", ".sup", ".sub"}
ASSET_LIMIT = 64 * 1024 * 1024
MOVE = re.compile(r"\\move\(\s*([-\d.]+)\s*,\s*([-\d.]+)\s*,\s*([-\d.]+)\s*,\s*([-\d.]+)", re.I)
POS = re.compile(r"\\pos\(\s*([-\d.]+)\s*,\s*([-\d.]+)\s*\)", re.I)
TAGS = re.compile(r"(?<!\\)\{([^}]*)\}")
ASS_ESCAPES = re.compile(r"\\([\\{}Nnh])")
ASS_REPLACEMENTS = {"N": "\n", "n": "\n", "h": " "}
ASS_COLOR = re.compile(r"\\(?:1c|c)&H([0-9A-Fa-f]{1,8})&?", re.I)
SCREEN_HEIGHT = re.compile(r"^playresy\s*:\s*(\d+)", re.I | re.M)


def number(value, default=0.0):
    try:
        parsed = float(value)
        return parsed if math.isfinite(parsed) else default
    except (TypeError, ValueError, OverflowError):
        return default


def integer(value, default=0):
    return int(number(value, default))


def bounded(value, low, high):
    return max(low, min(value, high))


def clean_text(value):
    return str(value).replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")[:4096].strip()


def normalized(text):
    return unicodedata.normalize("NFKC", text).casefold()


@dataclass(frozen=True, slots=True)
class Motion:
    start_x: float
    start_y: float
    end_x: float
    end_y: float
    duration: float
    travel: float
    delay: float
    alpha_from: float
    alpha_to: float
    rotate_z: float
    rotate_y: float
    font: str
    stroke: bool
    path: tuple


@dataclass(frozen=True, slots=True)
class Comment:
    time: float
    text: str
    kind: str = "scroll"
    color: int = 0xffffff
    size: int = 25
    date: int = 0
    sender: str = ""
    id: str = ""
    weight: int | None = None
    duration: float | None = None
    motion: Motion | None = None
    bas: str = ""


@dataclass(frozen=True, slots=True)
class CommentFile:
    comments: list[Comment]
    skipped: int = 0


def parse_motion(raw):
    values = json.loads(raw)
    if not isinstance(values, list) or len(values) < 5:
        raise ValueError("高级弹幕字段不完整")
    values = (values + [None] * 15)[:15]
    start_x, start_y = number(values[0]), number(values[1])
    end_x, end_y = number(values[7], start_x), number(values[8], start_y)
    alpha = str(values[2]).split("-", 1)
    duration = bounded(number(values[3], 4.5), .1, 30)
    path = ()
    if isinstance(values[14], str):
        path = tuple(
            (number(match[1]), number(match[2]))
            for match in re.finditer(r"[ML]\s*(-?[\d.]+)\s*[, ]\s*(-?[\d.]+)", values[14], re.I)
        )[:256]
    if not path and max(abs(start_x), abs(start_y), abs(end_x), abs(end_y)) <= 1:
        start_x, end_x = start_x * 672, end_x * 672
        start_y, end_y = start_y * 438, end_y * 438
    return clean_text(values[4]), Motion(
        start_x / 672, start_y / 438, end_x / 672, end_y / 438, duration,
        bounded(number(values[9], duration * 1000) / 1000, 0, duration),
        bounded(number(values[10]) / 1000, 0, duration),
        bounded(number(alpha[0], 1), 0, 1), bounded(number(alpha[-1], 1), 0, 1),
        number(values[5]) % 360, number(values[6]) % 360, str(values[12] or "")[:100],
        str(values[11]).lower() not in ("false", "0"), tuple((x / 672, y / 438) for x, y in path),
    )


def from_fields(time, mode, size, color, text, date=0, sender="", comment_id="", weight=None):
    kind = MODES.get(integer(mode, -1))
    time = number(time, -1)
    if kind is None or time < 0 or not isinstance(text, str):
        return None
    motion = None
    bas = ""
    if kind == "advanced":
        text, motion = parse_motion(text)
    if kind == "bas":
        bas = text[:200_000]
        text = "BAS 弹幕"
    text = clean_text(text)
    if not text:
        return None
    return Comment(
        time, text, kind, bounded(integer(color, 0xffffff), 0, 0xffffff),
        bounded(integer(size, 25), 8, 120), max(0, integer(date)), str(sender or "")[:100],
        str(comment_id or "")[:100], bounded(integer(weight), 0, 10) if weight is not None else None,
        motion.duration if motion else None, motion, bas,
    )


def parse_xml(data):
    root = ElementTree.fromstring(data)
    if root.tag != "i":
        raise ValueError("XML 中缺少 B 站弹幕根节点 <i>")
    items = []
    skipped = 0
    for row in root.iterfind("d"):
        fields = row.get("p", "").split(",")
        item = None
        if len(fields) >= 4:
            fields += [""] * max(0, 9 - len(fields))
            try:
                item = from_fields(
                    *fields[:4], row.text or "", fields[4], fields[6], fields[7],
                    fields[8] or None,
                )
            except (ValueError, RecursionError):
                pass
        if item:
            items.append(item)
        else:
            skipped += 1
    return CommentFile(items, skipped)


def ass_time(value):
    hours, minutes, seconds = value.strip().split(":")
    return int(hours) * 3600 + int(minutes) * 60 + float(seconds)


def decode_ass(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("gb18030")


def ass_looks_like_danmaku(path):
    try:
        with path.open("rb") as source:
            prefix = source.read(512 * 1024).decode("utf-8-sig", errors="ignore").replace("\x00", "")
    except OSError:
        return False
    if re.search(r"^style:\s*(?:danmaku|bilibili|danmu|barrage)[^,]*,", prefix, re.I | re.M):
        return True
    motion_lines = 0
    for match in MOVE.finditer(prefix):
        origin, top, end, bottom = map(number, match.groups())
        if abs(top - bottom) < 1 and min(origin, end) <= 0 and abs(origin - end) > 200:
            motion_lines += 1
    return motion_lines >= 2


def parse_ass(data):
    source = decode_ass(data)
    styles = {}
    section = ""
    field_names = []
    items = []
    skipped = 0
    resolution = SCREEN_HEIGHT.search(source)
    height = max(1, int(resolution[1])) if resolution else 720
    for line in map(str.strip, source.splitlines()):
        if line.startswith("["):
            section, field_names = line.lower(), []
        label, separator, payload = line.partition(":")
        if not separator:
            continue
        if label.lower() == "format":
            field_names = [field.strip().lower() for field in payload.split(",")]
        if section in ("[v4+ styles]", "[v4 styles]") and label.lower() == "style":
            styles_fields = dict(zip(field_names, map(str.strip, payload.split(","))))
            styles[styles_fields.get("name", "").casefold()] = styles_fields
        if section != "[events]" or label.lower() != "dialogue":
            continue
        names = field_names or ["layer", "start", "end", "style", "name", "marginl", "marginr", "marginv", "effect", "text"]
        fields = dict(zip(names, map(str.strip, payload.split(",", len(names) - 1))))
        content = fields.get("text", "")
        tags = "".join(TAGS.findall(content))
        movement, position = MOVE.search(tags), POS.search(tags)
        style_name = fields.get("style", "").casefold()
        style = styles.get(style_name, {})
        align = re.search(r"\\an([1-9])", tags, re.I)
        alignment = integer(align[1] if align else style.get("alignment"))
        if movement:
            direction = number(movement[3]) - number(movement[1])
            kind = "reverse" if direction > 0 else "scroll"
        elif position and (alignment in (7, 8, 9, 1, 2, 3) or style_name.startswith("danmaku")):
            high = alignment >= 7 or (alignment not in (1, 2, 3) and number(position[2]) < height / 2)
            kind = "top" if high else "bottom"
        else:
            skipped += 1
            continue
        try:
            start, end = map(ass_time, (fields["start"], fields["end"]))
        except (KeyError, ValueError, OverflowError):
            skipped += 1
            continue
        if not math.isfinite(start) or not math.isfinite(end) or start < 0 or end <= start:
            skipped += 1
            continue
        text = clean_text(ASS_ESCAPES.sub(
            lambda match: ASS_REPLACEMENTS.get(match[1], match[1]), TAGS.sub("", content)
        ))
        if not text:
            skipped += 1
            continue
        color_tag = ASS_COLOR.search(tags)
        base_color = re.fullmatch(r"&H([0-9A-F]+)&?", style.get("primarycolour", ""), re.I)
        bgr = int((color_tag or base_color)[1], 16) if color_tag or base_color else 0xffffff
        rgb = ((bgr & 0xff) << 16) | (bgr & 0xff00) | ((bgr >> 16) & 0xff)
        font = re.search(r"\\fs(\d+(?:\.\d+)?)", tags, re.I)
        size = number(font[1] if font else style.get("fontsize"), 25)
        size = bounded(round(size * 720 / height), 8, 120)
        items.append(Comment(start, text, kind, rgb, size, duration=bounded(end - start, .1, 30)))
    return CommentFile(items, skipped)


def parse_json(data):
    root = json.loads(data)
    if isinstance(root, dict):
        root = root.get("elems", root.get("comments"))
    if not isinstance(root, list):
        raise ValueError("JSON 需要弹幕数组或 elems/comments 字段")
    items = []
    skipped = 0
    for row in root:
        item = None
        if isinstance(row, dict):
            try:
                item = from_fields(
                    number(row["progress"], -1000) / 1000 if "progress" in row else row.get("time", -1),
                    row.get("mode", 1), row.get("fontsize", 25), row.get("color", 0xffffff),
                    row.get("content", row.get("text")), row.get("ctime", 0),
                    row.get("midHash", row.get("sender", "")), row.get("idStr", row.get("id", "")),
                    row.get("weight"),
                )
            except (ValueError, RecursionError):
                pass
        if item:
            items.append(item)
        else:
            skipped += 1
    return CommentFile(items, skipped)


def varint(data, offset):
    result = 0
    for shift in range(0, 70, 7):
        if offset >= len(data):
            break
        part = data[offset]
        offset += 1
        if part < 128:
            if shift == 63 and part > 1:
                break
            return result | (part << shift), offset
        result |= (part & 127) << shift
    raise ValueError("Protobuf 整数字段无效")


def protobuf_fields(data):
    offset = 0
    while offset < len(data):
        key, offset = varint(data, offset)
        tag, wire = divmod(key, 8)
        if not tag:
            raise ValueError("Protobuf 字段编号无效")
        if wire == 0:
            value, offset = varint(data, offset)
        elif wire in (1, 2, 5):
            if wire == 2:
                length, offset = varint(data, offset)
            else:
                length = 8 if wire == 1 else 4
            if length > len(data) - offset:
                raise ValueError("Protobuf 弹幕文件不完整")
            value = data[offset:offset + length] if wire == 2 else None
            offset += length
        else:
            raise ValueError("Protobuf 弹幕编码无效")
        yield tag, value


def parse_protobuf(data):
    items = []
    skipped = 0
    for tag, value in protobuf_fields(memoryview(data)):
        if tag != 1 or not isinstance(value, memoryview):
            continue
        fields = dict(protobuf_fields(value))

        def text(field):
            value = fields.get(field)
            return bytes(value).decode("utf-8", "replace") if isinstance(value, memoryview) else ""

        try:
            item = from_fields(
                number(fields.get(2)) / 1000, fields.get(3, 1), fields.get(4, 25),
                fields.get(5, 0), text(7), fields.get(8, 0), text(6),
                text(12) or fields.get(1, ""), fields.get(9),
            )
        except (ValueError, RecursionError):
            item = None
        if item:
            items.append(item)
        else:
            skipped += 1
    return CommentFile(items, skipped)


def read_comments(path):
    with path.open("rb") as source:
        data = source.read(ASSET_LIMIT + 1)
    if len(data) > ASSET_LIMIT:
        raise ValueError("单个弹幕文件最多 64 MB，可按分包分别载入")
    parser = {".xml": parse_xml, ".ass": parse_ass, ".ssa": parse_ass, ".json": parse_json,
              ".bin": parse_protobuf, ".pb": parse_protobuf}.get(path.suffix.lower())
    if parser is None:
        raise ValueError("请选择 XML、ASS、JSON 或 Protobuf 弹幕")
    result = parser(data)
    result.comments.sort(key=lambda comment: comment.time)
    return result


def discover_sidecars(video: Path):
    stem = video.stem.casefold()
    exact_danmaku = {stem, *(stem + ending for ending in (".danmaku", "_danmaku", "-danmaku", " 弹幕", "_弹幕", ".弹幕"))}
    danmaku = []
    subtitles = []
    for candidate in video.parent.iterdir():
        suffix = candidate.suffix.lower()
        name = candidate.stem.casefold()
        if suffix not in DM_EXTENSIONS | SUB_EXTENSIONS or not candidate.is_file():
            continue
        named_danmaku = name in exact_danmaku and name != stem
        is_ass = suffix in {".ass", ".ssa"}
        detect_ass = suffix in SUB_EXTENSIONS and name.startswith(stem + ".")
        if name in exact_danmaku and (not is_ass or named_danmaku or ass_looks_like_danmaku(candidate)) and suffix in DM_EXTENSIONS:
            danmaku.append(candidate)
        elif suffix in SUB_EXTENSIONS and (name == stem or detect_ass):
            if not is_ass or not ass_looks_like_danmaku(candidate):
                subtitles.append(candidate)
    priority = {".xml": 0, ".pb": 1, ".bin": 1, ".json": 2, ".ass": 3, ".ssa": 3}
    danmaku.sort(key=lambda path: (priority[path.suffix.lower()], path.stem.casefold() != stem, path.name.casefold()))
    subtitles.sort(key=lambda path: (path.stem.casefold() != stem, path.name.casefold()))
    return danmaku, subtitles


@dataclass(frozen=True, slots=True)
class Rule:
    kind: str
    value: str
    enabled: bool = True


def compile_rule(value):
    if len(value) > 256:
        raise ValueError("正则表达式最多 256 个字符")
    return regex.compile(value, regex.IGNORECASE | regex.VERSION1)


class Filter:
    def __init__(self, settings):
        self.hidden = frozenset(settings.hidden_types)
        self.minimum = settings.quality
        self.keywords = []
        self.exact = set()
        self.senders = set()
        self.patterns = []
        for rule in settings.rules:
            if not rule.enabled or not rule.value:
                continue
            if rule.kind == "keyword":
                self.keywords.append(normalized(rule.value))
            elif rule.kind == "exact":
                self.exact.add(normalized(rule.value))
            elif rule.kind == "sender":
                self.senders.add(rule.value)
            elif rule.kind == "regex":
                try:
                    self.patterns.append(compile_rule(rule.value))
                except (regex.error, ValueError):
                    continue

    def allows(self, item):
        if item.kind in self.hidden or ("color" in self.hidden and item.color != 0xffffff):
            return False
        if item.kind in {"advanced", "bas", "script"} and "special" in self.hidden:
            return False
        if item.sender in self.senders:
            return False
        if self.minimum and item.weight is not None and item.weight < self.minimum:
            return False
        if self.minimum and item.weight is None and item.kind in {"scroll", "reverse", "top", "bottom"}:
            text = normalized(item.text)
            if self.minimum >= 3 and len(text) >= 8 and len(set(text)) <= 2:
                return False
            if self.minimum >= 6 and re.search(r"https?://|www\.", text):
                return False
            if self.minimum >= 9 and re.fullmatch(r"[\W\d_]+", text):
                return False
        if self.keywords or self.exact:
            text = normalized(item.text)
            if text in self.exact or any(keyword in text for keyword in self.keywords):
                return False
        for pattern in self.patterns:
            try:
                if pattern.search(item.text, timeout=.003):
                    return False
            except TimeoutError:
                continue
        return True
