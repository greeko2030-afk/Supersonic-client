"""Find out whether an online search result is already in an instance, from the files that are really there
(not from the launcher's own install log), so a mod added by hand / by a modpack / under another title is
detected too. The caller then shows Remove + on/off instead of Install."""
import re
from pathlib import Path

LOADER_WORDS = ("fabric", "quilt", "forge", "neoforge", "mc", "minecraft")


def norm(text):
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def base_name(filename):
    """sodium-fabric-0.8.15+mc1.21.1.jar -> 'sodium';  fabric-api-0.116.19+1.21.1.jar -> 'fabricapi'."""
    stem = Path(filename).stem
    if stem.lower().endswith(".jar"):
        stem = stem[:-4]
    stem = re.sub(r"(?i)[-_+ ]v?\d.*$", "", stem)          # cut the version tail
    parts = [x for x in re.split(r"[-_+ ]+", stem.lower()) if x]
    while len(parts) > 1 and (parts[-1] in LOADER_WORDS or re.fullmatch(r"mc\d.*", parts[-1])):
        parts.pop()                                           # drop trailing loader / mc words
    return norm("".join(parts))


def find_installed(items, online):
    """items: ContentItem list of the instance (any state). online: search result dict (slug, title).
    Returns the matching ContentItem or None. Exact matches only: 'sodium' never matches 'sodium-extra'."""
    keys = {k for k in (norm(online.get("slug")), norm(online.get("title"))) if k}
    if not keys:
        return None
    for it in items:                                          # 1) mod id / title / file name exactly
        names = {norm(it.mod_id), norm(it.title), norm(Path(it.name).stem)}
        if keys & names:
            return it
    for it in items:                                          # 2) file name without version / loader tail
        if base_name(it.name) in keys:
            return it
    return None
