from dataclasses import dataclass
from functools import lru_cache
import json
import re

from .comments import bounded, number


TOKEN = re.compile(
    r'\s+|//[^\r\n]*|"(?:[^"\\]|\\.)*"|#[0-9a-fA-F]{3,8}\b|'
    r'-?(?:0x[0-9a-fA-F]+|(?:\d+(?:\.\d*)?|\.\d+)(?:ms|s|%)?)|'
    r'[a-zA-Z_]\w*|[{}=;,()]|.', re.S
)
NUMERIC = re.compile(r"^(-?(?:\d+(?:\.\d*)?|\.\d+))(ms|s|%)?$")
COLOR_PROPERTIES = {"color", "strokeColor", "fillColor", "borderColor"}


@dataclass(frozen=True, slots=True)
class Percent:
    value: float


@dataclass(frozen=True, slots=True)
class Animation:
    start: float
    end: float
    values: dict


@dataclass(slots=True)
class Element:
    kind: str
    properties: dict
    animations: list[Animation]


def value(token):
    if token.startswith('"'):
        return json.loads(token)
    match = NUMERIC.fullmatch(token)
    if match:
        amount = number(match[1])
        if match[2] == "%":
            return Percent(amount / 100)
        return amount / 1000 if match[2] == "ms" else amount
    if token.startswith("#"):
        code = token[1:]
        return int("".join(digit * 2 for digit in code) if len(code) == 3 else code, 16)
    if token.startswith("0x"):
        return int(token, 16)
    return token


class Parser:
    def __init__(self, source):
        self.tokens = [
            match[0] for match in TOKEN.finditer(source)
            if not match[0].isspace() and not match[0].startswith("//")
        ]
        self.index = 0
        self.elements = {}

    def peek(self):
        return self.tokens[self.index] if self.index < len(self.tokens) else ""

    def take(self, expected=None):
        token = self.peek()
        if not token or (expected is not None and token != expected):
            raise ValueError("BAS 语法无法识别")
        self.index += 1
        return token

    def properties(self):
        values = {}
        self.take("{")
        while self.peek() != "}":
            key = self.take()
            self.take("=")
            values[key] = value(self.take())
            while self.peek() in (";", ","):
                self.take()
        self.take("}")
        return values

    def definition(self):
        self.take("def")
        kind, name = self.take(), self.take()
        if kind not in ("text", "button", "path"):
            raise ValueError("BAS 对象类型无法识别")
        self.elements[name] = Element(kind, self.properties(), [])

    def assignment(self, start):
        self.take("set")
        name = self.take()
        props = self.properties()
        duration = bounded(number(value(self.take()), 0.0), 0, 30)
        easing = self.take() if self.peek().startswith('"') else ""
        if easing:
            props["__easing"] = value(easing)
        if name in self.elements:
            self.elements[name].animations.append(Animation(start, start + duration, props))
        return start + duration

    def parse(self):
        end = 0
        while self.peek():
            command = self.peek()
            if command in (";", ","):
                self.take()
            elif command == "def":
                self.definition()
                end = 0
            elif command == "then":
                self.take()
                end = self.assignment(end)
            elif command == "{":
                self.take()
                group_ends = []
                while self.peek() != "}":
                    if self.peek() in (";", ","):
                        self.take()
                        continue
                    part_end = self.assignment(0)
                    while self.peek() == "then":
                        self.take()
                        part_end = self.assignment(part_end)
                    group_ends.append(part_end)
                self.take("}")
                end = max(group_ends, default=0)
            else:
                end = self.assignment(0)
        return list(self.elements.values())[:200]


@lru_cache(maxsize=32)
def parse(source):
    try:
        if len(source) > 200_000:
            return []
        return Parser(source).parse()
    except (ValueError, OverflowError):
        return []


def ease(fraction, easing):
    if easing == "ease-in":
        return fraction * fraction
    if easing == "ease-out":
        return 1 - (1 - fraction) ** 2
    if easing in ("ease", "ease-in-out"):
        return fraction * fraction * (3 - 2 * fraction)
    return fraction


def interpolate(key, start, end, amount, width, height):
    if key in COLOR_PROPERTIES:
        first_color = int(number(start))
        last_color = int(number(end))
        mixed = 0
        for shift in (0, 8, 16):
            start_channel = (first_color >> shift) & 255
            end_channel = (last_color >> shift) & 255
            mixed |= round(start_channel + (end_channel - start_channel) * amount) << shift
        return mixed
    extent = height if key in ("y", "fontSize", "height") else width
    if isinstance(start, (Percent, int, float)) and isinstance(end, (Percent, int, float)):
        first = dimension(start, extent)
        last = dimension(end, extent)
        return first + (last - first) * amount
    return start if amount < 1 else end


def dimension(value, extent, default=0):
    return value.value * extent if isinstance(value, Percent) else number(value, default)


def scene(source, time, width, height):
    for element in parse(source):
        lifetime = bounded(number(element.properties.get("duration"), 4), 0, 30)
        end = max((step.end for step in element.animations), default=0)
        if time >= (end if end and "duration" not in element.properties else lifetime):
            continue
        properties = {
            "x": 0, "y": 0, "alpha": 1.0, "fontSize": 25, "color": 0xffffff, "scale": 1,
            "rotateX": 0, "rotateY": 0, "rotateZ": 0, "zIndex": 0,
            **element.properties,
        }
        for step in sorted(element.animations, key=lambda step: step.start):
            if time < step.start:
                break
            progress = bounded((time - step.start) / max(.0001, step.end - step.start), 0, 1)
            progress = ease(progress, step.values.get("__easing"))
            for key, end_value in step.values.items():
                if key != "__easing":
                    properties[key] = interpolate(key, properties.get(key, end_value), end_value, progress, width, height)
        yield element.kind, properties
