"""Windows Touch Injection (pure ctypes) with a pyautogui mouse fallback.

    tj = TouchInjector()                    # call after SetProcessDpiAwareness(2)
    tj.set(0, x, y, touching)               # once per frame per hand (physical pixels)
    tj.lift(0)                              # hand lost: UP / end hover
    tj.close()                              # on exit: lifts everything, stops the pump

down/move/up/hover are also exposed. A 60 Hz pump thread re-sends UPDATE frames for
held contacts, so a slow camera frame (>100 ms) does not make Windows cancel the touch.
"""
import ctypes
import math
import threading
import time
from ctypes import wintypes

PT_TOUCH = 2
PF_NEW, PF_INRANGE, PF_INCONTACT = 0x1, 0x2, 0x4
PF_DOWN, PF_UPDATE, PF_UP = 0x10000, 0x20000, 0x40000
TOUCH_MASK_ALL = 0x1 | 0x2 | 0x4        # CONTACTAREA | ORIENTATION | PRESSURE
TOUCH_FEEDBACK_DEFAULT = 0x1
MAX_CONTACTS = 2


class POINTER_INFO(ctypes.Structure):
    _fields_ = [("pointerType", wintypes.DWORD), ("pointerId", ctypes.c_uint32),
                ("frameId", ctypes.c_uint32), ("pointerFlags", ctypes.c_uint32),
                ("sourceDevice", wintypes.HANDLE), ("hwndTarget", wintypes.HWND),
                ("ptPixelLocation", wintypes.POINT), ("ptHimetricLocation", wintypes.POINT),
                ("ptPixelLocationRaw", wintypes.POINT), ("ptHimetricLocationRaw", wintypes.POINT),
                ("dwTime", wintypes.DWORD), ("historyCount", ctypes.c_uint32),
                ("InputData", ctypes.c_int32), ("dwKeyStates", wintypes.DWORD),
                ("PerformanceCount", ctypes.c_uint64), ("ButtonChangeType", ctypes.c_int)]


class POINTER_TOUCH_INFO(ctypes.Structure):
    _fields_ = [("pointerInfo", POINTER_INFO), ("touchFlags", ctypes.c_uint32),
                ("touchMask", ctypes.c_uint32), ("rcContact", wintypes.RECT),
                ("rcContactRaw", wintypes.RECT), ("orientation", ctypes.c_uint32),
                ("pressure", ctypes.c_uint32)]


_user32 = ctypes.WinDLL("user32", use_last_error=True) if hasattr(ctypes, "WinDLL") else None
if _user32 is not None:
    _user32.InitializeTouchInjection.argtypes = [ctypes.c_uint32, wintypes.DWORD]
    _user32.InitializeTouchInjection.restype = wintypes.BOOL
    _user32.InjectTouchInput.argtypes = [ctypes.c_uint32, ctypes.POINTER(POINTER_TOUCH_INFO)]
    _user32.InjectTouchInput.restype = wintypes.BOOL


class _Contact:
    __slots__ = ("x", "y", "state", "pending")   # state: off | hover | down

    def __init__(self):
        self.x = self.y = 0
        self.state, self.pending = "off", None      # pending: flags to send exactly once


