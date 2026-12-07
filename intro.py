"""Start-up intro: a video from GitHub with an "Optimizing your PC 1-100%" overlay that follows the video time.

* IntroStore  - finds the video in a GitHub repo, downloads it once (cached by git blob sha), never blocks start-up.
* VideoPlayer - decodes frames in a background thread at the video's real speed (OpenCV), reports progress 0..1.
* IntroOverlay - full-window overlay (Tk) that shows the frames, the text and the percentage, Skip button / Esc / click.

* Sound       - OpenCV only decodes pictures, so the audio track is extracted ONCE to a wav (ffmpeg from the
                imageio-ffmpeg package, or an ffmpeg on PATH) and played with winsound next to the frames.

Without OpenCV or without a downloaded video the app simply starts normally; without ffmpeg it plays silently.
"""
import json
import platform
import re
import shutil
import subprocess
import threading
import time
import tkinter as tk
from pathlib import Path

import customtkinter as ctk
from PIL import Image, ImageTk

import backend as B

try:
    import cv2
except ImportError:                      # pragma: no cover - the intro is optional
    cv2 = None
try:
    import winsound                      # Windows only, part of Python
except ImportError:                      # pragma: no cover
    winsound = None

INTRO_DIR = B.APP_DIR / "intro"
INTRO_STATE = INTRO_DIR / "intro.json"
INTRO_WAV = INTRO_DIR / "intro.wav"
NO_AUDIO = INTRO_DIR / "intro.noaudio"       # marker: this video has no audio track / ffmpeg failed (do not retry)
VIDEO_EXTS = (".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v")


def ffmpeg_exe():
    """ffmpeg binary: bundled by the imageio-ffmpeg package, else one on PATH, else None."""
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:                    # noqa: BLE001 - package missing / binary missing
        return shutil.which("ffmpeg")


def extract_audio(video, timeout=30):
    """Audio track of the intro video as a wav (made once, reused). None = silent intro."""
    video = Path(video)
    try:
        newest = video.stat().st_mtime
        if INTRO_WAV.is_file() and INTRO_WAV.stat().st_mtime >= newest and INTRO_WAV.stat().st_size > 1000:
            return INTRO_WAV
        if NO_AUDIO.is_file() and NO_AUDIO.stat().st_mtime >= newest:
            return None
        exe = ffmpeg_exe()
        if not exe:
            return None                   # not remembered: installing imageio-ffmpeg later fixes it
        INTRO_DIR.mkdir(parents=True, exist_ok=True)
        tmp = INTRO_WAV.with_suffix(".tmp.wav")
        r = subprocess.run([exe, "-y", "-v", "error", "-i", str(video), "-vn", "-ac", "2", "-ar", "44100",
                            "-c:a", "pcm_s16le", str(tmp)], capture_output=True, timeout=timeout,
                           creationflags=B.NO_WINDOW)
        if r.returncode == 0 and tmp.is_file() and tmp.stat().st_size > 1000:
            tmp.replace(INTRO_WAV)
            return INTRO_WAV
        tmp.unlink(missing_ok=True)
        NO_AUDIO.write_text("no audio track", "utf-8")
    except (OSError, subprocess.SubprocessError):
        pass
    return None


class Sound:
    """Plays the wav asynchronously (Windows). No-op elsewhere."""

    @staticmethod
    def available():
        return winsound is not None and platform.system() == "Windows"

    @staticmethod
    def play(path):
        if not Sound.available():
            return False
        try:
            winsound.PlaySound(str(path), winsound.SND_FILENAME | winsound.SND_ASYNC)
            return True
        except Exception:                # noqa: BLE001
            return False

    @staticmethod
    def stop():
        if Sound.available():
            try:
                winsound.PlaySound(None, winsound.SND_PURGE)
            except Exception:            # noqa: BLE001
                pass


