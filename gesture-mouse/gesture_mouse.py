#!/usr/bin/env python3
"""
Gesture Mouse: control the Raspberry Pi desktop with one hand in front of a camera.

  Move your hand          -> move the cursor (it follows your knuckles, so pinching doesn't nudge it)
  Pinch thumb + index     -> left click   (hold the pinch ~0.4 s to drag, release to drop)
  Pinch thumb + middle    -> right click
  Index + middle up, move hand up/down -> scroll
  Fast swipe, open palm   -> next / previous browser tab
  Fist held 1 second      -> pause / resume (so your hand is free again)

An always-on-top overlay shows the camera, your tracked hand, the gestures, and live tips.
It hops to the other top corner when the cursor comes near, and clicks pass straight through it.
Works on Wayland and X11: the cursor is moved through a virtual input device (/dev/uinput).
"""
import argparse, glob, json, math, os, shutil, subprocess, sys, threading, time, urllib.request

# keep the terminal readable: silence MediaPipe/TensorFlow/OpenCV start-up chatter
os.environ.setdefault("GLOG_minloglevel", "2")
os.environ.setdefault("TF_CPP_MIN_LOG_LEVEL", "2")
os.environ.setdefault("OPENCV_LOG_LEVEL", "ERROR")
os.environ.setdefault("LIBCAMERA_LOG_LEVELS", "*:ERROR")

MODEL_URL = ("https://storage.googleapis.com/mediapipe-models/hand_landmarker/"
             "hand_landmarker/float16/1/hand_landmarker.task")
HERE = os.path.dirname(os.path.abspath(__file__))
MODEL = os.path.join(HERE, "hand_landmarker.task")
STATE_FILE = os.path.expanduser("~/.config/gesture-mouse/state.json")
THUMB_W, THUMB_H = 268, 201


def parse_args():
    p = argparse.ArgumentParser(description="Control the desktop with hand gestures.")
    p.add_argument("--camera", default="auto", help="'auto', 'pi', 'oak', a /dev/video path, or an index")
    p.add_argument("--list-cameras", action="store_true", help="show the cameras this Pi can see, then exit")
    p.add_argument("--width", type=int, default=640)
    p.add_argument("--height", type=int, default=480)
    p.add_argument("--box", type=float, nargs=4, default=[0.22, 0.18, 0.78, 0.68], metavar=("LEFT", "TOP", "RIGHT", "BOTTOM"),
                   help="part of the camera view that maps to the whole screen (0-1). Smaller box = less arm movement")
    p.add_argument("--smooth", type=float, default=1.0, help="steadiness when still (lower = steadier, laggier)")
    p.add_argument("--speed", type=float, default=8.0, help="responsiveness when moving fast (higher = snappier)")
    p.add_argument("--no-swipe", action="store_true", help="turn off the tab-switch swipe")
    p.add_argument("--no-idle", action="store_true", help="keep full speed even when no hand is in view")
    p.add_argument("--no-overlay", action="store_true", help="run without the on-screen overlay")
    p.add_argument("--mini", action="store_true", help="smaller overlay: camera and status only, no gesture list")
    p.add_argument("--tutorial", action="store_true", help="show the getting-started checklist again")
    p.add_argument("--preview", action="store_true", help=argparse.SUPPRESS)  # older name; the overlay is now always on
    p.add_argument("--verbose", action="store_true", help="show MediaPipe's internal log messages")
    p.add_argument("--dry-run", action="store_true", help="track and print gestures without moving the real cursor")
    return p.parse_args()


class OneEuro:
    """One Euro filter: very steady when the hand is still, low lag when it moves fast."""
    def __init__(self, mincutoff=1.0, beta=8.0, dcutoff=1.0):
        self.mincutoff, self.beta, self.dcutoff = mincutoff, beta, dcutoff
        self.reset()

    def reset(self):
        self.t = self.x = None
        self.dx = 0.0

    @staticmethod
    def _alpha(dt, cutoff):
        tau = 1.0 / (2 * math.pi * cutoff)
        return 1.0 / (1.0 + tau / dt)

    def __call__(self, x, t):
        if self.t is None:
            self.t, self.x = t, x
            return x
        dt = max(t - self.t, 1e-3)
        self.t = t
        ad = self._alpha(dt, self.dcutoff)
        self.dx = ad * ((x - self.x) / dt) + (1 - ad) * self.dx
        a = self._alpha(dt, self.mincutoff + self.beta * abs(self.dx))
        self.x = a * x + (1 - a) * self.x
        return self.x


