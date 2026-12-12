"""Touch-style gesture recognition for Air Mouse (1 or 2 hands).

Per hand:  hover  |  contact (thumb+index pinch): "down" (1 frame) -> "held" ... -> "up" (1 frame)
           double air-tap of the index finger while hovering -> click (single tap does nothing)
           fist -> clutch (hover, cursor frozen, no contacts)
Scroll / right-click are native touch: pinch-and-drag, press-and-hold.

Usage (HandLandmarker with num_hands=2):
    det = TouchGestures()
    for h in det.update(res, now):          # res = landmarker.detect_for_video(...) or None when paused
        h.slot, h.present, h.phase, h.point, h.strength, h.clutch, h.aim_lock, h.click
    point = (x, y) normalised image coords of the knuckle midpoint (lm5+lm9)/2 - the touch/cursor point.
    aim_lock = True while a tap or pinch is being made: hold the cursor/touch point still.
"""
import math
from collections import deque

PALM_REF = 0.090                       # thresholds assume a 9 cm wrist->middle-knuckle palm (m)
PINCH_ON, PINCH_OFF = 0.028, 0.055     # contact starts below ON, ends above OFF (strong hysteresis)
PINCH_ON_FRAMES = 2                    # frames below ON to make contact
RELEASE_S, RELEASE_S_FAST = 0.10, 0.20 # gap must stay above OFF this long to lift (fps-independent)
STRENGTH_FAR = 0.085                   # gap that reads as strength 0
PRELOCK_GAP, PRELOCK_MAX_S = 0.045, 0.25   # freeze aim while the pinch is closing (max this long)
CURL_BEND, CURL_BEND_OFF = 125, 100    # PIP+DIP flexion (deg): finger curled / un-curled
TAP_REST, TAP_DOWN, TAP_UP = 12, 40, 20    # index MCP+PIP flexion above its resting baseline (deg)
TAP_RISE_S, TAP_MAX_S, TAP_GAP_S = 0.15, 0.35, 0.40
TAP_OTHERS_DEG = 20                    # mean middle/ring/pinky bend may change at most this
TAP_MIN_GAP = 0.040                    # thumb must stay this far from index tip (not a pinch)
FAST_SPEED = 3.0                       # palm lengths/s: blocks taps and new contacts
CLUTCH_FRAMES = 3
LOST_GRACE_S = 0.25                    # tracking dropouts shorter than this keep the contact alive

FINGERS = ((5, 6, 7, 8), (9, 10, 11, 12), (13, 14, 15, 16), (17, 18, 19, 20))


def _sub(a, b): return (b.x - a.x, b.y - a.y, b.z - a.z)
def _len(v): return math.sqrt(v[0] * v[0] + v[1] * v[1] + v[2] * v[2])
def _d3(a, b): return _len(_sub(a, b))


def _angle(u, v):
    n = _len(u) * _len(v)
    if n < 1e-12:
        return 0.0
    return math.degrees(math.acos(max(-1.0, min(1.0, (u[0] * v[0] + u[1] * v[1] + u[2] * v[2]) / n))))


def finger_bend(w, mcp, pip, dip, tip):
    """PIP + DIP flexion (deg, 0 = straight) from metric world landmarks -> rotation-invariant."""
    return (_angle(_sub(w[mcp], w[pip]), _sub(w[pip], w[dip]))
            + _angle(_sub(w[pip], w[dip]), _sub(w[dip], w[tip])))


def index_flex(w):
    """Index MCP + PIP flexion: the joints an air tap uses."""
    return _angle(_sub(w[0], w[5]), _sub(w[5], w[6])) + _angle(_sub(w[5], w[6]), _sub(w[6], w[7]))


