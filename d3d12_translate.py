"""D3D12 translation pipeline.

Translates the OpenGL side of mods, shader packs and resource packs into a SEPARATE folder
(`<instance>/d3d12/`). The originals are never modified.

* Mods (.jar): every reference to LWJGL's OpenGL classes inside the compiled classes is redirected
  to the D3D12 shim package (default `supersonic.d3d12.gl`). The shim is provided by the custom
  D3D12 renderer mod, which is the only mod that is NOT translated.
* Shader packs / resource packs: GLSL (.fsh/.vsh/.gsh/.glsl) is converted to HLSL (.hlsl)
  with a best-effort source translator. Constructs that need manual review are listed in the report.

Usage:  python d3d12_translate.py <instance_dir> [--shim supersonic.d3d12.gl] [--cache <folder>]

With --cache (the launcher always passes its shader cache) everything translated is kept and re-used: an unchanged
mod / shader / shader setting is never translated twice.
"""
import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import zipfile
from pathlib import Path

# Bump when the translation rules change: cache entries of an older version are then never used again.
TRANSLATOR_VERSION = "2"

GL_PACKAGE = "org/lwjgl/opengl/"
DEFAULT_SHIM = "supersonic/d3d12/gl/"
SKIP_MODS = ("d3d12",)  # the custom D3D12 renderer mod itself is never translated
SIGNATURE_EXT = (".sf", ".rsa", ".dsa", ".ec")

# Total byte size (tag included) of each fixed-size constant pool entry.
POOL_SIZES = {3: 5, 4: 5, 5: 9, 6: 9, 7: 3, 8: 3, 9: 5, 10: 5, 11: 5, 12: 5, 15: 4, 16: 3, 17: 5, 18: 5, 19: 3, 20: 3}


# ------------------------------------------------------------------ translation cache
# Everything translated is kept in a content-addressed store, so a jar / shader is translated ONCE:
#   key = hash of the exact input + the settings it was translated with + TRANSLATOR_VERSION.
# Same input -> the stored result is used (no translation). A changed mod, shader or shader setting is a different
# key -> only that part is translated again. The store only needs get(ext, *parts) / put(data, ext, *parts);
# shader_cache.ShaderCache has that interface, DiskStore is the standalone version.

class DiskStore:
    def __init__(self, root):
        self.root = Path(root)

    def _path(self, ext, parts):
        h = hashlib.sha256("\x1f".join(str(p) for p in parts).encode()).hexdigest()[:40]
        return self.root / ext / h[:2] / f"{h}.{ext}"

    def put(self, data, ext, *parts):
        path = self._path(ext, parts)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + f".{os.getpid()}.part")
        tmp.write_bytes(data if isinstance(data, bytes) else str(data).encode("utf-8"))
        os.replace(tmp, path)
        return path

    def get(self, ext, *parts):
        path = self._path(ext, parts)
        if path.is_file():
            os.utime(path)                                  # recently used
            return path
        return None


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _place(cached, dst):
    """Make dst the stored file (hard link: no second copy on disk). Returns False when it already is."""
    dst = Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        if dst.exists() and os.path.samefile(cached, dst):
            return False
    except OSError:
        pass
    tmp = dst.with_name(dst.name + ".tmp")
    try:
        tmp.unlink(missing_ok=True)
        try:
            os.link(cached, tmp)
        except OSError:
            shutil.copyfile(cached, tmp)
        os.replace(tmp, dst)
    finally:
        tmp.unlink(missing_ok=True)
    return True


def _write_if_changed(path, data):
    path = Path(path)
    try:
        if path.is_file() and path.stat().st_size == len(data) and path.read_bytes() == data:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return True


def _load_json(path, default):
    try:
        return json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError):
        return default


def _count(stats, key, n=1):
    if stats is not None:
        stats[key] = stats.get(key, 0) + n


# ------------------------------------------------------------------ shader pack settings
_DEFINE = re.compile(r"^([ \t]*)(//[ \t]*)?#define[ \t]+([A-Za-z_]\w*)([ \t]+[^\n/]*?)?([ \t]*//[^\n]*)?[ \t]*$")


