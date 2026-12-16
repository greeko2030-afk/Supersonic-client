"""Content manager: mods, resource packs, shaders, data packs and worlds in one place.

Everything here is UI independent so it can be tested without a display:
  list / toggle / delete / import / health check / update check / one-click fixes.
"""
import gzip
import io
import json
import shutil
import struct
import threading
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import backend as be

KINDS = ("mod", "resourcepack", "shader", "datapack", "world")
KIND_LABELS = {"mod": "Mods", "resourcepack": "Resource Packs", "shader": "Shaders",
               "datapack": "Data Packs", "world": "Worlds"}
PACK_EXTS = (".zip",)
SKIP_DEP_IDS = {"minecraft", "java", "fabricloader", "fabric-loader", "quilt_loader", "quilt-loader", "forge", "neoforge"}


@dataclass
class ContentItem:
    kind: str
    name: str                      # file or folder name on disk
    path: str
    enabled: bool = True
    size: int = 0
    title: str = ""
    version: str = ""
    mod_id: str = ""
    note: str = ""                 # one line shown under the title (description, game version, ...)
    issues: list = field(default_factory=list)   # [{"level": "error"|"warn", "code": str, "text": str, "dep": str}]
    modified: float = 0.0

    @property
    def worst(self):
        levels = {i["level"] for i in self.issues}
        return "error" if "error" in levels else ("warn" if "warn" in levels else "ok")


# ----------------------------------------------------------------------------
# Tiny NBT reader (level.dat) - enough to show world name, version and last played
# ----------------------------------------------------------------------------
def read_nbt(data):
    pos = [0]

    def take(fmt):
        size = struct.calcsize(">" + fmt)
        value = struct.unpack_from(">" + fmt, data, pos[0])[0]
        pos[0] += size
        return value

    def text():
        n = take("H")
        s = data[pos[0]:pos[0] + n].decode("utf-8", "replace")
        pos[0] += n
        return s

    def payload(tag):
        if tag in (1, 2, 3, 4, 5, 6):
            return take({1: "b", 2: "h", 3: "i", 4: "q", 5: "f", 6: "d"}[tag])
        if tag == 7:
            n = take("i")
            pos[0] += n
            return None
        if tag == 8:
            return text()
        if tag == 9:
            inner, n = take("B"), take("i")
            return [payload(inner) for _ in range(max(n, 0))]
        if tag == 10:
            out = {}
            while True:
                t = take("B")
                if t == 0:
                    return out
                name = text()                      # NB: must be read BEFORE the payload
                out[name] = payload(t)
        if tag in (11, 12):
            n = take("i")
            pos[0] += n * (4 if tag == 11 else 8)
            return None
        raise ValueError(f"bad NBT tag {tag}")

    root = take("B")
    text()
    return payload(root)


def read_world_info(folder):
    """{title, version, last_played, mode} from saves/<world>/level.dat; empty values when unreadable."""
    info = {"title": Path(folder).name, "version": "", "last_played": 0.0, "mode": ""}
    try:
        raw = gzip.decompress((Path(folder) / "level.dat").read_bytes())
        data = (read_nbt(raw) or {}).get("Data", {})
        info["title"] = data.get("LevelName") or info["title"]
        info["version"] = (data.get("Version") or {}).get("Name", "")
        info["last_played"] = float(data.get("LastPlayed", 0)) / 1000.0
        info["mode"] = {0: "Survival", 1: "Creative", 2: "Adventure", 3: "Spectator"}.get(data.get("GameType"), "")
    except Exception:       # noqa: BLE001 - a broken level.dat must not break the list
        pass
    return info


