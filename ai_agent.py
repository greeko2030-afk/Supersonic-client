"""SS Agent - AI crash assistant for Supersonic Client.

UI independent (no tkinter) so it can be tested without a display.

  AIClient   OpenRouter + Gemini: model list, automatic model choice, token limit, chat call with fallback
  SSAgent    builds the context (instance, mods, logs), keeps the chat history, parses the reply
  helpers    parse_reply / plan_files / apply_files / describe  (shader packs, data packs, resource packs, configs)

The AI never touches the disk by itself. It can only PROPOSE files and actions in fenced blocks; the launcher
shows the list to the user and applies it after a confirmation.
"""
import json
import os
import platform
import posixpath
import re
import shutil
import threading
import time
from pathlib import Path

import backend as B

OPENROUTER, GEMINI = "OpenRouter", "Gemini"
PROVIDERS = (OPENROUTER, GEMINI)
TOKEN_CHOICES = [512, 1024, 2048, 4096, 8192, 16384, 32768]
OR_URL = "https://openrouter.ai/api/v1"
GEM_URL = "https://generativelanguage.googleapis.com/v1beta"
MODEL_TTL = 3600
HISTORY_MESSAGES = 10               # chat turns sent back to the model
LOG_BUDGET = 14000                  # characters of logs attached to one question


class AIError(Exception):
    def __init__(self, message, status=None, fatal=False):
        super().__init__(message)
        self.status, self.fatal = status, fatal