class VirtualInput:
    """A virtual absolute mouse plus a tiny keyboard, created through /dev/uinput."""
    RANGE = 32767

    def __init__(self, dry=False):
        self.dry = dry
        if dry:
            return
        try:
            from evdev import UInput, AbsInfo, ecodes as e
        except ImportError:
            sys.exit("python-evdev is missing. Run ./install.sh first.")
        self.e = e
        mouse_caps = {
            e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE],
            e.EV_ABS: [(e.ABS_X, AbsInfo(0, 0, self.RANGE, 0, 0, 0)), (e.ABS_Y, AbsInfo(0, 0, self.RANGE, 0, 0, 0))],
            e.EV_REL: [e.REL_WHEEL],
        }
        try:
            self.mouse = UInput(mouse_caps, name="gesture-mouse-pointer", version=0x3)
            self.kbd = UInput({e.EV_KEY: [e.KEY_LEFTCTRL, e.KEY_LEFTSHIFT, e.KEY_TAB, e.KEY_PLAYPAUSE]}, name="gesture-mouse-keys", version=0x3)
        except PermissionError:
            sys.exit("No permission for /dev/uinput. Run ./install.sh, then log out and back in (or reboot).")
        except OSError as err:
            sys.exit(f"Could not create the virtual mouse ({err}). Try: sudo modprobe uinput")
        time.sleep(0.3)  # give the desktop a moment to pick up the new devices

    def move(self, x, y):
        if self.dry:
            return
        e = self.e
        self.mouse.write(e.EV_ABS, e.ABS_X, int(min(max(x, 0), 1) * self.RANGE))
        self.mouse.write(e.EV_ABS, e.ABS_Y, int(min(max(y, 0), 1) * self.RANGE))
        self.mouse.syn()

    def button(self, which, down):
        if self.dry:
            print(f"  [{which} {'down' if down else 'up'}]")
            return
        code = {"left": self.e.BTN_LEFT, "right": self.e.BTN_RIGHT}[which]
        self.mouse.write(self.e.EV_KEY, code, 1 if down else 0)
        self.mouse.syn()

    def click(self, which):
        self.button(which, True)
        time.sleep(0.02)
        self.button(which, False)

    def wheel(self, steps):
        if self.dry:
            print(f"  [scroll {steps:+d}]")
            return
        self.mouse.write(self.e.EV_REL, self.e.REL_WHEEL, steps)
        self.mouse.syn()

    def play_pause_key(self):
        if self.dry:
            print("  [play/pause key]")
            return
        self.kbd.write(self.e.EV_KEY, self.e.KEY_PLAYPAUSE, 1); self.kbd.syn()
        self.kbd.write(self.e.EV_KEY, self.e.KEY_PLAYPAUSE, 0); self.kbd.syn()

    def next_tab(self, forward):
        if self.dry:
            print(f"  [{'next' if forward else 'previous'} tab]")
            return
        e, k = self.e, self.kbd
        keys = [e.KEY_LEFTCTRL] + ([] if forward else [e.KEY_LEFTSHIFT]) + [e.KEY_TAB]
        for c in keys:
            k.write(e.EV_KEY, c, 1); k.syn()
        for c in reversed(keys):
            k.write(e.EV_KEY, c, 0); k.syn()

    def close(self):
        if not self.dry:
            for which in ("left", "right"):
                self.button(which, False)
            self.mouse.close(); self.kbd.close()


def find_cameras():
    """Pi cameras (through libcamera) and USB webcams (by stable id), in that order."""
    found = []
    try:
        from picamera2 import Picamera2
        for n, info in enumerate(Picamera2.global_camera_info()):
            found.append(("pi", n, f"Pi camera {n}: {info.get('Model', 'unknown')}"))
    except Exception as err:
        print(f"(Pi camera library not usable: {err})")
    try:
        import depthai as dai
        for n, info in enumerate(dai.Device.getAllAvailableDevices()):
            found.append(("oak", info, f"OAK camera {n}: {getattr(info, 'name', '') or 'Luxonis OAK'}"))
    except ImportError:
        pass
    except Exception as err:
        print(f"(OAK library problem: {err})")
    for path in sorted(glob.glob("/dev/v4l/by-id/*-video-index0")):
        found.append(("usb", os.path.realpath(path), f"USB webcam: {os.path.basename(path)} -> {os.path.realpath(path)}"))
    return found


