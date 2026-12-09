"""Supersonic Mesh Shader support (launcher side).

What lives here
- GPU probe: asks Windows (DXGI + Direct3D 12, through ctypes) which GPU is installed and whether it can run mesh
  shaders (D3D12 Mesh Shader Tier 1 + Shader Model 6.5). No extra files are needed.
- MeshMod: installs the "supersonic-mesh-*.jar" mod into instances (same idea as the D3D12 mod).
- Handshake: the launcher writes  <instance>/supersonic/mesh_request.json  before the game starts,
  the mod answers with  <instance>/supersonic/mesh_state.json.  Two failed runs in a row switch the
  mesh path off automatically (the game then simply uses the normal renderer).

Everything is optional: any problem ends in "fallback", never in a game that cannot start.
"""
import json
import os
import platform
import shutil
import time
import uuid
import zipfile
from pathlib import Path

MESH_PREFIX = "supersonic-mesh-"
MESH_LOADERS = ("fabric", "quilt")           # milestone 1 ships a Fabric/Quilt jar (NeoForge comes later)
MESH_MODES = ("Auto", "Off")                 # Settings menu
MIN_SHADER_MODEL = 0x65                      # SM 6.5 is the first one with mesh shaders
FAIL_LIMIT = 2                               # failed runs in a row before the mesh path is switched off
PROBE_MAX_AGE = 7 * 24 * 3600                # the GPU answer is cached for a week

VENDORS = {0x10DE: "NVIDIA", 0x1002: "AMD", 0x8086: "Intel", 0x1414: "Microsoft", 0x5143: "Qualcomm"}


def is_mesh_jar(name):
    name = str(name).lower()
    return name.startswith(MESH_PREFIX) and name.endswith(".jar")


# ----------------------------------------------------------------------------
# GPU probe (Windows only)
# ----------------------------------------------------------------------------
def _com_method(ctypes, address, index, restype, *argtypes):
    """Bind method `index` of the COM object at `address` (vtable call)."""
    vtbl = ctypes.cast(ctypes.c_void_p(address), ctypes.POINTER(ctypes.c_void_p))[0]
    fn = ctypes.cast(ctypes.c_void_p(vtbl), ctypes.POINTER(ctypes.c_void_p))[index]
    proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    func = proto(fn)
    return lambda *args: func(address, *args)


def _release(ctypes, address):
    if address:
        try:
            _com_method(ctypes, address, 2, ctypes.c_ulong)()
        except Exception:                                     # noqa: BLE001
            pass


def _structs(ctypes):
    class GUID(ctypes.Structure):
        _fields_ = [("data", ctypes.c_ubyte * 16)]

    class AdapterDesc1(ctypes.Structure):                     # DXGI_ADAPTER_DESC1
        _fields_ = [("Description", ctypes.c_wchar * 128), ("VendorId", ctypes.c_uint32),
                    ("DeviceId", ctypes.c_uint32), ("SubSysId", ctypes.c_uint32), ("Revision", ctypes.c_uint32),
                    ("DedicatedVideoMemory", ctypes.c_size_t), ("DedicatedSystemMemory", ctypes.c_size_t),
                    ("SharedSystemMemory", ctypes.c_size_t), ("LuidLow", ctypes.c_uint32),
                    ("LuidHigh", ctypes.c_int32), ("Flags", ctypes.c_uint32)]

    class Options7(ctypes.Structure):                         # D3D12_FEATURE_DATA_D3D12_OPTIONS7
        _fields_ = [("MeshShaderTier", ctypes.c_uint32), ("SamplerFeedbackTier", ctypes.c_uint32)]

    class ShaderModel(ctypes.Structure):                      # D3D12_FEATURE_DATA_SHADER_MODEL
        _fields_ = [("HighestShaderModel", ctypes.c_uint32)]

    class Architecture(ctypes.Structure):                     # D3D12_FEATURE_DATA_ARCHITECTURE
        _fields_ = [("NodeIndex", ctypes.c_uint32), ("TileBasedRenderer", ctypes.c_int32),
                    ("UMA", ctypes.c_int32), ("CacheCoherentUMA", ctypes.c_int32)]
    return GUID, AdapterDesc1, Options7, ShaderModel, Architecture


def _guid(GUID, text):
    return GUID.from_buffer_copy(uuid.UUID(text).bytes_le)