def parse_options(text):
    """shaderpacks/<pack>.txt (KEY=value lines) -> dict."""
    out = {}
    for line in (text or "").replace("\r\n", "\n").split("\n"):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, _, v = line.partition("=")
            out[k.strip()] = v.strip()
    return out


def apply_options(src, options):
    """Apply the player's pack settings to the pack's own '#define KEY value' lines BEFORE translating, so the cached
    result matches the chosen settings: KEY=true enables '//#define KEY', false disables it, a value replaces it."""
    if not src or not options:
        return src
    lines = []
    for line in src.split("\n"):
        m = _DEFINE.match(line)
        value = options.get(m.group(3)) if m else None
        if value is None:
            lines.append(line)
            continue
        indent, name = m.group(1), m.group(3)
        old, comment = m.group(4) or "", m.group(5) or ""
        if value.lower() == "false":
            lines.append(f"{indent}//#define {name}{old}{comment}")
        elif value.lower() == "true":
            lines.append(f"{indent}#define {name}{old}{comment}")
        else:
            lines.append(f"{indent}#define {name} {value}{comment}")
    return "\n".join(lines)


# ------------------------------------------------------------------ mods (Java bytecode)

_NAMES = rb"(GL\d\d|(?:ARB|EXT|KHR)\w+)(?![\w$])"  # only classes the shim provides (GL11..GL46, ARB*, EXT*, KHR*)
_SLASH = re.compile(b"org/lwjgl/opengl/" + _NAMES)
_DOT = re.compile(rb"org\.lwjgl\.opengl\." + _NAMES)


def _redirect(raw, shim):
    """Rewrite shim-covered OpenGL class names in bytes. Returns (bytes, count)."""
    shim_b = shim.encode()
    raw, n1 = _SLASH.subn(lambda m: shim_b + m.group(1), raw)
    raw, n2 = _DOT.subn(lambda m: shim_b.replace(b"/", b".") + m.group(1), raw)
    return raw, n1 + n2


def rewrite_class(data, shim=DEFAULT_SHIM):
    """Redirect OpenGL class references in one .class file. Returns (new_bytes, replaced_count).
    Only the Utf8 constants change; constant pool indexes stay the same, so code, stack maps and
    mixin annotations remain valid. Other LWJGL types (GLCapabilities, callbacks) stay untouched."""
    if data[:4] != b"\xca\xfe\xba\xbe":
        return data, 0
    count = struct.unpack(">H", data[8:10])[0]
    out = bytearray(data[:10])
    pos, i, hits = 10, 1, 0
    while i < count:
        tag = data[pos]
        if tag == 1:
            ln = struct.unpack(">H", data[pos + 1:pos + 3])[0]
            new, n = _redirect(data[pos + 3:pos + 3 + ln], shim)
            hits += n
            out += b"\x01" + struct.pack(">H", len(new)) + new
            pos += 3 + ln
        else:
            size = POOL_SIZES[tag]
            out += data[pos:pos + size]
            pos += size
            if tag in (5, 6):  # long and double use two pool slots
                i += 1
        i += 1
    out += data[pos:]
    return bytes(out), hits


def count_gl_refs(data):
    """Number of OpenGL references in a class, without rewriting it."""
    return rewrite_class(data)[1]


def _strip_manifest_digests(raw):
    """Signed jars list a digest per entry. Only the main section may stay once entries change."""
    text = raw.decode("utf-8", "replace").replace("\r\n", "\n")
    return (text.split("\n\n", 1)[0] + "\n\n").replace("\n", "\r\n").encode()


