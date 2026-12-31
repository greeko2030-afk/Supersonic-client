"""Small UI animations: colour shimmer on text, a floating widget, and a readable cursive font."""
import math
import tkinter.font as tkfont

SCRIPTS = ("Segoe Script", "Gabriola", "Z003", "URW Chancery L", "Dancing Script")


def script_family(widget):
    have = set(tkfont.families(widget))
    return next((f for f in SCRIPTS if f in have), "Segoe Script")


def mix(a, b, t):
    pairs = zip((int(a[i:i + 2], 16) for i in (1, 3, 5)), (int(b[i:i + 2], 16) for i in (1, 3, 5)))
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in pairs)


def shimmer(label, colors=("#38BDF8", "#FFFFFF", "#A78BFA"), period=3.6):
    """The text colour flows through `colors`; stops by itself when the label is destroyed."""
    def step(k=0.0):
        if not label.winfo_exists():
            return
        pos = (k / period) % 1.0 * len(colors)
        i = int(pos)
        label.configure(text_color=mix(colors[i], colors[(i + 1) % len(colors)], pos - i))
        label.after(60, step, k + 0.06)
    step()


def floating(widget, relx, rely, amp=7, period=3.0):
    def step(k=0.0):
        if not widget.winfo_exists():
            return
        widget.place(relx=relx, rely=rely, y=amp * math.sin(2 * math.pi * k / period), anchor="center")
        widget.after(33, step, k + 0.033)
    step()
