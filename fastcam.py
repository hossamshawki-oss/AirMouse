"""Performance drop-ins for air_mouse.py (latency / FPS)."""
import os
os.environ.setdefault("OPENCV_VIDEOIO_MSMF_ENABLE_HW_TRANSFORMS", "0")  # must be set BEFORE import cv2
import ctypes
import threading
import time
from ctypes import wintypes

import cv2

# ---------------------------------------------------------------- process setup
def speed_setup():
    """1 ms timer resolution + above-normal priority. Call once at start of main()."""
    try:
        ctypes.windll.winmm.timeBeginPeriod(1)          # sleeps/waits wake in ~1 ms, not 15.6 ms
    except Exception:
        pass
    try:
        k32 = ctypes.windll.kernel32
        k32.SetPriorityClass(k32.GetCurrentProcess(), 0x00008000)  # ABOVE_NORMAL_PRIORITY_CLASS
    except Exception:
        pass

def speed_teardown():
    try:
        ctypes.windll.winmm.timeEndPeriod(1)
    except Exception:
        pass

# ---------------------------------------------------------------- fast cursor
_u32 = ctypes.windll.user32
_u32.SetCursorPos.argtypes = (ctypes.c_int, ctypes.c_int)
_u32.SetCursorPos.restype = wintypes.BOOL
_pt = wintypes.POINT()

class FailSafe(Exception):
    pass

def fast_move(x, y, scr_w, scr_h):
    """Replacement for pyautogui.moveTo (keeps the corner failsafe)."""
    _u32.GetCursorPos(ctypes.byref(_pt))
    if (_pt.x, _pt.y) in ((0, 0), (scr_w - 1, 0), (0, scr_h - 1), (scr_w - 1, scr_h - 1)):
        raise FailSafe("cursor in a screen corner")
    _u32.SetCursorPos(int(x), int(y))

# ---------------------------------------------------------------- camera thread
class CameraThread:
    """Grabs continuously in a background thread; read() returns only the NEWEST frame.

    Stale frames are dropped instead of queuing up, so lag never accumulates.
    read(timeout) blocks until a frame newer than the last one returned arrives.
    Returns (ok, frame_bgr_mirrored, t_capture_monotonic).
    """
    def __init__(self, index=0, width=640, height=480, fps=30, mirror=True):
        self.cap = self._open(index, width, height, fps)
        self.mirror = mirror
        self._lock = threading.Lock()
        self._new = threading.Condition(self._lock)
        self._frame, self._t, self._seq, self._last_seq = None, 0.0, 0, 0
        self.cam_fps = 0.0
        self._running = self.cap is not None
        if self._running:
            self._th = threading.Thread(target=self._loop, name="camera", daemon=True)
            self._th.start()

    @staticmethod
    def _open(index, width, height, fps):
        for backend in (cv2.CAP_MSMF, cv2.CAP_ANY):     # DSHOW gives black frames on this machine
            cap = cv2.VideoCapture(index, backend)
            if not cap.isOpened():
                continue
            cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))  # higher fps over USB2 if supported
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, width)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, height)
            cap.set(cv2.CAP_PROP_FPS, fps)
            cap.set(cv2.CAP_PROP_BUFFERSIZE, 1)                            # ignored by some drivers; harmless
            for _ in range(30):                                            # skip dark warm-up frames
                ok, f = cap.read()
                if ok and f is not None and f.mean() > 5:
                    print(f"camera: backend={cap.getBackendName()} "
                          f"{int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))}x{int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))} "
                          f"fps={cap.get(cv2.CAP_PROP_FPS):.0f}")
                    return cap
            cap.release()
        return None

    def isOpened(self):
        return self._running

    def _loop(self):
        n, t_win = 0, time.monotonic()
        while self._running:
            ok, f = self.cap.read()
            t = time.monotonic()
            if not ok:
                time.sleep(0.005)
                continue
            if self.mirror:
                f = cv2.flip(f, 1)
            with self._lock:
                self._frame, self._t = f, t
                self._seq += 1
                self._new.notify_all()
            n += 1
            if t - t_win >= 1.0:
                self.cam_fps, n, t_win = n / (t - t_win), 0, t

    def read(self, timeout=1.0):
        with self._lock:
            if not self._new.wait_for(lambda: self._seq != self._last_seq or not self._running, timeout):
                return False, None, 0.0
            self._last_seq = self._seq
            return self._frame is not None, self._frame, self._t

    def release(self):
        self._running = False
        with self._lock:
            self._new.notify_all()
        if self.cap is not None:
            if hasattr(self, "_th"):
                self._th.join(timeout=1.0)
            self.cap.release()

# ---------------------------------------------------------------- FPS / latency meter
class Meter:
    """Exponential moving averages of loop FPS and capture->cursor latency (ms)."""
    def __init__(self, a=0.1):
        self.a, self.fps, self.lat_ms, self._prev = a, 0.0, 0.0, None

    def tick(self, t_capture):
        now = time.monotonic()
        if self._prev is not None:
            dt = now - self._prev
            if dt > 0:
                self.fps += self.a * (1.0 / dt - self.fps)
        self._prev = now
        self.lat_ms += self.a * ((now - t_capture) * 1000.0 - self.lat_ms)

    def text(self, cam_fps):
        return f"{self.fps:4.1f} fps (cam {cam_fps:4.1f})  {self.lat_ms:4.1f} ms"