def translate_jar_bytes(raw, shim=DEFAULT_SHIM, depth=0):
    """Translate a whole jar held in memory. Returns (bytes, classes_changed, references_replaced)."""
    src = zipfile.ZipFile(io.BytesIO(raw))
    buf = io.BytesIO()
    changed = refs = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as dst:
        for info in src.infolist():
            name, low = info.filename, info.filename.lower()
            if info.is_dir():
                continue
            if low.startswith("meta-inf/") and low.endswith(SIGNATURE_EXT):
                continue  # signature no longer matches the edited classes
            data = src.read(info)
            if low.endswith(".class"):
                data, n = rewrite_class(data, shim)
                if n:
                    changed += 1
                    refs += n
            elif low == "meta-inf/manifest.mf":
                data = _strip_manifest_digests(data)
            elif low.endswith(".jar") and depth < 3:  # jar-in-jar (Fabric bundled libraries)
                data, c, r = translate_jar_bytes(data, shim, depth + 1)
                changed += c
                refs += r
            elif low.endswith((".json", ".refmap")):
                data, _ = _redirect(data, shim)
            dst.writestr(zipfile.ZipInfo(name, date_time=info.date_time), data, zipfile.ZIP_DEFLATED)
    return buf.getvalue(), changed, refs


def translate_mods(mods_dir, out_dir, shim=DEFAULT_SHIM, log=print, cache=None, stats=None):
    """Translate every jar of mods_dir into out_dir. With a cache a jar is translated once: an unchanged jar costs
    nothing (not even reading it), a jar seen before (other instance, re-installed) is taken from the store."""
    mods_dir, out_dir = Path(mods_dir), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp_file = out_dir / ".stamps.json"
    old = _load_json(stamp_file, {}) if cache is not None else {}
    stamps, result = {}, []
    for jar in sorted(mods_dir.glob("*.jar")):
        out = out_dir / jar.name
        st = jar.stat()
        stamp = [st.st_size, st.st_mtime_ns, shim, TRANSLATOR_VERSION]
        prev = old.get(jar.name)
        if prev and prev.get("stamp") == stamp and out.exists():       # nothing changed since last time
            stamps[jar.name] = prev
            result.append(prev["entry"])
            _count(stats, "hits")
            log(f"mod {jar.name}: from cache")
            continue
        entry = {"file": jar.name, "status": "", "classes": 0, "refs": 0}
        if any(p in jar.name.lower() for p in SKIP_MODS):
            if not (out.exists() and out.stat().st_size == st.st_size):
                shutil.copy2(jar, out)
            entry["status"] = "renderer mod, copied unchanged"
        else:
            try:
                raw = jar.read_bytes()
                parts = (_sha(raw), shim, TRANSLATOR_VERSION)
                cached = cache.get("jar", "jar", *parts) if cache is not None else None
                meta_path = cache.get("json", "jarmeta", *parts) if cache is not None else None
                if cached and meta_path:                               # translated before: no work at all
                    meta = json.loads(Path(meta_path).read_text("utf-8"))
                    _place(cached, out)
                    entry.update(status=meta["status"], classes=meta["classes"], refs=meta["refs"])
                    _count(stats, "hits")
                    log(f"mod {jar.name}: from cache ({entry['refs']} refs)")
                else:
                    data, classes, refs = translate_jar_bytes(raw, shim)
                    status = "translated" if refs else "no OpenGL use, copied"
                    entry.update(status=status, classes=classes, refs=refs)
                    if cache is not None:
                        path = cache.put(data, "jar", "jar", *parts)
                        cache.put(json.dumps({"status": status, "classes": classes, "refs": refs}).encode(),
                                  "json", "jarmeta", *parts)
                        _place(path, out)
                    else:
                        out.write_bytes(data)
                    _count(stats, "misses")
                    log(f"mod {jar.name}: {status} ({refs} refs)")
            except Exception as exc:  # a broken jar must not stop the others
                shutil.copy2(jar, out)
                entry["status"] = f"copied unchanged ({exc})"
                log(f"mod {jar.name}: {entry['status']}")
        stamps[jar.name] = {"stamp": stamp, "entry": entry}
        result.append(entry)
    if cache is not None:
        for gone in set(old) - set(stamps):                           # mod removed: drop ITS translated file only
            (out_dir / gone).unlink(missing_ok=True)                  # (the shim jar the player put here stays)
        _write_if_changed(stamp_file, json.dumps(stamps).encode("utf-8"))
    return result


# ------------------------------------------------------------------ shaders (GLSL -> HLSL)

