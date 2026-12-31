"""Supersonic Client - backend: config, Modrinth / CurseForge APIs, instances, launching, agent."""
import filecmp
import hashlib
import json
import os
import platform
import re
import shutil
import stat
from struct import error as struct_error
import subprocess
import sys
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field, asdict
from pathlib import Path

import requests
import minecraft_launcher_lib as mll

import shader_cache as SC

try:
    from requests.adapters import HTTPAdapter, Retry
except ImportError:      # very old requests
    HTTPAdapter = Retry = None

try:
    import psutil
except ImportError:
    psutil = None

APP_DIR = Path.home() / ".supersonic"
INSTANCES_DIR = APP_DIR / "instances"
BACKUP_DIR = APP_DIR / "backups"
CACHE_DIR = APP_DIR / "cache"
MC_ROOT = APP_DIR / "minecraft"          # shared assets / libraries / versions
CONFIG_FILE = APP_DIR / "config.json"
INSTANCES_FILE = APP_DIR / "instances.json"
READY_FILE = APP_DIR / "ready.json"        # versions that are fully installed (fast launch path)
FILE_CACHE = CACHE_DIR / "files"           # content-addressed (sha1) download cache

MR_API = "https://api.modrinth.com/v2"
CF_API = "https://api.curseforge.com/v1"
UA = {"User-Agent": "greeko2030-afk/Supersonic-Client/2.7.0 (github.com/greeko2030-afk/Supersonic-Client)"}
LOADERS = ("fabric", "forge", "neoforge", "quilt")
D3D12_PREFIX = "supersonic-d3d12-"


def is_d3d12_jar(name):
    """The Supersonic D3D12 mod: always on, never listed in the UI, never disabled / removed by the launcher."""
    n = str(name).lower()
    return n.startswith(D3D12_PREFIX) and n.endswith(".jar")
CF_LOADER_ID = {"forge": 1, "fabric": 4, "quilt": 5, "neoforge": 6}
CF_CLASS = {"modpack": 4471, "mod": 6, "resourcepack": 12, "shader": 6552, "datapack": 6945}
CONTENT_DIRS = {"mod": "mods", "resourcepack": "resourcepacks", "shader": "shaderpacks", "datapack": "datapacks"}
NO_WINDOW = 0x08000000 if platform.system() == "Windows" else 0

DEFAULTS = {
    "username": "", "username_confirmed": False, "process_priority": "High", "ram_mb": 8192, "perf_mode": "Ultra (Recommended)",
    "language": "English", "theme": "Dark (Default)", "start_with_windows": False,
    "minimize_to_tray": True, "confirm_exit": True, "preload_assets": True, "smart_memory": True,
    "optimize_launcher": True, "java_version": "Auto (Recommended)", "auto_java": True, "native_libs": True,
    "renderer": "Vulkan (Zink)" if sys.platform.startswith("linux") else "OpenGL", "vulkan_mod_repo": "sabikmahmud772-max/supersonic-vulkan-mod",
    # Vulkan profile: "Auto (safe)" skips renderer-replacing mods (Sodium/Iris...), "Off (load all)" skips nothing
    "vulkan_skip_mods": "Auto (safe)", "vulkan_gl_translation": False, "zink_capture_spirv": False,
    "auto_update": True, "window_fx": True, "d3d12_glthread": False, "update_repo": "", "shared_library": True,
    "keep_launcher_open": True, "check_updates": True, "download_updates": True,
    "beta_updates": False, "analytics": False, "crash_reports": True, "download_limit": "Unlimited",
    "max_connections": 16, "verify_downloads": True, "delete_temp": "Always", "cloud_sync": True,
    "sync_devices": True, "curseforge_key": "", "selected_instance": "Supersonic Main", "servers": [],
    "website_url": "https://supersonic-client--greeko2030.replit.app",
    "github_url": "https://github.com/greeko2030-afk/Supersonic-Client",
    "discord_url": "https://discord.com",
    # Supersonic Mods: mods published in a GitHub repo are installed automatically
    "auto_custom_mods": True, "mods_repo": "greeko2030-afk/mods", "mods_branch": "",
    # Translation: OpenGL -> Direct3D 12 (Windows only). Mode: Auto / OpenGL / D3D12
    "translation_mode": "Auto", "translation_folder": "Hidden Folder (Default)",
    "engine_repo": "greeko2030-afk/Supersonic-Client",
    # Intro video shown at start-up (downloaded once from this GitHub repo, see intro.py)
    "intro_enabled": True, "intro_repo": "greeko2030-afk/Supersonic-Client", "intro_path": "",
    # SS Agent (AI crash assistant): provider = OpenRouter or Gemini, model "Auto" = detect the best one
    "ai_provider": "OpenRouter", "ai_model": "Auto", "ai_max_tokens": 2048, "ai_send_logs": True,
    "ai_openrouter_key": "", "ai_gemini_key": "",
    "shader_cache_gb": 4,           # limit of the compiled-shader profiles (see shader_cache.py)
    "d3d12_mod_url": "https://github.com/greeko2030-afk/D3d12/releases/download/v1.0.0/supersonic-d3d12-1.0.0.jar",
    "intro_sound": True,
}


# ----------------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------------
def fmt_num(n):
    n = float(n)
    for unit, div in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if n >= div:
            s = f"{n / div:.1f}"
            return (s[:-2] if s.endswith(".0") else s) + unit
    return str(int(n))


# One shared session = keep-alive connections + automatic retries (much faster than a new connection per request)
SESSION = requests.Session()
if HTTPAdapter:
    _adapter = HTTPAdapter(pool_connections=32, pool_maxsize=64,
                           max_retries=Retry(total=3, backoff_factor=0.3, status_forcelist=(429, 500, 502, 503, 504)))
    SESSION.mount("https://", _adapter)
    SESSION.mount("http://", _adapter)


def http_get(url, **kw):
    headers = dict(UA)
    headers.update(kw.pop("headers", {}))
    kw.setdefault("timeout", 15)
    return SESSION.get(url, headers=headers, **kw)


class ManualDownload(Exception):
    """CurseForge author disabled third-party downloads for this file."""

    def __init__(self, filename, mod_id=None):
        super().__init__(f"{filename} must be downloaded manually from CurseForge")
        self.filename, self.mod_id = filename, mod_id


class Seen:
    """Thread-safe 'already handled' set, used to install shared dependencies only once."""

    def __init__(self):
        self._items, self._lock = set(), threading.Lock()

    def add(self, item):
        with self._lock:
            if item in self._items:
                return False
            self._items.add(item)
            return True


def run_parallel(jobs, workers=8, on_done=None):
    """jobs: [(key, callable)]. Runs them concurrently, returns {key: (result, error)}."""
    results = {}
    with ThreadPoolExecutor(max(1, workers)) as ex:
        futures = {ex.submit(fn): key for key, fn in jobs}
        for fut in as_completed(futures):
            key = futures[fut]
            try:
                res = (fut.result(), None)
            except Exception as e:      # noqa: BLE001 - report per job, never abort the batch
                res = (None, e)
            results[key] = res
            if on_done:
                on_done(key, *res)
    return results