# ----------------------------------------------------------------------------
# Provider client
# ----------------------------------------------------------------------------
class AIClient:
    def __init__(self, cfg):
        self.cfg = cfg
        self._models, self._good = {}, {}
        self._lock = threading.Lock()

    # -- settings --
    @property
    def provider(self):
        p = self.cfg.get("ai_provider")
        return p if p in PROVIDERS else OPENROUTER

    def key(self, provider=None):
        provider = provider or self.provider
        name = "ai_openrouter_key" if provider == OPENROUTER else "ai_gemini_key"
        env = "OPENROUTER_API_KEY" if provider == OPENROUTER else "GEMINI_API_KEY"
        return (self.cfg.get(name) or os.environ.get(env, "")).strip()

    def ready(self):
        return bool(self.key())

    def max_tokens(self):
        try:
            return max(64, min(int(self.cfg.get("ai_max_tokens", 2048)), 65536))
        except (TypeError, ValueError):
            return 2048

    def model_setting(self):
        m = str(self.cfg.get("ai_model") or "Auto").strip()
        return "Auto" if not m or m.lower() == "auto" else m

    # -- model list --
    def models(self, provider=None, refresh=False):
        """[{id, name, ctx, free}] for the provider. OpenRouter needs no key; Gemini does."""
        provider = provider or self.provider
        with self._lock:
            hit = self._models.get(provider)
            if hit and not refresh and time.time() - hit[0] < MODEL_TTL:
                return hit[1]
        items = self._list_openrouter() if provider == OPENROUTER else self._list_gemini()
        with self._lock:
            self._models[provider] = (time.time(), items)
        return items

    def _list_openrouter(self):
        try:
            r = B.http_get(f"{OR_URL}/models", timeout=20)
            r.raise_for_status()
            data = r.json().get("data", [])
        except Exception as exc:                                        # noqa: BLE001
            raise AIError(f"Could not load the OpenRouter model list: {exc}")
        out = []
        for m in data:
            arch = m.get("architecture") or {}
            outputs = arch.get("output_modalities")
            if outputs and list(outputs) != ["text"]:
                continue                                                # image / audio generators
            pricing = m.get("pricing") or {}
            try:
                free = float(pricing.get("prompt", 1)) == 0 and float(pricing.get("completion", 1)) == 0
            except (TypeError, ValueError):
                free = False
            out.append({"id": m["id"], "name": m.get("name") or m["id"],
                        "ctx": int(m.get("context_length") or 0), "free": free or m["id"].endswith(":free")})
        return out

    def _list_gemini(self):
        key = self.key(GEMINI)
        if not key:
            raise AIError("Add your Gemini API key first (Settings -> SS Agent).")
        out, token = [], ""
        for _ in range(6):
            try:
                r = B.http_get(f"{GEM_URL}/models", params={"pageSize": 200, "pageToken": token},
                               headers={"x-goog-api-key": key}, timeout=20)
            except Exception as exc:                                    # noqa: BLE001
                raise AIError(f"Could not load the Gemini model list: {exc}")
            if r.status_code >= 400:
                raise AIError(_error_text(r), r.status_code, fatal=r.status_code in (400, 401, 403))
            data = r.json()
            for m in data.get("models", []):
                if "generateContent" not in m.get("supportedGenerationMethods", []):
                    continue
                mid = m["name"].split("/", 1)[-1]
                out.append({"id": mid, "name": m.get("displayName") or mid,
                            "ctx": int(m.get("inputTokenLimit") or 0), "free": False})
            token = data.get("nextPageToken", "")
            if not token:
                break
        return out

    # -- automatic model choice --
    GEMINI_SKIP = ("embed", "image", "tts", "audio", "live", "robotics", "computer", "aqa", "imagen", "veo",
                   "learnlm", "gemma", "native", "vision")
    OR_FAMILIES = ("gemini", "gpt-oss", "deepseek", "qwen", "llama-3.3", "llama-3.1", "glm", "kimi", "mistral",
                   "nemotron", "minimax", "claude", "gpt-")

    @classmethod
    def _gemini_key(cls, m):
        low = m["id"].lower()
        ver = re.match(r"gemini-(\d+(?:\.\d+)?)", low)
        if not ver or any(w in low for w in cls.GEMINI_SKIP):
            return None
        stable = not re.search(r"preview|exp|\d{2}-\d{2}|thinking", low)
        tier = 0 if "lite" in low else 2 if "flash" in low else 1 if "pro" in low else 0
        return (stable, float(ver.group(1)), tier)

    @classmethod
    def _openrouter_key(cls, m):
        low = m["id"].lower()
        size = re.search(r"(?<![\w.])(\d+(?:\.\d+)?)b(?![a-z])", low)
        big = size is None or float(size.group(1)) >= 20
        family = any(f in low for f in cls.OR_FAMILIES)
        return (big, family, min(m["ctx"], 262144))

    def auto_chain(self, provider=None, models=None):
        """Ordered list of model ids to try for 'Auto'."""
        provider = provider or self.provider
        models = models if models is not None else self.models(provider)
        if provider == GEMINI:
            ranked = sorted(((self._gemini_key(m), m["id"]) for m in models if self._gemini_key(m)), reverse=True)
            chain = [mid for _, mid in ranked][:4]
        else:
            free = [m for m in models if m["free"]]
            chain = [m["id"] for m in sorted(free, key=self._openrouter_key, reverse=True)][:4]
            if not chain:
                chain = ["openrouter/auto"]
        good = self._good.get(provider)
        if good and good in chain:
            chain.remove(good)
            chain.insert(0, good)
        if not chain:
            raise AIError("No usable chat model found for this key. Pick a model manually in Settings.")
        return chain

    def current_model_text(self):
        m = self.model_setting()
        if m != "Auto":
            return m
        good = self._good.get(self.provider)
        return f"Auto ({good})" if good else "Auto"

    # -- chat --
    def chat(self, messages, model=None, max_tokens=None):
        """messages = [{'role': 'system'|'user'|'assistant', 'content': str}]. Returns (text, model_id)."""
        provider, key = self.provider, self.key()
        if not key:
            raise AIError(f"No {provider} API key. Open Settings -> SS Agent and add it.", fatal=True)
        want = model or self.model_setting()
        chain = [want] if want != "Auto" else self.auto_chain(provider)
        max_tokens = max_tokens or self.max_tokens()
        last = None
        for mid in chain:
            try:
                text = (self._call_openrouter if provider == OPENROUTER else self._call_gemini)(
                    key, mid, messages, max_tokens)
            except AIError as exc:
                last = exc
                if exc.fatal:
                    raise
                continue
            self._good[provider] = mid
            return text, mid
        raise last or AIError("The model did not answer.")

    def _call_openrouter(self, key, mid, messages, max_tokens):
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                   "HTTP-Referer": "https://github.com/greeko2030-afk/Supersonic-Client", "X-Title": "Supersonic Client"}
        body = {"model": mid, "messages": messages, "max_tokens": max_tokens}
        try:
            r = B.SESSION.post(f"{OR_URL}/chat/completions", headers=headers, json=body, timeout=(10, 150))
        except Exception as exc:                                        # noqa: BLE001
            raise AIError(f"Network error: {exc}")
        data = _json(r)
        if r.status_code >= 400 or (data.get("error") and not data.get("choices")):
            raise AIError(f"{mid}: {_error_text(r, data)}", r.status_code, fatal=r.status_code == 401)
        choice = (data.get("choices") or [{}])[0]
        content = (choice.get("message") or {}).get("content")
        if isinstance(content, list):
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        content = (content or "").strip()
        if not content:
            raise AIError(f"{mid} returned an empty answer (token limit too low for a reasoning model?)")
        if choice.get("finish_reason") == "length":
            content += CUT_NOTE
        return content

    def _call_gemini(self, key, mid, messages, max_tokens):
        system = "\n\n".join(m["content"] for m in messages if m["role"] == "system")
        contents = [{"role": "model" if m["role"] == "assistant" else "user", "parts": [{"text": m["content"]}]}
                    for m in messages if m["role"] != "system"]
        body = {"contents": contents, "generationConfig": {"maxOutputTokens": max_tokens, "temperature": 0.4}}
        if system:
            body["systemInstruction"] = {"parts": [{"text": system}]}
        try:
            r = B.SESSION.post(f"{GEM_URL}/models/{mid}:generateContent", headers={
                "x-goog-api-key": key, "Content-Type": "application/json"}, json=body, timeout=(10, 150))
        except Exception as exc:                                        # noqa: BLE001
            raise AIError(f"Network error: {exc}")
        data = _json(r)
        if r.status_code >= 400:
            text = _error_text(r, data)
            raise AIError(f"{mid}: {text}", r.status_code,
                          fatal=r.status_code == 401 or "api key not valid" in text.lower())
        cand = (data.get("candidates") or [{}])[0]
        parts = (cand.get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
        reason = cand.get("finishReason", "")
        if not text:
            block = (data.get("promptFeedback") or {}).get("blockReason")
            if block:
                raise AIError(f"{mid}: request blocked ({block})")
            if reason == "MAX_TOKENS":
                raise AIError(f"{mid}: token limit too low - thinking models need more. Raise it in Settings.")
            raise AIError(f"{mid} returned an empty answer ({reason or 'no reason'})")
        if reason == "MAX_TOKENS":
            text += CUT_NOTE
        return text


CUT_NOTE = "\n\n[Answer cut off - raise the Token Limit in Settings -> SS Agent]"


def _json(r):
    try:
        data = r.json()
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


def _error_text(r, data=None):
    data = data if data is not None else _json(r)
    err = data.get("error")
    if isinstance(err, dict):
        msg = err.get("message") or json.dumps(err)[:200]
        raw = (err.get("metadata") or {}).get("raw")
        if raw and isinstance(raw, str):
            msg += f" ({raw[:120]})"
    else:
        msg = str(err or r.text[:200] or f"HTTP {r.status_code}")
    hints = {401: "invalid API key", 402: "no credits on this key", 429: "rate limit / quota reached",
             404: "model not found"}
    hint = hints.get(r.status_code)
    return f"{msg} [{hint}]" if hint and hint not in msg.lower() else msg


# ----------------------------------------------------------------------------
# Logs: only the useful parts, with the Windows user name removed
# ----------------------------------------------------------------------------
def redact(text):
    text = re.sub(r"([A-Za-z]:[\\/]+Users[\\/]+)[^\\/\s\"']+", r"\1<user>", text)
    return re.sub(r"(/home/|/Users/)[^/\s\"']+", r"\1<user>", text)


def collect_logs(inst, budget=LOG_BUDGET):
    """Crash report head + error lines of latest.log + launcher output tail, trimmed to `budget` characters."""
    parts = []
    crash_dir = inst.dir / "crash-reports"
    if crash_dir.is_dir():
        reports = sorted(crash_dir.glob("*.txt"), key=lambda p: p.stat().st_mtime)
        if reports:
            text = reports[-1].read_text("utf-8", "ignore")
            parts.append((f"crash report {reports[-1].name}", text[:int(budget * 0.45)]))
    latest = inst.dir / "logs" / "latest.log"
    if latest.exists():
        lines = latest.read_text("utf-8", "ignore").splitlines()
        hot = [ln for ln in lines if re.search(r"ERROR|FATAL|Exception|Caused by|Failed|Mixin|\sat [\w.$]+\(", ln)]
        picked = (hot[-80:] if hot else lines[-60:])
        parts.append(("latest.log (error lines)", "\n".join(picked)[-int(budget * 0.35):]))
    out = inst.dir / "launcher_output.log"
    if out.exists():
        parts.append(("launcher_output.log (tail)", "\n".join(out.read_text("utf-8", "ignore").splitlines()[-30:])[-int(budget * 0.2):]))
    text = "\n\n".join(f"--- {title} ---\n{body}" for title, body in parts if body.strip())
    return redact(text[:budget])


def list_mods(inst, limit=160):
    names = []
    for folder, tag in ((inst.mods_dir, ""), (inst.dir / "mods_disabled", " [DISABLED]")):
        if folder.is_dir():
            names += [p.name + tag for p in sorted(folder.glob("*.jar"))]
    shown = names[:limit]
    return shown, len(names) - len(shown)


def list_worlds(inst):
    saves = inst.dir / "saves"
    if not saves.is_dir():
        return []
    worlds = [p for p in saves.iterdir() if (p / "level.dat").exists()]
    return [p.name for p in sorted(worlds, key=lambda p: p.stat().st_mtime, reverse=True)]


# ----------------------------------------------------------------------------
# Prompt
# ----------------------------------------------------------------------------
PACK_FORMATS = ("1.21/1.21.1: resource pack_format 34, data pack_format 48; 1.21.2-1.21.3: 42 / 57; 1.21.4: 46 / 61; "
                "1.21.5: 55 / 71; 1.21.6: 63 / 80; 1.21.7-1.21.8: 64 / 81. For other versions use the closest value "
                "and tell the user to verify it.")

SYSTEM_PROMPT = """You are SS Agent, the AI crash assistant inside the Minecraft launcher "Supersonic Client".
Help the player fix crashes and launch problems, tune performance, and create shaders, data packs and resource packs.
Be concrete and short. Reply in the language the user writes in (Bengali, Banglish, English ...). Code, file names and
config keys stay in English. Never invent mod names, log lines or file contents you were not shown; say what extra
information you need instead.

When you can fix something, you may PROPOSE changes. The launcher shows them to the user, who must confirm.
Use exactly these fenced blocks:

1) Create or overwrite files (shader packs, data packs, resource packs, configs). First line = ```file <relative path>
   Allowed roots: shaderpacks/<PackName>/..., resourcepacks/<PackName>/..., datapacks/<PackName>/... (saved into the
   newest world), config/<file>. Only text files (.fsh .vsh .gsh .glsl .inc .properties .json .mcmeta .mcfunction
   .txt .toml .cfg). No binary files, no zips. Always include pack.mcmeta for resource/data packs.
   Example:
   ```file datapacks/NoCreeperGrief/data/minecraft/gamerules/x.mcfunction
   gamerule mobGriefing false
   ```
2) Launcher actions, one per line:
   ```action
   disable_mod <exact jar file name>
   enable_mod <exact jar file name>
   remove_mod <exact jar file name>
   install_mod <modrinth slug>
   install_shader <modrinth slug>
   install_resourcepack <modrinth slug>
   set_ram <megabytes>
   ```
Rules: only touch mods that appear in the mod list below; explain WHY before each proposal; prefer the smallest fix
(disable the one mod that crashes); never propose disabling fabric-api/fabricloader/forge itself; shader packs must
target OpenGL GLSL (#version 330 compatibility or 120 for OptiFine/Iris style packs) and keep every file short and
complete; if you cannot be sure, ask a question instead of proposing.
""" + "Pack formats: " + PACK_FORMATS

LOG_WORDS = re.compile(r"crash|error|log|fix|launch|start|open|work|freez|hang|black|exception|mixin|why|keno|"
                       r"problem|bug|stuck|close|exit|\bfps\b|lag", re.I)


class SSAgent:
    def __init__(self, cfg, local_agent=None):
        self.cfg, self.local = cfg, local_agent
        self.ai = AIClient(cfg)
        self.history = []
        self._sysinfo = None

    def reset(self):
        self.history.clear()

    def _system_info(self):
        if self._sysinfo is None:
            try:
                self._sysinfo = B.system_info()
            except Exception:                                           # noqa: BLE001
                self._sysinfo = {"OS": platform.platform(), "CPU": "?", "RAM": f"{B.total_ram_gb():.1f} GB", "GPU": "?"}
        return self._sysinfo

    def context(self, inst, logs=""):
        info = self._system_info()
        mods, extra = list_mods(inst)
        loader_ver = f" {inst.loader_version}" if inst.loader_version else ""
        lines = [f"Instance: {inst.name} - Minecraft {inst.mc} - {inst.loader}{loader_ver}",
                 f"PC: {info.get('OS')} | CPU {info.get('CPU')} | RAM {info.get('RAM')} | GPU {info.get('GPU')}",
                 f"Launcher: RAM allocation {self.cfg.get('ram_mb')} MB, OpenGL->D3D12 translation mode "
                 f"{self.cfg.get('translation_mode')}, Java setting {self.cfg.get('java_version')}",
                 f"Worlds: {', '.join(list_worlds(inst)[:8]) or 'none'}",
                 f"Mods ({len(mods) + extra}): " + (", ".join(mods) + (f" ... +{extra} more" if extra else "")
                                                   if mods else "none")]
        if logs:
            lines.append("\nLatest logs from this instance:\n" + logs)
        return "\n".join(lines)

    def wants_logs(self, message):
        return bool(LOG_WORDS.search(message))

    def ask(self, message, inst, force_logs=False):
        """Returns {'text', 'files', 'actions', 'model', 'offline'}. Raises AIError when the call fails."""
        if not self.ai.ready():
            text, action = self.local.respond(message) if self.local else ("", None)
            hint = ("\n\n(Offline mode. For the full AI add an OpenRouter or Gemini API key in "
                    "Settings -> SS Agent.)")
            return {"text": text + hint, "files": [], "actions": [], "model": "", "offline": True,
                    "local_action": action}
        logs = ""
        if self.cfg.get("ai_send_logs", True) and (force_logs or self.wants_logs(message)):
            try:
                logs = collect_logs(inst)
            except OSError:
                logs = ""
        prompt = message if not force_logs else (message or "Analyze the latest crash / error of this instance and "
                                                 "tell me the cause and the fix.")
        messages = [{"role": "system", "content": SYSTEM_PROMPT + "\n\n" + self.context(inst, logs)}]
        messages += self.history[-HISTORY_MESSAGES:] + [{"role": "user", "content": prompt}]
        text, model = self.ai.chat(messages)
        self.history += [{"role": "user", "content": prompt}, {"role": "assistant", "content": text}]
        self.history = self.history[-HISTORY_MESSAGES * 2:]
        shown, files, actions = parse_reply(text)
        return {"text": shown, "files": files, "actions": actions, "model": model, "offline": False,
                "local_action": None}


# ----------------------------------------------------------------------------
# Reply parsing and applying
# ----------------------------------------------------------------------------
FILE_RE = re.compile(r"```file[ \t]+([^\n`]+?)[ \t]*\r?\n(.*?)\r?\n?```", re.S)
ACTION_RE = re.compile(r"```action[ \t]*\r?\n(.*?)```", re.S)
ACTION_NAMES = {"disable_mod", "enable_mod", "remove_mod", "install_mod", "install_shader",
                "install_resourcepack", "set_ram"}


def parse_reply(text):
    """-> (text for the chat with blocks summarised, [(path, content)], [(action, argument)])"""
    files = [(m.group(1).strip().strip("`"), m.group(2)) for m in FILE_RE.finditer(text)]
    actions = []
    for m in ACTION_RE.finditer(text):
        for line in m.group(1).splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            name, _, arg = line.partition(" ")
            if name.lower() in ACTION_NAMES and arg.strip():
                actions.append((name.lower(), arg.strip()))
    shown = FILE_RE.sub(lambda m: f"[file: {m.group(1).strip()} - {len(m.group(2).splitlines())} lines]", text)
    shown = ACTION_RE.sub(lambda m: "[actions: " + "; ".join(
        ln.strip() for ln in m.group(1).splitlines() if ln.strip() and not ln.strip().startswith("#")) + "]", shown)
    return shown.strip(), files, actions


ALLOWED_ROOTS = ("shaderpacks", "resourcepacks", "datapacks", "config")
TEXT_EXT = {".fsh", ".vsh", ".gsh", ".csh", ".glsl", ".inc", ".h", ".properties", ".json", ".json5", ".mcmeta",
            ".mcfunction", ".txt", ".md", ".lang", ".toml", ".cfg", ".snbt"}
CONFIG_EXT = {".json", ".json5", ".toml", ".cfg", ".properties", ".txt"}
MAX_FILE_BYTES, MAX_FILES = 262144, 80


def plan_files(inst, files, world=None):
    """Validate proposed files. Returns [{rel, dest, size, exists, error}] - dest is None when rejected."""
    worlds = list_worlds(inst)
    world = world or (worlds[0] if worlds else None)
    plans = []
    for n, (path, content) in enumerate(files):
        plan = {"rel": path, "dest": None, "size": len(content.encode("utf-8")), "exists": False, "error": ""}
        plans.append(plan)
        norm = posixpath.normpath(path.replace("\\", "/").strip())
        parts = norm.split("/")
        if n >= MAX_FILES:
            plan["error"] = f"too many files (max {MAX_FILES})"
        elif norm.startswith("/") or ":" in norm or any(p in ("", ".", "..") or p.startswith(".") for p in parts):
            plan["error"] = "unsafe path"
        elif parts[0] not in ALLOWED_ROOTS or len(parts) < 2:
            plan["error"] = f"must start with {', '.join(r + '/' for r in ALLOWED_ROOTS)}"
        elif Path(norm).suffix.lower() not in (CONFIG_EXT if parts[0] == "config" else TEXT_EXT):
            plan["error"] = f"file type '{Path(norm).suffix or 'none'}' is not allowed"
        elif plan["size"] > MAX_FILE_BYTES:
            plan["error"] = "file too large"
        elif parts[0] == "datapacks" and not world:
            plan["error"] = "no world yet - create a world first"
        else:
            base = inst.dir / "saves" / world / "datapacks" if parts[0] == "datapacks" else inst.dir / parts[0]
            dest = base.joinpath(*parts[1:])
            try:
                dest.resolve().relative_to(inst.dir.resolve())
            except ValueError:
                plan["error"] = "path leaves the instance folder"
                continue
            plan["dest"], plan["exists"] = dest, dest.exists()
    return plans


def apply_files(inst, plans, files):
    """Write the accepted plans. Existing files are copied to <instance>/ss_agent_backups/<time>/ first."""
    content = dict(files)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    written = []
    for plan in plans:
        if not plan["dest"]:
            continue
        dest = plan["dest"]
        if dest.exists():
            backup = inst.dir / "ss_agent_backups" / stamp / dest.relative_to(inst.dir)
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(dest, backup)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(content[plan["rel"]], "utf-8", newline="\n")
        written.append(dest.relative_to(inst.dir).as_posix())
    return written


def describe(plans, actions):
    """Human readable list for the confirmation dialog."""
    lines = []
    for p in plans:
        if p["dest"]:
            lines.append(f"{'OVERWRITE' if p['exists'] else 'CREATE'}  {p['rel']}  ({p['size']} bytes)")
        else:
            lines.append(f"SKIPPED  {p['rel']}  - {p['error']}")
    lines += [f"{name}  {arg}" for name, arg in actions]
    return lines
