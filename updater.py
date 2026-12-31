"""Auto update from GitHub releases (Linux). A newer release tag (v2.8.0 > 2.7.0) is downloaded in the format
this installation uses - AppImage, .deb or .rpm - and installed. Drafts and pre-releases are ignored."""
import os
import platform
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

UPDATE_REPO = "greeko2030-afk/Realphysics"
WINDOWS_REPO = "greeko2030-afk/Tickodium"
SUFFIX = {"exe": ".exe", "appimage": ".appimage", "deb": ".deb", "rpm": ".rpm"}
ARCH_WORDS = {"x86_64": ("x86_64", "amd64", "x64"), "amd64": ("x86_64", "amd64", "x64"),
              "aarch64": ("aarch64", "arm64"), "arm64": ("aarch64", "arm64")}


def parse_version(tag):
    """'v2.8.0' -> (2, 8, 0); 'release-2.8' -> (2, 8). Missing parts count as 0 when compared."""
    return tuple(int(x) for x in re.findall(r"\d+", str(tag or "")))


def is_newer(tag, current):
    a, b = list(parse_version(tag)), list(parse_version(current))
    if not a:
        return False
    n = max(len(a), len(b))
    return a + [0] * (n - len(a)) > b + [0] * (n - len(b))


def _owned(cmd, path):
    try:
        return subprocess.run([*cmd, str(path)], capture_output=True, timeout=10).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def default_repo(kind):
    return WINDOWS_REPO if kind == "exe" else UPDATE_REPO


def install_kind():
    """'appimage' | 'deb' | 'rpm' | None (not Linux). Decided by how THIS copy was installed."""
    if sys.platform.startswith("win"):
        return "exe" if getattr(sys, "frozen", False) else None
    if not sys.platform.startswith("linux"):
        return None
    if os.environ.get("APPIMAGE"):
        return "appimage"
    exe = Path(sys.executable if getattr(sys, "frozen", False) else sys.argv[0]).resolve()
    if shutil.which("dpkg") and _owned(["dpkg", "-S"], exe):
        return "deb"
    if shutil.which("rpm") and _owned(["rpm", "-qf"], exe):
        return "rpm"
    return "appimage" if shutil.which("dpkg") is None and shutil.which("rpm") is None else (
        "deb" if shutil.which("dpkg") else "rpm")


def pick_asset(assets, kind, machine=None):
    """The release file for this install type; for several builds prefer the one that names this CPU."""
    suffix = SUFFIX.get(kind)
    if not suffix:
        return None
    machine = (machine or platform.machine()).lower()
    words = ARCH_WORDS.get(machine, (machine,))
    cands = [a for a in assets or [] if a["name"].lower().endswith(suffix) and "source" not in a["name"].lower()]
    if kind == "exe":                                        # the installer, not the portable exe
        cands.sort(key=lambda a: not re.search(r"setup|install", a["name"], re.I))
    for a in cands:
        if any(w in a["name"].lower() for w in words):
            return a
    return cands[0] if cands else None


def check(current, kind, http_get, repo=UPDATE_REPO, timeout=15):
    """None when up to date. Otherwise {tag, version, notes, page, asset} (asset None = no file for this install type)."""
    try:                                                     # quick look: is the newest tag newer at all?
        import requests
        loc = requests.head(f"https://github.com/{repo}/releases/latest", allow_redirects=False,
                            timeout=4).headers.get("Location", "")
        if "/tag/" in loc and not is_newer(loc.rsplit("/tag/", 1)[1], current):
            return None
    except Exception:                                        # noqa: BLE001 - fall through to the full check
        pass
    r = http_get(f"https://api.github.com/repos/{repo}/releases", timeout=timeout)
    r.raise_for_status()
    best = None
    for rel in r.json():
        if rel.get("draft") or rel.get("prerelease"):
            continue
        if is_newer(rel.get("tag_name"), current) and (best is None or is_newer(rel["tag_name"], best["tag_name"])):
            best = rel
    if not best:
        return None
    return {"tag": best["tag_name"], "version": ".".join(map(str, parse_version(best["tag_name"]))),
            "notes": (best.get("body") or "")[:600], "page": best.get("html_url", ""),
            "asset": pick_asset(best.get("assets"), kind)}


def download(info, dest_dir, http_get):
    asset = info["asset"]
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / asset["name"]
    tmp = dest.with_name(dest.name + ".part")
    url, size = asset["browser_download_url"], asset.get("size") or 0

    def part(span):                                          # one byte range on its own connection
        with http_get(url, headers={"Range": f"bytes={span[0]}-{span[1]}"}, stream=True, timeout=30) as r:
            if r.status_code != 206:
                raise IOError("no range support")
            with open(tmp, "r+b") as f:
                f.seek(span[0])
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
                if f.tell() != span[1] + 1:
                    raise IOError("short range")
    try:
        if size < 4 << 20:
            raise IOError("small file")
        with open(tmp, "wb") as f:
            f.truncate(size)
        step = size // 8 + 1
        with ThreadPoolExecutor(8) as pool:
            list(pool.map(part, [(i, min(i + step, size) - 1) for i in range(0, size, step)]))
    except Exception:                                        # noqa: BLE001 - plain single download
        with http_get(url, stream=True, timeout=30) as r:
            r.raise_for_status()
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
    if asset.get("size") and tmp.stat().st_size != asset["size"]:
        tmp.unlink(missing_ok=True)
        raise IOError("Update download is incomplete")
    os.replace(tmp, dest)
    return dest


def install_command(kind, path):
    if kind == "deb":
        return ["pkexec", "apt-get", "install", "-y", str(path)] if shutil.which("apt-get") else ["pkexec", "dpkg", "-i", str(path)]
    if kind == "rpm":
        return ["pkexec", "dnf", "install", "-y", str(path)] if shutil.which("dnf") else ["pkexec", "rpm", "-U", "--replacepkgs", str(path)]
    return None


def apply(kind, path):
    """Install the downloaded file. Returns a message for the player; raises on failure."""
    path = Path(path)
    if kind == "exe":
        silent = ["/SILENT", "/CLOSEAPPLICATIONS"] if re.search(r"setup|install", path.name, re.I) else []   # Inno Setup installer
        subprocess.Popen([str(path), *silent])
        return "The new version is being installed."
    if kind == "appimage":
        target = Path(os.environ.get("APPIMAGE") or "")
        if not target.is_file():
            raise RuntimeError(f"Update downloaded to {path}. Replace your AppImage with it.")
        new = target.with_name(target.name + ".new")
        shutil.copyfile(path, new)
        new.chmod(0o755)
        os.replace(new, target)                       # safe while the old copy is running
        stamp = target.with_name("version.stamp")      # tell the start script that the app manages updates now
        if target.parent.name == "supersonic-client":
            stamp.write_text("app-managed")
        return "Updated. Restart Supersonic Client to use the new version."
    cmd = install_command(kind, path)
    if not cmd:
        raise RuntimeError(f"Update downloaded to {path}")
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
    if res.returncode != 0:
        raise RuntimeError(f"Installing failed ({res.stderr.strip()[-160:] or res.returncode}). File: {path}")
    return "Updated. Restart Supersonic Client to use the new version."