def file_sha1(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _link_or_copy(src, dst):
    try:
        os.link(src, dst)           # hard link: instant and uses no extra disk space
    except OSError:
        shutil.copyfile(src, dst)


def download(url, dest, sha1=None):
    """Download with: skip-if-present, sha1 content cache (instant re-installs), unique temp file (thread safe)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if sha1:
        sha1 = sha1.lower()
        if dest.exists() and file_sha1(dest) == sha1:
            return "present"
        cached = FILE_CACHE / sha1
        if cached.exists():
            dest.unlink(missing_ok=True)
            _link_or_copy(cached, dest)
            return "cache"
    tmp = dest.with_name(f"{dest.name}.{uuid.uuid4().hex[:8]}.part")
    digest = hashlib.sha1()
    try:
        with http_get(url, stream=True, timeout=30) as r:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 18):
                    f.write(chunk)
                    digest.update(chunk)
        if sha1 and digest.hexdigest() != sha1:
            raise IOError(f"Hash mismatch for {dest.name}")
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    cached = FILE_CACHE / digest.hexdigest()
    if not cached.exists():
        FILE_CACHE.mkdir(parents=True, exist_ok=True)
        try:
            _link_or_copy(dest, cached)
        except OSError:
            pass
    return "downloaded"


def clean_cache():
    """Delete cached downloads that no instance uses anymore (hard-link count 1). Returns bytes freed."""
    freed = 0
    if FILE_CACHE.exists():
        for p in FILE_CACHE.iterdir():
            try:
                st = p.stat()
                if st.st_nlink <= 1:
                    freed += st.st_size
                    p.unlink()
            except OSError:
                pass
    shutil.rmtree(CACHE_DIR / "packs", ignore_errors=True)
    return freed


def safe_join(base, rel):
    base = Path(base).resolve()
    target = (base / rel).resolve()
    if base != target and base not in target.parents:
        raise ValueError(f"Unsafe path in archive: {rel}")
    return target


def dir_size(path):
    total = 0
    for p in Path(path).rglob("*"):
        try:
            if p.is_file():
                total += p.stat().st_size
        except OSError:
            pass
    return total


def total_ram_gb():
    if psutil:
        return psutil.virtual_memory().total / 2 ** 30
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2 ** 30
    except (ValueError, OSError, AttributeError):
        return 0


def open_path(path):
    Path(path).mkdir(parents=True, exist_ok=True)
    system = platform.system()
    if system == "Windows":
        os.startfile(str(path))
    elif system == "Darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


def system_info():
    system = platform.system()
    os_name = f"{system} {platform.release()}"
    cpu, gpu = platform.processor() or "Unknown", "Unknown"
    try:
        if system == "Windows":
            build = int(platform.version().split(".")[2])
            os_name = f"Windows {'11' if build >= 22000 else '10'} {'64' if sys.maxsize > 2 ** 32 else '32'}-bit"
            import winreg
            key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0")
            cpu = winreg.QueryValueEx(key, "ProcessorNameString")[0].strip()
            out = subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 "(Get-CimInstance Win32_VideoController | Select-Object -First 1).Name"],
                capture_output=True, text=True, timeout=8, creationflags=NO_WINDOW)
            gpu = out.stdout.strip() or gpu
        elif system == "Darwin":
            cpu = subprocess.run(["sysctl", "-n", "machdep.cpu.brand_string"],
                                 capture_output=True, text=True, timeout=5).stdout.strip() or cpu
        else:
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.startswith("model name"):
                    cpu = line.split(":", 1)[1].strip()
                    break
    except Exception:
        pass
    return {"OS": os_name, "CPU": cpu, "RAM": f"{total_ram_gb():.1f} GB",
            "GPU": gpu, "Storage": f"{shutil.disk_usage(Path.home()).total / 1e9:.0f} GB"}


# ----------------------------------------------------------------------------
# Config & instances
# ----------------------------------------------------------------------------
class Config:
    def __init__(self):
        APP_DIR.mkdir(parents=True, exist_ok=True)
        self.data = json.loads(json.dumps(DEFAULTS))
        if CONFIG_FILE.exists():
            try:
                self.data.update(json.loads(CONFIG_FILE.read_text("utf-8")))
            except Exception:
                pass
        if self.data.get("java_version") == "Auto":
            self.data["java_version"] = "Auto (Recommended)"
        # older versions shipped a wrong GitHub account name in the default URL
        url = str(self.data.get("github_url", ""))
        if "github.com/greeko-afk/" in url:
            self.data["github_url"] = url.replace("github.com/greeko-afk/", "github.com/greeko2030-afk/")

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value
        self.save()

    def save(self):
        CONFIG_FILE.write_text(json.dumps(self.data, indent=2), "utf-8")

    def reset(self):
        keep = {k: self.data.get(k) for k in ("username", "curseforge_key", "selected_instance", "servers",
                                              "ai_openrouter_key", "ai_gemini_key")}
        self.data = json.loads(json.dumps(DEFAULTS))
        self.data.update(keep)
        self.save()

    def offline_uuid(self):
        raw = hashlib.md5(("OfflinePlayer:" + self.data["username"]).encode()).digest()
        return str(uuid.UUID(bytes=raw, version=3))


@dataclass
class Instance:
    name: str
    mc: str = "1.21.4"
    loader: str = "fabric"
    loader_version: str = ""
    last_played: float = 0.0
    source: str = ""
    addons: dict = field(default_factory=dict)

    @property
    def dir(self):
        return INSTANCES_DIR / re.sub(r"[^\w\- ]", "_", self.name)

    @property
    def mods_dir(self):
        return self.dir / "mods"

    def addon_files(self, name):
        """(enabled path, disabled path) of an installed addon, or (None, None). Disabled = <folder>_disabled."""
        info = self.addons.get(name)
        if not info or not info.get("filename"):
            return self._detect_addon_files(name)       # not installed by the launcher: look at the real files
        on = self.dir / info.get("dir", "mods") / info["filename"]
        return on, on.parent.parent / (on.parent.name + "_disabled") / on.name

    def _detect_addon_files(self, name):
        """A mod that is in the folder but was never recorded (modpack, copied by hand, other title)."""
        try:
            from installed import base_name, norm
            want = norm(name)
            for folder in ("mods", "mods_disabled"):
                d = self.dir / folder
                if not d.is_dir():
                    continue
                for p in d.iterdir():
                    if p.suffix.lower() == ".jar" and want and want in (norm(p.stem), base_name(p.name)):
                        return self.dir / "mods" / p.name, self.dir / "mods_disabled" / p.name
        except Exception:                                  # noqa: BLE001 - detection never breaks the UI
            pass
        return None, None

    def addon_state(self, name):
        """'on' (file in its folder), 'off' (moved to <folder>_disabled) or None (not installed)."""
        on, off = self.addon_files(name)
        if on is None:
            return None
        if on.exists():
            return "on"
        return "off" if off.exists() else None

    def has_addon(self, name):
        return self.addon_state(name) == "on"


class InstanceManager:
    def __init__(self):
        self.items = []
        try:
            self.items = [Instance(**d) for d in json.loads(INSTANCES_FILE.read_text("utf-8"))]
        except Exception:
            pass
        if not self.items:
            self.create("Supersonic Main", "1.21.4", "fabric")

    def save(self):
        INSTANCES_FILE.write_text(json.dumps([asdict(i) for i in self.items], indent=2), "utf-8")

    def get(self, name):
        return next((i for i in self.items if i.name == name), None)

    def create(self, name, mc, loader, loader_version="", source=""):
        base, n = name, 2
        while self.get(name):
            name, n = f"{base} ({n})", n + 1
        inst = Instance(name, mc, loader, loader_version, source=source)
        inst.mods_dir.mkdir(parents=True, exist_ok=True)
        self.items.append(inst)
        self.save()
        return inst

    def delete(self, inst):
        shutil.rmtree(inst.dir, ignore_errors=True)
        self.items.remove(inst)
        self.save()


def backup_instance(inst):
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    out = BACKUP_DIR / f"{inst.dir.name}-{time.strftime('%Y%m%d-%H%M%S')}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
        z.writestr("instance.json", json.dumps(asdict(inst)))
        for p in inst.dir.rglob("*"):
            rel = p.relative_to(inst.dir)
            if p.is_file() and rel.parts[0] not in ("logs", "crash-reports"):
                z.write(p, "data/" + rel.as_posix())
    return out


def restore_backup(zip_path, manager):
    with zipfile.ZipFile(zip_path) as z:
        meta = json.loads(z.read("instance.json"))
        inst = manager.create(meta["name"], meta["mc"], meta["loader"],
                              meta.get("loader_version", ""), meta.get("source", ""))
        inst.addons = meta.get("addons", {})
        for m in z.namelist():
            if m.startswith("data/") and not m.endswith("/"):
                target = safe_join(inst.dir, m[5:])
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(z.read(m))
    manager.save()
    return inst


# ----------------------------------------------------------------------------
# Modrinth
# ----------------------------------------------------------------------------
def drop_older_copies(inst, keep):
    """After installing / importing a mod jar: move other jars with the SAME mod id out of mods/ (duplicate ids crash
    Fabric). They go to mods_disabled/ so nothing is lost."""
    keep = Path(keep)
    meta = read_jar_meta(keep)
    if not meta or not meta["id"]:
        return []
    moved = []
    for other in inst.mods_dir.glob("*.jar"):
        if other == keep or other.name == keep.name or is_d3d12_jar(other.name):
            continue
        other_meta = read_jar_meta(other)
        if other_meta and other_meta["id"] == meta["id"]:
            dest = inst.dir / "mods_disabled"
            dest.mkdir(exist_ok=True)
            shutil.move(str(other), str(dest / other.name))
            moved.append(other.name)
    return moved


class Modrinth:
    _vcache = {}

    def search(self, query="", project_type="modpack", category=None, version=None,
               loader=None, sort="downloads", offset=0, limit=8):
        facets = [[f"project_type:{project_type}"]]
        if category:
            facets.append([f"categories:{category}"])
        if version:
            facets.append([f"versions:{version}"])
        if loader:
            facets.append([f"categories:{loader}"])
        r = http_get(f"{MR_API}/search", params={
            "query": query, "facets": json.dumps(facets), "index": sort, "offset": offset, "limit": limit})
        r.raise_for_status()
        data = r.json()
        return [self._norm(h) for h in data["hits"]], data["total_hits"]

    @staticmethod
    def _norm(h):
        cats = h.get("display_categories") or h.get("categories", [])
        return {
            "source": "modrinth", "id": h["project_id"], "slug": h["slug"], "title": h["title"],
            "author": h.get("author", ""), "summary": h.get("description", ""),
            "mc": (h.get("versions") or ["?"])[-1],
            "tags": [c.replace("-", " ").title() for c in cats if c not in LOADERS][:3],
            "downloads": h.get("downloads", 0), "rating": h.get("follows", 0),
            "thumb": h.get("featured_gallery") or (h.get("gallery") or [None])[0] or h.get("icon_url"),
            "icon": h.get("icon_url"), "ptype": h.get("project_type", "modpack"),
            "url": f"https://modrinth.com/{h.get('project_type', 'modpack')}/{h['slug']}",
        }

    def projects(self, slugs):
        r = http_get(f"{MR_API}/projects", params={"ids": json.dumps(slugs)})
        r.raise_for_status()
        return {p["slug"]: p for p in r.json()}

    def best_version(self, ident, mc, loader, ptype="mod"):
        key = (ident, mc, loader, ptype)
        if key in self._vcache:
            return self._vcache[key]

        def query(slug, with_version=True):
            params = {}
            if with_version:
                params["game_versions"] = json.dumps([mc])
            if ptype == "mod":
                params["loaders"] = json.dumps([loader] + (["fabric"] if loader == "quilt" else []))
            return http_get(f"{MR_API}/project/{slug}/version", params=params)

        slug = ident
        r = query(slug)
        if r.status_code == 404:
            hits, _ = self.search(ident, ptype, limit=1)
            if not hits:
                return None
            slug = hits[0]["slug"]
            r = query(slug)
        r.raise_for_status()
        versions = r.json()
        if not versions and ptype != "mod":     # resource packs / shaders usually still work on nearby versions
            r = query(slug, with_version=False)
            r.raise_for_status()
            versions = r.json()
        version = next((v for v in versions if v["version_type"] == "release"), versions[0]) if versions else None
        self._vcache[key] = version
        return version

    def get_version(self, version_id):
        r = http_get(f"{MR_API}/version/{version_id}")
        r.raise_for_status()
        return r.json()

    def versions(self, slug, mc=None, loader=None, ptype="mod"):
        """All versions of a project (newest first) for the version picker. mc/loader None = do not filter."""
        params = {}
        if mc:
            params["game_versions"] = json.dumps([mc])
        if loader and ptype == "mod":
            params["loaders"] = json.dumps([loader] + (["fabric"] if loader == "quilt" else []))
        r = http_get(f"{MR_API}/project/{slug}/version", params=params)
        r.raise_for_status()
        return [{"id": v["id"], "number": v["version_number"], "name": v.get("name", ""), "type": v["version_type"],
                 "mc": v["game_versions"], "loaders": v["loaders"], "date": v["date_published"], "raw": v}
                for v in r.json()]

    @staticmethod
    def dest_for(inst, ptype, world=None):
        """Folder a content type is installed into (datapacks live inside a world)."""
        if ptype == "datapack":
            return inst.dir / "saves" / (world or "") / "datapacks"
        return inst.dir / CONTENT_DIRS[ptype]

    def install_mod(self, ident, inst, status=lambda s: None, seen=None, ptype="mod", version=None, world=None):
        """Install a project (+ required dependencies at the EXACT versions they ask for). Returns file info or None.

        `version` = a Modrinth version object to install exactly that build (custom version install).
        """
        seen = seen if seen is not None else Seen()
        version = version or self.best_version(ident, inst.mc, inst.loader, ptype)
        if not version:
            return None
        if ptype == "mod":
            for dep in version.get("dependencies", []):
                pid, vid = dep.get("project_id"), dep.get("version_id")
                if dep.get("dependency_type") != "required" or not (pid or vid) or not seen.add(("mr", pid or vid, vid)):
                    continue
                if vid:                                       # the mod asks for one specific build: honour it
                    try:
                        dep_version = self.get_version(vid)
                    except requests.RequestException:
                        dep_version = None
                    if dep_version:
                        self.install_mod(dep_version["project_id"], inst, status, seen, "mod", version=dep_version)
                        continue
                if pid:
                    self.install_mod(pid, inst, status, seen)
        f = next((x for x in version["files"] if x.get("primary")), version["files"][0])
        status(f"Downloading {f['filename']}...")
        dest = self.dest_for(inst, ptype, world) / f["filename"]
        download(f["url"], dest, f["hashes"].get("sha1"))
        if ptype == "mod":
            drop_older_copies(inst, dest)
        return {"filename": f["filename"], "version": version["version_number"], "source": "modrinth",
                "dir": str(dest.parent.relative_to(inst.dir)), "version_id": version["id"],
                "project_id": version.get("project_id", "")}

    def check_updates(self, inst, jars, ptype="mod"):
        """Which installed files have a newer Modrinth build for this instance? Returns {path: version_object}."""
        if not jars:
            return {}
        hashes = {file_sha1(p): p for p in jars}
        body = {"hashes": list(hashes), "algorithm": "sha1", "game_versions": [inst.mc]}
        if ptype == "mod":                      # packs / shaders have no loader
            body["loaders"] = [inst.loader] + (["fabric"] if inst.loader == "quilt" else [])
        r = SESSION.post(f"{MR_API}/version_files/update", json=body, headers=UA, timeout=20)
        r.raise_for_status()
        updates = {}
        for sha, version in r.json().items():
            if sha not in hashes:
                continue
            files = version.get("files", [])
            if files and all(f["hashes"].get("sha1") != sha for f in files):
                updates[hashes[sha]] = version
        return updates

    def addon_info(self, slug, mc, loader):
        p = http_get(f"{MR_API}/project/{slug}").json()
        info = {"title": p["title"], "description": p["description"], "icon": p.get("icon_url"),
                "version": "N/A", "author": "-"}
        try:
            v = self.best_version(slug, mc, loader)
            info["version"] = v["version_number"] if v else "N/A"
        except Exception:
            pass
        try:
            members = http_get(f"{MR_API}/project/{slug}/members").json()
            info["author"] = next((m["user"]["username"] for m in members if m.get("role") == "Owner"),
                                  members[0]["user"]["username"])
        except Exception:
            pass
        return info


# ----------------------------------------------------------------------------
# CurseForge (needs a free API key from console.curseforge.com)
# ----------------------------------------------------------------------------
class CurseForge:
    def __init__(self, cfg):
        self.cfg = cfg

    def key(self):
        return (self.cfg.get("curseforge_key", "") or os.environ.get("CURSEFORGE_API_KEY", "")).strip()

    def has_key(self):
        return bool(self.key())

    def _headers(self):
        key = self.key()
        if not key:
            raise RuntimeError("CurseForge API key missing. Settings > Metadata Sources > Configure "
                               "(free key: console.curseforge.com)")
        return {"x-api-key": key, "Accept": "application/json"}

    def get(self, path, **params):
        r = http_get(CF_API + path, params=params, headers=self._headers())
        r.raise_for_status()
        return r.json()

    def post(self, path, body):
        r = requests.post(CF_API + path, json=body, headers={**UA, **self._headers()}, timeout=30)
        r.raise_for_status()
        return r.json()

    def search(self, query="", sort=2, version=None, loader=None, offset=0, limit=8, ptype="modpack"):
        params = {"gameId": 432, "classId": CF_CLASS[ptype], "searchFilter": query, "sortField": sort,
                  "sortOrder": "desc", "index": offset, "pageSize": limit}
        if version:
            params["gameVersion"] = version
        if loader and ptype in ("mod", "modpack"):
            params["modLoaderType"] = CF_LOADER_ID.get(loader)
        data = self.get("/mods/search", **params)
        return [self._norm(m, ptype) for m in data["data"]], data["pagination"]["totalCount"]

    def best_file(self, mod_id, mc, loader, ptype="mod"):
        params = {"pageSize": 20}
        if mc:
            params["gameVersion"] = mc
        if ptype == "mod" and loader in CF_LOADER_ID:
            params["modLoaderType"] = CF_LOADER_ID[loader]
        files = self.get(f"/mods/{mod_id}/files", **params)["data"]
        if not files and ptype != "mod":
            params.pop("gameVersion", None)
            files = self.get(f"/mods/{mod_id}/files", **params)["data"]
        files = [f for f in files if f.get("isAvailable", True)]
        files.sort(key=lambda f: f.get("fileDate", ""), reverse=True)     # newest first
        files.sort(key=lambda f: f.get("releaseType", 3) != 1)            # stable: releases before beta/alpha
        return files[0] if files else None

    def files(self, mod_id, mc=None, loader=None, ptype="mod"):
        """Files of a CurseForge project for the version picker (newest first). mc/loader None = no filter."""
        params = {"pageSize": 50}
        if mc:
            params["gameVersion"] = mc
        if loader and ptype == "mod" and loader in CF_LOADER_ID:
            params["modLoaderType"] = CF_LOADER_ID[loader]
        files = [f for f in self.get(f"/mods/{mod_id}/files", **params)["data"] if f.get("isAvailable", True)]
        files.sort(key=lambda f: f.get("fileDate", ""), reverse=True)
        return [{"id": f["id"], "number": f.get("displayName") or f["fileName"], "name": f["fileName"],
                 "type": {1: "release", 2: "beta", 3: "alpha"}.get(f.get("releaseType", 3), "alpha"),
                 "mc": [g for g in f.get("gameVersions", []) if g[:1].isdigit()],
                 "loaders": [g.lower() for g in f.get("gameVersions", []) if g.lower() in LOADERS],
                 "date": f.get("fileDate", ""), "raw": f} for f in files]

    def install_mod(self, mod_id, inst, ptype="mod", status=lambda s: None, seen=None, file=None, world=None):
        seen = seen if seen is not None else Seen()
        f = file or self.best_file(mod_id, inst.mc, inst.loader, ptype)
        if not f:
            return None
        url = f.get("downloadUrl")
        if not url:
            raise ManualDownload(f["fileName"], mod_id)
        if ptype == "mod":
            for dep in f.get("dependencies", []):
                if dep.get("relationType") == 3 and seen.add(("cf", dep["modId"])):     # 3 = required dependency
                    try:
                        self.install_mod(dep["modId"], inst, "mod", status, seen)
                    except ManualDownload:
                        status("A dependency needs manual download from CurseForge")
        sha1 = next((h["value"] for h in f.get("hashes", []) if h.get("algo") == 1), None)
        status(f"Downloading {f['fileName']}...")
        dest = Modrinth.dest_for(inst, ptype, world) / f["fileName"]
        download(url, dest, sha1)
        if ptype == "mod":
            drop_older_copies(inst, dest)
        return {"filename": f["fileName"], "version": f.get("displayName", ""),
                "source": "curseforge", "dir": str(dest.parent.relative_to(inst.dir))}

    @staticmethod
    def _norm(m, ptype="modpack"):
        idx = (m.get("latestFilesIndexes") or [{}])[0]
        shots = m.get("screenshots") or []
        logo = (m.get("logo") or {}).get("thumbnailUrl")
        return {
            "source": "curseforge", "id": m["id"], "slug": m["slug"], "title": m["name"],
            "author": (m.get("authors") or [{}])[0].get("name", ""), "summary": m.get("summary", ""),
            "mc": idx.get("gameVersion", "?"), "file_id": idx.get("fileId"),
            "tags": [c["name"] for c in m.get("categories", [])][:3],
            "downloads": m.get("downloadCount", 0), "rating": m.get("thumbsUpCount", 0),
            "thumb": shots[0]["thumbnailUrl"] if shots else logo, "icon": logo, "ptype": ptype,
            "url": (m.get("links") or {}).get("websiteUrl") or f"https://www.curseforge.com/minecraft/search?search={m['name']}",
        }


# ----------------------------------------------------------------------------
# Store: one API over Modrinth + CurseForge
# ----------------------------------------------------------------------------
class Store:
    def __init__(self, mr, cf):
        self.mr, self.cf = mr, cf

    def search_all(self, query, ptype, mc=None, loader=None, limit=12):
        """Search both sources in parallel. Returns (merged_items, notes)."""
        mod_loader = loader if ptype == "mod" else None
        jobs = [("modrinth", lambda: self.mr.search(query, ptype, None, mc, mod_loader, "relevance", 0, limit)[0])]
        if self.cf.has_key():
            jobs.append(("curseforge", lambda: self.cf.search(query, 1, mc, mod_loader, 0, limit, ptype)[0]))
        results = run_parallel(jobs, 2)
        notes, lists = [], []
        for src in ("modrinth", "curseforge"):
            if src in results:
                items, err = results[src]
                lists.append(items or [])
                if err:
                    notes.append(f"{src.title()}: {err}")
        if not self.cf.has_key():
            notes.append("Add a CurseForge API key in Settings to include CurseForge results.")
        merged, seen = [], set()
        for i in range(max((len(x) for x in lists), default=0)):      # interleave sources
            for items in lists:
                if i < len(items) and items[i]["title"].lower() not in seen:
                    seen.add(items[i]["title"].lower())
                    merged.append(items[i])
        return merged, notes

    def install(self, item, inst, status=lambda s: None, seen=None, version=None, world=None):
        """Install a search result. `version` = an entry from versions() to pin one exact build."""
        if item["source"] == "modrinth":
            return self.mr.install_mod(item["id"], inst, status, seen, item["ptype"],
                                       version=version["raw"] if version else None, world=world)
        return self.cf.install_mod(item["id"], inst, item["ptype"], status, seen,
                                   file=version["raw"] if version else None, world=world)

    def versions(self, item, inst=None, any_minecraft=False):
        """Versions of a result / addon for the picker. any_minecraft=True lists builds for every Minecraft version."""
        mc = None if any_minecraft or not inst else inst.mc
        loader = None if any_minecraft or not inst else inst.loader
        if item["source"] == "modrinth":
            return self.mr.versions(item["slug"] if item.get("slug") else item["id"], mc, loader, item["ptype"])
        return self.cf.files(item["id"], mc, loader, item["ptype"])

    def install_addon(self, name, slug, inst, seen=None, status=lambda s: None):
        """Catalog addon: Modrinth first, CurseForge as fallback (when a key is configured)."""
        try:
            info = self.mr.install_mod(slug, inst, status, seen)
        except requests.RequestException:
            if not self.cf.has_key():
                raise
            info = None
        if info or not self.cf.has_key():
            return info
        hits, _ = self.cf.search(name.split(" (")[0], 1, inst.mc, inst.loader, 0, 5, "mod")
        hit = next((h for h in hits if h["slug"] == slug or h["title"].lower() == name.lower()), None)
        return self.cf.install_mod(hit["id"], inst, "mod", status, seen) if hit else None


# ----------------------------------------------------------------------------
# Modpack installer (.mrpack from Modrinth, manifest.zip from CurseForge)
# ----------------------------------------------------------------------------
class PackInstaller:
    def __init__(self, cfg, instances, cf):
        self.cfg, self.instances, self.cf = cfg, instances, cf

    @staticmethod
    def pick_modrinth_version(versions, mc=None, loader=None):
        """Newest release that fits the chosen Minecraft version / loader (beta, alpha only when nothing else)."""
        def fits(v):
            return (not mc or mc in v.get("game_versions", [])) and (not loader or loader in v.get("loaders", []))
        for kind in ("release", "beta", "alpha"):
            hit = next((v for v in versions if v["version_type"] == kind and fits(v)), None)
            if hit:
                return hit
        if mc or loader:
            raise RuntimeError("No build of this modpack for " + " / ".join(x for x in (mc, loader) if x))
        return versions[0]

    def install(self, pack, status, progress, version=None, mc=None, loader=None):
        """Returns (instance, skipped_files).
        version = an entry of Store.versions() = that exact build; else the newest build for mc / loader (if given)."""
        status(f"Resolving {pack['title']}...")
        if pack["source"] == "modrinth":
            if version:
                v = version["raw"]
            else:
                r = http_get(f"{MR_API}/project/{pack['id']}/version")
                r.raise_for_status()
                versions = r.json()
                if not versions:
                    raise RuntimeError("No downloadable version found")
                v = self.pick_modrinth_version(versions, mc, loader)
            f = next((x for x in v["files"] if x.get("primary")), v["files"][0])
            tmp = CACHE_DIR / "packs" / f["filename"]
            status(f"Downloading {f['filename']}...")
            download(f["url"], tmp, f["hashes"].get("sha1"))
            return self.install_mrpack(tmp, pack["title"], status, progress)
        file_id = pack.get("file_id")
        if version:
            file_id = version["id"]
        elif mc:                                               # newest CurseForge file for that Minecraft version
            hit = next(iter(self.cf.files(pack["id"], mc, loader, "modpack")), None)
            if not hit:
                raise RuntimeError(f"No build of this modpack for {mc}")
            file_id = hit["id"]
        info = self.cf.get(f"/mods/{pack['id']}/files/{file_id}")["data"]
        url = info.get("downloadUrl") or self.cf.get(
            f"/mods/{pack['id']}/files/{file_id}/download-url")["data"]
        tmp = CACHE_DIR / "packs" / info["fileName"]
        status(f"Downloading {info['fileName']}...")
        download(url, tmp)
        return self._cf_zip(tmp, pack["title"], status, progress)

    def import_file(self, path, status, progress):
        path = Path(path)
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
        if "modrinth.index.json" in names:
            return self.install_mrpack(path, path.stem, status, progress)
        if "manifest.json" in names:
            return self._cf_zip(path, path.stem, status, progress)
        raise ValueError("Unsupported file. Use a Modrinth .mrpack or a CurseForge modpack .zip")

    def install_mrpack(self, path, name, status, progress):
        with zipfile.ZipFile(path) as z:
            index = json.loads(z.read("modrinth.index.json"))
            deps = index.get("dependencies", {})
            loader, lver = "vanilla", ""
            for key, value in deps.items():
                if key != "minecraft":
                    loader, lver = key.replace("-loader", ""), value
            inst = self.instances.create(name or index.get("name", "Modpack"),
                                         deps.get("minecraft", "1.21.4"), loader, lver, source="modrinth")
            try:
                files = [f for f in index["files"] if f.get("env", {}).get("client") != "unsupported"]
                items = [(f["path"], f["downloads"][0], f.get("hashes", {}).get("sha1")) for f in files]
                self._fetch_all(items, inst.dir, status, progress)
                for prefix in ("overrides/", "client-overrides/"):
                    self._extract(z, prefix, inst.dir)
            except Exception:
                self.instances.delete(inst)
                raise
        return inst, []

    def _cf_zip(self, path, title, status, progress):
        with zipfile.ZipFile(path) as z:
            man = json.loads(z.read("manifest.json"))
            mc = man["minecraft"]["version"]
            loaders = man["minecraft"].get("modLoaders") or [{"id": "vanilla-"}]
            loader, _, lver = loaders[0]["id"].partition("-")
            inst = self.instances.create(title or man.get("name", "Modpack"), mc, loader, lver,
                                         source="curseforge")
            items, skipped = [], []
            try:
                ids = [f["fileID"] for f in man["files"]]
                status("Resolving CurseForge files...")
                for i in range(0, len(ids), 200):
                    for d in self.cf.post("/mods/files", {"fileIds": ids[i:i + 200]})["data"]:
                        if d.get("downloadUrl"):
                            sub = "mods" if d["fileName"].endswith(".jar") else "resourcepacks"
                            items.append((f"{sub}/{d['fileName']}", d["downloadUrl"], None))
                        else:
                            skipped.append(d["fileName"])
                self._fetch_all(items, inst.dir, status, progress)
                self._extract(z, man.get("overrides", "overrides") + "/", inst.dir)
            except Exception:
                self.instances.delete(inst)
                raise
        return inst, skipped

    def _fetch_all(self, items, base, status, progress):
        total, done = max(len(items), 1), 0
        verify = self.cfg.get("verify_downloads", True)

        def one(item):
            rel, url, sha = item
            download(url, safe_join(base, rel), sha if verify else None)

        with ThreadPoolExecutor(int(self.cfg.get("max_connections", 16))) as ex:
            for fut in as_completed([ex.submit(one, it) for it in items]):
                fut.result()
                done += 1
                progress(done / total)
                status(f"Downloading files {done}/{len(items)}")

    @staticmethod
    def _extract(z, prefix, dest):
        for m in z.namelist():
            if m.startswith(prefix) and not m.endswith("/"):
                target = safe_join(dest, m[len(prefix):])
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(z.read(m))


# ----------------------------------------------------------------------------
# Supersonic D3D12 mod: one jar from a GitHub release, kept in every instance of a supported version
# ----------------------------------------------------------------------------
D3D12_MC = ("26.1", "26.1.1", "26.1.2", "26.2", "26.3",
            "1.21", "1.21.1", "1.21.2", "1.21.3", "1.21.4", "1.21.5", "1.21.6", "1.21.7", "1.21.8", "1.21.9",
            "1.21.10", "1.21.11")
D3D12_LOADERS = ("fabric", "quilt", "neoforge")          # the jar ships fabric.mod.json and neoforge.mods.toml


class D3D12Mod:
    """Installs / updates the Supersonic D3D12 mod in instances whose Minecraft version it supports.

    - downloaded once into the cache, then copied (offline start-ups keep working)
    - installed only when no supersonic-d3d12-*.jar exists yet: an existing jar is never replaced or removed
    - the mod cannot be switched off: a copy in mods_disabled is moved back; the UI never lists it
    """

    def __init__(self, cfg):
        self.cfg = cfg

    @property
    def url(self):
        return str(self.cfg.get("d3d12_mod_url") or "").strip()

    def supported(self, inst):
        return inst.mc in D3D12_MC and inst.loader in D3D12_LOADERS

    @staticmethod
    def _valid(path):
        try:
            with zipfile.ZipFile(path) as z:
                return "fabric.mod.json" in z.namelist()
        except (OSError, zipfile.BadZipFile):
            return False

    def cached_jar(self, status=lambda s: None):
        """Path of the jar in the cache, downloading it when needed. None when it cannot be had (offline)."""
        name = self.url.rsplit("/", 1)[-1].split("?")[0]
        if not self.url or not name.endswith(".jar"):
            return None
        cached = CACHE_DIR / "d3d12mod" / name
        if cached.is_file() and self._valid(cached):
            return cached
        status("Downloading the Supersonic D3D12 mod...")
        try:
            download(self.url, cached)
        except Exception:                                      # noqa: BLE001 - offline: play without it
            cached.unlink(missing_ok=True)
            return None
        if not self._valid(cached):
            cached.unlink(missing_ok=True)
            return None
        return cached

    def ensure(self, inst, status=lambda s: None):
        """-> 'installed' | 'present' | 'restored' | 'skipped' (never raises for network problems).
        An existing supersonic-d3d12-*.jar in mods/ is left exactly as it is; one found in mods_disabled/ is moved back."""
        if not self.supported(inst):
            return "skipped"
        if inst.mods_dir.is_dir() and any(inst.mods_dir.glob(D3D12_PREFIX + "*.jar")):
            return "present"
        disabled = inst.dir / "mods_disabled"
        off = sorted(disabled.glob(D3D12_PREFIX + "*.jar")) if disabled.is_dir() else []
        if off:                                               # it cannot stay off: bring the same file back
            inst.mods_dir.mkdir(parents=True, exist_ok=True)
            shutil.move(str(off[-1]), str(inst.mods_dir / off[-1].name))
            return "restored"
        jar = self.cached_jar(status)
        if not jar:
            return "skipped"
        inst.mods_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(jar, inst.mods_dir / jar.name)
        return "installed"


# ----------------------------------------------------------------------------
# Vulkan profile: a separate game folder, so the main mods/ folder is never touched
# ----------------------------------------------------------------------------
VULKAN_CACHE = CACHE_DIR / "vulkan"                      # translated shaders (SPIR-V) + downloaded Vulkan jars
VULKAN_SHARED = ("saves", "resourcepacks", "shaderpacks", "screenshots", "config", "options.txt", "servers.dat")
# mods that replace Minecraft's OpenGL renderer: they cannot run next to a Vulkan renderer
VULKAN_BLOCK = ("sodium", "iris", "embeddium", "rubidium", "oculus", "optifine", "canvas", "indium",
                "reeses-sodium-options", "immediatelyfast", "supersonic-d3d12")

ZINK_DRIVER_CACHE_BYTES = 8 * 1024 ** 3
SKIP_AUTO = "Auto (safe)"
SKIP_OFF = "Off (load all)"
TRANSLATED_MAX_BYTES = 2 * 1024 ** 3                     # translated-shader cache is pruned above this size
TRANSLATED_MAX_AGE_DAYS = 45


def vulkan_skips(jar_name, policy):
    """True when a mod jar must stay out of the Vulkan profile (it is never deleted, only not linked)."""
    if str(policy or SKIP_AUTO).lower().startswith("off"):
        return False
    return jar_name.lower().startswith(VULKAN_BLOCK)


def shader_settings_fingerprint(game_dir):
    """Hash of everything that changes what a shader pack compiles to: the packs themselves (name/size/mtime),
    their option files (shaderpacks/<pack>.txt) and the selected pack (config/iris.properties, optionsshaders.txt).
    A different value means 'shader settings changed -> translate again'."""
    h = hashlib.sha256()
    sp = Path(game_dir) / "shaderpacks"
    if sp.is_dir():
        for p in sorted(sp.iterdir(), key=lambda x: x.name):
            try:
                if p.is_file() and p.suffix.lower() in (".txt", ".zip"):
                    st = p.stat()
                    h.update(f"{p.name}|{st.st_size}|".encode())
                    if p.suffix.lower() == ".txt":          # option file: content matters, not the mtime
                        h.update(p.read_bytes())
                    else:
                        h.update(str(int(st.st_mtime)).encode())
                elif p.is_dir():
                    newest = max((q.stat().st_mtime for q in p.rglob("*") if q.is_file()), default=0)
                    h.update(f"{p.name}/|{int(newest)}".encode())
            except OSError:
                continue
    for rel in ("config/iris.properties", "optionsshaders.txt"):
        f = Path(game_dir) / rel
        try:
            if f.is_file():
                h.update(rel.encode() + f.read_bytes())
        except OSError:
            continue
    return h.hexdigest()[:16]


def prune_translated_cache(root, max_bytes=TRANSLATED_MAX_BYTES, max_age_days=TRANSLATED_MAX_AGE_DAYS, now=None,
                           pattern="*.spv"):
    """Cache entries are named by the hash of their source, so an entry of an old shader setting is never read
    again. Remove the ones not touched for max_age_days, then the oldest until the folder fits max_bytes."""
    root = Path(root)
    if not root.is_dir():
        return 0
    now = now if now is not None else time.time()
    files = []
    for p in root.rglob(pattern):
        try:
            if not p.is_file():
                continue
            st = p.stat()
            files.append((st.st_mtime, st.st_size, p))
        except OSError:
            continue
    removed = 0
    keep = []
    for mtime, size, p in files:
        if now - mtime > max_age_days * 86400:
            try:
                p.unlink()
                removed += 1
            except OSError:
                keep.append((mtime, size, p))
        else:
            keep.append((mtime, size, p))
    total = sum(x[1] for x in keep)
    for mtime, size, p in sorted(keep):
        if total <= max_bytes:
            break
        try:
            p.unlink()
            total -= size
            removed += 1
        except OSError:
            pass
    return removed


# GL functions VulkanMod itself emulates (Mixins on LWJGL's GL11/GL14/GL15/GL30 + GlStateManager, VulkanMod dev branch).
# Any other direct LWJGL GL call from a mod reaches a window that has no OpenGL context under VulkanMod.
VULKANMOD_GL = {
    "GL11": {"glBindTexture", "glBlendFunc", "glClear", "glClearColor", "glClearDepth", "glCopyTexSubImage2D",
             "glDeleteTextures", "glDepthFunc", "glDepthMask", "glDisable", "glEnable", "glFinish", "glGenTextures",
             "glGetError", "glGetInteger", "glGetTexImage", "glGetTexLevelParameteri", "glGetTexParameteri", "glHint",
             "glIsEnabled", "glLineWidth", "glPixelStorei", "glPolygonOffset", "glScissor", "glTexImage2D",
             "glTexParameterf", "glTexParameteri", "glTexSubImage2D", "glViewport"},
    "GL14": {"glBlendFuncSeparate"},
    "GL15": {"glBindBuffer", "glBufferData", "glDeleteBuffers", "glGenBuffers", "glMapBuffer", "glUnmapBuffer"},
    "GL30": {"glBindFramebuffer", "glBindRenderbuffer", "glBlitFramebuffer", "glCheckFramebufferStatus",
             "glDeleteFramebuffers", "glDeleteRenderbuffers", "glFramebufferRenderbuffer", "glFramebufferTexture2D",
             "glGenFramebuffers", "glGenRenderbuffers", "glGenerateMipmap", "glRenderbufferStorage"},
}
_GL_OWNER = re.compile(r"^org/lwjgl/opengl/(GL\d+C?|ARB\w+|EXT\w+|NV\w+|KHR\w+|AMD\w+|INTEL\w+)$")


def class_gl_calls(data):
    """Direct LWJGL OpenGL calls of one .class file -> {"GL20.glUseProgram", ...}. Reads the constant pool only."""
    import struct
    if data[:4] != b"\xca\xfe\xba\xbe":
        return set()
    count = struct.unpack(">H", data[8:10])[0]
    pos, i = 10, 1
    utf, cls, nat, refs = {}, {}, {}, []
    while i < count:
        tag = data[pos]
        if tag == 1:
            ln = struct.unpack(">H", data[pos + 1:pos + 3])[0]
            utf[i] = data[pos + 3:pos + 3 + ln].decode("utf-8", "replace")
            pos += 3 + ln
        elif tag in (3, 4):
            pos += 5
        elif tag in (5, 6):
            pos += 9
            i += 1
        elif tag == 7:
            cls[i] = struct.unpack(">H", data[pos + 1:pos + 3])[0]
            pos += 3
        elif tag in (8, 16, 19, 20):
            pos += 3
        elif tag in (9, 10, 11):
            if tag != 9:
                refs.append(struct.unpack(">HH", data[pos + 1:pos + 5]))
            pos += 5
        elif tag == 12:
            nat[i] = struct.unpack(">HH", data[pos + 1:pos + 5])
            pos += 5
        elif tag == 15:
            pos += 4
        elif tag in (17, 18):
            pos += 5
        else:
            return set()
        i += 1
    out = set()
    for c, n in refs:
        owner = utf.get(cls.get(c), "")
        m = _GL_OWNER.match(owner)
        name = utf.get(nat.get(n, (0, 0))[0], "")
        if m and name.startswith("gl"):
            out.add(f"{m.group(1).rstrip('C') if m.group(1).startswith('GL') else m.group(1)}.{name}")
    return out


def jar_gl_calls(path, _depth=0):
    """All direct OpenGL calls in a mod jar (also jar-in-jar)."""
    import io
    found = set()
    try:
        with zipfile.ZipFile(path) as z:
            for info in z.infolist():
                n = info.filename
                if n.endswith(".class") and info.file_size < 4_000_000:
                    data = z.read(n)
                    if b"org/lwjgl/opengl/" in data:
                        found |= class_gl_calls(data)
                elif n.endswith(".jar") and _depth == 0 and info.file_size < 80_000_000:
                    found |= jar_gl_calls(io.BytesIO(z.read(n)), 1)
    except (OSError, zipfile.BadZipFile, struct_error):
        pass
    return found


def vulkan_unsupported_calls(calls):
    """Calls VulkanMod does not emulate (these only work with OpenGL or Zink)."""
    return sorted(c for c in calls if c.split(".", 1)[1] not in VULKANMOD_GL.get(c.split(".", 1)[0], ()))


class VulkanProfile:
    """Renderer = Vulkan: builds <instance>/vulkan/ (own mods/, shared worlds & settings) and returns it.

    - OpenGL profile: unchanged, uses <instance>/mods exactly as before
    - Vulkan profile: VulkanMod (renderer, from Modrinth) + the Supersonic Vulkan mod (shader translation + cache)
      + a copy/link of your own mods, minus OpenGL-renderer mods (they are only skipped, never deleted)
    """

    def __init__(self, cfg):
        self.cfg = cfg

    def enabled(self):
        r = str(self.cfg.get("renderer") or "OpenGL").lower()
        return r.startswith("vulkan") and "zink" not in r

    def supported(self, inst):
        return inst.loader == "fabric" and inst.mc.startswith("1.21")

    @staticmethod
    def _link_dir(src, dst):
        """dst -> src (symlink; on Windows a junction). Real data stays in the main folder."""
        if dst.is_symlink() or dst.exists():
            return
        try:
            os.symlink(src, dst, target_is_directory=src.is_dir())
        except OSError:
            if platform.system() == "Windows" and src.is_dir():
                subprocess.run(["cmd", "/c", "mklink", "/J", str(dst), str(src)],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
            elif src.is_file():
                shutil.copy2(src, dst)

    @staticmethod
    def compat(jar):
        """Direct OpenGL calls VulkanMod cannot emulate, for one mod jar. Result cached per jar content (own cache)."""
        cdir = VULKAN_CACHE / "compat"
        try:
            key = file_sha1(jar)
            f = cdir / f"{key}.json"
            if f.is_file():
                return json.loads(f.read_text("utf-8"))["unsupported"]
        except OSError:
            key, f = None, None
        bad = vulkan_unsupported_calls(jar_gl_calls(jar))
        if f is not None:
            try:
                cdir.mkdir(parents=True, exist_ok=True)
                f.write_text(json.dumps({"jar": jar.name, "unsupported": bad}), "utf-8")
            except OSError:
                pass
        return bad

    def _modrinth_jar(self, slug, mc, status):
        """Newest Fabric build of a Modrinth project for this Minecraft version -> cached jar path, or None."""
        r = http_get(f"{MR_API}/project/{slug}/version",
                     params={"loaders": '["fabric"]', "game_versions": json.dumps([mc])}, timeout=20)
        r.raise_for_status()
        for ver in r.json():
            files = ver.get("files") or []
            f = next((x for x in files if x.get("primary")), files[0] if files else None)
            if f and f["filename"].endswith(".jar"):
                dest = VULKAN_CACHE / "jars" / f"{slug}-{mc}" / f["filename"]
                if not dest.is_file():
                    status(f"Downloading {slug} for {mc}...")
                    download(f["url"], dest, sha1=(f.get("hashes") or {}).get("sha1"))
                return dest
        return None

    def _github_jar(self, mc, status):
        """supersonic-vulkan-mod release 'mc-<version>' -> cached jar path, or None."""
        repo = str(self.cfg.get("vulkan_mod_repo") or "").strip()
        if not repo:
            return None
        r = http_get(f"https://api.github.com/repos/{repo}/releases/tags/mc-{mc}", timeout=20)
        if r.status_code != 200:
            return None
        asset = next((a for a in r.json().get("assets", []) if a["name"].endswith(".jar")
                      and not a["name"].endswith(("-sources.jar", "-dev.jar"))), None)
        if not asset:
            return None
        dest = VULKAN_CACHE / "jars" / f"supersonic-vulkan-{mc}" / asset["name"]
        if not dest.is_file():
            status("Downloading the Supersonic Vulkan mod...")
            download(asset["browser_download_url"], dest)
        return dest

    def prepare(self, inst, status):
        """-> (game_dir, extra_jvm_args) or None (= start with OpenGL as usual)."""
        if not (self.enabled() and self.supported(inst)):
            return None
        try:
            vk = self._modrinth_jar("vulkanmod", inst.mc, status)
        except Exception as exc:                          # noqa: BLE001 - offline / API down
            status(f"Vulkan: cannot reach Modrinth ({exc}); starting with OpenGL")
            return None
        if not vk:
            status(f"Vulkan renderer has no build for Minecraft {inst.mc}; starting with OpenGL")
            return None
        try:
            ours = self._github_jar(inst.mc, status)      # optional: the game still runs on VulkanMod alone
        except Exception:                                 # noqa: BLE001
            ours = None

        vdir = inst.dir / "vulkan"
        mods = vdir / "mods"
        mods.mkdir(parents=True, exist_ok=True)
        for old in mods.iterdir():                        # rebuild: only files WE put here, never the main folder
            if old.is_symlink() or old.is_file():
                old.unlink()
        skipped = 0
        replacers = []                                    # renderer mods loaded anyway (skip = Off)
        risky = {}
        if inst.mods_dir.is_dir():
            for jar in sorted(inst.mods_dir.glob("*.jar")):
                if vulkan_skips(jar.name, self.cfg.get("vulkan_skip_mods")):
                    skipped += 1
                    continue
                if jar.name.lower().startswith(VULKAN_BLOCK):
                    replacers.append(jar.name)
                try:
                    bad = self.compat(jar)
                    if bad:
                        risky[jar.name] = bad
                except Exception:                         # noqa: BLE001 - a scan problem never blocks a mod
                    pass
                try:
                    os.symlink(jar, mods / jar.name)
                except OSError:
                    _link_or_copy(jar, mods / jar.name)
        try:
            (vdir / "compat_report.json").write_text(json.dumps(risky, indent=2), "utf-8")
        except OSError:
            pass
        if risky:
            names = ", ".join(sorted(n.rsplit(".", 1)[0] for n in risky)[:4])
            status(f"Vulkan: {len(risky)} mod(s) call OpenGL directly ({names}...). If one misbehaves use Renderer = Vulkan (Zink)")
        for jar in (vk, ours):
            if jar:
                _link_or_copy(jar, mods / jar.name)
        for name in VULKAN_SHARED:                        # same worlds, packs and settings as the OpenGL profile
            src = inst.dir / name
            if name in ("options.txt", "servers.dat") and not src.exists():
                continue
            if name not in ("options.txt", "servers.dat"):
                src.mkdir(parents=True, exist_ok=True)
            self._link_dir(src, vdir / name)
        if skipped:
            status(f"Vulkan: {skipped} OpenGL-renderer mod(s) skipped (kept in your mods folder)")
        if replacers:
            status(f"Vulkan: loading {len(replacers)} renderer mod(s) next to VulkanMod (skip = Off). "
                   "Sodium/Iris replace the same renderer, so the game may fail to start")
        cache = VULKAN_CACHE / "translated"
        cache.mkdir(parents=True, exist_ok=True)
        args = ["-Dsupersonic.renderer=vulkan", f"-Dsupersonic.cache={cache}"]
        if self.cfg.get("vulkan_gl_translation"):          # direct LWJGL GL calls of mods -> GL emulation
            args.append("-Dsupersonic.glshim=true")
        # shader settings (pack, option file, selected pack) changed since the last start -> translate again.
        # Old entries are never read again (the cache key is the hash of the source) and are pruned by age/size.
        try:
            fp = shader_settings_fingerprint(vdir)
            state = cache / "pack_state.json"
            old_fp = None
            if state.is_file():
                old_fp = json.loads(state.read_text("utf-8")).get("fingerprint")
            if fp != old_fp:
                args.append("-Dsupersonic.prescan=true")
                if old_fp is not None:
                    status("Vulkan: shader settings changed, translating shaders again")
            args.append(f"-Dsupersonic.packstate={fp}")
            state.write_text(json.dumps({"fingerprint": fp}), "utf-8")
            prune_translated_cache(cache)
        except Exception:                                  # noqa: BLE001 - cache upkeep never blocks the game
            pass
        return vdir, args


class ZinkProfile:
    """Renderer = Vulkan (Zink), Linux: Mesa's Zink translates OpenGL -> Vulkan for the WHOLE game.

    Every mod and every shader pack keeps working untouched (it still talks OpenGL; Zink turns it into Vulkan),
    so the normal mods folder is used as it is. Only the translated-shader cache is separate:
    ~/.supersonic/cache/vulkan/mesa. Needs Mesa (with Zink) + a Vulkan driver, e.g. Arch/CachyOS:
    sudo pacman -S mesa vulkan-radeon   (or vulkan-intel / nvidia-utils)
    """
    DRI = ("/usr/lib/dri/zink_dri.so", "/usr/lib64/dri/zink_dri.so",
           "/usr/lib/x86_64-linux-gnu/dri/zink_dri.so", "/usr/lib/aarch64-linux-gnu/dri/zink_dri.so")

    def __init__(self, cfg):
        self.cfg = cfg

    def enabled(self):
        return "zink" in str(self.cfg.get("renderer") or "").lower()

    @classmethod
    def installed(cls):
        return (any(os.path.exists(p) for p in cls.DRI)
                or any(Path(d).glob("libgallium*.so") for d in ("/usr/lib", "/usr/lib64", "/usr/lib/x86_64-linux-gnu")
                       if Path(d).is_dir()))

    def env(self, status):
        """-> environment variables for the game process, or None (= OpenGL as usual)."""
        if not self.enabled():
            return None
        if platform.system() != "Linux":
            status("Vulkan (Zink) works on Linux only; starting with OpenGL")
            return None
        if not self.installed():
            status("Zink not found. Install Mesa + a Vulkan driver (pacman -S mesa vulkan-radeon); starting with OpenGL")
            return None
        cache = VULKAN_CACHE / "mesa"
        driver = VULKAN_CACHE / "driver"
        for d in (cache, driver):
            d.mkdir(parents=True, exist_ok=True)
        try:                                               # NVIDIA's cache is never cleaned by the driver: we do it
            prune_translated_cache(driver, max_bytes=ZINK_DRIVER_CACHE_BYTES, max_age_days=90, pattern="*")
        except Exception:                                  # noqa: BLE001 - cache upkeep never blocks the game
            pass
        status("Renderer: Vulkan via Zink")
        return {
            "__GLX_VENDOR_LIBRARY_NAME": "mesa",           # use Mesa's GL even when a vendor driver is installed
            "MESA_LOADER_DRIVER_OVERRIDE": "zink",
            "GALLIUM_DRIVER": "zink",
            # Zink translates once (GLSL -> NIR -> SPIR-V); these caches keep the result for the next start.
            # A changed shader setting changes the shader text, so only that shader is translated again.
            "MESA_SHADER_CACHE_DIR": str(cache),
            "MESA_SHADER_CACHE_MAX_SIZE": "8G",
            "__GL_SHADER_DISK_CACHE": "1",                 # NVIDIA driver: compiled Vulkan pipelines
            "__GL_SHADER_DISK_CACHE_PATH": str(driver),
            "__GL_SHADER_DISK_CACHE_SIZE": str(ZINK_DRIVER_CACHE_BYTES),
            "__GL_SHADER_DISK_CACHE_SKIP_CLEANUP": "1",
            **({"ZINK_DEBUG": "spirv"} if self.cfg.get("zink_capture_spirv") else {}),   # opt-in: keep Zink's SPIR-V
        }


def priority_launch(cmd, creationflags, level):
    """High game priority (the default). Windows: HIGH_PRIORITY_CLASS. Linux: best-effort I/O class 0 and nice -5 -
    `nice` only prints a warning and still starts the game when the system does not allow it. Returns the command
    and creation flags to start the game with."""
    if str(level or "High").lower().startswith("normal"):
        return list(cmd), creationflags
    if sys.platform.startswith("win"):
        return list(cmd), creationflags | getattr(subprocess, "HIGH_PRIORITY_CLASS", 0)
    if sys.platform.startswith("linux"):
        prefix = []
        if shutil.which("ionice"):
            prefix += ["ionice", "-c2", "-n0"]
        if shutil.which("nice"):
            prefix += ["nice", "-n", "-5"]
        return prefix + list(cmd), creationflags
    return list(cmd), creationflags


ZINK_SPIRV_MAX_BYTES = 1024 ** 3


def harvest_zink_spirv(game_dir, dest_root, fingerprint):
    """ZINK_DEBUG=spirv makes Zink write every SPIR-V module it generates as dumpNN.spv into the game folder.
    Move them into <dest_root>/<shader settings fingerprint>/<sha1>.spv (same shader = same file) and keep the
    game folder clean. Returns how many new modules were stored."""
    game_dir, dest = Path(game_dir), Path(dest_root) / str(fingerprint)
    stored = 0
    for f in sorted(game_dir.glob("dump[0-9]*.spv")):
        try:
            data = f.read_bytes()
            if len(data) < 20 or data[:4] != b"\x03\x02\x23\x07":      # SPIR-V magic number (little endian)
                continue
            target = dest / (hashlib.sha1(data).hexdigest() + ".spv")
            if not target.exists():
                dest.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
                stored += 1
            f.unlink()
        except OSError:
            continue
    return stored


def detect_renderer(text):
    """Game log -> ("zink" | "opengl" | "vulkan" | None, renderer name). Minecraft prints 'OpenGL Renderer: ...',
    and under Zink that string starts with 'zink Vulkan ...'."""
    m = re.search(r"OpenGL Renderer: (.+)", text or "")
    if m:
        name = m.group(1).strip()
        low = name.lower()
        return ("zink" if "zink" in low else "d3d12" if "d3d12" in low else "opengl"), name
    m = re.search(r"Renderer: (Vulkan[^\r\n]*)", text or "")
    if m:
        return "vulkan", m.group(1).strip()
    return None, ""


def renderer_report(expected, text):
    """Chosen renderer vs what the game really uses -> (message, ok), or None while the log has no answer yet."""
    kind, name = detect_renderer(text)
    if kind is None:
        return None
    exp = str(expected or "OpenGL").lower()
    if kind == "d3d12":                                        # Mesa names the GPU it renders on: "D3D12 (NVIDIA ...)"
        gpu = re.sub(r"^D3D12 \((.*)\)$", r"\1", name)
        if re.search(r"basic render|warp|software", gpu, re.I):
            return (f"Direct3D 12 runs on the SOFTWARE renderer ({gpu}): very slow. "
                    "Update the GPU driver or pick OpenGL", False)
        if exp.startswith(("opengl", "vulkan")):
            return f"Rendering: Direct3D 12 on {gpu}, but {expected} was chosen", False
        return f"Rendering: Direct3D 12 (Mesa) on {gpu}", True
    if exp.startswith("direct3d"):
        return ("Direct3D 12 is NOT active: the game runs on OpenGL "
                f"({name}). Check Settings > Translation, the engine files and the GPU driver"), False
    if "zink" in exp:
        if kind == "zink":
            return f"Rendering: Vulkan via Zink ({name})", True
        return (f"Zink is NOT active: the game runs on OpenGL ({name}). Install Mesa with Zink "
                "(sudo pacman -S mesa, NVIDIA: nvidia-utils) and start again", False)
    if exp.startswith("vulkan"):
        if kind == "opengl":
            return (f"Vulkan is NOT active: the game runs on OpenGL ({name}). "
                    "Check that VulkanMod is in the Vulkan mods folder", False)
        return f"Rendering: {name}", True
    return (f"Rendering: OpenGL ({name})", True) if kind == "opengl" else (f"Rendering: {name}", True)


# ----------------------------------------------------------------------------
# Launcher
# ----------------------------------------------------------------------------
def make_cb(status, progress):
    state = {"max": 1}
    return {
        "setStatus": lambda s: status(s),
        "setMax": lambda m: state.__setitem__("max", max(m, 1)),
        "setProgress": lambda p: progress(min(p / state["max"], 1.0)),
    }


G1_FLAGS = [
    "-XX:+UseG1GC", "-XX:+ParallelRefProcEnabled", "-XX:MaxGCPauseMillis=200",
    "-XX:+UnlockExperimentalVMOptions", "-XX:G1NewSizePercent=30", "-XX:G1MaxNewSizePercent=40",
    "-XX:G1HeapRegionSize=8M", "-XX:G1ReservePercent=20", "-XX:InitiatingHeapOccupancyPercent=15",
    "-XX:SurvivorRatio=32", "-XX:+PerfDisableSharedMem", "-XX:MaxTenuringThreshold=1",
]


# ----------------------------------------------------------------------------
# Supersonic Mods: mods published in a GitHub repository are installed automatically
# ----------------------------------------------------------------------------
try:
    import tomllib                      # Python 3.11+
except ImportError:                     # pragma: no cover
    try:
        import tomli as tomllib
    except ImportError:
        tomllib = None

GH_API = "https://api.github.com"
GH_RAW = "https://raw.githubusercontent.com"
CUSTOM_MODS_DIR = CACHE_DIR / "custom_mods"           # verified jars, named by git blob sha
CUSTOM_MODS_STATE = APP_DIR / "custom_mods.json"
MC_TOKEN_RE = re.compile(r"(?:\+|mc[-_]?)(1\.\d{1,2}(?:\.\d{1,2})?)(?!\.?\d)", re.I)


def mc_parts(version):
    """'1.21.4' -> (1, 21, 4). Snapshots / unknown formats -> None."""
    text = str(version).strip()
    if re.fullmatch(r"\d+(?:\.\d+){0,3}", text):
        return tuple(int(x) for x in text.split("."))
    return None


def _cmp(a, b):
    n = max(len(a), len(b))
    a, b = tuple(a) + (0,) * (n - len(a)), tuple(b) + (0,) * (n - len(b))
    return (a > b) - (a < b)


def _term_ok(term, ver):
    """One Fabric-style version comparator: >=1.21 <1.21.1 1.21.x ~1.21.2 ^1.21 * 1.21.4"""
    term = term.strip().rstrip("-")             # '1.21-' is the pre-release marker; irrelevant for releases
    if term in ("", "*", "x", "X"):
        return True
    m = re.fullmatch(r"(>=|<=|>|<|=|~|\^)?v?(.+)", term)
    op, rest = (m.group(1) or ""), m.group(2)
    if re.search(r"(^|\.)[xX*](\.|$)", rest):    # wildcard such as 1.21.x
        prefix = []
        for part in rest.split("."):
            if part in ("x", "X", "*"):
                break
            if not part.isdigit():
                return False
            prefix.append(int(part))
        return tuple(ver[:len(prefix)]) == tuple(prefix)
    want = mc_parts(rest)
    if want is None:
        return False
    c = _cmp(ver, want)
    if op in ("", "="):
        return c == 0
    if op == ">=":
        return c >= 0
    if op == "<=":
        return c <= 0
    if op == ">":
        return c > 0
    if op == "<":
        return c < 0
    if op == "~":
        upper = (want[0], want[1] + 1) if len(want) >= 2 else (want[0] + 1,)
        return c >= 0 and _cmp(ver, upper) < 0
    if op == "^":
        return c >= 0 and _cmp(ver, (want[0] + 1,)) < 0
    return False


def _maven_ok(spec, ver):
    """Forge / NeoForge version ranges: [1.21,1.22)  [1.20.1,)  (,1.21]  1.21"""
    ranges = re.findall(r"[\[(][^\[\]()]*[\])]", spec)
    if not ranges:
        want = mc_parts(spec.strip())
        return want is not None and _cmp(ver, want) >= 0      # bare version = minimum
    for part in ranges:
        lo_inc, hi_inc, body = part[0] == "[", part[-1] == "]", part[1:-1]
        if "," not in body:
            want = mc_parts(body.strip())
            if want is not None and _cmp(ver, want) == 0:
                return True
            continue
        lo, hi = (x.strip() for x in body.split(",", 1))
        ok = True
        if lo:
            lo_v = mc_parts(lo)
            ok = lo_v is not None and (_cmp(ver, lo_v) >= 0 if lo_inc else _cmp(ver, lo_v) > 0)
        if ok and hi:
            hi_v = mc_parts(hi)
            ok = hi_v is not None and (_cmp(ver, hi_v) <= 0 if hi_inc else _cmp(ver, hi_v) < 0)
        if ok:
            return True
    return False


def mc_matches(pred, mc, style="fabric"):
    """True when Minecraft version `mc` satisfies the dependency predicate `pred` (str, list or None)."""
    ver = mc_parts(mc)
    if ver is None:
        return False
    if pred is None:
        return True                              # the mod does not restrict the Minecraft version
    if style == "maven":
        return _maven_ok(str(pred), ver)
    alternatives = pred if isinstance(pred, (list, tuple)) else [pred]
    for alt in alternatives:
        for branch in str(alt).split("||"):
            branch = re.sub(r"(>=|<=|>|<|=|~|\^)\s+", r"\1", branch.strip())
            if branch and all(_term_ok(t, ver) for t in branch.split()):
                return True
    return False


def git_blob_sha(path):
    """The sha1 GitHub reports for a file in the git tree (differs from the plain file sha1)."""
    size = Path(path).stat().st_size
    h = hashlib.sha1(f"blob {size}\0".encode())
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _natural_key(text):
    return [int(p) if p.isdigit() else p for p in re.split(r"(\d+)", text.lower())]


def _mc_dependency(deps):
    """Extract the `minecraft` predicate from a fabric / quilt dependency block (None = unrestricted)."""
    if isinstance(deps, dict):
        return deps.get("minecraft")
    if isinstance(deps, list):                   # quilt: [{"id": "minecraft", "versions": ...}, "other"]
        for dep in deps:
            if isinstance(dep, dict) and dep.get("id") == "minecraft":
                v = dep.get("versions")
                return v if isinstance(v, (str, list)) else None
    return None


def read_jar_meta(path):
    """Reads mod metadata from a jar. Returns {id, version, env, loaders:[..], mc:{loader: predicate}} or None."""
    meta = {"id": "", "version": "", "env": "*", "loaders": [], "mc": {}, "mixins": False, "built": "",
            "name": "", "deps": {}, "provides": []}
    try:
        with zipfile.ZipFile(path) as z:
            def read(name):
                try:
                    return z.read(name)
                except KeyError:
                    return None

            raw = read("fabric.mod.json")
            if raw:
                data = json.loads(raw.decode("utf-8-sig"), strict=False)
                meta.update(id=str(data.get("id", "")), version=str(data.get("version", "")),
                            env=str(data.get("environment", "*")))
                meta["loaders"].append("fabric")
                meta["mc"]["fabric"] = _mc_dependency(data.get("depends", {}))
                meta["mixins"] = bool(data.get("mixins"))
                meta["name"] = str(data.get("name", ""))
                meta["deps"] = {str(k): v for k, v in (data.get("depends") or {}).items()}
                meta["provides"] = [str(x) for x in (data.get("provides") or []) if isinstance(x, str)]
                manifest = read("META-INF/MANIFEST.MF") or b""
                built = re.search(rb"Fabric-Minecraft-Version:\s*([0-9][0-9.]*)", manifest)
                meta["built"] = built.group(1).decode() if built else ""
            raw = read("quilt.mod.json")
            if raw:
                data = json.loads(raw.decode("utf-8-sig"), strict=False).get("quilt_loader", {})
                meta["id"] = meta["id"] or str(data.get("id", ""))
                meta["version"] = meta["version"] or str(data.get("version", ""))
                meta["loaders"].append("quilt")
                meta["mc"]["quilt"] = _mc_dependency(data.get("depends", []))
            for loader, name in (("neoforge", "META-INF/neoforge.mods.toml"), ("forge", "META-INF/mods.toml")):
                raw = read(name)
                if raw and tomllib:
                    data = tomllib.loads(raw.decode("utf-8-sig"))
                    mods = data.get("mods") or [{}]
                    mid = str(mods[0].get("modId", ""))
                    meta["id"] = meta["id"] or mid
                    meta["name"] = meta["name"] or str(mods[0].get("displayName", ""))
                    meta["version"] = meta["version"] or str(mods[0].get("version", ""))
                    meta["loaders"].append(loader)
                    pred = None
                    for dep in (data.get("dependencies", {}) or {}).get(mid, []):
                        if dep.get("modId") == "minecraft":
                            pred = dep.get("versionRange")
                    meta["mc"][loader] = pred
    except Exception:
        return None
    return meta if meta["loaders"] else None


def classify_repo_path(path):
    """Cheap classification from the path only (no download): Minecraft versions + loaders it names."""
    parts = path.split("/")
    name = parts[-1]
    mcs = {p for p in parts[:-1] if (mc_parts(p) or ()) and len(mc_parts(p)) >= 2}
    if not mcs:
        mcs = set(MC_TOKEN_RE.findall(name))
    loaders = {p.lower() for p in parts[:-1] if p.lower() in LOADERS}
    m = re.match(r"^(.*?)[-_+ ]v?\d", name[:-4])
    slug = re.sub(r"[_ ]", "-", (m.group(1) if m else name[:-4]).lower())
    return {"name": name, "slug": slug, "mcs": sorted(mcs), "loaders": sorted(loaders)}


META_VERSION = 3                      # bump when read_jar_meta() learns new fields (cached metadata is rebuilt)
COMPAT_FILE = "supersonic-mods.json"  # optional file in the mods repo: {"mods": {"<mod id or file name>": {"minecraft": ">=1.21 <=1.21.1"}}}


def _is_wildcard(pred):
    """True when a Minecraft version predicate is loose (1.21.x, ~1.21, *, >=1.21 without an upper bound)."""
    text = " ".join(pred) if isinstance(pred, (list, tuple)) else str(pred or "*")
    return bool(re.search(r"[x*~^]", text)) or (">" in text and "<" not in text)


def mixin_mismatch(meta, loader, mc):
    """A mod with Mixins that was compiled for one Minecraft version but declares a loose range will crash on newer
    versions (the Mixin targets moved). Allowed: the version it was built for, plus the next patch release."""
    built = mc_parts(meta.get("built") or "")
    ver = mc_parts(mc)
    if not (meta.get("mixins") and built and ver):
        return False
    pred = meta["mc"].get(loader, meta["mc"].get("fabric") if loader == "quilt" else None)
    if not _is_wildcard(pred):
        return False
    limit = (built + (0,) * (3 - len(built)))[:3]
    limit = (limit[0], limit[1], limit[2] + 1)
    return _cmp(ver, limit) > 0


class CustomMods:
    """Keeps the mods of a GitHub repo (default: greeko2030-afk/mods) installed in every matching instance.

    - one cheap API call per start (ETag => HTTP 304 costs no rate limit)
    - every jar is verified against the git blob sha before it is used
    - only files this class installed are ever updated or removed; mods the user added are never touched
    - if the user already has the same mod id installed, the user's copy wins (no duplicate-mod crash)
    """

    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.RLock()
        self._meta_lock = threading.Lock()
        self._local_cache = {}

    # -- persistent state ---------------------------------------------------------------
    def _load(self):
        try:
            return json.loads(CUSTOM_MODS_STATE.read_text("utf-8"))
        except Exception:
            return {}

    def _save(self, state):
        CUSTOM_MODS_STATE.parent.mkdir(parents=True, exist_ok=True)
        tmp = CUSTOM_MODS_STATE.with_suffix(".tmp")
        tmp.write_text(json.dumps(state), "utf-8")
        os.replace(tmp, CUSTOM_MODS_STATE)

    @property
    def repo(self):
        return str(self.cfg.get("mods_repo") or "greeko2030-afk/mods").strip().strip("/")

    @property
    def ref(self):
        return str(self.cfg.get("mods_branch") or "").strip() or "HEAD"

    def info(self):
        st = self._load()
        return {"checked": st.get("checked", 0), "files": len(st.get("tree", [])),
                "installed": sum(len(v) for v in st.get("managed", {}).values())}

    # -- GitHub tree --------------------------------------------------------------------
    @staticmethod
    def _entry(item):
        path = item["path"]
        entry = classify_repo_path(path)
        entry.update(path=path, sha=item["sha"], size=int(item.get("size", 0)))
        return entry

    def _load_tree(self, state, network, report):
        key = f"{self.repo}@{self.ref}"
        if state.get("key") != key:                  # repo / branch changed in settings
            state.clear()
            state["key"] = key
        if network:
            headers = {"Accept": "application/vnd.github+json"}
            if state.get("etag") and state.get("tree") is not None:
                headers["If-None-Match"] = state["etag"]
            try:
                r = http_get(f"{GH_API}/repos/{self.repo}/git/trees/{self.ref}?recursive=1", headers=headers)
                if r.status_code == 304:
                    state["checked"] = time.time()
                elif r.status_code == 200:
                    data = r.json()
                    if data.get("truncated"):
                        report["errors"].append("Repository listing was truncated by GitHub (too many files)")
                    state["tree"] = [{"path": i["path"], "sha": i["sha"], "size": i.get("size", 0)}
                                     for i in data.get("tree", [])
                                     if i.get("type") == "blob" and i["path"].lower().endswith(".jar")
                                     and not i["path"].startswith(".github/")
                                     and not re.search(r"-(sources|dev|javadoc)\.jar$", i["path"], re.I)]
                    state["compat"] = next(({"sha": i["sha"], "size": i.get("size", 0)} for i in data.get("tree", [])
                                            if i.get("type") == "blob" and i["path"] == COMPAT_FILE), None)
                    state["etag"] = r.headers.get("ETag", "")
                    state["checked"] = time.time()
                elif r.status_code == 403 and r.headers.get("X-RateLimit-Remaining") == "0":
                    report["errors"].append("GitHub rate limit reached - using the saved list")
                else:
                    report["errors"].append(f"GitHub answered HTTP {r.status_code} - using the saved list")
            except (requests.RequestException, ValueError) as e:
                report["offline"] = True
                report["errors"].append(f"Could not reach GitHub ({type(e).__name__}) - using the saved list")
        if state.get("tree") is None:
            return None
        return [self._entry(i) for i in state["tree"]]

    # -- jar download / metadata ----------------------------------------------------------
    def _fetch(self, entry, ext=".jar"):
        """Returns the local path of the verified file, downloading it first when needed."""
        dest = CUSTOM_MODS_DIR / f"{entry['sha']}{ext}"
        if dest.exists() and dest.stat().st_size == entry["size"]:
            return dest
        CUSTOM_MODS_DIR.mkdir(parents=True, exist_ok=True)
        quoted = requests.utils.quote(entry["path"])
        sources = [(f"{GH_RAW}/{self.repo}/{self.ref}/{quoted}", {}),
                   (f"{GH_API}/repos/{self.repo}/git/blobs/{entry['sha']}",
                    {"Accept": "application/vnd.github.raw+json"})]      # fallback if the branch moved meanwhile
        last = None
        for url, headers in sources:
            tmp = dest.with_name(f"{dest.name}.{uuid.uuid4().hex[:8]}.part")
            try:
                digest = hashlib.sha1(f"blob {entry['size']}\0".encode())
                with http_get(url, headers=headers, stream=True, timeout=30) as r:
                    r.raise_for_status()
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(1 << 18):
                            f.write(chunk)
                            digest.update(chunk)
                if digest.hexdigest() != entry["sha"]:
                    last = IOError(f"Checksum mismatch for {entry['name']}")
                    continue
                os.replace(tmp, dest)
                return dest
            except requests.RequestException as e:
                last = e
            finally:
                tmp.unlink(missing_ok=True)
        raise last or IOError(f"Could not download {entry['name']}")

    def _compat(self, state):
        """Overrides published by the mods repo itself (supersonic-mods.json). Never fatal."""
        entry = state.get("compat")
        if not entry:
            return {}
        data = state.setdefault("compat_data", {})
        if data.get("sha") != entry["sha"]:
            try:
                path = self._fetch({"sha": entry["sha"], "size": entry["size"], "path": COMPAT_FILE,
                                    "name": COMPAT_FILE}, ".json")
                data.clear()
                data.update(sha=entry["sha"], mods=json.loads(path.read_text("utf-8-sig")).get("mods", {}))
            except Exception:                    # noqa: BLE001
                return data.get("mods", {})
        return data.get("mods", {})

    def block(self, inst, filename):
        """Never install this exact build again into this instance (used after it crashed the game)."""
        with self.lock:
            state = self._load()
            managed = state.get("managed", {}).get(inst.dir.name, {})
            if filename not in managed:
                return False
            state.setdefault("blocked", {}).setdefault(inst.dir.name, [])
            tag = f"{filename}@{managed[filename]}"
            if tag not in state["blocked"][inst.dir.name]:
                state["blocked"][inst.dir.name].append(tag)
            managed.pop(filename, None)
            (inst.mods_dir / filename).unlink(missing_ok=True)
            self._save(state)
            return True

    def _meta(self, state, entry):
        with self._meta_lock:
            cache = state.setdefault("meta", {})
            if entry["sha"] in cache:
                return cache[entry["sha"]] or None
            try:
                path = self._fetch(entry)
            except Exception:                    # noqa: BLE001 - no network: try again next time
                return None
            cache[entry["sha"]] = read_jar_meta(path) or {}      # {} = not a loadable mod, never retry
            return cache[entry["sha"]] or None

    # -- choosing the right file for an instance ------------------------------------------
    @staticmethod
    def _loader_ok(loader, meta):
        have = set(meta["loaders"])
        return loader in have or (loader == "quilt" and "fabric" in have)

    @staticmethod
    def _mc_ok(loader, meta, mc):
        pred = meta["mc"].get(loader, meta["mc"].get("fabric") if loader == "quilt" else None)
        return mc_matches(pred, mc, "maven" if loader in ("forge", "neoforge") else "fabric")

    def _pick(self, state, inst, items, report=None):
        mc = inst.mc
        compat = self._compat(state)
        series = tuple(mc_parts(mc)[:2])
        exact = [e for e in items if mc in e["mcs"]]
        plain = [e for e in items if not e["mcs"]]
        near = [e for e in items if e["mcs"] and mc not in e["mcs"]
                and any(tuple((mc_parts(t) or ())[:2]) == series for t in e["mcs"])]
        for pool, trust_name in ((exact, True), (plain, False), (near, False)):
            for e in sorted(pool, key=lambda x: _natural_key(x["name"]), reverse=True):
                if e["loaders"] and not (inst.loader in e["loaders"]
                                         or (inst.loader == "quilt" and "fabric" in e["loaders"])):
                    continue
                meta = self._meta(state, e)
                if not meta or not self._loader_ok(inst.loader, meta) or meta.get("env") == "server":
                    continue
                override = compat.get(meta["id"]) or compat.get(e["name"]) or {}
                if override.get("blocked"):
                    continue
                if override.get("minecraft"):                      # the repo owner knows best
                    if mc_matches(override["minecraft"], mc):
                        return e, meta
                    continue
                if not trust_name and mixin_mismatch(meta, inst.loader, mc):
                    if report is not None:
                        report["skipped"].append(f"{e['name']} ({inst.name}: built for Minecraft {meta['built']}, "
                                                 f"its Mixins would crash {mc})")
                    continue
                if trust_name or self._mc_ok(inst.loader, meta, mc):
                    return e, meta
        return None, None

    def _local_ids(self, inst, skip_names):
        """mod id -> filename for the jars the user put into the instance themselves."""
        found = {}
        if not inst.mods_dir.exists():
            return found
        for p in inst.mods_dir.glob("*.jar"):
            if p.name in skip_names:
                continue
            try:
                st = p.stat()
                key = (str(p), st.st_size, st.st_mtime_ns)
                if key not in self._local_cache:
                    self._local_cache[key] = (read_jar_meta(p) or {}).get("id", "")
                if self._local_cache[key]:
                    found[self._local_cache[key]] = p.name
            except OSError:
                continue
        return found

    # -- applying -------------------------------------------------------------------------
    def _apply(self, state, inst, tree, report):
        managed = state.setdefault("managed", {}).setdefault(inst.dir.name, {})
        if mc_parts(inst.mc) is None:
            return
        groups = {}
        for e in tree:
            groups.setdefault(e["slug"], []).append(e)
        local = self._local_ids(inst, set(managed))
        desired = {}
        for items in groups.values():
            entry, meta = self._pick(state, inst, items, report)
            if not entry:
                continue
            if f"{entry['name']}@{entry['sha']}" in state.get("blocked", {}).get(inst.dir.name, []):
                report["skipped"].append(f"{entry['name']} ({inst.name}: disabled after it crashed the game)")
                continue
            if meta["id"] in local:
                report["skipped"].append(f"{entry['name']} ({inst.name}: you already have {local[meta['id']]})")
                continue
            desired[entry["name"]] = entry
        # remove files this launcher installed earlier but that are no longer wanted (updated / removed upstream)
        for fname in [f for f in managed if f not in desired]:
            (inst.mods_dir / fname).unlink(missing_ok=True)
            managed.pop(fname, None)
            report["removed"].append(f"{fname} ({inst.name})")
        for fname, entry in desired.items():
            dest = inst.mods_dir / fname
            if managed.get(fname) == entry["sha"] and dest.exists():
                continue
            if dest.exists() and fname not in managed and git_blob_sha(dest) != entry["sha"]:
                report["skipped"].append(f"{fname} ({inst.name}: a different file with this name exists)")
                continue
            try:
                src = self._fetch(entry)
                inst.mods_dir.mkdir(parents=True, exist_ok=True)
                tmp = dest.with_name(f"{fname}.{uuid.uuid4().hex[:8]}.part")
                try:
                    _link_or_copy(src, tmp)
                    os.replace(tmp, dest)
                finally:
                    tmp.unlink(missing_ok=True)
                report["updated" if fname in managed else "installed"].append(f"{fname} ({inst.name})")
                managed[fname] = entry["sha"]
            except Exception as e:               # noqa: BLE001 - one bad file must not stop the rest
                report["errors"].append(f"{fname}: {e}")

    def sync(self, instances, network=True, progress=None, prune=False):
        """Checks the repo and installs / updates / removes mods in the given instances. Returns a report dict."""
        report = {"installed": [], "updated": [], "removed": [], "skipped": [], "errors": [],
                  "new_in_repo": [], "offline": False}
        with self.lock:
            state = self._load()
            if state.get("meta_ver") != META_VERSION:        # cached jar metadata is from an older launcher
                state["meta"] = {}
                state["meta_ver"] = META_VERSION
            old_paths = {t["path"] + "@" + t["sha"] for t in state.get("tree", [])}
            had_tree = bool(state.get("tree"))
            if progress:
                progress("Checking Supersonic mods repository...")
            tree = self._load_tree(state, network, report)
            if tree is None:
                report["errors"].append("No mod list available yet")
                return report
            if had_tree:
                report["new_in_repo"] = [t["name"] for t in tree if t["path"] + "@" + t["sha"] not in old_paths]
            for inst in instances:
                try:
                    if progress:
                        progress(f"Installing Supersonic mods into {inst.name}...")
                    self._apply(state, inst, tree, report)
                except Exception as e:           # noqa: BLE001
                    report["errors"].append(f"{inst.name}: {e}")
            # forget bookkeeping of instances that no longer exist
            names = {i.dir.name for i in instances}
            if prune:
                state["managed"] = {k: v for k, v in state.get("managed", {}).items() if k in names}
            self._save(state)
        return report

    def ensure(self, inst, progress=None):
        """Before launching: make sure this one instance has its mods. Uses the saved list when it is fresh."""
        state = self._load()
        fresh = time.time() - state.get("checked", 0) < 6 * 3600 and state.get("tree") is not None
        return self.sync([inst], network=not fresh, progress=progress)

    @staticmethod
    def summary(report):
        parts = []
        for key, word in (("installed", "installed"), ("updated", "updated"), ("removed", "removed")):
            if report.get(key):
                parts.append(f"{len(report[key])} {word}")
        return ", ".join(parts)



# ----------------------------------------------------------------------------
# OpenGL -> Direct3D 12 translation (Windows only, Mesa GLon12)
# ----------------------------------------------------------------------------
GH_MEDIA = "https://media.githubusercontent.com/media"


def gh_fetch_direct(repo, path, dest, etag=None, ref="HEAD"):
    """Download one repo file WITHOUT the GitHub API (the API allows only 60 requests/hour per IP and answers
    '403 rate limit exceeded'). Uses raw.githubusercontent.com, and media.githubusercontent.com for Git LFS files.
    Returns ("new", etag) | ("same", etag) | ("missing", None)."""
    dest = Path(dest)
    quoted = requests.utils.quote(path)
    headers = {"If-None-Match": etag} if etag and dest.is_file() else {}
    tmp = dest.with_name(f"{dest.name}.{uuid.uuid4().hex[:8]}.part")
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        with http_get(f"{GH_RAW}/{repo}/{ref}/{quoted}", stream=True, timeout=60, headers=headers) as r:
            if r.status_code == 404:
                return "missing", None
            if r.status_code == 304:
                return "same", etag
            r.raise_for_status()
            new_etag = r.headers.get("ETag")
            chunks = r.iter_content(1 << 18)
            first = next(chunks, b"")
            if first.startswith(b"version https://git-lfs") and len(first) < 400:      # Git LFS pointer -> real file
                with http_get(f"{GH_MEDIA}/{repo}/{ref}/{quoted}", stream=True, timeout=60) as m:
                    m.raise_for_status()
                    new_etag = m.headers.get("ETag") or new_etag
                    with open(tmp, "wb") as f:
                        for chunk in m.iter_content(1 << 18):
                            f.write(chunk)
            else:
                with open(tmp, "wb") as f:
                    f.write(first)
                    for chunk in chunks:
                        f.write(chunk)
        os.replace(tmp, dest)
        return "new", new_etag
    finally:
        tmp.unlink(missing_ok=True)
TRANSLATION_STATE = APP_DIR / "translation.json"
ENGINE_REQUIRED = ("opengl32.dll", "libgallium_wgl.dll")        # without these Mesa cannot start
ENGINE_FILES = ENGINE_REQUIRED + ("dxil.dll", "libglapi.dll", "libEGL.dll", "libGLESv1_CM.dll", "libGLESv2.dll")
TRANSLATION_MODES = ("Auto", "OpenGL", "D3D12")
HYDROGEN_DIR = Path.home() / ".supersonic" / "hydrogen"


def vulkan_supported():
    """Is there a Vulkan loader on this PC?"""
    try:
        import ctypes
        import ctypes.util
        if sys.platform.startswith("win"):
            ctypes.WinDLL("vulkan-1.dll")
            return True
        return bool(ctypes.util.find_library("vulkan"))
    except OSError:
        return False


def graphics_options(windows, vulkan):
    if windows:
        return ["Auto", "OpenGL", "Direct3D 12", "Hydrogen"] + (["Vulkan"] if vulkan else [])
    return ["OpenGL"] + (["Vulkan (Zink)", "Vulkan (VulkanMod)"] if vulkan else [])


def graphics_current(renderer, translation, windows):
    renderer = str(renderer or "OpenGL")
    if windows and renderer == "Hydrogen":
        return "Hydrogen"
    if renderer.startswith("Vulkan"):
        return "Vulkan" if windows else renderer
    if not windows:
        return "OpenGL"
    return {"D3D12": "Direct3D 12", "OpenGL": "OpenGL"}.get(translation, "Auto")


def graphics_apply(choice):
    """Menu choice -> (renderer, translation_mode)."""
    if choice == "Hydrogen":
        return "Hydrogen", "OpenGL"
    if choice.startswith("Vulkan"):
        return ("Vulkan (VulkanMod)" if choice == "Vulkan" else choice), "OpenGL"
    return "OpenGL", {"Direct3D 12": "D3D12", "OpenGL": "OpenGL"}.get(choice, "Auto")

TRANSLATION_FOLDERS = ("Hidden Folder (Default)", "Visible Folder")
FILE_ATTRIBUTE_HIDDEN = 0x2
ENGINE_RETRY_SECONDS = 6 * 3600        # after a failed engine download do not hit the network again for this long
MESA_HOME = "https://github.com/pal1000/mesa-dist-win"
MESA_LATEST = "https://api.github.com/repos/pal1000/mesa-dist-win/releases/latest"   # public Mesa builds for Windows
FILE_ATTRIBUTE_REPARSE_POINT = 0x400


def _is_link(path):
    """True for symlinks AND Windows junctions (which Path.is_symlink() cannot see before Python 3.12)."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(st.st_mode) or bool(getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def rmtree_safe(path):
    """Delete a tree WITHOUT ever following links / junctions (shutil.rmtree could delete the real JRE)."""
    path = Path(path)
    if not os.path.lexists(path):
        return
    if _is_link(path):
        try:
            os.unlink(path)
        except OSError:
            os.rmdir(path)                      # Windows junction
        return
    if path.is_dir():
        for child in list(path.iterdir()):
            rmtree_safe(child)
        os.rmdir(path)
    else:
        try:
            path.unlink()
        except PermissionError:
            os.chmod(path, 0o666)
            path.unlink()


def _dir_link(link, target):
    """Directory link without admin rights: NTFS junction on Windows, symlink elsewhere (copy as last resort)."""
    link, target = Path(link), Path(target)
    try:
        if platform.system() == "Windows":
            r = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                               capture_output=True, creationflags=NO_WINDOW, timeout=20)
            if r.returncode == 0:
                return
        else:
            os.symlink(target, link, target_is_directory=True)
            return
    except (OSError, subprocess.SubprocessError):
        pass
    shutil.copytree(target, link, symlinks=False)