def probe_gpus():
    """-> list of dicts, one per hardware adapter (best first). [] when not Windows or when Windows says nothing."""
    if platform.system() != "Windows":
        return []
    import ctypes
    GUID, AdapterDesc1, Options7, ShaderModel, Architecture = _structs(ctypes)
    dxgi, d3d12 = ctypes.windll.dxgi, ctypes.windll.d3d12
    iid_factory = _guid(GUID, "770aae78-f26f-4dba-a829-253c83d1b387")        # IDXGIFactory1
    iid_device = _guid(GUID, "189819f1-1db6-4b57-be54-1821339b85f7")         # ID3D12Device
    d3d12.D3D12CreateDevice.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(GUID),
                                        ctypes.POINTER(ctypes.c_void_p)]
    d3d12.D3D12CreateDevice.restype = ctypes.c_long
    dxgi.CreateDXGIFactory1.argtypes = [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)]
    dxgi.CreateDXGIFactory1.restype = ctypes.c_long

    factory = ctypes.c_void_p()
    if dxgi.CreateDXGIFactory1(ctypes.byref(iid_factory), ctypes.byref(factory)) != 0 or not factory.value:
        return []
    found = []
    try:
        enum_adapters = _com_method(ctypes, factory.value, 12, ctypes.c_long, ctypes.c_uint,
                                    ctypes.POINTER(ctypes.c_void_p))        # IDXGIFactory1::EnumAdapters1
        for index in range(16):
            adapter = ctypes.c_void_p()
            if enum_adapters(index, ctypes.byref(adapter)) != 0 or not adapter.value:
                break
            try:
                desc = AdapterDesc1()
                get_desc = _com_method(ctypes, adapter.value, 10, ctypes.c_long,
                                       ctypes.POINTER(AdapterDesc1))          # IDXGIAdapter1::GetDesc1
                if get_desc(ctypes.byref(desc)) != 0 or desc.Flags & 2:       # 2 = software adapter (WARP)
                    continue
                info = {"name": desc.Description.strip(), "vendor": VENDORS.get(desc.VendorId, f"0x{desc.VendorId:04X}"),
                        "vram_mb": int(desc.DedicatedVideoMemory // 1048576), "d3d12": False,
                        "mesh_tier": 0, "shader_model": 0, "uma": None}
                device = ctypes.c_void_p()
                hr = d3d12.D3D12CreateDevice(adapter, 0xB000, ctypes.byref(iid_device), ctypes.byref(device))
                if hr == 0 and device.value:
                    info["d3d12"] = True
                    try:
                        check = _com_method(ctypes, device.value, 13, ctypes.c_long, ctypes.c_int,
                                            ctypes.c_void_p, ctypes.c_uint)   # ID3D12Device::CheckFeatureSupport
                        o7 = Options7()
                        if check(32, ctypes.byref(o7), ctypes.sizeof(o7)) == 0:       # OPTIONS7
                            info["mesh_tier"] = 1 if o7.MeshShaderTier >= 10 else 0
                        sm = ShaderModel(MIN_SHADER_MODEL)
                        if check(7, ctypes.byref(sm), ctypes.sizeof(sm)) == 0:        # SHADER_MODEL
                            info["shader_model"] = int(sm.HighestShaderModel)
                        arch = Architecture(0)
                        if check(16, ctypes.byref(arch), ctypes.sizeof(arch)) == 0:   # ARCHITECTURE
                            info["uma"] = bool(arch.UMA)
                    finally:
                        _release(ctypes, device.value)
                found.append(info)
            finally:
                _release(ctypes, adapter.value)
    finally:
        _release(ctypes, factory.value)
    return found


def shader_model_text(value):
    return f"{(value >> 4) & 0xF}.{value & 0xF}" if value else "-"


def supports_mesh(gpu):
    return bool(gpu and gpu.get("d3d12") and gpu.get("mesh_tier", 0) >= 1
                and gpu.get("shader_model", 0) >= MIN_SHADER_MODEL)


def decide(gpus, setting="Auto"):
    """Pure decision from a probe result. -> dict(mode 'mesh'|'fallback', gpu, reason, ...).

    Windows orders adapter 0 as the GPU it prefers, so adapter 0 is the one the game most likely uses."""
    if str(setting).lower() == "off":
        return {"mode": "fallback", "reason": "Turned off in Settings", "gpu": "", "vendor": "", "mesh_tier": 0,
                "shader_model": "-", "uma": None, "others": []}
    if not gpus:
        return {"mode": "fallback", "reason": "GPU could not be checked (Windows with Direct3D 12 is needed)",
                "gpu": "", "vendor": "", "mesh_tier": 0, "shader_model": "-", "uma": None, "others": []}
    main = gpus[0]
    others = [g["name"] for g in gpus[1:] if supports_mesh(g)]
    out = {"gpu": main["name"], "vendor": main["vendor"], "mesh_tier": main.get("mesh_tier", 0),
           "shader_model": shader_model_text(main.get("shader_model", 0)), "uma": main.get("uma"),
           "others": others}
    if supports_mesh(main):
        out.update(mode="mesh", reason="")
    elif not main.get("d3d12"):
        out.update(mode="fallback", reason="This GPU has no Direct3D 12 driver")
    elif main.get("shader_model", 0) < MIN_SHADER_MODEL:
        out.update(mode="fallback", reason="Driver is older than Shader Model 6.5 (update the GPU driver)")
    else:
        out.update(mode="fallback", reason="This GPU has no mesh shader hardware")
    if out["mode"] == "fallback" and others:
        out["reason"] += f". Another GPU supports it: {others[0]} (Windows Settings > Graphics)"
    return out


# ----------------------------------------------------------------------------
# Launcher-side manager
# ----------------------------------------------------------------------------
class MeshSupport:
    """Probe cache + handshake files + the Settings text. `app_dir` = launcher data folder."""

    def __init__(self, cfg, app_dir):
        self.cfg = cfg
        self.app_dir = Path(app_dir)
        self.cache_file = self.app_dir / "gpu_probe.json"
        self.guard_file = self.app_dir / "gpu_probe.running"
        self.fail_file = self.app_dir / "mesh_failures.json"
        self._gpus = None

    # -- GPU probe, cached; a crash inside the probe is remembered so it is never tried again --
    def gpus(self, force=False):
        if self._gpus is not None and not force:
            return self._gpus
        cached = self._load(self.cache_file)
        if cached and not force and time.time() - cached.get("time", 0) < PROBE_MAX_AGE \
                and cached.get("system") == platform.node():
            self._gpus = cached.get("gpus", [])
            return self._gpus
        gpus = []
        if self.guard_file.exists() and not force:             # the previous probe never finished
            self._gpus = []
            return self._gpus
        try:
            self.app_dir.mkdir(parents=True, exist_ok=True)
            self.guard_file.write_text(str(time.time()))
            try:
                gpus = probe_gpus()
            finally:
                self.guard_file.unlink(missing_ok=True)
        except Exception:                                      # noqa: BLE001 - an unknown GPU is just "fallback"
            gpus = []
        self._gpus = gpus
        self._save(self.cache_file, {"time": time.time(), "system": platform.node(), "gpus": gpus})
        return gpus

    def failures(self):
        return int(self._load(self.fail_file).get("count", 0))

    def status(self, force=False):
        out = decide(self.gpus(force), self.cfg.get("mesh_shader", "Auto"))
        if out["mode"] == "mesh" and self.failures() >= FAIL_LIMIT:
            out.update(mode="fallback", reason=f"Switched off after {FAIL_LIMIT} failed runs "
                                               "(Settings > Mesh Shader > Check GPU to try again)")
        return out

    def recheck(self):
        """Settings button: forget the cache and the failure counter, probe again."""
        self.fail_file.unlink(missing_ok=True)
        self.guard_file.unlink(missing_ok=True)
        return self.status(force=True)

    def describe(self):
        st = self.status()
        if st["mode"] == "mesh":
            tail = f" ({st['vendor']}, Shader Model {st['shader_model']})"
            return f"Mesh shader: supported on {st['gpu']}{tail}"
        gpu = f"{st['gpu']}: " if st["gpu"] else ""
        return f"Mesh shader: not used - {gpu}{st['reason']}"

    # -- handshake with the mod --
    @staticmethod
    def link_dir(inst_dir):
        return Path(inst_dir) / "supersonic"

    def write_request(self, inst_dir):
        """Tell the mod what the launcher found. Returns the status dict."""
        st = self.status()
        folder = self.link_dir(inst_dir)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "mesh_state.json").unlink(missing_ok=True)   # a state file belongs to exactly one run
        self._save(folder / "mesh_request.json", {"version": 1, "mode": st["mode"], "gpu": st["gpu"],
                                                  "vendor": st["vendor"], "mesh_tier": st["mesh_tier"],
                                                  "shader_model": st["shader_model"], "uma": st["uma"],
                                                  "reason": st["reason"], "time": time.time()})
        return st

    def jvm_args(self, inst_dir):
        folder = self.link_dir(inst_dir)
        return [f"-Dsupersonic.mesh.request={folder / 'mesh_request.json'}",
                f"-Dsupersonic.mesh.state={folder / 'mesh_state.json'}"]

    def finish(self, inst_dir, started_mesh):
        """After the game exited: read the mod's answer and count failures. -> short text for the log or ''."""
        state = self._load(self.link_dir(inst_dir) / "mesh_state.json")
        if not started_mesh:
            return ""
        word = str(state.get("state", ""))
        if word == "active":
            self.fail_file.unlink(missing_ok=True)
            return "Mesh shader mod: GPU test render passed"
        if word == "failed":
            count = self.failures() + 1
            self._save(self.fail_file, {"count": count, "reason": state.get("reason", ""), "time": time.time()})
            return f"Mesh shader mod failed ({state.get('reason', 'unknown reason')}) - normal renderer is used next time"
        return ""                                              # no answer (old mod / game closed early): no verdict

    @staticmethod
    def _load(path):
        try:
            data = json.loads(Path(path).read_text("utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _save(path, data):
        try:
            Path(path).parent.mkdir(parents=True, exist_ok=True)
            tmp = Path(str(path) + ".tmp")
            tmp.write_text(json.dumps(data, indent=1), "utf-8")
            os.replace(tmp, path)
        except OSError:
            pass


# ----------------------------------------------------------------------------
# The mod jar
# ----------------------------------------------------------------------------
class MeshMod:
    """Installs / keeps the Supersonic Mesh mod in Fabric/Quilt instances (Minecraft 1.21+).

    - downloaded once into the cache, then copied (offline start-ups keep working)
    - only installed when the GPU supports mesh shaders and Settings allow it; on unsupported GPUs the jar is
      removed again, so an unsupported PC never loads it
    - the file is hidden from the Manage window (see is_mesh_jar) and cannot be toggled there
    """

    def __init__(self, cfg, cache_dir, download):
        self.cfg = cfg
        self.cache = Path(cache_dir) / "meshmod"
        self.download = download

    @property
    def url(self):
        return str(self.cfg.get("mesh_mod_url") or "").strip()

    @staticmethod
    def supported(inst):
        parts = str(inst.mc).split(".")
        try:
            new_enough = (int(parts[0]), int(parts[1]) if len(parts) > 1 else 0) >= (1, 21)
        except ValueError:
            return False
        return new_enough and inst.loader in MESH_LOADERS

    @staticmethod
    def _valid(path):
        try:
            with zipfile.ZipFile(path) as z:
                return "fabric.mod.json" in z.namelist()
        except (OSError, zipfile.BadZipFile):
            return False

    def cached_jar(self, status=lambda s: None):
        name = self.url.rsplit("/", 1)[-1].split("?")[0]
        if not self.url or not name.endswith(".jar"):
            return None
        cached = self.cache / name
        if cached.is_file() and self._valid(cached):
            return cached
        status("Downloading the Supersonic Mesh mod...")
        try:
            self.download(self.url, cached)
        except Exception:                                      # noqa: BLE001 - offline / not published yet
            cached.unlink(missing_ok=True)
            return None
        if not self._valid(cached):
            cached.unlink(missing_ok=True)
            return None
        return cached

    def installed(self, inst):
        return sorted(inst.mods_dir.glob(MESH_PREFIX + "*.jar")) if inst.mods_dir.is_dir() else []

    def ensure(self, inst, wanted, status=lambda s: None):
        """wanted = the GPU can do mesh shaders and Settings say yes.
        -> 'installed' | 'present' | 'removed' | 'skipped' (never raises for network problems)."""
        have = self.installed(inst)
        if not wanted or not self.supported(inst):
            for jar in have:                                   # never keep it where it cannot work
                jar.unlink(missing_ok=True)
            disabled = inst.dir / "mods_disabled"
            for jar in (sorted(disabled.glob(MESH_PREFIX + "*.jar")) if disabled.is_dir() else []):
                jar.unlink(missing_ok=True)
            return "removed" if have else "skipped"
        if have:
            return "present"
        jar = self.cached_jar(status)
        if not jar:
            return "skipped"
        inst.mods_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(jar, inst.mods_dir / jar.name)
        return "installed"