GLSL_EXT = (".fsh", ".vsh", ".gsh", ".csh", ".glsl")
TYPE_MAP = {
    "vec2": "float2", "vec3": "float3", "vec4": "float4",
    "ivec2": "int2", "ivec3": "int3", "ivec4": "int4",
    "uvec2": "uint2", "uvec3": "uint3", "uvec4": "uint4",
    "bvec2": "bool2", "bvec3": "bool3", "bvec4": "bool4",
    "mat2": "float2x2", "mat3": "float3x3", "mat4": "float4x4",
}
FUNC_MAP = {"mix": "lerp", "fract": "frac", "inversesqrt": "rsqrt", "dFdx": "ddx", "dFdy": "ddy",
            "atan": "atan2"}  # atan with one argument is fixed up below
BUILTIN_SEMANTIC = {"gl_Position": "SV_Position", "gl_FragCoord": "SV_Position"}
QUALIFIERS = r"\b(?:highp|mediump|lowp|flat|smooth|noperspective|centroid)\b\s*"
HELPERS = ("float glsl_mod(float x, float y){ return x - y * floor(x / y); }\n"
           "float2 glsl_mod(float2 x, float2 y){ return x - y * floor(x / y); }\n"
           "float3 glsl_mod(float3 x, float3 y){ return x - y * floor(x / y); }\n"
           "float4 glsl_mod(float4 x, float4 y){ return x - y * floor(x / y); }\n")


def _balanced_args(text, start):
    """Split the arguments of a call whose '(' is at text[start]. Returns (args, index_after_close)."""
    depth, args, cur, i = 0, [], [], start
    while i < len(text):
        ch = text[i]
        if ch in "([{":
            depth += 1
            if depth > 1:
                cur.append(ch)
        elif ch in ")]}":
            depth -= 1
            if depth == 0:
                args.append("".join(cur).strip())
                return args, i + 1
            cur.append(ch)
        elif ch == "," and depth == 1:
            args.append("".join(cur).strip())
            cur = []
        else:
            cur.append(ch)
        i += 1
    return None, start


def _rewrite_calls(text, name, builder):
    """Replace every call `name(args)` with builder(args) (None keeps the call)."""
    out, pos = [], 0
    pattern = re.compile(r"(?<![\w.])" + re.escape(name) + r"\s*\(")
    while True:
        m = pattern.search(text, pos)
        if not m:
            out.append(text[pos:])
            return "".join(out)
        args, end = _balanced_args(text, m.end() - 1)
        out.append(text[pos:m.start()])
        repl = builder(args) if args is not None else None
        out.append(repl if repl is not None else text[m.start():end if args is not None else m.end()])
        pos = end if args is not None else m.end()