def _pe_machine(path):
    """CPU architecture of a Windows DLL / EXE ('x64', 'arm64', 'x86') or None."""
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
        off = int.from_bytes(head[0x3C:0x40], "little")
        if head[off:off + 4] != b"PE\0\0":
            return None
        return {0x8664: "x64", 0xAA64: "arm64", 0x14C: "x86"}.get(int.from_bytes(head[off + 4:off + 6], "little"))
    except OSError:
        return None


def _host_arch():
    return {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(platform.machine().lower(), "x86")


def d3d12_capable():
    """True when this Windows PC can create a Direct3D 12 device (feature level 11_0). Safe to call anywhere."""
    if platform.system() != "Windows":
        return False
    try:
        import ctypes

        class GUID(ctypes.Structure):
            _fields_ = [("a", ctypes.c_uint32), ("b", ctypes.c_uint16), ("c", ctypes.c_uint16), ("d", ctypes.c_ubyte * 8)]

        iid = GUID(0x189819F1, 0x1DB6, 0x4B57, (ctypes.c_ubyte * 8)(0xBE, 0x54, 0x18, 0x21, 0x33, 0x9B, 0x85, 0xF7))
        fn = ctypes.windll.d3d12.D3D12CreateDevice
        fn.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(GUID), ctypes.c_void_p]
        fn.restype = ctypes.c_long
        # With a NULL out-pointer D3D12CreateDevice only tests support: S_FALSE (1) means "supported", S_OK (0) also fine
        return fn(None, 0xB000, ctypes.byref(iid), None) >= 0
    except Exception:
        return False


