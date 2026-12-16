"""Shared file library. Every mod / resource pack / shader pack exists once on disk (cache/files/<sha1>);
instances only hold hard links to it, so ten instances with the same 200 MB shader pack cost 200 MB, not 2 GB.
Downloads already work this way (backend.download); this module brings every other file in too: imported
files, files that came with a modpack, and the instances that existed before. Nothing is ever deleted that is
not an exact duplicate, and an unlinkable file (other drive, no permission) is simply left as it is."""
import hashlib
import os
import stat
from pathlib import Path

import backend as be

FOLDERS = ("mods", "mods_disabled", "resourcepacks", "resourcepacks_disabled", "shaderpacks", "shaderpacks_disabled")
EXTS = (".jar", ".zip")
MIN_SIZE = 64 * 1024


def _sha1(path):
    h = hashlib.sha1()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def share_file(path, cache_dir=None):
    """Make `path` a hard link of the library copy. Returns the bytes this saved (0 = nothing to save)."""
    path, cache_dir = Path(path), Path(cache_dir or be.FILE_CACHE)
    try:
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_nlink > 1 or st.st_size < MIN_SIZE:
            return 0                       # symlink / folder / already shared / tiny
        digest = _sha1(path)
        cached = cache_dir / digest
        cache_dir.mkdir(parents=True, exist_ok=True)
        if not cached.exists():
            os.link(path, cached)          # this file becomes the library copy
            return 0
        if os.path.samefile(path, cached):
            return 0
        tmp = path.with_name(path.name + ".sslink")
        try:
            os.link(cached, tmp)
            os.replace(tmp, path)          # the duplicate is replaced by a link, atomically
        finally:
            if tmp.exists():
                tmp.unlink()
        return st.st_size
    except OSError:
        return 0


def share_instance(inst, cache_dir=None):
    saved = 0
    for folder in FOLDERS:
        base = Path(inst.dir) / folder
        if not base.is_dir():
            continue
        for p in base.iterdir():
            if p.is_file() and p.suffix.lower() in EXTS:
                saved += share_file(p, cache_dir)
    return saved


def share_all(instances, cache_dir=None):
    return sum(share_instance(i, cache_dir) for i in instances)


def savings(cache_dir=None):
    """Bytes that file links save right now. A library file has one link of its own, the others belong to
    instances; n instance links would be n copies without sharing, so n - 1 of them are saved."""
    total, cache_dir = 0, Path(cache_dir or be.FILE_CACHE)
    if cache_dir.is_dir():
        for p in cache_dir.iterdir():
            try:
                st = p.lstat()
                if stat.S_ISREG(st.st_mode) and st.st_nlink > 2:
                    total += st.st_size * (st.st_nlink - 2)
            except OSError:
                continue
    return total


def fmt_size(n):
    return f"{n / 1e9:.2f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"
