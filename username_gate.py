"""Username gate: the first thing a new player sees after the app opens.

A dark screen with moving "supersonic" speed lines, the title typed out letter by letter and a card that slides
up and asks for the player name ("Username..."). The name is checked while typing (3-16 letters, digits or _),
a wrong name shakes the card, a good one plays a short "Welcome" animation and the app appears.

The pure helpers (validate_username, needs_username, easing, colour blending) have no GUI and are unit tested;
UsernameGate is the Tk part and only needs the colours / font factory of the app.
"""
import math
import random
import re
import time
import tkinter as tk

import customtkinter as ctk

LEGACY_DEFAULT = "Raffiee_playssMC"          # the name that used to be built in: it has to be chosen on purpose now
NAME_RE = re.compile(r"[A-Za-z0-9_]{3,16}")
DEFAULT_COLORS = {"bg": "#050810", "card": "#0B1220", "card2": "#101A2E", "border": "#18253D", "blue": "#2563EB",
                  "blue_h": "#1D4ED8", "cyan": "#38BDF8", "green": "#22C55E", "red": "#EF4444", "muted": "#7B8BA8",
                  "text": "#E6EDF7"}


# ---------------------------------------------------------------------------------------------- pure helpers
def validate_username(name):
    """-> (ok, cleaned name, message). Minecraft names are 3-16 characters of letters, digits and underscore."""
    name = (name or "").strip()
    if not name:
        return False, name, "Type the name you want to play with"
    if len(name) < 3:
        return False, name, "At least 3 characters"
    if len(name) > 16:
        return False, name, "At most 16 characters"
    if not NAME_RE.fullmatch(name):
        return False, name, "Only letters, numbers and _ (no spaces)"
    return True, name, "Looks good"


def needs_username(cfg):
    """True when the player has not chosen a name yet: empty / invalid, or still the old built-in default."""
    name = str(cfg.get("username") or "").strip()
    if not validate_username(name)[0]:
        return True
    return name == LEGACY_DEFAULT and not cfg.get("username_confirmed")


def ease_out_cubic(t):
    t = min(1.0, max(0.0, t))
    return 1 - (1 - t) ** 3


def ease_in_cubic(t):
    t = min(1.0, max(0.0, t))
    return t ** 3


def _rgb(color):
    color = color.lstrip("#")
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))


def lerp_color(a, b, t):
    t = min(1.0, max(0.0, t))
    ca, cb = _rgb(a), _rgb(b)
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * t) for x, y in zip(ca, cb))