# ----------------------------------------------------------------------------
# Classification of anything a user drops in
# ----------------------------------------------------------------------------
def classify_file(path):
    """What is this file / folder?  -> 'mod' | 'resourcepack' | 'shader' | 'datapack' | 'world' | 'modpack' | None"""
    path = Path(path)
    if path.is_dir():
        names = {p.name for p in path.iterdir()}
        if "level.dat" in names:
            return "world"
        if "shaders" in names and "pack.mcmeta" not in names:
            return "shader"
        if "pack.mcmeta" in names:
            return "datapack" if "data" in names and "assets" not in names else "resourcepack"
        return None
    suffix = path.suffix.lower()
    if suffix == ".mrpack":
        return "modpack"
    if suffix == ".jar":
        return "mod" if be.read_jar_meta(path) else None
    if suffix != ".zip":
        return None
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
    except zipfile.BadZipFile:
        return None
    tops = {n.split("/")[0] for n in names}
    deep = {"/".join(n.split("/")[:2]) for n in names}
    if "modrinth.index.json" in names or "manifest.json" in names:
        return "modpack"
    if "level.dat" in names or any(d.endswith("/level.dat") for d in deep):
        return "world"
    if "shaders" in tops or any(d.endswith("/shaders") for d in deep):
        return "shader"
    has_data = "data" in tops or any(d.endswith("/data") for d in deep)
    has_assets = "assets" in tops or any(d.endswith("/assets") for d in deep)
    if has_data and not has_assets:
        return "datapack"
    if has_assets or "pack.mcmeta" in names or any(d.endswith("/pack.mcmeta") for d in deep):
        return "resourcepack"
    return None


def pack_info(path):
    """(description, pack_format) of a resource pack / data pack zip or folder."""
    try:
        path = Path(path)
        raw = (path / "pack.mcmeta").read_bytes() if path.is_dir() else zipfile.ZipFile(path).read("pack.mcmeta")
        pack = json.loads(raw.decode("utf-8-sig"), strict=False).get("pack", {})
        desc = pack.get("description", "")
        if isinstance(desc, list):
            desc = "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in desc)
        elif isinstance(desc, dict):
            desc = desc.get("text", "")
        return str(desc).replace("\n", " ").strip()[:90], pack.get("pack_format")
    except Exception:       # noqa: BLE001
        return "", None


def _nested_ids(path):
    """Fabric API and many mods bundle jars inside themselves (jar-in-jar): their ids count as installed."""
    found = {}
    try:
        with zipfile.ZipFile(path) as z:
            data = json.loads(z.read("fabric.mod.json").decode("utf-8-sig"), strict=False)
            for entry in data.get("jars", []) or []:
                try:
                    inner = zipfile.ZipFile(io.BytesIO(z.read(entry["file"])))
                    meta = json.loads(inner.read("fabric.mod.json").decode("utf-8-sig"), strict=False)
                    found[str(meta.get("id"))] = str(meta.get("version", ""))
                    for alias in meta.get("provides", []) or []:
                        found[str(alias)] = str(meta.get("version", ""))
                except Exception:       # noqa: BLE001
                    continue
    except Exception:                   # noqa: BLE001
        pass
    return found