class Translation:
    """Runs Minecraft through Mesa's OpenGL-on-D3D12 layer.

    Windows loads opengl32.dll from the folder of the .exe before System32, so the translation layer is put next
    to a private copy of the JVM launcher (a "shadow JRE" made of links - almost no disk space). Everything the
    translation needs and produces (engine DLLs, shadow JRE, translated shader cache) lives in ONE folder that
    is hidden by default; the real Java installation is never modified.
    """

    def __init__(self, cfg):
        self.cfg = cfg
        self.last_note = ""                 # human readable reason of the last decision
        self._d3d12 = None

    # -- settings / paths ---------------------------------------------------------------
    @staticmethod
    def supported():
        return platform.system() == "Windows"

    def mode(self):
        value = str(self.cfg.get("translation_mode", "Auto"))
        return value if value in TRANSLATION_MODES else "Auto"

    @property
    def hidden(self):
        return not str(self.cfg.get("translation_folder", "")).startswith("Visible")

    @property
    def root(self):
        return APP_DIR / (".translation" if self.hidden else "translation")

    @property
    def cache_dir(self):
        return self.root / "cache"

    def tlog(self, text):
        """Append one line to <translation folder>/engine.log - open the folder to see what happened."""
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            log = self.root / "engine.log"
            with open(log, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
            if log.stat().st_size > 200_000:
                log.write_text("\n".join(log.read_text("utf-8").splitlines()[-300:]) + "\n", "utf-8")
        except OSError:
            pass

    def _prepare_root(self):
        self.root.mkdir(parents=True, exist_ok=True)
        notes = {"engine": "Mesa OpenGL-on-D3D12 DLLs (opengl32.dll, libgallium_wgl.dll, dxil.dll ...) are stored here.",
                 "cache": "Translated shader cache. Mesa fills it while Minecraft runs.",
                 "jre": "Private Java copy (links) that loads the engine DLLs. Built on the first translated launch."}
        for sub, text in notes.items():
            try:
                (self.root / sub).mkdir(exist_ok=True)
                note = self.root / sub / "README.txt"
                if not note.exists():
                    note.write_text(text + "\nSafe to delete: it is rebuilt automatically.\n", "utf-8")
            except OSError:
                pass
        if platform.system() == "Windows":
            try:
                import ctypes
                attrs = ctypes.windll.kernel32.GetFileAttributesW(str(self.root))
                if attrs != -1:
                    new = (attrs | FILE_ATTRIBUTE_HIDDEN) if self.hidden else (attrs & ~FILE_ATTRIBUTE_HIDDEN)
                    ctypes.windll.kernel32.SetFileAttributesW(str(self.root), new)
            except Exception:
                pass

    def _state(self):
        try:
            return json.loads(TRANSLATION_STATE.read_text("utf-8"))
        except Exception:
            return {}

    def _save_state(self, data):
        try:
            TRANSLATION_STATE.write_text(json.dumps(data), "utf-8")
        except OSError:
            pass

    def reset_state(self):
        """Forget an automatic OpenGL fallback and any failed engine download (mode change / retry button)."""
        self._save_state({})

    def _update_state(self, **kw):
        data = self._state()
        for key, value in kw.items():
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
        self._save_state(data)

    def engine_failure(self):
        """{'time','reason'} when an engine download failed recently (no new attempt before the retry delay)."""
        fail = self._state().get("engine_fail")
        if fail and fail.get("v") == 2 and time.time() - float(fail.get("time", 0)) < ENGINE_RETRY_SECONDS:
            return fail                                    # (entries from older versions are ignored: retry at once)
        return None

    def d3d12_available(self):
        if self._d3d12 is None:
            self._d3d12 = d3d12_capable()
        return self._d3d12

    # -- engine files ------------------------------------------------------------------
    def _engine_sources(self):
        dirs = [APP_DIR / "engine"]
        if getattr(sys, "frozen", False):
            dirs.append(Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)) / "engine")
            dirs.append(Path(sys.executable).parent / "engine")
        dirs += [Path(__file__).resolve().parent / "engine", Path.cwd() / "engine"]
        return [d for d in dirs if d.is_dir()]

    def engine_dir(self):
        return self.root / "engine"

    def engine_missing(self):
        return [n for n in ENGINE_REQUIRED if not (self.engine_dir() / n).is_file()]

    def engine_signature(self):
        parts = []
        for n in ENGINE_FILES:
            p = self.engine_dir() / n
            if p.is_file():
                st = p.stat()
                parts.append(f"{n}:{st.st_size}:{st.st_mtime_ns}")
        return hashlib.sha1("|".join(parts).encode()).hexdigest()[:12]

    @staticmethod
    def _download_engine_file(repo, ref, item, dest):
        """Download one engine file from GitHub, verified (git blob sha, or sha256 when stored with Git LFS)."""
        quoted = requests.utils.quote(item["path"])
        tmp = dest.with_name(f"{dest.name}.{uuid.uuid4().hex[:8]}.part")
        try:
            if int(item.get("size", 0)) < 400:                    # tiny file: maybe a Git LFS pointer
                r = http_get(f"{GH_API}/repos/{repo}/git/blobs/{item['sha']}",
                             headers={"Accept": "application/vnd.github.raw+json"})
                r.raise_for_status()
                if r.content.startswith(b"version https://git-lfs"):
                    oid = re.search(rb"oid sha256:([0-9a-f]{64})", r.content).group(1).decode()
                    url, digest, expected = f"{GH_MEDIA}/{repo}/{ref}/{quoted}", hashlib.sha256(), oid
                else:
                    tmp.write_bytes(r.content)
                    url = None
            else:
                url = f"{GH_RAW}/{repo}/{ref}/{quoted}"
                digest = hashlib.sha1(f"blob {item['size']}\0".encode())
                expected = item["sha"]
            if url:
                with http_get(url, stream=True, timeout=60) as r:
                    r.raise_for_status()
                    with open(tmp, "wb") as f:
                        for chunk in r.iter_content(1 << 18):
                            f.write(chunk)
                            digest.update(chunk)
                if digest.hexdigest() != expected:
                    raise IOError(f"Checksum mismatch for {dest.name}")
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)

    @staticmethod
    def _extract_7z(archive, dest):
        """Extract a .7z without bundling anything: Windows 10+ tar.exe (libarchive) -> 7-Zip -> py7zr."""
        archive, dest = str(archive), str(dest)
        Path(dest).mkdir(parents=True, exist_ok=True)
        tools = []
        windir = os.environ.get("SystemRoot", r"C:\Windows")
        tools.append([str(Path(windir) / "System32" / "tar.exe"), "-xf", archive, "-C", dest])
        for exe in (shutil.which("7z"), shutil.which("7za"), shutil.which("7zz"),
                    r"C:\Program Files\7-Zip\7z.exe", r"C:\Program Files (x86)\7-Zip\7z.exe"):
            if exe and Path(exe).is_file():
                tools.append([exe, "x", "-y", f"-o{dest}", archive])
        errors = []
        for cmd in tools:
            if not Path(cmd[0]).is_file() and not shutil.which(cmd[0]):
                continue
            try:
                res = subprocess.run(cmd, capture_output=True, timeout=300, creationflags=NO_WINDOW)
                if res.returncode == 0:
                    return
                errors.append(res.stderr.decode("utf-8", "replace")[-200:])
            except (OSError, subprocess.SubprocessError) as exc:
                errors.append(str(exc))
        try:
            import py7zr                                       # optional: pip install py7zr
            with py7zr.SevenZipFile(archive) as z:
                z.extractall(dest)
            return
        except ImportError:
            pass
        raise RuntimeError("Could not unpack the .7z (need Windows tar.exe or 7-Zip). " + " ".join(errors)[:200])

    @staticmethod
    def _download_7zr(dest):
        """Official stand-alone 7-Zip console extractor (about 600 KB) - used when Windows tar.exe cannot read .7z."""
        with http_get("https://www.7-zip.org/a/7zr.exe", stream=True, timeout=60) as r:
            r.raise_for_status()
            with open(dest, "wb") as f:
                for chunk in r.iter_content(1 << 16):
                    f.write(chunk)

    def _mesa_assets(self):
        """(tag, [{name, size, browser_download_url}]) of the newest mesa-dist-win release. GitHub API first; when it
        is rate limited, read the public release web page instead (no limit like the API has)."""
        try:
            r = http_get(MESA_LATEST)
            r.raise_for_status()
            rel = r.json()
            found = [a for a in rel.get("assets", []) if a["name"].lower().endswith((".7z", ".zip"))]
            if found:
                return rel.get("tag_name", "?"), found
        except Exception as exc:                    # noqa: BLE001
            self.tlog(f"release API unavailable ({exc}); reading the release web page")
        home = MESA_HOME
        r = http_get(f"{home}/releases/latest")
        r.raise_for_status()
        tag = r.url.rstrip("/").split("/")[-1]
        page = http_get(f"{home}/releases/expanded_assets/{tag}")
        page.raise_for_status()
        assets = []
        for href in dict.fromkeys(re.findall(r'href="(/pal1000/mesa-dist-win/releases/download/[^"]+)"', page.text)):
            name = requests.utils.unquote(href.rsplit("/", 1)[-1])
            if name.lower().endswith((".7z", ".zip")):
                assets.append({"name": name, "size": 0, "browser_download_url": MESA_HOME.split("/pal1000")[0] + href})
        return tag, assets

    def _download_mesa(self, eng, status=None):
        """Last resort: take the Mesa GLon12 files from the public mesa-dist-win release (x64 build)."""
        if _host_arch() not in ("x64", "AMD64", "x86_64", "amd64"):
            raise RuntimeError(f"No public Mesa build for {_host_arch()}")
        tag, assets = self._mesa_assets()
        names = ", ".join(a["name"] for a in assets) or "none"
        self.tlog(f"mesa release {tag}: assets = {names}")

        def score(a):                                   # prefer 'release' + 'msvc', never debug / development / pdb
            n = a["name"].lower()
            if any(bad in n for bad in ("debug", "devel", "pdb", "arm", "x86.", "-x86", "mingw")) and "msvc" not in n:
                return -1
            return (3 if "release" in n else 0) + (2 if "msvc" in n else 0) - (5 if any(b in n for b in ("debug", "devel", "pdb")) else 0)
        asset = max(assets, key=score, default=None)
        if not asset or score(asset) < 1:
            raise RuntimeError(f"no usable Mesa archive in release (assets: {names})")
        work = self.root / "download"
        rmtree_safe(work)
        work.mkdir(parents=True)
        try:
            if status:
                status("Downloading Mesa D3D12 engine (about 60 MB)...")
            self.tlog(f"downloading {asset['name']} ({asset['size']} bytes)")
            arc = work / asset["name"]
            with http_get(asset["browser_download_url"], stream=True, timeout=60) as resp:
                resp.raise_for_status()
                with open(arc, "wb") as f:
                    for chunk in resp.iter_content(1 << 20):
                        f.write(chunk)
            if status:
                status("Unpacking engine...")
            out = work / "x"
            if arc.suffix.lower() == ".zip":
                with zipfile.ZipFile(arc) as z:
                    z.extractall(out)
            else:
                try:
                    self._extract_7z(arc, out)
                except RuntimeError as first:
                    self.tlog(f"extract failed ({first}); trying stand-alone 7zr.exe")
                    exe = work / "7zr.exe"
                    self._download_7zr(exe)
                    res = subprocess.run([str(exe), "x", "-y", f"-o{out}", str(arc)], capture_output=True, timeout=300,
                                         creationflags=NO_WINDOW)
                    if res.returncode != 0:
                        raise RuntimeError(f"7zr failed: {res.stderr.decode('utf-8', 'replace')[-150:]}") from first
            found = {}
            for name in ENGINE_FILES:                   # prefer files inside an x64 folder, any depth
                hits = sorted((p for p in out.rglob(name) if p.is_file()),
                              key=lambda p: (0 if any(part.lower() == "x64" for part in p.parts) else 1, len(p.parts)))
                if hits:
                    found[name] = hits[0]
            if "opengl32.dll" not in found:
                raise RuntimeError("opengl32.dll not found inside the Mesa archive")
            for name, src in found.items():
                shutil.copyfile(src, eng / name)
            self.tlog(f"copied {', '.join(sorted(found))}; not in archive: "
                      f"{', '.join(n for n in ENGINE_FILES if n not in found) or 'none'}")
        finally:
            rmtree_safe(work)

    _engine_lock = threading.Lock()

    def ensure_engine(self, status=None, force=False):
        """Only ONE engine download runs at a time (start-up job, launch and the Download button used to collide)."""
        if not Translation._engine_lock.acquire(blocking=force):
            return self.engine_missing()                       # another job is already fetching the files
        try:
            return self._ensure_engine(status, force)
        finally:
            Translation._engine_lock.release()

    def _ensure_engine(self, status=None, force=False):
        """Fills the translation folder: bundled copy -> your GitHub repo (engine/) -> public Mesa build.
        A failure is remembered (no network retry for a few hours) so launching never stalls on it.
        Returns the list of still missing required files."""
        eng = self.engine_dir()
        eng.mkdir(parents=True, exist_ok=True)
        for name in ENGINE_FILES:
            for src_dir in self._engine_sources():
                src, dst = src_dir / name, eng / name
                if src.is_file() and src.stat().st_size > 0:            # first source that has the file wins
                    if not (dst.is_file() and filecmp.cmp(src, dst, shallow=False)):   # same size is not enough
                        shutil.copyfile(src, dst)
                    break
        if not self.engine_missing():
            return []
        if not force and self.engine_failure():
            self.tlog("skipping download: it failed recently (Settings > Translation Engine > Download retries now)")
            return self.engine_missing()
        reasons = []
        repo = str(self.cfg.get("engine_repo") or "greeko2030-afk/Supersonic-Client")
        if status:
            status("Downloading D3D12 translation engine...")
        for name in [n for n in ENGINE_FILES if not (eng / n).is_file()]:
            try:
                state, _ = gh_fetch_direct(repo, f"engine/{name}", eng / name)
                self.tlog(f"repo engine/{name}: {state}")
            except Exception as exc:               # noqa: BLE001
                reasons.append(f"{repo}/{name}: {exc}")
                self.tlog(f"repo engine/{name} download failed: {exc}")
        if self.engine_missing():
            try:
                self._download_mesa(eng, status)
            except Exception as exc:               # noqa: BLE001
                reasons.append(f"Mesa: {exc}")
                self.tlog(f"mesa download failed: {exc}")
        missing = self.engine_missing()
        if missing:
            self._update_state(engine_fail={"v": 2, "time": time.time(), "reason": " | ".join(reasons)[:300] or "files missing"})
        else:
            self._update_state(engine_fail=None)
        return missing

    def warm(self, status=None):
        """Background start-up job (Windows + D3D12 GPU): creates the folder, fetches the engine, builds the shadow JRE
        so the FIRST game start is already translated. Safe to call repeatedly; never raises."""
        try:
            if not self.supported() or self.mode() == "OpenGL":
                return False
            self._prepare_root()
            self._write_readme()
            self.tlog(f"warm: mode={self.mode()} d3d12_detected={self.d3d12_available()}")
            missing = self.ensure_engine(status)
            self.tlog("warm: engine ready" if not missing else f"warm: still missing {', '.join(missing)}")
            if not missing:
                self._prebuild_jre()
            return not missing
        except Exception:                           # noqa: BLE001
            return False

    def _prebuild_jre(self):
        """Build the shadow JRE for the Java runtimes already installed, so the first translated launch is instant."""
        try:
            for exe in sorted((MC_ROOT / "runtime").glob("*/*/*/bin/javaw.exe"))[:3]:
                shadow = self._shadow_jre(exe)
                self.tlog(f"shadow JRE ready: {shadow}")
        except Exception as exc:                               # noqa: BLE001 - built at launch time instead
            self.tlog(f"shadow JRE prebuild skipped: {exc}")

    def _engine_now_or_later(self):
        """Engine files are missing at launch time: copy bundled ones instantly, otherwise fetch in the background
        (the game starts right away with OpenGL instead of waiting for a download)."""
        eng = self.engine_dir()
        for src_dir in self._engine_sources():
            for name in ENGINE_FILES:
                src, dst = src_dir / name, eng / name
                if src.is_file() and src.stat().st_size > 0 and not dst.is_file():
                    shutil.copyfile(src, dst)
        if self.engine_missing() and not self.engine_failure() and not getattr(self, "_bg_running", False):
            self._bg_running = True

            def job():
                try:
                    self.ensure_engine()
                finally:
                    self._bg_running = False
            threading.Thread(target=job, daemon=True).start()
        return self.engine_missing()

    def _write_readme(self):
        note = self.root / "README.txt"
        if not note.exists():
            try:
                note.write_text("Supersonic Client - OpenGL to Direct3D 12 translation files.\n"
                                "engine/ = Mesa GLon12 DLLs, jre/ = private Java copy that loads them, cache/ = translated shaders.\n"
                                "Safe to delete: everything is rebuilt automatically.\n", "utf-8")
            except OSError:
                pass

    # -- shadow JRE --------------------------------------------------------------------
    def _link_file(self, src, dst):
        try:
            os.link(src, dst)
        except OSError:
            shutil.copy2(src, dst)

    @staticmethod
    def _jre_broken(dst, home):
        """Relative paths of the real JRE that do NOT resolve inside the shadow copy (broken junction / missing file).
        os.path.exists() follows links, so a junction whose target vanished counts as missing. Looks into bin/ too."""
        bad = [e.name for e in home.iterdir() if e.name != "bin" and not os.path.exists(dst / e.name)]
        if (home / "bin").is_dir():
            bad += [f"bin/{e.name}" for e in (home / "bin").iterdir() if not os.path.exists(dst / "bin" / e.name)]
        for rel in ("lib/jvm.cfg", "lib/modules", "conf", "bin/server/jvm.dll", "bin/client/jvm.dll"):
            if (home / rel).exists() and not os.path.exists(dst / rel):     # what java.exe needs to even start
                parts = rel.split("/")
                top = "/".join(parts[:2]) if parts[0] == "bin" else parts[0]
                if top not in bad:
                    bad.append(top)
        return bad

    def _shadow_jre(self, java_exe):
        java_exe = Path(java_exe).resolve()
        home = java_exe.parent.parent
        if not (home / "lib").is_dir():
            raise RuntimeError(f"Java folder is incomplete (no lib folder): {home}")
        if not any(home.glob("lib/jvm.cfg")) and not any(home.glob("lib/*/jvm.cfg")):
            raise RuntimeError(f"Java runtime is damaged (no jvm.cfg): {home}")
        if not any(home.glob("bin/*/jvm.dll")) and platform.system() == "Windows":
            raise RuntimeError(f"Java runtime is damaged (no bin\\server\\jvm.dll): {home}")
        st = java_exe.stat()
        key = hashlib.sha1(f"{home}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:10]
        dst = self.root / "jre" / key
        shadow_exe = dst / "bin" / java_exe.name
        marker = dst / ".ready"
        sig = self.engine_signature()
        if marker.is_file() and shadow_exe.exists() and marker.read_text("utf-8") == sig:
            if not self._jre_broken(dst, home):
                return shadow_exe
            self.tlog(f"shadow JRE {key} has broken links - rebuilding")
        rmtree_safe(dst)
        (dst / "bin").mkdir(parents=True)
        for entry in home.iterdir():                          # lib, conf, legal, release ... are shared by link
            if entry.name == "bin":
                continue
            target = dst / entry.name
            _dir_link(target, entry) if entry.is_dir() else self._link_file(entry, target)
        for entry in (home / "bin").iterdir():
            target = dst / "bin" / entry.name
            _dir_link(target, entry) if entry.is_dir() else self._link_file(entry, target)
        for name in ENGINE_FILES:                             # the translation layer sits next to java(w).exe
            src = self.engine_dir() / name
            if src.is_file():
                target = dst / "bin" / name
                if os.path.lexists(target):
                    target.unlink()
                self._link_file(src, target)
        for name in self._jre_broken(dst, home):              # a junction that does not work: use a real copy instead
            self.tlog(f"shadow JRE: link '{name}' unusable - copying it")
            rmtree_safe(dst / name)
            src = home / name
            shutil.copytree(src, dst / name) if src.is_dir() else shutil.copy2(src, dst / name)
        still = self._jre_broken(dst, home)
        if still:                                             # give up cleanly: the launcher then plays with OpenGL
            rmtree_safe(dst)
            raise RuntimeError(f"shadow Java copy is incomplete ({', '.join(still)})")
        marker.write_text(sig, "utf-8")
        return shadow_exe

    # -- decision ----------------------------------------------------------------------
    def describe(self):
        """Short status for the settings page."""
        if not self.supported():
            return "Windows only - not used on this system"
        if not self.d3d12_available():
            return "No Direct3D 12 GPU found - OpenGL is used"
        missing = self.engine_missing()
        if not missing:
            return "Direct3D 12 detected - engine ready"
        fail = self.engine_failure()
        if fail:
            return f"Engine download failed ({fail.get('reason', '')[:90]}) - using OpenGL. Press Retry."
        return "Direct3D 12 detected - engine downloads in the background"

    def plan(self, java_exe, status=None):
        """Returns {'mode','java','env'} to run Minecraft through D3D12, or None for plain OpenGL (reason in last_note)."""
        self.last_note = ""
        mode = self.mode()
        if not self.supported():
            self.last_note = "Translation is Windows-only"
            return None
        if mode == "OpenGL":
            self.last_note = "OpenGL selected"
            return None
        if mode == "Auto":                                  # the native driver is several times faster than D3D12
            self.last_note = "Auto: native OpenGL (fastest)"
            return None
        state = self._state()
        if mode == "Auto" and state.get("auto_off") and state.get("sig") == self.engine_signature():
            self.last_note = "D3D12 crashed earlier - Auto switched to OpenGL (choose D3D12 to retry)"
            return None
        if not self.d3d12_available():
            self.last_note = "No Direct3D 12 capable GPU found - using OpenGL"
            return None
        java = shutil.which(str(java_exe)) if not Path(str(java_exe)).is_absolute() else str(java_exe)
        if not java or not Path(java).is_file():
            self.last_note = "Java executable not found - using OpenGL"
            return None
        try:
            self._prepare_root()
            missing = self.ensure_engine(status) if not self.engine_missing() else self._engine_now_or_later()
            if missing:
                fail = self.engine_failure()
                self.last_note = (f"Translation engine unavailable ({fail['reason'][:80]}) - using OpenGL" if fail else
                                  "Translation engine is downloading in the background - OpenGL this time")
                return None
            arch = _pe_machine(self.engine_dir() / "opengl32.dll")
            if arch and arch != _host_arch():
                self.last_note = f"Engine is {arch} but this PC is {_host_arch()} - using OpenGL"
                return None
            if status:
                status("Preparing D3D12 translation...")
            shadow = self._shadow_jre(java)
            self.cache_dir.mkdir(parents=True, exist_ok=True)
        except Exception as e:                   # noqa: BLE001 - never block the game because of the optional layer
            self.last_note = f"Translation setup failed ({e}) - using OpenGL"
            return None
        env = {
            "GALLIUM_DRIVER": "d3d12",
            **({"mesa_glthread": "true"} if self.cfg.get("d3d12_glthread") else {}),   # GL driver on its own thread
            "MESA_SHADER_CACHE_DIR": str(self.cache_dir),
            "MESA_GLSL_CACHE_DIR": str(self.cache_dir),
            "MESA_SHADER_CACHE_MAX_SIZE": "1G",
        }
        self.last_note = "Using OpenGL -> D3D12 translation"
        return {"mode": "D3D12", "java": str(shadow), "env": env}

    def record_launch(self, plan_used, crashed_early):
        """Called by the UI after a game run. An early crash while translating makes Auto fall back to OpenGL."""
        if not plan_used or not crashed_early:
            return False
        if self.mode() == "Auto":
            self._save_state({"auto_off": True, "sig": self.engine_signature(), "time": time.time()})
            return True
        return False

    def clear(self):
        """Deletes translated files (shader cache + shadow JRE). Engine DLLs stay. Returns bytes freed."""
        freed = 0
        for base in (APP_DIR / ".translation", APP_DIR / "translation"):
            for sub in ("cache", "jre"):
                path = base / sub
                if path.exists():
                    if sub == "cache":
                        freed += dir_size(path)
                    rmtree_safe(path)
        return freed



# ----------------------------------------------------------------------------
# Mod loader versions (exact, newest first) - never guess, never fall back to an old build silently
# ----------------------------------------------------------------------------
FABRIC_META = "https://meta.fabricmc.net/v2"
QUILT_META = "https://meta.quiltmc.org/v3"
NEOFORGE_MAVEN = "https://maven.neoforged.net/releases/net/neoforged/neoforge/maven-metadata.xml"
_LOADER_CACHE = {}
_PRE_RELEASE = re.compile(r"(alpha|beta|rc|pre|snapshot)", re.I)


def loader_versions(loader, mc, ttl=600):
    """All loader versions for a Minecraft version, newest first. Raises on network problems."""
    key = (loader, mc)
    hit = _LOADER_CACHE.get(key)
    if hit and time.time() - hit[0] < ttl:
        return list(hit[1])
    versions = []
    if loader in ("fabric", "quilt"):
        base = FABRIC_META if loader == "fabric" else QUILT_META
        r = http_get(f"{base}/versions/loader/{mc}")
        r.raise_for_status()
        for entry in r.json():
            info = entry.get("loader", {})
            ver = str(info.get("version", ""))
            if ver:
                stable = info.get("stable", not _PRE_RELEASE.search(ver))
                versions.append((ver, bool(stable)))
    elif loader == "forge":
        listing = mll.forge.list_forge_versions() if hasattr(mll, "forge") else []
        versions = [(v.split("-", 1)[1], True) for v in listing if v.startswith(mc + "-")]
    elif loader == "neoforge":
        parts = mc_parts(mc) or (1, 21)
        prefix = f"{parts[1]}.{parts[2] if len(parts) > 2 else 0}."
        r = http_get(NEOFORGE_MAVEN)
        r.raise_for_status()
        for ver in re.findall(r"<version>([^<]+)</version>", r.text):
            if ver.startswith(prefix):
                versions.append((ver, not _PRE_RELEASE.search(ver)))
    # stable builds first, then newest; sorting by the numbers (0.16.9 < 0.20.1 < 0.100.0), not as text
    versions.sort(key=lambda v: _natural_key(v[0]), reverse=True)
    stable = [v for v, ok in versions if ok]
    ordered = stable + [v for v, ok in versions if not ok]        # stable builds first, each group newest first
    _LOADER_CACHE[key] = (time.time(), ordered)
    return list(ordered)


_MC_LIST = {}


def minecraft_versions(snapshots=False, ttl=3600):
    """Every Minecraft version id from Mojang's manifest, newest first (releases only unless snapshots=True).
    Raises on network errors; callers fall back to a short built-in list."""
    hit = _MC_LIST.get(snapshots)
    if hit and time.time() - hit[0] < ttl:
        return list(hit[1])
    data = http_get(VERSION_MANIFEST).json()
    ids = [v["id"] for v in data["versions"] if snapshots or v["type"] == "release"]
    _MC_LIST[snapshots] = (time.time(), ids)
    return list(ids)


def latest_loader_version(loader, mc):
    """Newest stable loader version for this Minecraft version ('' when it cannot be looked up)."""
    try:
        versions = loader_versions(loader, mc)
    except Exception:                        # noqa: BLE001 - offline: the library falls back to its own default
        return ""
    stable = [v for v in versions if not _PRE_RELEASE.search(v)]
    return (stable or versions or [""])[0]


def loader_version_from_id(version_id, mc):
    """'fabric-loader-0.16.9-1.21.4' -> '0.16.9'"""
    m = re.match(r"^(?:fabric|quilt)-loader-(.+)-" + re.escape(mc) + r"$", version_id or "")
    return m.group(1) if m else ""



# ----------------------------------------------------------------------------
# Fast first install: everything Minecraft needs is downloaded in parallel BEFORE minecraft-launcher-lib runs
# (the library downloads file by file, one after another - that is what makes the first start so slow)
# ----------------------------------------------------------------------------
VERSION_MANIFEST = "https://piston-meta.mojang.com/mc/game/version_manifest_v2.json"
JAVA_RUNTIMES = "https://launchermeta.mojang.com/v1/products/java-runtime/2ec0cc96c44e5a76b9c8b7c39df7210883d12871/all.json"
ASSET_URL = "https://resources.download.minecraft.net"
TIMING_LOG = APP_DIR / "launch-timing.log"


def _fetch_plain(url, dest, sha1=None, size=None):
    """Download one file unless it is already there with the right size. Verified with sha1. No cache duplicate."""
    dest = Path(dest)
    try:
        if dest.is_file() and (size is None or dest.stat().st_size == size):
            return False
    except OSError:
        pass
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f"{dest.name}.{uuid.uuid4().hex[:8]}.part")
    digest = hashlib.sha1()
    try:
        with http_get(url, stream=True, timeout=30) as r:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 18):
                    f.write(chunk)
                    digest.update(chunk)
        if sha1 and digest.hexdigest() != sha1.lower():
            raise IOError(f"Hash mismatch for {dest.name}")
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return True


