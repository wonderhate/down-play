from collections.abc import Iterator
import ctypes as c
from pathlib import Path
import os

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

from app.config.paths import EXECUTABLE_DIR


def app_root():
    return EXECUTABLE_DIR.resolve()


class Node(c.Structure):
    pass


class NodeList(c.Structure):
    _fields_ = [("count", c.c_int), ("values", c.POINTER(Node)), ("keys", c.POINTER(c.c_char_p))]


class ByteArray(c.Structure):
    _fields_ = [("data", c.c_void_p), ("size", c.c_size_t)]


class NodeValue(c.Union):
    _fields_ = [
        ("string", c.c_char_p), ("flag", c.c_int), ("integer", c.c_int64), ("number", c.c_double),
        ("members", c.POINTER(NodeList)), ("bytes", c.POINTER(ByteArray)),
    ]


Node._fields_ = [("value", NodeValue), ("format", c.c_int)]


class Event(c.Structure):
    _fields_ = [("id", c.c_int), ("error", c.c_int), ("request", c.c_uint64), ("data", c.c_void_p)]


class EndFile(c.Structure):
    _fields_ = [("reason", c.c_int), ("error", c.c_int), ("entry_id", c.c_int64)]


class LogMessage(c.Structure):
    _fields_ = [("prefix", c.c_char_p), ("level", c.c_char_p), ("text", c.c_char_p)]


def decode(node):
    value = node.value
    if node.format == 1:
        return (value.string or b"").decode("utf-8", "replace")
    if node.format == 3:
        return bool(value.flag)
    if node.format == 4:
        return value.integer
    if node.format == 5:
        return value.number
    if node.format in (7, 8) and value.members:
        members = value.members.contents
        if node.format == 7:
            return [decode(members.values[index]) for index in range(members.count)]
        return {members.keys[index].decode(): decode(members.values[index]) for index in range(members.count)}
    return None


class MpvError(RuntimeError):
    pass