class IntroStore:
    """Keeps ONE cached copy of the intro video and refreshes it in the background when the repo has a new one."""

    def __init__(self, cfg):
        self.cfg = cfg
        self._lock = threading.Lock()

    def _state(self):
        try:
            return json.loads(INTRO_STATE.read_text("utf-8"))
        except Exception:                # noqa: BLE001
            return {}

    def cached(self):
        """Path of the downloaded video or None."""
        path = self._state().get("file")
        return Path(path) if path and Path(path).is_file() else None

    def candidates(self):
        wanted = str(self.cfg.get("intro_path") or "").strip().strip("/")
        if wanted:
            return [wanted]
        names = [f"intro{ext}" for ext in VIDEO_EXTS]
        return [f"assets/{n}" for n in names] + names

    def refresh(self):
        """Download the video if it is new (conditional request, no GitHub API -> no rate limit). Never raises."""
        with self._lock:
            try:
                repo = str(self.cfg.get("intro_repo") or "").strip()
                if not repo:
                    return self.cached()
                state = self._state()
                INTRO_DIR.mkdir(parents=True, exist_ok=True)
                paths = [state["path"]] if state.get("path") and not self.cfg.get("intro_path") else self.candidates()
                for path in paths:
                    dest = INTRO_DIR / ("intro" + Path(path).suffix.lower())
                    result, etag = B.gh_fetch_direct(repo, path, dest, state.get("etag") if state.get("path") == path else None)
                    if result == "missing":
                        continue
                    INTRO_STATE.write_text(json.dumps({"etag": etag, "file": str(dest), "path": path,
                                                       "time": time.time()}), "utf-8")
                    if self.cfg.get("intro_sound", True):
                        extract_audio(dest)               # ready for the next start
                    return dest
                return self.cached()
            except Exception:            # noqa: BLE001 - offline / no video yet: start the app without an intro
                return self.cached()