def _os_name():
    return {"Windows": "windows", "Darwin": "osx"}.get(platform.system(), "linux")


def _rules_allow(rules):
    """Mojang library rules: last matching rule wins; no rules = allowed. Feature rules never match (launcher has none)."""
    if not rules:
        return True
    allowed = False
    for rule in rules:
        if rule.get("features"):
            continue
        osr = rule.get("os") or {}
        if osr.get("name") and osr["name"] != _os_name():
            continue
        if osr.get("arch") and osr["arch"] != ("x86" if platform.machine().lower() in ("x86", "i386", "i686") else "x64"):
            continue
        allowed = rule.get("action") == "allow"
    return allowed


def _runtime_platform():
    machine = platform.machine().lower()
    if platform.system() == "Windows":
        return "windows-arm64" if machine in ("arm64", "aarch64") else ("windows-x64" if machine in ("amd64", "x86_64") else "windows-x86")
    if platform.system() == "Darwin":
        return "mac-os-arm64" if machine in ("arm64", "aarch64") else "mac-os"
    return "linux" if machine in ("amd64", "x86_64") else "linux-i386"


def fast_prefetch(mc, status=lambda s: None, progress=lambda f: None, workers=32, timings=None):
    """Downloads client jar, libraries, assets and the bundled Java runtime of one Minecraft version in parallel.
    Writes into the standard minecraft-launcher-lib layout, so the library afterwards only verifies. Never fatal."""
    t0 = time.time()
    timings = timings if timings is not None else {}
    try:
        manifest = http_get(VERSION_MANIFEST).json()
        entry = next((v for v in manifest["versions"] if v["id"] == mc), None)
        if not entry:
            return False
        vdir = MC_ROOT / "versions" / mc
        vjson = vdir / f"{mc}.json"
        if not vjson.is_file():
            _fetch_plain(entry["url"], vjson, entry.get("sha1"))
        data = json.loads(vjson.read_text("utf-8"))
        jobs = []                                          # (url, dest, sha1, size)
        client = data.get("downloads", {}).get("client")
        if client:
            jobs.append((client["url"], vdir / f"{mc}.jar", client.get("sha1"), client.get("size")))
        for lib in data.get("libraries", []):
            art = (lib.get("downloads") or {}).get("artifact")
            if art and art.get("url") and _rules_allow(lib.get("rules")):
                jobs.append((art["url"], MC_ROOT / "libraries" / art["path"], art.get("sha1"), art.get("size")))
        index = data.get("assetIndex")
        if index:
            idx_path = MC_ROOT / "assets" / "indexes" / f"{index['id']}.json"
            _fetch_plain(index["url"], idx_path, index.get("sha1"), index.get("size"))
            objects = json.loads(idx_path.read_text("utf-8")).get("objects", {})
            for obj in objects.values():
                h = obj["hash"]
                jobs.append((f"{ASSET_URL}/{h[:2]}/{h}", MC_ROOT / "assets" / "objects" / h[:2] / h, h, obj.get("size")))
        runtime = data.get("javaVersion", {}).get("component")
        if runtime:
            try:
                jobs += _runtime_jobs(runtime)
            except Exception:                              # noqa: BLE001 - the library still installs it
                pass
        timings["plan"] = round(time.time() - t0, 2)
        todo = [j for j in jobs if not (j[1].is_file() and (j[3] is None or j[1].stat().st_size == j[3]))]
        if not todo:
            return True
        total, done, lock = len(todo), [0], threading.Lock()

        def one(job):
            _fetch_plain(*job)
            with lock:
                done[0] += 1
                if done[0] % 25 == 0 or done[0] == total:
                    status(f"Downloading game files {done[0]}/{total}")
                    progress(done[0] / total)

        t1 = time.time()
        with ThreadPoolExecutor(workers) as ex:
            for fut in as_completed([ex.submit(one, j) for j in todo]):
                fut.result()
        timings["download"] = round(time.time() - t1, 2)
        timings["files"] = total
        return True
    except Exception:                                      # noqa: BLE001 - fall back to the library's own installer
        return False


