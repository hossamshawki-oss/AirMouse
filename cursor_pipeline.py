# ================= cursor pipeline (drop-in for air_mouse.py) =================
import ctypes, math, sys
from collections import deque
from ctypes import wintypes

# --- settings ---
MAP_MARGIN = (0.0, 0.0, 0.0, 0.0)         # l,t,r,b frame fraction left unused; 0 = the whole camera view maps to the screen
SCREEN_TARGET = "primary"                  # "primary" | "virtual" (all monitors) | monitor index 0..n-1
ANCHOR = {0: 0.2, 9: 0.3, 13: 0.3, 17: 0.2}   # wrist + middle/ring/pinky knuckles: thumb & index never move it
EURO_HOVER = (0.8, 12.0)                   # (min_cutoff Hz, beta) while hovering: steady aim
EURO_CONTACT = (1.2, 25.0)                 # while a contact (pinch) is held: low lag, swipes feel direct
EURO_D_CUTOFF = 1.0
PREC_GAIN_MIN, PREC_V_LO, PREC_V_HI = 0.35, 0.03, 0.35   # hover only: slow hand 0.35x gain, fast 1x (frame-w/s)
RESYNC_TRAVEL = 0.35                       # offset to absolute mapping decays e^-1 per 0.35 screen-widths of travel
PIXEL_HYST = 0.6                           # px; no 1-px flicker when the float point sits on a pixel boundary
CONTACT_LOCK_S = 0.10                      # freeze this long at contact-down (pinch closing wobble)
CONTACT_REWIND_S = 0.05                    # contact lands where the point was this long before the pinch registered

user32 = ctypes.windll.user32 if sys.platform == "win32" else None

def screen_rect(target=SCREEN_TARGET):
    """(left, top, width, height) in physical px. Call after SetProcessDpiAwareness(2)."""
    if target == "virtual":
        g = user32.GetSystemMetrics
        return g(76), g(77), g(78), g(79)    # SM_X/YVIRTUALSCREEN, SM_CX/CYVIRTUALSCREEN
    rects = []
    proto = ctypes.WINFUNCTYPE(ctypes.c_int, wintypes.HMONITOR, wintypes.HDC,
                               ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)
    def cb(_h, _dc, r, _lp):
        rc = r.contents; rects.append((rc.left, rc.top, rc.right - rc.left, rc.bottom - rc.top)); return 1
    user32.EnumDisplayMonitors(None, None, proto(cb), 0)
    if isinstance(target, int) and 0 <= target < len(rects):
        return rects[target]
    return next((r for r in rects if r[0] == 0 and r[1] == 0), rects[0])   # primary monitor sits at (0,0)

def set_cursor(x, y):
    user32.SetCursorPos(int(x), int(y))      # ~1 us, exact pixels; pyautogui.moveTo wraps this + overhead

def get_cursor():
    p = wintypes.POINT(); user32.GetCursorPos(ctypes.byref(p)); return p.x, p.y

class OneEuro2D:
    """One Euro on a 2D point; cutoff follows the joint speed (no curved paths). Params switchable live."""
    def __init__(self, params=EURO_HOVER):
        self.params = params; self.reset()

    def reset(self):
        self.x = self.t = None; self.dx = (0.0, 0.0)

    @staticmethod
    def _a(cutoff, dt):
        return 1.0 / (1.0 + 1.0 / (2 * math.pi * cutoff * dt))

    def __call__(self, p, t):
        """-> (filtered point, filtered speed in units/s)"""
        if self.x is None:
            self.x, self.t = p, t
            return p, 0.0
        dt = max(1e-3, t - self.t); self.t = t
        ad = self._a(EURO_D_CUTOFF, dt)
        self.dx = tuple(ad * (pi - xi) / dt + (1 - ad) * di for pi, xi, di in zip(p, self.x, self.dx))
        speed = math.hypot(*self.dx)
        mc, beta = self.params
        a = self._a(mc + beta * speed, dt)
        self.x = tuple(a * pi + (1 - a) * xi for pi, xi in zip(p, self.x))
        return self.x, speed

def anchor_point(lm):
    return (sum(lm[i].x * w for i, w in ANCHOR.items()), sum(lm[i].y * w for i, w in ANCHOR.items()))

