"""Which model does what: tiers, automatic routing, fallbacks."""
import json
import re
import threading
import urllib.parse

from .config import ALIASES, DEFAULTS, TIERS
from .providers import KINDS, PRESETS, ModelError, Provider
from .util import ToolError

BIG = [(r"\b(refactor|re-?architect|architecture|re-?design|migrat\w+|re-?writ\w+|port(?:ing)?(?: \w+){0,4} to)\b", 3, "restructuring"),
       (r"\b(from scratch|end.to.end|full.stack|complete (?:app|application|project|system|website))\b", 3, "a whole project"),
       (r"\b(entire|whole|all (?:the )?files|every file|across the|codebase|multiple files)\b", 2, "many files"),
       (r"\b(implement|build|develop|integrat\w+|design)\b", 2, "building something"),
       (r"\b(debug|root cause|race condition|deadlock|memory leak|crash\w*|traceback|exception)\b", 2, "debugging"),
       (r"\b(security|vulnerab\w+|optimi[sz]\w+|performance|concurren\w+|algorithm)\b", 2, "careful analysis"),
       (r"\b(plan|compare|analy[sz]e|review|audit|test suite|tests)\b", 1, "analysis"),
       (r"\b(api|database|schema|class|module|feature)\b", 1, "code")]
SMALL = [(r"^\s*(hi+|hello|hey|thanks|thank you|thx|ok|namaste|good (morning|afternoon|evening|night)|how are you|bye)\b"
          r"(\s+(there|codepad(.?cli)?|again|everyone|all|buddy|friend|so much|a lot|very much|today))*[\s!.?,]*$", -5, "a greeting"),
         (r"\b(what is|what's|what does|who is|define|meaning of|difference between)\b", -2, "a short question"),
         (r"\b(typo|rename|spelling|grammar|translate|format|commit message|one.?line\w*|comment)\b", -2, "a small edit"),
         (r"\b(list|show|count|print|find|where is)\b", -1, "a lookup")]
FOLLOW = re.compile(r"^\s*(yes|y|ok(ay)?|sure|go( ahead| on)?|continue|proceed|do it|try again|again|retry|next|"
                    r"fix (it|that|this)|keep going|carry on)\b[\s.!]*$", re.I)


def score(text, attached=0):
    """Rules: returns (tier, reason, sure)."""
    points, why, low = 0, [], text.lower()
    for pattern, weight, reason in BIG + SMALL:
        if re.search(pattern, low):
            points += weight
            why.append((abs(weight), reason))
    steps = len(re.findall(r"(?m)^\s*(?:\d+[.)]|[-*])\s+\S", text))
    if steps >= 3:
        points, why = points + 2, why + [(2, f"{steps} steps")]
    if len(text) > 1500:
        points, why = points + 2, why + [(2, "a long request")]
    if attached > 15_000:
        points, why = points + 1, why + [(1, "large attachments")]
    reason = max(why)[1] if why else "no clear sign"
    if points >= 3:
        return "large", reason, True
    if points <= -2:
        return "small", reason, True
    return "medium", reason, bool(why) and points not in (-1, 2)


