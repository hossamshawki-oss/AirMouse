"""Robustness pieces for air_mouse.py (paste into air_mouse.py; see report for plug-in points)."""
import atexit
import ctypes
import math
import os
import urllib.request

# ---- (1) DPI awareness: MUST run before `import pyautogui` (pyautogui calls SetProcessDPIAware at import,
#          after which per-monitor awareness can no longer be set and the old call silently fails).
def set_dpi_awareness():
    u32 = ctypes.windll.user32
    try:
        u32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
        if u32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):  # PER_MONITOR_AWARE_V2
            return
    except AttributeError:
        pass
    try:
        if ctypes.windll.shcore.SetProcessDpiAwareness(2) == 0:
            return
    except (AttributeError, OSError):
        pass
    u32.SetProcessDPIAware()

# ---- (2) Mouse output that never crashes and always knows/releases the button it holds ----
MOUSEEVENTF_LEFTUP = 0x0004

def _raw_left_up():  # bypasses pyautogui (and its fail-safe check, which would raise during cleanup)
    ctypes.windll.user32.mouse_event(MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)

class SafeMouse:
    def __init__(self, pg, raw_up=_raw_left_up):
        self.pg, self._raw_up = pg, raw_up
        self.left_down = False   # True only while WE hold the left button
        self.tripped = False     # pyautogui fail-safe fired; caller should pause

    def _do(self, fn, *a):
        if self.tripped:
            return False
        try:
            fn(*a)
            return True
        except self.pg.FailSafeException:
            self.tripped = True
            self.release()
            return False

    def move(self, x, y):  return self._do(self.pg.moveTo, int(x), int(y))
    def click(self):       return self._do(self.pg.click)
    def right_click(self): return self._do(self.pg.rightClick)
    def scroll(self, n):   return self._do(self.pg.scroll, int(n))

    def down(self):
        if not self.left_down and self._do(self.pg.mouseDown):
            self.left_down = True

    def release(self):  # idempotent, safe from any thread / atexit / console-close handler
        if self.left_down:
            self.left_down = False
            self._raw_up()

_CTRL_HANDLER_T = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)

def install_exit_guards(mouse):
    """Release the button on normal exit, uncaught exception, Ctrl+C/Break and console-window close."""
    atexit.register(mouse.release)
    def handler(_event):
        mouse.release()
        return 0  # let the default handling (KeyboardInterrupt / terminate) continue
    install_exit_guards.keep = _CTRL_HANDLER_T(handler)  # keep the callback alive
    ctypes.windll.kernel32.SetConsoleCtrlHandler(install_exit_guards.keep, True)

# ---- (3) Global hotkeys, polled once per frame (work without preview focus, no new deps) ----
VK_SHIFT, VK_CONTROL, VK_MENU = 0x10, 0x11, 0x12
HOTKEYS = {"pause": (VK_CONTROL, VK_MENU, ord('P')), "quit": (VK_CONTROL, VK_MENU, ord('Q'))}

class GlobalHotkeys:
    def __init__(self, combos=HOTKEYS, get_state=None):
        self.combos = combos
        self.get = get_state or ctypes.windll.user32.GetAsyncKeyState
        self.prev = {k: True for k in combos}  # True: ignore a combo already held at startup

    def poll(self):
        fired = []
        for name, keys in self.combos.items():
            down = all(self.get(k) & 0x8000 for k in keys)
            if down and not self.prev[name]:
                fired.append(name)  # rising edge only -> one toggle per press
            self.prev[name] = down
        return fired

# ---- (4) Controlling-hand selection + dropout grace ----
PALM = (0, 5, 9, 13, 17)

class HandPicker:
    """status: 'track' same hand | 'new' freshly acquired/switched (reset gesture state first)
               'hold' hand briefly missing (< grace_s): keep state, do nothing
               'lost' first frame after grace ran out (release + reset once) | 'none' nothing."""
    def __init__(self, dominant="Right", min_score=0.75, min_size=0.05, lock_radius=0.20, grace_s=0.15):
        self.dominant, self.min_score, self.min_size = dominant, min_score, min_size
        self.lock_radius, self.grace_s = lock_radius, grace_s
        self.center, self.last_seen, self.active = None, -1e9, False

    def _candidates(self, res):
        out = []
        hd = res.handedness or []
        for i, lm in enumerate(res.hand_landmarks or []):
            size = math.hypot(lm[0].x - lm[9].x, lm[0].y - lm[9].y)
            if size < self.min_size:          # tiny = far away / background person
                continue
            cat = hd[i][0] if i < len(hd) and hd[i] else None
            c = (sum(lm[k].x for k in PALM) / 5, sum(lm[k].y for k in PALM) / 5)
            out.append((i, lm, cat.category_name if cat else "?", cat.score if cat else 0.0, c, size))
        return out

    def update(self, res, now):
        cands = self._candidates(res)
        if self.active and self.center is not None and cands:
            near = min(cands, key=lambda h: math.dist(h[4], self.center))
            if math.dist(near[4], self.center) <= self.lock_radius:
                return self._take(near, now, "track")   # continuity wins over (flickery) labels
        if self.active and now - self.last_seen <= self.grace_s:
            return None, "hold"                          # missing, or only a far-away other hand
        ok = [h for h in cands if self.dominant is None
              or (h[2] == self.dominant and h[3] >= self.min_score)]
        if ok:
            return self._take(max(ok, key=lambda h: h[5]), now, "new")
        if self.active:
            self.active, self.center = False, None
            return None, "lost"
        return None, "none"

    def _take(self, h, now, status):
        self.center, self.last_seen, self.active = h[4], now, True
        self.index = h[0]   # use res.hand_world_landmarks[self.index] if needed
        return h[1], status

# ---- (5) Camera that survives unplug / driver hiccups ----
class Camera:
    def __init__(self, opener, fail_limit=15, retry_s=2.0):
        self.open, self.fail_limit, self.retry_s = opener, fail_limit, retry_s
        self.cap, self.fails, self.next_try = opener(), 0, 0.0

    def read(self, now):
        if self.cap is None:
            if now >= self.next_try:
                self.next_try = now + self.retry_s
                self.cap = self.open()
            return None
        ok, f = self.cap.read()
        if ok and f is not None:
            self.fails = 0
            return f
        self.fails += 1
        if self.fails >= self.fail_limit:   # ~0.5 s of failures: drop it and start reconnecting
            self.cap.release()
            self.cap, self.fails, self.next_try = None, 0, now + 0.5
        return None

    def release(self):
        if self.cap is not None:
            self.cap.release()
            self.cap = None

# ---- (6) Strictly increasing timestamps for detect_for_video (equal ms -> ValueError) ----
class MonoMs:
    def __init__(self, t0): self.t0, self.last = t0, -1
    def __call__(self, now):
        self.last = max(self.last + 1, int((now - self.t0) * 1000))
        return self.last

# ---- (7) Atomic model download (an interrupted download no longer leaves a corrupt model forever) ----
def ensure_model(model_url, model_path):
    if os.path.exists(model_path):
        return
    print("Downloading hand model (~8 MB)...")
    tmp = model_path + ".part"
    urllib.request.urlretrieve(model_url, tmp)
    os.replace(tmp, model_path)
