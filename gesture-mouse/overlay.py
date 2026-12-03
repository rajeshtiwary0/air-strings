"""
Always-on-top overlay for Gesture Mouse (GTK 3).

On Wayland desktops (labwc, Wayfire...) it uses the layer-shell overlay layer, so it stays above every
window without taking focus. Clicks pass straight through it, and it hops to the other top corner
whenever the gesture cursor comes near. On X11 it falls back to a small always-on-top popup.
"""
import math, signal, time

import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Pango", "1.0")
gi.require_version("PangoCairo", "1.0")
from gi.repository import Gdk, GdkPixbuf, GLib, Gtk, Pango, PangoCairo  # noqa: E402
import cairo  # noqa: E402

try:
    gi.require_version("GtkLayerShell", "0.1")
    from gi.repository import GtkLayerShell
except (ValueError, ImportError):
    GtkLayerShell = None

THUMB_W, THUMB_H = 268, 201
W, PAD, MARGIN = 292, 12, 14
GOLD, GREEN, RED, BLUE, INK, DIM = (1, .78, .29), (.49, 1, .7), (1, .42, .42), (.5, .83, 1), (1, .97, .93), (.75, .76, .8)
CONN = [(0, 1), (1, 2), (2, 3), (3, 4), (0, 5), (5, 6), (6, 7), (7, 8), (5, 9), (9, 10), (10, 11), (11, 12),
        (9, 13), (13, 14), (14, 15), (15, 16), (13, 17), (17, 18), (18, 19), (19, 20), (0, 17)]
HINTS = [("move", "Move hand", "Cursor"), ("click", "Pinch thumb + index", "Click"),
         ("drag", "Pinch and hold, move", "Drag"), ("right", "Pinch thumb + middle", "Right-click"),
         ("scroll", "Two fingers up, move", "Scroll"), ("swipe", "Swipe with open palm", "Switch tab"),
         ("pause", "Fist for 1 second", "Pause"), ("volume", "Thumbs up / down, hold", "Volume"),
         ("media", "Three fingers up", "Play / pause"), ("shot", "Thumb + pinky out", "Screenshot")]
STATUS = {"starting": ("Starting camera", DIM), "no hand": ("No hand in view", DIM), "move": ("Tracking", GREEN),
          "pinch": ("Pinching", GOLD), "drag": ("Dragging", GOLD), "scroll": ("Scrolling", BLUE),
          "fist": ("Fist - hold to pause", GOLD), "paused": ("Paused", RED),
          "idle": ("Idle - saving power", DIM), "vol_up": ("Volume up", BLUE), "vol_down": ("Volume down", BLUE),
          "media": ("Play / pause", BLUE), "shot": ("Screenshot", BLUE)}


def rrect(cr, x, y, w, h, r):
    cr.new_sub_path()
    cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    cr.close_path()


def text(cr, s, x, y, size=10, color=INK, bold=False, width=None, align=Pango.Alignment.LEFT):
    layout = PangoCairo.create_layout(cr)
    layout.set_font_description(Pango.FontDescription(f"Sans {'Bold ' if bold else ''}{size}"))
    if width:
        layout.set_width(int(width * Pango.SCALE))
        layout.set_wrap(Pango.WrapMode.WORD)
        layout.set_alignment(align)
    layout.set_text(s, -1)
    cr.set_source_rgb(*color)
    cr.move_to(x, y)
    PangoCairo.show_layout(cr, layout)
    return layout.get_pixel_size()[1]