class Models:
    def __init__(self, app):
        self.app, self.providers, self.tiers, self.last = app, {}, {}, "medium"
        self.lock = threading.RLock()
        self.installed, self.offline = [], ""
        self.pinned = None                # a fixed tier or model, or None for automatic
        self.approved = set()             # outside providers the user agreed to in this session
        self.failed = {}                  # tier -> why it can't be used now
        self.usage = {}

    def setup(self):
        cfg = self.app.config
        self.providers = {}
        merged = {k: dict(v) for k, v in PRESETS.items()}
        if cfg["ollamaHost"]:
            host = cfg["ollamaHost"]
            merged["ollama"]["baseUrl"] = host if "://" in host else "http://" + host
        for name, p in cfg["providers"].items():
            base = merged.setdefault(name, {})
            if isinstance(p, dict):
                base.update(p)
            if base.get("kind") not in KINDS or not valid_address(base.get("baseUrl")) or \
                    not isinstance(base.get("headers") or {}, dict):
                self.app.ui.warn(f"Provider {name} needs \"kind\" ({', '.join(KINDS)}) and \"baseUrl\"")
                merged.pop(name)
        for name, p in merged.items():
            self.providers[name] = Provider(name, p)
        self.refresh()
        self.set_model(cfg["model"], save=False)

    def refresh(self):
        """Look at what Ollama has, and fill the tiers with models that exist."""
        cfg, self.tiers, self.failed = self.app.config, {}, {}
        ollama = self.providers["ollama"]
        try:
            self.installed, self.offline = ollama.models(), ""
        except ModelError as e:
            self.installed, self.offline = [], str(e)
        local = [m for m in self.installed if cfg["allowCloud"] or not m["remote"]]
        chat, embed = [], []
        for m in sorted(local, key=lambda m: m["size"]):
            try:
                info = ollama.info(m["name"])
            except ModelError as e:
                self.app.warn_once(f"model {m['name']}", f"{m['name']} is left out: {e}")
                continue
            (chat if info["chat"] else embed).append((m["name"], info))
        self.embeds = [n for n, _ in embed]
        able = [n for n, i in chat if i["tools"]] or [n for n, _ in chat]
        for tier in TIERS:
            want = cfg["models"].get(tier) or DEFAULTS["models"][tier]
            provider, model = self.split(want)
            if provider.name != "ollama" or self.offline:
                self.tiers[tier] = want
                continue
            hit = self._installed(model)
            if hit and hit in self.embeds:
                self.app.ui.warn(f"{hit} is an embedding model and can't chat, so it isn't used for '{tier}'.")
                hit = None
            if hit and hit not in [n for n, _ in chat]:
                self.app.ui.warn(f"{hit} is a cloud model; it would send your data off this computer. "
                                 "Set allowCloud to use it.")
                hit = None
            if not hit and able:
                hit = {"small": able[0], "medium": able[len(able) // 2], "large": able[-1]}[tier]
                if cfg["models"].get(tier) not in (None, hit):
                    self.app.ui.info(f"{model} is not installed; '{tier}' uses {hit}.")
            self.tiers[tier] = hit or want
            ollama.loaded.add(self.tiers[tier])

    def _installed(self, name):
        names = [m["name"] for m in self.installed]
        for n in (name, name + ":latest"):
            if n in names:
                return n
        return None

    def split(self, spec):
        """'provider/model' or an Ollama name -> (Provider, model)."""
        head, slash, rest = spec.partition("/")
        if slash and head in self.providers and rest:
            return self.providers[head], rest
        return self.providers["ollama"], spec

    def spec(self, choice):
        return self.tiers.get(choice, choice)

    def tier_of(self, choice):
        if choice in TIERS:
            return choice
        return next((t for t in TIERS if self.tiers.get(t) == choice), "large")

    def embed_model(self):
        want = self.app.config["models"].get("embed") or ""
        if want:
            provider, model = self.split(want)
            if provider.name != "ollama":
                return provider, model
            hit = self._installed(model)
            if hit and (self.app.config["allowCloud"] or not any(m["remote"] for m in self.installed if m["name"] == hit)):
                return provider, hit
        return (self.providers["ollama"], self.embeds[0]) if getattr(self, "embeds", None) else None

    # -- choosing ------------------------------------------------------------
    def set_model(self, choice, save=True):
        """'auto', a tier (or haiku/sonnet/opus), or a model name. Checks that it can be used."""
        choice = ALIASES.get(choice.strip().lower(), choice.strip())
        if choice.lower() == "auto":
            self.pinned = None
        elif choice.lower() in TIERS:
            self.pinned = choice.lower()
        else:
            self.pinned = self.validate(choice) if save else choice
        if save:
            self.app.config.save("model", self.pinned or "auto")
        return self.pinned or "auto"

    def validate(self, spec):
        provider, model = self.split(spec)
        if provider.name == "ollama":
            if self.offline:
                self.refresh()
            if self.offline:
                raise ToolError(self.offline)
            hit = self._installed(model)
            if not hit:
                raise ToolError(f"{model} is not installed. Install it with: ollama pull {model}")
            if hit in self.embeds:
                raise ToolError(f"{hit} is an embedding model. It powers semantic search but can't chat.")
            row = next(m for m in self.installed if m["name"] == hit)
            if row["remote"] and not self.app.config["allowCloud"]:
                raise ToolError(f"{hit} runs in Ollama's cloud and sends your data there. "
                                "Allow that with /config allowCloud=true")
            return hit
        if not provider.local and not provider.key():
            raise ToolError(f"No API key for {provider.name}. Add one with /login {provider.name}, "
                            f"or set {provider.key_env}.")
        try:
            names = [m["name"] for m in provider.models(10)]
        except ModelError as e:
            if e.kind in ("offline", "auth"):
                raise ToolError(str(e))
            names = []
        if names and model not in names:
            near = [n for n in names if model.lower() in n.lower()][:8]
            raise ToolError(f"{provider.name} has no model '{model}'." + (f" Similar: {', '.join(near)}" if near else
                                                                          f" See /models {provider.name}"))
        return f"{provider.name}/{model}"

    def allowed(self, spec, cancel=None):
        """Before anything leaves this computer, the user agrees once per session."""
        provider, _ = self.split(spec)
        if provider.local or provider.name in self.approved:
            return True
        ui = self.app.ui
        if self.app.allow_remote or ui.interactive and ui.on_main(lambda: ui.confirm(
                f"{spec} runs at {provider.base}. Your messages and the files that Codepad-CLI reads are sent there, "
                "and the provider may charge you. Use it?"), cancel):
            self.approved.add(provider.name)
            return True
        return False

    def route(self, text, attached=0, images=False, cancel=None, quiet=False):
        """Pick a tier for a request. Returns (choice, reason)."""
        if self.pinned:
            return self.pinned, "chosen by you"
        mode = self.app.config["router"]
        if FOLLOW.match(text):
            tier, reason = self.last, "a follow-up"
        elif mode == "off":
            tier, reason = "medium", "routing is off"
        else:
            tier, reason, sure = score(text, attached)
            if not sure and mode == "hybrid" and len({self.tiers.get(t) for t in TIERS}) > 1:
                asked = self._ask_small(text, cancel)
                if asked:
                    tier, reason = asked, "judged by the small model"
        if images:
            seeing = [t for t in TIERS if self._can_see(t)]
            if seeing and tier not in seeing:
                later = [t for t in seeing if TIERS.index(t) >= TIERS.index(tier)]
                tier, reason = (later or seeing)[0], "it has an image"
        tier = self.usable(tier)
        if not quiet:
            self.last = tier
        return tier, reason

    def usable(self, tier):
        """The nearest tier that works, looking down first."""
        if tier not in self.failed:
            return tier
        order = [t for t in reversed(TIERS[:TIERS.index(tier)])] + list(TIERS[TIERS.index(tier) + 1:])
        return next((t for t in order if t not in self.failed), tier)

    def set_choice(self, name):
        """A tier, an alias or a model that a command or agent file asks for."""
        name = ALIASES.get(name.lower(), name)
        if name in TIERS:
            return self.usable(name)
        return self.validate(name)

    def totals(self):
        with self.lock:
            return sum(u["in"] for u in self.usage.values()), sum(u["out"] for u in self.usage.values())

    def _can_see(self, choice):
        try:
            provider, model = self.split(self.spec(choice))
            return provider.info(model)["vision"]
        except ModelError:
            return False

    def _ask_small(self, text, cancel):
        spec = self.tiers["small"]
        if not self.split(spec)[0].local or "small" in self.failed:
            return None
        schema = {"type": "object", "properties": {"size": {"type": "string", "enum": list(TIERS)}},
                  "required": ["size"]}
        try:
            r = self.request("small", [
                {"role": "system", "content": "Judge how hard a request to a coding assistant is. small: a question or "
                 "tiny edit. medium: one function, one file or a normal fix. large: many files, design, or hard "
                 "debugging. Answer with JSON: {\"size\": \"small|medium|large\"}"},
                {"role": "user", "content": text[:2000]}], schema=schema, cancel=cancel, max_out=200, effort="off")
            found = re.search(r"small|medium|large", r["content"])
            return found.group() if found else None
        except ModelError:
            return None

    def next_up(self, choice):
        """A stronger tier than this one, or None."""
        if self.pinned or choice not in TIERS:
            return None
        now = self.tiers.get(choice)
        return next((t for t in TIERS[TIERS.index(choice) + 1:]
                     if t not in self.failed and self.tiers.get(t) != now), None)

    # -- requests ----------------------------------------------------------------
    def context(self, choice):
        """Usable context length, never more than the model has."""
        provider, model = self.split(self.spec(choice))
        try:
            top = provider.info(model)["ctx"]
        except ModelError:
            top = 0
        if provider.kind == "ollama":
            want = self.app.config.context(self.tier_of(choice))
            return min(want, top) if top else want
        return min(top or 32768, 200_000)

    def effort(self, choice, model_info, kind, override=None):
        want = override or self.app.config["effort"]
        if kind == "ollama":
            values = model_info["thinking"]
            if not values:
                return None
            if want == "auto":
                on = self.tier_of(choice) == "large"
                want = "medium" if on else "off"
            if want == "off":
                return False if False in values else (values[0] if values else None)
            if want in values:
                return want
            words = [v for v in values if isinstance(v, str)]
            if True in values:
                return True
            return ({"xhigh": "high", "max": "high"}.get(want) if {"xhigh": "high", "max": "high"}.get(want) in words
                    else words[-1] if words else None)
        if want in ("auto", "off"):
            return "low" if want == "off" and kind == "anthropic" else None
        return want if kind == "anthropic" or want in ("low", "medium", "high", "xhigh") else "xhigh"

    def request(self, choice, messages, tools=None, schema=None, cancel=None, on_text=None, on_think=None,
                max_out=None, effort=None, on_retry=None):
        spec = self.spec(choice)
        provider, model = self.split(spec)
        if not self.allowed(spec, cancel):
            raise ModelError(f"{spec} was not used: sending data to {provider.name} was not approved. "
                             "Interactive: answer y. Scripts: add --allow-remote.")
        info = provider.info(model)
        if provider.kind == "ollama" and info.get("remote") and not self.app.config["allowCloud"]:
            raise ModelError(f"{model} runs in Ollama's cloud. Allow that with /config allowCloud=true")
        if tools and not info["tools"]:
            tools = None
        if not info["vision"]:
            messages = [dict(m, images=None, content=m["content"] + "\n[An image was left out: this model can't see "
                             "images.]") if m.get("images") else m for m in messages]
        ctx = self.context(choice)
        out = min(max_out or self.app.config["maxOutput"], max(256, ctx // 2))
        r = provider.chat(model, messages, tools, ctx, self.effort(choice, info, provider.kind, effort), out, schema,
                          cancel, on_text, on_think, self.app.config["keepAlive"],
                          self.app.config["options"] if provider.kind == "ollama" else {},
                          on_retry or self.app.ui.warn)
        r["model"], r["ctx"] = spec, ctx
        with self.lock:
            u = self.usage.setdefault(spec, {"requests": 0, "in": 0, "out": 0, "seconds": 0.0})
            u["requests"] += 1
            u["in"] += r["in"]
            u["out"] += r["out"]
            u["seconds"] += r["seconds"]
        return r

    def ask_json(self, choice, system, text, schema, cancel=None):
        """One question with an answer in a fixed JSON shape."""
        note = "\nAnswer only with JSON that matches this schema:\n" + json.dumps(schema)
        for attempt in range(2):
            r = self.request(choice, [{"role": "system", "content": system + note}, {"role": "user", "content": text}],
                             schema=schema, cancel=cancel)
            found = find_json(r["content"])
            if isinstance(found, dict) and all(k in found for k in schema.get("required", [])):
                return found
        raise ModelError("The model did not answer in the expected format")


def valid_address(url):
    try:
        return isinstance(url, str) and url.startswith(("http://", "https://")) and bool(urllib.parse.urlsplit(url).hostname)
    except ValueError:
        return False


def find_json(text):
    """The first JSON object in a model's answer."""
    decoder = json.JSONDecoder()
    for m in re.finditer(r"\{", text):
        try:
            return decoder.raw_decode(text[m.start():])[0]
        except ValueError:
            continue
    return None