NO_CAMERA = """No camera detected.
  Pi camera: power off, re-seat the ribbon cable (contacts facing the right way, latch closed),
             boot, then check with:  rpicam-hello --list-cameras
  OAK-D: plug it into a blue USB 3 port, then check with:
         python -c "import depthai as dai; print(dai.Device.getAllAvailableDevices())"
  USB webcam: plug it in, then check with:  ls /dev/v4l/by-id
Run ./run.sh --list-cameras to see what this Pi can find."""


def open_pi(n, w, h):
    from picamera2 import Picamera2
    cam = Picamera2(n)
    cam.configure(cam.create_video_configuration(main={"size": (w, h), "format": "RGB888"}))
    cam.start()
    time.sleep(0.5)
    # picamera2's "RGB888" arrives in BGR order, so flip the channels
    return lambda: cam.capture_array()[:, :, ::-1].copy(), cam.stop


def open_oak(info, w, h):
    """Colour camera of a Luxonis OAK (OAK-D, OAK-D Lite...). Supports DepthAI v3 and v2."""
    import depthai as dai
    if int(dai.__version__.split(".")[0]) >= 3:
        pipeline = dai.Pipeline()  # connects to the first OAK it finds
        cam = pipeline.create(dai.node.Camera).build(dai.CameraBoardSocket.CAM_A)
        q = cam.requestOutput((w, h), type=dai.ImgFrame.Type.BGR888p, fps=30).createOutputQueue(maxSize=2, blocking=False)
        pipeline.start()
        return (lambda: q.get().getCvFrame()[:, :, ::-1].copy()), pipeline.stop
    pipeline = dai.Pipeline()
    cam = pipeline.create(dai.node.ColorCamera)
    cam.setBoardSocket(dai.CameraBoardSocket.CAM_A)
    cam.setPreviewSize(w, h)
    cam.setInterleaved(False)
    cam.setColorOrder(dai.ColorCameraProperties.ColorOrder.RGB)
    cam.setFps(30)
    xout = pipeline.create(dai.node.XLinkOut)
    xout.setStreamName("rgb")
    cam.preview.link(xout.input)
    dev = dai.Device(pipeline, info) if info is not None else dai.Device(pipeline)
    q = dev.getOutputQueue("rgb", maxSize=2, blocking=False)
    return (lambda: q.get().getCvFrame()[:, :, ::-1].copy()), dev.close


def open_usb(dev, w, h):
    import cv2
    cap = cv2.VideoCapture(dev, cv2.CAP_V4L2)
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, w)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, h)
    if not cap.isOpened() or not cap.read()[0]:
        raise RuntimeError(f"could not read frames from {dev}")

    def read():
        ok, frame = cap.read()
        return cv2.cvtColor(frame, cv2.COLOR_BGR2RGB) if ok else None
    return read, cap.release


def open_camera(choice, w, h):
    """Returns (read_rgb_frame, release)."""
    if choice == "auto":
        cams = find_cameras()
        if not cams:
            sys.exit(NO_CAMERA)
        for kind, ref, label in cams:
            try:
                r = open_pi(ref, w, h) if kind == "pi" else open_oak(ref, w, h) if kind == "oak" else open_usb(ref, w, h)
                print(f"Camera: {label}")
                return r
            except Exception as err:
                print(f"(Skipping {label}: {err})")
        sys.exit("Found a camera but couldn't read from it. Close other apps using it and try again.")
    try:
        if choice == "pi":
            r = open_pi(0, w, h)
        elif choice == "oak":
            r = open_oak(None, w, h)
        else:
            r = open_usb(int(choice) if choice.isdigit() else choice, w, h)
    except Exception as err:
        sys.exit(f"Could not open camera '{choice}': {err}\n\n{NO_CAMERA}")
    print(f"Camera: {choice}")
    return r


def notify(msg):
    print(f"\n>> {msg}")


def run_quiet(cmd, capture=False):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=3)
        return r.stdout if capture else r.returncode == 0
    except Exception:
        return "" if capture else False


def change_volume(up, dry=False):
    """Raise or lower the volume by 5%; returns the new level (0-150) or None."""
    if dry:
        print(f"  [volume {'up' if up else 'down'}]")
        return None
    if shutil.which("wpctl"):
        run_quiet(["wpctl", "set-volume", "-l", "1.0", "@DEFAULT_AUDIO_SINK@", "5%+" if up else "5%-"])
        out = run_quiet(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], capture=True)
        try:
            return round(float(out.split()[1]) * 100)
        except Exception:
            return None
    if shutil.which("amixer"):
        out = run_quiet(["amixer", "sset", "Master", "5%+" if up else "5%-"], capture=True)
        try:
            return int(out.split("[")[1].split("%")[0])
        except Exception:
            return None
    return None


