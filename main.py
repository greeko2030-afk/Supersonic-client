"""Supersonic Client - UI (CustomTkinter). Run: python main.py"""
import base64
import hashlib
import io
import json
import re
import shutil
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk
from PIL import Image, ImageDraw

import ai_agent as AI
import backend as B
import content as C
import installed as I
import hydrogen as H
import ui_anim as UA
import sys
import intro
import library as L
import updater as U
import username_gate as G
import window_fx as FX

try:
    import logo_data                         # embedded Supersonic logo + icon (works inside the .exe too)
except ImportError:                          # pragma: no cover - falls back to a drawn logo
    logo_data = None

VERSION = "2.7.0"
ctk.set_appearance_mode("Dark")
ASSETS = Path(__file__).parent / "assets"   # optional overrides: logo.png, icon.png, agent.png

BG, PANEL, CARD, CARD2, BORDER = "#050810", "#080D18", "#0B1220", "#101A2E", "#18253D"
BLUE, BLUE_H, CYAN, GREEN, PURPLE, AMBER, RED = "#2563EB", "#1D4ED8", "#38BDF8", "#22C55E", "#7C3AED", "#F59E0B", "#EF4444"
TXT, MUTED = "#F3F6FB", "#8B97AD"

# (name, modrinth slug, category, description)
ADDONS = [
    ("Sodium", "sodium", "Performance", "Boosts FPS and reduces lag."),
    ("Iris Shaders", "iris", "Visuals", "Shaders mod for stunning visuals."),
    ("Lithium", "lithium", "Performance", "Improves game performance."),
    ("Indium", "indium", "Visuals", "Better Mod Compatibility."),
    ("Phosphor", "phosphor", "Performance", "Lighting engine improvements."),
    ("FerriteCore", "ferrite-core", "Performance", "Reduces memory usage."),
    ("Starlight", "starlight", "Performance", "Lighting engine optimizer."),
    ("Entity Culling", "entityculling", "Performance", "Optimizes entity rendering."),
    ("ImmediatelyFast", "immediatelyfast", "Performance", "Reduces CPU overhead."),
    ("More Culling", "moreculling", "Performance", "Culls more, gets more FPS."),
    ("Cloth Config API", "cloth-config", "Libraries", "Config library for many mods."),
    ("Mod Menu", "modmenu", "Utility", "Add a mod menu to the game."),
    ("JEI (Just Enough Items)", "jei", "Gameplay", "View items and recipes easily."),
    ("JourneyMap", "journeymap", "Gameplay", "Real-time mapping in your world."),
    ("AppleSkin", "appleskin", "Utility", "Food stats HUD improvements."),
    ("Mouse Tweaks", "mouse-tweaks", "Utility", "Inventory management."),
    ("Krypton", "krypton", "Performance", "Optimizes the network stack."),
    ("C2ME", "c2me-fabric", "Performance", "Faster chunk loading."),
    ("ModernFix", "modernfix", "Performance", "Fixes lag, memory use and load time."),
    ("Continuity", "continuity", "Visuals", "Connected textures support."),
    ("LambDynamicLights", "lambdynamiclights", "Visuals", "Dynamic lighting from items."),
    ("Reese's Sodium Options", "reeses-sodium-options", "Visuals", "Better video settings screen."),
    ("Sodium Extra", "sodium-extra", "Visuals", "Extra video options for Sodium."),
    ("Xaero's Minimap", "xaeros-minimap", "Gameplay", "Minimap with waypoints."),
    ("Xaero's World Map", "xaeros-world-map", "Gameplay", "Full world map screen."),
    ("Jade", "jade", "Gameplay", "Shows info about what you look at."),
    ("Zoomify", "zoomify", "Gameplay", "Configurable zoom key."),
    ("Inventory Profiles Next", "inventory-profiles-next", "Utility", "Sort and organize inventory."),
    ("No Chat Reports", "no-chat-reports", "Utility", "Disables chat reporting."),
    ("Fabric API", "fabric-api", "Libraries", "Core Fabric modding library."),
    ("Architectury API", "architectury-api", "Libraries", "Cross-loader mod library."),
    ("Fabric Language Kotlin", "fabric-language-kotlin", "Libraries", "Kotlin support for Fabric mods."),
]
ADDON_MAP = {a[0]: a for a in ADDONS}
# short captions used on the Dashboard tiles
SHORT_DESC = {"Sodium": "Boosts FPS", "Iris Shaders": "Shaders Mod", "Lithium": "Performance", "Indium": "Better Mod Compat",
              "Phosphor": "Lighting Engine", "FerriteCore": "Memory Usage", "Starlight": "Lighting Optimizer",
              "Entity Culling": "Optimized Entities", "ImmediatelyFast": "Performance Boost", "More Culling": "Extra Culling"}
ESSENTIALS = [a[0] for a in ADDONS[:10]]
CARD_H = 140                 # addon card height (toggle switch + button fit under the description)
ADDON_TABS = ["All Addons", "Performance", "Visuals", "Gameplay", "Utility", "World Gen", "Libraries"]
MC_VERSIONS = ["26.3", "26.2", "26.1.2", "26.1.1", "26.1", "1.21.11", "1.21.10", "1.21.9", "1.21.8", "1.21.7",
               "1.21.6", "1.21.5", "1.21.4", "1.21.3", "1.21.2", "1.21.1", "1.21", "1.20.6", "1.20.4", "1.20.1",
               "1.19.4", "1.18.2", "1.16.5"]
MC_DEFAULT = "1.21.4"                    # preselected when a new instance is created


# ----------------------------------------------------------------------------
# Small UI helpers
# ----------------------------------------------------------------------------
def F(size=13, weight="normal", italic=False):
    return ctk.CTkFont(family="Segoe UI", size=size, weight=weight, slant="italic" if italic else "roman")


def card(parent, **kw):
    kw.setdefault("fg_color", CARD)
    kw.setdefault("corner_radius", 12)
    kw.setdefault("border_width", 1)
    kw.setdefault("border_color", BORDER)
    return ctk.CTkFrame(parent, **kw)


def label(parent, text="", size=13, weight="normal", color=TXT, **kw):
    justify = kw.pop("justify", None)
    kw.pop("padx", None)
    kw.pop("pady", None)
    lbl = ctk.CTkLabel(parent, text=text, font=F(size, weight), text_color=color, **kw)
    if justify:
        try:
            lbl._label.configure(justify=justify)
        except Exception:
            pass
    return lbl


def button(parent, text, command=None, primary=True, **kw):
    kw.setdefault("height", 34)
    kw.setdefault("corner_radius", 8)
    kw.setdefault("font", F(13, "bold"))
    if primary:
        kw.setdefault("fg_color", BLUE)
        kw.setdefault("hover_color", BLUE_H)
    else:
        kw.setdefault("fg_color", CARD2)
        kw.setdefault("hover_color", BORDER)
        kw.setdefault("border_width", 1)
        kw.setdefault("border_color", BORDER)
    return ctk.CTkButton(parent, text=text, command=command, **kw)


def menu(parent, values, variable=None, command=None, width=150):
    return ctk.CTkOptionMenu(parent, values=values, variable=variable, command=command, width=width, height=28,
                             fg_color=CARD2, button_color=CARD2, button_hover_color=BORDER,
                             dropdown_fg_color=CARD2, font=F(12))


_LOGO_CACHE = {}


def _embedded(name):
    data = getattr(logo_data, name, None) if logo_data else None
    return Image.open(io.BytesIO(base64.b64decode(data))).convert("RGBA") if data else None


def make_logo(px):
    """The Supersonic logo as a PIL image: assets/logo.png if present, else the embedded one, else a drawn bolt."""
    if px not in _LOGO_CACHE:
        path = ASSETS / "logo.png"
        base = Image.open(path).convert("RGBA") if path.exists() else _embedded("LOGO_PNG")
        if base is not None:
            _LOGO_CACHE[px] = base.resize((px, px), Image.LANCZOS)
        else:
            s = px * 4
            im = Image.new("RGBA", (s, s), (0, 0, 0, 0))
            d = ImageDraw.Draw(im)
            d.ellipse((s * .04, s * .04, s * .96, s * .96), outline=(56, 189, 248, 255), width=max(2, s // 28))
            bolt = [(.56, .10), (.24, .55), (.46, .55), (.38, .90), (.76, .42), (.52, .42)]
            d.polygon([(x * s, y * s) for x, y in bolt], fill=(37, 99, 235, 255), outline=(125, 211, 252, 255))
            _LOGO_CACHE[px] = im.resize((px, px), Image.LANCZOS)
    return _LOGO_CACHE[px]


def set_window_icon(win):
    """Taskbar / title-bar icon. CustomTkinter resets the icon shortly after start-up on Windows, so set it late."""
    try:
        icon = ASSETS / "icon.png"
        img = Image.open(icon).convert("RGBA") if icon.exists() else _embedded("ICON_PNG")
        if img is None:
            return
        ico = B.APP_DIR / "icon.ico"
        B.APP_DIR.mkdir(parents=True, exist_ok=True)
        img.save(ico, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])

        def apply():
            try:
                if B.platform.system() == "Windows":
                    win.iconbitmap(str(ico))
                else:
                    import tkinter
                    win._icon_ref = tkinter.PhotoImage(data=base64.b64encode(_png_bytes(img.resize((128, 128)))))
                    win.iconphoto(True, win._icon_ref)
            except Exception:
                pass
        win.after(250, apply)
        win.after(900, apply)
    except Exception:
        pass


def _png_bytes(im):
    buf = io.BytesIO()
    im.save(buf, "PNG")
    return buf.getvalue()


def cover(im, size, radius=10, scale=2):
    w, h = size[0] * scale, size[1] * scale
    r = max(w / im.width, h / im.height)
    im = im.resize((int(im.width * r) + 1, int(im.height * r) + 1), Image.LANCZOS)
    left, top = (im.width - w) // 2, (im.height - h) // 2
    im = im.crop((left, top, left + w, top + h))
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w - 1, h - 1), radius * scale, fill=255)
    im.putalpha(mask)
    return im


def sparkline(parent, color, rising=True, w=90, h=28):
    cv = ctk.CTkCanvas(parent, width=w, height=h, bg=CARD2, highlightthickness=0)
    ys = [h - 4, h * .62, h * .7, h * .32, 4]
    pts = []
    for i, y in enumerate(ys):
        pts += [w * i / 4, y if rising else h - y]
    cv.create_line(*pts, fill=color, width=2, smooth=True)
    return cv


# ----------------------------------------------------------------------------
# Drawn artwork (PIL): line icons, header banner, agent robot - crisp at any size, no extra files
# ----------------------------------------------------------------------------
def _hex(color):
    color = color.lstrip("#")
    return tuple(int(color[i:i + 2], 16) for i in (0, 2, 4))


