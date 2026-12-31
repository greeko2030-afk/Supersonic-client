"""Hydrogen (hydrogen_gl.dll): a layer over the native OpenGL driver, downloaded from its GitHub releases.
The newest release is fetched automatically; older copies are removed. Offline, the saved copy is used."""
import shutil
from pathlib import Path

import requests

REPO = "https://github.com/greeko2030-afk/hydrogen/releases"
DLL = "hydrogen_gl.dll"


def installed(root):
    found = sorted(Path(root).glob(f"*/{DLL}"), key=lambda p: p.stat().st_mtime)
    return found[-1] if found else None


def latest_tag():
    r = requests.head(f"{REPO}/latest", allow_redirects=False, timeout=6)
    loc = r.headers.get("Location", "")
    return loc.rsplit("/tag/", 1)[1] if "/tag/" in loc else None


def ensure(root, log=lambda s: None):
    """-> path of the newest Hydrogen DLL, or None when there is none."""
    root = Path(root)
    try:
        tag = latest_tag()
        if not tag or "/" in tag or ".." in tag:
            return installed(root)
        dest = root / tag / DLL
        if not dest.is_file():
            r = requests.get(f"{REPO}/download/{tag}/{DLL}", timeout=30)
            r.raise_for_status()
            if r.content[:2] != b"MZ":
                raise IOError("not a Windows DLL")
            dest.parent.mkdir(parents=True, exist_ok=True)
            tmp = dest.with_suffix(".part")
            tmp.write_bytes(r.content)
            tmp.replace(dest)
            log(f"Hydrogen {tag} downloaded")
        for old in root.iterdir():                              # keep only the newest
            if old.is_dir() and old.name != tag:
                shutil.rmtree(old, ignore_errors=True)
        return dest
    except Exception as e:                                      # noqa: BLE001 - offline: use what is there
        log(f"Hydrogen update check failed: {e}")
        return installed(root)