class Mpv:
    def __init__(self, window_id, *, software=False):
        runtime = app_root() / "runtime"
        dll = Path(os.environ.get("DANMAKU_LIBMPV") or runtime / "libmpv-2.dll")
        if not dll.is_file():
            raise MpvError("播放内核缺失，请使用完整的 Down Play 安装包或便携版。")
        self.dll = c.CDLL(str(dll.resolve()))
        api = {
            "create": (c.c_void_p,),
            "set_option_string": (c.c_int, c.c_void_p, c.c_char_p, c.c_char_p),
            "initialize": (c.c_int, c.c_void_p),
            "terminate_destroy": (None, c.c_void_p),
            "error_string": (c.c_char_p, c.c_int),
            "command": (c.c_int, c.c_void_p, c.POINTER(c.c_char_p)),
            "command_ret": (c.c_int, c.c_void_p, c.POINTER(c.c_char_p), c.POINTER(Node)),
            "get_property": (c.c_int, c.c_void_p, c.c_char_p, c.c_int, c.c_void_p),
            "set_property_string": (c.c_int, c.c_void_p, c.c_char_p, c.c_char_p),
            "free_node_contents": (None, c.POINTER(Node)),
            "wait_event": (c.POINTER(Event), c.c_void_p, c.c_double),
            "request_log_messages": (c.c_int, c.c_void_p, c.c_char_p),
        }
        for name, (result, *arguments) in api.items():
            function = getattr(self.dll, "mpv_" + name)
            function.restype = result
            function.argtypes = arguments
        self.handle = self.dll.mpv_create()
        if not self.handle:
            raise MpvError("libmpv 初始化失败")
        self.last_log = ""
        self.overlay_visible = False
        try:
            options = {
                "wid": str(window_id & 0xffffffff), "config": "no", "load-scripts": "no",
                "input-terminal": "no", "input-vo-keyboard": "no", "input-builtin-bindings": "no",
                "osc": "no", "sub-auto": "no", "sid": "no", "keep-open": "yes", "idle": "yes",
                "hwdec": "no" if software else "auto-safe", "vo": "gpu-next,gpu",
                "gpu-api": "d3d11", "input-builtin-drag-and-drop": "no", "autoload-files": "no",
                "osd-level": "0", "volume-max": "100",
            }
            for name, value in options.items():
                self.check(self.dll.mpv_set_option_string(self.handle, name.encode(), value.encode()), name)
            self.check(self.dll.mpv_initialize(self.handle), "initialize")
            self.dll.mpv_request_log_messages(self.handle, b"warn")
        except Exception:
            self.close()
            raise

    def check(self, status, context):
        if status < 0:
            raise MpvError(f"{context} · {self.dll.mpv_error_string(status).decode()}")

    def close(self):
        if self.handle:
            self.dll.mpv_terminate_destroy(self.handle)
            self.handle = None

    def arguments(self, commands):
        values = [str(item).encode("utf-8") for item in commands]
        return (c.c_char_p * (len(values) + 1))(*values, None)

    def command(self, *commands, required=True):
        result = self.dll.mpv_command(self.handle, self.arguments(commands))
        if required:
            self.check(result, commands[0])
        return result >= 0

    def get(self, name, default=None):
        node = Node()
        result = self.dll.mpv_get_property(self.handle, name.encode(), 6, c.byref(node))
        if result < 0:
            return default
        try:
            return decode(node)
        finally:
            self.dll.mpv_free_node_contents(c.byref(node))

    def set(self, name, value, required=True):
        if isinstance(value, bool):
            value = "yes" if value else "no"
        status = self.dll.mpv_set_property_string(self.handle, name.encode(), str(value).encode("utf-8"))
        if required:
            self.check(status, name)

    def events(self) -> Iterator[tuple[int, object]]:
        while self.handle:
            event = self.dll.mpv_wait_event(self.handle, 0).contents
            if not event.id:
                break
            if event.id == 2 and event.data:
                log = c.cast(event.data, c.POINTER(LogMessage)).contents
                if log.level in (b"fatal", b"error"):
                    self.last_log = (log.text or b"").decode("utf-8", "replace").strip()
            elif event.id == 7 and event.data:
                end = c.cast(event.data, c.POINTER(EndFile)).contents
                yield event.id, (end.reason, self.dll.mpv_error_string(end.error).decode(), end.entry_id)
            else:
                yield event.id, None

    def bitmap(self, image, x, y, width, height, overlay_id=0):
        buffer = image.bits()
        address = c.addressof(c.c_ubyte.from_buffer(buffer))
        result = self.command(
            "overlay-add", overlay_id, x, y, f"&{address}", 0, "bgra", image.width(), image.height(),
            image.bytesPerLine(), width, height, required=False,
        )
        self.overlay_visible = self.overlay_visible or result

    def clear_bitmap(self):
        if self.overlay_visible:
            self.command("overlay-remove", 0, required=False)
            self.overlay_visible = False

    def screenshot(self, width, height):
        node = Node()
        result = self.dll.mpv_command_ret(
            self.handle, self.arguments(("screenshot-raw", "video", "rgba")), c.byref(node),
        )
        if result < 0:
            return QImage()
        try:
            entries = node.value.members.contents
            fields = {entries.keys[index].decode(): entries.values[index] for index in range(entries.count)}
            source_width, source_height, stride = (fields[key].value.integer for key in ("w", "h", "stride"))
            data = fields["data"].value.bytes.contents
            if abs(stride) < source_width * 4 or source_width < 1 or source_height < 1:
                return QImage()
            rows = abs(stride) * source_height
            start = data.data + min(0, stride * (source_height - 1))
            rgba = memoryview((c.c_ubyte * rows).from_address(start)).cast("B")
            if stride < 0:
                rgba = b"".join(rgba[index:index + source_width * 4]
                                for index in range(rows + stride, -1, stride))
                stride = source_width * 4
            frame = QImage(rgba, source_width, source_height, stride, QImage.Format.Format_RGBA8888)
            return frame.scaled(width, height, Qt.AspectRatioMode.IgnoreAspectRatio,
                                Qt.TransformationMode.SmoothTransformation).copy()
        finally:
            self.dll.mpv_free_node_contents(c.byref(node))