def _runtime_jobs(component):
    """Download jobs for Mojang's bundled Java runtime (same folder layout minecraft-launcher-lib uses)."""
    plat = _runtime_platform()
    allj = http_get(JAVA_RUNTIMES).json()
    manifest_url = allj[plat][component][0]["manifest"]["url"]
    base = MC_ROOT / "runtime" / component / plat / component
    jobs = []
    for rel, info in http_get(manifest_url).json()["files"].items():
        if info.get("type") == "file":
            raw = info["downloads"]["raw"]
            jobs.append((raw["url"], base / rel, raw.get("sha1"), raw.get("size")))
    return jobs


def log_timing(inst_name, timings):
    try:
        APP_DIR.mkdir(parents=True, exist_ok=True)
        with open(TIMING_LOG, "a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {inst_name}: {json.dumps(timings)}\n")
        lines = TIMING_LOG.read_text("utf-8").splitlines()[-200:]
        TIMING_LOG.write_text("\n".join(lines) + "\n", "utf-8")
    except OSError:
        pass


class Launcher:
    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.translation = Translation(cfg)
        self.on_instance_changed = None                        # UI sets this to persist loader changes

    # -- fast launch path: a version that was installed once is not re-verified / re-downloaded --
    @staticmethod
    def _key(inst):
        return f"{inst.mc}|{inst.loader}|{inst.loader_version}"

    @staticmethod
    def _ready():
        try:
            return json.loads(READY_FILE.read_text("utf-8"))
        except Exception:
            return {}

    def is_ready(self, inst):
        vid = self._ready().get(self._key(inst))
        if not vid:
            return None
        ok = (MC_ROOT / "versions" / vid / f"{vid}.json").exists() and \
             (MC_ROOT / "versions" / inst.mc / f"{inst.mc}.jar").exists()
        return vid if ok else None

    def invalidate(self, inst):
        ready = self._ready()
        if ready.pop(self._key(inst), None):
            READY_FILE.write_text(json.dumps(ready), "utf-8")

    def prepare(self, inst, status=lambda s: None, progress=lambda f: None):
        """Install Minecraft + loader once. Later calls return instantly. Safe to call from several threads."""
        with self.lock:
            vid = self.is_ready(inst)
            if vid:
                return vid
            MC_ROOT.mkdir(parents=True, exist_ok=True)
            timings, t0 = {}, time.time()
            cb = make_cb(status, progress)
            status(f"Downloading Minecraft {inst.mc}...")
            fast_prefetch(inst.mc, status, progress, workers=max(16, int(self.cfg.get("max_connections", 16)) * 2), timings=timings)
            t1 = time.time()
            if inst.loader == "vanilla":
                status(f"Checking Minecraft {inst.mc}...")
                mll.install.install_minecraft_version(inst.mc, str(MC_ROOT), callback=cb)
                vid = inst.mc
            else:                                  # the loader installers install (verify) Minecraft themselves
                status(f"Preparing {inst.loader.title()}...")
                vid = self.install_loader(inst, cb)
            timings["library"] = round(time.time() - t1, 2)
            timings["total"] = round(time.time() - t0, 2)
            ready = self._ready()
            ready[self._key(inst)] = vid
            READY_FILE.write_text(json.dumps(ready), "utf-8")
            log_timing(inst.name, timings)
            return vid

    def java_major(self, version_id):
        try:
            data = json.loads((MC_ROOT / "versions" / version_id / f"{version_id}.json").read_text("utf-8"))
            if "javaVersion" in data:
                return int(data["javaVersion"]["majorVersion"])
            if "inheritsFrom" in data:
                return self.java_major(data["inheritsFrom"])
        except Exception:
            pass
        return 17

    def hydrogen_args(self, status=None):
        """Hydrogen selected: LWJGL takes its OpenGL functions from hydrogen_gl.dll."""
        if self.cfg.get("renderer") != "Hydrogen" or not sys.platform.startswith("win"):
            return []
        import hydrogen
        path = hydrogen.ensure(HYDROGEN_DIR, status or (lambda s: None))
        if not path:
            if status:
                status("Hydrogen is not available - starting with OpenGL")
            return []
        return [f"-Dorg.lwjgl.opengl.libname={path}"]

    def jvm_args(self, java):
        ram = int(self.cfg.get("ram_mb", 8192))
        mode = self.cfg.get("perf_mode", "")
        args = [f"-Xmx{ram}M", f"-Xms{min(ram, 2048)}M", "-Dfile.encoding=UTF-8",
                "-Djava.net.preferIPv4Stack=true", "-XX:+DisableExplicitGC", "-XX:-UsePerfData",
                "-Xshare:auto"]
        if mode.startswith("Low"):
            return args
        if java >= 21:
            args.append("-XX:+UseZGC")
            if java < 24:                       # generational ZGC flag only exists on Java 21-23
                args.append("-XX:+ZGenerational")
        else:
            args += G1_FLAGS                    # ZGenerational would crash Java 17 (Minecraft 1.18-1.20.4)
        # NOTE: no -XX:+AlwaysPreTouch - it touches the whole heap at start and adds seconds to every launch.
        if platform.system() == "Darwin":
            args.append("-XstartOnFirstThread")
        return args

    def _pick(self, prefix, mc, lver):
        installed = [v["id"] for v in mll.utils.get_installed_versions(str(MC_ROOT))]
        if lver and f"{prefix}-{lver}-{mc}" in installed:
            return f"{prefix}-{lver}-{mc}"
        matches = sorted((i for i in installed if i.startswith(prefix) and i.endswith(f"-{mc}")), key=_natural_key)
        if not matches:
            raise RuntimeError(f"{prefix} install for {mc} not found")
        return matches[-1]

    def loader_in_use(self, inst):
        """Loader version this instance runs with: the chosen one, else the installed one, else ''."""
        return inst.loader_version or loader_version_from_id(self.is_ready(inst) or "", inst.mc)

    @staticmethod
    def _mods_signature(inst):
        parts = []
        for p in sorted(inst.mods_dir.glob("*.jar")) if inst.mods_dir.exists() else []:
            st = p.stat()
            parts.append(f"{p.name}:{st.st_size}:{st.st_mtime_ns}")
        return hashlib.sha1("|".join(parts).encode()).hexdigest()[:16]

    def align_loader(self, inst):
        """Mods say 'fabricloader >=0.20.1' but 0.16.1 is installed -> crash. Pick a loader version that satisfies
        every installed mod and switch the instance to it. Returns the new version or None when nothing changed."""
        if inst.loader not in ("fabric", "quilt") or not inst.mods_dir.exists():
            return None
        ready = self._ready()
        stamp = f"loader-ok|{self._key(inst)}|{self._mods_signature(inst)}"
        seen = ready.get(stamp)
        if seen is True or (seen and time.time() - float(seen) < 3600):
            return None                                       # this exact mods folder was checked already
        preds = []
        for jar in inst.mods_dir.glob("*.jar"):
            meta = read_jar_meta(jar)
            pred = meta["deps"].get("fabricloader") if meta else None
            if pred:
                preds.append(pred)
        current = self.loader_in_use(inst)
        ok = lambda v: all(mc_matches(p, v) for p in preds)    # noqa: E731
        if not preds or (current and ok(current)):
            ready[stamp] = True
            READY_FILE.write_text(json.dumps(ready), "utf-8")
            return None
        if not current:
            return None                                       # not installed yet: the newest loader gets installed
        try:
            pick = next((v for v in loader_versions(inst.loader, inst.mc) if ok(v)), None)
        except Exception:                                     # noqa: BLE001 - offline
            pick = None
        if not pick or pick == current:
            ready[stamp] = time.time()                        # do not ask the network again at every launch
            READY_FILE.write_text(json.dumps(ready), "utf-8")
            return None
        self.invalidate(inst)
        inst.loader_version = pick
        return pick

    def _installer_java(self, mc, cb=None):
        """Java for the loader installers (Fabric/Quilt/Forge run `java -jar installer.jar`).
        Linux/macOS usually have no `java` on PATH -> '[Errno 2] No such file or directory: java'.
        Uses the Mojang runtime the launcher already downloads; None = library default (Windows keeps working as before)."""
        if platform.system() == "Windows":
            return None

        def find():
            cands = []
            try:
                comp = json.loads((MC_ROOT / "versions" / mc / f"{mc}.json").read_text("utf-8")).get("javaVersion", {}).get("component")
                if comp:
                    cands += sorted((MC_ROOT / "runtime" / comp).glob("*/*/bin/java"))
            except Exception:                                  # noqa: BLE001
                pass
            cands += sorted((MC_ROOT / "runtime").glob("*/*/*/bin/java"))
            for c in cands:
                if c.is_file():
                    try:
                        if not os.access(c, os.X_OK):
                            os.chmod(c, c.stat().st_mode | 0o111)
                    except OSError:
                        pass
                    return str(c)
            return shutil.which("java")

        java = find()
        if not java:                                           # runtime not on disk yet: let the library fetch it first
            try:
                mll.install.install_minecraft_version(mc, str(MC_ROOT), callback=cb)
            except Exception:                                  # noqa: BLE001
                pass
            java = find()
        if not java:
            raise RuntimeError("Java was not found. Install it, then press PLAY again. "
                               "Arch/CachyOS: sudo pacman -S jre21-openjdk jre17-openjdk jre8-openjdk")
        return java

    def install_loader(self, inst, cb):
        root, mc, loader = str(MC_ROOT), inst.mc, inst.loader
        # always an EXACT version: the chosen one, otherwise the newest stable (the library's own default can be old)
        lver = inst.loader_version or (latest_loader_version(loader, mc) if loader in ("fabric", "quilt", "neoforge") else "") or None
        if loader == "vanilla":
            return mc
        jv = self._installer_java(mc, cb)
        jkw = {"java": jv} if jv else {}                       # only pass it when we found one
        if loader == "fabric":
            mll.fabric.install_fabric(mc, root, loader_version=lver, callback=cb, **jkw)
            return self._pick("fabric-loader", mc, lver)
        if loader == "quilt":
            mll.quilt.install_quilt(mc, root, loader_version=lver, callback=cb, **jkw)
            return self._pick("quilt-loader", mc, lver)
        if loader == "forge":
            fv = f"{mc}-{lver}" if lver else mll.forge.find_forge_version(mc)
            if not fv:
                raise RuntimeError(f"No Forge build found for {mc}")
            mll.forge.install_forge_version(fv, root, callback=cb, **jkw)
            return mll.forge.forge_to_installed_version(fv)
        if loader == "neoforge":
            if not hasattr(mll, "mod_loader"):
                raise RuntimeError("NeoForge needs: pip install -U minecraft-launcher-lib")
            ml = mll.mod_loader.get_mod_loader("neoforge")
            ml.install(mc, root, loader_version=lver, callback=cb, **jkw)
            return ml.get_installed_version(mc, lver)
        raise RuntimeError(f"Unknown loader: {loader}")

    @staticmethod
    def _resolve_java(java):
        """Linux/macOS: make sure the java we are about to start exists and is executable.
        Fixes '[Errno 2] No such file or directory: java' (runtime missing / not on PATH / no +x)."""
        if platform.system() == "Windows":
            return java
        p = Path(str(java))
        found = str(p) if p.is_absolute() and p.is_file() else shutil.which(str(java))
        if not found:                                         # Mojang runtime the launcher downloaded itself
            runtimes = sorted((MC_ROOT / "runtime").glob("*/*/*/bin/java"))
            found = str(runtimes[-1]) if runtimes else None
        if not found:
            raise RuntimeError(
                "Java was not found. Install it, then press PLAY again. "
                "Arch/CachyOS: sudo pacman -S jre21-openjdk jre17-openjdk jre8-openjdk")
        try:                                                  # files written by plain downloads lose the +x bit
            home = Path(found).resolve().parent.parent
            for f in list((home / "bin").glob("*")) + [home / "lib" / "jspawnhelper", home / "lib" / "jexec"]:
                if f.is_file() and not os.access(f, os.X_OK):
                    os.chmod(f, f.stat().st_mode | 0o111)
        except OSError:
            pass
        return found

    @staticmethod
    def _child_env(env):
        """AppImage/PyInstaller point LD_LIBRARY_PATH at the bundle; Java must not inherit that."""
        env = dict(env if env is not None else os.environ)
        if platform.system() != "Windows" and getattr(sys, "frozen", False):
            orig = env.get("LD_LIBRARY_PATH_ORIG")
            if orig is not None:
                env["LD_LIBRARY_PATH"] = orig
            else:
                env.pop("LD_LIBRARY_PATH", None)
            for k in ("PYTHONHOME", "PYTHONPATH", "TCL_LIBRARY", "TK_LIBRARY"):
                env.pop(k, None)
        return env

    def launch(self, inst, status, progress, server=None):
        inst.dir.mkdir(parents=True, exist_ok=True)
        picked = self.align_loader(inst)                       # mods need a newer loader? switch BEFORE starting
        if picked:
            status(f"Switching Fabric Loader to {picked} (required by your mods)...")
            if self.on_instance_changed:
                self.on_instance_changed(inst)
        for old in inst.mods_dir.glob(D3D12_PREFIX + "*.jar"):   # the D3D12 mod is not used any more: remove it
            try:
                old.unlink()
            except OSError:
                pass
        version_id = self.prepare(inst, status, progress)      # instant when already installed
        vulkan = None
        try:                                                   # Renderer = Vulkan -> separate game folder (own mods/)
            vulkan = VulkanProfile(self.cfg).prepare(inst, status)
        except Exception as exc:                               # noqa: BLE001 - never block the game for this
            self.translation.tlog(f"vulkan profile: {exc}")
        options = {
            "username": self.cfg.get("username"), "uuid": self.cfg.offline_uuid(), "token": "",
            "jvmArguments": self.jvm_args(self.java_major(version_id)) + (vulkan[1] if vulkan else []) + self.hydrogen_args(status),
            "launcherName": "Supersonic Client", "launcherVersion": "2.7.0",
            "gameDirectory": str(vulkan[0] if vulkan else inst.dir),
        }
        if server:
            host, _, port = server.partition(":")
            options["server"] = host
            if port:
                options["port"] = port
        cmd = mll.command.get_minecraft_command(version_id, str(MC_ROOT), options)
        cmd[0] = self._resolve_java(cmd[0])
        plan = self.translation.plan(cmd[0], status)          # None = plain OpenGL
        env = None
        if plan:
            cmd[0] = plan["java"]
            env = dict(os.environ, **plan["env"])
        shader_session = None
        try:                                                   # compiled-shader profiles: restore before, store after
            sc = self.shader_cache(plan)
            shader_session = sc.begin(inst, plan["mode"] if plan else "OpenGL")
            env = dict(env or os.environ, **sc.env())
        except Exception as exc:                               # noqa: BLE001 - optional layer, never blocks the game
            self.translation.tlog(f"shader cache skipped: {exc}")
        try:                                                   # Renderer = Vulkan (Zink): Mesa translates OpenGL -> Vulkan
            zenv = ZinkProfile(self.cfg).env(status)
            if zenv:
                env = dict(env or os.environ, **zenv)
        except Exception as exc:                               # noqa: BLE001 - never block the game for this
            self.translation.tlog(f"zink: {exc}")
        status("Starting game...")
        log = open(inst.dir / "launcher_output.log", "wb")
        log.write(("[Supersonic] java: " + str(cmd[0]) + "\n").encode("utf-8", "replace"))
        log.flush()
        run_cmd, run_flags = priority_launch(cmd, NO_WINDOW, self.cfg.get("process_priority"))
        try:
            proc = subprocess.Popen(run_cmd, cwd=str(inst.dir), stdout=log, stderr=subprocess.STDOUT,
                                    creationflags=run_flags, env=self._child_env(env))
        except FileNotFoundError as exc:
            raise RuntimeError(f"Could not start the game: {exc} (java: {cmd[0]}, folder: {inst.dir})") from exc
        proc.shader_session = shader_session
        proc.translation = plan["mode"] if plan else None     # read by the UI (crash fallback, log line)
        proc.translation_note = self.translation.last_note
        if plan:
            self.watch_translated(proc, inst.dir / "launcher_output.log")
        return proc

    def shader_cache(self, plan=None):
        """Compiled-shader profile store. Pool = the folder the Mesa driver compiles into."""
        tr = self.translation
        sig = tr.engine_signature() if plan else "native"
        return SC.ShaderCache(tr.cache_dir, tr.root / "profiles", self.cfg.get("shader_cache_gb", 4), gpu=sig)

    def translate_instance_cached(self, inst, log=lambda s: None):
        """Mods + shader packs of an instance -> <instance>/d3d12/. Everything is stored in the shader cache, so a jar,
        a shader or a shader setting that was translated before is never translated again."""
        import d3d12_translate as T
        try:
            cache = self.shader_cache(True)
        except Exception:                                      # noqa: BLE001 - engine info not available (e.g. Linux)
            tr = self.translation
            cache = SC.ShaderCache(tr.cache_dir, tr.root / "profiles", self.cfg.get("shader_cache_gb", 4))
        report = T.translate_instance(inst.dir, log=log, cache=cache)
        try:                                                   # the store never grows without limit
            limit = int(float(self.cfg.get("shader_cache_gb", 4) or 4) * (1 << 30))
            prune_translated_cache(cache.root.parent / "objects", max_bytes=limit, max_age_days=90, pattern="*")
        except Exception:                                      # noqa: BLE001
            pass
        return report

    def finish_shaders(self, proc, inst):
        """After the game exited: keep what it compiled under the profile of the final shader settings."""
        sess = getattr(proc, "shader_session", None)
        if not sess:
            return 0
        try:
            return self.shader_cache(True if proc.translation else None).finish(sess, inst)
        except Exception as exc:                               # noqa: BLE001
            self.translation.tlog(f"shader cache store failed: {exc}")
            return 0

    def report_priority(self, proc, notify):
        """Say whether the High priority really applied (Linux only allows it with a permission)."""
        if str(self.cfg.get("process_priority") or "High").lower().startswith("normal"):
            return

        def job():
            time.sleep(2.0)
            if proc.poll() is not None:
                return
            if sys.platform.startswith("linux"):
                try:
                    if os.getpriority(os.PRIO_PROCESS, proc.pid) < 0:
                        notify("Game priority: High")
                    else:
                        notify("Game priority: High was requested but Linux kept normal. One-time fix: "
                               "echo \"$USER - nice -10\" | sudo tee /etc/security/limits.d/90-supersonic.conf, "
                               "then log out and in")
                except OSError:
                    pass
            else:
                notify("Game priority: High")
        threading.Thread(target=job, daemon=True).start()

    def finish_zink_capture(self, inst):
        """After a Zink game: move the SPIR-V Zink wrote into our cache (only when the capture setting is on)."""
        if not (self.cfg.get("zink_capture_spirv") and "zink" in str(self.cfg.get("renderer") or "").lower()):
            return 0
        root = VULKAN_CACHE / "zink-spirv"
        n = harvest_zink_spirv(inst.dir, root, shader_settings_fingerprint(inst.dir))
        prune_translated_cache(root, max_bytes=ZINK_SPIRV_MAX_BYTES, max_age_days=60)
        return n

    def watch_renderer(self, proc, log_path, expected, notify, timeout=240):
        """Tell the player which renderer the game really started with (Zink/Vulkan silently falls back to OpenGL
        when Mesa or the driver is missing). notify(message, ok) is called once."""
        def job():
            end = time.time() + timeout
            while proc.poll() is None and time.time() < end:
                time.sleep(3)
                try:
                    text = Path(log_path).read_text("utf-8", "replace")
                except OSError:
                    continue
                rep = renderer_report(expected, text)
                if rep:
                    try:
                        notify(rep[0], rep[1])
                    except Exception:                      # noqa: BLE001 - a message must never hurt the game
                        pass
                    return
        threading.Thread(target=job, daemon=True).start()

    def watch_translated(self, proc, log_path, quiet_seconds=180):
        """D3D12 can hang the GPU driver: the game then never shows a window and the PC may freeze.
        When a translated game writes nothing for `quiet_seconds`, it is killed and Auto switches to OpenGL."""
        def job():
            last_size, last_change = -1, time.time()
            while proc.poll() is None:
                time.sleep(5)
                try:
                    size = Path(log_path).stat().st_size
                except OSError:
                    size = last_size
                if size != last_size:
                    last_size, last_change = size, time.time()
                    continue
                if time.time() - last_change > quiet_seconds:
                    self.translation.tlog(f"game silent for {quiet_seconds}s with D3D12 - killed, Auto falls back to OpenGL")
                    try:
                        proc.kill()
                    except OSError:
                        pass
                    self.translation.record_launch(True, True)
                    with open(log_path, "ab") as f:
                        f.write(b"\n[Supersonic] Killed: no output for "
                                + str(quiet_seconds).encode() + b" s with D3D12 translation.\n")
                    return
        threading.Thread(target=job, daemon=True).start()