# ------------------------------------------------------------------------------------------------- the screen
class UsernameGate(tk.Canvas):
    TITLE = "SUPERSONIC CLIENT"
    TIMELINE = {"fade": 0.5, "title": (0.25, 1.15), "card": (0.55, 1.25), "ready": 1.25}
    OUTRO = {"card": 0.35, "welcome": 0.45, "hold": 0.55, "fade": 0.4}

    def __init__(self, app, on_submit, on_done, colors=None, font=None, priority_text=""):
        self.c = {**DEFAULT_COLORS, **(colors or {})}
        super().__init__(app, bg="#000000", highlightthickness=0, bd=0)
        self.app, self.on_submit, self.on_done = app, on_submit, on_done
        self.font = font or (lambda size=13, weight="normal": ctk.CTkFont(size=size, weight=weight))
        self.priority_text = priority_text
        self.t0 = time.monotonic()
        self.last = self.t0
        self.state = "intro"                      # intro -> ready -> outro
        self.out_t0 = 0.0
        self.shake_t0 = None
        self.name = ""
        self._closed = False
        self.place(x=0, y=0, relwidth=1, relheight=1)
        tk.Misc.lift(self)                       # Canvas.lift would raise canvas items, not the widget
        rnd = random.Random(7)
        self.streaks = [{"y": rnd.random(), "x": rnd.random(), "len": rnd.uniform(40, 220),
                         "speed": rnd.uniform(260, 1100), "bright": rnd.uniform(0.25, 1.0)} for _ in range(46)]
        self.streak_ids = [self.create_line(0, 0, 0, 0, width=1) for _ in self.streaks]
        self.title_id = self.create_text(0, 0, text="", fill=self.c["text"], font=self.font(34, "bold"))
        self.sub_id = self.create_text(0, 0, text="", fill=self.c["muted"], font=self.font(14))
        self.line_id = self.create_line(0, 0, 0, 0, width=3, fill=self.c["cyan"])
        self._build_card()
        self.after(16, self._tick)

    # -- widgets -----------------------------------------------------------------------------------
    def _build_card(self):
        c = self.c
        self.card = ctk.CTkFrame(self, width=430, height=262, corner_radius=22, fg_color=c["card"],
                                 bg_color=c["bg"], border_width=2, border_color=c["border"])
        self.card.pack_propagate(False)
        ctk.CTkLabel(self.card, text="Your player name", font=self.font(17, "bold"), text_color=c["text"]).pack(
            pady=(26, 2))
        ctk.CTkLabel(self.card, text="This is the name other players will see", font=self.font(12),
                     text_color=c["muted"]).pack()
        self.entry = ctk.CTkEntry(self.card, width=340,
                                  height=46, corner_radius=12, justify="center", font=self.font(16, "bold"),
                                  fg_color=c["card2"], border_color=c["border"], border_width=2,
                                  text_color=c["text"])
        self.entry.pack(pady=(16, 4))
        # own placeholder: CTk hides its placeholder as soon as the entry has focus, and we focus it for the player
        self.ph = ctk.CTkLabel(self.card, text="", font=self.font(16, "bold"), text_color=c["muted"],
                               fg_color=c["card2"], bg_color=c["card2"], corner_radius=8, width=150, height=26)
        self.ph.place(in_=self.entry, relx=0.5, rely=0.5, anchor="center")
        self.ph.bind("<Button-1>", lambda e: self.entry.focus_set())
        self.hint = ctk.CTkLabel(self.card, text=" ", font=self.font(12), text_color=c["muted"])
        self.hint.pack()
        self.button = ctk.CTkButton(self.card, text="Continue  →", width=340, height=44, corner_radius=12,
                                    font=self.font(14, "bold"), fg_color=c["card2"], hover_color=c["blue_h"],
                                    text_color=c["muted"], state="disabled", command=self.submit)
        self.button.pack(pady=(10, 0))
        for ev in ("<KeyRelease>", "<<Paste>>", "<<Cut>>"):
            self.entry.bind(ev, lambda e: self.after(10, self._on_typing), add="+")
        self.entry.bind("<Return>", lambda e: self.submit())

    def _on_typing(self):
        text = self.entry.get()
        ok, _, msg = validate_username(text)
        c = self.c
        if text:
            self.ph.place_forget()                          # the player is typing: the placeholder steps aside
        else:
            self.ph.place(in_=self.entry, relx=0.5, rely=0.5, anchor="center")
        if not text.strip():
            self.entry.configure(border_color=c["border"])
            self.hint.configure(text=" ", text_color=c["muted"])
        elif ok:
            self.entry.configure(border_color=c["green"])
            self.hint.configure(text="✓ " + msg, text_color=c["green"])
        else:
            self.entry.configure(border_color=c["red"])
            self.hint.configure(text=msg, text_color=c["red"])
        self.button.configure(state="normal" if ok else "disabled",
                              fg_color=c["blue"] if ok else c["card2"],
                              text_color="white" if ok else c["muted"])

    # -- actions -----------------------------------------------------------------------------------
    def submit(self):
        if self.state != "ready":
            return
        ok, name, _ = validate_username(self.entry.get())
        if not ok:
            self.shake_t0 = time.monotonic()               # wrong name: the card shakes
            return
        self.name = name
        self.on_submit(name)
        self.state = "outro"
        self.out_t0 = time.monotonic()
        self.entry.configure(state="disabled")
        self.button.configure(text="✓", state="disabled", fg_color=self.c["green"], text_color="white")

    def close(self):
        if self._closed:
            return
        self._closed = True
        try:
            self.destroy()
        finally:
            self.on_done()

    # -- animation ---------------------------------------------------------------------------------
    def _tick(self):
        if self._closed or not self.winfo_exists():
            return
        now = time.monotonic()
        dt, self.last = min(0.1, now - self.last), now
        t = now - self.t0
        w, h = max(1, self.winfo_width()), max(1, self.winfo_height())
        c = self.c

        fade_in = ease_out_cubic(t / self.TIMELINE["fade"])
        bg = lerp_color("#000000", c["bg"], fade_in)
        out = self._outro(now)
        if out["fade"] > 0:                                # last step: everything melts into the app background
            bg = c["bg"]
        self.configure(bg=bg)
        self._streaks(w, h, dt, bg, fade_in * (1 - out["fade"]))
        self._title(w, h, t, bg, out)
        self._card(w, h, t, now, out)

        if self.state == "intro" and t >= self.TIMELINE["ready"]:
            self.state = "ready"
            try:
                self.entry.focus_set()
            except tk.TclError:
                pass
        if out["done"]:
            self.close()
            return
        self.after(16, self._tick)

    def _streaks(self, w, h, dt, bg, strength):
        for s, item in zip(self.streaks, self.streak_ids):
            s["x"] += s["speed"] * dt / w
            if s["x"] * w - s["len"] > w:
                s["x"] = -s["len"] / w
            x, y = s["x"] * w, s["y"] * h
            col = lerp_color(bg, self.c["cyan"] if s["bright"] > 0.7 else self.c["blue"], 0.55 * s["bright"] * strength)
            self.coords(item, x - s["len"], y, x, y)
            self.itemconfigure(item, fill=col)

    def _title(self, w, h, t, bg, out):
        a, b = self.TIMELINE["title"]
        shown = int(len(self.TITLE) * min(1.0, max(0.0, (t - a) / (b - a))))
        text = self.TITLE[:shown]
        if out["welcome"] > 0:
            text = f"Welcome, {self.name}"
            text = text[:max(1, int(len(text) * out["welcome"]))]
        elif shown < len(self.TITLE) and int(t * 6) % 2 == 0:
            text += "▌"
        cy = h * 0.2 if out["welcome"] == 0 else h * (0.2 + 0.3 * ease_out_cubic(out["welcome"]))
        fade = 1 - out["fade"]
        self.coords(self.title_id, w / 2, cy)
        self.itemconfigure(self.title_id, text=text, fill=lerp_color(bg, self.c["text"], fade))
        sub = "Choose your player name" if out["welcome"] == 0 else self.priority_text
        sub_t = ease_out_cubic((t - b) / 0.5) if out["welcome"] == 0 else out["welcome"]
        self.coords(self.sub_id, w / 2, cy + 46)
        self.itemconfigure(self.sub_id, text=sub, fill=lerp_color(bg, self.c["muted"], sub_t * fade))
        line = ease_out_cubic((t - a) / 0.9) * (1 - ease_in_cubic(out["welcome"]))
        half = 120 * line
        self.coords(self.line_id, w / 2 - half, cy + 26, w / 2 + half, cy + 26)
        self.itemconfigure(self.line_id, fill=lerp_color(bg, self.c["cyan"], fade))

    def _card(self, w, h, t, now, out):
        a, b = self.TIMELINE["card"]
        slide = ease_out_cubic((t - a) / (b - a))
        if t < a:
            self.card.place_forget()
            return
        rely = 0.62 - 0.12 * slide                          # slides up into the middle
        relx = 0.5
        if self.shake_t0 is not None:                       # wrong name: short damped shake
            k = now - self.shake_t0
            if k > 0.45:
                self.shake_t0 = None
            else:
                relx += 0.012 * math.sin(k * 38) * (1 - k / 0.45)
        if out["card"] > 0:                                 # after OK the card flies up and away
            rely -= 0.6 * ease_in_cubic(out["card"])
        pulse = (math.sin(t * 2.4) + 1) / 2                 # the border breathes between two blues
        if self.state == "ready" and not self.entry.get().strip():
            self.card.configure(border_color=lerp_color(self.c["border"], self.c["cyan"], 0.15 + 0.6 * pulse))
        elif self.state == "outro":
            self.card.configure(border_color=self.c["green"])
        self.card.place(relx=relx, rely=rely, anchor="center")
        if not self.entry.get() and self.state != "outro":   # "Username..." typed letter by letter
            word = "Username..."
            self.ph.configure(text=word[:int(max(0.0, t - b) / 0.07) + 0])
            self.ph.lift()

    def _outro(self, now):
        o = {"card": 0.0, "welcome": 0.0, "fade": 0.0, "done": False}
        if self.state != "outro":
            return o
        k = now - self.out_t0
        d = self.OUTRO
        o["card"] = min(1.0, k / d["card"])
        k2 = k - d["card"]
        if k2 > 0:
            o["welcome"] = min(1.0, k2 / d["welcome"])
        k3 = k2 - d["welcome"] - d["hold"]
        if k3 > 0:
            o["fade"] = min(1.0, k3 / d["fade"])
        o["done"] = k3 >= d["fade"]
        return o