class TouchInjector:
    def __init__(self, max_contacts=MAX_CONTACTS, pump_hz=60, mouse_fallback=True, enabled=True):
        self.mouse_fallback, self.cancels, self.last_error = mouse_fallback, 0, 0
        self.c = [_Contact() for _ in range(max_contacts)]
        self._lock, self._stop = threading.Lock(), threading.Event()
        self._ok = bool(enabled and _user32
                        and _user32.InitializeTouchInjection(max_contacts, TOUCH_FEEDBACK_DEFAULT))
        if not self._ok:
            self.last_error = ctypes.get_last_error()
            return
        self._period = 1.0 / pump_hz
        self._thread = threading.Thread(target=self._pump, daemon=True, name="touch-pump")
        self._thread.start()

    def is_available(self):
        return self._ok

    # ---------------- high-level: one call per hand per frame ----------------
    def set(self, cid, x, y, touching):
        st = self.c[cid].state
        if touching:
            self.down(cid, x, y) if st != "down" else self.move(cid, x, y)
        else:
            self.up(cid, x, y) if st == "down" else self.hover(cid, x, y)

    def lift(self, cid):
        """Hand gone: release the contact and leave hover range."""
        if self.c[cid].state == "down":
            self.up(cid, hover=False)
        elif self.c[cid].state == "hover":
            self._stage(cid, None, None, PF_UPDATE, "off")

    # ---------------- primitives ----------------
    def down(self, cid, x, y):
        self._stage(cid, x, y, PF_DOWN | PF_INRANGE | PF_INCONTACT, "down")

    def move(self, cid, x, y):
        if self.c[cid].state != "down":          # contact was cancelled: re-establish it
            return self.down(cid, x, y)
        self._stage(cid, x, y, None, "down")    # pump / flush sends the UPDATE

    def up(self, cid, x=None, y=None, hover=True):
        if self.c[cid].state == "down":
            self._stage(cid, x, y, PF_UP | (PF_INRANGE if hover else 0), "hover" if hover else "off")

    def hover(self, cid, x, y):
        self._stage(cid, x, y, PF_UPDATE | PF_INRANGE, "hover")

    def tap(self, cid, x, y):
        """Instant tap (e.g. for the double air-tap gesture). Ignored while touching."""
        if self.c[cid].state != "down":
            self.down(cid, x, y)
            self.up(cid, x, y)

    def close(self):
        for i in range(len(self.c)):
            self.lift(i)
        self._stop.set()
        if self._ok:
            self._thread.join(0.5)

    # ---------------- internals ----------------
    def _stage(self, cid, x, y, flags, new_state):
        with self._lock:
            k = self.c[cid]
            if x is not None:
                k.x, k.y = int(x), int(y)
            if not self._ok:
                return self._mouse(k, flags, new_state)
            if flags is not None:
                if k.pending is not None:       # two events in one frame: send the first now
                    self._flush_locked()
                k.pending = flags
            k.state = new_state
            self._flush_locked()                # send immediately: lowest latency

    def _flush_locked(self):
        infos = []
        for i, k in enumerate(self.c):
            flags = k.pending
            if flags is None:
                if k.state == "down":
                    flags = PF_UPDATE | PF_INRANGE | PF_INCONTACT   # keep-alive
                elif k.state == "hover":
                    flags = PF_UPDATE | PF_INRANGE
                else:
                    continue
            infos.append(self._info(i, k, flags))
            k.pending = None
        if not infos:
            return
        arr = (POINTER_TOUCH_INFO * len(infos))(*infos)
        if not _user32.InjectTouchInput(len(infos), arr):
            # usually ERROR_INVALID_PARAMETER after Windows cancelled a contact (timeout,
            # UAC/secure desktop, focus change): forget state; next move() re-sends DOWN
            self.last_error = ctypes.get_last_error()
            self.cancels += 1
            for k in self.c:
                k.state, k.pending = "off", None

    @staticmethod
    def _info(cid, k, flags):
        t = POINTER_TOUCH_INFO()
        p = t.pointerInfo
        p.pointerType, p.pointerId, p.pointerFlags = PT_TOUCH, cid, flags
        p.ptPixelLocation.x, p.ptPixelLocation.y = k.x, k.y
        t.touchMask, t.orientation, t.pressure = TOUCH_MASK_ALL, 90, 32000
        t.rcContact.left, t.rcContact.right = k.x - 4, k.x + 4
        t.rcContact.top, t.rcContact.bottom = k.y - 4, k.y + 4
        return t

    def _pump(self):
        while not self._stop.wait(self._period):
            with self._lock:
                if any(k.state == "down" for k in self.c):
                    self._flush_locked()

    def _mouse(self, k, flags, new_state):
        """Fallback: contact 0 drives the real mouse, contact 1 is ignored."""
        if not self.mouse_fallback or k is not self.c[0]:
            k.state = new_state
            return
        import pyautogui
        was = k.state
        k.state = new_state
        pyautogui.moveTo(k.x, k.y)
        if new_state == "down" and was != "down":
            pyautogui.mouseDown()
        elif was == "down" and new_state != "down":
            pyautogui.mouseUp()


class TouchController:
    """Hands -> touch contacts. Hand 0 (cursor hand): open = hover, thumb+index pinch = touch.
    Hand 1 becomes contact 1 only while hand 0 is touching (pinch-zoom / rotate), so the
    other hand stays free for volume etc. when it is not part of a two-finger gesture."""

    def __init__(self, injector, scr_w, scr_h, make_filter, box, thresholds, mover=None):
        self.tj, self.sw, self.sh, self.box = injector, scr_w, scr_h, box
        self.thr = thresholds            # callable -> (pinch_on, pinch_off); follows calibration
        self.mover = mover               # e.g. pyautogui.moveTo: visible cursor while hovering
        self.f = [(make_filter(), make_filter()) for _ in range(2)]
        self.touching, self.pos = [False, False], [None, None]

    def _screen(self, cid, lm, now):
        px, py = (lm[5].x + lm[9].x) / 2, (lm[5].y + lm[9].y) / 2   # knuckles: steady while pinching
        x0, y0, x1, y1 = self.box
        nx = min(1.0, max(0.0, (px - x0) / (x1 - x0)))
        ny = min(1.0, max(0.0, (py - y0) / (y1 - y0)))
        fx, fy = self.f[cid]
        x = min(self.sw - 2, max(1, fx(nx * self.sw, now)))          # never hit a failsafe corner
        y = min(self.sh - 2, max(1, fy(ny * self.sh, now)))
        return int(x), int(y)

    @staticmethod
    def pinch(lm):
        size = math.hypot(lm[0].x - lm[9].x, lm[0].y - lm[9].y) or 1e-6
        return math.hypot(lm[4].x - lm[8].x, lm[4].y - lm[8].y) / size

    def drop(self, cid):
        self.tj.lift(cid)
        self.touching[cid], self.pos[cid] = False, None
        for f in self.f[cid]:
            f.reset()

    def update(self, hands, now, paused=False):
        """hands = (cursor_hand, other_hand) landmark lists or None. Returns pinch of hand 0."""
        on, off = self.thr()
        p0 = None
        for cid, lm in enumerate(hands[:2]):
            if lm is None or paused or (cid == 1 and not self.touching[0]):
                if self.pos[cid] is not None or self.touching[cid]:
                    self.drop(cid)
                if cid == 0 and lm is not None:
                    p0 = self.pinch(lm)
                continue
            p = self.pinch(lm)
            self.touching[cid] = p < (off if self.touching[cid] else on)   # hysteresis
            self.pos[cid] = self._screen(cid, lm, now)
            self.tj.set(cid, *self.pos[cid], self.touching[cid])
            if cid == 0:
                p0 = p
                if not self.touching[0] and self.mover and self.tj.is_available():
                    self.mover(*self.pos[0])
        return p0

    def label(self):
        if self.touching[0]:
            return "2-finger touch" if self.touching[1] else "touch"
        return "hover" if self.pos[0] else "no hand"