def glsl_to_hlsl(source, stage="fragment"):
    """Best-effort GLSL -> HLSL. Returns (hlsl_text, warnings)."""
    warnings = []
    text = re.sub(r"^\s*#\s*(version|extension)\b.*$", "", source, flags=re.M)
    text = re.sub(r"layout\s*\([^)]*\)\s*", "", text)
    text = re.sub(QUALIFIERS, "", text)
    text = re.sub(r"^\s*precision\s+\w+\s+\w+\s*;\s*$", "", text, flags=re.M)

    samplers, uniforms, inputs, outputs = [], [], [], []

    def take_sampler(m):
        samplers.append((m.group(1), m.group(2)))
        return ""
    text = re.sub(r"^\s*uniform\s+(sampler\w+|isampler\w+|usampler\w+)\s+(\w+)\s*;", take_sampler, text, flags=re.M)

    def take_uniform(m):
        uniforms.append((TYPE_MAP.get(m.group(1), m.group(1)), m.group(2) + (m.group(3) or "")))
        return ""
    text = re.sub(r"^\s*uniform\s+(\w+)\s+(\w+)(\[[^\]]*\])?\s*;", take_uniform, text, flags=re.M)

    def take_in(m):
        inputs.append((TYPE_MAP.get(m.group(2), m.group(2)), m.group(3)))
        return ""
    text = re.sub(r"^\s*(in|varying|attribute)\s+(\w+)\s+(\w+)\s*;", take_in, text, flags=re.M)

    def take_out(m):
        outputs.append((TYPE_MAP.get(m.group(1), m.group(1)), m.group(2)))
        return ""
    text = re.sub(r"^\s*out\s+(\w+)\s+(\w+)\s*;", take_out, text, flags=re.M)

    for glsl, hlsl in TYPE_MAP.items():
        text = re.sub(rf"\b{glsl}\b", hlsl, text)
    text = re.sub(r"\bmod\s*\(", "glsl_mod(", text)
    for glsl, hlsl in FUNC_MAP.items():
        text = re.sub(rf"\b{glsl}\s*\(", hlsl + "(", text)
    text = _rewrite_calls(text, "atan2", lambda a: f"atan({a[0]})" if len(a) == 1 else None)

    samp_names = {name for _, name in samplers}

    def tex(args):
        if args and args[0] in samp_names and len(args) >= 2:
            extra = f", {args[2]}" if len(args) > 2 else ""
            return f"{args[0]}.Sample({args[0]}_smp, {args[1]}{extra})" if len(args) < 3 else \
                   f"{args[0]}.SampleBias({args[0]}_smp, {args[1]}, {args[2]})"
        return None
    for fn in ("texture", "texture2D", "texture3D", "textureCube"):
        text = _rewrite_calls(text, fn, tex)

    def fetch(args):
        if args and args[0] in samp_names and len(args) == 3:
            return f"{args[0]}.Load(int3({args[1]}, {args[2]}))"
        return None
    text = _rewrite_calls(text, "texelFetch", fetch)

    def tex_lod(args):
        if args and args[0] in samp_names and len(args) == 3:
            return f"{args[0]}.SampleLevel({args[0]}_smp, {args[1]}, {args[2]})"
        return None
    text = _rewrite_calls(text, "textureLod", tex_lod)

    # Outputs: gl_FragData[n] / gl_FragColor and gl_Position map onto the output struct.
    text = re.sub(r"\bgl_FragData\s*\[\s*(\d+)\s*\]", r"_out.gl_FragData\1", text)
    text = re.sub(r"\bgl_FragColor\b", "_out.gl_FragData0", text)
    frag_slots = sorted({int(n) for n in re.findall(r"gl_FragData(\d+)", text)})
    if "gl_Position" in text:
        text = re.sub(r"\bgl_Position\b", "_out.gl_Position", text)
    uses_fragcoord = bool(re.search(r"\bgl_FragCoord\b", text))
    text = re.sub(r"\bgl_FragCoord\b", "_in.gl_FragCoord", text)

    # main() -> entry point with explicit input and output structs.
    in_fields = [f"    {t} {n} : TEXCOORD{i};" for i, (t, n) in enumerate(inputs)]
    if stage == "fragment" and uses_fragcoord:
        in_fields.insert(0, "    float4 gl_FragCoord : SV_Position;")
    out_fields = []
    if stage == "vertex" or "_out.gl_Position" in text:
        out_fields.append("    float4 gl_Position : SV_Position;")
    for i, (t, n) in enumerate(outputs):
        out_fields.append(f"    {t} {n} : TEXCOORD{i};")
    for n in frag_slots:
        out_fields.append(f"    float4 gl_FragData{n} : SV_Target{n};")
    for t, n in outputs:  # named `out` variables are used directly in the body
        text = re.sub(rf"(?<![\w.]){n}\b", f"_out.{n}", text)
    for t, n in inputs:
        text = re.sub(rf"(?<![\w.]){n}\b", f"_in.{n}", text)

    text, n_main = re.subn(r"\bvoid\s+main\s*\(\s*(?:void)?\s*\)\s*\{", "PSOutput main(PSInput _in)\n{\n    PSOutput _out = (PSOutput)0;", text, count=1)
    if n_main:
        text = re.sub(r"\breturn\s*;", "return _out;", text)
        idx = text.rfind("}")
        text = text[:idx] + "    return _out;\n}" + text[idx + 1:]
    elif stage != "include":
        warnings.append("no main() found (library file)")

    head = [f"// Translated from GLSL by Supersonic D3D12 pipeline ({stage})", HELPERS]
    for i, (kind, name) in enumerate(samplers):
        dim = "Texture3D" if "3D" in kind else "TextureCube" if "Cube" in kind else "Texture2D"
        head.append(f"{dim} {name} : register(t{i});\nSamplerState {name}_smp : register(s{i});")
    if uniforms:
        head.append("cbuffer Globals : register(b0)\n{\n" + "\n".join(f"    {t} {n};" for t, n in uniforms) + "\n}")
    head.append("struct PSInput\n{\n" + ("\n".join(in_fields) or "    float dummy_ : TEXCOORD15;") + "\n};")
    head.append("struct PSOutput\n{\n" + ("\n".join(out_fields) or "    float4 gl_FragData0 : SV_Target0;") + "\n};")
    result = "\n".join(head) + "\n" + text

    # Things a text translator cannot do reliably: tell the user instead of hiding it.
    if re.search(r"\bfloat[234]x[234]\b", result) and re.search(r"\*", result):
        warnings.append("matrix types used: HLSL `*` is component-wise, matrix products need mul()")
    if "imageLoad" in source or "imageStore" in source:
        warnings.append("image load/store needs RWTexture rewrite")
    if re.search(r"\bgl_(?!FragData|FragColor|Position|FragCoord)\w+", source):
        warnings.append("uses other gl_* built-ins: " + ", ".join(sorted(set(re.findall(r"\bgl_\w+", source)) - {"gl_Position", "gl_FragCoord", "gl_FragColor"})[:6]))
    if re.search(r"^\s*#\s*include\b", source, flags=re.M):
        text = re.sub(r"(#\s*include\s+\"[^\"]+?)\.(?:glsl|fsh|vsh|gsh)\"", r'\1.hlsl"', result)
        result = text
    return result, warnings