class Pointer:
    """One per hand. Full-frame absolute mapping + hover precision gain + self-resync + contact-down lock.
    move_cursor=None -> only computes the point; read_cursor=None -> (re)acquire at the absolute target."""
    def __init__(self, rect=None, move_cursor=set_cursor, read_cursor=get_cursor):
        self.l, self.t, self.w, self.h = rect or screen_rect()
        self.move_cursor, self.read_cursor = move_cursor, read_cursor
        self.f = OneEuro2D()
        self.c = self.prev_a = self.out = None
        self.hist = deque(maxlen=30)             # (t, x, y) emitted points, for rewind
        self.contact = False
        self.contact_params = EURO_CONTACT       # pen mode swaps in smoother settings for clean strokes
        self.lock_until = 0.0; self.frozen = False

    # ---------- public API ----------
    def reset(self):
        """Hand lost / clutch / pause. Next update re-syncs without a jump."""
        self.f.reset(); self.c = self.prev_a = None; self.contact = False

    def offset(self):
        """Current (point - absolute target); pass to the other hand's first update to keep 2-hand geometry."""
        if self.c is None or self.prev_a is None: return None
        return (self.c[0] - self.prev_a[0], self.c[1] - self.prev_a[1])

    def freeze(self, on=True):
        """Manual click lock (hold the point still) for any other gesture that needs one."""
        self.frozen = on

    def update(self, lm, now, contact=False, init_offset=None):
        """Once per frame for this hand. contact=True while its pinch (touch) is held. Returns (x, y) ints."""
        if contact and not self.contact and self.c is not None:      # contact-down
            self.lock_until = now + CONTACT_LOCK_S
            pos = self._pos_at(now - CONTACT_REWIND_S)
            if pos is not None:
                self.c = list(pos); self._emit(now, force=True)
        self.contact = contact
        self.f.params = self.contact_params if contact else EURO_HOVER
        (px, py), speed = self.f(anchor_point(lm), now)
        m_l, m_t, m_r, m_b = MAP_MARGIN
        ax = self.l + (px - m_l) / (1 - m_l - m_r) * (self.w - 1)      # unclamped absolute target
        ay = self.t + (py - m_t) / (1 - m_t - m_b) * (self.h - 1)
        if self.c is None:                       # (re)acquired: start without a jump
            if init_offset is not None:
                self.c = [ax + init_offset[0], ay + init_offset[1]]
            elif self.read_cursor is not None:      # continue from the real cursor (no jump)
                self.c = list(self.read_cursor())
            else:
                self.c = [ax, ay]
            self.prev_a = (ax, ay); self._clamp(); self._emit(now, force=True)
            return self.out
        if self.prev_a is None:
            self.prev_a = (ax, ay)
        dx, dy = ax - self.prev_a[0], ay - self.prev_a[1]
        self.prev_a = (ax, ay)
        if self.frozen or now < self.lock_until:
            self.hist.append((now,) + self.out)
            return self.out                      # locked: hand motion discarded (offset re-syncs later)
        if contact:
            g = 1.0                              # touch drags are 1:1 so swipes/zooms feel direct
        else:
            s = min(1.0, max(0.0, (speed - PREC_V_LO) / (PREC_V_HI - PREC_V_LO)))
            g = PREC_GAIN_MIN + (1 - PREC_GAIN_MIN) * s * s * (3 - 2 * s)   # smoothstep
        k = 1 - math.exp(-math.hypot(dx, dy) / (RESYNC_TRAVEL * self.w))  # pull toward absolute, per travel
        for i, d, a in ((0, dx, ax), (1, dy, ay)):
            step = g * d + (a - d - self.c[i]) * k   # pull uses the offset before this step
            if step * d <= 0: step = 0.0        # never move against the hand
            self.c[i] += max(-3 * abs(d), min(3 * abs(d), step))
        self._clamp()                            # pushing past an edge re-syncs, like lifting a mouse
        self._emit(now)
        return self.out

    # ---------- internals ----------
    def _clamp(self):
        self.c[0] = min(self.l + self.w - 1, max(self.l, self.c[0]))
        self.c[1] = min(self.t + self.h - 1, max(self.t, self.c[1]))

    def _emit(self, now, force=False):
        x, y = self.c
        if self.out is not None and not force:   # integer output with hysteresis
            x = self.out[0] if abs(x - self.out[0]) < PIXEL_HYST else x
            y = self.out[1] if abs(y - self.out[1]) < PIXEL_HYST else y
        x, y = int(round(x)), int(round(y))
        if x in (self.l, self.l + self.w - 1) and y in (self.t, self.t + self.h - 1):
            x += 1 if x == self.l else -1        # never sit on an exact corner (pyautogui failsafe)
        if (x, y) != self.out and self.move_cursor is not None:
            self.move_cursor(x, y)
        self.out = (x, y)
        self.hist.append((now, x, y))

    def _pos_at(self, t):
        best = None
        for ht, x, y in self.hist:
            if ht <= t: best = (x, y)
        return best
