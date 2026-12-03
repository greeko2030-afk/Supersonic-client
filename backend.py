"""Supersonic Client - backend: config, Modrinth / CurseForge APIs, instances, launching, agent."""
import hashlib
import json
import os
import platform
import re
import shutil
import stat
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
CF_LOADER_ID = {"forge": 1, "fabric": 4, "quilt": 5, "neoforge": 6}
CF_CLASS = {"modpack": 4471, "mod": 6, "resourcepack": 12, "shader": 6552, "datapack": 6945}
CONTENT_DIRS = {"mod": "mods", "resourcepack": "resourcepacks", "shader": "shaderpacks", "datapack": "datapacks"}
NO_WINDOW = 0x08000000 if platform.system() == "Windows" else 0

DEFAULTS = {
    "username": "Raffiee_playssMC", "ram_mb": 8192, "perf_mode": "Ultra (Recommended)",
    "language": "English", "theme": "Dark (Default)", "start_with_windows": False,
    "minimize_to_tray": True, "confirm_exit": True, "preload_assets": True, "smart_memory": True,
    "optimize_launcher": True, "java_version": "Auto (Recommended)", "auto_java": True, "native_libs": True,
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
        keep = {k: self.data.get(k) for k in ("username", "curseforge_key", "selected_instance", "servers")}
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

    def has_addon(self, name):
        info = self.addons.get(name)
        return bool(info) and (self.dir / info.get("dir", "mods") / info["filename"]).exists()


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
        if other == keep or other.name == keep.name:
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

    def install(self, pack, status, progress):
        """Returns (instance, skipped_files)."""
        status(f"Resolving {pack['title']}...")
        if pack["source"] == "modrinth":
            r = http_get(f"{MR_API}/project/{pack['id']}/version")
            r.raise_for_status()
            versions = r.json()
            if not versions:
                raise RuntimeError("No downloadable version found")
            v = next((x for x in versions if x["version_type"] == "release"), versions[0])
            f = next((x for x in v["files"] if x.get("primary")), v["files"][0])
            tmp = CACHE_DIR / "packs" / f["filename"]
            status(f"Downloading {f['filename']}...")
            download(f["url"], tmp, f["hashes"].get("sha1"))
            return self.install_mrpack(tmp, pack["title"], status, progress)
        info = self.cf.get(f"/mods/{pack['id']}/files/{pack['file_id']}")["data"]
        url = info.get("downloadUrl") or self.cf.get(
            f"/mods/{pack['id']}/files/{pack['file_id']}/download-url")["data"]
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
ENGINE_SOURCE_FILE = "engine-source.json"     # which single source (bundled / repo / Mesa release) the engine files came from
TRANSLATION_MODES = ("Auto", "OpenGL", "D3D12")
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
    shutil.copytree(target, link, symlinks=False, ignore_dangling_symlinks=True)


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


_PE_CACHE = {}


def _pe_tables(path):
    """(exports, imports) of a PE file: exports = set of names, imports = {dll_lower: set of names}. Reads only the
    small header tables (not the whole 60 MB DLL). Returns None when the file is not a valid PE (for example a Git LFS
    pointer or an HTML error page that was saved with a .dll name)."""
    import struct
    path = str(path)
    try:
        st = os.stat(path)
    except OSError:
        return None
    key = (path, st.st_size, st.st_mtime_ns)
    if key in _PE_CACHE:
        return _PE_CACHE[key]
    result = None
    try:
        with open(path, "rb") as f:
            head = f.read(4096)
            if head[:2] != b"MZ":
                raise ValueError("not MZ")
            pe = struct.unpack_from("<I", head, 0x3C)[0]
            f.seek(pe)
            hdr = f.read(24 + 240)
            if hdr[:4] != b"PE\0\0":
                raise ValueError("not PE")
            nsec, = struct.unpack_from("<H", hdr, 6)
            opt_size, = struct.unpack_from("<H", hdr, 20)
            magic, = struct.unpack_from("<H", hdr, 24)
            plus = magic == 0x20B
            dd_off = 24 + (112 if plus else 96)
            exp_rva, exp_size = struct.unpack_from("<II", hdr, dd_off)
            imp_rva, imp_size = struct.unpack_from("<II", hdr, dd_off + 8)
            f.seek(pe + 24 + opt_size)
            sections = []
            for _ in range(nsec):
                s = f.read(40)
                vsize, vaddr, rsize, raw = struct.unpack_from("<IIII", s, 8)
                sections.append((vaddr, max(vsize, rsize), raw))

            def off(rva):
                for vaddr, size, raw in sections:
                    if vaddr <= rva < vaddr + size:
                        return raw + rva - vaddr
                raise ValueError("bad rva")

            def cstr(rva):
                f.seek(off(rva))
                buf = b""
                while True:
                    chunk = f.read(64)
                    if not chunk:
                        break
                    i = chunk.find(b"\0")
                    if i >= 0:
                        return (buf + chunk[:i]).decode("latin-1")
                    buf += chunk
                return buf.decode("latin-1")

            exports = set()
            if exp_rva:
                f.seek(off(exp_rva))
                ed = f.read(40)
                n_names, = struct.unpack_from("<I", ed, 24)
                names_rva, = struct.unpack_from("<I", ed, 32)
                f.seek(off(names_rva))
                rvas = struct.unpack(f"<{n_names}I", f.read(4 * n_names)) if n_names else ()
                exports = {cstr(r) for r in rvas}
            imports = {}
            if imp_rva:
                pos = off(imp_rva)
                step = 8 if plus else 4
                while True:
                    f.seek(pos)
                    d = f.read(20)
                    if len(d) < 20 or d == b"\0" * 20:
                        break
                    oft, _, _, name_rva, ft = struct.unpack("<IIIII", d)
                    pos += 20
                    names = set()
                    thunk = oft or ft
                    t = off(thunk)
                    while True:
                        f.seek(t)
                        raw = f.read(step)
                        val = int.from_bytes(raw, "little")
                        if not val:
                            break
                        t += step
                        if val >> (63 if plus else 31):
                            names.add(f"#{val & 0xFFFF}")
                        else:
                            names.add(cstr((val & 0x7FFFFFFF) + 2))
                            # cstr moved the file pointer: it is re-seeked at the top of the loop
                    imports[cstr(name_rva).lower()] = names
            result = (exports, imports)
    except Exception:                                  # noqa: BLE001 - any parse problem = "not a usable DLL"
        result = None
    _PE_CACHE[key] = result
    return result


def _pe_version(path):
    """'26.3.1' from the 'Mesa 26.3.1 (git-...)' string inside a Mesa DLL, or ''. Used only for log lines."""
    try:
        tail = b""
        with open(path, "rb") as f:
            while True:
                chunk = f.read(1 << 22)
                if not chunk:
                    return ""
                m = re.search(rb"Mesa (\d+\.\d+\.\d+) \(git-", tail + chunk)
                if m:
                    return m.group(1).decode()
                tail = chunk[-64:]
    except OSError:
        return ""


def _file_digest(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


ENGINE_LOCK = threading.RLock()      # ONE engine download / repair at a time (start-up job, Retry button, game start)
TRANSLATION_FIX = 3                  # bump = forget an "Auto switched to OpenGL" result that an older, buggy version saved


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

    @staticmethod
    def engine_issue(directory):
        """'' when `directory` holds a COMPLETE, matching Mesa set (opengl32.dll + libgallium_wgl.dll + ...), otherwise
        the reason. A set from two different sources / Mesa builds (old stub + new library) crashes Java at start."""
        directory = Path(directory)
        for name in ENGINE_REQUIRED:
            p = directory / name
            if not p.is_file() or p.stat().st_size < 1024:
                return f"{name} missing"
        stub, lib = _pe_tables(directory / "opengl32.dll"), _pe_tables(directory / "libgallium_wgl.dll")
        if stub is None or lib is None:
            return "opengl32.dll / libgallium_wgl.dll is not a valid DLL"
        wanted = stub[1].get("libgallium_wgl.dll", set())
        absent = sorted(n for n in wanted if not n.startswith("#") and n not in lib[0])
        if absent:
            return f"opengl32.dll does not match libgallium_wgl.dll (needs {', '.join(absent[:3])})"
        a, b = _pe_machine(directory / "opengl32.dll"), _pe_machine(directory / "libgallium_wgl.dll")
        if a != b:
            return f"opengl32.dll is {a} but libgallium_wgl.dll is {b}"
        return ""

    def _legacy_mixed(self):
        """Engine folders made by the OLD code: the app's own (older, partial) engine/ copy was laid over the downloaded
        Mesa files at every start, giving old opengl32.dll + new libgallium_wgl.dll. Recognised by identical file sizes."""
        eng = self.engine_dir()
        if (eng / ENGINE_SOURCE_FILE).is_file():                       # written by the fixed code: trusted
            return False
        for src_dir in self._engine_sources():
            if (src_dir / "libgallium_wgl.dll").is_file():             # a complete bundled set is not "partial"
                continue
            for name in ("opengl32.dll", "dxil.dll", "libEGL.dll", "libGLESv1_CM.dll"):
                a, b = src_dir / name, eng / name
                if a.is_file() and b.is_file() and a.stat().st_size == b.stat().st_size:
                    return True
        return False

    def engine_missing(self):
        eng = self.engine_dir()
        absent = [n for n in ENGINE_REQUIRED if not (eng / n).is_file()]
        if absent:
            return absent
        issue = self.engine_issue(eng)
        if not issue and self._legacy_mixed():
            issue = "files come from two different Mesa builds"
        return [issue] if issue else []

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
        # a PRIVATE work folder per call: two overlapping downloads used to delete / lock each other's archive (WinError 32)
        work = self.root / "download" / uuid.uuid4().hex[:8]
        work.mkdir(parents=True)
        try:
            if status:
                status("Downloading Mesa D3D12 engine (about 60 MB)...")
            self.tlog(f"downloading {asset['name']}" + (f" ({asset['size']} bytes)" if asset.get("size") else ""))
            arc = work / asset["name"]
            for attempt in (1, 2):
                try:
                    with http_get(asset["browser_download_url"], stream=True, timeout=60) as resp:
                        resp.raise_for_status()
                        expected = int(resp.headers.get("Content-Length") or 0)
                        with open(arc, "wb") as f:
                            for chunk in resp.iter_content(1 << 20):
                                f.write(chunk)
                    if expected and arc.stat().st_size != expected:
                        raise IOError(f"download cut off ({arc.stat().st_size} of {expected} bytes)")
                    break
                except (requests.RequestException, IOError) as exc:
                    if attempt == 2:
                        raise
                    self.tlog(f"mesa download attempt 1 failed ({exc}); trying again")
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
            self.tlog(f"unpacked {', '.join(sorted(found))}; not in archive: "
                      f"{', '.join(n for n in ENGINE_FILES if n not in found) or 'none'}")
            return tag
        finally:
            rmtree_safe(work)
            try:
                (self.root / "download").rmdir()               # only succeeds when no other download is running
            except OSError:
                pass

    def _install_set(self, src_dir, label):
        """Puts ONE complete engine set (a folder that passed engine_issue) into the engine folder. All files of the set
        are replaced together and engine files of any other set are removed, so the folder never mixes two builds."""
        eng = self.engine_dir()
        eng.mkdir(parents=True, exist_ok=True)
        src_dir = Path(src_dir)
        names = [n for n in ENGINE_FILES if (src_dir / n).is_file() and (src_dir / n).stat().st_size > 0]
        for name in names:
            dst = eng / name
            if dst.is_file() and dst.stat().st_size == (src_dir / name).stat().st_size and \
                    _file_digest(dst) == _file_digest(src_dir / name):
                continue                                       # identical already (also avoids touching a loaded DLL)
            tmp = eng / f"{name}.{uuid.uuid4().hex[:8]}.part"
            try:
                shutil.copyfile(src_dir / name, tmp)
                os.replace(tmp, dst)
            finally:
                tmp.unlink(missing_ok=True)
        for name in ENGINE_FILES:                              # leftovers of another set (e.g. an old libglapi.dll)
            if name not in names and (eng / name).is_file():
                try:
                    (eng / name).unlink()
                except OSError:
                    pass
        version = _pe_version(eng / "libgallium_wgl.dll")
        try:
            (eng / ENGINE_SOURCE_FILE).write_text(json.dumps({"source": label, "mesa": version, "files": names,
                                                              "time": time.time()}), "utf-8")
        except OSError:
            pass
        self.tlog(f"engine installed from {label} (Mesa {version or '?'}): {', '.join(names)}")

    def _engine_from_repo(self, repo, stage):
        """Fetch the engine/ folder of the GitHub repo into `stage` - used only when the repo holds a COMPLETE set."""
        for name in ENGINE_REQUIRED:                           # the two files that decide it: ask for them first
            state, _ = gh_fetch_direct(repo, f"engine/{name}", stage / name)
            self.tlog(f"repo engine/{name}: {state}")
            if state == "missing":
                self.tlog("repo engine/ has no complete Mesa set - not used (this prevents old + new Mesa files mixing)")
                return False
        for name in (n for n in ENGINE_FILES if n not in ENGINE_REQUIRED):
            try:
                state, _ = gh_fetch_direct(repo, f"engine/{name}", stage / name)
                self.tlog(f"repo engine/{name}: {state}")
            except Exception as exc:                           # noqa: BLE001
                self.tlog(f"repo engine/{name} download failed: {exc}")
        issue = self.engine_issue(stage)
        if issue:
            self.tlog(f"repo engine/ rejected: {issue}")
        return not issue

    def ensure_engine(self, status=None, force=False):
        """Fills the translation folder with ONE complete Mesa set: a working folder is left alone -> a complete bundled
        set -> your GitHub repo (engine/, only when complete) -> public Mesa build. Never mixes files of two sources.
        A failure is remembered (no network retry for a few hours) so launching never stalls on it.
        Returns the list of still missing / unusable required files."""
        with ENGINE_LOCK:                                      # start-up job, Retry button and game start never overlap
            eng = self.engine_dir()
            eng.mkdir(parents=True, exist_ok=True)
            if not self.engine_missing():
                return []
            self.tlog(f"engine needs (re)building: {'; '.join(self.engine_missing())}")
            for src_dir in self._engine_sources():
                if not self.engine_issue(src_dir):
                    try:
                        self._install_set(src_dir, f"local:{src_dir}")
                    except OSError as exc:
                        self.tlog(f"could not copy local engine {src_dir}: {exc}")
                        continue
                    if not self.engine_missing():
                        self._update_state(engine_fail=None)
                        return []
            if not force and self.engine_failure():
                self.tlog("skipping download: it failed recently (Settings > Translation Engine > Download retries now)")
                return self.engine_missing()
            reasons = []
            repo = str(self.cfg.get("engine_repo") or "greeko2030-afk/Supersonic-Client")
            stage = self.root / "download" / f"stage-{uuid.uuid4().hex[:8]}"
            stage.mkdir(parents=True, exist_ok=True)
            try:
                if status:
                    status("Downloading D3D12 translation engine...")
                try:
                    if self._engine_from_repo(repo, stage):
                        self._install_set(stage, f"repo:{repo}")
                except Exception as exc:                       # noqa: BLE001
                    reasons.append(f"{repo}: {exc}")
                    self.tlog(f"repo engine download failed: {exc}")
                if self.engine_missing():
                    rmtree_safe(stage)
                    stage.mkdir(parents=True, exist_ok=True)
                    try:
                        tag = self._download_mesa(stage, status)
                        issue = self.engine_issue(stage)
                        if issue:
                            raise RuntimeError(f"downloaded Mesa set is unusable: {issue}")
                        self._install_set(stage, f"mesa-dist-win:{tag}")
                    except Exception as exc:                   # noqa: BLE001
                        reasons.append(f"Mesa: {exc}")
                        self.tlog(f"mesa download failed: {exc}")
            finally:
                rmtree_safe(stage)
                try:
                    (self.root / "download").rmdir()
                except OSError:
                    pass
            missing = self.engine_missing()
            if missing:
                self._update_state(engine_fail={"v": 2, "time": time.time(),
                                                "reason": " | ".join(reasons)[:300] or "; ".join(missing)[:300]})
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
  
