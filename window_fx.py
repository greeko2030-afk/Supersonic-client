"""Desktop style window effects: "magic lamp" (the window pours into the taskbar and back) and "shatter" (it breaks
into pieces when closed). The window and the screen behind it are captured, then drawn on a borderless overlay.
Any problem (no screen capture, Wayland, second monitor) skips the effect: `done` is always called exactly once."""
import math
import random
import time
import tkinter as tk


def ease(t):
    t = min(1.0, max(0.0, t))
    return t * t * (3 - 2 * t)


def lamp_strips(t, x, y, w, h, tx, ty, n=60):
    """Magic lamp at progress t (0 = window, 1 = gone into the point tx,ty) -> [(strip, left, top, width, height)].
    The lower strips leave first, so the bottom is pulled into a narrow neck and the rest follows."""
    def edge(v):                                             # v = 0 top edge .. 1 bottom edge of the window
        p = ease(t * 1.7 - (1 - v) * 0.7)
        cx = x + w / 2 + (tx - (x + w / 2)) * ease(p * 1.1)
        return y + v * h + (ty - (y + v * h)) * p, max(2.0, w * (1 - ease(p * 1.25)) + 2 * p), cx
    out = []
    for i in range(n):
        top, w0, c0 = edge(i / n)
        bottom, w1, c1 = edge((i + 1) / n)
        if bottom - top < 0.4:
            continue
        width = (w0 + w1) / 2
        out.append((i, int((c0 + c1) / 2 - width / 2), int(top), max(1, int(width)), int(bottom - top) + 1))
    return out


def shard_paths(w, h, cols=9, rows=6, seed=None):
    """Triangles covering the window plus how each one flies: [(points, vx, vy, spin)]."""
    rnd = random.Random(seed)
    pts = [[(w * i / cols + (rnd.uniform(-.3, .3) * w / cols if 0 < i < cols else 0),
             h * j / rows + (rnd.uniform(-.3, .3) * h / rows if 0 < j < rows else 0))
            for i in range(cols + 1)] for j in range(rows + 1)]
    out = []
    for j in range(rows):
        for i in range(cols):
            a, b, c, d = pts[j][i], pts[j][i + 1], pts[j + 1][i + 1], pts[j + 1][i]
            for tri in ((a, b, c), (a, c, d)):
                cx, cy = sum(p[0] for p in tri) / 3, sum(p[1] for p in tri) / 3
                out.append((tri, (cx - w / 2) * rnd.uniform(.9, 1.8), (cy - h / 2) * rnd.uniform(.6, 1.4) - rnd.uniform(40, 220),
                            rnd.uniform(-320, 320)))
    return out


class _Effect:
    def __init__(self, app, done):
        self.app, self._done, self.overlay, self.finished = app, done, None, False

    def finish(self):
        if self.finished:
            return
        self.finished = True
        try:
            self._done()                                     # show / hide / destroy the real window first
        finally:
            try:
                if self.overlay is not None and self.overlay.winfo_exists():
                    self.overlay.destroy()
            except tk.TclError:
                pass                                         # the app itself was destroyed

    def show_overlay(self, background):
        from PIL import ImageTk
        o = self.overlay = tk.Toplevel(self.app)
        o.overrideredirect(True)
        o.geometry(f"{background.width}x{background.height}+0+0")
        o.attributes("-topmost", True)
        self.canvas = tk.Canvas(o, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.photo = ImageTk.PhotoImage(background, master=o)
        self.item = self.canvas.create_image(0, 0, anchor="nw", image=self.photo)
        o.lift()

    def run(self, duration, draw):
        start = time.monotonic()

        def step():
            try:
                t = min(1.0, (time.monotonic() - start) / duration)
                self.photo.paste(draw(t))
                if t < 1:
                    self.overlay.after(12, step)
                else:
                    self.finish()
            except Exception:                                # noqa: BLE001
                self.finish()
        step()


def _window_box(app):
    app.update_idletasks()
    x, y, w, h = app.winfo_rootx(), app.winfo_rooty(), app.winfo_width(), app.winfo_height()
    if x < 0 or y < 0 or w < 50 or h < 50 or x + w > app.winfo_screenwidth() or y + h > app.winfo_screenheight():
        raise ValueError("window is not fully on the main screen")
    return x, y, w, h


def _grab(box=None):
    from PIL import ImageGrab
    return ImageGrab.grab(bbox=box).convert("RGB")


def magic_lamp(app, done, image=None, box=None, restore=False, duration=0.55):
    """restore=False: the visible window pours into the taskbar, then done() (hide it).
    restore=True: needs the image and box returned by the earlier call; flows back, then done() (show it)."""
    fx = _Effect(app, done)
    try:
        if not restore:
            box = _window_box(app)
            x, y, w, h = box
            image = _grab((x, y, x + w, y + h))
            app.withdraw()
            app.update()

        def begin():
            try:
                back = _grab()
                x, y, w, h = box
                fx.show_overlay(back)

                def draw(t):
                    frame = back.copy()
                    k = 1 - t if restore else t
                    n = 60
                    for i, left, top, sw, sh in lamp_strips(k, x, y, w, h, back.width / 2, back.height - 4, n):
                        piece = image.crop((0, h * i // n, w, max(h * i // n + 1, h * (i + 1) // n)))
                        frame.paste(piece.resize((sw, sh)), (left, top))
                    return frame
                if not restore:
                    fx.photo.paste(draw(0))
                fx.run(duration, draw)
            except Exception:                                # noqa: BLE001
                fx.finish()
        app.after(180, begin)                                # let the desktop redraw without the window
    except Exception:                                        # noqa: BLE001
        fx.finish()
    return image, box


def shatter(app, done, duration=0.8):
    """Break the window into falling pieces, then done() (destroy it)."""
    fx = _Effect(app, done)
    try:
        from PIL import Image, ImageDraw
        x, y, w, h = _window_box(app)
        image = _grab((x, y, x + w, y + h)).convert("RGBA")
        pieces = []
        for tri, vx, vy, spin in shard_paths(w, h):
            left, top = int(min(p[0] for p in tri)), int(min(p[1] for p in tri))
            right, bottom = math.ceil(max(p[0] for p in tri)), math.ceil(max(p[1] for p in tri))
            mask = Image.new("L", (right - left, bottom - top), 0)
            ImageDraw.Draw(mask).polygon([(p[0] - left, p[1] - top) for p in tri], fill=255, outline=255)
            shard = image.crop((left, top, right, bottom))
            shard.putalpha(mask)
            pieces.append((shard, x + left, y + top, vx, vy, spin))
        app.withdraw()
        app.update()

        def begin():
            try:
                back = _grab()
                fx.show_overlay(back)

                def draw(t):
                    frame, s = back.copy(), t * duration
                    fade = 1 - ease((t - .55) / .45)
                    for shard, px, py, vx, vy, spin in pieces:
                        rot = shard.rotate(spin * s, expand=True) if s else shard
                        alpha = rot.getchannel("A").point(lambda a: int(a * fade))
                        cx = px + shard.width / 2 + vx * s
                        cy = py + shard.height / 2 + vy * s + 1100 * s * s
                        frame.paste(rot, (int(cx - rot.width / 2), int(cy - rot.height / 2)), alpha)
                    return frame
                fx.photo.paste(draw(0))
                fx.run(duration, draw)
            except Exception:                                # noqa: BLE001
                fx.finish()
        app.after(180, begin)
    except Exception:                                        # noqa: BLE001
        fx.finish()
