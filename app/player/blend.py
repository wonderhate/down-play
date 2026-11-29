import ctypes as c
from concurrent.futures import ThreadPoolExecutor, wait

from shiboken6 import VoidPtr

from .mpv import app_root


class SpritePixels(c.Structure):
    _fields_ = [
        ("pixels", c.c_void_p),
        ("stride", c.c_int),
        ("width", c.c_int),
        ("height", c.c_int),
        ("left", c.c_int),
        ("top", c.c_int),
    ]


class SurfacePixels(c.Structure):
    _fields_ = [
        ("pixels", c.c_void_p),
        ("key", c.c_uint64),
        ("stride", c.c_int),
        ("width", c.c_int),
        ("height", c.c_int),
        ("left", c.c_int),
        ("top", c.c_int),
    ]


def pixelsOf(image):
    return int(VoidPtr(image.constBits()))


def surfacePixels(image, left, top):
    return SurfacePixels(pixelsOf(image), image.cacheKey(), image.bytesPerLine(), image.width(), image.height(),
                         left, top)


class DanmakuSurface:
    def __init__(self, library, windowId):
        self.library = library
        self.handle = c.c_void_p()
        self.visible = False
        if library is None or windowId is None:
            return
        try:
            create = library.downplay_surface_create
            render = library.downplay_surface_render
            clear = library.downplay_surface_clear
            close = library.downplay_surface_close
        except AttributeError:
            return
        create.argtypes, create.restype = (c.c_void_p, c.POINTER(c.c_void_p)), c.c_int32
        render.argtypes = (
            c.c_void_p, c.c_int, c.c_int, c.c_int, c.c_int,
            c.POINTER(SurfacePixels), c.c_int, c.POINTER(SurfacePixels), c.c_float,
        )
        render.restype = c.c_int32
        clear.argtypes, clear.restype = (c.c_void_p,), c.c_int32
        close.argtypes, close.restype = (c.c_void_p,), None
        create(windowId, c.byref(self.handle))

    def render(self, left, top, width, height, firstRow, draws, mask, opacity):
        sprites = (SurfacePixels * len(draws))(
            *(surfacePixels(image, x, y - firstRow) for image, x, y in draws)
        )
        cover = None if mask.isNull() else surfacePixels(mask, 0, -firstRow)
        status = self.library.downplay_surface_render(
            self.handle, width, height, left, top + firstRow,
            sprites, len(draws), c.byref(cover) if cover is not None else None, opacity / 100,
        )
        if status < 0:
            self.close()
            return None
        self.visible = self.visible or status == 0
        return status == 0

    def clear(self):
        if self.visible:
            if self.library.downplay_surface_clear(self.handle) < 0:
                self.close()
            self.visible = False

    def close(self):
        if self.handle:
            self.library.downplay_surface_close(self.handle)
            self.handle = c.c_void_p()
        self.visible = False


class BitmapBlender:
    def __init__(self):
        self.library = None
        self.blend = None
        self.pool = None
        path = app_root() / "runtime" / "downplay-danmaku.dll"
        if not path.is_file():
            return
        try:
            library = c.CDLL(str(path.resolve()))
            self.blend = library.downplay_blend
        except (OSError, AttributeError):
            return
        self.library = library
        self.blend.argtypes = (
            c.c_void_p, c.c_int, c.c_int, c.c_int, c.c_int,
            c.POINTER(SpritePixels), c.c_int, c.c_void_p, c.c_int, c.c_uint,
        )
        self.blend.restype = None
        self.pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="danmaku-composite")

    def compose(self, bitmap, left, top, draws, mask, opacity):
        sprites = (SpritePixels * len(draws))(
            *(SpritePixels(pixelsOf(image), image.bytesPerLine() // 4, image.width(), image.height(), x, y)
              for image, x, y in draws)
        )
        target = c.addressof(c.c_ubyte.from_buffer(bitmap.bits()))
        width, height = bitmap.width(), bitmap.height()
        maskPixels = pixelsOf(mask) if not mask.isNull() else None
        tail = sprites, len(draws), maskPixels, mask.bytesPerLine() // 4, round(opacity * 255 / 100)

        def render(start, end):
            self.blend(target + start * width * 4, width, end - start, left, top + start, *tail)

        first, second = height // 3, height * 2 // 3
        jobs = [self.pool.submit(render, 0, first), self.pool.submit(render, first, second)]
        try:
            render(second, height)
        finally:
            wait(jobs)
        for job in jobs:
            job.result()

    def close(self):
        if self.pool is not None:
            self.pool.shutdown(wait=True)
