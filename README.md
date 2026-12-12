<p align="center">
  <img src="assets/logo.svg" width="128" alt="AirMouse logo">
</p>

<h1 align="center">AirMouse</h1>

<p align="center">
  Use your hand in front of a webcam like a finger on a touchscreen.<br>
  Runs locally on Windows: no cloud, no account, and the camera image never leaves your PC.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/status-under%20development-orange" alt="Status: under development">
  <img src="https://img.shields.io/badge/platform-Windows%2010%20%7C%2011-0078D6" alt="Platform: Windows">
  <img src="https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white" alt="Python 3.10+">
  <img src="https://img.shields.io/badge/license-MIT-green" alt="MIT license">
</p>

> [!WARNING]
> **AirMouse is under active development.** Gestures, thresholds and controls are still changing, and you may hit bugs. Feedback and issues are welcome.

<p align="center">
  <img src="assets/preview.png" width="820" alt="AirMouse preview window: two tracked hand skeletons, the right hand pinching to touch">
</p>

## What it does

AirMouse tracks up to two hands with [MediaPipe Hand Landmarker](https://ai.google.dev/edge/mediapipe/solutions/vision/hand_landmarker) and turns them into **native Windows touch input**, so scrolling, dragging, pinch-zoom and press-and-hold work the way they do on a touchscreen.

## Gesture guide

The drawings use the same colors as the preview window: <b>green</b> skeleton, <b>orange</b> rings while touching, <b>cyan</b> rings while the aim is locked for a tap.

<table>
  <tr>
    <td align="center" valign="top" width="25%"><img src="assets/gestures/hover.svg" width="200" alt="Open hand moving, pointer follows"><br><b>Move the pointer</b><br><sub>Open hand, palm to the camera. The pointer follows your palm, so pinching doesn't move it.</sub></td>
    <td align="center" valign="top" width="25%"><img src="assets/gestures/tap.svg" width="200" alt="Quick pinch of thumb and index"><br><b>Tap / click</b><br><sub>Pinch thumb and index together and open again quickly.</sub></td>
    <td align="center" valign="top" width="25%"><img src="assets/gestures/drag.svg" width="200" alt="Pinch and move sideways"><br><b>Swipe, drag, scroll</b><br><sub>Pinch, keep pinching, and move. Open your hand to let go.</sub></td>
    <td align="center" valign="top" width="25%"><img src="assets/gestures/right-click.svg" width="200" alt="Pinch and hold with a progress ring"><br><b>Right click</b><br><sub>Pinch and hold still for about a second until the Windows ring completes.</sub></td>
  </tr>
  <tr>
    <td align="center" valign="top"><img src="assets/gestures/zoom.svg" width="200" alt="Both hands pinching, moving apart"><br><b>Zoom and rotate</b><br><sub>Pinch with both hands, then move them apart, together, or around.</sub></td>
    <td align="center" valign="top"><img src="assets/gestures/double-tap.svg" width="200" alt="Index finger tapping down twice"><br><b>Left click (alternative)</b><br><sub>Tap your index finger down twice, quickly. A single tap does nothing.</sub></td>
    <td align="center" valign="top"><img src="assets/gestures/fist.svg" width="200" alt="Closed fist"><br><b>Freeze the pointer</b><br><sub>Make a fist to re-center your hand, like lifting a mouse off the desk.</sub></td>
    <td align="center" valign="top"><img src="assets/gestures/pause.svg" width="200" alt="Ctrl Alt P keys"><br><b>Pause</b><br><sub><code>Ctrl+Alt+P</code> from any app. <code>Ctrl+Alt+Q</code> quits.</sub></td>
  </tr>
</table>

**Pen mode** (`--pen` or press `M`): open hand = pen hovering · thumb + index pinch = draw (tighter pinch = more pressure) · thumb + middle pinch = eraser · other hand pinch = touch to pan · double-tap index = click.

**Tips:** sit 40–60 cm from the camera in good light, keep your whole hand (wrist included) inside the grey frame, and rest your elbow on the desk for fine aiming.

### Modes
- **Touch** (default): native Windows touch injection.
- **Pen** (`--pen` or press `M`): a virtual pen for Photoshop, Krita, OneNote and similar apps. A tighter pinch gives more pressure, and thumb + middle finger is the eraser.
- **Mouse** (`--mouse`): plain left-button mouse, for apps that ignore touch.

### Privacy
By default the preview window shows **only the hand skeleton**, not the camera picture. Press `V` to show the camera image. Nothing is recorded or sent anywhere.

## Getting started

Requirements: Windows 10 or 11, a webcam, and Python 3.10 or newer.

```powershell
git clone https://github.com/hossamshawki-oss/AirMouse.git
cd AirMouse
python -m pip install -r requirements.txt
python air_mouse.py
```

On first run it downloads the MediaPipe hand model (about 8 MB) next to the scripts.

Sit 40–60 cm from the camera with your palm facing it and keep your whole hand inside the grey frame in the preview.
There's a full illustrated guide in [`docs/guide.html`](docs/guide.html).

### Gestures
| Gesture | Action |
|---|---|
| Open hand, move | Move the pointer (it follows your palm) |
| Quick pinch (thumb + index) | Tap / click |
| Pinch and move | Swipe, drag or scroll |
| Pinch and hold still (~1 s) | Right click |
| Both hands pinching | Zoom and rotate |
| Double-tap index finger | Left click (alternative) |
| Fist | Freeze the pointer to re-center your hand |

**Pen mode**

| Gesture | Action |
|---|---|
| Open hand | Pen hovering (brush outline) |
| Thumb + index pinch | Draw (tighter pinch = more pressure) |
| Thumb + middle pinch | Eraser |
| Other hand pinch | Touch, to pan |
| Double-tap index | Click |

### Keys
| Key | Action |
|---|---|
| `Ctrl+Alt+Q` | Quit (works from any app) |
| `Ctrl+Alt+P` | Pause or resume (works from any app) |
| `Q` / `Esc` | Quit (preview window focused) |
| `P` | Pause or resume |
| `M` | Cycle touch → pen → mouse |
| `V` | Show or hide the camera picture |

## How it works

| File | Role |
|---|---|
| `air_mouse.py` | Main loop, preview overlay, mode switching |
| `gestures.py` | Per-hand gesture state machine (pinch hysteresis, air-tap, clutch) |
| `cursor_pipeline.py` | Hand → screen mapping and One Euro smoothing |
| `touch_inject.py` / `pen_inject.py` | Windows pointer injection (touch and pen) |
| `fastcam.py` | Low-latency threaded camera capture |
| `safety.py` | DPI awareness, global hotkeys, model download |

Gestures use MediaPipe's **metric world landmarks**, so thresholds are rotation-invariant and scaled to your palm size rather than your distance from the camera.

## Bonus: Air Strings

[`demos/air-strings.html`](demos/air-strings.html) is a small browser toy built on the same hand tracking: pinch to stretch strings in the air, then swipe across them to play notes. Open it in Chrome or Edge and allow the camera.

## Roadmap
- [ ] Settings file for thresholds and camera choice
- [ ] Tray icon and one-click installer
- [ ] Calibration step for different hand sizes and camera angles
- [ ] More gestures (three-finger swipe, app switching)

## License
[MIT](LICENSE)