def line_icon(name, px=22, color=MUTED, stroke=2.0):
    """Outline icon drawn on a 24x24 grid, 4x supersampled. Returns a PIL RGBA image of px x px."""
    k = 4 * 4
    im = Image.new("RGBA", (24 * k, 24 * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    col, w = _hex(color) + (255,), int((1.6 if name == "servers" else stroke) * k)

    def P(*pts):
        return [(x * k, y * k) for x, y in pts]

    def line(*pts):
        d.line(P(*pts), fill=col, width=w, joint="curve")
        for x, y in P(pts[0], pts[-1]):
            d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=col)

    def poly(*pts):
        line(*pts, pts[0])

    def circle(cx, cy, r, fill=False):
        box = ((cx - r) * k, (cy - r) * k, (cx + r) * k, (cy + r) * k)
        d.ellipse(box, outline=None if fill else col, fill=col if fill else None, width=w)

    def rrect(x0, y0, x1, y1, r, clear=False):
        d.rounded_rectangle((x0 * k, y0 * k, x1 * k, y1 * k), r * k, outline=col, width=w,
                            fill=(0, 0, 0, 0) if clear else None)

    if name == "home":
        line((3, 11.5), (12, 3.5), (21, 11.5))
        line((5.5, 10), (5.5, 20.5), (18.5, 20.5), (18.5, 10))
        line((10, 20.5), (10, 14), (14, 14), (14, 20.5))
    elif name == "cube":
        poly((12, 2.5), (20, 7), (20, 17), (12, 21.5), (4, 17), (4, 7))
        line((4, 7), (12, 11.8), (20, 7))
        line((12, 11.8), (12, 21.5))
    elif name == "puzzle":
        circle(10.5, 5.2, 2.6)
        circle(19.8, 14, 2.6)
        rrect(3.5, 7, 18, 21, 2.2, clear=True)
    elif name == "servers":
        for y in (3.5, 9.5, 15.5):
            rrect(3.5, y, 20.5, y + 5, 1.6)
            circle(7, y + 2.5, 0.9, fill=True)
    elif name == "image":
        rrect(3, 4, 21, 20, 2.2)
        line((3.5, 17), (9, 11.5), (13.5, 16), (16.5, 13), (20.5, 17))
        circle(16.5, 8.5, 1.5)
    elif name in ("worlds", "globe"):
        circle(12, 12, 9)
        d.ellipse((7.6 * k, 3 * k, 16.4 * k, 21 * k), outline=col, width=w)
        line((3, 12), (21, 12))
        line((4.4, 7.5), (19.6, 7.5))
        line((4.4, 16.5), (19.6, 16.5))
    elif name == "os":
        for x0, y0 in ((3, 3), (12.6, 3), (3, 12.6), (12.6, 12.6)):
            d.rectangle((x0 * k, y0 * k, (x0 + 8.4) * k, (y0 + 8.4) * k), fill=col)
    elif name == "cpu":
        rrect(6, 6, 18, 18, 1.8)
        rrect(9.6, 9.6, 14.4, 14.4, 0.8)
        for t in (9.5, 12, 14.5):
            line((t, 3), (t, 6))
            line((t, 18), (t, 21))
            line((3, t), (6, t))
            line((18, t), (21, t))
    elif name == "ram":
        rrect(3, 6.5, 21, 16, 1.6)
        for x in (6.5, 10, 13.5, 17):
            d.rectangle(((x - .7) * k, 9.2 * k, (x + .7) * k, 13 * k), fill=col)
            line((x, 16), (x, 19.5))
    elif name == "gpu":
        rrect(2.5, 5.5, 21.5, 17, 1.8)
        circle(12, 11.2, 3.3)
        circle(12, 11.2, 0.8, fill=True)
        line((6, 17), (6, 20))
        line((18, 17), (18, 20))
    elif name == "disk":
        rrect(3.5, 3.5, 20.5, 20.5, 2.4)
        line((3.5, 14), (20.5, 14))
        circle(16.5, 17.2, 0.9, fill=True)
    elif name == "bolt":
        poly((13.5, 2.5), (5, 13.5), (11, 13.5), (10, 21.5), (19, 10), (13, 10))
    elif name == "trash":
        line((4, 6.5), (20, 6.5))
        line((9, 6.5), (9, 3.8), (15, 3.8), (15, 6.5))
        line((6, 6.5), (7, 20.5), (17, 20.5), (18, 6.5))
        line((10.5, 10.5), (10.5, 17))
        line((13.5, 10.5), (13.5, 17))
    elif name == "refresh":
        d.arc((4 * k, 4 * k, 20 * k, 20 * k), 40, 320, fill=col, width=w)
        d.polygon(P((19.6, 3.2), (20.4, 9.6), (14, 8.6)), fill=col)
    elif name == "chevron":
        line((9, 5), (16, 12), (9, 19))
    elif name == "search":
        circle(10.5, 10.5, 6.5)
        line((15.4, 15.4), (20.5, 20.5))
    elif name == "download":
        line((12, 3.5), (12, 14.5))
        line((7, 10), (12, 15), (17, 10))
        line((4, 17.5), (4, 20.5), (20, 20.5), (20, 17.5))
    elif name == "gear":
        import math
        pts = []
        for i in range(16):
            a0 = math.pi * 2 * i / 16 - math.pi / 16
            r = 9.4 if i % 2 == 0 else 7.2
            pts.append((12 + r * math.cos(a0), 12 + r * math.sin(a0)))
        poly(*pts)
        circle(12, 12, 3.2)
    elif name == "robot":
        rrect(5, 8, 19, 20, 3.5)
        line((12, 8), (12, 4.5))
        circle(12, 3.6, 1.1, fill=True)
        circle(9, 13.5, 1.4, fill=True)
        circle(15, 13.5, 1.4, fill=True)
        line((3, 12), (3, 16))
        line((21, 12), (21, 16))
        line((10, 17), (14, 17))
    elif name == "discord":
        rrect(3, 6, 21, 18, 5.5)
        circle(9, 12, 1.3, fill=True)
        circle(15, 12, 1.3, fill=True)
    elif name == "github":
        circle(12, 13, 8)
        poly((5.2, 9), (5, 3.8), (9.4, 6.4))
        poly((18.8, 9), (19, 3.8), (14.6, 6.4))
        line((9, 21), (9, 18))
        line((15, 21), (15, 18))
    return im.resize((px * 2, px * 2), Image.LANCZOS)


def chip_icon(name, px=18):
    """Small coloured icons for the dashboard chips (Minecraft block, rocket, calendar)."""
    k = 16
    im = Image.new("RGBA", (24 * k, 24 * k), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)

    def P(*pts):
        return [(x * k, y * k) for x, y in pts]
    if name == "block":
        d.polygon(P((12, 3), (21, 7.5), (12, 12), (3, 7.5)), fill=(106, 190, 48, 255))
        d.polygon(P((3, 7.5), (12, 12), (12, 21.5), (3, 17)), fill=(134, 96, 67, 255))
        d.polygon(P((21, 7.5), (12, 12), (12, 21.5), (21, 17)), fill=(96, 68, 48, 255))
        d.polygon(P((3, 7.5), (12, 12), (12, 14), (3, 9.6)), fill=(78, 150, 36, 255))
    elif name == "rocket":
        d.polygon(P((12, 2), (16.5, 8), (15.5, 17), (8.5, 17), (7.5, 8)), fill=(226, 232, 244, 255))
        d.polygon(P((7.5, 11), (4, 17), (8.5, 15.5)), fill=(99, 102, 241, 255))
        d.polygon(P((16.5, 11), (20, 17), (15.5, 15.5)), fill=(99, 102, 241, 255))
        d.ellipse((10 * k, 7.5 * k, 14 * k, 11.5 * k), fill=(56, 189, 248, 255))
        d.polygon(P((9.5, 17), (14.5, 17), (12, 22.5)), fill=(249, 115, 22, 255))
    elif name == "calendar":
        col = (186, 196, 214, 255)
        d.rounded_rectangle((3.5 * k, 5 * k, 20.5 * k, 20.5 * k), 2.5 * k, outline=col, width=int(1.8 * k))
        d.line(P((3.5, 10), (20.5, 10)), fill=col, width=int(1.8 * k))
        d.line(P((8, 3), (8, 7)), fill=col, width=int(1.8 * k))
        d.line(P((16, 3), (16, 7)), fill=col, width=int(1.8 * k))
        d.ellipse((11 * k, 13 * k, 14.4 * k, 16.4 * k), fill=(56, 189, 248, 255))
    return im.resize((px * 2, px * 2), Image.LANCZOS)


def header_banner(w=620, h=44):
    """Glowing slanted banner behind the header tagline."""
    from PIL import ImageFilter
    s = 2
    W, H, sl = w * s, h * s, 26 * s
    pts = [(sl, 6 * s), (W - sl, 6 * s), (W - 4 * s, H - 8 * s), (4 * s, H - 8 * s)]
    glow = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.line(pts + [pts[0]], fill=(56, 189, 248, 255), width=5 * s)
    glow = glow.filter(ImageFilter.GaussianBlur(5 * s))
    im = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(im).polygon(pts, fill=(8, 22, 48, 235))
    im.alpha_composite(glow)
    d = ImageDraw.Draw(im)
    d.line([pts[3], pts[2]], fill=(56, 189, 248, 255), width=2 * s)                # bright bottom edge
    d.line([pts[0], pts[3]], fill=(30, 110, 190, 255), width=2 * s)
    d.line([pts[1], pts[2]], fill=(30, 110, 190, 255), width=2 * s)
    d.line([pts[0], pts[1]], fill=(20, 60, 110, 255), width=1 * s)
    return im.resize((w, h), Image.LANCZOS)


def robot_image(px=200):
    """The friendly Agent (AI) robot mascot."""
    from PIL import ImageFilter
    s, W = 3, px * 3
    im = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    u = W / 300.0

    def R(x0, y0, x1, y1):
        return (x0 * u, y0 * u, x1 * u, y1 * u)
    glow = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse(R(40, 215, 260, 295), fill=(56, 189, 248, 90))
    im.alpha_composite(glow.filter(ImageFilter.GaussianBlur(14 * u)))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle(R(95, 205, 205, 285), 38 * u, fill=(226, 232, 244, 255))                  # body
    d.rounded_rectangle(R(130, 222, 170, 250), 10 * u, fill=(18, 30, 58, 255))
    d.ellipse(R(144, 230, 156, 242), fill=(56, 189, 248, 255))
    d.ellipse(R(62, 214, 106, 262), fill=(214, 222, 238, 255))                                     # arms
    d.ellipse(R(194, 214, 238, 262), fill=(214, 222, 238, 255))
    for x0 in (30, 252):                                                                          # headphones
        d.rounded_rectangle(R(x0, 95, x0 + 24, 160), 11 * u, fill=(37, 99, 235, 255))
    d.rounded_rectangle(R(52, 38, 248, 205), 62 * u, fill=(236, 241, 250, 255))                    # head
    d.rounded_rectangle(R(52, 150, 248, 205), 62 * u, fill=(208, 217, 234, 255))
    d.rounded_rectangle(R(52, 38, 248, 190), 62 * u, fill=(238, 243, 252, 255))
    d.rounded_rectangle(R(76, 70, 224, 165), 44 * u, fill=(8, 14, 34, 255))                        # visor
    eyes = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ed = ImageDraw.Draw(eyes)
    for cx in (121, 179):
        ed.rounded_rectangle(R(cx - 13, 95, cx + 13, 135), 13 * u, fill=(34, 211, 238, 255))
    ed.arc(R(133, 118, 167, 150), 20, 160, fill=(34, 211, 238, 255), width=int(5 * u))
    im.alpha_composite(eyes.filter(ImageFilter.GaussianBlur(5 * u)))
    im.alpha_composite(eyes)
    return im.resize((px, px), Image.LANCZOS)


def shield_image(px=54):
    """Green check-shield shown on the Addons page when everything is up to date."""
    s = 4
    W = px * s
    im = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    pts = [(.5, .04), (.9, .18), (.9, .52), (.5, .96), (.1, .52), (.1, .18)]
    d.polygon([(x * W, y * W) for x, y in pts], fill=(21, 128, 61, 255))
    inner = [(.5, .12), (.82, .23), (.82, .5), (.5, .86), (.18, .5), (.18, .23)]
    d.polygon([(x * W, y * W) for x, y in inner], fill=(34, 197, 94, 255))
    d.line([(.32 * W, .48 * W), (.46 * W, .62 * W), (.70 * W, .34 * W)], fill=(6, 40, 20, 255), width=int(.09 * W), joint="curve")
    return im.resize((px, px), Image.LANCZOS)


def shield_img(px=54):
    return _cached(("shield", px), lambda: shield_image(px), (px, px))


def badge_img(name, fg, bg, px=38):
    """Rounded colour tile with a line icon on it (Quick Actions)."""
    s = 4
    W = px * s
    tile = Image.new("RGBA", (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(tile).rounded_rectangle((0, 0, W - 1, W - 1), 9 * s, fill=_hex(bg) + (255,))
    ic = line_icon(name, int(px * .56), fg).resize((int(px * .56) * s, int(px * .56) * s), Image.LANCZOS)
    tile.alpha_composite(ic, ((W - ic.width) // 2, (W - ic.height) // 2))
    return tile.resize((px, px), Image.LANCZOS)


def badge_icon(name, fg, bg, px=38):
    return _cached(("badge", name, fg, bg, px), lambda: badge_img(name, fg, bg, px), (px, px))


_ART = {}


def _cached(key, make, size):
    if key not in _ART:
        im = make()
        _ART[key] = ctk.CTkImage(light_image=im, dark_image=im, size=size)
    return _ART[key]


def icon_img(name, px=22, color=MUTED):
    return _cached(("icon", name, px, color), lambda: line_icon(name, px, color), (px, px))


def chip_img(name, px=18):
    return _cached(("chip", name, px), lambda: chip_icon(name, px), (px, px))


def banner_img(w=620, h=44):
    return _cached(("banner", w, h), lambda: header_banner(w, h), (w, h))


def robot_img(px=120):
    return _cached(("robot", px), lambda: robot_image(px * 2), (px, px))


class ImageStore:
    """Downloads, caches (disk + memory) and rounds images; sets them on a label when ready."""

    def __init__(self, app):
        self.app, self.mem = app, {}
        self.pool = ThreadPoolExecutor(6)

    def load(self, url, size, widget, radius=10):
        if not url:
            return
        key = (url, tuple(size), radius)
        if key in self.mem:
            return self._set(widget, self.mem[key])
        self.pool.submit(self._work, key, widget)

    def _work(self, key, widget):
        url, size, radius = key
        path = B.CACHE_DIR / "img" / (hashlib.sha1(url.encode()).hexdigest() + ".bin")
        try:
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(B.http_get(url).content)
            im = cover(Image.open(path).convert("RGBA"), size, radius)
            ci = ctk.CTkImage(light_image=im, dark_image=im, size=size)
        except Exception:
            path.unlink(missing_ok=True)
            return
        self.mem[key] = ci
        self.app.ui(self._set, widget, ci)

    @staticmethod
    def _set(widget, ci):
        try:
            widget.configure(image=ci, text="")
        except Exception:
            pass    # widget was destroyed meanwhile


class TabBar(ctk.CTkFrame):
    def __init__(self, parent, labels, command):
        super().__init__(parent, fg_color="transparent")
        self.command, self.items = command, {}
        for text in labels:
            box = ctk.CTkFrame(self, fg_color="transparent")
            box.pack(side="left", padx=(0, 6))
            btn = ctk.CTkButton(box, text=text, width=len(text) * 8 + 24, height=30, fg_color="transparent",
                                hover=False, font=F(13), command=lambda t=text: self.select(t))
            btn.pack()
            line = ctk.CTkFrame(box, height=2, fg_color="transparent")
            line.pack(fill="x", padx=8)
            self.items[text] = (btn, line)
        self.select(labels[0], fire=False)

    def select(self, text, fire=True):
        for key, (btn, line) in self.items.items():
            on = key == text
            btn.configure(text_color=CYAN if on else MUTED)
            line.configure(fg_color=CYAN if on else "transparent")
        if fire:
            self.command(text)


class FormDialog(ctk.CTkToplevel):
    """fields: (key, label, 'entry', default?) or (key, label, 'menu', [values])"""

    def __init__(self, app, title, fields, on_submit, submit_text="Save"):
        super().__init__(app)
        self.title(title)
        self.configure(fg_color=PANEL)
        self.geometry(f"380x{130 + len(fields) * 74}")
        self.transient(app)
        self.after(120, self.grab_set)
        self.vars, self.on_submit = {}, on_submit
        for key, text, kind, *rest in fields:
            label(self, text, 12, color=MUTED).pack(anchor="w", padx=20, pady=(14, 2))
            if kind == "menu":
                var = ctk.StringVar(value=rest[0][0])
                menu(self, rest[0], var, width=340).pack(fill="x", padx=20)
            else:
                var = ctk.StringVar(value=rest[0] if rest else "")
                ctk.CTkEntry(self, textvariable=var, height=34).pack(fill="x", padx=20)
            self.vars[key] = var
        button(self, submit_text, self._ok).pack(fill="x", padx=20, pady=20)

    def _ok(self):
        data = {k: v.get().strip() for k, v in self.vars.items()}
        self.destroy()
        self.on_submit(data)


class Page(ctk.CTkFrame):
    def __init__(self, parent, app):
        super().__init__(parent, fg_color="transparent")
        self.app = app

    def on_show(self):
        pass

    def refresh_addons(self):
        pass

    def refresh_instances(self):
        pass


def make_pack_card(parent, app, pack, full=True, badge=None):
    """Modpack card used by Dashboard (compact) and Modpacks page (full)."""
    c = card(parent, corner_radius=10)
    tw, th = (215, 118) if full else (118, 66)
    thumb = label(c, "📦", 26, width=tw, height=th, fg_color=CARD2, corner_radius=10)
    thumb.pack(padx=8, pady=8)
    app.images.load(pack["thumb"], (tw, th), thumb)
    if badge:
        label(c, f" {badge} ", 9, "bold", "white", fg_color=BLUE, corner_radius=5).place(x=16, y=16)
    label(c, pack["title"], 14 if full else 11, "bold", anchor="w", wraplength=tw).pack(anchor="w", padx=10)
    sub = f"{pack['mc']}  •  by {pack['author']}" if full else pack["mc"]
    label(c, sub, 11 if full else 10, color=MUTED, anchor="w").pack(anchor="w", padx=10)
    if full:
        tags = ctk.CTkFrame(c, fg_color="transparent")
        tags.pack(anchor="w", padx=10, pady=6)
        for t in pack["tags"]:
            label(tags, f" {t} ", 10, color=CYAN, fg_color=CARD2, corner_radius=6).pack(side="left", padx=(0, 4))
        stats = ctk.CTkFrame(c, fg_color="transparent")
        stats.pack(anchor="w", padx=10)
        label(stats, f"⬇ {B.fmt_num(pack['downloads'])}", 11, color=MUTED).pack(side="left")
        label(stats, f"   ♥ {B.fmt_num(pack['rating'])}", 11, color=AMBER).pack(side="left")
    if not full:
        tag = (pack.get("tags") or ["Modpack"])[0]
        label(c, f"⚡ {tag}", 9, color=MUTED, anchor="w").pack(anchor="w", padx=10, pady=(0, 8), side="bottom")
    row = ctk.CTkFrame(c, fg_color="transparent")
    row.pack(fill="x", padx=10, pady=(10, 6 if not full else 10), side="bottom")
    button(row, "⬇  Install", lambda: app.install_pack(pack, use_filter=full), height=30 if full else 26,
           font=F(12, "bold")).pack(side="left", fill="x", expand=True)
    if full:                                              # pick an exact build (any Minecraft version) of the pack
        button(row, "Versions…", lambda: PackVersionPicker(app, pack), primary=False, height=30, width=92,
               font=F(12, "bold")).pack(side="left", padx=(6, 0))
    return c


# ----------------------------------------------------------------------------
# SS Agent panel (right column on Dashboard, full width on Agent page)
# ----------------------------------------------------------------------------
class AgentPanel(ctk.CTkFrame):
    """SS Agent chat: right column on Dashboard (compact), full page on the Agent tab (big, like a normal AI chat)."""

    def __init__(self, parent, app, big=False):
        super().__init__(parent, fg_color=CARD, corner_radius=12, border_width=1, border_color=BORDER)
        self.app, self.big, self.busy = app, big, False
        app.panels.append(self)
        if not big:
            self.configure(width=290)
            self.pack_propagate(False)
        # bottom parts are packed first so they never get clipped on a small window; the chat takes what is left
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=12 if not big else 24, pady=(0, 14), side="bottom")
        self.entry = ctk.CTkEntry(bar, placeholder_text="Ask SS Agent...", height=50 if big else 36,
                                  font=F(15 if big else 12), corner_radius=14 if big else 8)
        self.entry.pack(side="left", fill="x", expand=True)
        self.entry.bind("<Return>", lambda e: self.send())
        self.send_btn = button(bar, "➤", self.send, width=56 if big else 40, height=50 if big else 36)
        self.send_btn.pack(side="left", padx=(6, 0))
        self.logs = label(self, "", 10, color=MUTED, anchor="w", justify="left", wraplength=270)
        if big:
            head = ctk.CTkFrame(self, fg_color="transparent")
            head.pack(fill="x", padx=24, pady=(14, 6))
            label(head, "SS Agent", 18, "bold").pack(side="left")
            label(head, " BETA ", 9, "bold", "white", fg_color=BLUE, corner_radius=5).pack(side="left", padx=8)
            button(head, "New chat", self.clear, primary=False, height=30, width=100).pack(side="right")
            self.status = label(head, "", 12, color=GREEN, anchor="e")
            self.status.pack(side="right", padx=14)
        else:
            row = ctk.CTkFrame(self, fg_color="transparent")
            row.pack(fill="x", padx=16, side="bottom")
            label(row, "Recent Logs", 12, "bold").pack(side="left")
            ctk.CTkButton(row, text="View all", width=50, height=20, fg_color="transparent", hover=False,
                          text_color=CYAN, font=F(11), command=lambda: app.show("Agent (AI)")).pack(side="right")
            self.logs.pack(anchor="w", padx=16, pady=(2, 6), side="bottom")
            fix = card(self, fg_color=CARD2, corner_radius=10)
            fix.pack(fill="x", padx=12, pady=8, side="bottom")
            label(fix, "Crash Assistant", 12, "bold").pack(anchor="w", padx=12, pady=(8, 0))
            label(fix, "Scan mods, or let the AI read your crash log", 10, color=MUTED).pack(anchor="w", padx=12)
            button(fix, "🛠  Scan & Fix", app.run_scan, fg_color=PURPLE, hover_color="#6D28D9", height=30).pack(
                fill="x", padx=12, pady=(8, 4))
            button(fix, "🔎  Analyze crash (AI)", lambda: self.send(force_logs=True), height=30).pack(
                fill="x", padx=12, pady=(0, 10))
            head = ctk.CTkFrame(self, fg_color="transparent")
            head.pack(fill="x", padx=16, pady=(14, 0))
            label(head, "SS AGENT (AI)", 15, "bold").pack(side="left")
            label(head, " BETA ", 9, "bold", "white", fg_color=BLUE, corner_radius=5).pack(side="left", padx=8)
            label(self, "Your AI crash assistant", 11, color=MUTED).pack(anchor="w", padx=16)
            bot = label(self, "", image=robot_img(96))
            bot.pack(pady=(2, 0))
            if (ASSETS / "agent.png").exists():
                bot.configure(image=ctk.CTkImage(Image.open(ASSETS / "agent.png"), size=(90, 90)))
            self.status = label(self, "", 11, color=GREEN, anchor="w")
            self.status.pack(fill="x", padx=16, pady=(2, 6))
        self.status.bind("<Button-1>", lambda e: app.show("Settings"))
        self.chat = ctk.CTkTextbox(self, height=120, fg_color=CARD2 if not big else BG, corner_radius=10,
                                   font=F(16 if big else 12), wrap="word")
        self.chat.pack(fill="both", expand=True, padx=12 if not big else 24, pady=(0, 10) if big else 0)
        self.chat.tag_config("me", foreground=CYAN)
        self.chat.tag_config("bot", foreground=GREEN)
        self.chat.tag_config("msg", spacing3=10 if big else 6)
        self.chat.tag_config("dim", foreground=MUTED)
        self._thinking = None
        self.welcome()
        self.refresh_logs()
        self.refresh_status()

    def welcome(self):
        self._thinking = None
        self.chat.configure(state="normal")
        self.chat.delete("1.0", "end")
        self.chat.configure(state="disabled")
        self.say("", f"Hello {self.app.cfg.get('username')}! 👋\nI am SS Agent. I can:\n"
                     "✓ Read crash logs and find the cause\n✓ Disable / remove the broken mod\n"
                     "✓ Create shaders, data packs, resource packs\n✓ Tune RAM and performance\n\nAsk me anything!")

    def clear(self):
        self.app.ss_agent.reset()
        self.welcome()

    def say(self, who, text):
        self.chat.configure(state="normal")
        if who:
            self.chat.insert("end", f"{'You' if who == 'You' else 'SS Agent'}\n", "me" if who == "You" else "bot")
        self.chat.insert("end", text.strip() + "\n\n", "msg")
        self.chat.see("end")
        self.chat.configure(state="disabled")

    def refresh_logs(self):
        lines = [f"[{t}] {m} ✓" for t, m in self.app.logs[-4:]][::-1]
        self.logs.configure(text="\n".join(lines) or "No activity yet.")

    def refresh_status(self):
        ai = self.app.ss_agent.ai
        if self.busy:
            self.status.configure(text="● Thinking...", text_color=CYAN)
        elif ai.ready():
            self.status.configure(text=f"● {ai.provider} • {ai.current_model_text()[:40]}", text_color=GREEN)
        else:
            self.status.configure(text="○ Offline mode - add an API key (Settings)", text_color=AMBER)

    def set_busy(self, flag):
        self.busy = flag
        if self.big:
            self.chat.configure(state="normal")
            tb = self.chat._textbox
            if self._thinking:                                  # remove the old "thinking" line
                tb.delete(self._thinking, "end")
                self._thinking = None
            if flag:
                self._thinking = tb.index("end-1c")
                tb.insert("end", "SS Agent is thinking...\n", "dim")
                tb.see("end")
            self.chat.configure(state="disabled")
        self.send_btn.configure(state="disabled" if flag else "normal")
        self.refresh_status()

    def send(self, force_logs=False):
        msg = self.entry.get().strip()
        if not msg and not force_logs:
            return
        if self.app.agent_busy:
            return self.app.toast("SS Agent is still thinking...", AMBER)
        self.entry.delete(0, "end")
        self.say("You", msg or "Analyze my latest crash")
        self.app.ask_agent(msg, force_logs)


# ----------------------------------------------------------------------------
# Dashboard
# ----------------------------------------------------------------------------
class DashboardPage(Page):
    def __init__(self, parent, app):
        super().__init__(parent, app)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.mini = {}
        self.packs_loaded = False
        self._job = None
        self.mod_items, self.mod_tiles, self.mod_total, self.mod_token = [], [], 0, 0
        self.mod_query, self.mods_loaded, self.mod_key = "", False, None
        self.pack_page, self.pack_total = 0, 0
        left = ctk.CTkScrollableFrame(self, fg_color="transparent")          # the whole dashboard scrolls
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        left.grid_columnconfigure(0, weight=1)
        self.build_hero(left)
        self.build_addons(left)
        self.build_mods(left)
        self.build_packs(left)
        self.build_stats(left)
        AgentPanel(self, app).grid(row=0, column=1, sticky="ns")

    def build_hero(self, parent):
        hero = card(parent, corner_radius=14, height=215)
        hero.grid(row=0, column=0, sticky="ew", pady=(0, 12))
        hero.grid_propagate(False)
        title = label(hero, "SUPERSONIC CLIENT", 36, "bold")
        title.configure(font=F(36, "bold", True))
        title.place(x=28, y=22)
        label(hero, "Hyper optimized. Ultra fast. Future ready.", 16, color=TXT).place(x=30, y=82)
        logo = label(hero, "", image=ctk.CTkImage(make_logo(256), size=(80, 80)), fg_color=CARD)
        UA.floating(logo, .565, .47, amp=5)
        chips = ctk.CTkFrame(hero, fg_color="transparent")
        chips.place(x=28, y=150)
        self.chips = {}
        for key, icon in (("mc", "block"), ("perf", "rocket"), ("last", "calendar")):
            box = ctk.CTkFrame(chips, fg_color=CARD2, corner_radius=8, height=38, border_width=1, border_color=BORDER)
            box.pack(side="left", padx=(0, 10))
            label(box, "", image=chip_img(icon, 18)).pack(side="left", padx=(10, 6), pady=8)
            key_lbl = label(box, "", 12, color=TXT)
            key_lbl.pack(side="left")
            val_lbl = label(box, "", 12, color=GREEN)
            val_lbl.pack(side="left", padx=(4, 12))
            self.chips[key] = (key_lbl, val_lbl)
        self.play_btn = button(hero, "▶  PLAY", self.app.launch_game, width=230, height=64, font=F(26, "bold"),
                               corner_radius=10)
        self.play_btn.place(relx=1, x=-26, y=22, anchor="ne")
        self.inst_var = ctk.StringVar()
        self.inst_menu = menu(hero, [""], self.inst_var, self.select_instance, width=230)
        self.inst_menu.configure(height=38, fg_color=CARD2, button_color=CARD2, font=F(13))
        self.inst_menu.place(relx=1, x=-26, y=100, anchor="ne")
        self.status = label(hero, "Ready to launch", 11, "bold", GREEN)
        self.status.place(relx=1, x=-26, y=150, anchor="ne")
        self.progress = ctk.CTkProgressBar(hero, width=230, height=6, progress_color=CYAN, fg_color=BORDER)
        self.progress.set(0)

    def build_addons(self, parent):
        box = card(parent)
        box.grid(row=1, column=0, sticky="ew", pady=(0, 12))
        head = ctk.CTkFrame(box, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(12, 6))
        label(head, "⚡", 22, color=CYAN).pack(side="left", padx=(0, 10))
        titles = ctk.CTkFrame(head, fg_color="transparent")
        titles.pack(side="left")
        label(titles, "ALL ADDONS – ONE CLICK INSTALL", 14, "bold").pack(anchor="w")
        label(titles, "All essential addons. One click. Done.", 11, color=MUTED).pack(anchor="w")
        button(head, "⬇  Install All", lambda: self.app.install_addons(ESSENTIALS), primary=False,
               width=130).pack(side="right")
        grid = ctk.CTkFrame(box, fg_color="transparent")
        grid.pack(fill="x", padx=12, pady=(0, 12))
        for i, name in enumerate(ESSENTIALS):
            grid.grid_columnconfigure(i % 5, weight=1, uniform="a")
            _, slug, _, desc = ADDON_MAP[name]
            c = card(grid, corner_radius=10, height=72, fg_color=CARD2)
            c.grid(row=i // 5, column=i % 5, sticky="ew", padx=4, pady=4)
            ic = label(c, "🧩", 16, width=38, height=38, fg_color=CARD, corner_radius=9)
            ic.place(x=10, y=14)
            self.app.icon_for(ic, slug, (38, 38))
            label(c, name, 12, "bold", anchor="w").place(x=56, y=8)
            label(c, SHORT_DESC.get(name, desc.split(".")[0][:22]), 10, color=MUTED, anchor="w").place(x=56, y=28)
            st = label(c, "", 10, "bold", anchor="w")
            st.place(x=56, y=46)
            for w in (c, ic, st):
                w.bind("<Button-1>", lambda e, n=name: self.app.install_addons([n]))
            self.mini[name] = st

    PACKS_PER_PAGE = 6

    def build_mods(self, parent):
        """Every Modrinth mod that fits the selected instance: popular first, search, 'Load more' pages through all."""
        box = card(parent)
        box.grid(row=2, column=0, sticky="ew", pady=(0, 12))
        head = ctk.CTkFrame(box, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(12, 6))
        label(head, "🧩", 22, color=CYAN).pack(side="left", padx=(0, 10))
        titles = ctk.CTkFrame(head, fg_color="transparent")
        titles.pack(side="left")
        label(titles, "ALL MODRINTH MODS", 14, "bold").pack(anchor="w")
        self.mods_sub = label(titles, "Loading...", 11, color=MUTED)
        self.mods_sub.pack(anchor="w")
        button(head, "Search", lambda: self.search_mods(), width=80, height=32).pack(side="right")
        self.mod_search = ctk.CTkEntry(head, placeholder_text="Search all Modrinth mods...", height=32, width=240)
        self.mod_search.pack(side="right", padx=8)
        self.mod_search.bind("<Return>", lambda e: self.search_mods())
        self.mod_grid = ctk.CTkFrame(box, fg_color="transparent")
        self.mod_grid.pack(fill="x", padx=12, pady=(0, 6))
        for c in range(5):
            self.mod_grid.grid_columnconfigure(c, weight=1, uniform="m")
        self.more_btn = button(box, "Load more mods", lambda: self.load_mods(), primary=False, height=32, width=160)
        self.more_btn.pack(pady=(0, 12))

    def search_mods(self):
        self.mod_query = self.mod_search.get().strip()
        self.load_mods(reset=True)

    def load_mods(self, reset=False):
        inst = self.app.inst
        if reset:
            self.mod_items, self.mod_tiles = [], []
            for w in self.mod_grid.winfo_children():
                w.destroy()
        self.mod_key = (inst.name, inst.mc, inst.loader)
        offset, query = len(self.mod_items), self.mod_query
        self.mod_token += 1
        token = self.mod_token
        self.more_btn.configure(state="disabled", text="Loading...")

        def work():
            try:
                items, total = self.app.mr.search(query, "mod", version=inst.mc, loader=inst.loader,
                                                  sort="relevance" if query else "downloads", offset=offset, limit=15)
            except Exception as exc:                                 # noqa: BLE001
                self.app.ui(self.mods_failed, token, str(exc))
                return
            self.app.ui(self.show_mods, token, items, total)
        self.app.bg(work)

    def mods_failed(self, token, msg):
        if token == self.mod_token:
            self.mods_sub.configure(text=f"Modrinth offline: {msg[:60]}", text_color=AMBER)
            self.more_btn.configure(state="normal", text="Try again")

    def show_mods(self, token, items, total):
        if token != self.mod_token:
            return
        inst = self.app.inst
        self.mod_total = total
        start = len(self.mod_items)
        self.mod_items += items
        for n, item in enumerate(items, start):
            c = card(self.mod_grid, corner_radius=10, height=72, fg_color=CARD2)
            c.grid(row=n // 5, column=n % 5, sticky="ew", padx=4, pady=4)
            ic = label(c, "🧩", 16, width=38, height=38, fg_color=CARD, corner_radius=9)
            ic.place(x=10, y=14)
            if item.get("icon"):
                self.app.images.load(item["icon"], (38, 38), ic)
            label(c, item["title"][:16], 12, "bold", anchor="w").place(x=56, y=8)
            label(c, f"⬇ {B.fmt_num(item['downloads'])} • {item['author'][:12]}", 10, color=MUTED, anchor="w").place(x=56, y=28)
            st = label(c, "", 10, "bold", anchor="w")
            st.place(x=56, y=46)
            for w in (c, ic, st):
                w.bind("<Button-1>", lambda e, it=item: self.pick_mod(it))
            self.mod_tiles.append((item, st))
        self.refresh_mod_tiles()
        what = f"matching '{self.mod_query}'" if self.mod_query else f"for {inst.mc} {inst.loader.title()}"
        self.mods_sub.configure(text=f"{len(self.mod_items)} of {B.fmt_num(total)} mods {what} • click to install, "
                                     "manage on the Addons page", text_color=MUTED)
        more = len(self.mod_items) < total and bool(items)
        self.more_btn.configure(state="normal" if more else "disabled",
                                text="Load more mods" if more else "That's all of them")

    def refresh_mod_tiles(self):
        """Installed state of every tile comes from the files in the mods folder, not only from the install log."""
        inst = self.app.inst

        def work():
            try:
                scan = self.app.content.scan(inst, "mod")
            except Exception:                                      # noqa: BLE001
                scan = []

            def apply():
                for item, st in self.mod_tiles:
                    state = inst.addon_state(item["title"])
                    found = I.find_installed(scan, item)
                    if found:
                        state = "on" if found.enabled else "off"
                    try:
                        st.configure(text={"on": "✓ Installed", "off": "⏸ Disabled"}.get(state, "Click to install"),
                                     text_color=GREEN if state == "on" else AMBER if state == "off" else MUTED)
                    except Exception:                              # noqa: BLE001 - tile was rebuilt meanwhile
                        pass
            self.app.ui(apply)
        self.app.bg(work)

    def pick_mod(self, item):
        inst = self.app.inst

        def work():
            try:
                found = I.find_installed(self.app.content.scan(inst, "mod"), item)
            except Exception:                                      # noqa: BLE001
                found = None
            if found or inst.addon_state(item["title"]) is not None:
                self.app.ui(self.app.toast, f"{item['title']} is installed - switch it off or remove it here.", AMBER)
                self.app.ui(self.app.open_manager, "mod")
            else:
                self.app.ui(self.app.install_item, item)
        self.app.bg(work)

    def build_packs(self, parent):
        box = card(parent)
        box.grid(row=3, column=0, sticky="ew", pady=(0, 12))
        head = ctk.CTkFrame(box, fg_color="transparent")
        head.pack(fill="x", padx=16, pady=(12, 4))
        label(head, "📦", 22, color=CYAN).pack(side="left", padx=(0, 10))
        titles = ctk.CTkFrame(head, fg_color="transparent")
        titles.pack(side="left")
        label(titles, "MODPACKS", 14, "bold").pack(anchor="w")
        label(titles, "Choose. Download. Play.", 11, color=MUTED).pack(anchor="w")
        button(head, "Browse All", lambda: self.app.show("Modpacks"), primary=False, width=110).pack(side="right")
        self.pack_info = label(head, "", 11, color=MUTED)
        self.pack_info.pack(side="right", padx=12)
        self.pack_row = ctk.CTkFrame(box, fg_color="transparent")
        self.pack_row.pack(fill="x", padx=12, pady=(0, 10))
        label(self.pack_row, "Loading modpacks from Modrinth...", 12, color=MUTED).pack(pady=30)

    def build_stats(self, parent):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.grid(row=4, column=0, sticky="ew")
        row.grid_columnconfigure((0, 1, 2), weight=1, uniform="s")
        self.stat = {}
        for i, (key, title, color) in enumerate((("ram", "RAM Usage", BLUE), ("fps", "FPS Boost", GREEN),
                                                  ("ping", "Ping", PURPLE))):
            c = card(row, corner_radius=10)
            c.grid(row=0, column=i, sticky="ew", padx=(0 if i == 0 else 6, 0 if i == 2 else 6))
            top = ctk.CTkFrame(c, fg_color="transparent")
            top.pack(fill="x", padx=14, pady=(10, 4))
            label(top, title, 13, color=CYAN).pack(side="left")
            val = label(top, "-", 13, "bold")
            val.pack(side="right")
            bar = ctk.CTkProgressBar(c, height=6, progress_color=color, fg_color=BORDER)
            bar.set(0)
            bar.pack(fill="x", padx=14, pady=(0, 12))
            self.stat[key] = (val, bar)

    # -- behaviour --
    def on_show(self):
        self.inst_labels = {i.name: i.name for i in self.app.mgr.items}
        self.inst_menu.configure(values=list(self.inst_labels))
        self.inst_var.set(self.app.inst.name)
        self.refresh_chips()
        self.refresh_addons()
        self.refresh_mod_tiles()
        inst = self.app.inst
        if not self.mods_loaded or self.mod_key != (inst.name, inst.mc, inst.loader):
            self.mods_loaded = True
            self.load_mods(reset=True)
        if not self.packs_loaded:
            self.packs_loaded = True
            self.app.bg(self.load_packs)
        self.after(400, self.tick)

    def refresh_instances(self):
        self.on_show()

    def select_instance(self, shown):
        self.app.cfg.set("selected_instance", self.inst_labels.get(shown, shown))
        self.refresh_chips()
        self.load_mods(reset=True)                      # the mod list depends on the instance's version and loader
        self.app.refresh_addon_views()
        self.app.warm_instance()

    def refresh_chips(self):
        inst = self.app.inst
        self.chips["mc"][0].configure(text=f"Minecraft {inst.mc}")
        self.chips["mc"][1].configure(text="")
        self.chips["perf"][0].configure(text="Performance:")
        self.chips["perf"][1].configure(text=self.app.cfg.get("perf_mode").split()[0])
        if not inst.last_played:
            last = "Never"
        elif time.strftime("%Y%m%d", time.localtime(inst.last_played)) == time.strftime("%Y%m%d"):
            last = "Today"
        else:
            last = time.strftime("%b %d", time.localtime(inst.last_played))
        self.chips["last"][0].configure(text="Last Played:")
        self.chips["last"][1].configure(text=last, text_color="#F472B6")

    def refresh_addons(self):
        inst = self.app.inst
        self.refresh_mod_tiles()
        for name, st in self.mini.items():
            state = inst.addon_state(name)
            st.configure(text={"on": "✓ Installed", "off": "⏸ Disabled"}.get(state, "Click to install"),
                         text_color=GREEN if state == "on" else AMBER if state == "off" else MUTED)

    def set_status(self, text, color=GREEN):
        self.status.configure(text=text[:42], text_color=color)

    def load_packs(self, page=0):
        n = self.PACKS_PER_PAGE
        try:
            packs, total = self.app.mr.search(sort="downloads", offset=page * n, limit=n)
        except Exception as e:
            self.app.ui(self.set_status, f"Modrinth offline: {e}", AMBER)
            self.packs_loaded = False
            return
        self.app.ui(self.render_packs, packs, page, total)

    def turn_page(self, step):
        pages = max(1, -(-self.pack_total // self.PACKS_PER_PAGE))
        self.app.bg(lambda: self.load_packs((self.pack_page + step) % pages))

    def render_packs(self, packs, page, total):
        self.pack_page, self.pack_total = page, total
        pages = max(1, -(-total // self.PACKS_PER_PAGE))
        self.pack_info.configure(text=f"Page {page + 1} / {pages}  •  {B.fmt_num(total)} modpacks")
        for w in self.pack_row.winfo_children():
            w.destroy()
        self.pack_row.grid_columnconfigure(0, weight=0)
        self.pack_row.grid_columnconfigure(self.PACKS_PER_PAGE + 1, weight=0)
        for i, p in enumerate(packs):
            self.pack_row.grid_columnconfigure(i + 1, weight=1, uniform="p")
            make_pack_card(self.pack_row, self.app, p, full=False).grid(row=0, column=i + 1, sticky="nsew", padx=4)
        if pages > 1:
            for col, text, step in ((0, "‹", -1), (self.PACKS_PER_PAGE + 1, "›", 1)):
                ctk.CTkButton(self.pack_row, text=text, width=26, height=26, corner_radius=13, fg_color=CARD2,
                              hover_color=BORDER, font=F(16, "bold"), command=lambda s=step: self.turn_page(s)).grid(
                    row=0, column=col, padx=4)

    def tick(self):
        if self._job:
            self.after_cancel(self._job)
            self._job = None
        if not self.winfo_ismapped():
            return
        self.app.bg(self.measure)
        self._job = self.after(8000, self.tick)

    def measure(self):
        ram_text, ram_frac = f"{self.app.cfg.get('ram_mb') / 1024:.0f} GB alloc", 0.0
        if B.psutil:
            vm = B.psutil.virtual_memory()
            ram_text, ram_frac = f"{vm.used / 2 ** 30:.1f} GB / {vm.total / 2 ** 30:.0f} GB", vm.percent / 100
        try:
            t = time.time()
            B.requests.head("https://api.modrinth.com", timeout=5)
            ms = int((time.time() - t) * 1000)
        except Exception:
            ms = -1
        perf = [a[0] for a in ADDONS if a[2] == "Performance"]
        frac = sum(self.app.inst.has_addon(n) for n in perf) / len(perf)
        self.app.ui(self.show_stats, ram_text, ram_frac, int(120 * frac), ms)

    def show_stats(self, ram_text, ram_frac, fps, ms):
        self.stat["ram"][0].configure(text=ram_text)
        self.stat["ram"][1].set(ram_frac)
        self.stat["fps"][0].configure(text=f"+{fps}% (est.)", text_color=GREEN)
        self.stat["fps"][1].set(min(fps / 120, 1))
        self.stat["ping"][0].configure(text=f"{ms}ms" if ms >= 0 else "offline")
        self.stat["ping"][1].set(min(ms / 300, 1) if ms >= 0 else 0)


# ----------------------------------------------------------------------------
# Modpacks
# ----------------------------------------------------------------------------
class ModpacksPage(Page):
    SORTS = {"Popularity": ("downloads", 2), "Newest": ("newest", 11), "Recently Updated": ("updated", 3),
             "Relevance": ("relevance", 1), "Most Followed": ("follows", 2)}
    TABS = {"All Modpacks": None, "Popular": None, "New Releases": None, "Adventure": "adventure",
            "Tech": "technology", "Magic": "magic", "PvP": "combat", "Survival": "challenging",
            "Addons Included": "kitchen-sink"}
    CATS = {"All Categories": None, "Adventure": "adventure", "Technology": "technology", "Magic": "magic",
            "Combat": "combat", "Challenging": "challenging", "Lightweight": "lightweight", "Quests": "quests",
            "Optimization": "optimization", "Vanilla-like": "vanilla-like", "Kitchen Sink": "kitchen-sink"}

    def __init__(self, parent, app):
        super().__init__(parent, app)
        self.q, self.page, self.sort, self.cat = "", 0, "Popularity", None
        self.version, self.loader, self.source, self.token, self.loaded = "All Versions", "All Loaders", "Modrinth", 0, False
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        main = ctk.CTkFrame(self, fg_color="transparent")
        main.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(3, weight=1)
        head = ctk.CTkFrame(main, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew")
        titles = ctk.CTkFrame(head, fg_color="transparent")
        titles.pack(side="left")
        label(titles, "MODPACKS", 30, "bold").pack(anchor="w")
        titles.winfo_children()[0].configure(font=F(30, "bold", True))
        label(titles, "Choose. Download. Play.", 13, color=MUTED).pack(anchor="w")
        button(head, "Browse CurseForge  ↗", lambda: webbrowser.open("https://www.curseforge.com/minecraft/modpacks"),
               width=190, height=38).pack(side="right")
        button(head, "＋  Import Modpack", self.import_pack, primary=False, width=170, height=38).pack(side="right", padx=8)
        TabBar(main, list(self.TABS), self.on_tab).grid(row=1, column=0, sticky="w", pady=(8, 6))
        bar = ctk.CTkFrame(main, fg_color="transparent")
        bar.grid(row=2, column=0, sticky="ew", pady=(0, 8))
        label(bar, "Sort by:", 12, color=MUTED).pack(side="left", padx=(0, 8))
        self.sort_var = ctk.StringVar(value=self.sort)
        menu(bar, list(self.SORTS), self.sort_var, self.on_sort, 170).pack(side="left")
        self.filter_var = ctk.StringVar(value="All Versions")
        menu(bar, ["All Versions"] + MC_VERSIONS, self.filter_var, lambda v: self.on_filter("version", v), 170).pack(side="right")
        label(bar, "Filter:", 12, color=MUTED).pack(side="right", padx=(0, 8))
        self.grid_host = ctk.CTkFrame(main, fg_color="transparent")
        self.grid_host.grid(row=3, column=0, sticky="nsew")
        for c in range(4):
            self.grid_host.grid_columnconfigure(c, weight=1, uniform="c")
        self.pager = ctk.CTkFrame(main, fg_color="transparent")
        self.pager.grid(row=4, column=0, pady=8)
        self.footer = card(main, corner_radius=10)
        self.footer.grid(row=5, column=0, sticky="ew")
        self.foot_labels = []
        for i, (title, icon) in enumerate((("Total Modpacks", "puzzle"), ("Installed", "cube"), ("Total Downloads", "download"),
                                           ("Storage Used", "servers"), ("Auto Update", None))):
            self.footer.grid_columnconfigure(i, weight=1, uniform="f")
            box = ctk.CTkFrame(self.footer, fg_color="transparent")
            box.grid(row=0, column=i, pady=10)
            if icon:
                label(box, "", image=icon_img(icon, 26, MUTED)).pack(side="left", padx=(0, 10))
            else:
                label(box, "●", 14, color=GREEN).pack(side="left", padx=(0, 10))
            col = ctk.CTkFrame(box, fg_color="transparent")
            col.pack(side="left")
            label(col, title, 11, color=MUTED, anchor="w").pack(anchor="w")
            v = label(col, "-", 14, "bold", anchor="w")
            v.pack(anchor="w")
            self.foot_labels.append(v)
        self.build_side()

    def build_side(self):
        side = ctk.CTkFrame(self, fg_color="transparent", width=290)
        side.grid(row=0, column=1, sticky="ns")
        self.search = ctk.CTkEntry(side, placeholder_text="Search modpacks...", height=40, width=290, fg_color=CARD,
                                   border_color=BORDER)
        self.search.pack()
        label(self.search, "", image=icon_img("search", 18, MUTED), fg_color="transparent").place(relx=1, x=-10, rely=.5, anchor="e")
        self.search.bind("<Return>", lambda e: self.do_search())
        f = card(side, width=290)
        f.pack(fill="x", pady=10)
        top = ctk.CTkFrame(f, fg_color="transparent")
        top.pack(fill="x", padx=14, pady=(12, 4))
        label(top, "FILTERS", 13, "bold").pack(side="left")
        ctk.CTkButton(top, text="Clear All", width=60, height=20, fg_color="transparent", hover=False,
                      text_color=CYAN, font=F(11), command=self.clear_filters).pack(side="right")
        self.vars = {}
        for key, title, values in (("source", "Source", ["Modrinth", "CurseForge"]),
                                   ("version", "Minecraft Version", ["All Versions"] + MC_VERSIONS),
                                   ("loader", "Mod Loader", ["All Loaders", "Fabric", "Forge", "NeoForge", "Quilt"]),
                                   ("cat", "Categories", list(self.CATS))):
            label(f, title, 11, color=MUTED).pack(anchor="w", padx=14, pady=(6, 0))
            var = ctk.StringVar(value=values[0])
            menu(f, values, var, lambda v, k=key: self.on_filter(k, v), 262).pack(padx=14, pady=(2, 4))
            self.vars[key] = var
        self.inc_installed, self.inc_outdated = ctk.BooleanVar(value=False), ctk.BooleanVar(value=False)
        for text, var in (("Include Installed", self.inc_installed), ("Include Outdated", self.inc_outdated)):
            ctk.CTkCheckBox(f, text=text, variable=var, font=F(12), checkbox_width=18, checkbox_height=18,
                            fg_color=BLUE, border_color=BORDER, command=self.reload).pack(anchor="w", padx=14, pady=(8, 2))
        ctk.CTkFrame(f, height=10, fg_color="transparent").pack()
        feat = card(side, width=290)
        feat.pack(fill="x")
        label(feat, "FEATURED MODPACK", 12, "bold").pack(anchor="w", padx=14, pady=(12, 6))
        self.feat_img = label(feat, "📦", 26, width=262, height=110, fg_color=CARD2, corner_radius=10)
        self.feat_img.pack(padx=14)
        self.feat_name = label(feat, "-", 14, "bold", anchor="w")
        self.feat_name.pack(anchor="w", padx=14, pady=(8, 0))
        self.feat_desc = label(feat, "", 11, color=MUTED, anchor="w", justify="left", wraplength=255)
        self.feat_desc.pack(anchor="w", padx=14)
        self.feat_btn = button(feat, "⬇  Install", None)
        self.feat_btn.pack(fill="x", padx=14, pady=12)
        ask = card(side, width=290)
        ask.pack(fill="x", pady=10)
        label(ask, "Need Help Choosing?", 12, "bold").pack(anchor="w", padx=14, pady=(10, 0))
        label(ask, "Let Agent (AI) recommend the perfect modpack for you!", 10, color=MUTED, wraplength=255,
              justify="left").pack(anchor="w", padx=14)
        button(ask, "🤖  Ask Agent (AI)", lambda: self.app.show("Agent (AI)"), primary=False).pack(
            fill="x", padx=14, pady=10)

    def on_show(self):
        if not self.loaded:
            self.loaded = True
            self.reload()

    def on_tab(self, tab):
        self.page = 0
        if tab == "Popular":
            self.sort, self.cat = "Popularity", None
        elif tab == "New Releases":
            self.sort, self.cat = "Newest", None
        else:
            self.cat = self.TABS[tab]
        self.sort_var.set(self.sort)
        self.reload()

    def on_sort(self, v):
        self.sort, self.page = v, 0
        self.reload()

    def on_filter(self, key, value):
        if key == "source":
            self.source = value
        elif key == "version":
            self.version = value
            self.vars["version"].set(value)
            self.filter_var.set(value)
        elif key == "loader":
            self.loader = value
        else:
            self.cat = self.CATS[value]
        self.page = 0
        self.reload()

    def clear_filters(self):
        for key, var in self.vars.items():
            var.set({"source": "Modrinth", "version": "All Versions", "loader": "All Loaders",
                     "cat": "All Categories"}[key])
        self.filter_var.set("All Versions")
        self.source, self.version, self.loader, self.cat, self.q, self.page = "Modrinth", "All Versions", "All Loaders", None, "", 0
        self.search.delete(0, "end")
        self.reload()

    def do_search(self):
        self.q, self.page = self.search.get().strip(), 0
        self.reload()

    def goto(self, page):
        self.page = page
        self.reload()

    def reload(self):
        self.token += 1
        tok = self.token
        for w in self.grid_host.winfo_children():
            w.destroy()
        label(self.grid_host, "Loading...", 14, color=MUTED).grid(row=0, column=0, columnspan=4, pady=60)
        ver = None if self.version.startswith("All") else self.version
        loader = None if self.loader.startswith("All") else self.loader.lower()
        self.app.pack_filter = {"mc": ver, "loader": loader}
        sort_mr, sort_cf = self.SORTS[self.sort]

        def work():
            try:
                if self.source == "Modrinth":
                    res, total = self.app.mr.search(self.q, "modpack", self.cat, ver, loader, sort_mr, self.page * 8, 8)
                else:
                    res, total = self.app.cf.search(self.q, sort_cf, ver, loader, self.page * 8, 8)
                self.app.ui(self.render, tok, res, total)
            except Exception as e:
                self.app.ui(self.show_error, tok, str(e))
        self.app.bg(work)

    def show_error(self, tok, msg):
        if tok != self.token:
            return
        for w in self.grid_host.winfo_children():
            w.destroy()
        label(self.grid_host, f"Could not load modpacks:\n{msg}", 13, color=AMBER, wraplength=700).grid(
            row=0, column=0, columnspan=4, pady=60)

    def render(self, tok, packs, total):
        if tok != self.token:
            return
        for w in self.grid_host.winfo_children():
            w.destroy()
        installed = {i.name.lower() for i in self.app.mgr.items}
        packs = [p for p in packs
                 if (self.inc_installed.get() or p["title"].lower() not in installed)
                 and (self.inc_outdated.get() or (B.mc_parts(p["mc"]) or (9,))[:2] >= (1, 20))]   # outdated = older than 1.20
        if not packs:
            label(self.grid_host, "No modpacks found.", 14, color=MUTED).grid(row=0, column=0, columnspan=4, pady=60)
        for i, p in enumerate(packs):
            badge = "MOST POPULAR" if i == 0 and self.page == 0 and self.sort == "Popularity" else (
                "NEW" if self.sort == "Newest" else None)
            make_pack_card(self.grid_host, self.app, p, True, badge).grid(
                row=i // 4, column=i % 4, sticky="nsew", padx=5, pady=5)
        if packs:
            f = packs[0]
            self.feat_name.configure(text=f["title"])
            self.feat_desc.configure(text=f["summary"][:110])
            self.feat_btn.configure(command=lambda: self.app.install_pack(f))
            self.app.images.load(f["thumb"], (262, 110), self.feat_img)
        self.build_pager(total)
        vals = (B.fmt_num(total), str(len(self.app.mgr.items)), B.fmt_num(sum(p["downloads"] for p in packs)),
                "...", "Enabled" if self.app.cfg.get("download_updates") else "Disabled")
        for lbl, v in zip(self.foot_labels, vals):
            lbl.configure(text=v)
        self.foot_labels[4].configure(text_color=GREEN)

        def size():
            gb = B.dir_size(B.INSTANCES_DIR) / 1e9
            self.app.ui(lambda: self.foot_labels[3].configure(text=f"{gb:.1f} GB"))
        self.app.bg(size)

    def build_pager(self, total):
        for w in self.pager.winfo_children():
            w.destroy()
        pages = max(1, min(-(-total // 8), 500))
        cur = self.page

        def add(text, pg, active=False, enabled=True):
            button(self.pager, text, lambda pg=pg: self.goto(pg), primary=active, width=36, height=32,
                   state="normal" if enabled else "disabled").pack(side="left", padx=3)
        add("‹", cur - 1, enabled=cur > 0)
        prev = None
        for n in sorted({0, pages - 1, *range(max(0, cur - 2), min(pages, cur + 3))}):
            if prev is not None and n - prev > 1:
                label(self.pager, "…", 13, color=MUTED).pack(side="left", padx=4)
            add(str(n + 1), n, active=n == cur)
            prev = n
        add("›", cur + 1, enabled=cur < pages - 1)

    def import_pack(self):
        path = filedialog.askopenfilename(title="Import modpack", filetypes=[("Modpack", "*.mrpack *.zip")])
        if path:
            self.app.install_pack(None, path)


# ----------------------------------------------------------------------------
# Addons
# ----------------------------------------------------------------------------
class AddonsPage(Page):
    def __init__(self, parent, app):
        super().__init__(parent, app)
        self.tab, self.query, self.layout, self.selected = "All Addons", "", "grid", "Sodium"
        self.remote = None      # online search results (Modrinth + CurseForge) or None for the catalog
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        main = ctk.CTkFrame(self, fg_color="transparent")
        main.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(3, weight=1)
        head = ctk.CTkFrame(main, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew")
        titles = ctk.CTkFrame(head, fg_color="transparent")
        titles.pack(side="left")
        label(titles, "ADDONS", 30, "bold").pack(anchor="w")
        titles.winfo_children()[0].configure(font=F(30, "bold", True))
        label(titles, "All essential addons. One click install.", 13, color=MUTED).pack(anchor="w")
        ia = ctk.CTkButton(head, text="⚡  Install All\nOne click install all addons", width=240, height=60,
                           fg_color=CARD2, hover_color=BORDER, border_width=1, border_color=BLUE, font=F(12, "bold"),
                           command=lambda: app.install_addons([a[0] for a in ADDONS]))
        ia.pack(side="right")
        self.tabbar = TabBar(main, ADDON_TABS, self.on_tab)
        self.tabbar.grid(row=1, column=0, sticky="w", pady=(8, 4))
        sec = ctk.CTkFrame(main, fg_color="transparent")
        sec.grid(row=2, column=0, sticky="ew", pady=4)
        label(sec, "⚡", 18, color=CYAN).pack(side="left", padx=(0, 8))
        t = ctk.CTkFrame(sec, fg_color="transparent")
        t.pack(side="left")
        label(t, "Essential Addons", 14, "bold").pack(anchor="w")
        self.sec_sub = label(t, "Core addons for the best experience.", 11, color=MUTED)
        self.sec_sub.pack(anchor="w")
        self.seg = ctk.CTkSegmentedButton(sec, values=["Grid", "List"], command=self.on_layout, height=30,
                                          selected_color=BLUE, unselected_color=CARD2)
        self.seg.set("Grid")
        self.seg.pack(side="right")
        self.host = ctk.CTkScrollableFrame(main, fg_color="transparent")
        self.host.grid(row=3, column=0, sticky="nsew")
        self.perf = card(main, corner_radius=10)
        self.perf.grid(row=4, column=0, sticky="ew", pady=(8, 0))
        self.build_side()

    def build_side(self):
        side = ctk.CTkFrame(self, fg_color="transparent", width=300)
        side.grid(row=0, column=1, sticky="ns")
        tiles = card(side, width=300)
        tiles.pack(fill="x")
        for i, title in enumerate(("Total Addons", "Installed")):
            box = ctk.CTkFrame(tiles, fg_color="transparent")
            box.grid(row=0, column=i, padx=18, pady=10, sticky="w")
            label(box, title, 12, color=MUTED).pack(anchor="w")
            v = label(box, "-", 22, "bold", GREEN if i else TXT)
            v.pack(anchor="w")
            setattr(self, "tile_total" if i == 0 else "tile_inst", v)
        self.uptodate = card(side, width=300)
        self.uptodate.pack(fill="x", pady=8)
        label(self.uptodate, "", image=shield_img(54)).pack(side="right", padx=16, pady=10)
        txt = ctk.CTkFrame(self.uptodate, fg_color="transparent")
        txt.pack(side="left", fill="x", expand=True)
        self.up_title = label(txt, "", 13, "bold", GREEN)
        self.up_title.pack(anchor="w", padx=14, pady=(14, 0))
        self.up_sub = label(txt, "", 11, color=MUTED)
        self.up_sub.pack(anchor="w", padx=14, pady=(0, 14))
        cats = card(side, width=300)
        cats.pack(fill="x")
        row = ctk.CTkFrame(cats, fg_color="transparent")
        row.pack(fill="x", padx=12, pady=10)
        self.search = ctk.CTkEntry(row, placeholder_text="Search addons... (Enter = search online)", height=34)
        self.search.pack(fill="x")
        label(self.search, "", image=icon_img("search", 18, MUTED), fg_color="transparent").place(relx=1, x=-10, rely=.5, anchor="e")
        self.search.bind("<KeyRelease>", self.on_query)
        self.search.bind("<Return>", lambda e: self.search_online())
        top = ctk.CTkFrame(cats, fg_color="transparent")
        top.pack(fill="x", padx=14)
        label(top, "Categories", 13, "bold").pack(side="left")
        ctk.CTkButton(top, text="Clear", width=44, height=20, fg_color="transparent", hover=False, text_color=CYAN,
                      font=F(11), command=self.clear).pack(side="right")
        self.cat_box = ctk.CTkFrame(cats, fg_color="transparent")
        self.cat_box.pack(fill="x", padx=8, pady=(4, 10))
        info = card(side, width=300)
        info.pack(fill="x", pady=8)
        label(info, "Addon Info", 13, "bold").pack(anchor="w", padx=14, pady=(12, 6))
        top = ctk.CTkFrame(info, fg_color="transparent")
        top.pack(fill="x", padx=14)
        self.info_icon = label(top, "🧩", 22, width=56, height=56, fg_color=CARD2, corner_radius=12)
        self.info_icon.pack(side="left")
        t = ctk.CTkFrame(top, fg_color="transparent")
        t.pack(side="left", padx=10)
        self.info_name = label(t, "", 14, "bold", anchor="w")
        self.info_name.pack(anchor="w")
        self.info_cat = label(t, "", 11, color=MUTED, anchor="w")
        self.info_cat.pack(anchor="w")
        self.info_desc = label(top, "", 11, color=MUTED, anchor="w", justify="left", wraplength=120)
        self.info_desc.pack(side="left", padx=(6, 0))
        self.info_rows = {}
        rows = ctk.CTkFrame(info, fg_color="transparent")
        rows.pack(fill="x", padx=14, pady=(10, 0))
        rows.grid_columnconfigure(1, weight=1)
        for n, key in enumerate(("Status", "Version", "Minecraft", "Author")):
            label(rows, key, 11, color=MUTED, anchor="w").grid(row=n, column=0, sticky="w", pady=2)
            v = label(rows, "-", 11, anchor="w")
            v.grid(row=n, column=1, sticky="w", padx=(36, 0), pady=2)
            self.info_rows[key] = v
        button(info, "Choose version…", self.choose_version, primary=False, height=30, font=F(12, "bold")).pack(
            fill="x", padx=14, pady=(10, 0))
        ctk.CTkFrame(info, height=10, fg_color="transparent").pack()
        agent = card(side, width=300, fg_color="#0A1A3A")
        agent.pack(fill="x")
        label(agent, "", image=robot_img(64)).pack(side="left", padx=12, pady=10)
        txt = ctk.CTkFrame(agent, fg_color="transparent")
        txt.pack(side="left", pady=10)
        label(txt, "Powered by Supersonic Agent (AI)", 12, "bold", CYAN, anchor="w").pack(anchor="w")
        label(txt, "We automatically select and update the best addons for your system.", 11, color="#9DB4E0",
              justify="left", wraplength=190, anchor="w").pack(anchor="w")

    def on_show(self):
        self.refresh_addons()
        self.select(self.selected)

    def on_tab(self, tab):
        self.tab = tab
        self.tabbar.select(tab, fire=False)
        self.refresh_addons()

    def on_layout(self, v):
        self.layout = v.lower()
        self.render()

    def on_query(self, event=None):
        if event is not None and event.keysym in ("Return", "KP_Enter"):
            return
        self.query = self.search.get().strip().lower()
        self.remote = None
        self.sec_sub.configure(text="Core addons for the best experience.")
        self.render()

    def clear(self):
        self.search.delete(0, "end")
        self.query, self.remote = "", None
        self.sec_sub.configure(text="Core addons for the best experience.")
        self.render()

    def search_online(self):
        q = self.search.get().strip()
        if not q:
            return
        inst = self.app.inst
        self.sec_sub.configure(text=f"Searching Modrinth + CurseForge for '{q}'...")

        def work():
            items, notes = self.app.store.search_all(q, "mod", inst.mc, inst.loader, 12)
            self.app.ui(self.show_remote, q, items, notes)
        self.app.bg(work)

    def show_remote(self, q, items, notes):
        inst = self.app.inst
        self.remote = {"items": items, "notes": notes}
        self.sec_sub.configure(text=f"Online results for '{q}' • {inst.mc} {inst.loader.title()}")
        self.render()

    def make_remote_card(self, item):
        c = card(self.host, height=CARD_H, corner_radius=10)
        ic = label(c, "🧩", 20, width=46, height=46, fg_color=CARD2, corner_radius=10)
        ic.place(x=12, y=14)
        self.app.images.load(item["icon"] or item["thumb"], (46, 46), ic)
        label(c, item["title"][:20], 13, "bold", anchor="w").place(x=68, y=10)
        label(c, item["summary"][:48], 11, color=MUTED, anchor="w", justify="left", wraplength=120).place(x=68, y=30)
        mr = item["source"] == "modrinth"
        label(c, " MR " if mr else " CF ", 9, "bold", "white", fg_color=GREEN if mr else AMBER,
              corner_radius=5).place(relx=1, x=-8, y=8, anchor="ne")
        self.addon_controls(c, item["title"], lambda it=item: self.app.install_item(it))
        return c

    def addon_controls(self, c, name, on_install):
        """Bottom of a card. Not installed: [Install]. Installed: a toggle switch (mod on/off) above a [Remove] button."""
        state = self.app.inst.addon_state(name)
        if state is None:
            button(c, "Install", on_install, height=24, width=70, font=F(11, "bold")).place(x=68, y=CARD_H - 34)
            return
        sw = ctk.CTkSwitch(c, text="ON" if state == "on" else "OFF", width=44, progress_color=GREEN, font=F(11, "bold"),
                           text_color=GREEN if state == "on" else MUTED, command=lambda: self.app.toggle_addon(name))
        sw.select() if state == "on" else sw.deselect()
        sw.place(x=68, y=CARD_H - 66)
        button(c, "Remove", lambda: self.app.remove_addon(name), primary=False, height=24, width=70,
               font=F(11, "bold"), text_color="#F87171").place(x=68, y=CARD_H - 34)

    def render_remote(self, cols):
        items, notes = self.remote["items"], self.remote["notes"]
        for i, item in enumerate(items):
            self.make_remote_card(item).grid(row=i // cols, column=i % cols, sticky="ew", padx=4, pady=4)
        if not items:
            label(self.host, "No results found.", 13, color=MUTED).grid(row=0, column=0, columnspan=4, pady=30)
        if notes:
            label(self.host, "\n".join(notes), 11, color=AMBER, wraplength=600).grid(
                row=(len(items) - 1) // cols + 1 if items else 1, column=0, columnspan=4, pady=10)

    def visible(self):
        return [a for a in ADDONS if (self.tab == "All Addons" or a[2] == self.tab)
                and (not self.query or self.query in a[0].lower() or self.query in a[3].lower())]

    def refresh_addons(self):
        inst = self.app.inst
        done = sum(inst.addon_state(a[0]) is not None for a in ADDONS)
        self.tile_total.configure(text=str(len(ADDONS)))
        self.tile_inst.configure(text=f"{done} / {len(ADDONS)}")
        if done == len(ADDONS):
            self.up_title.configure(text="All addons are up to date!", text_color=GREEN)
            self.up_sub.configure(text="Your client is fully optimized.")
        else:
            self.up_title.configure(text=f"{len(ADDONS) - done} addons not installed", text_color=AMBER)
            self.up_sub.configure(text="Press Install All to optimize your client.")
        for w in self.cat_box.winfo_children():
            w.destroy()
        for name in ["All Categories"] + ADDON_TABS[1:]:
            n = len(ADDONS) if name == "All Categories" else sum(a[2] == name for a in ADDONS)
            if n == 0:
                continue
            on = (name == "All Categories" and self.tab == "All Addons") or name == self.tab
            row = ctk.CTkFrame(self.cat_box, fg_color="#10234A" if on else "transparent", corner_radius=6)
            row.pack(fill="x", pady=1)
            go = (lambda e=None, t=name: self.on_tab("All Addons" if t == "All Categories" else t))
            left = label(row, f"  {name}", 12, color=TXT if on else MUTED, anchor="w")
            left.pack(side="left", pady=4)
            right = label(row, f"{n}  ", 12, color=TXT if on else MUTED, anchor="e")
            right.pack(side="right", pady=4)
            for w in (row, left, right):
                w.bind("<Button-1>", go)
        self.render()
        self.update_perf()

    def render(self):
        for w in self.host.winfo_children():
            w.destroy()
        cols = 4 if self.layout == "grid" else 1
        for c in range(4):
            self.host.grid_columnconfigure(c, weight=1 if c < cols else 0, uniform="a" if c < cols else "")
        if self.remote is not None:
            return self.render_remote(cols)
        shown = self.visible()
        for i, a in enumerate(shown):
            self.make_card(a).grid(row=i // cols, column=i % cols, sticky="ew", padx=4, pady=4)
        if not shown:
            label(self.host, "Nothing in this category yet.\nType a name in the search box and press Enter to search "
                  "Modrinth + CurseForge.", 12, color=MUTED, justify="center").grid(row=0, column=0, columnspan=4, pady=40)

    def make_card(self, a):
        name, slug, cat, desc = a
        c = card(self.host, height=CARD_H, corner_radius=10, border_color=CYAN if name == self.selected else BORDER)
        ic = label(c, "🧩", 20, width=46, height=46, fg_color=CARD2, corner_radius=10)
        ic.place(x=12, y=14)
        self.app.icon_for(ic, slug, (46, 46))
        title = label(c, name, 13, "bold", anchor="w")
        title.place(x=68, y=10)
        d = label(c, desc[:48], 11, color=MUTED, anchor="w", justify="left", wraplength=120)
        d.place(x=68, y=30)
        self.addon_controls(c, name, lambda n=name: self.app.install_addons([n]))
        for w in (c, ic, title, d):
            w.bind("<Button-1>", lambda e, n=name: self.select(n))
        return c

    def select(self, name):
        self.selected = name
        _, slug, cat, desc = ADDON_MAP[name]
        inst = self.app.inst
        self.info_name.configure(text=name.split(" (")[0])
        self.info_cat.configure(text=cat)
        self.info_desc.configure(text=desc)
        state = inst.addon_state(name)
        self.info_rows["Status"].configure(text={"on": "Installed", "off": "Disabled"}.get(state, "Not installed"),
                                           text_color=GREEN if state == "on" else AMBER)
        self.info_rows["Version"].configure(text=inst.addons.get(name, {}).get("version", "..."))
        self.info_rows["Minecraft"].configure(text=inst.mc)
        self.info_rows["Author"].configure(text="...")
        self.app.icon_for(self.info_icon, slug, (56, 56))

        def work():
            try:
                info = self.app.mr.addon_info(slug, inst.mc, inst.loader)
            except Exception:
                return
            if self.selected == name:
                self.app.ui(self.fill_info, info)
        self.app.bg(work)

    def choose_version(self):
        """Install any exact build of the selected addon (older / newer / other Minecraft version)."""
        name = self.selected
        if name not in ADDON_MAP:
            return
        item = {"source": "modrinth", "id": ADDON_MAP[name][1], "slug": ADDON_MAP[name][1], "title": name, "ptype": "mod"}
        VersionPicker(self.app, self.app.inst, item,
                      lambda v: self.app.install_item(item, on_done=lambda: self.select(name), version=v))

    def fill_info(self, info):
        self.info_desc.configure(text=info["description"])
        self.info_rows["Version"].configure(text=info["version"])
        self.info_rows["Author"].configure(text=info["author"])

    def update_perf(self):
        for w in self.perf.winfo_children():
            w.destroy()
        perf = [a[0] for a in ADDONS if a[2] == "Performance"]
        frac = sum(self.app.inst.has_addon(n) for n in perf) / len(perf)
        label(self.perf, "Performance Summary", 14, "bold").pack(anchor="w", padx=14, pady=(8, 0))
        label(self.perf, "These addons work together to deliver the best performance and stability. "
              "(Estimated from installed addons)", 11, color=MUTED).pack(anchor="w", padx=14, pady=(0, 4))
        row = ctk.CTkFrame(self.perf, fg_color="transparent")
        row.pack(fill="x", padx=10, pady=(0, 10))
        for i, (title, val, color, rising) in enumerate((
                ("FPS Boost", f"+{int(120 * frac)}%", GREEN, True), ("RAM Usage", f"-{int(35 * frac)}%", PURPLE, False),
                ("CPU Usage", f"-{int(28 * frac)}%", GREEN, False), ("Load Time", f"-{int(40 * frac)}%", AMBER, False))):
            row.grid_columnconfigure(i, weight=1, uniform="p")
            t = ctk.CTkFrame(row, fg_color=CARD2, corner_radius=8)
            t.grid(row=0, column=i, sticky="ew", padx=4)
            label(t, title, 11, color=color).pack(anchor="w", padx=10, pady=(6, 0))
            line = ctk.CTkFrame(t, fg_color="transparent")
            line.pack(fill="x", padx=10, pady=(0, 6))
            label(line, val, 20, "bold", color).pack(side="left")
            sparkline(line, color, rising).pack(side="right")


# ----------------------------------------------------------------------------
# Instances / Servers / Resource Packs / Worlds
# ----------------------------------------------------------------------------
class ListPage(Page):
    META = {"Instances": ("INSTANCES", "Manage your Minecraft installs."),
            "Servers": ("SERVERS", "Join your favourite servers in one click."),
            "Resource Packs": ("RESOURCE PACKS", "Packs installed in the selected instance."),
            "Worlds": ("WORLDS", "Singleplayer worlds in the selected instance.")}

    def __init__(self, parent, app, kind):
        super().__init__(parent, app)
        self.kind = kind
        self.ptype, self.results = "resourcepack", None
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew", pady=(0, 10))
        titles = ctk.CTkFrame(head, fg_color="transparent")
        titles.pack(side="left")
        label(titles, self.META[kind][0], 30, "bold").pack(anchor="w")
        titles.winfo_children()[0].configure(font=F(30, "bold", True))
        label(titles, self.META[kind][1], 13, color=MUTED).pack(anchor="w")
        if kind == "Instances":
            button(head, "＋  New Instance", self.new_instance, width=160, height=38).pack(side="right")
        elif kind == "Servers":
            button(head, "＋  Add Server", self.add_server, width=160, height=38).pack(side="right")
        else:
            button(head, "Open Folder", lambda: B.open_path(self.folder()), primary=False, width=130,
                   height=38).pack(side="right")
            button(head, "⚙  Manage", lambda: self.app.open_manager("resourcepack" if kind == "Resource Packs" else "world"),
                   width=120, height=38).pack(side="right", padx=8)
            if kind == "Resource Packs":
                button(head, "＋  Add Pack", self.add_pack, primary=False, width=110, height=38).pack(side="right", padx=8)
                self.seg = ctk.CTkSegmentedButton(head, values=["Resource Packs", "Shaders"], command=self.on_type,
                                                  height=34, selected_color=BLUE, unselected_color=CARD2)
                self.seg.set("Resource Packs")
                self.seg.pack(side="right")
                self.search = ctk.CTkEntry(head, placeholder_text="Search Modrinth + CurseForge...", width=230, height=38)
                self.search.pack(side="right", padx=8)
                self.search.bind("<Return>", lambda e: self.search_online())
        self.host = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self.host.grid(row=1, column=0, sticky="nsew")
        self.host.grid_columnconfigure(0, weight=1)

    def folder(self):
        if self.kind == "Worlds":
            return self.app.inst.dir / "saves"
        return self.app.inst.dir / B.CONTENT_DIRS[self.ptype]

    def on_show(self):
        self.render()

    def refresh_instances(self):
        self.render()

    def row(self, icon, title, sub, buttons, selected=False, img=None):
        r = card(self.host, height=64, corner_radius=10, border_color=CYAN if selected else BORDER)
        r.pack(fill="x", pady=4)
        ic = label(r, icon, 22, width=44, height=44)
        ic.pack(side="left", padx=(12, 6), pady=10)
        if img:
            self.app.images.load(img, (44, 44), ic)
        t = ctk.CTkFrame(r, fg_color="transparent")
        t.pack(side="left")
        label(t, title, 14, "bold", anchor="w").pack(anchor="w")
        label(t, sub, 11, color=MUTED, anchor="w").pack(anchor="w")
        for text, cmd, primary in reversed(buttons):
            button(r, text, cmd, primary=primary, width=90, height=30, font=F(12, "bold")).pack(
                side="right", padx=(0, 10))

    def render(self):
        for w in self.host.winfo_children():
            w.destroy()
        app = self.app
        if self.kind == "Instances":
            for inst in app.mgr.items:
                last = time.strftime("%b %d %H:%M", time.localtime(inst.last_played)) if inst.last_played else "never played"
                sel = inst.name == app.inst.name
                lv = f" {inst.loader_version}" if inst.loader_version else ""
                self.row("🧊", inst.name, f"{inst.mc} • {inst.loader.title()}{lv} • {len(inst.addons)} addons • {last}", [
                    ("Manage", lambda i=inst: app.open_manager("mod", i), True),
                    ("Select", lambda i=inst: self.select(i), False), ("Backup", lambda i=inst: self.backup(i), False),
                    ("Delete", lambda i=inst: self.delete(i), False)], selected=sel)
        elif self.kind == "Servers":
            for s in app.cfg.get("servers"):
                self.row("🗄", s["name"], s["address"], [
                    ("Join", lambda a=s["address"]: app.launch_game(a), True),
                    ("Remove", lambda s=s: self.remove_server(s), False)])
            if not app.cfg.get("servers"):
                label(self.host, "No servers yet. Press 'Add Server'.", 13, color=MUTED).pack(pady=40)
        else:
            if self.kind == "Resource Packs" and self.results is not None:
                label(self.host, "Search results", 13, "bold", CYAN, anchor="w").pack(anchor="w", pady=(0, 2))
                for item in self.results["items"]:
                    done = app.inst.has_addon(item["title"])
                    src = "Modrinth" if item["source"] == "modrinth" else "CurseForge"
                    self.row("🖼", item["title"][:40], f"{src} • by {item['author']} • ⬇ {B.fmt_num(item['downloads'])}",
                             [("✓ Added" if done else "Install", lambda it=item: app.install_item(it, self.render), not done)],
                             img=item["icon"] or item["thumb"])
                if self.results["notes"]:
                    label(self.host, "\n".join(self.results["notes"]), 11, color=AMBER, wraplength=700).pack(pady=6)
                label(self.host, "Installed", 13, "bold", CYAN, anchor="w").pack(anchor="w", pady=(10, 2))
            folder = self.folder()
            entries = sorted(folder.iterdir()) if folder.exists() else []
            for p in entries:
                size = B.dir_size(p) if p.is_dir() else p.stat().st_size
                btns = [("Delete", lambda p=p: self.delete_pack(p), False)] if self.kind == "Resource Packs" else []
                self.row("🖼" if self.kind == "Resource Packs" else "🌍", p.name, f"{size / 1e6:.1f} MB", btns)
            if not entries:
                label(self.host, "Nothing here yet.", 13, color=MUTED).pack(pady=40)

    def on_type(self, value):
        self.ptype = "resourcepack" if value == "Resource Packs" else "shader"
        self.results = None
        self.render()

    def search_online(self):
        q = self.search.get().strip()
        if not q:
            self.results = None
            return self.render()
        inst = self.app.inst

        def work():
            items, notes = self.app.store.search_all(q, self.ptype, inst.mc, inst.loader, 10)
            self.app.ui(self.show_results, items, notes)
        self.app.bg(work)

    def show_results(self, items, notes):
        self.results = {"items": items, "notes": notes}
        self.render()

    def select(self, inst):
        self.app.cfg.set("selected_instance", inst.name)
        self.app.refresh_all_instances()

    def backup(self, inst):
        self.app.toast("Creating backup...")

        def work():
            out = B.backup_instance(inst)
            self.app.log(f"Backup created: {out.name}")
            self.app.ui(self.app.toast, f"✓ Backup saved: {out.name}", GREEN)
        self.app.bg(work)

    def delete(self, inst):
        if len(self.app.mgr.items) == 1:
            return self.app.toast("You need at least one instance.", AMBER)
        if messagebox.askyesno("Delete instance", f"Delete '{inst.name}' and all its files?"):
            self.app.mgr.delete(inst)
            if self.app.cfg.get("selected_instance") == inst.name:
                self.app.cfg.set("selected_instance", self.app.mgr.items[0].name)
            self.app.refresh_all_instances()

    def new_instance(self):
        def create(name, mc, loader, lver):
            inst = self.app.mgr.create(name, mc, loader, lver)
            self.app.cfg.set("selected_instance", inst.name)
            self.app.refresh_all_instances()
        NewInstanceDialog(self.app, create)

    def add_server(self):
        def save(d):
            if d["name"] and d["address"]:
                self.app.cfg.set("servers", self.app.cfg.get("servers") + [d])
                self.render()
        FormDialog(self.app, "Add Server", [("name", "Name", "entry"), ("address", "Address (host:port)", "entry")], save)

    def remove_server(self, server):
        self.app.cfg.set("servers", [s for s in self.app.cfg.get("servers") if s != server])
        self.render()

    def add_pack(self):
        path = filedialog.askopenfilename(title="Add resource pack", filetypes=[("Resource pack", "*.zip")])
        if path:
            self.folder().mkdir(parents=True, exist_ok=True)
            B.shutil.copy(path, self.folder())
            self.render()

    def delete_pack(self, p):
        if messagebox.askyesno("Delete", f"Delete {p.name}?"):
            (B.shutil.rmtree if p.is_dir() else Path.unlink)(p)
            self.render()


# ----------------------------------------------------------------------------
# Settings
# ----------------------------------------------------------------------------
class SettingsPage(Page):
    TAB_CARDS = {
        "General": None,                                   # everything (the six mockup cards first)
        "Performance": ["PERFORMANCE SETTINGS", "TRANSLATION"],
        "Minecraft": ["MINECRAFT SETTINGS", "TRANSLATION"],
        "Launcher": ["LAUNCHER SETTINGS"],
        "SS Agent": ["SS AGENT (AI)"],
        "Updates": ["LAUNCHER SETTINGS", "APP UPDATES & STORAGE", "SUPERSONIC MODS"],
        "Privacy": ["LAUNCHER SETTINGS"],
        "Advanced": ["DOWNLOAD SETTINGS", "CLOUD & SYNC", "TRANSLATION", "APP UPDATES & STORAGE", "SUPERSONIC MODS"]}

    def __init__(self, parent, app):
        super().__init__(parent, app)
        self.tab = "General"
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(0, weight=1)
        self.build()

    def build(self):
        for w in self.winfo_children():
            w.destroy()
        app, cfg = self.app, self.app.cfg
        main = ctk.CTkFrame(self, fg_color="transparent")
        main.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        main.grid_columnconfigure(0, weight=1)
        main.grid_rowconfigure(2, weight=1)
        head = ctk.CTkFrame(main, fg_color="transparent")
        head.grid(row=0, column=0, sticky="ew")
        titles = ctk.CTkFrame(head, fg_color="transparent")
        titles.pack(side="left")
        label(titles, "SETTINGS", 30, "bold").pack(anchor="w")
        titles.winfo_children()[0].configure(font=F(30, "bold", True))
        label(titles, "Customize your experience.", 13, color=MUTED).pack(anchor="w")
        button(head, "⟲  Reset to Default", self.reset, primary=False, width=170, height=38).pack(side="right")
        tabs = TabBar(main, list(self.TAB_CARDS), self.on_tab)
        tabs.grid(row=1, column=0, sticky="w", pady=(8, 6))
        tabs.select(self.tab, fire=False)
        scroll = ctk.CTkScrollableFrame(main, fg_color="transparent")
        scroll.grid(row=2, column=0, sticky="nsew")
        for c in range(3):
            scroll.grid_columnconfigure(c, weight=1, uniform="s")
        ram = dict(show=lambda v: f"{v} MB", conv=lambda s: int(s.split()[0]))
        sections = [
            ("GENERAL SETTINGS", [
                ("Language", "Choose your preferred language.", "menu", "language", ["English", "বাংলা", "Hindi", "Español"], {}),
                ("Theme", "Choose your preferred theme.", "menu", "theme", ["Dark (Default)", "Midnight"], {}),
                ("Start with Windows", "Launch Supersonic Client on system startup.", "switch", "start_with_windows", None, {}),
                ("Minimize to System Tray", "Close button will minimize the app to tray.", "switch", "minimize_to_tray", None, {}),
                ("Confirm Before Exit", "Show confirmation dialog when exiting.", "switch", "confirm_exit", None, {}),
                ("Play Intro Video", "Show the intro with the optimizing progress when the app opens.", "switch",
                 "intro_enabled", None, {}),
                ("Intro Sound", "Play the sound of the intro video.", "switch", "intro_sound", None, {})]),
            ("PERFORMANCE SETTINGS", [
                ("Performance Mode", "Optimize launcher performance.", "menu", "perf_mode",
                 ["Ultra (Recommended)", "Balanced", "Low"], {}),
                ("Game Priority", "High (default): the game gets CPU and disk time before background apps. Windows: works out of the box. Linux: needs a one-time permission, shown in the log.", "menu", "process_priority",
                 ["High", "Normal"], {}),
                ("RAM Allocation (Default)", "Set default RAM for new instances.", "menu", "ram_mb",
                 ["2048 MB", "4096 MB", "6144 MB", "8192 MB", "12288 MB", "16384 MB"], ram),
                ("Preload Assets", "Preload game assets in background.", "switch", "preload_assets", None, {}),
                ("Smart Memory Management", "Automatically clean memory when needed.", "switch", "smart_memory", None, {}),
                ("Optimize Launcher", "Apply advanced optimizations.", "switch", "optimize_launcher", None, {})]),
            ("MINECRAFT SETTINGS", [
                ("Default Java Version", "Select default Java runtime.", "menu", "java_version",
                 ["Auto (Recommended)", "Java 8", "Java 17", "Java 21"], {}),
                ("Minecraft Folder", "Change the .minecraft directory.", "button", "Open Folder",
                 lambda: B.open_path(B.MC_ROOT), {}),
                ("Automatically Install Java", "Install recommended Java if missing.", "switch", "auto_java", None, {}),
                ("Use Native Libraries", "Use native libraries for better performance.", "switch", "native_libs", None, {}),
                ("Launcher Visibility", "Keep launcher open while Minecraft is running.", "switch", "keep_launcher_open", None, {})]),
            ("LAUNCHER SETTINGS", [
                ("Check for Updates", "Automatically check for launcher updates.", "switch", "check_updates", None, {}),
                ("Download Updates", "Download updates in background.", "switch", "download_updates", None, {}),
                ("Beta Updates", "Receive beta updates and features.", "switch", "beta_updates", None, {}),
                ("Analytics", "Help improve Supersonic with anonymous data.", "switch", "analytics", None, {}),
                ("Crash Reports", "Automatically send crash reports.", "switch", "crash_reports", None, {})]),
            ("DOWNLOAD SETTINGS", [
                ("Download Speed Limit", "Limit download speed.", "menu", "download_limit", ["Unlimited", "10 MB/s", "5 MB/s"], {}),
                ("Max Connections", "Set maximum parallel downloads.", "menu", "max_connections",
                 ["4", "8", "16", "32"], dict(show=str, conv=int)),
                ("Metadata Sources", "Select mod download sources.", "button", "Configure", self.cf_key, {}),
                ("Verify Downloads", "Verify files after download.", "switch", "verify_downloads", None, {}),
                ("Delete Temp Files", "Automatically delete temporary files.", "menu", "delete_temp", ["Always", "Never"], {})]),
            ("CLOUD & SYNC", [
                ("Enable Cloud Sync", "Sync instances and settings.", "switch", "cloud_sync", None, {}),
                ("Sync Across Devices", "Keep data synced across devices.", "switch", "sync_devices", None, {}),
                ("Backup Instances", "Backup instances to cloud.", "button", "Manage", self.backup, {}),
                ("Restore from Backup", "Restore instances from cloud backup.", "button", "Restore", self.restore, {})]),
            ("TRANSLATION", [
                ("Graphics API", "Translate once, then use the cache.", "menu", "graphics_api",
                 B.graphics_options(sys.platform.startswith("win"), B.vulkan_supported()), dict(after=self.graphics_changed, width=160)),
                ("D3D12: Multi-threaded GL", "Experimental: may raise FPS. Turn off if the game crashes or glitches.", "switch", "d3d12_glthread", None, {}),
                ("Hydrogen", "OpenGL layer (Windows). Pick it in Graphics API; updates itself before the game starts.", "button", "Get / Update",
                 lambda: self.app.fetch_hydrogen(), {}),
                ("Window Animations", "Magic lamp when the launcher hides for the game, shatter when it closes.", "switch", "window_fx", None, {}),
                ("Vulkan: Skip Renderer Mods", "Auto = skip Sodium/Iris-type mods (safe). Off = load every mod (experimental, game may not start).", "menu", "vulkan_skip_mods",
                 ["Auto (safe)", "Off (load all)"], {}),
                ("Zink: Save SPIR-V", "Experimental: keep the SPIR-V that Zink generates in the Supersonic cache (uses some disk, for inspection and the future native backend).", "switch", "zink_capture_spirv", None, {}),
                ("Vulkan: GL Translation", "Experimental: route mods' direct OpenGL calls to the Vulkan translation layer.", "switch", "vulkan_gl_translation", None, {}),
                ("Translated Files", "Where translated files used by GPU/CPU while playing are kept.", "menu",
                 "translation_folder", list(B.TRANSLATION_FOLDERS), dict(width=160)),
                ("Translation Folder", "Open the folder with translated files.", "button", "Open Folder",
                 self.open_translation, {}),
                ("Translation Engine", "Download / repair the D3D12 engine files (Retry after a failed download).", "button",
                 "Download", self.download_engine, {}),
                ("Translated Cache", "Delete translated shader files (rebuilt automatically).", "button", "Clear",
                 self.clear_translation, {}),
                ("Shader Cache Limit", "Compiled shaders are saved per shader pack + settings (GB).", "menu",
                 "shader_cache_gb", ["1", "2", "4", "8", "16"], dict(show=str, conv=int, after=self.translation_changed))]),
            ("SS AGENT (AI)", [
                ("AI Provider", "OpenRouter or Google Gemini.", "menu", "ai_provider", list(AI.PROVIDERS),
                 dict(after=self.ai_changed)),
                ("API Key", "Paste the key of the selected provider.", "button", "Set key", self.ai_key, {}),
                ("Model", "Auto detects the best model, or pick one.", "button", "Choose", self.ai_models, {}),
                ("Token Limit", "Maximum length of one AI answer.", "menu", "ai_max_tokens",
                 [str(n) for n in AI.TOKEN_CHOICES], dict(show=str, conv=int, after=self.ai_changed)),
                ("Send Logs to AI", "Attach crash logs (user name removed) when you ask about errors.", "switch",
                 "ai_send_logs", None, {})]),
            ("APP UPDATES & STORAGE", [
                ("Auto Update", "Install a new Supersonic Client release from GitHub automatically (Windows: .exe, Linux: AppImage, .deb or .rpm).",
                 "switch", "auto_update", None, {}),
                ("Check for Update", "Look for a new release now.", "button", "Check Now",
                 lambda: self.app.check_for_update(manual=True), {}),
                ("Shared Mod Library", "Mods are stored once in a shared library; instances use file links instead of copies.",
                 "switch", "shared_library", None, {}),
                ("Saved Disk Space", "How much space the file links save right now.", "button", "Show",
                 lambda: self.app.show_library_savings(), {})]),
            ("SUPERSONIC MODS", [
                ("Auto Install Mods", "Install mods from the Supersonic mods repo for supported versions.", "switch",
                 "auto_custom_mods", None, {}),
                ("Check for New Mods", "New mods are also checked every time the app starts.", "button",
                 "Check Now", lambda: self.app.sync_custom_mods(manual=True), {}),
                ("Mods Repository", "Open the GitHub repository with the mods.", "button", "Open",
                 lambda: webbrowser.open(f"https://github.com/{self.app.custom_mods.repo}"), {})]),
        ]
        cfg = self.app.cfg
        cfg.data["graphics_api"] = B.graphics_current(cfg.get("renderer"), cfg.get("translation_mode"),
                                                      sys.platform.startswith("win"))
        wanted = self.TAB_CARDS[self.tab]
        if wanted:
            sections = [sec for sec in sections if sec[0] in wanted]
        for i, (title, rows) in enumerate(sections):
            c = card(scroll)
            c.grid(row=i // 3, column=i % 3, sticky="nsew", padx=5, pady=5)
            label(c, title, 12, "bold").pack(anchor="w", padx=16, pady=(14, 4))
            for r in rows:
                self.row(c, *r)
            if title == "CLOUD & SYNC":
                used = B.dir_size(B.BACKUP_DIR) / 1e9 if B.BACKUP_DIR.exists() else 0
                line = ctk.CTkFrame(c, fg_color="transparent")
                line.pack(fill="x", padx=16, pady=(8, 2))
                label(line, "Backup Storage Used", 11, color=TXT).pack(side="left")
                label(line, f"{used:.1f} GB / 10 GB", 11, color=MUTED).pack(side="right")
                bar = ctk.CTkProgressBar(c, height=6, progress_color=BLUE, fg_color=BORDER)
                bar.set(min(used / 10, 1))
                bar.pack(fill="x", padx=16, pady=(0, 14))
            if title == "TRANSLATION":
                self.tr_status = label(c, self.translation_text(), 10, color=MUTED, anchor="w", justify="left",
                                       wraplength=290)
                self.tr_status.pack(anchor="w", padx=16, pady=(2, 12))
            elif title == "SS AGENT (AI)":
                self.ai_status = label(c, self.ai_text(), 10, color=MUTED, anchor="w", justify="left", wraplength=290)
                self.ai_status.pack(anchor="w", padx=16, pady=(2, 12))
            elif title == "SUPERSONIC MODS":
                self.mods_status = label(c, self.mods_text(), 10, color=MUTED, anchor="w", justify="left",
                                         wraplength=290)
                self.mods_status.pack(anchor="w", padx=16, pady=(2, 12))
        self.build_side()

    def graphics_changed(self, *_):
        cfg = self.app.cfg
        renderer, mode = B.graphics_apply(str(cfg.get("graphics_api")))
        cfg.set("renderer", renderer)
        cfg.set("translation_mode", mode)
        self.translation_changed(*_)

    def row(self, parent, title, desc, kind, key, values, opts):
        cfg = self.app.cfg
        r = ctk.CTkFrame(parent, fg_color="transparent")
        r.pack(fill="x", padx=16, pady=6)
        left = ctk.CTkFrame(r, fg_color="transparent")
        left.pack(side="left", fill="x", expand=True)
        head = label(left, title, 12, "bold", anchor="w")
        head.pack(anchor="w")
        if title == "Hydrogen":
            head.configure(font=ctk.CTkFont(family=UA.script_family(self), size=17, weight="bold"))
            UA.shimmer(head)
        label(left, desc, 10, color=MUTED, anchor="w", justify="left", wraplength=150).pack(anchor="w")
        if kind == "menu":
            show, conv = opts.get("show", str), opts.get("conv", str)
            var = ctk.StringVar(value=show(cfg.get(key)))
            after = opts.get("after")

            def changed(v, key=key, conv=conv, after=after):
                cfg.set(key, conv(v))
                if after:
                    after()
            menu(r, values, var, changed, opts.get("width", 120)).pack(side="right")
        elif kind == "switch":
            var = ctk.BooleanVar(value=bool(cfg.get(key)))
            ctk.CTkSwitch(r, text="", width=44, variable=var, progress_color=BLUE,
                          command=lambda: cfg.set(key, var.get())).pack(side="right")
        else:
            button(r, key, values, primary=False, width=90, height=28, font=F(12)).pack(side="right")

    def on_tab(self, tab):
        self.tab = tab
        self.build()

    # -- SS Agent helpers --
    def ai_text(self):
        ai = self.app.ss_agent.ai
        key = "key set ✓" if ai.ready() else "NO KEY - add one with 'Set key'"
        return f"{ai.provider}: {key}\nModel: {ai.current_model_text()}\nAnswer limit: {ai.max_tokens()} tokens"

    def ai_changed(self):
        try:
            self.ai_status.configure(text=self.ai_text())
        except Exception:
            pass
        self.app.refresh_agent_status()

    def ai_key(self):
        ai = self.app.ss_agent.ai
        name = "ai_openrouter_key" if ai.provider == AI.OPENROUTER else "ai_gemini_key"
        site = "openrouter.ai/keys" if ai.provider == AI.OPENROUTER else "aistudio.google.com/apikey"

        def save(d):
            self.app.cfg.set(name, d["key"])
            self.app.ss_agent.ai._models.pop(ai.provider, None)
            self.ai_changed()
            self.app.toast(f"✓ {ai.provider} key saved", GREEN)
        FormDialog(self.app, f"{ai.provider} API key", [("key", f"API key (get one at {site})", "entry",
                                                         self.app.cfg.get(name))], save)

    def ai_models(self):
        ModelPicker(self.app, self.ai_changed)

    # -- translation / mods helpers --
    def translation_text(self):
        tr = self.app.launcher.translation
        folder = "hidden" if tr.hidden else "visible"
        try:
            st = self.app.launcher.shader_cache().stats()
            cache = f"\nShader cache: {st['profiles']} profile(s), {st['bytes'] / 1048576:.0f} MB"
        except Exception:                                    # noqa: BLE001
            cache = ""
        return f"{tr.describe()}\nTranslated files folder: {folder}{cache}"

    def translation_changed(self):
        self.app.launcher.translation.reset_state()      # a new choice clears an automatic OpenGL fallback
        self.refresh_status()

    def open_translation(self):
        tr = self.app.launcher.translation
        tr._prepare_root()
        tr._write_readme()
        for sub in ("engine", "cache"):
            (tr.root / sub).mkdir(exist_ok=True)
        B.open_path(tr.root)
        if tr.supported() and tr.engine_missing() and not tr.engine_failure():
            self.app.warm_translation()

    def download_engine(self):
        tr = self.app.launcher.translation
        if not tr.supported():
            return self.app.toast("D3D12 translation is Windows only.", AMBER)
        self.app.toast("Downloading translation engine...")

        def work():
            tr.reset_state()
            tr._prepare_root()
            tr._write_readme()
            missing = tr.ensure_engine(lambda s: self.app.ui(self.app.toast, s), force=True)
            self.app.log("Translation engine ready" if not missing else f"Translation engine failed: {tr.engine_failure()}")
            self.app.ui(self.app.toast, "✓ Translation engine ready" if not missing else
                        f"Engine download failed: {(tr.engine_failure() or {}).get('reason', 'unknown')[:120]}",
                        GREEN if not missing else RED)
            self.app.ui(self.refresh_status)
        self.app.bg(work)

    def clear_translation(self):
        freed = self.app.launcher.translation.clear()
        self.app.log(f"Cleared {freed / 1e6:.0f} MB of translated files")
        self.app.toast(f"✓ Cleared {freed / 1e6:.0f} MB of translated files", GREEN)

    def mods_text(self):
        info = self.app.custom_mods.info()
        when = time.strftime("%d %b %H:%M", time.localtime(info["checked"])) if info["checked"] else "never"
        return f"{info['files']} mods in repo · {info['installed']} installed · last check: {when}"

    def refresh_status(self):
        try:
            self.tr_status.configure(text=self.translation_text())
            self.mods_status.configure(text=self.mods_text())
        except Exception:
            pass

    def build_side(self):
        side = ctk.CTkFrame(self, fg_color="transparent", width=300)
        side.grid(row=0, column=1, sticky="ns")
        sysbox = card(side, width=300)
        sysbox.pack(fill="x")
        label(sysbox, "SYSTEM OVERVIEW", 12, "bold").pack(anchor="w", padx=14, pady=(12, 6))
        self.sys_labels = {}
        for key, icon in (("OS", "os"), ("CPU", "cpu"), ("RAM", "ram"), ("GPU", "gpu"), ("Storage", "disk")):
            r = ctk.CTkFrame(sysbox, fg_color="transparent")
            r.pack(fill="x", padx=14, pady=5)
            label(r, "", image=icon_img(icon, 22, "#3B82F6")).pack(side="left", padx=(0, 12))
            label(r, key, 12).pack(side="left")
            v = label(r, "...", 11, color=MUTED, wraplength=150, anchor="e", justify="right")
            v.pack(side="right")
            self.sys_labels[key] = v
        button(sysbox, "〰  Run Diagnostics", self.app.run_diagnostics, primary=False, height=40,
               text_color=CYAN).pack(fill="x", padx=14, pady=12)
        quick = card(side, width=300)
        quick.pack(fill="x", pady=8)
        label(quick, "AGENT (AI) QUICK ACTIONS", 12, "bold").pack(anchor="w", padx=14, pady=(12, 6))
        for title, sub, act, icon, fg, bg in (
                ("Auto Fix Errors", "Detect and fix issues.", "scan", "gear", "#60A5FA", "#12264D"),
                ("Optimize Performance", "Improve FPS & stability.", "essentials", "bolt", "#4ADE80", "#0F2E1E"),
                ("Clean Junk Files", "Free up storage space.", "clean", "trash", "#FBBF24", "#33260C"),
                ("Reset Configurations", "Reset settings to optimal.", "reset", "refresh", "#F472B6", "#33142B")):
            row = ctk.CTkFrame(quick, fg_color=CARD2, corner_radius=10, height=54)
            row.pack(fill="x", padx=12, pady=3)
            row.pack_propagate(False)
            ic = label(row, "", image=badge_icon(icon, fg, bg, 36))
            ic.pack(side="left", padx=(8, 10))
            col = ctk.CTkFrame(row, fg_color="transparent")
            col.pack(side="left")
            t1 = label(col, title, 12, "bold", anchor="w")
            t1.pack(anchor="w")
            t2 = label(col, sub, 10, color=MUTED, anchor="w")
            t2.pack(anchor="w")
            chev = label(row, "", image=icon_img("chevron", 14, MUTED))
            chev.pack(side="right", padx=12)
            for w in (row, ic, col, t1, t2, chev):
                w.bind("<Button-1>", lambda e, a=act: self.quick(a))
        ctk.CTkButton(quick, text="  Open Agent (AI)", image=robot_img(26), compound="left", height=44,
                      fg_color="#0E1F45", hover_color="#12295A", border_width=1, border_color=BLUE, text_color=CYAN,
                      font=F(14, "bold"), command=lambda: self.app.show("Agent (AI)")).pack(fill="x", padx=12, pady=10)
        about = card(side, width=300)
        about.pack(fill="x")
        label(about, "ABOUT", 12, "bold").pack(anchor="w", padx=14, pady=(12, 4))
        label(about, "Supersonic Client", 13, "bold").pack(anchor="w", padx=14)
        label(about, "The next generation Minecraft launcher.", 11, color=MUTED).pack(anchor="w", padx=14, pady=(0, 70))
        label(about, "", image=ctk.CTkImage(make_logo(256), size=(120, 120))).place(relx=1, x=-14, rely=1, y=-6, anchor="se")

    def on_show(self):
        if self.sys_labels["OS"].cget("text") == "...":
            def work():
                info = B.system_info()
                self.app.ui(lambda: [self.sys_labels[k].configure(text=v) for k, v in info.items()])
            self.app.bg(work)

    def quick(self, action):
        if action == "clean":
            freed = B.clean_cache()
            for log in self.app.inst.dir.glob("logs/*.gz"):
                freed += log.stat().st_size
                log.unlink(missing_ok=True)
            self.app.log(f"Cleaned {freed / 1e6:.0f} MB of cached downloads and old logs")
            self.app.toast(f"✓ Freed {freed / 1e6:.0f} MB", GREEN)
        elif action == "reset":
            self.reset()
        else:
            self.app.run_action(action)

    def reset(self):
        if messagebox.askyesno("Reset", "Reset all settings to default?"):
            self.app.cfg.reset()
            self.build()
            self.on_show()

    def cf_key(self):
        FormDialog(self.app, "CurseForge API key", [("key", "API key (console.curseforge.com)", "entry",
                                                     self.app.cfg.get("curseforge_key"))],
                   lambda d: self.app.cfg.set("curseforge_key", d["key"]))

    def backup(self):
        inst = self.app.inst
        self.app.toast("Creating backup...")
        self.app.bg(lambda: self.app.ui(self.app.toast, f"✓ Saved {B.backup_instance(inst).name}", GREEN))

    def restore(self):
        B.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        path = filedialog.askopenfilename(initialdir=str(B.BACKUP_DIR), filetypes=[("Backup", "*.zip")])
        if path:
            inst = B.restore_backup(path, self.app.mgr)
            self.app.log(f"Restored instance {inst.name}")
            self.app.refresh_all_instances()


# ----------------------------------------------------------------------------
# Agent page
# ----------------------------------------------------------------------------
class AgentPage(Page):
    def __init__(self, parent, app):
        super().__init__(parent, app)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(1, weight=1)
        label(self, "AGENT (AI)", 30, "bold").grid(row=0, column=0, sticky="w")
        self.winfo_children()[0].configure(font=F(30, "bold", True))
        AgentPanel(self, app, big=True).grid(row=1, column=0, sticky="nsew", pady=10)


# ----------------------------------------------------------------------------
# Application shell
# ----------------------------------------------------------------------------
NAV = [("Dashboard", "home"), ("Modpacks", "cube"), ("Addons", "puzzle"), ("Instances", "cube"), ("Servers", "servers"),
       ("Resource Packs", "image"), ("Worlds", "worlds"), ("Settings", "gear"), ("Agent (AI)", "robot")]
BADGES = {"Addons": ("NEW", PURPLE), "Agent (AI)": ("AI", GREEN)}


# ----------------------------------------------------------------------------
# Content manager UI: mods, resource packs, shaders, data packs, worlds - one window
# ----------------------------------------------------------------------------
LOADER_LATEST = "Latest (recommended)"
KIND_ICONS = {"mod": "🧩", "resourcepack": "🖼", "shader": "✨", "datapack": "📦", "world": "🌍"}
ISSUE_COLORS = {"error": RED, "warn": AMBER, "ok": GREEN}


class Dialog(ctk.CTkToplevel):
    """Small modal-ish window base: dark panel, transient to the app."""

    def __init__(self, app, title, size):
        super().__init__(app)
        self.app = app
        self.title(title)
        self.configure(fg_color=PANEL)
        self.geometry(size)
        self.transient(app)
        self.after(120, self._grab)

    def _grab(self):
        try:
            self.grab_set()
        except Exception:                 # noqa: BLE001 - window may already be closed
            pass


class ModelPicker(Dialog):
    """Choose the AI model: 'Auto' (best available) or one entry of the provider's model list."""

    def __init__(self, app, on_done):
        super().__init__(app, "SS Agent - choose model", "620x640")
        self.on_done, self.models, self.ai = on_done, [], app.ss_agent.ai
        label(self, f"{self.ai.provider} models", 18, "bold").pack(anchor="w", padx=20, pady=(16, 0))
        self.info = label(self, "Loading model list...", 12, color=MUTED)
        self.info.pack(anchor="w", padx=20)
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=20, pady=8)
        self.search = ctk.CTkEntry(bar, placeholder_text="Search models...", height=34)
        self.search.pack(side="left", fill="x", expand=True)
        self.search.bind("<KeyRelease>", lambda e: self.render())
        button(bar, "⟳ Refresh", lambda: self.load(True), primary=False, width=90, height=34).pack(side="left", padx=(8, 0))
        self.host = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self.host.pack(fill="both", expand=True, padx=14, pady=(0, 12))
        self.load()

    def load(self, refresh=False):
        self.info.configure(text="Loading model list...", text_color=MUTED)

        def work():
            try:
                models = self.ai.models(refresh=refresh)
                err = ""
            except AI.AIError as exc:
                models, err = [], str(exc)
            self.app.ui(self.loaded, models, err)
        self.app.bg(work)

    def loaded(self, models, err):
        if not self.winfo_exists():
            return
        self.models = sorted(models, key=lambda m: (not m["free"], m["id"]))
        self.info.configure(text=err or f"{len(models)} models • pick one or keep Auto", text_color=RED if err else MUTED)
        self.render()

    def render(self):
        for w in self.host.winfo_children():
            w.destroy()
        q = self.search.get().strip().lower()
        current = self.ai.model_setting()
        rows = [("Auto", "Auto (recommended) - detects the best available model", "")] + [
            (m["id"], m["name"], ("FREE  " if m["free"] else "") + (f"{m['ctx'] // 1000}K ctx" if m["ctx"] else ""))
            for m in self.models if not q or q in m["id"].lower() or q in m["name"].lower()]
        for mid, name, note in rows[:120]:
            r = card(self.host, corner_radius=8, border_color=CYAN if mid == current else BORDER)
            r.pack(fill="x", pady=2)
            col = ctk.CTkFrame(r, fg_color="transparent")
            col.pack(side="left", fill="x", expand=True, padx=10, pady=6)
            label(col, name[:64], 12, "bold", anchor="w").pack(anchor="w")
            label(col, (mid + "  " + note).strip()[:80], 10, color=MUTED, anchor="w").pack(anchor="w")
            button(r, "✓ In use" if mid == current else "Use", lambda m=mid: self.pick(m), primary=mid != current,
                   width=80, height=28, font=F(11, "bold")).pack(side="right", padx=10)
        if len(rows) > 120:
            label(self.host, f"{len(rows) - 120} more - use the search box.", 11, color=MUTED).pack(pady=8)

    def pick(self, model):
        self.app.cfg.set("ai_model", model)
        self.on_done()
        self.render()


class VersionPicker(Dialog):
    """Pick ONE exact build of a mod / pack / shader from Modrinth or CurseForge and install it."""

    def __init__(self, app, inst, item, on_pick):
        super().__init__(app, f"Versions - {item['title']}", "760x560")
        self.inst, self.item, self.on_pick, self.token = inst, item, on_pick, 0
        label(self, item["title"], 18, "bold").pack(anchor="w", padx=20, pady=(16, 0))
        label(self, f"Your instance: Minecraft {inst.mc} - {inst.loader.title()}", 12, color=MUTED).pack(anchor="w", padx=20)
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=20, pady=8)
        self.any_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(bar, text="Show builds for every Minecraft version", variable=self.any_var,
                        command=self.load, font=F(12)).pack(side="left")
        self.info = label(self, "Loading versions...", 12, color=MUTED)
        self.info.pack(anchor="w", padx=20)
        self.host = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self.host.pack(fill="both", expand=True, padx=14, pady=8)
        self.load()

    def load(self):
        self.token += 1
        tok = self.token
        self.info.configure(text="Loading versions...", text_color=MUTED)
        any_mc = self.any_var.get()

        def work():
            try:
                versions = self.app.store.versions(self.item, self.inst, any_mc)
                self.app.ui(self.show, tok, versions, None)
            except Exception as exc:        # noqa: BLE001
                self.app.ui(self.show, tok, [], exc)
        self.app.bg(work)

    def show(self, tok, versions, error):
        if tok != self.token or not self.winfo_exists():
            return
        for w in self.host.winfo_children():
            w.destroy()
        if error:
            return self.info.configure(text=f"Could not load versions: {error}", text_color=RED)
        self.info.configure(text=f"{len(versions)} builds" if versions else
                            "No build for this Minecraft version/loader. Tick the box above to see all builds.",
                            text_color=MUTED if versions else AMBER)
        for v in versions[:120]:
            row = card(self.host, height=54, corner_radius=8)
            row.pack(fill="x", pady=3)
            col = {"release": GREEN, "beta": AMBER, "alpha": RED}.get(v["type"], MUTED)
            label(row, v["type"].upper()[:1], 12, "bold", "white", fg_color=col, corner_radius=6, width=26,
                  height=26).pack(side="left", padx=(10, 8), pady=12)
            txt = ctk.CTkFrame(row, fg_color="transparent")
            txt.pack(side="left", fill="x", expand=True)
            label(txt, str(v["number"])[:48], 13, "bold", anchor="w").pack(anchor="w")
            mcs = v["mc"]
            mc_text = ", ".join(mcs[:4]) + (f" +{len(mcs) - 4}" if len(mcs) > 4 else "")
            label(txt, f"MC {mc_text or '?'}  -  {', '.join(v['loaders']) or 'any loader'}  -  {str(v['date'])[:10]}",
                  11, color=MUTED, anchor="w").pack(anchor="w")
            ok = self.inst.mc in mcs
            button(row, "Install" if ok else "Install anyway", lambda v=v: self.pick(v), primary=ok, width=110,
                   height=30, font=F(12, "bold")).pack(side="right", padx=10)

    def pick(self, version):
        self.destroy()
        self.on_pick(version)


class PackVersionPicker(Dialog):
    """Every build of a modpack (any Minecraft version / loader); pick one and install exactly that build."""

    def __init__(self, app, pack):
        super().__init__(app, f"Versions - {pack['title']}", "780x600")
        self.pack, self.all, self.token = pack, [], 0
        label(self, pack["title"], 18, "bold").pack(anchor="w", padx=20, pady=(16, 0))
        label(self, f"{pack['source'].title()} - each build creates its own instance", 12, color=MUTED).pack(
            anchor="w", padx=20)
        bar = ctk.CTkFrame(self, fg_color="transparent")
        bar.pack(fill="x", padx=20, pady=8)
        label(bar, "Minecraft version:", 12, color=MUTED).pack(side="left", padx=(0, 8))
        self.mc_var = ctk.StringVar(value="All")
        self.mc_menu = menu(bar, ["All"], self.mc_var, lambda v: self.render(), 150)
        self.mc_menu.pack(side="left")
        self.info = label(self, "Loading versions...", 12, color=MUTED)
        self.info.pack(anchor="w", padx=20)
        self.host = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self.host.pack(fill="both", expand=True, padx=14, pady=8)
        self.app.bg(self.load)

    def load(self):
        try:
            versions = self.app.store.versions(self.pack, None, True)        # no filter: every build
            self.app.ui(self.loaded, versions, None)
        except Exception as exc:                                             # noqa: BLE001
            self.app.ui(self.loaded, [], exc)

    def loaded(self, versions, error):
        if not self.winfo_exists():
            return
        if error:
            return self.info.configure(text=f"Could not load versions: {error}", text_color=RED)
        self.all = versions
        mcs = sorted({m for v in versions for m in v["mc"]}, key=B.mc_parts, reverse=True)
        self.mc_menu.configure(values=["All"] + mcs)
        flt = self.app.pack_filter.get("mc")
        self.mc_var.set(flt if flt in mcs else "All")
        self.render()

    def render(self):
        for w in self.host.winfo_children():
            w.destroy()
        want = self.mc_var.get()
        rows = [v for v in self.all if want == "All" or want in v["mc"]]
        self.info.configure(text=f"{len(rows)} builds" if rows else "No build for this Minecraft version.",
                            text_color=MUTED if rows else AMBER)
        for v in rows[:150]:
            row = card(self.host, height=54, corner_radius=8)
            row.pack(fill="x", pady=3)
            col = {"release": GREEN, "beta": AMBER, "alpha": RED}.get(v["type"], MUTED)
            label(row, v["type"].upper()[:1], 12, "bold", "white", fg_color=col, corner_radius=6, width=26,
                  height=26).pack(side="left", padx=(10, 8), pady=12)
            txt = ctk.CTkFrame(row, fg_color="transparent")
            txt.pack(side="left", fill="x", expand=True)
            label(txt, str(v["number"])[:50], 13, "bold", anchor="w").pack(anchor="w")
            mcs = v["mc"]
            mc_text = ", ".join(mcs[:4]) + (f" +{len(mcs) - 4}" if len(mcs) > 4 else "")
            label(txt, f"MC {mc_text or '?'}  -  {', '.join(v['loaders']) or 'any loader'}  -  {str(v['date'])[:10]}",
                  11, color=MUTED, anchor="w").pack(anchor="w")
            button(row, "Install", lambda v=v: self.pick(v), width=100, height=30, font=F(12, "bold")).pack(
                side="right", padx=10)

    def pick(self, version):
        self.destroy()
        self.app.install_pack(self.pack, version=version)


class InstanceVersionDialog(Dialog):
    """Change the loader version of an existing instance (any exact version, or back to the newest)."""

    def __init__(self, app, inst, on_done=None):
        super().__init__(app, "Loader version", "420x330")
        self.inst, self.on_done = inst, on_done
        label(self, inst.name, 18, "bold").pack(anchor="w", padx=20, pady=(16, 0))
        label(self, f"Minecraft {inst.mc} - {inst.loader.title()}", 12, color=MUTED).pack(anchor="w", padx=20)
        label(self, "Loader version", 12, color=MUTED).pack(anchor="w", padx=20, pady=(16, 2))
        self.var = ctk.StringVar(value=inst.loader_version or LOADER_LATEST)
        self.combo = ctk.CTkComboBox(self, variable=self.var, values=[LOADER_LATEST], height=34)
        self.combo.pack(fill="x", padx=20)
        self.note = label(self, "You can also type any version by hand.", 11, color=MUTED, wraplength=370, justify="left")
        self.note.pack(anchor="w", padx=20, pady=6)
        button(self, "Apply", self.apply).pack(fill="x", padx=20, pady=(12, 4))
        self.app.bg(self.load)

    def load(self):
        try:
            versions = B.loader_versions(self.inst.loader, self.inst.mc)
            self.app.ui(self.fill, versions)
        except Exception as exc:        # noqa: BLE001
            self.app.ui(self.note.configure, {"text": f"Offline - could not list versions ({exc}). Type one by hand."})

    def fill(self, versions):
        if self.winfo_exists():
            self.combo.configure(values=[LOADER_LATEST] + versions[:80])

    def apply(self):
        chosen = self.var.get().strip()
        new = "" if chosen in ("", LOADER_LATEST) else chosen
        if new != self.inst.loader_version:
            self.app.launcher.invalidate(self.inst)
            self.inst.loader_version = new
            self.app.mgr.save()
            self.app.log(f"{self.inst.name}: loader version set to {new or 'latest'}")
            self.app.warm_instance()
        self.destroy()
        if self.on_done:
            self.on_done()


class NewInstanceDialog(Dialog):
    """Name + ANY Minecraft version + loader + exact loader version."""

    def __init__(self, app, on_create):
        super().__init__(app, "New Instance", "430x520")
        self.on_create, self.token = on_create, 0
        label(self, "Name", 12, color=MUTED).pack(anchor="w", padx=20, pady=(16, 2))
        self.name = ctk.CTkEntry(self, height=34)
        self.name.insert(0, "My Instance")
        self.name.pack(fill="x", padx=20)
        label(self, "Minecraft version (pick or type any)", 12, color=MUTED).pack(anchor="w", padx=20, pady=(14, 2))
        self.mc = ctk.StringVar(value=MC_DEFAULT)
        self.mc_box = ctk.CTkComboBox(self, variable=self.mc, values=MC_VERSIONS, height=34, command=lambda v: self.reload())
        self.mc_box.pack(fill="x", padx=20)
        self.mc_box.bind("<FocusOut>", lambda e: self.reload())
        label(self, "Mod loader", 12, color=MUTED).pack(anchor="w", padx=20, pady=(14, 2))
        self.loader = ctk.StringVar(value="fabric")
        menu(self, ["fabric", "forge", "quilt", "neoforge", "vanilla"], self.loader, lambda v: self.reload(), width=370).pack(
            fill="x", padx=20)
        label(self, "Loader version (pick or type any)", 12, color=MUTED).pack(anchor="w", padx=20, pady=(14, 2))
        self.lver = ctk.StringVar(value=LOADER_LATEST)
        self.lver_box = ctk.CTkComboBox(self, variable=self.lver, values=[LOADER_LATEST], height=34)
        self.lver_box.pack(fill="x", padx=20)
        self.note = label(self, "", 11, color=MUTED, wraplength=380, justify="left")
        self.note.pack(anchor="w", padx=20, pady=6)
        button(self, "Create", self.create).pack(fill="x", padx=20, pady=14)
        self.app.bg(self.load_minecraft)
        self.reload()

    def load_minecraft(self):
        try:
            ids = B.minecraft_versions()
            self.app.ui(lambda: self.winfo_exists() and self.mc_box.configure(values=ids[:150]))
        except Exception:               # noqa: BLE001 - keep the built-in list offline
            pass

    def reload(self):
        self.token += 1
        tok, loader, mc = self.token, self.loader.get(), self.mc.get().strip()
        self.lver.set(LOADER_LATEST)
        if loader == "vanilla" or not mc:
            self.lver_box.configure(values=[LOADER_LATEST], state="disabled" if loader == "vanilla" else "normal")
            return
        self.lver_box.configure(state="normal")
        self.note.configure(text="Loading loader versions...")

        def work():
            try:
                versions = B.loader_versions(loader, mc)
                msg = "" if versions else f"No {loader.title()} build exists for Minecraft {mc}."
            except Exception as exc:    # noqa: BLE001
                versions, msg = [], f"Could not list versions ({exc}). Latest will be used."
            self.app.ui(self.fill, tok, versions, msg)
        self.app.bg(work)

    def fill(self, tok, versions, msg):
        if tok == self.token and self.winfo_exists():
            self.lver_box.configure(values=[LOADER_LATEST] + versions[:80])
            self.note.configure(text=msg or f"{len(versions)} {self.loader.get().title()} versions available.")

    def create(self):
        name, mc, loader = self.name.get().strip(), self.mc.get().strip(), self.loader.get()
        lver = self.lver.get().strip()
        lver = "" if lver in ("", LOADER_LATEST) or loader == "vanilla" else lver
        if not name or not mc:
            return
        self.destroy()
        self.on_create(name, mc, loader, lver)


class ContentWindow(Dialog):
    """Everything inside one instance: Mods / Resource Packs / Shaders / Data Packs / Worlds."""

    TABS = [("Mods", "mod"), ("Resource Packs", "resourcepack"), ("Shaders", "shader"),
            ("Data Packs", "datapack"), ("Worlds", "world")]

    def __init__(self, app, inst, kind="mod"):
        super().__init__(app, f"Manage - {inst.name}", "1020x740")
        self.inst, self.kind, self.world = inst, kind, None
        self.cm = app.content
        self.updates, self.results, self.token, self.items = {}, None, 0, []
        self.minsize(900, 600)
        head = ctk.CTkFrame(self, fg_color="transparent")
        head.pack(fill="x", padx=20, pady=(14, 4))
        titles = ctk.CTkFrame(head, fg_color="transparent")
        titles.pack(side="left")
        label(titles, inst.name, 22, "bold", anchor="w").pack(anchor="w")
        self.sub = label(titles, "", 12, color=MUTED, anchor="w")
        self.sub.pack(anchor="w")
        button(head, "Loader version", lambda: InstanceVersionDialog(app, inst, self.update_sub), primary=False,
               width=130, height=34).pack(side="right")
        self.tabs = TabBar(self, [t for t, _ in self.TABS], self.on_tab)
        self.tabs.pack(fill="x", padx=14)
        self.tabs.select(next(t for t, k in self.TABS if k == kind), fire=False)
        self.bar = ctk.CTkFrame(self, fg_color="transparent")
        self.bar.pack(fill="x", padx=20, pady=(6, 2))
        self.build_bar()
        self.search_row = ctk.CTkFrame(self, fg_color="transparent")
        self.query = ctk.CTkEntry(self.search_row, placeholder_text="Search Modrinth + CurseForge... (Enter)", height=34)
        self.query.pack(side="left", fill="x", expand=True)
        self.query.bind("<Return>", lambda e: self.search_online())
        self.any_var = ctk.BooleanVar(value=False)
        ctk.CTkCheckBox(self.search_row, text="Any Minecraft version", variable=self.any_var, font=F(12)).pack(
            side="left", padx=10)
        button(self.search_row, "Search", self.search_online, width=90, height=34).pack(side="left")
        self.host = ctk.CTkScrollableFrame(self, fg_color="transparent")
        self.host.pack(fill="both", expand=True, padx=14, pady=6)
        self.status = label(self, "", 12, color=MUTED, anchor="w")
        self.status.pack(fill="x", padx=20, pady=(0, 10))
        self.update_sub()
        self.reload()

    # -- header / toolbar ---------------------------------------------------------
    def update_sub(self):
        lv = self.app.launcher.loader_in_use(self.inst)
        loader = self.inst.loader.title() + (f" {lv}" if lv else "")
        self.sub.configure(text=f"Minecraft {self.inst.mc}  -  {loader}")

    def build_bar(self):
        for w in self.bar.winfo_children():
            w.destroy()
        kind = self.kind
        button(self.bar, "＋ Import", self.pick_files, width=100, height=32).pack(side="left")
        if kind in ("world", "resourcepack", "shader", "datapack"):
            button(self.bar, "Import folder", self.pick_folder, primary=False, width=120, height=32).pack(side="left", padx=6)
        button(self.bar, "🔍 Find online", self.toggle_online, primary=False, width=130, height=32).pack(side="left", padx=(0, 6))
        button(self.bar, "Open folder", lambda: self.cm.open_folder(self.inst, kind, self.world), primary=False,
               width=110, height=32).pack(side="left")
        if kind != "world":
            self.upd_btn = button(self.bar, "Check updates", self.check_updates, primary=False, width=130, height=32)
            self.upd_btn.pack(side="left", padx=6)
        if kind == "mod":
            button(self.bar, "🛠 Fix problems", self.fix, primary=False, width=130, height=32).pack(side="left")
        if kind == "datapack":
            worlds = [w.name for w in self.cm.worlds(self.inst)] or ["(no worlds)"]
            self.world = self.world if self.world in worlds else worlds[0]
            self.world = None if self.world == "(no worlds)" else self.world
            var = ctk.StringVar(value=self.world or worlds[0])
            menu(self.bar, worlds, var, self.on_world, width=190).pack(side="right")
            label(self.bar, "World:", 12, color=MUTED).pack(side="right", padx=6)

    def on_tab(self, text):
        self.kind = dict(self.TABS)[text]
        self.results, self.updates = None, {}
        self.search_row.pack_forget()
        self.world = None
        self.build_bar()
        self.reload()

    def on_world(self, name):
        self.world = name
        self.reload()

    def toggle_online(self):
        if self.search_row.winfo_ismapped():
            self.search_row.pack_forget()
            self.results = None
            self.render()
        else:
            self.search_row.pack(fill="x", padx=20, pady=4, before=self.host)
            self.query.focus_set()

    # -- data ---------------------------------------------------------------------
    def set_status(self, text, color=MUTED):
        if self.winfo_exists():
            self.status.configure(text=text, text_color=color)

    def reload(self):
        self.token += 1
        tok = self.token
        self.set_status("Loading...")

        def work():
            try:
                items = self.cm.list(self.inst, self.kind, self.world)
            except Exception as exc:    # noqa: BLE001
                self.app.ui(self.set_status, f"Could not read folder: {exc}", RED)
                return
            self.app.ui(self.loaded, tok, items)
        self.app.bg(work)

    def loaded(self, tok, items):
        if tok != self.token or not self.winfo_exists():
            return
        self.items = items
        self.render()

    def render(self):
        if not self.winfo_exists():
            return
        for w in self.host.winfo_children():
            w.destroy()
        if self.results is not None:
            label(self.host, "Online results", 13, "bold", CYAN, anchor="w").pack(anchor="w", pady=(0, 2))
            for item in self.results["items"]:
                self.online_row(item)
            if self.results["notes"]:
                label(self.host, "\n".join(self.results["notes"]), 11, color=AMBER, wraplength=860,
                      justify="left").pack(anchor="w", pady=4)
            label(self.host, "Installed", 13, "bold", CYAN, anchor="w").pack(anchor="w", pady=(12, 2))
        for item in self.items:
            self.item_row(item)
        if not self.items:
            hint = {"mod": "No mods yet. Press Import or Find online.",
                    "datapack": "No data packs here. Pick a world above, then Import / Find online." if self.world else
                                "Data packs live inside a world - create or import a world first.",
                    "world": "No worlds yet. Import a world .zip or folder."}.get(self.kind, "Nothing here yet.")
            label(self.host, hint, 13, color=MUTED).pack(pady=40)
        problems = sum(1 for i in self.items for _ in i.issues)
        enabled = sum(1 for i in self.items if i.enabled)
        text = f"{len(self.items)} item(s), {enabled} enabled"
        if self.kind == "mod":
            text += f" - {problems} problem(s) found" if problems else " - no problems found"
        self.set_status(text, AMBER if problems else MUTED)

    def item_row(self, item):
        r = card(self.host, corner_radius=10, border_color=ISSUE_COLORS.get(item.worst, BORDER) if item.issues else BORDER)
        r.pack(fill="x", pady=3)
        top = ctk.CTkFrame(r, fg_color="transparent")
        top.pack(fill="x", padx=10, pady=(8, 4 if item.issues else 8))
        if item.kind != "world":
            sw = ctk.CTkSwitch(top, text="", width=44, command=lambda i=item: self.toggle(i), progress_color=GREEN)
            sw.pack(side="left", padx=(0, 8))
            sw.select() if item.enabled else sw.deselect()
        label(top, KIND_ICONS[item.kind], 20, width=34).pack(side="left")
        txt = ctk.CTkFrame(top, fg_color="transparent")
        txt.pack(side="left", fill="x", expand=True, padx=6)
        title = (item.title or item.name)[:60] + (f"  {item.version[:24]}" if item.version else "")
        label(txt, title, 13, "bold", TXT if item.enabled else MUTED, anchor="w").pack(anchor="w")
        sub = f"{item.size / 1e6:.1f} MB"
        sub = f"{item.note}  -  {sub}" if item.note else sub
        label(txt, sub[:110], 11, color=MUTED, anchor="w").pack(anchor="w")
        upd = self.updates.get(item.path)
        if upd:
            button(top, f"Update -> {upd['version_number'][:14]}", lambda i=item, u=upd: self.apply_update(i, u),
                   width=150, height=28, font=F(11, "bold")).pack(side="right", padx=(6, 0))
        if item.kind == "world":
            button(top, "Backup", lambda i=item: self.backup_world(i), primary=False, width=80, height=28,
                   font=F(11, "bold")).pack(side="right", padx=(6, 0))
        button(top, "Delete", lambda i=item: self.delete(i), primary=False, width=80, height=28,
               font=F(11, "bold")).pack(side="right", padx=(6, 0))
        for issue in item.issues:
            label(r, ("✖ " if issue["level"] == "error" else "⚠ ") + issue["text"], 11, color=ISSUE_COLORS[issue["level"]],
                  anchor="w", wraplength=820, justify="left").pack(anchor="w", padx=62, pady=(0, 4))

    def online_row(self, item):
        r = card(self.host, height=60, corner_radius=10)
        r.pack(fill="x", pady=3)
        ic = label(r, KIND_ICONS.get(item["ptype"], "🧩"), 20, width=44, height=44)
        ic.pack(side="left", padx=(10, 6), pady=8)
        if item.get("icon") or item.get("thumb"):
            self.app.images.load(item["icon"] or item["thumb"], (44, 44), ic)
        t = ctk.CTkFrame(r, fg_color="transparent")
        t.pack(side="left", fill="x", expand=True)
        found = I.find_installed(self.items, item) if item["ptype"] == self.kind else None
        label(t, item["title"][:48], 13, "bold", anchor="w").pack(anchor="w")
        src = "Modrinth" if item["source"] == "modrinth" else "CurseForge"
        label(t, f"{src} - by {item['author']} - ⬇ {B.fmt_num(item['downloads'])}" + ("  -  ✓ Installed" if found else ""),
              11, color=GREEN if found else MUTED, anchor="w").pack(anchor="w")
        button(r, "Versions…", lambda it=item: VersionPicker(self.app, self.inst, it, lambda v, it=it: self.install(it, v)),
               primary=False, width=100, height=30, font=F(12, "bold")).pack(side="right", padx=(0, 10))
        if found:
            button(r, "Remove", lambda f=found: self.delete(f), primary=False, width=90, height=30,
                   font=F(12, "bold")).pack(side="right", padx=6)
            sw = ctk.CTkSwitch(r, text="", width=44, command=lambda f=found: self.toggle(f), progress_color=GREEN)
            sw.pack(side="right", padx=6)
            sw.select() if found.enabled else sw.deselect()
        else:
            button(r, "Install", lambda it=item: self.install(it, None), width=90, height=30,
                   font=F(12, "bold")).pack(side="right", padx=6)

    # -- actions ------------------------------------------------------------------
    def run(self, text, job, done=None):
        """Run job() in the background with a status line; refresh the list afterwards."""
        self.set_status(text, CYAN)

        def work():
            try:
                res = job()
                self.app.ui(self.finished, res, done, None)
            except Exception as exc:    # noqa: BLE001
                self.app.ui(self.finished, None, done, exc)
        self.app.bg(work)

    def finished(self, res, done, error):
        if error:
            self.app.log(f"Content manager error: {error}")
            self.set_status(f"Error: {error}", RED)
            return
        if done:
            done(res)
        self.reload()

    def toggle(self, item):
        self.run(f"{'Disabling' if item.enabled else 'Enabling'} {item.name}...",
                 lambda: self.cm.toggle(self.inst, item, self.world))

    def delete(self, item):
        what = "world (all progress)" if item.kind == "world" else "file"
        if messagebox.askyesno("Delete", f"Delete this {what}?\n\n{item.name}"):
            self.run(f"Deleting {item.name}...", lambda: self.cm.delete(self.inst, item))

    def backup_world(self, item):
        self.run(f"Backing up {item.title}...", lambda: self.cm.backup_world(self.inst, item),
                 lambda out: self.app.toast(f"✓ World backup saved: {out.name}", GREEN))

    def pick_files(self):
        paths = filedialog.askopenfilenames(title="Import files (mods, packs, shaders, worlds, modpacks)", filetypes=[
            ("Minecraft content", "*.jar *.zip *.mrpack"), ("All files", "*.*")])
        if paths:
            self.do_import(list(paths))

    def pick_folder(self):
        path = filedialog.askdirectory(title="Import a folder (world / resource pack / shader)")
        if path:
            self.do_import([path])

    def do_import(self, paths):
        inst, world = self.inst, self.world

        def done(results):
            ok = [r for r in results if r[3]]
            bad = [r for r in results if not r[3]]
            for path, kind, msg, good in results:
                self.app.log(f"Import {Path(path).name}: {msg}")
            for path, kind, msg, good in ok:
                if kind == "modpack":
                    self.app.install_pack(None, local_file=path)
            self.app.refresh_addon_views()
            self.app.share_files(inst)
            if bad:
                messagebox.showwarning("Import", "\n".join(f"{Path(p).name}: {m}" for p, _, m, _ in bad))
            if ok:
                self.app.toast(f"✓ Imported {len(ok)} item(s)" + (f", {len(bad)} failed" if bad else ""),
                               GREEN if not bad else AMBER)
        self.run("Importing...", lambda: self.cm.import_files(inst, paths, world, lambda s: self.app.ui(self.set_status, s, CYAN)),
                 done)

    def search_online(self):
        q = self.query.get().strip()
        if not q:
            self.results = None
            return self.render()
        any_mc, kind = self.any_var.get(), self.kind
        if kind == "world":
            return self.set_status("Worlds are not on Modrinth - use Import.", AMBER)

        def job():
            items, notes = self.cm.search(self.inst, kind, q, any_mc)
            return {"items": items, "notes": notes}

        def done(res):
            self.results = res
        self.run(f"Searching for '{q}'...", job, done)

    def install(self, item, version):
        if item["ptype"] == "datapack" and not self.world and not self.cm.worlds(self.inst):
            return self.set_status("Create / import a world first - data packs live inside a world.", AMBER)
        self.app.install_item(item, on_done=lambda: self.winfo_exists() and self.reload(), version=version,
                              world=self.world)

    def check_updates(self):
        kind, world = self.kind, self.world

        def done(updates):
            self.updates = updates
            self.set_status(f"{len(updates)} update(s) available" if updates else "Everything is up to date",
                            AMBER if updates else GREEN)
            if updates and messagebox.askyesno("Updates", f"{len(updates)} update(s) available. Update all now?"):
                self.update_all()
        self.run("Checking for updates...", lambda: self.cm.check_updates(self.inst, kind, world), done)

    def apply_update(self, item, version):
        self.run(f"Updating {item.name}...", lambda: self.cm.apply_update(self.inst, item.path, version, item.kind, self.world),
                 lambda name: self.updates.pop(item.path, None))

    def update_all(self):
        updates, kind, world = dict(self.updates), self.kind, self.world
        self.run(f"Updating {len(updates)} file(s)...", lambda: self.cm.update_all(self.inst, kind, updates, world),
                 lambda names: (self.updates.clear(), self.app.toast(f"✓ Updated {len(names)} file(s)", GREEN)))

    def fix(self):
        items = list(self.items)

        def done(lines):
            self.app.mgr.save()
            self.update_sub()
            self.app.warm_instance()
            messagebox.showinfo("Fix problems", "\n".join(lines))
        self.run("Fixing problems...", lambda: self.cm.fix(self.inst, items, lambda s: self.app.ui(self.set_status, s, CYAN)), done)


class App(ctk.CTk):
    def __init__(self):
        super().__init__()
        self.cfg = B.Config()
        self.mgr = B.InstanceManager()
        self.launcher = B.Launcher(self.cfg)
        self.custom_mods = B.CustomMods(self.cfg)
        self.mods_busy = False
        self.mr, self.cf = B.Modrinth(), B.CurseForge(self.cfg)
        self.packs = B.PackInstaller(self.cfg, self.mgr, self.cf)
        self.store = B.Store(self.mr, self.cf)
        self.content = C.ContentManager(self.cfg, self.store, self.custom_mods, self.launcher)
        self.launcher.on_instance_changed = lambda inst: self.mgr.save()
        self.agent = B.Agent(self.cfg)
        self.ss_agent = AI.SSAgent(self.cfg, self.agent)     # AI crash assistant (OpenRouter / Gemini)
        self.agent_busy = False
        self.images = ImageStore(self)
        self.logs, self.panels, self.icon_urls, self.icon_waiters = [], [], {}, []
        self.running = self.busy_addons = self.busy_pack = False
        self.pack_filter = {}                 # Minecraft version / loader chosen on the Modpacks page
        self._toast_id = None
        self.title("Supersonic Client")
        set_window_icon(self)
        self.geometry("1440x900")
        self.minsize(1240, 780)
        self.configure(fg_color=BG)
        self.grid_rowconfigure(1, weight=1)
        self.grid_columnconfigure(1, weight=1)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.build_header()
        self.build_sidebar()
        self.body = ctk.CTkFrame(self, fg_color="transparent")     # (not "content": that name is the ContentManager)
        self.body.grid(row=1, column=1, sticky="nsew", padx=14, pady=(10, 14))
        self.body.grid_columnconfigure(0, weight=1)
        self.body.grid_rowconfigure(0, weight=1)
        self.pages = {
            "Dashboard": DashboardPage(self.body, self), "Modpacks": ModpacksPage(self.body, self),
            "Addons": AddonsPage(self.body, self), "Instances": ListPage(self.body, self, "Instances"),
            "Servers": ListPage(self.body, self, "Servers"),
            "Resource Packs": ListPage(self.body, self, "Resource Packs"),
            "Worlds": ListPage(self.body, self, "Worlds"), "Settings": SettingsPage(self.body, self),
            "Agent (AI)": AgentPage(self.body, self)}
        self.toast_lbl = label(self, "", 13, "bold", "white", corner_radius=10, height=40, wraplength=760)
        self.show("Dashboard")
        self.log("Supersonic Client started")
        playing = False
        try:                                             # intro video + "Optimizing your PC" overlay (if downloaded)
            playing = intro.start_intro(self, lambda: self.ensure_username(self.run_startup_jobs))
        except Exception as e:                           # noqa: BLE001 - the intro must never stop the app from opening
            self.log(f"Intro skipped: {e}")
        if not playing:
            self.ensure_username(self.run_startup_jobs)

    # -- threading helpers --
    def ui(self, fn, *args):
        self.after(0, lambda: fn(*args))

    def bg(self, fn, *args):
        threading.Thread(target=fn, args=args, daemon=True).start()

    # -- shell --
    def build_header(self):
        bar = ctk.CTkFrame(self, fg_color=PANEL, corner_radius=0, height=70)
        bar.grid(row=0, column=0, columnspan=2, sticky="ew")
        bar.pack_propagate(False)
        label(bar, "", image=ctk.CTkImage(make_logo(256), size=(62, 62))).pack(side="left", padx=(16, 12))
        brand = ctk.CTkFrame(bar, fg_color="transparent")
        brand.pack(side="left")
        top = ctk.CTkFrame(brand, fg_color="transparent")
        top.pack(anchor="w")
        name = label(top, "SUPERSONIC", 22, "bold")
        name.configure(font=F(22, "bold", True))
        name.pack(side="left")
        script = label(top, "  Supersonic Client", 15)
        script.configure(font=ctk.CTkFont(family=UA.script_family(self), size=17, weight="bold"))
        script.pack(side="left")
        UA.shimmer(script)
        label(brand, "C  L  I  E  N  T", 9, color=MUTED, anchor="w").pack(anchor="w")
        banner = label(bar, "", image=banner_img(430, 46))
        banner.place(relx=.5, rely=.5, anchor="center")
        tag = "THE  NEXT  GENERATION  MINECRAFT  LAUNCHER"
        label(bar, " ".join(tag), 11, "bold", CYAN, fg_color="#08162F").place(relx=.5, rely=.46, anchor="center")

    def build_sidebar(self):
        side = ctk.CTkFrame(self, fg_color=PANEL, corner_radius=0, width=240)
        side.grid(row=1, column=0, sticky="ns")
        side.pack_propagate(False)
        self.nav = {}
        for name, icon in NAV:
            row = ctk.CTkFrame(side, fg_color="transparent")
            row.pack(fill="x", padx=12, pady=2)
            btn = ctk.CTkButton(row, text=f"  {name}", image=icon_img(icon, 22, MUTED), compound="left", anchor="w",
                                height=44, corner_radius=10, fg_color="transparent", hover_color=CARD2,
                                text_color=MUTED, border_color=BLUE, font=F(14), command=lambda n=name: self.show(n))
            btn.pack(fill="x")
            self.nav[name] = btn
            if name in BADGES:
                text, color = BADGES[name]
                label(row, f" {text} ", 9, "bold", "white", fg_color=color, corner_radius=5).place(relx=1, x=-12, rely=.5,
                                                                                                    anchor="e")
        bottom = ctk.CTkFrame(side, fg_color="transparent")
        bottom.pack(side="bottom", fill="x", padx=14, pady=14)
        acc = card(bottom, corner_radius=10)
        acc.pack(fill="x")
        self.acc_name = label(acc, "", 15, "bold", anchor="w")
        self.acc_name.pack(fill="x", padx=14, pady=14)
        UA.shimmer(self.acc_name)
        for w in (acc, self.acc_name):
            w.bind("<Button-1>", lambda e: self.edit_username())
        self.update_account()
        foot = ctk.CTkFrame(bottom, fg_color="transparent")
        foot.pack(fill="x", pady=(14, 0))
        label(foot, "SUPERSONIC CLIENT", 11, color=MUTED, anchor="w").pack(anchor="w", padx=4)
        label(foot, "© 2027 Supersonic Client", 10, color="#5D6B85", anchor="w").pack(anchor="w", padx=4)
        label(foot, "All rights reserved.", 10, color="#5D6B85", anchor="w").pack(anchor="w", padx=4, pady=(0, 6))
        for text, key, icon, color in (("Website", "website_url", "globe", MUTED), ("Discord", "discord_url", "discord", "#5B7CFA"),
                                       ("GitHub", "github_url", "github", MUTED)):
            ctk.CTkButton(foot, text=f"  {text}", image=icon_img(icon, 18, color), compound="left", anchor="w", width=120,
                          height=26, fg_color="transparent", hover=False, text_color=color if icon == "discord" else MUTED,
                          font=F(12), command=lambda k=key: webbrowser.open(
                              {"website_url": "https://supersonic-client.netlify.app",
                               "github_url": "https://github.com/greeko2030-afk/Supersonic-client"}.get(k) or self.cfg.get(k))).pack(anchor="w")

    def update_account(self):
        name = self.cfg.get("username")
        self.acc_name.configure(text=name)

    def ensure_username(self, done):
        """First start (or no valid name yet): the animated username screen, then `done`."""
        if not G.needs_username(self.cfg.data):
            done()
            return

        def chosen(name):
            self.cfg.set("username", name)
            self.cfg.set("username_confirmed", True)
            self.update_account()
        high = str(self.cfg.get("process_priority") or "High").lower().startswith("high")
        G.UsernameGate(self, chosen, done, font=F, priority_text="⚡ Game priority: High" if high else "",
                       colors={"bg": BG, "card": CARD, "card2": CARD2, "border": BORDER, "blue": BLUE,
                               "blue_h": BLUE_H, "cyan": CYAN, "green": GREEN, "red": RED})

    def edit_username(self):
        def save(d):
            ok, name, msg = G.validate_username(d["name"])
            if not ok:
                self.toast(msg, AMBER)
                return
            self.cfg.set("username", name)
            self.cfg.set("username_confirmed", True)
            self.update_account()
        FormDialog(self, "Account", [("name", "Minecraft username (offline mode)", "entry", self.cfg.get("username"))], save)

    def show(self, name):
        icons = dict(NAV)
        for key, btn in self.nav.items():
            on = key == name
            btn.configure(fg_color="#0F2349" if on else "transparent", text_color=TXT if on else MUTED,
                          border_width=1 if on else 0, image=icon_img(icons[key], 22, CYAN if on else MUTED))
        for page in self.pages.values():
            page.grid_forget()
        page = self.pages[name]
        page.grid(row=0, column=0, sticky="nsew")
        page.on_show()

    def on_close(self):
        if self.cfg.get("confirm_exit") and not messagebox.askyesno("Exit", "Close Supersonic Client?"):
            return
        if getattr(self, "closing", False):
            return
        self.closing = True
        if self.cfg.get("window_fx"):
            FX.shatter(self, self.destroy)
        else:
            self.destroy()

    def hide_for_game(self):
        self.lamp = None
        if self.cfg.get("window_fx"):
            image, box = FX.magic_lamp(self, self.withdraw)
            self.lamp = (image, box) if image is not None else None
        else:
            self.withdraw()

    def show_after_game(self):
        lamp, self.lamp = getattr(self, "lamp", None), None
        if lamp:
            FX.magic_lamp(self, self.deiconify, image=lamp[0], box=lamp[1], restore=True)
        else:
            self.deiconify()

    @property
    def inst(self):
        return self.mgr.get(self.cfg.get("selected_instance")) or self.mgr.items[0]

    def refresh_addon_views(self):
        for p in self.pages.values():
            p.refresh_addons()

    def refresh_all_instances(self):
        for p in self.pages.values():
            p.refresh_instances()
        self.refresh_addon_views()
        self.warm_instance()

    def warm_instance(self):
        """Install game files in the background so the PLAY button is instant (setting: Preload Assets)."""
        if not self.cfg.get("preload_assets"):
            return
        inst, dash = self.inst, self.pages["Dashboard"]

        def work():
            try:
                if self.launcher.is_ready(inst) or self.running:
                    return
                self.ui(dash.set_status, "Preparing game files in background...", CYAN)
                self.launcher.prepare(inst)
                if not self.running:
                    self.ui(dash.set_status, "Ready to launch (preloaded)", GREEN)
            except Exception:
                pass        # offline or failed: PLAY will retry and show the real error
        self.bg(work)

    def run_startup_jobs(self):
        """Heavy background work. Runs AFTER the intro so the video gets the whole CPU and plays smoothly."""
        self.bg(self.load_addon_icons)
        self.warm_instance()
        self.after(300, self.sync_custom_mods)           # check the mods repo for new / updated mods
        self.after(2500, self.share_files)               # link duplicate mods / packs to the shared library
        self.after(300, self.watch_updates)          # newer GitHub release? (Linux)
        self.after(900, self.warm_translation)           # fill the translation folder (engine DLLs, shadow JRE)

    def warm_translation(self):
        """Fills the translation folder (engine DLLs + shadow JRE) in the background so the first game start is ready."""
        def work():
            self.launcher.translation.warm()
            self.ui(self.pages["Settings"].refresh_status)
        self.bg(work)

    def open_manager(self, kind="mod", inst=None):
        ContentWindow(self, inst or self.inst, kind)

    # -- feedback --
    def toast(self, msg, color=BLUE):
        self.toast_lbl.configure(text=f"   {msg}   ", fg_color=color)
        self.toast_lbl.place(relx=.5, rely=.97, anchor="s")
        self.toast_lbl.lift()
        if self._toast_id:
            self.after_cancel(self._toast_id)
        self._toast_id = self.after(5000, self.toast_lbl.place_forget)

    def log(self, msg):
        self.logs.append((time.strftime("%H:%M"), msg))
        self.ui(lambda: [p.refresh_logs() for p in self.panels])

    def say_all(self, text):
        for p in self.panels:
            p.say("Agent", text)

    # -- icons --
    def icon_for(self, lbl, slug, size=(44, 44)):
        url = self.icon_urls.get(slug)
        if url:
            self.images.load(url, size, lbl)
        else:
            self.icon_waiters.append((lbl, slug, size))

    def load_addon_icons(self):
        cache = B.CACHE_DIR / "icons.json"
        urls = {}
        try:
            data = self.mr.projects([a[1] for a in ADDONS])
            urls = {slug: p.get("icon_url") for slug, p in data.items()}
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(urls))
        except Exception:
            if cache.exists():
                urls = json.loads(cache.read_text())
        self.icon_urls = urls
        self.ui(self.flush_icons)

    def flush_icons(self):
        for lbl, slug, size in self.icon_waiters:
            self.icon_for(lbl, slug, size)
        self.icon_waiters = []

    # -- actions --
    def sync_custom_mods(self, manual=False):
        """Installs / updates the Supersonic repo mods in all matching instances (runs in the background)."""
        if self.mods_busy or not (manual or self.cfg.get("auto_custom_mods")):
            return
        self.mods_busy = True
        if manual:
            self.toast("Checking Supersonic mods...")

        def work():
            try:
                rep = self.custom_mods.sync(list(self.mgr.items), prune=True)
                done = self.custom_mods.summary(rep)
                for key in ("installed", "updated", "removed", "skipped"):
                    for line in rep[key]:
                        self.log(f"Supersonic mods - {key}: {line}")
                for name in rep["new_in_repo"]:
                    self.log(f"New mod in Supersonic repo: {name}")
                for err in rep["errors"]:
                    self.log(f"Supersonic mods warning: {err}")
                if done:
                    self.ui(self.toast, f"✓ Supersonic mods: {done}", GREEN)
                elif manual and rep["errors"]:
                    self.ui(self.toast, rep["errors"][0], AMBER)
                elif manual:
                    self.ui(self.toast, "✓ Supersonic mods are up to date", GREEN)
            except Exception as e:                       # noqa: BLE001 - never break the app because of mods sync
                self.log(f"Supersonic mods sync failed: {e}")
            finally:
                self.mods_busy = False
                self.ui(self.pages["Settings"].refresh_status)
        self.bg(work)

    def launch_game(self, server=None, auto_fixed=False):
        if self.running:
            return
        if G.needs_username(self.cfg.data):                    # a custom player name is required to play
            self.ensure_username(lambda: None)
            return
        dash = self.pages["Dashboard"]
        inst = self.inst
        self.running = True
        dash.play_btn.configure(state="disabled", text="LAUNCHING...")
        dash.progress.place(relx=1, x=-26, y=162, anchor="ne")

        def work():
            retry = False
            try:
                if self.cfg.get("auto_custom_mods"):
                    self.ui(dash.set_status, "Checking Supersonic mods...", CYAN)
                    try:
                        rep = self.custom_mods.ensure(inst)
                        if rep["installed"] or rep["updated"] or rep["removed"]:
                            self.log(f"Supersonic mods for {inst.name}: {self.custom_mods.summary(rep)}")
                    except Exception as e:               # noqa: BLE001 - mods are optional, the game must still start
                        self.log(f"Supersonic mods check skipped: {e}")
                proc = self.launcher.launch(inst, lambda s: self.ui(dash.set_status, s, CYAN),
                                            lambda f: self.ui(dash.progress.set, f), server)
                inst.last_played = time.time()
                self.mgr.save()
                self.ui(dash.set_status, "Game is running!", GREEN)
                self.log(f"Launched {inst.name} ({inst.mc})")
                self.launcher.report_priority(proc, self.log)
                self.launcher.watch_renderer(
                    proc, inst.dir / "launcher_output.log",
                    B.graphics_current(self.cfg.get("renderer"), self.cfg.get("translation_mode"),
                                       sys.platform.startswith("win")),
                    lambda msg, ok: (self.log(msg), None if ok else self.ui(self.toast, msg, AMBER)))
                if proc.translation:
                    self.log("Rendering: OpenGL → D3D12 translation")
                elif proc.translation_note and self.cfg.get("translation_mode") != "OpenGL":
                    self.log(f"Rendering: OpenGL ({proc.translation_note})")
                hide = not self.cfg.get("keep_launcher_open")
                if hide:
                    self.ui(self.hide_for_game)
                started = time.time()
                proc.wait()
                if hide:
                    self.ui(self.show_after_game)
                lived = time.time() - started
                if proc.returncode or lived < 25:
                    # "Game is running!" must not stay on screen after the process is gone
                    code = proc.returncode
                    self.ui(dash.set_status, f"Game stopped after {lived:.0f}s (exit code {code}) - see launcher_output.log",
                            RED if code else AMBER)
                    try:
                        tail = (inst.dir / "launcher_output.log").read_text("utf-8", "replace").strip().splitlines()[-8:]
                        self.log("Game output (last lines): " + " | ".join(tail))
                    except OSError:
                        pass
                else:
                    self.ui(dash.set_status, "Game closed", CYAN)
                self.bg(lambda: self.launcher.finish_shaders(proc, inst))   # keep compiled shaders with their settings
                self.bg(lambda: self.launcher.finish_zink_capture(inst))    # Zink's SPIR-V -> our cache (if enabled)
                early_crash = bool(proc.returncode) and lived < 25
                if early_crash and self.launcher.translation.record_launch(proc.translation, True):
                    retry = True                         # Auto mode: D3D12 crashed, run again with plain OpenGL
                    self.log("D3D12 translation crashed at start - switching to OpenGL")
                    self.ui(self.toast, "D3D12 failed - restarting with OpenGL", AMBER)
                elif early_crash and not auto_fixed:
                    # a mod whose Mixins fail on this Minecraft version: disable it and start again once
                    moved = self.agent.fix_mixin(inst, self.agent.read_logs(inst))
                    for name in moved:
                        self.custom_mods.block(inst, name)       # keep the repo sync from putting it back
                        self.log(f"Disabled incompatible mod: {name}")
                    if moved:
                        retry = True
                        self.ui(self.toast, f"Disabled {', '.join(moved)} (Mixin error) - restarting", AMBER)
                    else:
                        self.launcher.invalidate(inst)  # next PLAY re-verifies game files once
                elif early_crash:
                    self.launcher.invalidate(inst)
                if proc.returncode and not retry:
                    self.log(f"Game exited with code {proc.returncode}")
                    self.ui(self.toast, "Game crashed - open Agent (AI) and press Scan & Fix", AMBER)
            except Exception as e:
                try:                                     # full traceback -> ~/.supersonic/launch_error.log
                    import traceback
                    lp = Path.home() / ".supersonic" / "launch_error.log"
                    lp.parent.mkdir(parents=True, exist_ok=True)
                    lp.write_text(traceback.format_exc(), "utf-8")
                except Exception:                        # noqa: BLE001
                    pass
                self.ui(dash.set_status, f"Error: {e}", RED)
                self.log(f"Launch failed: {e}")
            finally:
                self.ui(self.launch_done)
                if retry:
                    self.ui(self.launch_game, server, True)
        self.bg(work)

    def launch_done(self):
        dash = self.pages["Dashboard"]
        self.running = False
        dash.play_btn.configure(state="normal", text="▶  PLAY")
        dash.progress.place_forget()
        dash.refresh_chips()

    def install_pack(self, pack, local_file=None, version=None, use_filter=True):
        """version = exact build from the Versions dialog. Otherwise the Minecraft version / loader chosen in the
        Modpacks filters is honoured (before, the newest build was installed whatever you had picked)."""
        if self.busy_pack:
            return self.toast("Another modpack is installing...", AMBER)
        self.busy_pack = True
        flt = self.pack_filter if use_filter and not version else {}
        mc, loader = flt.get("mc"), flt.get("loader")
        self.toast(f"Installing {pack['title'] if pack else 'modpack'}" + (f" ({version['number']})" if version else
                   f" for Minecraft {mc}" if mc else "") + "...")

        def work():
            try:
                status = lambda s: self.ui(self.toast, s)
                if local_file:
                    inst, skipped = self.packs.import_file(local_file, status, lambda f: None)
                else:
                    inst, skipped = self.packs.install(pack, status, lambda f: None, version, mc, loader)
                self.cfg.set("selected_instance", inst.name)
                self.log(f"Installed modpack {inst.name}")
                msg = f"✓ {inst.name} installed"
                if skipped:
                    msg += f" ({len(skipped)} files must be downloaded manually from CurseForge)"
                self.ui(self.toast, msg, GREEN if not skipped else AMBER)
                self.ui(self.refresh_all_instances)
            except Exception as e:
                self.log(f"Modpack install failed: {e}")
                self.ui(self.toast, f"Install failed: {e}", RED)
            finally:
                self.busy_pack = False
        self.bg(work)

    def install_addons(self, names):
        """Install catalog addons in parallel (Modrinth first, CurseForge fallback)."""
        if self.busy_addons:
            return self.toast("Addon install already running...", AMBER)
        inst = self.inst
        todo = [n for n in names if inst.addon_state(n) is None]
        if not todo:
            return self.toast("✓ Everything is already installed", GREEN)
        self.busy_addons = True
        self.toast(f"Installing {len(todo)} addon(s) in parallel...")

        def work():
            seen, done, last = B.Seen(), [], [0.0]

            def on_done(name, info, err):
                if not info:
                    return
                inst.addons[name] = info
                done.append(name)
                self.ui(self.toast, f"Installed {len(done)}/{len(todo)}: {name}")
                if time.time() - last[0] > 0.7:         # throttle UI refresh
                    last[0] = time.time()
                    self.ui(self.refresh_addon_views)
            jobs = [(n, lambda n=n: self.store.install_addon(n, ADDON_MAP[n][1], inst, seen)) for n in todo]
            results = B.run_parallel(jobs, min(12, int(self.cfg.get("max_connections", 16))), on_done)
            self.mgr.save()
            failed = [n for n, (info, err) in results.items() if not info]
            self.busy_addons = False
            msg = f"✓ {len(names) - len(failed)}/{len(names)} addons ready"
            if failed:
                msg += f" • not available for {inst.mc} {inst.loader.title()}: {', '.join(failed)}"
            self.log(msg)
            self.ui(self.toast, msg, GREEN if not failed else AMBER)
            self.ui(self.refresh_addon_views)
        self.bg(work)

    def install_item(self, item, on_done=None, version=None, world=None):
        """Install one online search result (mod / pack / shader / data pack). `version` pins an exact build."""
        inst = self.inst
        self.toast(f"Installing {item['title']}...")

        def work():
            if item["ptype"] in ("mod", "resourcepack", "shader"):
                try:
                    have = I.find_installed(self.content.scan(inst, item["ptype"]), item)
                except Exception:                                  # noqa: BLE001
                    have = None
                if have and version is None:                       # never install the same thing twice
                    self.ui(self.toast, f"{item['title']} is already installed - use its switch or Remove", AMBER)
                    self.ui(self.refresh_addon_views)
                    if on_done:
                        self.ui(on_done)
                    return
                if have:                                           # an exact build was picked: it replaces the old file
                    try:
                        B.rmtree_safe(Path(have.path))
                    except OSError:
                        pass
            try:
                info = self.content.install(inst, item, version, world)
                if info:
                    inst.addons[item["title"]] = info
                    self.mgr.save()
                    self._share_now(inst)
                    self.log(f"Installed {item['title']} ({item['source']})")
                    self.ui(self.toast, f"✓ {item['title']} installed", GREEN)
                else:
                    self.ui(self.toast, f"No compatible file of {item['title']} for {inst.mc}", AMBER)
            except B.ManualDownload:
                self.ui(self.toast, f"{item['title']}: the author blocks third-party downloads - opening its page", AMBER)
                webbrowser.open(item.get("url", "https://www.curseforge.com/minecraft"))
            except Exception as e:
                self.log(f"Install failed: {e}")
                self.ui(self.toast, f"Install failed: {e}", RED)
            self.ui(self.refresh_addon_views)
            if on_done:
                self.ui(on_done)
        self.bg(work)

    # -- D3D12 translation cache ---------------------------------------------------
    def pretranslate(self, manual=False):
        """Translate the instance's mods / shader packs for D3D12 into <instance>/d3d12 - through the cache, so only
        what is new or changed is translated; everything else is taken from the cache (background)."""
        inst = self.inst
        tr = self.launcher.translation
        if not manual:
            try:
                wanted = (tr.supported() and tr.mode() != "OpenGL" and inst.mods_dir.is_dir()
                          and any(inst.mods_dir.glob(B.D3D12_PREFIX + "*.jar")))
            except Exception:                                      # noqa: BLE001
                wanted = False
            if not wanted:
                return
        if getattr(self, "pretranslating", False):
            return
        self.pretranslating = True
        if manual:
            self.toast("Translating (the cache is used wherever possible)...")

        def work():
            try:
                rep = self.launcher.translate_instance_cached(inst)
                c = rep.get("cache", {})
                msg = f"D3D12 translation: {c.get('hits', 0)} from cache, {c.get('misses', 0)} newly translated"
                self.log(msg)
                if manual:
                    self.ui(self.toast, "✓ " + msg, GREEN)
            except Exception as exc:                               # noqa: BLE001
                self.log(f"D3D12 translation failed: {exc}")
                if manual:
                    self.ui(self.toast, f"Translation failed: {exc}", RED)
            finally:
                self.pretranslating = False
        self.bg(work)

    # -- shared library ----------------------------------------------------------
    def _share_now(self, inst):
        if self.cfg.get("shared_library"):
            try:
                L.share_instance(inst)
            except Exception:                                      # noqa: BLE001 - storage tuning never blocks an install
                pass

    def share_files(self, inst=None):
        """Replace duplicate mods / resource packs / shader packs by links to ONE shared copy (background)."""
        if not self.cfg.get("shared_library"):
            return

        def work():
            try:
                saved = L.share_instance(inst) if inst else L.share_all(list(self.mgr.items))
            except Exception as exc:                               # noqa: BLE001
                self.log(f"Shared library: {exc}")
                return
            if saved:
                self.log(f"Shared library: {L.fmt_size(saved)} saved by file links")
        self.bg(work)

    def fetch_hydrogen(self):
        if not sys.platform.startswith("win"):
            self.toast("Hydrogen is for Windows", AMBER)
            return

        def work():
            path = H.ensure(B.HYDROGEN_DIR, self.log)
            self.ui(self.toast, f"Hydrogen {path.parent.name} is ready" if path else "Hydrogen could not be downloaded",
                    GREEN if path else RED)
        self.bg(work)

    def show_library_savings(self):
        self.bg(lambda: self.ui(self.toast, f"Shared library: file links save {L.fmt_size(L.savings())} of disk space", GREEN))

    # -- auto update (Linux: AppImage / deb / rpm from GitHub releases) -----------
    def watch_updates(self):
        self.check_for_update()
        self.after(600_000, self.watch_updates)

    def check_for_update(self, manual=False):
        kind = U.install_kind()
        if kind is None:
            if manual:
                self.toast("Auto update works in the installed Windows / Linux app", AMBER)
            return
        if getattr(self, "updating", False) or not (manual or self.cfg.get("auto_update")):
            return
        self.updating = True
        if manual:
            self.toast("Checking for updates...")

        def work():
            try:
                info = U.check(VERSION, kind, B.http_get, repo=self.cfg.get("update_repo") or U.default_repo(kind))
                if not info:
                    if manual:
                        self.ui(self.toast, f"Supersonic Client v{VERSION} is up to date", GREEN)
                    return
                if not info["asset"]:
                    self.log(f"Update v{info['version']} is out but has no {kind} file")
                    if manual:
                        self.ui(self.toast, f"v{info['version']} is out, but it has no {kind} file for this install", AMBER)
                    return
                self.ui(self.toast, f"Updating to v{info['version']}...", CYAN)
                path = U.download(info, B.CACHE_DIR / "updates", B.http_get)
                msg = U.apply(kind, path)
                self.log(f"Update v{info['version']}: {msg}")
                self.ui(self.toast, f"✓ v{info['version']}: {msg}", GREEN)
                if kind == "exe":                                  # the installer replaces the files: close
                    self.ui(self.after, 1500, self.destroy)
            except Exception as exc:                               # noqa: BLE001
                self.log(f"Update failed: {exc}")
                if manual:
                    self.ui(self.toast, f"Update failed: {exc}", RED)
            finally:
                self.updating = False
        self.bg(work)

    def toggle_addon(self, name):
        """Switch an installed addon on/off by moving its file between <folder> and <folder>_disabled."""
        inst = self.inst
        on, off = inst.addon_files(name)
        if on is None:
            return

        def work():
            try:
                if on.exists():
                    src, dst, disabling = on, off, True
                elif off.exists():
                    src, dst, disabling = off, on, False
                else:
                    return
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.unlink(missing_ok=True)
                shutil.move(str(src), str(dst))
                if disabling:
                    self.custom_mods.block(inst, src.name)       # Supersonic Mods must not put it back
                self.log(f"{'Disabled' if disabling else 'Enabled'} {name}")
                self.ui(self.toast, f"{'⏸ Disabled' if disabling else '✓ Enabled'} {name}", AMBER if disabling else GREEN)
            except OSError as exc:
                self.ui(self.toast, f"Could not switch {name}: {exc} (is the game running?)", RED)
            self.ui(self.refresh_addon_views)
        self.bg(work)

    def remove_addon(self, name):
        """Delete an installed addon (whether on or off). The card goes back to [Install]."""
        inst = self.inst
        if ADDON_MAP.get(name, ("", "", ""))[2] == "Libraries" and not messagebox.askyesno(
                "Remove", f"{name} is a library other mods may need.\nRemove it anyway?"):
            return
        on, off = inst.addon_files(name)

        def work():
            try:
                for f in (on, off):
                    if f is not None:
                        f.unlink(missing_ok=True)
                info = inst.addons.pop(name, None)
                if info and info.get("dir", "mods") == "mods":
                    self.custom_mods.block(inst, info["filename"])
                self.mgr.save()
                self.log(f"Removed {name}")
                self.ui(self.toast, f"🗑 Removed {name}", AMBER)
            except OSError as exc:
                self.ui(self.toast, f"Could not remove {name}: {exc} (is the game running?)", RED)
            self.ui(self.refresh_addon_views)
        self.bg(work)

    # -- SS Agent (AI) --
    def refresh_agent_status(self):
        for p in self.panels:
            p.refresh_status()

    def ask_agent(self, msg, force_logs=False):
        if self.agent_busy:
            return self.toast("SS Agent is still thinking...", AMBER)
        self.agent_busy = True
        for p in self.panels:
            p.set_busy(True)
        inst = self.inst

        def work():
            try:
                res = self.ss_agent.ask(msg, inst, force_logs)
            except AI.AIError as exc:
                self.ui(self.agent_failed, str(exc))
            except Exception as exc:                        # noqa: BLE001 - never leave the panel stuck on "Thinking"
                self.ui(self.agent_failed, f"Unexpected error: {exc}")
            else:
                self.ui(self.agent_reply, res, inst)
        self.bg(work)

    def agent_done(self):
        self.agent_busy = False
        for p in self.panels:
            p.set_busy(False)

    def agent_failed(self, text):
        self.agent_done()
        self.log(f"SS Agent error: {text[:80]}")
        self.say_all(f"⚠ {text}")

    def agent_reply(self, res, inst):
        self.agent_done()
        text = res["text"] + (f"\n\n(model: {res['model']})" if res.get("model") else "")
        self.say_all(text)
        if res.get("local_action"):
            self.run_action(res["local_action"])
        plans = AI.plan_files(inst, res["files"]) if res["files"] else []
        lines = AI.describe(plans, res["actions"])
        if not lines:
            return
        if not any(p["dest"] for p in plans) and not res["actions"]:
            return self.say_all("I could not apply the proposed files:\n" + "\n".join(lines))
        ok = messagebox.askyesno("SS Agent - apply changes?", "SS Agent wants to make these changes in "
                                 f"'{inst.name}':\n\n" + "\n".join(lines[:25]) + "\n\nApply them? (overwritten files "
                                 "are backed up to ss_agent_backups)")
        if not ok:
            return self.say_all("OK, nothing was changed.")
        self.bg(lambda: self.apply_proposals(inst, plans, res))

    def apply_proposals(self, inst, plans, res):
        report = []
        try:
            report += [f"✓ wrote {w}" for w in AI.apply_files(inst, plans, res["files"])]
        except OSError as exc:
            report.append(f"✖ could not write files: {exc}")
        for name, arg in res["actions"]:
            try:
                report.append(self.run_ai_action(inst, name, arg))
            except Exception as exc:                        # noqa: BLE001
                report.append(f"✖ {name} {arg}: {exc}")
        self.mgr.save()
        self.log(f"SS Agent applied {len(report)} change(s)")
        self.ui(self.say_all, "\n".join(report) or "Nothing to apply.")
        self.ui(self.refresh_addon_views)

    PROTECTED_MODS = {"fabric-api", "fabricloader", "fabric-loader", "quilt_loader", "forge", "neoforge"}

    def run_ai_action(self, inst, name, arg):
        cm = self.content
        if name in ("disable_mod", "enable_mod", "remove_mod"):
            wanted = arg.replace("[DISABLED]", "").strip().lower()
            item = next((i for i in cm.list(inst, "mod") if i.name.lower() == wanted), None)
            if not item:
                return f"✖ {arg}: no mod file with that name"
            if item.mod_id in self.PROTECTED_MODS:
                return f"✖ {item.name}: core library, not touched"
            if name == "remove_mod":
                cm.delete(inst, item)
                for key, info in list(inst.addons.items()):
                    if info.get("filename") == item.name:
                        inst.addons.pop(key)
                return f"✓ removed {item.name}"
            want = name == "enable_mod"
            if item.enabled == want:
                return f"• {item.name} is already {'enabled' if want else 'disabled'}"
            cm.toggle(inst, item)
            return f"✓ {'enabled' if want else 'disabled'} {item.name}"
        if name in ("install_mod", "install_shader", "install_resourcepack"):
            ptype = name.split("_", 1)[1]
            slug = arg.split()[0]
            info = cm.install(inst, {"source": "modrinth", "id": slug, "slug": slug, "title": slug, "ptype": ptype})
            if not info:
                return f"✖ {slug}: no compatible file for Minecraft {inst.mc}"
            inst.addons[slug] = info
            return f"✓ installed {slug}"
        if name == "set_ram":
            mb = int(re.sub(r"\D", "", arg) or 0)
            total = B.total_ram_gb()
            cap = int(total * 1024 * 0.75) if total else 16384
            mb = max(1024, min(mb, cap)) // 256 * 256
            self.cfg.set("ram_mb", mb)
            return f"✓ RAM allocation set to {mb} MB"
        return f"✖ unknown action {name}"

    def run_action(self, action):
        if action == "scan":
            self.run_scan()
        elif action == "essentials":
            self.install_addons(ESSENTIALS)

    def run_diagnostics(self):
        self.show("Agent (AI)")
        self.run_scan()

    def run_scan(self):
        self.say_all("Scanning your instance...")

        def work():
            results = self.agent.scan(self.inst)
            for name in self.agent.last_fixed:               # keep the repo sync from reinstalling a disabled mod
                self.custom_mods.block(self.inst, name)
            icons = {"ok": "✓", "fix": "🛠", "warn": "⚠"}
            text = "\n".join(f"{icons[lvl]} {msg}" for lvl, msg in results)
            fixed = sum(lvl == "fix" for lvl, _ in results)
            self.log(f"Scan finished: {fixed} issue(s) fixed")
            self.ui(self.say_all, text)
            self.ui(self.refresh_addon_views)
        self.bg(work)


if __name__ == "__main__":
    App().mainloop()