def run(shared, worker, mini=False, tutorial=()):
    win = Gtk.Window(type=Gtk.WindowType.TOPLEVEL if GtkLayerShell else Gtk.WindowType.POPUP)
    use_layer = False
    if GtkLayerShell is not None:
        try:
            use_layer = GtkLayerShell.is_supported() if hasattr(GtkLayerShell, "is_supported") else True
        except Exception:
            use_layer = False
    if use_layer:
        GtkLayerShell.init_for_window(win)
        GtkLayerShell.set_layer(win, GtkLayerShell.Layer.OVERLAY)
        GtkLayerShell.set_namespace(win, "gesture-mouse")
        try:
            GtkLayerShell.set_keyboard_mode(win, GtkLayerShell.KeyboardMode.NONE)
        except AttributeError:
            GtkLayerShell.set_keyboard_interactivity(win, False)
        GtkLayerShell.set_anchor(win, GtkLayerShell.Edge.TOP, True)
        GtkLayerShell.set_anchor(win, GtkLayerShell.Edge.LEFT, True)
        GtkLayerShell.set_margin(win, GtkLayerShell.Edge.TOP, MARGIN)
        GtkLayerShell.set_margin(win, GtkLayerShell.Edge.LEFT, MARGIN)
        GtkLayerShell.set_margin(win, GtkLayerShell.Edge.RIGHT, MARGIN)
    else:
        win.set_keep_above(True)
        win.set_skip_taskbar_hint(True)
        win.set_accept_focus(False)
    win.set_title("Gesture Mouse")
    win.set_decorated(False)
    win.set_app_paintable(True)
    visual = win.get_screen().get_rgba_visual()
    if visual is not None:
        win.set_visual(visual)

    area = Gtk.DrawingArea()
    win.add(area)
    ui = {"side": "left", "hop_t": 0.0, "h": 0}

    def height():
        h = PAD + 22 + THUMB_H + 10 + 24 + 52
        if not mini:
            h += 10 + 18 + len(HINTS) * 22
        if shared.tutorial is not None:
            h += 10 + 18 + len(tutorial) * 20
        return h + PAD

    def monitor_size():
        display = Gdk.Display.get_default()
        mon = display.get_primary_monitor() or display.get_monitor(0)
        g = mon.get_geometry()
        return g.width, g.height

    def place():
        if use_layer:
            GtkLayerShell.set_anchor(win, GtkLayerShell.Edge.LEFT, ui["side"] == "left")
            GtkLayerShell.set_anchor(win, GtkLayerShell.Edge.RIGHT, ui["side"] == "right")
        else:
            sw, _ = monitor_size()
            win.move(MARGIN if ui["side"] == "left" else sw - W - MARGIN, MARGIN)

    def on_realize(_w):
        try:  # let every click pass through the overlay
            win.input_shape_combine_region(cairo.Region())
        except Exception:
            pass

    def draw(_w, cr):
        now = time.monotonic()
        with shared.lock:
            thumb, hand, status, in_box = shared.thumb, shared.hand, shared.status, shared.in_box
            action = shared.action if now - shared.action_t < 0.9 else None
            tut, done_t, fps, box = (dict(shared.tutorial) if shared.tutorial is not None else None), shared.done_t, shared.fps, shared.box
            note = shared.message if now - shared.message_t < 2.5 else ""
        H = ui["h"]
        cr.set_operator(cairo.OPERATOR_SOURCE)
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        cr.set_operator(cairo.OPERATOR_OVER)
        rrect(cr, .5, .5, W - 1, H - 1, 16)
        cr.set_source_rgba(.05, .07, .11, .86)
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, .14)
        cr.set_line_width(1)
        cr.stroke()

        y = PAD
        text(cr, "Gesture Mouse", PAD, y, 10.5, INK, bold=True)
        label, col = STATUS.get(status, (status, DIM))
        cr.set_source_rgb(*col)
        cr.arc(W - PAD - 5, y + 9, 5, 0, 2 * math.pi)
        cr.fill()
        text(cr, f"{fps:.0f} fps", W - PAD - 70, y + 1, 8.5, DIM, width=56, align=Pango.Alignment.RIGHT)
        y += 22

        # camera with the tracked hand and the active box
        tx = (W - THUMB_W) / 2
        cr.save()
        rrect(cr, tx, y, THUMB_W, THUMB_H, 10)
        cr.clip()
        if thumb is not None:
            pb = GdkPixbuf.Pixbuf.new_from_bytes(GLib.Bytes.new(thumb), GdkPixbuf.Colorspace.RGB, False, 8, THUMB_W, THUMB_H, THUMB_W * 3)
            Gdk.cairo_set_source_pixbuf(cr, pb, tx, y)
            cr.paint()
            cr.set_source_rgba(0, 0, 0, .25)
            cr.paint()
        else:
            cr.set_source_rgb(.1, .12, .16)
            cr.paint()
        L, T, R, B = box
        cr.set_source_rgba(*GOLD, .9 if in_box else .45)
        cr.set_line_width(2)
        cr.set_dash([6, 4])
        cr.rectangle(tx + L * THUMB_W, y + T * THUMB_H, (R - L) * THUMB_W, (B - T) * THUMB_H)
        cr.stroke()
        cr.set_dash([])
        if hand:
            hc = RED if status in ("paused", "fist") else GOLD if status in ("pinch", "drag") else BLUE if status == "scroll" else GREEN
            pts = [(tx + p[0] * THUMB_W, y + p[1] * THUMB_H) for p in hand]
            cr.set_source_rgba(*hc, .95)
            cr.set_line_width(2.2)
            for i, j in CONN:
                cr.move_to(*pts[i]); cr.line_to(*pts[j])
            cr.stroke()
            cr.set_source_rgb(1, 1, 1)
            for px, py in pts:
                cr.arc(px, py, 2.4, 0, 2 * math.pi); cr.fill()
        cr.restore()
        y += THUMB_H + 10

        text(cr, label, PAD, y, 10.5, col, bold=True)
        y += 24

        # one live tip, most important first
        if note:
            tip = note
        elif status == "paused":
            tip = "Paused. Hold a fist for 1 second to resume."
        elif status in ("no hand", "starting", "idle"):
            tip = "Raise one hand so the camera can see it, palm facing the screen."
        elif not in_box:
            tip = "Bring your hand inside the yellow box - it maps to the whole screen."
        elif status == "drag":
            tip = "Dragging. Open the pinch to drop."
        elif tut is not None:
            nxt = next((t for t in tutorial if not tut.get(t[0])), None)
            tip = nxt[2] if nxt else ""
        elif now - done_t < 6:
            tip = "You're all set! Make a fist any time to pause."
        else:
            tip = "Tip: a smaller arm movement is enough - the yellow box covers the whole screen."
        rrect(cr, PAD, y, W - PAD * 2, 44, 8)
        cr.set_source_rgba(*GOLD, .12)
        cr.fill()
        text(cr, tip, PAD + 8, y + 5, 9, GOLD, width=W - PAD * 2 - 16)
        y += 52

        if not mini:
            y += 10
            text(cr, "GESTURES", PAD, y, 8, DIM, bold=True)
            y += 18
            for key, how, what in HINTS:
                live = (key == action) or (key == "move" and status == "move" and not action) or \
                       (key == "drag" and status == "drag") or (key == "scroll" and status == "scroll") or \
                       (key == "pause" and status in ("fist", "paused")) or \
                       (key == "volume" and status in ("vol_up", "vol_down")) or (key == status)
                if live:
                    rrect(cr, PAD - 4, y - 2, W - PAD * 2 + 8, 21, 6)
                    cr.set_source_rgba(*GOLD, .2)
                    cr.fill()
                text(cr, how, PAD + 2, y, 9.5, INK if live else DIM)
                text(cr, what, W - PAD - 100, y, 9.5, GOLD if live else INK, bold=True, width=98, align=Pango.Alignment.RIGHT)
                y += 22

        if tut is not None:
            y += 10
            n = sum(1 for k, _, _ in tutorial if tut.get(k))
            text(cr, f"GETTING STARTED  {n}/{len(tutorial)}", PAD, y, 8, DIM, bold=True)
            y += 18
            for key, label2, _ in tutorial:
                ok = tut.get(key)
                cr.set_source_rgba(*(GREEN if ok else DIM), 1 if ok else .6)
                cr.set_line_width(1.6)
                rrect(cr, PAD + 2, y + 3, 12, 12, 3)
                if ok:
                    cr.fill()
                    cr.set_source_rgb(.05, .07, .11)
                    cr.move_to(PAD + 5, y + 9); cr.line_to(PAD + 8, y + 12); cr.line_to(PAD + 12, y + 6)
                cr.stroke()
                text(cr, label2, PAD + 22, y + 1, 9.5, INK if not ok else GREEN)
                y += 20
        return True

    def shoot():
        path = shared.shot_func()
        shared.note(f"Screenshot saved: {path.split('/')[-1]}" if path else "Screenshot failed (is grim installed?)")
        print(f"\n>> {shared.message}")
        win.show_all()
        return False

    def tick():
        if not worker.is_alive() or not shared.running:
            Gtk.main_quit()
            return False
        if shared.shot_request:
            shared.shot_request = False
            win.hide()
            GLib.timeout_add(250, shoot)
            return True
        h = height()
        if h != ui["h"]:
            ui["h"] = h
            area.set_size_request(W, h)
            win.resize(W, h)
        # hop to the other corner when the gesture cursor comes near
        with shared.lock:
            cur = shared.cursor
        now = time.monotonic()
        if cur is not None and now - ui["hop_t"] > 0.6:
            sw, sh = monitor_size()
            cx, cy = cur[0] * sw, cur[1] * sh
            x0 = MARGIN if ui["side"] == "left" else sw - W - MARGIN
            reach = 48
            if x0 - reach <= cx <= x0 + W + reach and cy <= MARGIN + ui["h"] + 40 + reach:
                ui["side"] = "right" if ui["side"] == "left" else "left"
                ui["hop_t"] = now
                place()
        area.queue_draw()
        return True

    win.connect("realize", on_realize)
    area.connect("draw", draw)
    ui["h"] = height()
    area.set_size_request(W, ui["h"])
    place()
    win.show_all()
    GLib.timeout_add(40, tick)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, lambda *_: (Gtk.main_quit(), False)[1])
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, lambda *_: (Gtk.main_quit(), False)[1])
    if not use_layer:
        print("(Overlay: layer-shell not available, using an always-on-top window instead)")
    Gtk.main()