def _stage_of(path):
    low = path.lower()
    return "vertex" if low.endswith(".vsh") else "geometry" if low.endswith(".gsh") else \
           "fragment" if low.endswith(".fsh") else "include"


def _pack_fingerprint(src, options_text):
    """Changes when the pack changes or the player changes its settings. Stat only - no file is read."""
    h = hashlib.sha256(f"{TRANSLATOR_VERSION}|{options_text or ''}|".encode())
    if src.is_file():
        st = src.stat()
        h.update(f"file:{st.st_size}:{st.st_mtime_ns}".encode())
    else:
        for p in sorted(src.rglob("*")):
            if p.is_file():
                st = p.stat()
                h.update(f"{p.relative_to(src).as_posix()}:{st.st_size}:{st.st_mtime_ns}\n".encode())
    return h.hexdigest()


def translate_pack(src, dst, log=print, cache=None, stats=None, options_text=""):
    """Translate one shader pack or resource pack (zip or folder). Returns a report dict.
    With a cache: an unchanged pack with unchanged settings is skipped completely, and inside a changed pack only the
    shaders whose text changed (a new setting changes the text) are translated again."""
    src, dst = Path(src), Path(dst)
    options = parse_options(options_text)
    stamp_file = dst / ".pack-stamp.json"
    fingerprint = _pack_fingerprint(src, options_text) if cache is not None else None
    if cache is not None and stamp_file.is_file():
        saved = _load_json(stamp_file, {})
        if saved.get("fingerprint") == fingerprint and "report" in saved:
            _count(stats, "hits", saved["report"].get("shaders", 0))
            log(f"pack {src.name}: from cache ({saved['report'].get('shaders', 0)} shaders)")
            return saved["report"]
    files = {}
    if src.is_file():
        with zipfile.ZipFile(src) as z:
            for info in z.infolist():
                if not info.is_dir():
                    files[info.filename] = z.read(info)
    else:
        for p in src.rglob("*"):
            if p.is_file():
                files[p.relative_to(src).as_posix()] = p.read_bytes()
    report = {"pack": src.name, "shaders": 0, "warnings": {}, "copied": 0}
    for rel, data in files.items():
        out_rel = rel
        if rel.lower().endswith(GLSL_EXT):
            text = apply_options(data.decode("utf-8", "replace"), options)
            stage = _stage_of(rel)
            parts = (_sha(text.encode("utf-8")), stage, TRANSLATOR_VERSION)
            hlsl_path = cache.get("hlsl", "hlsl", *parts) if cache is not None else None
            warn_path = cache.get("json", "hlslwarn", *parts) if cache is not None else None
            if hlsl_path and warn_path:
                hlsl = Path(hlsl_path).read_text("utf-8")
                warns = json.loads(Path(warn_path).read_text("utf-8"))
                _count(stats, "hits")
            else:
                hlsl, warns = glsl_to_hlsl(text, stage)
                if cache is not None:
                    cache.put(hlsl.encode("utf-8"), "hlsl", "hlsl", *parts)
                    cache.put(json.dumps(warns).encode(), "json", "hlslwarn", *parts)
                _count(stats, "misses")
            data = hlsl.encode("utf-8")
            out_rel = str(Path(rel).with_suffix(".hlsl").as_posix())
            report["shaders"] += 1
            if warns:
                report["warnings"][rel] = warns
        else:
            report["copied"] += 1
        target = dst / out_rel
        if cache is None:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        else:
            _write_if_changed(target, data)
    log(f"pack {src.name}: {report['shaders']} shaders translated, {len(report['warnings'])} need review")
    if cache is not None:
        dst.mkdir(parents=True, exist_ok=True)
        stamp_file.write_text(json.dumps({"fingerprint": fingerprint, "report": report}), "utf-8")
    return report