def play_pause(out):
    if shutil.which("playerctl") and run_quiet(["playerctl", "play-pause"]):
        return
    out.play_pause_key()


def take_screenshot(dry=False):
    """Saves a screenshot to ~/Pictures/Screenshots and returns the path, or None."""
    folder = os.path.expanduser("~/Pictures/Screenshots")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, time.strftime("Screenshot-%Y%m%d-%H%M%S.png"))
    if dry:
        print(f"  [screenshot -> {path}]")
        return path
    if os.environ.get("WAYLAND_DISPLAY") and shutil.which("grim") and run_quiet(["grim", path]):
        return path
    for cmd in (["scrot", path], ["import", "-window", "root", path]):
        if shutil.which(cmd[0]) and run_quiet(cmd):
            return path
    return None


def load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(st):
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, "w") as f:
            json.dump(st, f)
    except Exception:
        pass


TUTORIAL = [("move", "Move the cursor around", "Try it: move your open hand around inside the yellow box"),
            ("click", "Click something", "Try it: pinch thumb and index finger together, then let go"),
            ("scroll", "Scroll a page", "Try it: raise index and middle fingers, then move your hand up or down"),
            ("pause", "Pause and resume", "Try it: make a fist for 1 second, then again to resume")]


class Shared:
    """State the tracking thread publishes for the overlay to draw."""
    def __init__(self, box, tutorial):
        self.lock = threading.Lock()
        self.thumb = None          # mirrored RGB bytes, THUMB_W x THUMB_H
        self.hand = None           # 21 mirrored, normalised (x, y) points or None
        self.status = "starting"   # starting / no hand / move / pinch / drag / scroll / fist / paused
        self.action, self.action_t = None, 0.0
        self.cursor = None         # (x, y) 0-1 on screen, last place we put the cursor
        self.in_box = True
        self.fps = 0.0
        self.box = box
        self.tutorial = tutorial   # dict step -> done, or None when finished
        self.done_t = 0.0          # when the tutorial was completed (for a short "all set")
        self.running = True
        self.message, self.message_t = "", 0.0   # short-lived note, e.g. "Volume 45%"
        self.shot_request = False                 # the overlay hides itself, then takes the screenshot
        self.shot_func = None

    def note(self, msg):
        self.message, self.message_t = msg, time.monotonic()

    def flash(self, action):
        self.action, self.action_t = action, time.monotonic()


