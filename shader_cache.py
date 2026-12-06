"""Shader cache profiles for Supersonic Client.

Problem: a shader pack is compiled by the CPU/driver (GLSL -> D3D12 / native driver) and every setting of the pack
(shadow quality, bloom, ...) produces different shader code. The compiled results are cached by the graphics driver
(Mesa for D3D12 translation, the NVIDIA driver for native OpenGL), but the driver can evict them, and nothing tells
which settings they belong to.

This module keeps, per PROFILE (shader pack + its exact settings + Minecraft version + render mode + GPU):
  * the compiled cache files that were produced while playing with that profile (survive driver eviction)
  * a snapshot of the shader settings (so a profile can be restored with one call)
Because a profile is identified by a hash of the settings, changing a setting selects ANOTHER profile and never
re-uses compiled code that belongs to different settings -> no stale / glitched shaders. Going back to an old
setting finds its compiled files again, so there is no recompile stutter.

It also offers a generic content-addressed file store (put/get) for ANY compiled shader format:
.hlsl, .glsl, .spv, .dxil, .bin ... (used by the translator / future native renderer).

No UI imports. Cheap to construct. All public methods are safe to call from a worker thread.
"""
import hashlib
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

MAX_STORED_FILE = 64 << 20          # bigger single files (e.g. a one-file cache database) stay in the pool only
SETTINGS_TEXT_LIMIT = 40000
NONE_VALUES = {"", "off", "(internal)", "none", "null"}
_LOCK = threading.Lock()


class Session:
    """What begin() returns; pass it to finish() after the game exits."""

    def __init__(self, key, mode, start, restored=0):
        self.key, self.mode, self.start, self.restored = key, mode, start, restored


def _read(path):
    try:
        return Path(path).read_text("utf-8", "replace")
    except OSError:
        return ""


def _props(path):
    out = {}
    for line in _read(path).splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out


def active_pack(inst):
    """Name of the shader pack the game will use (Iris / OptiFine option files), or ''."""
    iris = _props(inst.dir / "config" / "iris.properties")
    name = iris.get("shaderPack", "")
    enabled = iris.get("enableShaders", "true").lower() != "false"
    if not name:
        name = _props(inst.dir / "optionsshaders.txt").get("shaderPack", "")
        enabled = True
    if not enabled or name.strip().lower() in NONE_VALUES:
        return ""
    return name.strip()


def _pack_identity(path):
    """Changes when the shader pack itself is updated (file: size+mtime, folder: all files)."""
    try:
        if path.is_file():
            st = path.stat()
            return f"file:{st.st_size}:{st.st_mtime_ns}"
        h = hashlib.sha256()
        for n, p in enumerate(sorted(path.rglob("*"))):
            if n > 6000:
                break
            if p.is_file():
                st = p.stat()
                h.update(f"{p.relative_to(path).as_posix()}:{st.st_size}:{st.st_mtime_ns}\n".encode())
        return "dir:" + h.hexdigest()
    except OSError:
        return "missing"


def _normalize(text):
    lines = [ln.strip() for ln in text.splitlines()]
    return "\n".join(sorted(ln for ln in lines if ln and not ln.startswith("#")))


def settings_path(inst, pack):
    return inst.dir / "shaderpacks" / f"{pack}.txt"        # Iris/OptiFine store a pack's options next to it


