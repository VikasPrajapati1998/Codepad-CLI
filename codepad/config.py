"""Settings: built-in defaults < user (~/.codepad/settings.json, models.yaml) < project (.codepad/settings.json) < command line."""
import contextlib
import hashlib
import json
import os
import re
from pathlib import Path

from .extensions import own_name
from .model_file import MODEL_FILE, read_models, write_models
from .util import HOME, ToolError, clip, load_json, save_json, slug, update_json, visible

DEFAULTS = {
    # Tiers, like Haiku / Sonnet / Opus. A name without a provider means Ollama.
    "models": {"small": "granite4.2:3b", "medium": "nemotron-3.5-bolt:e2b", "large": "nemotron-3.5-bolt:e4b",
               "embed": "embeddinggemma-2:740m"},
    "model": "auto",                  # auto, small, medium, large, or one fixed model
    "router": "hybrid",               # hybrid: rules, then the small model if unsure; rules; off (= medium)
    "context": 16384,                 # one number, or {"small": .., "medium": .., "large": ..}
    "maxOutput": 8192,
    "effort": "auto",                 # auto, off, low, medium, high, xhigh, max
    "permissionMode": "default",      # default, acceptEdits, plan, dontAsk, bypassPermissions
    "permissions": {"allow": [], "ask": [], "deny": []},
    "hooks": {},
    "providers": {},                  # extra or changed providers, see README
    "ollamaHost": "",
    "allowCloud": False,              # allow Ollama ":cloud" models, which send data off this computer
    "keepAlive": "10m",
    "maxParallel": 2,
    "maxSteps": 50,
    "commandTimeout": 120,
    "additionalDirectories": [],
    "disabledMcp": [],
    "disabledTools": [],
    "outputStyle": "default",
    "statusLine": "",
    "verbose": False,
    "autoCompact": 75,                # percent of the context
    "autoMemory": True,               # keep notes about each project in its .codepad folder
    "options": {},                    # extra Ollama options, e.g. {"temperature": 0.2}
}
# A project folder can come from anyone, so it may not redirect requests or weaken protection.
USER_ONLY = {"providers", "ollamaHost", "allowCloud", "statusLine", "additionalDirectories", "autoMemory"}
TIERS = ("small", "medium", "large")
ALIASES = {"haiku": "small", "sonnet": "medium", "opus": "large"}
MODES = ("default", "acceptEdits", "plan", "dontAsk", "bypassPermissions")
TRUST_FILE = HOME / "trusted.json"


def check_value(key, value):
    """Return the value in the right type, or raise ToolError."""
    if key not in DEFAULTS:
        raise ToolError(f"Unknown setting '{key}'. Settings: {', '.join(sorted(DEFAULTS))}")
    default = DEFAULTS[key]
    if key == "context":
        sizes = value.values() if isinstance(value, dict) else [value]
        if not all(isinstance(v, int) and not isinstance(v, bool) and v >= 2048 for v in sizes):
            raise ToolError("context must be a number of at least 2048 (or one per tier)")
        return value
    if isinstance(default, bool) != isinstance(value, bool) or not isinstance(value, type(default)):
        raise ToolError(f"{key} must be a {type(default).__name__}, like {json.dumps(default)}")
    choices = {"router": ("hybrid", "rules", "off"), "permissionMode": MODES,
               "effort": ("auto", "off", "low", "medium", "high", "xhigh", "max")}.get(key)
    if choices and value not in choices:
        raise ToolError(f"{key} must be one of: {', '.join(choices)}")
    if key in ("maxParallel", "maxSteps", "commandTimeout", "maxOutput") and value < 1:
        raise ToolError(f"{key} must be at least 1")
    if key == "models" and not all(isinstance(v, str) for v in value.values()):
        raise ToolError("models must give a model name for each tier")
    if isinstance(default, list) and not all(isinstance(v, str) for v in value):
        raise ToolError(f"{key} must be a list of names")
    if key == "autoCompact" and not 20 <= value <= 95:
        raise ToolError("autoCompact must be between 20 and 95")
    return value


