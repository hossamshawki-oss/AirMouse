"""
Air Mouse v2 - use your hand in front of the webcam like a touchscreen.

  Open hand, move ............. hover: the pointer follows your palm (whole camera view is used)
  Pinch thumb + index ......... touch the screen   (quick pinch = tap / click)
  Pinch and move .............. swipe / drag / scroll, like a phone
  Pinch and hold still ........ press-and-hold = right click (Windows touch)
  Both hands pinching ......... two fingers: pinch-zoom / rotate
  Double-tap index finger ..... left click at the pointer
  Fist ........................ clutch: pointer freezes so you can re-center your hand

Keys (work from any app):  Ctrl+Alt+P pause/resume,  Ctrl+Alt+Q quit
Pen mode (python air_mouse.py --pen, or press M) - for Photoshop, Krita, OneNote...:
  Open hand = pen hovering (brush outline) | thumb+index pinch = draw, tighter pinch = more pressure
  Thumb+middle pinch = eraser | other hand pinch = touch (pan) | double-tap index = click

In the preview window:     Q / Esc quit,  P pause,  M cycle touch -> pen -> mouse,
                           V show/hide the camera picture (hidden by default: hand skeleton only)
Run with  --mouse  to start in mouse mode (left button instead of touch input).

Modules: gestures.py (gesture state machine), cursor_pipeline.py (mapping + smoothing),
touch_inject.py (Windows touch injection), fastcam.py (low-latency camera), safety.py.
"""
import ctypes
import sys
import time

from safety import set_dpi_awareness, GlobalHotkeys, MonoMs, ensure_model
set_dpi_awareness()                      # must happen before anything imports pyautogui

import fastcam                           # sets the MSMF env var before cv2 loads
import cv2
import numpy as np
import mediapipe as mp
from mediapipe.tasks.python import BaseOptions, vision

import cursor_pipeline as cp
from gestures import TouchGestures
from touch_inject import TouchInjector
from pen_inject import PenInjector

import os
HERE = os.path.dirname(os.path.abspath(__file__))
MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/hand_landmarker/"
             "hand_landmarker/float16/1/hand_landmarker.task")
MODEL_PATH = os.path.join(HERE, "hand_landmarker.task")
CAMERA_INDEX = 0
CAM_W, CAM_H = 1920, 1080         # camera supports 1280x720 and 1920x1080 at 30 fps
PREVIEW_W = 480