class ContentManager:
    def __init__(self, cfg, store, custom=None, launcher=None):
        self.cfg, self.store, self.custom, self.launcher = cfg, store, custom, launcher
        self._meta = {}
        self._nested = {}
        self._lock = threading.Lock()

    # -- locations ---------------------------------------------------------------
    @staticmethod
    def folder(inst, kind, world=None, disabled=False):
        if kind == "world":
            base = inst.dir / "saves"
        elif kind == "datapack":
            base = be.Modrinth.dest_for(inst, "datapack", world)
        else:
            base = inst.dir / be.CONTENT_DIRS[kind]
        if disabled:
            return base.parent / (base.name + "_disabled")
        return base

    def worlds(self, inst):
        return [i for i in self.list(inst, "world") if i.enabled]

    # -- listing -----------------------------------------------------------------
    def _jar_meta(self, path):
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
        with self._lock:
            if key not in self._meta:
                self._meta[key] = be.read_jar_meta(path)
            return self._meta[key]

    def _nested_for(self, path):
        st = path.stat()
        key = (str(path), st.st_mtime_ns, st.st_size)
        with self._lock:
            if key not in self._nested:
                self._nested[key] = _nested_ids(path)
            return self._nested[key]

    def list(self, inst, kind, world=None):
        items = []
        for disabled in (False, True):
            base = self.folder(inst, kind, world, disabled)
            if not base.is_dir():
                continue
            for p in sorted(base.iterdir(), key=lambda x: x.name.lower()):
                if p.name.startswith(".") or (kind == "world" and not (p / "level.dat").exists()):
                    continue
                if kind == "mod" and be.is_d3d12_jar(p.name):
                    continue                                  # the Supersonic D3D12 mod is not shown or switchable
                item = self._make_item(kind, p, not disabled)
                if item:
                    items.append(item)
        if kind == "mod":
            self.check_mods(inst, items)
        items.sort(key=lambda i: (not i.enabled, (i.title or i.name).lower()) if kind != "world" else -i.modified)
        return items

    def scan(self, inst, kind, world=None):
        """What is really in the folders (enabled + disabled), without the slow health check. Used to tell whether
        an online result is already installed, whoever put it there."""
        items = []
        for disabled in (False, True):
            base = self.folder(inst, kind, world, disabled)
            if not base.is_dir():
                continue
            for p in base.iterdir():
                if p.name.startswith(".") or (kind == "world" and not (p / "level.dat").exists()):
                    continue
                if kind == "mod" and be.is_d3d12_jar(p.name):
                    continue
                item = self._make_item(kind, p, not disabled)
                if item:
                    items.append(item)
        return items

    def _make_item(self, kind, p, enabled):
        try:
            st = p.stat()
        except OSError:
            return None
        size = be.dir_size(p) if p.is_dir() else st.st_size
        item = ContentItem(kind, p.name, str(p), enabled, size, modified=st.st_mtime)
        item.title = p.stem if p.is_file() else p.name
        if kind == "mod":
            if p.suffix.lower() != ".jar":
                return None
            meta = self._jar_meta(p)
            if meta:
                item.title, item.version, item.mod_id = meta["name"] or meta["id"] or item.title, meta["version"], meta["id"]
                item.note = f"{meta['id']} - {', '.join(meta['loaders'])}"
            else:
                item.issues.append({"level": "error", "code": "unreadable", "dep": "",
                                    "text": "Not a valid mod (no fabric/quilt/forge metadata)"})
        elif kind in ("resourcepack", "datapack"):
            if p.is_file() and p.suffix.lower() not in PACK_EXTS:
                return None
            item.note, fmt = pack_info(p)
            item.version = f"format {fmt}" if fmt is not None else ""
        elif kind == "shader":
            if p.is_file() and p.suffix.lower() not in PACK_EXTS:
                return None
            item.note = "folder" if p.is_dir() else "zip"
        elif kind == "world":
            info = read_world_info(p)
            item.title, item.version = info["title"], info["version"]
            item.modified = info["last_played"] or st.st_mtime
            item.note = " - ".join(x for x in (info["mode"], time.strftime("%Y-%m-%d %H:%M", time.localtime(item.modified))) if x)
        return item

    # -- mod health --------------------------------------------------------------
    def check_mods(self, inst, items):
        """Fill item.issues for enabled mods: wrong loader / Minecraft version / Mixin target / missing or old deps."""
        enabled = [i for i in items if i.enabled and i.kind == "mod"]
        metas = {i.name: self._jar_meta(Path(i.path)) for i in enabled}
        provided, owners = {}, {}
        for item in enabled:
            meta = metas[item.name]
            if not meta:
                continue
            provided[meta["id"]] = meta["version"]
            owners.setdefault(meta["id"], []).append(item)
            for alias in meta["provides"]:
                provided[alias] = meta["version"]
            for alias, ver in self._nested_for(Path(item.path)).items():
                provided.setdefault(alias, ver)
        loader_now = self.launcher.loader_in_use(inst) if self.launcher else inst.loader_version
        for item in enabled:
            meta = metas[item.name]
            if not meta:
                continue
            issue = lambda level, code, text, dep="": item.issues.append(   # noqa: E731
                {"level": level, "code": code, "text": text, "dep": dep})
            if inst.loader != "vanilla" and inst.loader not in meta["loaders"] and not (
                    inst.loader == "quilt" and "fabric" in meta["loaders"]):
                issue("error", "loader", f"Built for {', '.join(meta['loaders'])}, this instance uses {inst.loader}")
                continue
            style_loader = inst.loader if inst.loader in meta["mc"] else ("fabric" if "fabric" in meta["mc"] else None)
            pred = meta["mc"].get(style_loader) if style_loader else None
            if pred and not be.mc_matches(pred, inst.mc, "fabric" if style_loader in ("fabric", "quilt") else "forge"):
                issue("error", "minecraft", f"Needs Minecraft {pred if isinstance(pred, str) else ' or '.join(pred)}, "
                                            f"you run {inst.mc}")
            elif be.mixin_mismatch(meta, inst.loader, inst.mc):
                issue("error", "mixin", f"Built for Minecraft {meta['built']}: its Mixins would crash {inst.mc}")
            for dep, req in meta["deps"].items():
                if dep in SKIP_DEP_IDS:
                    if dep in ("fabricloader", "fabric-loader") and loader_now and req and \
                            not be.mc_matches(req, loader_now):
                        issue("error", "loader_version", f"Needs Fabric Loader {req}, installed {loader_now}")
                    continue
                if dep not in provided:
                    if dep.startswith("fabric-") and "fabric-api" in provided:
                        continue                                    # fabric-api bundles its modules
                    issue("error", "missing", f"Missing required mod: {dep}", dep)
                    item.issues[-1]["req"] = req
                elif req not in (None, "*", "") and provided[dep] and not be.mc_matches(req, provided[dep]):
                    issue("warn", "dep_version", f"Needs {dep} {req}, installed {provided[dep]}", dep)
                    item.issues[-1]["req"] = req
        for mid, owned in owners.items():
            if len(owned) > 1:
                for item in owned:
                    item.issues.append({"level": "error", "code": "duplicate", "dep": mid,
                                        "text": f"Duplicate mod id '{mid}' - keep only one copy"})
        return items

    def health(self, inst, items=None):
        items = items if items is not None else self.list(inst, "mod")
        return [(i, issue) for i in items for issue in i.issues]

    # -- actions -----------------------------------------------------------------
    def toggle(self, inst, item, world=None):
        """Enable / disable by moving between <folder> and <folder>_disabled. Returns the new path."""
        src = Path(item.path)
        want_enabled = not item.enabled
        dest_dir = self.folder(inst, item.kind, world, disabled=not want_enabled)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / src.name
        if dest.exists():
            be.rmtree_safe(dest)
        shutil.move(str(src), str(dest))
        if item.kind == "mod" and not want_enabled and self.custom:
            self.custom.block(inst, item.name)               # Supersonic Mods must not put it back
        return dest

    def delete(self, inst, item):
        be.rmtree_safe(Path(item.path))

    def backup_world(self, inst, item):
        be.BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        out = be.BACKUP_DIR / f"world-{item.name}-{time.strftime('%Y%m%d-%H%M%S')}.zip"
        base = Path(item.path)
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, strict_timestamps=False) as z:
            for p in base.rglob("*"):
                if p.is_file() and p.name != "session.lock":
                    z.write(p, (Path(item.name) / p.relative_to(base)).as_posix())
        return out

    def open_folder(self, inst, kind, world=None):
        base = self.folder(inst, kind, world)
        base.mkdir(parents=True, exist_ok=True)
        be.open_path(base)

    # -- import ------------------------------------------------------------------
    def import_files(self, inst, paths, world=None, status=lambda s: None):
        """Import any mix of mods / packs / shaders / worlds. Returns [(path, kind|None, message, ok)]. Modpacks are
        reported as kind 'modpack' (ok=True, not installed) so the UI can hand them to the pack installer."""
        results = []
        order = {"world": 0, "datapack": 2}                      # worlds first: data packs need one to live in
        paths = sorted((Path(p) for p in paths), key=lambda p: order.get(classify_file(p) if p.exists() else None, 1))
        for path in paths:
            kind = None
            try:
                kind = classify_file(path)
                if kind is None:
                    results.append((str(path), None, "Not recognised as a mod, pack, shader or world", False))
                elif kind == "modpack":
                    results.append((str(path), kind, "Modpack - creating a new instance", True))
                else:
                    status(f"Importing {path.name}...")
                    results.append((str(path), kind, self._import_one(inst, path, kind, world), True))
            except Exception as exc:        # noqa: BLE001
                results.append((str(path), kind, f"{type(exc).__name__}: {exc}", False))
        return results

    def _import_one(self, inst, path, kind, world):
        if kind == "mod":
            dest_dir = self.folder(inst, "mod")
            dest_dir.mkdir(parents=True, exist_ok=True)
            dest = dest_dir / path.name
            shutil.copy2(path, dest)
            moved = be.drop_older_copies(inst, dest)
            meta = be.read_jar_meta(dest)
            warn = []
            if meta and inst.loader not in meta["loaders"] and not (inst.loader == "quilt" and "fabric" in meta["loaders"]):
                warn.append(f"made for {', '.join(meta['loaders'])}, instance is {inst.loader}")
            if meta and be.mixin_mismatch(meta, inst.loader, inst.mc):
                warn.append(f"built for Minecraft {meta['built']}, may crash {inst.mc}")
            text = f"Mod added to {inst.name}" + (f" (replaced {', '.join(moved)})" if moved else "")
            return text + (" - WARNING: " + "; ".join(warn) if warn else "")
        if kind == "world":
            return self._import_world(inst, path)
        if kind == "datapack":
            target_world = world or self._default_world(inst)
            if not target_world:
                raise ValueError("Create / import a world first: data packs live inside a world")
            dest_dir = self.folder(inst, "datapack", target_world)
        else:
            dest_dir = self.folder(inst, kind)
        dest_dir.mkdir(parents=True, exist_ok=True)
        dest = dest_dir / path.name
        if dest.exists():
            be.rmtree_safe(dest)
        if path.is_dir():
            shutil.copytree(path, dest)
        else:
            shutil.copy2(path, dest)
        return f"{be.CONTENT_DIRS[kind]} <- {path.name}" + (f" (world {target_world})" if kind == "datapack" else "")

    def _default_world(self, inst):
        worlds = self.worlds(inst)
        return worlds[0].name if worlds else None

    def _import_world(self, inst, path):
        saves = self.folder(inst, "world")
        saves.mkdir(parents=True, exist_ok=True)
        if path.is_dir():
            name = path.name
            dest = saves / name
            n = 2
            while dest.exists():
                dest, n = saves / f"{name} ({n})", n + 1
            shutil.copytree(path, dest)
            return f"World imported as '{dest.name}'"
        with zipfile.ZipFile(path) as z:
            names = [n for n in z.namelist() if not n.endswith("/")]
            level = next(n for n in names if n.endswith("level.dat"))
            root = level[:-len("level.dat")]                      # '' or 'My World/'
            name = root.strip("/").split("/")[-1] or path.stem
            dest = saves / name
            n = 2
            while dest.exists():
                dest, n = saves / f"{name} ({n})", n + 1
            for member in names:
                if member.startswith(root):
                    target = be.safe_join(dest, member[len(root):])
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(z.read(member))
        return f"World imported as '{dest.name}'"

    # -- repair ------------------------------------------------------------------
    def fix(self, inst, items=None, status=lambda s: None):
        """One click repair: align the loader to the mods, install missing dependencies, drop duplicates / mods that
        can never load. Returns a list of human readable lines."""
        log = []
        items = items if items is not None else self.list(inst, "mod")
        if self.launcher:
            pick = self.launcher.align_loader(inst)
            if pick:
                log.append(f"Fabric Loader switched to {pick} (required by your mods)")
        seen = be.Seen()
        wanted = {}
        for item in items:
            for i in item.issues:
                if i["code"] in ("missing", "dep_version") and i["dep"] and i["dep"] not in SKIP_DEP_IDS:
                    wanted.setdefault(i["dep"], []).append(i.get("req"))
        for dep, reqs in sorted(wanted.items()):
            try:
                status(f"Installing {dep}...")
                version = self._satisfying_version(inst, dep, reqs)
                info = self.store.mr.install_mod(dep, inst, status, seen, version=version)
                log.append(f"Installed {info['filename']}" if info else f"Could not find '{dep}' for {inst.mc}")
            except Exception as exc:    # noqa: BLE001
                log.append(f"Could not install {dep}: {exc}")
        for item in items:
            if any(i["code"] in ("minecraft", "mixin", "loader") for i in item.issues):
                try:
                    self.toggle(inst, item)
                    log.append(f"Disabled {item.name} (incompatible with {inst.mc} / {inst.loader})")
                except OSError as exc:
                    log.append(f"Could not disable {item.name}: {exc}")
        seen_ids = set()
        for item in self.list(inst, "mod"):
            if item.enabled and item.mod_id:
                if item.mod_id in seen_ids and any(i["code"] == "duplicate" for i in item.issues):
                    self.toggle(inst, item)
                    log.append(f"Disabled duplicate {item.name}")
                seen_ids.add(item.mod_id)
        return log or ["Nothing to fix"]

    def _satisfying_version(self, inst, dep, reqs):
        """Newest Modrinth build of `dep` that satisfies every requirement mods have on it (None = let the store pick)."""
        reqs = [r for r in reqs if r not in (None, "", "*")]
        if not reqs:
            return None
        try:
            for v in self.store.mr.versions(dep, inst.mc, inst.loader):
                number = str(v["number"])
                options = {number, number.split("+")[0]}
                if any(all(be.mc_matches(r, o) for r in reqs) for o in options):
                    return v["raw"]
        except Exception:                    # noqa: BLE001 - offline / unknown slug: fall back to the default pick
            pass
        return None

    # -- updates -----------------------------------------------------------------
    def check_updates(self, inst, kind, world=None):
        """{path: modrinth_version} for installed files that have a newer build. Needs the network."""
        base = self.folder(inst, kind, world)
        if not base.is_dir():
            return {}
        files = [p for p in base.iterdir() if p.is_file() and p.suffix.lower() in (".jar", ".zip")]
        return self.store.mr.check_updates(inst, files, ptype=kind)

    def apply_update(self, inst, path, version, kind, world=None, status=lambda s: None):
        """Download the newer build next to the old one, then remove the old file. Returns the new file name."""
        path = Path(path)
        f = next((x for x in version["files"] if x.get("primary")), version["files"][0])
        status(f"Updating {path.name} -> {f['filename']}")
        dest = path.parent / f["filename"]
        be.download(f["url"], dest, f["hashes"].get("sha1"))
        if dest != path:
            if kind == "mod":
                be.drop_older_copies(inst, dest)             # same mod id -> old jar goes to mods_disabled
            path.unlink(missing_ok=True)
        return f["filename"]

    def update_all(self, inst, kind, updates, world=None, status=lambda s: None):
        names = []
        for path, version in updates.items():
            try:
                names.append(self.apply_update(inst, path, version, kind, world, status))
            except Exception as exc:        # noqa: BLE001
                status(f"Update failed for {Path(path).name}: {exc}")
        return names

    # -- online install with a version choice -----------------------------------
    def search(self, inst, kind, query, any_minecraft=False):
        mc = None if any_minecraft else inst.mc
        return self.store.search_all(query, kind, mc, inst.loader, 20)

    def install(self, inst, item, version=None, world=None, status=lambda s: None):
        if item["ptype"] == "datapack" and not world:
            world = self._default_world(inst)
            if not world:
                raise ValueError("Create / import a world first: data packs live inside a world")
        return self.store.install(item, inst, status, None, version=version, world=world)