def track(a, shared, landmarker, read, out, mp):
    """Camera -> hand landmarks -> gestures -> virtual mouse. Runs in a background thread."""
    try:
        import cv2
    except ImportError:
        cv2 = None
    fx, fy = OneEuro(a.smooth, a.speed), OneEuro(a.smooth, a.speed)
    L, T, R, B = a.box
    pinch = rpinch = was_pinch = was_rpinch = dragging = paused = False
    pinch_t = freeze_until = last_right = last_swipe = 0.0
    fist_t, fist_done, scroll_y, swipe_hist = 0.0, False, None, []
    last_ts, frames, fps_t = 0, 0, time.monotonic()
    travel, last_cur, pauses = 0.0, None, 0
    pose, pose_t, pose_fired, last_vol = None, 0.0, False, 0.0   # held poses: volume, media, screenshot
    last_hand = time.monotonic()
    dist = lambda p, q: math.hypot(p[0] - q[0], p[1] - q[1])

    def tick(step):
        with shared.lock:
            t = shared.tutorial
            if t is not None and not t.get(step):
                t[step] = True
                if all(t.get(k) for k, _, _ in TUTORIAL):
                    shared.tutorial, shared.done_t = None, time.monotonic()
                    st = load_state(); st["tutorial_done"] = True; save_state(st)

    while shared.running:
        loop_t = time.monotonic()
        rgb = read()
        if rgb is None:
            continue
        now = time.monotonic()
        ts = max(last_ts + 1, int(now * 1000)); last_ts = ts
        res = landmarker.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), ts)
        h, w = rgb.shape[:2]
        frames += 1
        thumb = cv2.flip(cv2.resize(rgb, (THUMB_W, THUMB_H), interpolation=cv2.INTER_AREA), 1).tobytes() if cv2 is not None else None
        status, hand, in_box, cursor = "no hand", None, True, None

        if not res.hand_landmarks:
            if dragging:
                out.button("left", False); dragging = False
            pinch = rpinch = was_pinch = was_rpinch = False
            scroll_y, swipe_hist, fist_t = None, [], 0.0
            fx.reset(); fy.reset()
            pose, pose_fired = None, False
            if paused:
                status = "paused"
            elif not a.no_idle and now - last_hand > 2.0:
                status = "idle"
        else:
            last_hand = now
            lm = res.hand_landmarks[0]
            P = [(p.x * w / h, p.y) for p in lm]          # aspect-corrected, for distances
            Nm = [(1 - p.x, p.y) for p in lm]              # mirrored, for screen position
            hand = Nm
            size = dist(P[0], P[9]) or 1e-6
            ext = [dist(P[t], P[0]) / (dist(P[m], P[0]) or 1e-6) for t, m in ((8, 5), (12, 9), (16, 13), (20, 17))]
            up = [r > 1.5 for r in ext]
            curled = [r < 1.25 for r in ext]
            fist = all(curled) and dist(P[4], P[5]) / size < 0.5
            pi_d, pm_d = dist(P[4], P[8]) / size, dist(P[4], P[12]) / size
            pinch = (not fist) and ext[0] > 0.85 and pi_d < (0.45 if pinch else 0.3)
            rpinch = (not fist) and (not pinch) and ext[1] > 0.85 and pm_d < (0.45 if rpinch else 0.3)
            scroll_pose = up[0] and up[1] and curled[2] and curled[3] and pi_d > 0.45
            open_palm = all(up)
            thumb_out = dist(P[4], P[5]) / size > 0.55
            thumb_dy = (P[4][1] - P[2][1]) / size
            held = None
            if all(curled) and thumb_out and thumb_dy < -0.35:
                held = "vol_up"
            elif all(curled) and thumb_out and thumb_dy > 0.35:
                held = "vol_down"
            elif up[0] and up[1] and up[2] and curled[3] and not pinch:
                held = "media"
            elif thumb_out and up[3] and curled[0] and curled[1] and curled[2]:
                held = "shot"
            if held != pose:
                pose, pose_t, pose_fired = held, now, False
            ax = sum(Nm[i][0] for i in (0, 5, 9, 13)) / 4
            ay = sum(Nm[i][1] for i in (0, 5, 9, 13)) / 4
            in_box = L - 0.03 <= ax <= R + 0.03 and T - 0.03 <= ay <= B + 0.03

            if fist:
                fist_t = fist_t or now
                if now - fist_t > 1.0 and not fist_done:
                    paused, fist_done = not paused, True
                    pauses += 1
                    if dragging:
                        out.button("left", False); dragging = False
                    shared.flash("pause")
                    notify("Paused - make a fist again to resume" if paused else "Resumed")
                    if pauses >= 2:
                        tick("pause")
            else:
                fist_t, fist_done = 0.0, False

            if paused or fist:
                status = "paused" if paused else "fist"
            elif pose is not None:
                status = pose
                hold = now - pose_t
                if pose in ("vol_up", "vol_down"):
                    if hold > 0.35 and now - last_vol > 0.3:
                        level = change_volume(pose == "vol_up", a.dry_run)
                        last_vol = now
                        shared.flash("volume")
                        shared.note(f"Volume {level}%" if level is not None else ("Volume up" if pose == "vol_up" else "Volume down"))
                elif pose == "media" and hold > 0.5 and not pose_fired:
                    pose_fired = True
                    play_pause(out); shared.flash("media"); shared.note("Play / pause")
                elif pose == "shot" and hold > 0.6 and not pose_fired:
                    pose_fired = True
                    shared.flash("shot")
                    if shared.shot_func is not None:
                        shared.shot_request = True   # the overlay steps aside first
                    else:
                        path = take_screenshot(a.dry_run)
                        shared.note(f"Screenshot saved: {os.path.basename(path)}" if path else "Screenshot failed (is grim installed?)")
                        notify(shared.message)
            else:
                sx = min(max((ax - L) / (R - L), 0), 1)
                sy = min(max((ay - T) / (B - T), 0), 1)
                px, py = fx(sx, now), fy(sy, now)

                if scroll_pose:
                    status = "scroll"
                    if scroll_y is None:
                        scroll_y = sy
                    steps = int((scroll_y - sy) / 0.035)
                    if steps:
                        out.wheel(steps); scroll_y -= steps * 0.035
                        shared.flash("scroll"); tick("scroll")
                else:
                    scroll_y = None
                    status = "drag" if dragging else "pinch" if pinch else "move"
                    if pinch and not was_pinch:
                        pinch_t, freeze_until = now, now + 0.15
                    if pinch and not dragging and now - pinch_t > 0.38:
                        out.button("left", True); dragging = True
                    if not pinch and was_pinch:
                        if dragging:
                            out.button("left", False); dragging = False
                        else:
                            out.click("left"); shared.flash("click"); tick("click")
                        freeze_until = now + 0.12
                    if rpinch and not was_rpinch and now - last_right > 0.5:
                        out.click("right"); last_right, freeze_until = now, now + 0.2
                        shared.flash("right")
                    if not a.no_swipe and open_palm:
                        swipe_hist = [s for s in swipe_hist if now - s[0] < 0.3] + [(now, Nm[0][0])]
                        dx = swipe_hist[-1][1] - swipe_hist[0][1]
                        if abs(dx) > 0.22 and now - last_swipe > 0.8:
                            out.next_tab(dx > 0); last_swipe, swipe_hist = now, []
                            shared.flash("swipe")
                    else:
                        swipe_hist = []
                    if now >= freeze_until:
                        out.move(px, py)
                        cursor = (px, py)
                        if last_cur is not None:
                            travel += dist(cursor, last_cur)
                            if travel > 1.0:
                                tick("move")
                        last_cur = cursor
            was_pinch, was_rpinch = pinch, rpinch

        if now - fps_t >= 1:
            shared.fps = frames / (now - fps_t)
            print(f"\r{shared.fps:4.1f} fps | {status:8s}", end="", flush=True)
            frames, fps_t = 0, now
        with shared.lock:
            shared.thumb, shared.hand, shared.status, shared.in_box = thumb, hand, status, in_box
            if cursor is not None:
                shared.cursor = cursor
        if status == "idle":   # nobody's using it: check ~6 times a second to save CPU
            time.sleep(max(0.0, 1 / 6 - (time.monotonic() - loop_t)))