HAND_LINKS = [(0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (5, 9), (9, 10),
              (10, 11), (11, 12), (9, 13), (13, 14), (14, 15), (15, 16), (13, 17), (17, 18),
              (18, 19), (19, 20), (0, 17)]
SLOT_COLORS = [(80, 220, 80), (255, 170, 60)]   # BGR: hand 0 green, hand 1 blue-ish

_u32 = ctypes.windll.user32
def left_click():
    _u32.mouse_event(0x0002, 0, 0, 0, 0)   # LEFTDOWN
    _u32.mouse_event(0x0004, 0, 0, 0, 0)   # LEFTUP


MODES = ("touch", "pen", "mouse")
PEN_EURO = (0.9, 6.0)          # smoother than touch while drawing: steadier strokes, a little more lag


def make_inputs(mode):
    tj = TouchInjector(enabled=mode != "mouse")      # pen mode keeps touch for the other hand
    if mode != "mouse" and not tj.is_available():
        print(f"Touch injection unavailable (error {tj.last_error}); falling back to the mouse.")
    pen = None
    if mode == "pen":
        pen = PenInjector()
        if not pen.is_available():
            print(f"Pen injection unavailable (error {pen.last_error}); using touch instead.")
            pen = None
    return tj, pen


def _d3(a, b):
    return ((a.x - b.x) ** 2 + (a.y - b.y) ** 2 + (a.z - b.z) ** 2) ** 0.5


class PenControl:
    """Drawing hand -> virtual pen.  Thumb+index pinch = draw (tighter pinch = more pressure),
    thumb+middle pinch = eraser, open hand = pen hovering (apps show the brush outline)."""
    ON, OFF, OFF_S = 0.028, 0.055, 0.10            # metres, same scale as gestures.py

    def __init__(self, pen):
        self.pen, self.erase, self.on_n, self.off_t = pen, False, 0, None
        self.pressure, self.contact, self.gap = 0.0, False, 1.0

    def decide(self, hd, now):
        mid = _d3(hd.w[4], hd.w[12]) * 0.09 / max(_d3(hd.w[0], hd.w[9]), 1e-4)
        if hd.contact:
            self.erase, self.on_n, self.gap = False, 0, hd.gap
        elif not self.erase:
            self.on_n = self.on_n + 1 if (mid < self.ON and hd.gap > 0.045 and not hd.clutch) else 0
            self.erase = self.on_n >= 2
            self.gap = mid
        else:
            self.off_t = (self.off_t or now) if mid > self.OFF else None
            if self.off_t is not None and now - self.off_t >= self.OFF_S:
                self.erase, self.off_t = False, None
            self.gap = mid
        return hd.contact or self.erase

    def act(self, x, y, contact):
        if contact:
            target = 0.15 + 0.85 * min(1.0, max(0.0, (0.032 - self.gap) / 0.026))
            self.pressure = target if not self.contact else 0.6 * self.pressure + 0.4 * target
            if not self.contact:
                self.pen.eraser = self.erase
            self.pen.draw(x, y, self.pressure)
        else:
            if self.contact:
                self.pen.lift(x, y)
                self.pen.eraser = False
            self.pen.hover(x, y)
        self.contact = contact

    def leave(self):
        self.pen.leave()
        self.contact, self.erase, self.on_n, self.off_t = False, False, 0, None

    def label(self):
        if not self.contact:
            return "pen hover"
        return "erasing" if self.erase else f"drawing {int(self.pressure * 100)}%"


def draw_overlay(frame, hands, primary, status, meter, cam_fps, mode, flash):
    h, w = frame.shape[:2]
    ml, mt, mr, mb = cp.MAP_MARGIN
    cv2.rectangle(frame, (int(ml * w), int(mt * h)), (int((1 - mr) * w), int((1 - mb) * h)),
                  (120, 120, 120), 1)
    for hd in hands:
        if not hd.present or hd.lm is None:
            continue
        col = SLOT_COLORS[hd.slot]
        pts = [(int(p.x * w), int(p.y * h)) for p in hd.lm]
        for a, b in HAND_LINKS:
            cv2.line(frame, pts[a], pts[b], col, 2)
        for p in pts:
            cv2.circle(frame, p, 4, (40, 40, 230), -1)
        ring = (0, 170, 255) if hd.contact else ((255, 255, 0) if hd.aim_lock else (255, 255, 255))
        cv2.circle(frame, pts[4], 8, ring, 2)
        cv2.circle(frame, pts[8], 8, ring, 2)
        # pinch strength meter next to the hand
        x0, y0 = pts[0][0] - 30, pts[0][1] + 18
        cv2.rectangle(frame, (x0, y0), (x0 + 60, y0 + 8), (60, 60, 60), -1)
        cv2.rectangle(frame, (x0, y0), (x0 + int(60 * hd.strength), y0 + 8),
                      (0, 170, 255) if hd.contact else (200, 200, 200), -1)
        tag = "TOUCH" if hd.contact else ("FIST" if hd.clutch else ("aim" if hd.aim_lock else ""))
        if hd.slot == primary:
            tag = ("* " + tag).strip()
        if tag:
            cv2.putText(frame, tag, (x0, y0 + 26), cv2.FONT_HERSHEY_SIMPLEX, 0.55, col, 2)
    cv2.rectangle(frame, (0, 0), (w, 34), (0, 0, 0), -1)
    cv2.putText(frame, f"{mode.upper()} | {status}", (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
    cv2.putText(frame, meter.text(cam_fps), (10, h - 12), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 255, 255), 1)
    if flash:
        cv2.putText(frame, flash, (w // 2 - 60, h // 2), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 255, 255), 3)


def main():
    mode = "mouse" if "--mouse" in sys.argv else ("pen" if "--pen" in sys.argv else "touch")
    fastcam.speed_setup()
    ensure_model(MODEL_URL, MODEL_PATH)
    landmarker = vision.HandLandmarker.create_from_options(vision.HandLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=MODEL_PATH),
        running_mode=vision.RunningMode.VIDEO, num_hands=2,
        min_hand_detection_confidence=0.6, min_hand_presence_confidence=0.6,
        min_tracking_confidence=0.5))

    cam = fastcam.CameraThread(CAMERA_INDEX, CAM_W, CAM_H, 30)
    if not cam.isOpened():
        sys.exit("Could not get a picture from the webcam (is another app using it?).")

    import pyautogui                     # only used by the mouse fallback inside touch_inject
    pyautogui.FAILSAFE = False           # we never park on corners; Ctrl+Alt+Q is the emergency exit
    pyautogui.PAUSE = 0

    rect = cp.screen_rect()
    tj, pen = make_inputs(mode)
    penc = PenControl(pen) if pen else None
    det = TouchGestures(2)
    pointers = [cp.Pointer(rect, move_cursor=None) for _ in range(2)]
    last_xy = [None, None]
    keys = GlobalHotkeys()
    meter = fastcam.Meter()
    t0 = time.monotonic()
    ts = MonoMs(t0)
    paused, primary, flash, flash_until, misses = False, None, "", 0.0, 0
    show_video = "--video" in sys.argv
    win = "Air Mouse  (Ctrl+Alt+Q quit, Ctrl+Alt+P pause)"
    cv2.namedWindow(win)
    cv2.setWindowProperty(win, cv2.WND_PROP_TOPMOST, 1)

    def release_all():
        for i in range(2):
            tj.lift(i)
            pointers[i].reset()
        if penc:
            penc.leave()

    try:
        while True:
            ok, frame, t_cap = cam.read(timeout=1.0)
            if not ok:                               # camera hiccup: release touches, try to reopen
                misses += 1
                release_all()
                if misses >= 3:
                    cam.release()
                    cam = fastcam.CameraThread(CAMERA_INDEX, CAM_W, CAM_H, 30)
                    misses = 0
                if cv2.pollKey() in (ord('q'), 27):
                    break
                continue
            misses = 0
            now = t_cap

            # hotkeys
            for ev in keys.poll():
                if ev == "quit":
                    raise KeyboardInterrupt
                if ev == "pause":
                    paused = not paused
            rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
            res = landmarker.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), ts(t_cap))
            hands = det.update(None if paused else res, now)

            # which hand drives the pointer: keep the current one while it is present
            present = [hd.slot for hd in hands if hd.present]
            if primary not in present:
                primary = present[0] if present else None

            for hd in hands:
                p, i = pointers[hd.slot], hd.slot
                if not hd.present or hd.lm is None:
                    if hd.phase == "up":
                        tj.up(i, *(last_xy[i] or (0, 0)), hover=False)
                    if hd.phase in ("none", "up"):
                        p.reset()
                    continue
                if hd.clutch and not hd.contact:
                    p.reset()                       # pointer frozen; re-acquires from the real cursor
                    continue
                other = pointers[1 - i]
                p.read_cursor = cp.get_cursor if i == primary else None
                p.freeze(hd.aim_lock)
                if penc and i == primary:           # pen mode: this hand is the drawing pen
                    contact = penc.decide(hd, now)
                    p.contact_params = PEN_EURO
                    p.freeze(hd.aim_lock and not contact)
                    x, y = p.update(hd.lm, now, contact=contact)
                    last_xy[i] = (x, y)
                    penc.act(x, y, contact)
                    if hd.click:
                        left_click()
                        flash, flash_until = "CLICK", now + 0.35
                    continue
                p.contact_params = cp.EURO_CONTACT
                x, y = p.update(hd.lm, now, contact=hd.contact,
                                init_offset=other.offset() if i != primary else None)
                last_xy[i] = (x, y)
                if hd.phase == "down":
                    tj.down(i, x, y)
                elif hd.phase == "held":
                    tj.move(i, x, y)
                elif hd.phase == "up":
                    tj.up(i, x, y, hover=False)
                elif i == primary:                  # hovering: the visible pointer follows the hand
                    cp.set_cursor(x, y)
                if hd.click:
                    left_click()
                    flash, flash_until = "CLICK", now + 0.35

            if penc and (primary is None or hands[primary].clutch):
                penc.leave()                        # drawing hand gone or clutching: pen out of range

            meter.tick(t_cap)
            if paused:
                status = "PAUSED (Ctrl+Alt+P)"
            elif primary is None:
                status = "show your hand"
            elif penc:
                status = penc.label()
            else:
                status = ("2-finger touch" if all(hd.contact for hd in hands) else
                          "touch" if any(hd.contact for hd in hands) else "hover")
            # privacy: by default the preview shows only the hand skeleton, not the camera picture
            preview = frame.copy() if show_video else np.full_like(frame, 24)
            shown = "pen" if penc else ("touch" if tj.is_available() else "mouse")
            draw_overlay(preview, hands, primary, status, meter, cam.cam_fps, shown,
                         flash if now < flash_until else "")
            ph = int(preview.shape[0] * PREVIEW_W / preview.shape[1])
            cv2.imshow(win, cv2.resize(preview, (PREVIEW_W, ph), interpolation=cv2.INTER_AREA))

            key = cv2.pollKey() & 0xFF
            if key in (ord('q'), 27):
                break
            if key == ord('p'):
                paused = not paused
            if key == ord('v'):                     # show / hide the camera picture
                show_video = not show_video
            if key == ord('m'):                     # cycle touch -> pen -> mouse
                release_all(); tj.close()
                if pen:
                    pen.close()
                mode = MODES[(MODES.index(mode) + 1) % len(MODES)]
                tj, pen = make_inputs(mode)
                penc = PenControl(pen) if pen else None
                flash, flash_until = mode.upper(), now + 0.8
            if cv2.getWindowProperty(win, cv2.WND_PROP_VISIBLE) < 1:
                break                               # preview closed with X
    except KeyboardInterrupt:
        pass
    finally:
        release_all()
        tj.close()
        if pen:
            pen.close()
        _u32.mouse_event(0x0004, 0, 0, 0, 0)        # make sure no button is left held down
        cam.release()
        landmarker.close()
        cv2.destroyAllWindows()
        fastcam.speed_teardown()


if __name__ == "__main__":
    main()