class Hand:
    """State machine for one tracked hand."""
    def __init__(self, slot):
        self.slot = slot
        self.reset()

    def reset(self):
        self.present, self.phase, self.contact, self.lm = False, "none", False, None
        self.point, self.strength, self.clutch, self.aim_lock, self.click = None, 0.0, False, False, False
        self.gaps, self.on_n, self.off_n, self.off_t = deque(maxlen=3), 0, 0, None
        self.curl = [False] * 4
        self.clutch_n, self.prev, self.speed, self.lost_t = 0, None, 0.0, None
        self.base, self.flex, self.tap, self.rest_t, self.rest_others = None, 0.0, "idle", 0.0, None
        self.tap_t0, self.first_tap, self.pre_t, self.om, self.t = 0.0, None, None, None, 0.0

    @property
    def tap_lock(self):
        return (self.tap == "down" or self.first_tap is not None
                or (self.tap == "idle" and self.base is not None and self.flex - self.base > TAP_REST
                    and self.t - self.rest_t <= TAP_RISE_S))

    # -------------------------------------------------------------- per frame
    def lost(self, t):
        self.click = False
        if not self.present:
            self.phase = "none"
            return
        self.lost_t = self.lost_t if self.lost_t is not None else t
        if t - self.lost_t <= LOST_GRACE_S:                 # keep contact through short dropouts
            self.phase = "held" if self.contact else "hover"
            return
        if self.contact:
            self.reset(); self.phase = "up"                # release once, then "none"
        else:
            self.reset()

    def update(self, lm, w, t):
        self.present, self.lost_t, self.click, self.t = True, None, False, t
        self.lm = lm                                           # image landmarks (for cursor + drawing)
        self.point = ((lm[5].x + lm[9].x) / 2, (lm[5].y + lm[9].y) / 2)

        # speed (palm lengths / s, image plane)
        palm_px = max(math.hypot(lm[0].x - lm[9].x, lm[0].y - lm[9].y), 1e-4)
        if self.prev is not None and t > self.prev[0]:
            v = math.dist(self.point, self.prev[1]) / palm_px / (t - self.prev[0])
            self.speed = 0.5 * self.speed + 0.5 * v
        self.prev = (t, self.point)
        fast = self.speed > FAST_SPEED

        # metric features
        self.gaps.append(_d3(w[4], w[8]) * PALM_REF / max(_d3(w[0], w[9]), 1e-4))
        gap = sorted(self.gaps)[len(self.gaps) // 2]          # median of 3: kills 1-frame spikes
        self.gap, self.w = gap, w                              # exposed for pen pressure / eraser
        self.strength = min(1.0, max(0.0, (STRENGTH_FAR - gap) / (STRENGTH_FAR - PINCH_ON)))
        bends = [finger_bend(w, *f) for f in FINGERS]
        om = sum(bends[1:]) / 3                                # other fingers' mean bend (smoothed)
        self.om = om if self.om is None else 0.5 * self.om + 0.5 * om
        self.curl = [(b > CURL_BEND_OFF) if c else (b > CURL_BEND) for b, c in zip(bends, self.curl)]
        self.flex = index_flex(w)
        if self.base is None:
            self.base, self.rest_t = min(60.0, self.flex), t

        # clutch (fist): debounced, frozen during a tap and while in contact
        if not self.contact and not self.tap_lock:
            self.clutch_n = self.clutch_n + 1 if all(self.curl) != self.clutch else 0
            if self.clutch_n >= CLUTCH_FRAMES:
                self.clutch, self.clutch_n = not self.clutch, 0
                self.tap, self.first_tap = "blocked", None

        # contact = pinch with strong hysteresis
        prev_contact = self.contact
        if not self.contact:
            ok = gap < PINCH_ON and not fast and not self.clutch and not self.curl[0]
            self.on_n = self.on_n + 1 if ok else 0
            if self.on_n >= PINCH_ON_FRAMES:
                self.contact, self.on_n, self.off_n = True, 0, 0
                self.tap, self.first_tap = "blocked", None
        else:
            self.off_n = self.off_n + 1 if gap > PINCH_OFF else 0
            self.off_t = (self.off_t or t) if self.off_n else None
            if self.off_n >= 3 and t - self.off_t >= (RELEASE_S_FAST if fast else RELEASE_S):
                self.contact, self.off_n, self.off_t = False, 0, None
        self.phase = ("held" if prev_contact else "down") if self.contact else ("up" if prev_contact else "hover")

        # aim lock: closing pinch (briefly) or tap in progress
        closing = not self.contact and not self.clutch and gap < PRELOCK_GAP
        self.pre_t = (self.pre_t or t) if closing else None
        prelock = closing and t - self.pre_t <= PRELOCK_MAX_S
        if not self.contact and not self.clutch:
            self._update_tap(t, gap, fast)
        self.aim_lock = (not self.contact) and (prelock or (not self.clutch and self.tap_lock))

    def _update_tap(self, t, gap, fast):
        rel = self.flex - self.base
        if self.first_tap is not None and (fast or (self.tap == "idle" and t - self.first_tap > TAP_GAP_S)):
            self.first_tap = None                             # window expired / hand moved on
        bad = fast or gap < TAP_MIN_GAP
        if self.tap != "down" and rel >= TAP_REST and t - self.rest_t > 1.0:
            self.base = min(60.0, self.base + 0.02 * (self.flex - self.base))  # adopt a new resting pose
        if self.tap == "blocked":
            if rel < TAP_REST:
                self.tap = "idle"
        elif self.tap == "idle":
            if rel < TAP_REST:
                self.rest_t, self.rest_others = t, self.om
                self.base = min(60.0, self.base + 0.05 * (self.flex - self.base))
            elif rel > TAP_DOWN:
                if t - self.rest_t <= TAP_RISE_S and not bad and self.rest_others is not None:
                    self.tap, self.tap_t0 = "down", self.rest_t
                else:                                         # slow bend / moving / pinching
                    self.tap, self.first_tap = "blocked", None
        else:                                                 # "down"
            if bad or abs(self.om - self.rest_others) > TAP_OTHERS_DEG or t - self.tap_t0 > TAP_MAX_S:
                self.tap, self.first_tap = "blocked", None    # not a clean tap: wait for rest
            elif rel < TAP_UP:
                self.tap = "idle"
                if self.first_tap is not None and self.tap_t0 - self.first_tap <= TAP_GAP_S:
                    self.click, self.first_tap = True, None   # double tap -> one click
                else:
                    self.first_tap = t


class TouchGestures:
    """Up to two hands; detections are matched to slots by nearest point so IDs stay stable."""
    def __init__(self, max_hands=2):
        self.hands = [Hand(i) for i in range(max_hands)]

    def update(self, res, t):
        dets = []
        if res is not None and res.hand_landmarks:
            dets = list(zip(res.hand_landmarks, res.hand_world_landmarks))[:len(self.hands)]
        pts = [((lm[5].x + lm[9].x) / 2, (lm[5].y + lm[9].y) / 2) for lm, _ in dets]
        used = set()
        # greedy nearest match of detections to previously present hands
        pairs = sorted((math.dist(p, h.point), i, h.slot) for i, p in enumerate(pts)
                       for h in self.hands if h.present and h.point)
        assign = {}
        for _, i, s in pairs:
            if i not in assign and s not in used:
                assign[i] = s; used.add(s)
        for i in range(len(dets)):
            if i not in assign:                       # new hand: prefer an empty slot
                s = min((h for h in self.hands if h.slot not in used), key=lambda h: h.present).slot
                assign[i] = s; used.add(s)
        for i, (lm, w) in enumerate(dets):
            self.hands[assign[i]].update(lm, w, t)
        for h in self.hands:
            if h.slot not in used:
                h.lost(t)
        return self.hands
