"""Windows synthetic PEN input (pure ctypes): pressure-sensitive pen that drawing apps
(Photoshop, Krita, Clip Studio, OneNote, Whiteboard...) treat like a real Windows Ink pen.

    pen = PenInjector()          # Windows 10 1809+; call after DPI awareness is set
    pen.hover(x, y)              # pen above the screen: apps show the brush outline
    pen.draw(x, y, pressure)     # pen touching, pressure 0..1 (first call = pen down)
    pen.lift(x, y)               # pen up (stays hovering)
    pen.leave()                  # pen out of range
    pen.eraser = True            # eraser end of the pen (apps switch to the eraser tool)
    pen.close()
"""
import ctypes
from ctypes import wintypes

from touch_inject import POINTER_INFO, POINTER_TOUCH_INFO

PT_PEN = 3
PF_INRANGE, PF_INCONTACT, PF_PRIMARY = 0x2, 0x4, 0x2000
PF_DOWN, PF_UPDATE, PF_UP = 0x10000, 0x20000, 0x40000
PEN_FLAG_BARREL, PEN_FLAG_INVERTED, PEN_FLAG_ERASER = 0x1, 0x2, 0x4
PEN_MASK_PRESSURE = 0x1
POINTER_FEEDBACK_DEFAULT = 1


class POINTER_PEN_INFO(ctypes.Structure):
    _fields_ = [("pointerInfo", POINTER_INFO), ("penFlags", ctypes.c_uint32),
                ("penMask", ctypes.c_uint32), ("pressure", ctypes.c_uint32),
                ("rotation", ctypes.c_uint32), ("tiltX", ctypes.c_int32), ("tiltY", ctypes.c_int32)]


class _U(ctypes.Union):
    _fields_ = [("touchInfo", POINTER_TOUCH_INFO), ("penInfo", POINTER_PEN_INFO)]


class POINTER_TYPE_INFO(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = [("type", ctypes.c_uint32), ("u", _U)]


_u32 = ctypes.WinDLL("user32", use_last_error=True)
try:
    _u32.CreateSyntheticPointerDevice.argtypes = [ctypes.c_uint32, ctypes.c_ulong, ctypes.c_uint32]
    _u32.CreateSyntheticPointerDevice.restype = wintypes.HANDLE
    _u32.InjectSyntheticPointerInput.argtypes = [wintypes.HANDLE, ctypes.POINTER(POINTER_TYPE_INFO), ctypes.c_uint32]
    _u32.InjectSyntheticPointerInput.restype = wintypes.BOOL
    _u32.DestroySyntheticPointerDevice.argtypes = [wintypes.HANDLE]
    _HAVE = True
except AttributeError:          # older Windows
    _HAVE = False


class PenInjector:
    def __init__(self):
        self.dev = _u32.CreateSyntheticPointerDevice(PT_PEN, 1, POINTER_FEEDBACK_DEFAULT) if _HAVE else None
        self.last_error = 0 if self.dev else ctypes.get_last_error()
        self.state = "off"       # off | hover | down
        self.x = self.y = 0
        self.eraser = False
        self.errors = 0

    def is_available(self):
        return bool(self.dev)

    # ------------------------------------------------------------ public
    def hover(self, x, y):
        if self.state == "down":
            return self.lift(x, y)
        self._send(x, y, PF_INRANGE | PF_UPDATE, 0)
        self.state = "hover"

    def draw(self, x, y, pressure):
        p = int(max(1, min(1024, pressure * 1024)))
        if self.state != "down":
            if self.state == "off":                       # enter range first
                self._send(x, y, PF_INRANGE | PF_UPDATE, 0)
            self._send(x, y, PF_INRANGE | PF_INCONTACT | PF_DOWN, p)
            self.state = "down"
        else:
            self._send(x, y, PF_INRANGE | PF_INCONTACT | PF_UPDATE, p)

    def lift(self, x=None, y=None):
        if self.state == "down":
            self._send(self.x if x is None else x, self.y if y is None else y, PF_INRANGE | PF_UP, 0)
            self.state = "hover"

    def leave(self):
        self.lift()
        if self.state == "hover":
            self._send(self.x, self.y, PF_UPDATE, 0)      # out of range
        self.state = "off"

    def close(self):
        if self.dev:
            self.leave()
            _u32.DestroySyntheticPointerDevice(self.dev)
            self.dev = None

    # ------------------------------------------------------------ internals
    def _send(self, x, y, flags, pressure):
        if not self.dev:
            return
        self.x, self.y = int(x), int(y)
        t = POINTER_TYPE_INFO()
        t.type = PT_PEN
        pen = t.penInfo
        pi = pen.pointerInfo
        pi.pointerType, pi.pointerFlags = PT_PEN, flags | PF_PRIMARY
        pi.ptPixelLocation.x, pi.ptPixelLocation.y = self.x, self.y
        pen.penMask = PEN_MASK_PRESSURE
        pen.pressure = pressure
        if self.eraser:
            pen.penFlags = PEN_FLAG_INVERTED | (PEN_FLAG_ERASER if flags & PF_INCONTACT else 0)
        if not _u32.InjectSyntheticPointerInput(self.dev, ctypes.byref(t), 1):
            self.errors += 1
            self.last_error = ctypes.get_last_error()