# ----------------------------------------------------------------------------
# Agent: rule-based diagnostics (real checks, no LLM)
# ----------------------------------------------------------------------------
CRASH_HINTS = [
    ("OutOfMemoryError", "Out of memory - raise the RAM allocation in Settings > Performance."),
    ("UnsupportedClassVersionError", "Wrong Java version for this Minecraft / mod version."),
    ("ModResolutionException", "A mod is missing a dependency or targets another Minecraft version."),
    ("Incompatible mod set", "Incompatible mods detected - check the mods listed in the log."),
    ("Mixin apply failed", "Two mods conflict (Mixin error) - remove the most recently added mod."),
]


class Agent:
    def __init__(self, cfg):
        self.cfg = cfg
        self.last_fixed = []

    def respond(self, message):
        m = message.lower()
        ram = total_ram_gb()
        if any(k in m for k in ("scan", "fix", "error", "crash", "problem", "bug")):
            return "Running a full scan on your current instance...", "scan"
        if any(k in m for k in ("fps", "lag", "optim", "slow", "perform", "boost")):
            return "I'll install the essential performance addons for your current instance.", "essentials"
        if "ram" in m or "memory" in m:
            rec = int(min(8192, (ram * 1024) // 2 // 1024 * 1024)) if ram else 4096
            return f"You have {ram:.1f} GB total. Recommended allocation: {rec} MB.", None
        if "modpack" in m:
            return "Open the Modpacks tab, pick one and press Install. I can recommend one if you tell me the style you like.", None
        return "I can scan for crashes, fix broken mods, optimize FPS and tune RAM. Try: 'scan', 'boost fps' or 'how much ram'.", None

    MIXIN_PATTERNS = (r"Mixin apply for mod ([\w.\-]+) failed", r"mixin config ([\w.\-]+?)\.mixins\.json",
                      r"([\w.\-]+?)\.mixins\.json:[\w.$]+ from mod ([\w.\-]+)", r"from mod ([\w.\-]+)")
    IGNORED_MODS = {"fabricloader", "minecraft", "java", "mixinextras", "fabric-api-base", "mixin"}

    def mixin_culprits(self, text):
        """Names (mod ids / mixin config prefixes) mentioned by Mixin failures in a log."""
        found = []
        for pattern in self.MIXIN_PATTERNS:
            for m in re.finditer(pattern, text, re.I):
                for name in m.groups():
                    if name and name.lower() not in self.IGNORED_MODS and name not in found:
                        found.append(name)
        return found

    def fix_mixin(self, inst, text):
        """Disables the installed mod(s) whose Mixins failed. Returns the moved jar names."""
        names = {n.lower() for n in self.mixin_culprits(text)}
        moved = []
        if not names or not inst.mods_dir.exists():
            return moved
        for jar in sorted(inst.mods_dir.glob("*.jar")):
            if is_d3d12_jar(jar.name):
                continue                                      # never switched off
            try:
                with zipfile.ZipFile(jar) as z:
                    members = {n.lower() for n in z.namelist()}
                    mod_id = ""
                    if "fabric.mod.json" in members:
                        mod_id = str(json.loads(z.read("fabric.mod.json").decode("utf-8-sig"), strict=False).get("id", ""))
            except Exception:
                continue
            if mod_id.lower() in names or any(f"{n}.mixins.json" in members for n in names):
                if mod_id == "fabric-api":                       # never rip out the core library
                    continue
                self._quarantine(jar, inst)
                moved.append(jar.name)
        return moved

    @staticmethod
    def read_logs(inst, limit=200_000):
        """Newest crash report + latest.log + launcher output, tail-limited, as one string."""
        parts = []
        reports = sorted((inst.dir / "crash-reports").glob("*.txt"), key=lambda p: p.stat().st_mtime) \
            if (inst.dir / "crash-reports").exists() else []
        for path in (reports[-1:] + [inst.dir / "logs" / "latest.log", inst.dir / "launcher_output.log"]):
            try:
                if path.exists():
                    parts.append(path.read_text("utf-8", "ignore")[-limit:])
            except OSError:
                continue
        return "\n".join(parts)

    def diagnose(self, text):
        culprits = self.mixin_culprits(text)
        if culprits:
            return (f"Mixin error caused by mod '{culprits[0]}' - it does not match this Minecraft version. "
                    "Scan & Fix disables it.")
        for needle, hint in CRASH_HINTS:
            if needle in text:
                return hint
        m = re.search(r"Caused by: (.+)", text)
        return f"Cause found in log: {m.group(1)[:140]}" if m else None

    def scan(self, inst):
        results = []
        if shutil.which("java") or (MC_ROOT / "runtime").exists():
            results.append(("ok", "Java runtime available"))
        else:
            results.append(("warn", "No Java yet - it will be downloaded on first launch"))

        seen = {}
        for jar in sorted(inst.mods_dir.glob("*.jar")):
            if is_d3d12_jar(jar.name):
                continue
            bad, mod_id = False, None
            try:
                with zipfile.ZipFile(jar) as z:
                    bad = z.testzip() is not None
                    if not bad and "fabric.mod.json" in z.namelist():
                        mod_id = json.loads(z.read("fabric.mod.json").decode("utf-8", "ignore"),
                                            strict=False).get("id")
            except Exception:
                bad = True
            if bad:
                self._quarantine(jar, inst)
                results.append(("fix", f"Quarantined corrupt mod: {jar.name}"))
            elif mod_id in seen:
                older = min(seen[mod_id], jar, key=lambda p: p.stat().st_mtime)
                self._quarantine(older, inst)
                results.append(("fix", f"Disabled duplicate mod '{mod_id}': {older.name}"))
                if older == seen[mod_id]:
                    seen[mod_id] = jar
            elif mod_id:
                seen[mod_id] = jar

        ram = total_ram_gb()
        alloc = int(self.cfg.get("ram_mb", 8192))
        if ram and alloc > ram * 1024 * 0.75:
            new = int(ram * 1024 * 0.5) // 1024 * 1024
            self.cfg.set("ram_mb", max(new, 2048))
            results.append(("fix", f"RAM allocation {alloc} MB was too high for {ram:.0f} GB - set to {max(new, 2048)} MB"))
        else:
            results.append(("ok", f"RAM allocation OK ({alloc} MB)"))

        text = self.read_logs(inst)
        moved = self.fix_mixin(inst, text)
        for name in moved:
            results.append(("fix", f"Disabled '{name}' - its Mixin failed on Minecraft {inst.mc}"))
        self.last_fixed = moved
        hint = None if moved else (self.diagnose(text) if text else None)
        results.append(("warn", hint) if hint else ("ok", "No crash signatures found in latest logs"))
        return results

    @staticmethod
    def _quarantine(jar, inst):
        dest = inst.dir / "mods_disabled"
        dest.mkdir(exist_ok=True)
        shutil.move(str(jar), str(dest / jar.name))