def dxc_check(hlsl_file, stage="fragment"):
    """Compile one translated file with dxc when it is installed. Returns (ok, message) or None."""
    dxc = shutil.which("dxc")
    if not dxc:
        return None
    profile = {"vertex": "vs_6_0", "fragment": "ps_6_0"}.get(stage)
    if not profile:
        return None
    r = subprocess.run([dxc, "-T", profile, "-E", "main", str(hlsl_file)], capture_output=True, text=True, timeout=60)
    return r.returncode == 0, (r.stderr or r.stdout)[:400]


# ------------------------------------------------------------------ whole instance

def translate_instance(inst_dir, shim=DEFAULT_SHIM, log=print, cache=None):
    """Translate mods, shaderpacks and resourcepacks of an instance into <inst>/d3d12/. Pass a cache (see above) and
    nothing is ever translated twice; report["cache"] says how many items came from it."""
    inst = Path(inst_dir)
    out = inst / "d3d12"
    stats = {"hits": 0, "misses": 0}
    report = {"mods": [], "shaderpacks": [], "resourcepacks": []}
    if (inst / "mods").is_dir():
        report["mods"] = translate_mods(inst / "mods", out / "mods", shim, log, cache, stats)
    for kind in ("shaderpacks", "resourcepacks"):
        folder = inst / kind
        if not folder.is_dir():
            continue
        for item in sorted(folder.iterdir()):
            if item.name.endswith((".txt", ".json", ".bak", ".tmp", ".part")) or item.name.startswith("."):
                continue
            options_text = ""
            if kind == "shaderpacks":                       # Iris / OptiFine keep a pack's settings next to it
                try:
                    options_text = (folder / f"{item.name}.txt").read_text("utf-8", "replace")
                except OSError:
                    options_text = ""
            try:
                report[kind].append(translate_pack(item, out / kind / (item.stem if item.is_file() else item.name),
                                                   log, cache, stats, options_text))
            except Exception as exc:
                log(f"{kind} {item.name}: skipped ({exc})")
                report[kind].append({"pack": item.name, "error": str(exc)})
    report["cache"] = stats
    (out / "report.json").parent.mkdir(parents=True, exist_ok=True)
    (out / "report.json").write_text(json.dumps(report, indent=2), "utf-8")
    return report


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__)
        sys.exit(1)
    shim_arg = DEFAULT_SHIM
    if "--shim" in sys.argv:
        shim_arg = sys.argv[sys.argv.index("--shim") + 1].replace(".", "/").rstrip("/") + "/"
    cache_arg = None
    if "--cache" in sys.argv:
        cache_arg = DiskStore(sys.argv[sys.argv.index("--cache") + 1])
    rep = translate_instance(sys.argv[1], shim_arg, cache=cache_arg)
    if cache_arg:
        print(f"cache: {rep['cache']['hits']} from cache, {rep['cache']['misses']} translated")