class ShaderCache:
    def __init__(self, pool_dir, root, limit_gb=4, gpu=""):
        """pool_dir = the folder the driver writes its compiled shaders to (Mesa cache dir),
        root = where profiles are kept."""
        self.pool, self.root = Path(pool_dir), Path(root)
        self.limit = int(max(1, float(limit_gb or 4)) * (1 << 30))
        self.gpu = gpu
        self.index_file = self.root / "index.json"

    # ---- index ----
    def _load(self):
        try:
            data = json.loads(self.index_file.read_text("utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, data):
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.index_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1), "utf-8")
        os.replace(tmp, self.index_file)

    # ---- profile identity ----
    def profile(self, inst, mode):
        """{'key','pack','settings'} for the shader pack that is active in this instance, or None (no shaders)."""
        pack = active_pack(inst)
        if not pack:
            return None
        settings = _read(settings_path(inst, pack))
        ident = _pack_identity(inst.dir / "shaderpacks" / pack)
        raw = json.dumps([pack, ident, _normalize(settings), inst.mc, inst.loader, mode, self.gpu])
        return {"key": hashlib.sha256(raw.encode()).hexdigest()[:16], "pack": pack, "settings": settings}

    # ---- environment for the game process ----
    def env(self):
        """Make the drivers keep what they compile: bigger limit, no clean-up on exit (NVIDIA), Mesa size cap."""
        nv = self.root.parent / "native-cache"
        gb = max(1, self.limit >> 30)
        return {"MESA_SHADER_CACHE_MAX_SIZE": f"{gb}G",
                "__GL_SHADER_DISK_CACHE": "1", "__GL_SHADER_DISK_CACHE_PATH": str(nv),
                "__GL_SHADER_DISK_CACHE_SKIP_CLEANUP": "1", "__GL_SHADER_DISK_CACHE_SIZE": str(self.limit)}

    # ---- before / after a game run ----
    def begin(self, inst, mode):
        """Call right before starting the game. Puts evicted compiled files of this profile back into the pool."""
        prof = self.profile(inst, mode)
        key = prof["key"] if prof else ""
        restored = 0
        if key:
            files = self.root / key / "files"
            if files.is_dir():
                for src in files.rglob("*"):
                    if src.is_file():
                        dst = self.pool / src.relative_to(files)
                        if not dst.exists():
                            dst.parent.mkdir(parents=True, exist_ok=True)
                            self._link(src, dst)
                            restored += 1
                with _LOCK:
                    data = self._load()
                    if key in data:
                        data[key]["last_used"] = time.time()
                        self._save(data)
        return Session(key, mode, time.time(), restored)

    def finish(self, session, inst):
        """Call after the game exited. Files compiled during the run are stored under the profile of the settings
        the player ended with (settings can be changed in-game, which starts another profile)."""
        prof = self.profile(inst, session.mode)
        if not prof:
            return 0
        key = prof["key"]
        added = size = 0
        files = self.root / key / "files"
        if self.pool.is_dir():
            for src in self.pool.rglob("*"):
                try:
                    if not src.is_file() or src.suffix in (".tmp", ".part"):
                        continue
                    st = src.stat()
                    if st.st_mtime < session.start - 2 or st.st_size > MAX_STORED_FILE:
                        continue
                    dst = files / src.relative_to(self.pool)
                    if not dst.exists():
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        self._link(src, dst)
                        added += 1
                        size += st.st_size
                except OSError:
                    continue
        with _LOCK:
            data = self._load()
            entry = data.setdefault(key, {
                "pack": prof["pack"], "mc": inst.mc, "loader": inst.loader, "mode": session.mode, "gpu": self.gpu,
                "created": time.time(), "runs": 0, "files": 0, "bytes": 0})
            entry["settings"] = prof["settings"][:SETTINGS_TEXT_LIMIT]
            entry["runs"] += 1
            entry["files"] += added
            entry["bytes"] += size
            entry["last_used"] = time.time()
            if session.key and session.key != key and session.key in data:
                data[session.key]["last_used"] = time.time()
            self._save(data)
        self.prune()
        return added

    @staticmethod
    def _link(src, dst):
        try:
            os.link(src, dst)                     # no extra disk space; both names share the data
        except OSError:
            shutil.copy2(src, dst)

    # ---- housekeeping ----
    def prune(self):
        """Drop the least recently used profiles while the stored files exceed the limit."""
        with _LOCK:
            data = self._load()
            total = sum(e.get("bytes", 0) for e in data.values())
            for key in sorted(data, key=lambda k: data[k].get("last_used", 0)):
                if total <= self.limit:
                    break
                total -= data[key].get("bytes", 0)
                shutil.rmtree(self.root / key, ignore_errors=True)
                data.pop(key)
            self._save(data)

    def stats(self):
        data = self._load()
        return {"profiles": len(data), "files": sum(e.get("files", 0) for e in data.values()),
                "bytes": sum(e.get("bytes", 0) for e in data.values())}

    def profiles(self):
        """[(key, entry)] newest first - for a UI list."""
        data = self._load()
        return sorted(data.items(), key=lambda kv: kv[1].get("last_used", 0), reverse=True)

    def forget(self, key):
        with _LOCK:
            data = self._load()
            data.pop(key, None)
            self._save(data)
        shutil.rmtree(self.root / key, ignore_errors=True)

    def restore_settings(self, inst, key):
        """Write the settings snapshot of a profile back into the pack's option file (old file is kept as .bak)."""
        entry = self._load().get(key)
        if not entry or not entry.get("settings"):
            return False
        path = settings_path(inst, entry["pack"])
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            shutil.copy2(path, path.with_suffix(".txt.bak"))
        path.write_text(entry["settings"], "utf-8", newline="\n")
        return True

    # ---- generic compiled-file store: any format (.hlsl .glsl .spv .dxil .bin ...) ----
    def _object_path(self, ext, parts):
        ext = ext if ext.startswith(".") else "." + ext
        ext = re.sub(r"[^.\w]", "", ext) or ".bin"
        h = hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).hexdigest()[:40]
        return self.root.parent / "objects" / ext[1:] / h[:2] / (h + ext)

    def put(self, data, ext, *parts):
        """Store compiled output. `parts` = everything the output depends on (source hash, settings key, target,
        driver ...). Different parts -> different file, so a changed setting can never hit an old result."""
        path = self._object_path(ext, parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{os.getpid()}.part")
        tmp.write_bytes(data if isinstance(data, bytes) else str(data).encode("utf-8"))
        os.replace(tmp, path)
        return path

    def get(self, ext, *parts):
        path = self._object_path(ext, parts)
        try:
            if path.is_file():
                os.utime(path)                    # recently used
                return path
        except OSError:
            pass
        return None