class VideoPlayer:
    """Plays a video file in a thread. read(): latest frame as PIL image; progress: 0..1 of the video TIME."""

    def __init__(self, path):
        self.path = str(path)
        self.size = (1280, 720)           # target size, updated by the UI
        self.progress, self.done, self.error = 0.0, False, None
        self.duration, self.fps = 0.0, 30.0
        self._frame, self._lock, self._stop = None, threading.Lock(), threading.Event()
        self._thread = None

    @staticmethod
    def available():
        return cv2 is not None

    def open(self):
        cap = cv2.VideoCapture(self.path)
        if not cap.isOpened():
            raise RuntimeError("cannot open video")
        self.fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        frames = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        self.duration = frames / self.fps if frames > 0 else 0.0
        if self.duration <= 0:
            cap.release()
            raise RuntimeError("video has no length")
        return cap

    def start(self):
        cap = self.open()
        self._thread = threading.Thread(target=self._run, args=(cap,), daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()

    def read(self):
        with self._lock:
            frame, self._frame = self._frame, None
        return frame

    MAX_RENDER = (1280, 720)          # never render more pixels than this: the Tk image upload is the slow part

    def _fit(self, rgb):
        """Scale to fit the target size (capped), centred with black bars. Pure OpenCV: no per-frame PIL work."""
        tw = max(2, min(self.size[0], self.MAX_RENDER[0]))
        th = max(2, min(self.size[1], self.MAX_RENDER[1]))
        h, w = rgb.shape[:2]
        scale = min(tw / w, th / h)
        nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
        small = cv2.resize(rgb, (nw, nh), interpolation=cv2.INTER_AREA if scale < 1 else cv2.INTER_LINEAR)
        top, left = (th - nh) // 2, (tw - nw) // 2
        return cv2.copyMakeBorder(small, top, th - nh - top, left, tw - nw - left, cv2.BORDER_CONSTANT, value=(0, 0, 0))

    def _run(self, cap):
        start, index = time.perf_counter(), 0
        try:
            while not self._stop.is_set():
                due = start + index / self.fps
                late = time.perf_counter() - due
                if late > 1.0 / self.fps:                 # behind schedule: drop frames instead of slowing the video
                    if not cap.grab():
                        break
                    index += 1
                    self.progress = min(index / self.fps / self.duration, 1.0)
                    continue
                ok, bgr = cap.read()
                if not ok:
                    break
                frame = cv2.cvtColor(self._fit(bgr), cv2.COLOR_BGR2RGB)   # resize first, colour-convert the small image
                wait = due - time.perf_counter()
                if wait > 0:
                    time.sleep(wait)
                with self._lock:
                    self._frame = frame
                index += 1
                self.progress = min(index / self.fps / self.duration, 1.0)
        except Exception as exc:         # noqa: BLE001
            self.error = exc
        finally:
            cap.release()
            self.progress = 1.0 if not self._stop.is_set() and not self.error else self.progress
            self.done = True


def percent_for(progress):
    """Video time -> 1..100 (never 0, 100 only at the very end)."""
    return max(1, min(100, int(progress * 100) + 1)) if progress < 1.0 else 100


class IntroOverlay(tk.Frame):
    """Covers the whole window while the intro plays. on_close() is called exactly once when it ends or is skipped."""

    def __init__(self, app, player, on_close, audio=None):
        super().__init__(app, bg="#000000", highlightthickness=0)
        self.app, self.player, self.on_close, self.closed = app, player, on_close, False
        self.audio = audio
        self.screen = tk.Label(self, bg="#000000", bd=0, highlightthickness=0)
        self.screen.place(relx=0, rely=0, relwidth=1, relheight=1)
        bar = tk.Frame(self, bg="#000000")
        bar.place(relx=0.5, rely=1.0, anchor="s", y=-34, relwidth=0.5)
        self.title = tk.Label(bar, text="Optimizing your PC", bg="#000000", fg="#F3F6FB", font=("Segoe UI", 18, "bold"))
        self.title.pack()
        self.pct = tk.Label(bar, text="1%", bg="#000000", fg="#38BDF8", font=("Segoe UI", 28, "bold"))
        self.pct.pack()
        self.track = tk.Frame(bar, bg="#18253D", height=6)
        self.track.pack(fill="x", pady=(6, 0))
        self.fill = tk.Frame(self.track, bg="#2563EB", height=6)
        self.fill.place(x=0, y=0, relheight=1, relwidth=0.01)
        skip = tk.Label(self, text="Skip  ›", bg="#0B1220", fg="#8B97AD", font=("Segoe UI", 11), padx=12, pady=5, cursor="hand2")
        skip.place(relx=1.0, x=-20, y=20, anchor="ne")
        skip.bind("<Button-1>", lambda e: self.finish())
        app.bind("<Escape>", lambda e: self.finish(), add="+")
        self.place(relx=0, rely=0, relwidth=1, relheight=1)
        self.lift()
        self._photo, self._shown, self._last_pct = None, None, 0
        if self.audio:
            Sound.play(self.audio)                       # starts together with the first frames
        self.after(10, self.tick)

    def tick(self):
        if self.closed:
            return
        p = self.player
        w, h = max(self.winfo_width(), 2), max(self.winfo_height(), 2)
        p.size = (w, h)
        frame = p.read()
        if frame is not None:
            img = Image.fromarray(frame)
            if self._photo is not None and self._shown == img.size:
                self._photo.paste(img)                   # reuse the Tk image: much cheaper than creating a new one
            else:
                self._photo, self._shown = ImageTk.PhotoImage(img), img.size
                self.screen.configure(image=self._photo)
        progress = 1.0 if p.done and not p.error else p.progress
        value = percent_for(progress)
        if value != self._last_pct:                      # touch the labels only when the number changes
            self._last_pct = value
            self.pct.configure(text=f"{value}%")
            self.fill.place_configure(relwidth=value / 100)
        if p.done:
            return self.after(250 if not p.error else 0, self.finish)
        self.after(8, self.tick)

    def finish(self):
        if self.closed:
            return
        self.closed = True
        self.player.stop()
        Sound.stop()                                     # skipped / finished: silence
        try:
            self.app.unbind("<Escape>")
        except Exception:                # noqa: BLE001
            pass
        self.destroy()
        self.on_close()


def start_intro(app, on_close=lambda: None):
    """Show the intro if enabled, OpenCV exists and the video is already downloaded. Always refreshes in the background."""
    store = IntroStore(app.cfg)
    threading.Thread(target=store.refresh, daemon=True).start()
    if not app.cfg.get("intro_enabled", True) or not VideoPlayer.available():
        return False
    video = store.cached()
    if not video:
        return False
    audio = None
    if app.cfg.get("intro_sound", True) and Sound.available():
        audio = extract_audio(video, timeout=12)         # instant when the wav already exists
        if audio is None and not ffmpeg_exe() and not NO_AUDIO.is_file():
            try:
                app.log("Intro sound needs ffmpeg: run  pip install imageio-ffmpeg")
            except Exception:            # noqa: BLE001
                pass
    player = VideoPlayer(video)
    try:
        player.start()
    except Exception:                    # noqa: BLE001
        return False
    IntroOverlay(app, player, on_close, audio)
    return True