def main():
    a = parse_args()
    if not a.verbose:
        # MediaPipe's C++ code logs straight to the terminal; send that to /dev/null but keep Python's own messages
        keep = os.dup(2)
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, 2)
        sys.stderr = os.fdopen(keep, "w", buffering=1)
    if a.list_cameras:
        cams = find_cameras()
        print("\n".join(c[2] for c in cams) if cams else NO_CAMERA)
        return
    try:
        import mediapipe as mp
        from mediapipe.tasks.python import BaseOptions, vision
    except ImportError:
        sys.exit("MediaPipe is missing. Run ./install.sh first (and use ./run.sh to start).")
    if not os.path.exists(MODEL):
        print("Downloading the hand model (about 8 MB, first run only)...")
        urllib.request.urlretrieve(MODEL_URL, MODEL)

    landmarker = vision.HandLandmarker.create_from_options(vision.HandLandmarkerOptions(
        base_options=BaseOptions(model_asset_path=MODEL), running_mode=vision.RunningMode.VIDEO,
        num_hands=1, min_hand_detection_confidence=0.5, min_hand_presence_confidence=0.5, min_tracking_confidence=0.5))
    read, release = open_camera(a.camera, a.width, a.height)
    out = VirtualInput(dry=a.dry_run)

    st = load_state()
    tutorial = {k: False for k, _, _ in TUTORIAL} if (a.tutorial or not st.get("tutorial_done")) else None
    shared = Shared(a.box, tutorial)
    worker = threading.Thread(target=track, args=(a, shared, landmarker, read, out, mp), daemon=True)

    print("Gesture Mouse running. Fist for 1 second pauses/resumes. Ctrl+C to quit.")
    try:
        overlay = None
        if not a.no_overlay:
            try:
                import overlay
            except Exception as err:
                print(f"(Overlay unavailable, running without it: {err})")
                overlay = None
        if overlay is not None:
            shared.shot_func = lambda: take_screenshot(a.dry_run)
        worker.start()
        if overlay is not None:
            overlay.run(shared, worker, mini=a.mini, tutorial=TUTORIAL)
        else:
            while worker.is_alive():
                worker.join(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        shared.running = False
        worker.join(2) if worker.is_alive() else None
        print("\nStopping.")
        out.close()
        release()
        landmarker.close()


if __name__ == "__main__":
    main()
