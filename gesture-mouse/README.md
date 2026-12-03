# Gesture Mouse for Raspberry Pi

Control the Raspberry Pi desktop with one hand in front of a camera: a Luxonis OAK (OAK-D, OAK-D Lite...), the Pi camera, or a USB webcam. It uses the same MediaPipe hand tracking as Air Strings and Air Race, and everything runs on the Pi.

## Gestures

| Gesture | Action |
|---|---|
| Move your hand | Move the cursor (it follows your knuckles, so pinching doesn't nudge it) |
| Quick pinch, thumb + index | Left click |
| Pinch and hold ~0.4 s, then move | Drag; let go to drop |
| Pinch thumb + middle finger | Right click |
| Index + middle finger up, move hand up/down | Scroll |
| Fast sideways swipe with an open palm | Next / previous browser tab |
| Fist held for 1 second | Pause or resume tracking |
| Thumbs up / thumbs down, hold | Volume up / down (repeats while held) |
| Three fingers up (index, middle, ring) | Play / pause media |
| Thumb and little finger out | Screenshot to `~/Pictures/Screenshots` (the overlay steps aside first) |

When no hand has been in view for 2 seconds, it drops to about 6 checks a second to save CPU, and wakes instantly when a hand appears (turn off with `--no-idle`).

## On-screen overlay

While it runs, a small panel stays on top of everything:

- the camera view with your tracked hand and the **yellow box** (the part of the view that maps to the whole screen)
- a status light and a live tip for what to do next
- the gesture list, with the gesture you're doing **highlighted**
- a short getting-started checklist the first time (bring it back with `--tutorial`)

It never takes focus, clicks pass straight through it, and it jumps to the other top corner when the cursor comes near. Use `--mini` for a smaller panel or `--no-overlay` to hide it.

## Setup (once)

Needs 64-bit Raspberry Pi OS. A Pi 5 runs it smoothly; a Pi 4 works at a lower frame rate.

```bash
git clone https://github.com/rajeshtiwary0/air-strings.git
cd air-strings/gesture-mouse
chmod +x install.sh && ./install.sh
```

Then **log out and back in** (or reboot) so the new permissions apply.

## Run

```bash
cd ~/air-strings/gesture-mouse
./run.sh               # with the on-screen overlay
./run.sh --mini        # smaller overlay
./run.sh --no-overlay  # no overlay, lightest on the CPU
```

Press `Ctrl+C` in the terminal to stop.

## Tuning

| Option | What it does |
|---|---|
| `--box 0.22 0.18 0.78 0.68` | The part of the camera view that maps to the whole screen (left top right bottom, 0–1). Smaller box = less arm movement. |
| `--smooth 1.0` | Lower = steadier cursor when still, but a bit laggier. |
| `--speed 8` | Higher = snappier on fast moves. |
| `--camera oak` / `--camera pi` / `--camera 0` | Force an OAK, the Pi camera, or a USB webcam. |
| `--no-swipe` | Turn off the tab-switch swipe. |
| `--no-idle` | Stay at full speed even when no hand is in view. |
| `--dry-run` | Print gestures without moving the real cursor. |

## Troubleshooting

- **OAK-D not found or disconnecting**: use a blue USB 3 port, and the OAK-D's own power supply if it has one (the Pi's USB ports may not power it on their own).
- **"No camera detected"**: run `./run.sh --list-cameras`. For a Pi camera, check `rpicam-hello --list-cameras` (re-seat the ribbon cable with the Pi powered off if it lists nothing). For a USB webcam, check `ls /dev/v4l/by-id`.
- **"No permission for /dev/uinput"**: log out and back in after `install.sh`; if it persists, reboot.
- **MediaPipe won't install**: newer Raspberry Pi OS uses Python 3.13; the installer then switches to Python 3.12 automatically. That Python can't use the Pi camera library, so use a USB webcam.
- **Cursor drifts or shakes**: lower `--smooth`, add light in front of you, keep your hand 40–70 cm from the camera.
- **Start automatically at login**: add `~/air-strings/gesture-mouse/run.sh` to your desktop's autostart.