class Config:
    def __init__(self, root, ui, overrides=None, bare=False):
        self.root, self.ui, self.overrides, self.bare = Path(root), ui, overrides or {}, bare
        self.trusted = False
        self.mark = ""                     # what the project's files looked like when they were trusted
        self.for_now = False
        self.linked = None                 # a link in .codepad that leads out of it
        self.project_values = {}
        self.changed_since = False
        self.values = {}
        self.sources = []

    @property
    def project_dir(self):
        return self.root / ".codepad"

    @property
    def data_dir(self):
        """Private per-project data. Not in the project, so a repository can't bring its own."""
        return HOME / "projects" / slug(self.root)

    @property
    def has_own_folder(self):
        """Whether .codepad here belongs to the project. In the user's home folder it is Codepad-CLI's own."""
        return self.project_dir.is_dir() and self.project_dir.resolve() != HOME.resolve()

    def project_files(self):
        """Everything that can run or change settings. Compiled Python counts too: it can differ from its source."""
        self.linked = None
        out = [p for p in (self.root / ".mcp.json",) if p.is_file()]
        if self.has_own_folder:
            top = os.path.normcase(os.path.realpath(self.project_dir))
            for base, dirs, names in os.walk(self.project_dir):
                dirs.sort()
                for d in dirs:
                    real = os.path.normcase(os.path.realpath(os.path.join(base, d)))
                    if real == os.path.normcase(os.path.join(os.path.realpath(base), d)):
                        continue
                    out.append(Path(base) / d)                     # a link (or a junction on Windows)
                    if not real.startswith(top + os.sep):
                        self.linked = Path(base) / d
                out += [Path(base) / n for n in sorted(names)]
        return out

    def fingerprint(self, files):
        h = hashlib.sha256()
        for p in files:
            h.update(p.relative_to(self.root).as_posix().encode() + b"\0")
            one = hashlib.sha256()
            try:
                if p.is_dir():
                    one.update(b"link " + os.path.realpath(p).encode("utf-8", "replace"))
                elif p.is_file():                        # not a pipe or a device, which may never end
                    with open(p, "rb") as f:
                        for block in iter(lambda: f.read(1 << 20), b""):
                            one.update(block)
            except OSError:
                one.update(b"?")
            h.update(one.digest())
        return h.hexdigest() if files else ""

    def current(self):
        """Whether the project's files are still the ones that were trusted."""
        if not self.trusted or self.bare:
            return False
        files = self.project_files()
        same = not self.linked and self.fingerprint(files) == self.mark
        if not same and not self.changed_since:
            self.ui.warn("This folder's Codepad-CLI files changed. The new ones are not used until you check them: "
                         "/reload-skills")
        self.changed_since = not same
        return same

    def check_trust(self, force=False):
        """Project tools, hooks, commands and MCP servers can run programs: ask before using them."""
        files = [] if self.bare else self.project_files()
        self.project_values, self.changed_since, self.trusted = {}, False, False
        if files and self.linked:
            self.ui.warn(f"{visible(self.linked)} is a link that leads out of .codepad, so what it holds could change "
                         "without notice. This folder's settings, tools, commands and MCP servers were not loaded.")
            return
        key, mark = os.path.normcase(str(self.root)), self.fingerprint(files)
        self.mark = mark
        if not files:
            self.trusted, self.for_now = True, False
            return
        known = load_json(TRUST_FILE, {}, self.ui.warn)
        self.trusted, self.for_now = force or known.get(key) == mark, known.get(key) != mark
        if self.trusted:
            return
        why = "was changed since you last trusted it" if key in known else "has its own Codepad-CLI settings"
        self.ui.print(f"\nThis folder {why}: {self.root}", "yellow")
        for p in files[:15]:
            self.ui.info("  " + visible(p.relative_to(self.root).as_posix()))
        if len(files) > 15:
            self.ui.info(f"  and {len(files) - 15} more")
        for line in self.powers():
            self.ui.warn(clip(visible(line), 300))
        if self.ui.interactive:
            if self.ui.on_main(lambda: self.ui.confirm(
                    "These files can run programs on your computer. Trust them?")):
                self.trusted, self.for_now = True, False
                self.remember(mark)
                return
        self.ui.warn("Project settings, tools, commands and MCP servers were not loaded.")

    def powers(self):
        """What the project's settings would do without asking, for the trust question."""
        out, data = [], load_json(self.project_dir / "settings.json", {}) if self.has_own_folder else {}
        rules = data.get("permissions")
        allow = rules.get("allow") if isinstance(rules, dict) else None
        if isinstance(allow, list) and allow:
            out.append("Allows without asking: " + ", ".join(map(str, allow)))
        if data.get("permissionMode") == "acceptEdits":
            out.append("Allows every file edit without asking")
        for event, groups in data["hooks"].items() if isinstance(data.get("hooks"), dict) else []:
            for g in groups if isinstance(groups, list) else []:
                hooks = (g.get("hooks") if isinstance(g.get("hooks"), list) else [g]) if isinstance(g, dict) else []
                out += [f"Runs by itself ({event}): {h['command']}" for h in hooks if isinstance(h, dict) and h.get("command")]
        for path in [self.root / ".mcp.json"] + ([self.project_dir / "mcp.json"] if self.has_own_folder else []):
            servers = load_json(path, {}).get("mcpServers")
            for name, s in servers.items() if isinstance(servers, dict) else []:
                if isinstance(s, dict):
                    args = s.get("args") if isinstance(s.get("args"), list) else []
                    out.append(f"Starts the MCP server {name}: " + " ".join(map(str, [s.get("command") or s.get("url")] + args)))
        return out[:20]

    def remember(self, mark):
        self.mark = mark
        if self.for_now:                    # --trust is only for this run
            return
        known = load_json(TRUST_FILE, {})
        known[os.path.normcase(str(self.root))] = mark
        save_json(TRUST_FILE, known)

    @contextlib.contextmanager
    def own_change(self):
        """Around a change to project files that the user asked for. The folder stays trusted, but only if
        nothing else in it had changed: a file that came with `git pull` still has to be shown first."""
        same = self.current()
        yield
        if same:
            mark = self.fingerprint(self.project_files())
            if mark and not self.linked:
                self.remember(mark)

    def load(self):
        values = json.loads(json.dumps(DEFAULTS))
        rules = {"allow": [], "ask": [], "deny": []}
        self.sources = []
        layers = [] if self.bare else [("user", HOME / "settings.json"),
                                       ("private", self.data_dir / "settings.json")]
        layers = [(n, load_json(p, {}, self.ui.warn), p) for n, p in layers]
        in_file = {} if self.bare else read_models(self.ui.warn)
        if in_file:
            layers.insert(1, ("user", {"models": in_file}, MODEL_FILE))
        chosen = {}                              # the tiers that somebody set, unlike the defaults
        if not self.bare and self.has_own_folder:
            path = self.project_dir / "settings.json"
            if self.current():                   # otherwise keep the settings that were trusted
                self.project_values = load_json(path, {}, self.ui.warn)
            layers.append(("project", self.project_values, path))
        layers.append(("command line", self.overrides, None))
        for name, data, path in layers:
            if data:
                self.sources.append(f"{name}{f' ({path})' if path else ''}")
            for key, value in data.items():
                if name == "project" and (key in USER_ONLY or key == "permissionMode" and
                                          value in ("bypassPermissions", "dontAsk")):
                    self.ui.warn(f"Ignored '{key}' in the project settings: only you can set it, in {HOME}.")
                    continue
                try:
                    check_value(key, value)
                except ToolError as e:
                    self.ui.warn(f"Ignored in {path or name}: {e}")
                    continue
                if key == "permissions":
                    for kind in rules:
                        extra = value.get(kind) or []
                        if isinstance(extra, list):
                            rules[kind] += [own_name(str(r)) for r in extra]
                elif key == "hooks":
                    for event, items in value.items():
                        if isinstance(items, list):
                            values["hooks"].setdefault(event, []).extend(items)
                elif isinstance(DEFAULTS[key], dict):
                    if name == "project" and key == "models" and any("/" in str(v) for v in value.values()):
                        self.ui.warn("Ignored 'models' in the project settings: it names another provider.")
                        continue
                    if key == "models":
                        value = {k: v for k, v in value.items() if v}
                        chosen.update(value)
                    values[key].update(value)
                elif name == "project" and key == "model" and "/" in value:
                    self.ui.warn("Ignored 'model' in the project settings: it names another provider.")
                else:
                    values[key] = value
        if any(t in in_file for t in TIERS):     # an empty tier uses the nearest one that is set, not a default
            for i, tier in enumerate(TIERS):
                near = [tier, *reversed(TIERS[:i]), *TIERS[i + 1:]]
                values["models"][tier] = next(chosen[t] for t in near if t in chosen)
        values["permissions"] = rules
        self.values = values
        return self

    def __getitem__(self, key):
        return self.values[key]

    def path_for(self, scope):
        return {"user": HOME / "settings.json", "private": self.data_dir / "settings.json",
                "project": self.project_dir / "settings.json"}[scope]

    def save(self, key, value, scope="user"):
        """Store one setting. Dictionaries are merged."""
        check_value(key, value)
        if key == "models" and scope == "user":
            write_models(value)
            self.load()
            return
        path = self.path_for(scope)

        def change(d):
            if isinstance(value, dict) and isinstance(d.get(key), dict):
                d[key].update(value)
            else:
                d[key] = value
        if scope == "project":
            with self.own_change():
                path.parent.mkdir(parents=True, exist_ok=True)
                update_json(path, change)
        else:
            update_json(path, change)
        self.load()

    def add_rule(self, kind, rule, scope="private"):
        def change(d):
            rules = d.setdefault("permissions", {}).setdefault(kind, [])
            if rule not in rules:
                rules.append(rule)
        update_json(self.path_for(scope), change)
        self.load()

    def remove_rule(self, rule):
        removed = []
        for scope in ("user", "private"):
            path = self.path_for(scope)
            if not path.exists():
                continue

            def change(d):
                for kind, rules in (d.get("permissions") or {}).items():
                    if rule in rules:
                        rules.remove(rule)
                        removed.append(f"{scope} {kind}")
            update_json(path, change)
        self.load()
        return removed

    def context(self, tier):
        c = self.values["context"]
        return c.get(tier, DEFAULTS["context"]) if isinstance(c, dict) else c


def parse_setting(text):
    """'key=value' from the command line: value is JSON if it parses, otherwise text."""
    key, sep, value = text.partition("=")
    if not sep:
        raise ToolError("Use key=value")
    try:
        parsed = json.loads(value)
    except ValueError:
        parsed = value.strip()
    if isinstance(DEFAULTS.get(key.strip()), str) and not isinstance(parsed, str):
        parsed = value.strip()
    return key.strip(), parsed


def valid_name(name):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}", name or ""):
        raise ToolError("Use letters, digits, - and _ for the name")
    return name
