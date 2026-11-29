from collections import deque
from collections.abc import Iterator
from concurrent.futures import Future
import ctypes as c
from pathlib import Path
import os
from threading import Thread
from time import monotonic

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage

from app.config.paths import EXECUTABLE_DIR


def app_root():
    return EXECUTABLE_DIR.resolve()


def startMpvWork(function, *args, **kwargs):
    result = Future()

    def run():
        if result.set_running_or_notify_cancel():
            try:
                result.set_result(function(*args, **kwargs))
            except Exception as error:
                result.set_exception(error)

    Thread(target=run, daemon=True, name="playback").start()
    return result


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


class EventProperty(c.Structure):
    _fields_ = [("name", c.c_char_p), ("format", c.c_int), ("data", c.POINTER(Node))]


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
    def __init__(self, window_id, *, software=False, frame_filter="scale=192:192:flags=fast_bilinear"):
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
            "command_async": (c.c_int, c.c_void_p, c.c_uint64, c.POINTER(c.c_char_p)),
            "command_ret": (c.c_int, c.c_void_p, c.POINTER(c.c_char_p), c.POINTER(Node)),
            "get_property": (c.c_int, c.c_void_p, c.c_char_p, c.c_int, c.c_void_p),
            "set_property_string": (c.c_int, c.c_void_p, c.c_char_p, c.c_char_p),
            "free_node_contents": (None, c.POINTER(Node)),
            "wait_event": (c.POINTER(Event), c.c_void_p, c.c_double),
            "wait_async_requests": (None, c.c_void_p),
            "request_log_messages": (c.c_int, c.c_void_p, c.c_char_p),
            "observe_property": (c.c_int, c.c_void_p, c.c_uint64, c.c_char_p, c.c_int),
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
        self.properties = {}
        self.spareBitmaps = deque(maxlen=3)
        self.pendingBitmaps = {}
        self.nextRequest = 0
        try:
            options = {
                "config": "no", "load-scripts": "no",
                "input-terminal": "no", "input-vo-keyboard": "no", "input-builtin-bindings": "no",
                "osc": "no", "sub-auto": "no", "sid": "no", "keep-open": "yes", "idle": "yes",
                "input-builtin-drag-and-drop": "no", "autoload-files": "no",
                "osd-level": "0", "volume-max": "100", "clipboard-monitor": "no",
            }
            if window_id is None:
                options.update({
                    "vo": "null", "aid": "no", "hwdec": "no", "pause": "yes", "screenshot-sw": "yes",
                    "vf": f"lavfi=[{frame_filter}]", "vd-lavc-threads": "2",
                    "vd-lavc-skiploopfilter": "all",
                })
            else:
                options.update({
                    "wid": str(window_id & 0xffffffff), "hwdec": "no" if software else "auto-safe",
                    "vo": "gpu-next,gpu", "gpu-api": "d3d11",
                })
            for name, value in options.items():
                self.check(self.dll.mpv_set_option_string(self.handle, name.encode(), value.encode()), name)
            self.check(self.dll.mpv_initialize(self.handle), "initialize")
            self.dll.mpv_request_log_messages(self.handle, b"warn")
            for index, name in enumerate((
                "time-pos", "duration", "pause", "paused-for-cache", "seeking", "eof-reached", "speed",
                "container-fps", "estimated-vf-fps", "osd-dimensions",
            ), 1):
                self.check(self.dll.mpv_observe_property(self.handle, index, name.encode(), 6), name)
        except Exception:
            self.close()
            raise

    def check(self, status, context):
        if status < 0:
            raise MpvError(f"{context} · {self.errorText(status)}")

    def errorText(self, status):
        return self.dll.mpv_error_string(status).decode()

    def close(self):
        if self.handle:
            self.dll.mpv_wait_async_requests(self.handle)
            self.dll.mpv_terminate_destroy(self.handle)
            self.handle = None
            self.pendingBitmaps.clear()

    def arguments(self, commands):
        values = [str(item).encode("utf-8") for item in commands]
        return (c.c_char_p * (len(values) + 1))(*values, None)

    def command(self, *commands, required=True):
        result = self.dll.mpv_command(self.handle, self.arguments(commands))
        if required:
            self.check(result, commands[0])
        return result >= 0

    def commandAsync(self, *commands, request=0, required=True):
        result = self.dll.mpv_command_async(self.handle, request, self.arguments(commands))
        if required:
            self.check(result, commands[0])
        return result >= 0

    def loadAsync(self, path):
        self.nextRequest += 1
        self.commandAsync("loadfile", path, "replace", request=self.nextRequest)
        return self.nextRequest

    def setAsync(self, name, value):
        if isinstance(value, bool):
            value = "yes" if value else "no"
        self.commandAsync("set", name, value, required=False)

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

    def events(self, timeout=0) -> Iterator[tuple[int, object]]:
        for _ in range(128):
            if not self.handle:
                break
            event = self.dll.mpv_wait_event(self.handle, timeout).contents
            timeout = 0
            if not event.id:
                break
            if event.id == 2 and event.data:
                log = c.cast(event.data, c.POINTER(LogMessage)).contents
                if log.level in (b"fatal", b"error"):
                    self.last_log = (log.text or b"").decode("utf-8", "replace").strip()
            elif event.id == 5:
                image = self.pendingBitmaps.pop(event.request, None)
                if image is not None:
                    self.spareBitmaps.append(image)
                elif event.request:
                    result = decode(c.cast(event.data, c.POINTER(Node)).contents) if event.data else None
                    yield event.id, (event.request, event.error, result)
            elif event.id == 6 and event.data:
                yield event.id, c.cast(event.data, c.POINTER(c.c_int64)).contents.value
            elif event.id == 7 and event.data:
                end = c.cast(event.data, c.POINTER(EndFile)).contents
                yield event.id, (end.reason, self.errorText(end.error), end.entry_id)
            elif event.id == 22 and event.data:
                prop = c.cast(event.data, c.POINTER(EventProperty)).contents
                self.properties[prop.name.decode()] = decode(prop.data.contents) if prop.format == 6 else None
            else:
                yield event.id, None

    def canSubmitBitmap(self):
        return len(self.pendingBitmaps) < 2

    def createBitmap(self, size):
        for index, image in enumerate(self.spareBitmaps):
            if image.size() == size:
                del self.spareBitmaps[index]
                return image
        return QImage(size, QImage.Format.Format_ARGB32_Premultiplied)

    def bitmap(self, image, x, y):
        buffer = image.bits()
        address = c.addressof(c.c_ubyte.from_buffer(buffer))
        self.nextRequest += 1
        submitted = self.commandAsync(
            "overlay-add", 0, x, y, f"&{address}", 0, "bgra", image.width(), image.height(),
            image.bytesPerLine(), request=self.nextRequest, required=False,
        )
        if submitted:
            self.pendingBitmaps[self.nextRequest] = image
            self.overlay_visible = True
        return submitted

    def clear_bitmap(self):
        if self.overlay_visible:
            if self.commandAsync("overlay-remove", 0, required=False):
                self.overlay_visible = False

    def waitForFrame(self):
        deadline = monotonic() + 1.25
        while monotonic() < deadline:
            for event, payload in self.events(.05):
                if event == 21:
                    return True
                if event == 7 and payload[0] == 4:
                    raise MpvError(self.last_log or payload[1])
        return False

    def screenshot(self, width, height, aspect=Qt.AspectRatioMode.IgnoreAspectRatio):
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
            return frame.scaled(width, height, aspect,
                                Qt.TransformationMode.SmoothTransformation).copy()
        finally:
            self.dll.mpv_free_node_contents(c.byref(node))


class PortraitFrames:
    def __init__(self):
        self.decoder = None
        self.path = None
        self.rate = 1
        self.isPaused = True

    def setPaused(self, paused):
        if self.decoder is not None and self.isPaused != paused:
            self.decoder.set("pause", paused)
            self.isPaused = paused

    def capture(self, path, time, rate, paused):
        if self.decoder is None:
            self.decoder = Mpv(None)
        list(self.decoder.events())
        if path != self.path:
            self.setPaused(True)
            self.decoder.command("loadfile", str(path), "replace", 0, f"start={time:.6f}")
            if not self.decoder.waitForFrame():
                self.path = None
                return QImage()
            self.path = path
        else:
            position = self.decoder.get("time-pos")
            if position is not None and abs(position - time) > (.06 if paused else .22 * rate):
                self.setPaused(True)
                self.decoder.command("seek", f"{time:.6f}", "absolute+exact")
                if not self.decoder.waitForFrame():
                    return QImage()
        frame = self.decoder.screenshot(192, 192)
        if rate != self.rate:
            self.decoder.set("speed", rate)
            self.rate = rate
        self.setPaused(paused)
        return frame

    def close(self):
        if self.decoder is not None:
            self.decoder.close()
