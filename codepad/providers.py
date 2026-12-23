"""Model providers. Ollama is the default; every other provider is optional.

Messages inside Codepad-CLI look the same for every provider:
  {"role": "system"|"user", "content": str, "images": [base64]}
  {"role": "assistant", "content": str, "thinking": str, "tool_calls": [{"id", "name", "arguments"}],
   "raw": {"model": spec, "blocks": [...]}}       (raw: what the provider wants back unchanged)
  {"role": "tool", "id", "name", "content", "error": bool}
"""
import json
import os
import re
import threading
import time
import uuid

from . import net
from .util import HOME, Cancelled, load_json, update_json

# kind: ollama | chat (OpenAI-compatible chat completions) | responses (OpenAI) | anthropic
PRESETS = {
    "ollama": {"kind": "ollama", "baseUrl": "http://127.0.0.1:11434"},
    "vllm": {"kind": "chat", "baseUrl": "http://127.0.0.1:8000/v1", "apiKeyEnv": "VLLM_API_KEY"},
    "lmstudio": {"kind": "chat", "baseUrl": "http://127.0.0.1:1234/v1", "apiKeyEnv": "LMSTUDIO_API_KEY"},
    "llamacpp": {"kind": "chat", "baseUrl": "http://127.0.0.1:8080/v1", "apiKeyEnv": "LLAMACPP_API_KEY"},
    "anthropic": {"kind": "anthropic", "baseUrl": "https://api.anthropic.com/v1", "apiKeyEnv": "ANTHROPIC_API_KEY"},
    "openai": {"kind": "responses", "baseUrl": "https://api.openai.com/v1", "apiKeyEnv": "OPENAI_API_KEY"},
    "gemini": {"kind": "chat", "baseUrl": "https://generativelanguage.googleapis.com/v1beta/openai",
               "apiKeyEnv": "GEMINI_API_KEY"},
    "openrouter": {"kind": "chat", "baseUrl": "https://openrouter.ai/api/v1", "apiKeyEnv": "OPENROUTER_API_KEY"},
    "groq": {"kind": "chat", "baseUrl": "https://api.groq.com/openai/v1", "apiKeyEnv": "GROQ_API_KEY"},
    "mistral": {"kind": "chat", "baseUrl": "https://api.mistral.ai/v1", "apiKeyEnv": "MISTRAL_API_KEY"},
    "deepseek": {"kind": "chat", "baseUrl": "https://api.deepseek.com/v1", "apiKeyEnv": "DEEPSEEK_API_KEY"},
}
ODD = (KeyError, TypeError, AttributeError, ValueError, IndexError)      # an answer in an unknown shape
KINDS = ("ollama", "chat", "responses", "anthropic")
CREDENTIALS = HOME / "credentials.json"
EFFORTS = ("low", "medium", "high", "xhigh", "max")


WAITS = (1, 3, 6)              # seconds before each new try after a lost connection: enough for a server to restart
NO_MEMORY = re.compile(r"memory|out of vram|resource limitations|process (?:has terminated|no longer running)")


class ModelError(Exception):
    """A request to a model failed. kind: offline, missing, memory, auth, busy, other."""

    def __init__(self, message, kind="other"):
        super().__init__(message)
        self.kind = kind


def cut_off():
    return net.HttpError("cut", 500, json.dumps({"error": "the connection closed before the answer ended"}), lost=True)


def pause(seconds, cancel=None):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if cancel is not None and cancel.is_set():
            raise Cancelled()
        time.sleep(0.05)


def set_key(provider, key):
    def change(data):
        if key:
            data[provider] = key
        else:
            data.pop(provider, None)
    update_json(CREDENTIALS, change, private=True)


def error_text(e):
    """The useful part of a provider's error body."""
    try:
        data = json.loads(e.body)
        err = data.get("error", data) if isinstance(data, dict) else data
        text = err.get("message") or err.get("type") if isinstance(err, dict) else err
        return str(text or e.body)[:600]
    except (ValueError, AttributeError):
        return (e.body or str(e)).strip()[:600]


def parse_args(raw):
    """Tool arguments as a dict, or {"__invalid__": text} when they aren't a JSON object."""
    if isinstance(raw, dict):
        return raw
    if not str(raw or "").strip():
        return {}
    try:
        value = json.loads(raw)
        if isinstance(value, str):
            value = json.loads(value)
        if isinstance(value, dict):
            return value
    except ValueError:
        pass
    return {"__invalid__": str(raw)[:2000]}


def new_id():
    return "call_" + uuid.uuid4().hex[:20]


class Provider:
    def __init__(self, name, config):
        self.name, self.kind = name, config["kind"]
        self.base = config["baseUrl"].rstrip("/")
        self.key_env = config.get("apiKeyEnv")
        self.extra_headers = config.get("headers") or {}
        self.local = net.is_private(self.base)
        self.info_cache, self.lock = {}, threading.Lock()
        self.loaded = set()            # Ollama models that Codepad-CLI used, so it may also unload them
        self.quirks = set()            # request fields that a model turned out not to accept

    def key(self):
        return (os.environ.get(self.key_env) if self.key_env else None) or load_json(CREDENTIALS, {}).get(self.name)

    def headers(self):
        head, key = dict(self.extra_headers), self.key()
        if self.kind == "anthropic":
            head["anthropic-version"] = "2026-10-21"
            if key:
                head["x-api-key"] = key
        elif key:
            head["Authorization"] = "Bearer " + key
        return head

    def odd(self, e):
        return ModelError(f"{self.name} at {self.base} gave an answer that Codepad-CLI doesn't understand "
                          f"({type(e).__name__}: {e}). Is it the right address, and is the server up to date?")

    def fail(self, e, model=""):
        text, low = error_text(e), error_text(e).lower()
        if e.status == 0:
            hint = "Start the Ollama app and try again." if self.kind == "ollama" else "Is the server running?"
            return ModelError(f"Cannot reach {self.name} at {self.base} ({text}). {hint}", "offline")
        if e.status in (401, 403):
            return ModelError(f"{self.name} refused the API key ({text}). Use /login {self.name}.", "auth")
        if e.status == 404:
            hint = f" Install it with: ollama pull {model}" if self.kind == "ollama" and model else ""
            return ModelError(f"{self.name}: {text}.{hint}", "missing")
        if self.kind == "ollama" and NO_MEMORY.search(low):
            return ModelError(f"{self.name}: {model} could not be loaded; usually there is not enough free memory. Close "
                              f"other programs, or try /model medium or a smaller /config context. ({text[:200]})", "memory")
        if e.status in (429, 503, 529):
            return ModelError(f"{self.name} is busy or a limit was reached ({text})", "busy")
        return ModelError(f"{self.name} error {e.status}: {text}")

    # -- what is available -------------------------------------------------
    def models(self, timeout=5):
        """List of {"name", "size", "remote"}."""
        try:
            if self.kind == "ollama":
                rows = net.get_json(self.base + "/api/tags", self.headers(), timeout).get("models") or []
                return [{"name": m.get("name") or m.get("model"), "size": m.get("size") or 0,
                         "remote": bool(m.get("remote_host") or m.get("remote_model")
                                        or re.search(r"[:-]cloud$", m.get("name") or ""))} for m in rows]
            rows = net.get_json(self.base + "/models" + ("?limit=1000" if self.kind == "anthropic" else ""),
                                self.headers(), timeout).get("data") or []
            for m in rows:
                size = m.get("max_input_tokens") or m.get("max_model_len") or m.get("context_length") or 0
                self.info_cache.setdefault(m.get("id"), {"tools": True, "vision": not self.local, "thinking": [],
                                                         "ctx": size, "max_out": m.get("max_tokens") or 0,
                                                         "chat": True})
            return [{"name": m.get("id"), "size": 0, "remote": not self.local} for m in rows if m.get("id")]
        except net.HttpError as e:
            raise self.fail(e)
        except ODD as e:
            raise self.odd(e)

    def info(self, model):
        """What a model can do: tools, vision, thinking, ctx (its maximum), max_out, chat."""
        with self.lock:
            if model in self.info_cache:
                return self.info_cache[model]
        info = {"tools": True, "vision": not self.local, "thinking": [], "ctx": 0, "max_out": 0, "chat": True}
        try:
            if self.kind == "ollama":
                d = net.post_json(self.base + "/api/show", {"model": model}, self.headers(), 20)
                caps = d.get("capabilities")
                caps = set(caps) if caps else {"completion", "tools"}
                ctx = [v for k, v in (d.get("model_info") or {}).items()
                       if k.endswith(".context_length") and isinstance(v, int)]
                values = (d.get("thinking") or {}).get("values") if isinstance(d.get("thinking"), dict) else None
                info = {"tools": "tools" in caps, "vision": "vision" in caps, "chat": "completion" in caps,
                        "embed": "embedding" in caps, "ctx": max(ctx or [0]), "max_out": 0,
                        "thinking": (values or [True, False]) if "thinking" in caps else [],
                        "remote": bool(d.get("remote_host") or d.get("remote_model"))}
            elif self.kind == "anthropic":
                d = net.get_json(f"{self.base}/models/{model}", self.headers(), 10)
                info.update(ctx=d.get("max_input_tokens") or 0, max_out=d.get("max_tokens") or 0)
            else:
                self.models()
                info = self.info_cache.get(model, info)
        except net.HttpError as e:
            if e.status == 404 or self.kind == "ollama":
                raise self.fail(e, model)
        except ODD as e:
            raise self.odd(e)
        except ModelError as e:
            if e.kind in ("offline", "auth"):
                raise
        with self.lock:
            self.info_cache[model] = info
        return info

    def embed(self, model, texts, cancel=None):
        for wait in WAITS:
            try:
                return self._embed(model, texts, cancel)
            except net.HttpError as e:
                if not e.lost:
                    raise self.fail(e, model)
            pause(wait, cancel)
        try:
            return self._embed(model, texts, cancel)
        except net.HttpError as e:
            raise self.fail(e, model)

    def _embed(self, model, texts, cancel):
        try:
            if self.kind == "ollama":
                return net.post_json(self.base + "/api/embed", {"model": model, "input": texts, "keep_alive": "10m"},
                                     self.headers(), 600, cancel)["embeddings"]
            rows = net.post_json(self.base + "/embeddings", {"model": model, "input": texts},
                                 self.headers(), 600, cancel)["data"]
            return [r["embedding"] for r in sorted(rows, key=lambda r: r.get("index", 0))]
        except (KeyError, TypeError):
            raise ModelError(f"{model} did not return embeddings")

    # -- chat ----------------------------------------------------------------
    def chat(self, model, messages, tools=None, ctx=16384, effort=None, max_out=8192, schema=None,
             cancel=None, on_text=None, on_think=None, keep_alive="10m", options=None, on_retry=None):
        """Send one request and stream the answer. Returns a dict: see reply() below.

        Asking again is safe: a model only answers, and its tools run after the whole answer is here. on_retry(why)
        is called before a new try, because the text that was streamed so far no longer counts."""
        started, sent, tell = time.monotonic(), [False], on_retry or (lambda why: None)

        def text(t):
            sent[0] = True
            if on_text:
                on_text(t)

        run = {"ollama": self._ollama, "chat": self._chat, "responses": self._responses,
               "anthropic": self._anthropic}[self.kind]
        freed, waits, died = False, 0, False
        for attempt in range(12):                    # every reason below to go on can happen only a few times
            opts = {"tools": tools or [], "ctx": ctx, "effort": effort, "max_out": max_out, "schema": schema,
                    "cancel": cancel, "text": text, "think": on_think or (lambda t: None),
                    "keep_alive": keep_alive, "options": options or {}}
            for field in ("tools", "effort", "schema"):
                if (model, field) in self.quirks:
                    opts[field] = [] if field == "tools" else None
            try:
                out = run(model, messages, opts)
                for k in ("content", "thinking"):        # half a character can't be shown or saved
                    out[k] = out[k].encode("utf-16", "surrogatepass").decode("utf-16", "replace")
                out["seconds"] = time.monotonic() - started
                return out
            except ODD as e:
                raise self.odd(e)
            except net.HttpError as e:
                low = error_text(e).lower()
                quirk = None
                if self.kind == "ollama" and not sent[0] and not freed and NO_MEMORY.search(low):
                    freed = True
                    if self.unload_others(model, cancel):
                        continue
                if not sent[0] and e.status in (400, 404, 422, 500):
                    if opts["effort"] is not None and re.search(r"think|reasoning|effort", low):
                        quirk = "effort"
                    elif opts["tools"] and re.search(r"does not support tools|tool.?choice|tool.*not supported", low):
                        if self.kind == "chat":
                            raise ModelError(f"{self.name}: {error_text(e)}\nFor vLLM, start the server with "
                                             "--enable-auto-tool-choice --tool-call-parser <parser>.")
                        quirk = "tools"
                    elif opts["schema"] and re.search(r"format|schema|grammar", low):
                        quirk = "schema"
                    elif (self.kind == "anthropic" and re.search(r"signature|thinking.*block", low)
                          and any("raw" in m for m in messages)):
                        for m in messages:             # its earlier reasoning no longer fits this history
                            m.pop("raw", None)
                        continue
                    elif "max_completion_tokens" in low or "max_tokens" in low and "unsupported" in low:
                        if (self.name, "old_max") not in self.quirks:
                            self.quirks.add((self.name, "old_max"))
                            continue
                if quirk:
                    self.quirks.add((model, quirk))
                    continue
                if self.kind == "ollama" and not died and "unexpected eof" in low:
                    died = True                      # the model's process died; Ollama starts a new one
                    tell(f"{model} stopped unexpectedly. Asking again.")
                    pause(2, cancel)
                    sent[0] = False
                    continue
                if e.lost and waits < len(WAITS):
                    tell(f"The connection to {self.name} was lost. Trying again in {WAITS[waits]} s "
                         f"({waits + 1} of {len(WAITS)}).")
                    pause(WAITS[waits], cancel)
                    waits, sent[0] = waits + 1, False
                    continue
                if waits < 3 and e.status in (429, 500, 502, 503, 529) and not (
                        self.kind == "ollama" and e.status == 500):
                    try:
                        wait = max(0, min(float(e.headers.get("retry-after") or 2 ** (waits + 1)), 30))
                    except (TypeError, ValueError):
                        wait = 2 ** (waits + 1)
                    if sent[0] or wait >= 2:
                        tell(f"{self.name} is busy or had a problem. Trying again in {wait:.0f} s.")
                    pause(wait, cancel)
                    waits, sent[0] = waits + 1, False
                    continue
                raise self.fail(e, model)
        raise ModelError(f"{self.name} kept rejecting the request")

    def unload_others(self, model, cancel=None):
        """Free the memory of models that Codepad-CLI loaded earlier. Ollama waits until they are idle."""
        try:
            rows = net.get_json(self.base + "/api/ps", self.headers(), 5).get("models") or []
            names = [r["name"] for r in rows if r.get("name") in self.loaded and r["name"] != model]
            for name in names:
                net.post_json(self.base + "/api/generate", {"model": name, "keep_alive": 0}, self.headers(), 60, cancel)
            for _ in range(50):                      # the memory is free a moment later
                rows = net.get_json(self.base + "/api/ps", self.headers(), 5).get("models") or []
                if not {r.get("name") for r in rows} & set(names):
                    break
                time.sleep(0.2)
            return bool(names)
        except (net.HttpError, AttributeError, KeyError, TypeError, ValueError):
            return False

    @staticmethod
    def reply(content="", thinking="", calls=None, stop="stop", tin=0, tout=0, raw=None):
        return {"content": content, "thinking": thinking, "tool_calls": calls or [], "stop": stop,
                "in": tin or 0, "out": tout or 0, "raw": raw}

    def _ollama(self, model, messages, o):
        out = []
        for m in messages:
            if m["role"] == "tool":
                out.append({"role": "tool", "tool_name": m["name"], "content": m["content"]})
                continue
            row = {"role": m["role"], "content": m.get("content") or ""}
            if m.get("images"):
                row["images"] = m["images"]
            if m.get("thinking"):
                row["thinking"] = m["thinking"]
            if m.get("tool_calls"):
                row["tool_calls"] = [{"function": {"index": i, "name": c["name"], "arguments": c["arguments"]}}
                                     for i, c in enumerate(m["tool_calls"])]
            out.append(row)
        self.loaded.add(model)
        body = {"model": model, "messages": out, "stream": True, "keep_alive": o["keep_alive"],
                "options": dict({"num_ctx": o["ctx"], "num_predict": o["max_out"]}, **o["options"])}
        if o["tools"]:
            body["tools"] = [{"type": "function", "function": t} for t in o["tools"]]
        if o["schema"]:
            body["format"] = o["schema"]
        if o["effort"] is not None:
            body["think"] = o["effort"]
        content, thinking, calls, last = [], [], [], {}
        for line in net.Stream(self.base + "/api/chat", body, self.headers(), cancel=o["cancel"]).lines():
            if not line.strip():
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("error"):
                raise net.HttpError("error", 500, json.dumps({"error": d["error"]}))
            m = d.get("message") or {}
            if m.get("thinking"):
                thinking.append(m["thinking"])
                o["think"](m["thinking"])
            if m.get("content"):
                content.append(m["content"])
                o["text"](m["content"])
            for c in m.get("tool_calls") or []:
                f = c.get("function") or {}
                calls.append({"id": c.get("id") or new_id(), "name": str(f.get("name") or ""),
                              "arguments": parse_args(f.get("arguments"))})
            if d.get("done"):
                last = d
        if not last:
            raise cut_off()
        return self.reply("".join(content), "".join(thinking), calls,
                          "length" if last.get("done_reason") == "length" else "stop",
                          last.get("prompt_eval_count"), last.get("eval_count"))

    def _chat(self, model, messages, o):
        out = []
        for m in messages:
            if m["role"] == "tool":
                out.append({"role": "tool", "tool_call_id": m["id"], "content": m["content"]})
            elif m["role"] == "assistant":
                row = {"role": "assistant", "content": m.get("content") or None}
                if m.get("tool_calls"):
                    row["tool_calls"] = [{"id": c["id"], "type": "function", "function": {
                        "name": c["name"], "arguments": json.dumps(c["arguments"])}} for c in m["tool_calls"]]
                elif not row["content"]:
                    row["content"] = "(no answer)"
                out.append(row)
            elif m.get("images"):
                out.append({"role": m["role"], "content": [{"type": "text", "text": m["content"]}] + [
                    {"type": "image_url", "image_url": {"url": f"data:{mime(i)};base64,{i}"}} for i in m["images"]]})
            else:
                out.append({"role": m["role"], "content": m["content"]})
        body = {"model": model, "messages": out, "stream": True, "stream_options": {"include_usage": True}}
        body["max_completion_tokens" if (self.name, "old_max") in self.quirks else "max_tokens"] = o["max_out"]
        body.update(o["options"])
        if o["tools"]:
            body["tools"] = [{"type": "function", "function": t} for t in o["tools"]]
        if o["schema"]:
            body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": o["schema"]}}
        if o["effort"]:
            body["reasoning_effort"] = o["effort"]
        content, thinking, calls, stop, usage, ended = [], [], {}, None, {}, False
        for data in net.Stream(self.base + "/chat/completions", body, self.headers(), cancel=o["cancel"]).sse():
            if data.strip() == "[DONE]":
                ended = True
                break
            try:
                d = json.loads(data)
            except ValueError:
                continue
            if d.get("error"):
                raise net.HttpError("error", 500, json.dumps({"error": d["error"]}))
            usage = d.get("usage") or usage
            for choice in (d.get("choices") or [])[:1]:
                delta = choice.get("delta") or {}
                thought = delta.get("reasoning") or delta.get("reasoning_content")
                if isinstance(thought, str) and thought:
                    thinking.append(thought)
                    o["think"](thought)
                if delta.get("content"):
                    content.append(delta["content"])
                    o["text"](delta["content"])
                for c in delta.get("tool_calls") or []:
                    slot = calls.setdefault(c.get("index", len(calls)), {"id": "", "name": "", "args": ""})
                    f = c.get("function") or {}
                    slot["id"] = c.get("id") or slot["id"]
                    slot["name"] += f.get("name") or ""
                    slot["args"] += f.get("arguments") or ""
                stop = choice.get("finish_reason") or stop
        if stop is None and not (ended and (content or calls)):
            raise cut_off()
        tool_calls = [{"id": c["id"] or new_id(), "name": c["name"], "arguments": parse_args(c["args"])}
                      for _, c in sorted(calls.items())]
        if stop is None and tool_calls:
            stop = "length"                          # cut off: the arguments may be incomplete
        return self.reply("".join(content), "".join(thinking), tool_calls,
                          {"length": "length", "content_filter": "refusal"}.get(stop, "stop"),
                          usage.get("prompt_tokens"), usage.get("completion_tokens"))

    def _responses(self, model, messages, o):
        spec, items, system = f"{self.name}/{model}", [], []
        for m in messages:
            if m["role"] == "system":
                system.append(m["content"])
            elif m["role"] == "tool":
                items.append({"type": "function_call_output", "call_id": m["id"], "output": m["content"]})
            elif m["role"] == "assistant":
                if (m.get("raw") or {}).get("model") == spec:
                    items.extend(m["raw"]["blocks"])
                    continue
                if m.get("content"):
                    items.append({"role": "assistant", "content": m["content"]})
                for c in m.get("tool_calls") or []:
                    items.append({"type": "function_call", "call_id": c["id"], "name": c["name"],
                                  "arguments": json.dumps(c["arguments"])})
            else:
                items.append({"role": "user", "content": [{"type": "input_text", "text": m["content"]}] + [
                    {"type": "input_image", "image_url": f"data:{mime(i)};base64,{i}"} for i in m.get("images") or []]})
        body = {"model": model, "input": items, "stream": True, "store": False,
                "include": ["reasoning.encrypted_content"], "max_output_tokens": max(o["max_out"], 32000)}
        body.update(o["options"])
        if (model, "include") in self.quirks:
            del body["include"]
        if system:
            body["instructions"] = "\n\n".join(system)
        if o["tools"]:
            body["tools"] = [dict(t, type="function", strict=False) for t in o["tools"]]
        if o["schema"]:
            body["text"] = {"format": {"type": "json_schema", "name": "answer", "schema": o["schema"], "strict": False}}
        if o["effort"]:
            body["reasoning"] = {"effort": o["effort"]}
        content, calls, raw, final = [], [], [], None
        for data in net.Stream(self.base + "/responses", body, self.headers(), cancel=o["cancel"]).sse():
            try:
                d = json.loads(data)
            except ValueError:
                continue
            kind = d.get("type")
            if kind in ("response.output_text.delta", "response.refusal.delta"):
                content.append(d.get("delta") or "")
                o["text"](d.get("delta") or "")
            elif kind == "response.output_item.done":
                item = d.get("item") or {}
                raw.append(item)
                if item.get("type") == "function_call":
                    calls.append({"id": item.get("call_id") or new_id(), "name": item.get("name") or "",
                                  "arguments": parse_args(item.get("arguments"))})
            elif kind in ("response.completed", "response.incomplete"):
                final = d.get("response") or {}
            elif kind in ("response.failed", "error"):
                err = (d.get("response") or {}).get("error") or d.get("error") or d
                raise net.HttpError("error", 500, json.dumps({"error": err}))
        if final is None:
            raise cut_off()
        usage, reason = final.get("usage") or {}, (final.get("incomplete_details") or {}).get("reason")
        stop = {"max_output_tokens": "length", "content_filter": "refusal"}.get(reason, "stop")
        return self.reply("".join(content), "", calls, stop, usage.get("input_tokens"), usage.get("output_tokens"),
                          {"model": spec, "blocks": raw})

    def _anthropic(self, model, messages, o):
        spec, out, system = f"{self.name}/{model}", [], []

        def add(role, blocks):
            if out and out[-1]["role"] == role:
                out[-1]["content"].extend(blocks)     # all tool results go back in one user message
            else:
                out.append({"role": role, "content": list(blocks)})

        for m in messages:
            if m["role"] == "system":
                system.append(m["content"])
            elif m["role"] == "tool":
                add("user", [{"type": "tool_result", "tool_use_id": m["id"], "content": m["content"] or "(empty)",
                              "is_error": bool(m.get("error"))}])
            elif m["role"] == "assistant":
                if (m.get("raw") or {}).get("model") == spec and m["raw"]["blocks"]:
                    add("assistant", m["raw"]["blocks"])
                    continue
                blocks = [{"type": "text", "text": m["content"]}] if (m.get("content") or "").strip() else []
                blocks += [{"type": "tool_use", "id": c["id"], "name": c["name"], "input": c["arguments"]}
                           for c in m.get("tool_calls") or []]
                add("assistant", blocks or [{"type": "text", "text": "(no answer)"}])
            else:
                add("user", [{"type": "image", "source": {"type": "base64", "media_type": mime(i), "data": i}}
                             for i in m.get("images") or []] + [{"type": "text", "text": m["content"] or "(empty)"}])
        limit = self.info(model).get("max_out") or 32000
        body = {"model": model, "max_tokens": min(64000, limit), "stream": True, "messages": out,
                "cache_control": {"type": "ephemeral"}}
        body.update(o["options"])
        if system:
            body["system"] = "\n\n".join(system)
        if o["tools"]:
            body["tools"] = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]}
                             for t in o["tools"]]
        config = {}
        if o["effort"]:
            config["effort"] = o["effort"]
        if o["schema"]:
            config["format"] = {"type": "json_schema", "schema": strict_schema(o["schema"])}
        if config:
            body["output_config"] = config
        blocks, partial, stop, usage, done = {}, {}, None, {}, False
        for data in net.Stream(self.base + "/messages", body, self.headers(), cancel=o["cancel"]).sse():
            try:
                d = json.loads(data)
            except ValueError:
                continue
            kind, i = d.get("type"), d.get("index")
            if kind == "message_start":
                usage.update((d.get("message") or {}).get("usage") or {})
            elif kind == "content_block_start":
                blocks[i] = dict(d.get("content_block") or {})
            elif kind == "content_block_delta" and i in blocks:
                delta, b = d.get("delta") or {}, blocks[i]
                if delta.get("type") == "text_delta":
                    b["text"] = b.get("text", "") + delta["text"]
                    o["text"](delta["text"])
                elif delta.get("type") == "thinking_delta":
                    b["thinking"] = b.get("thinking", "") + delta["thinking"]
                    o["think"](delta["thinking"])
                elif delta.get("type") == "signature_delta":
                    b["signature"] = b.get("signature", "") + delta["signature"]
                elif delta.get("type") == "input_json_delta":
                    partial[i] = partial.get(i, "") + delta["partial_json"]
            elif kind == "message_delta":
                stop = (d.get("delta") or {}).get("stop_reason") or stop
                usage.update(d.get("usage") or {})
            elif kind == "message_stop":
                done = True
            elif kind == "error":
                raise net.HttpError("error", 529, json.dumps({"error": d.get("error")}))
        if not done:
            raise cut_off()
        calls = []
        for i, b in sorted(blocks.items()):
            if b.get("type") == "tool_use":
                args = parse_args(partial.get(i, ""))
                b["input"] = args
                calls.append({"id": b["id"], "name": b["name"], "arguments": args})
        ordered = [b for _, b in sorted(blocks.items()) if not (b.get("type") == "text" and not b.get("text"))]
        tin = sum(usage.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
        kind = {"max_tokens": "length", "model_context_window_exceeded": "length", "refusal": "refusal",
                "schema_enforcement_failed": "refusal"}.get(stop, "stop")
        return self.reply("".join(b.get("text", "") for b in ordered if b.get("type") == "text"),
                          "".join(b.get("thinking", "") for b in ordered if b.get("type") == "thinking"),
                          calls, kind, tin, usage.get("output_tokens"), {"model": spec, "blocks": ordered})


def strict_schema(schema):
    """Anthropic's structured output wants additionalProperties: false on every object."""
    if isinstance(schema, dict):
        out = {k: strict_schema(v) for k, v in schema.items()}
        if out.get("type") == "object":
            out["additionalProperties"] = False
        return out
    return [strict_schema(v) for v in schema] if isinstance(schema, list) else schema


def mime(b64):
    for head, kind in (("iVBOR", "image/png"), ("/9j/", "image/jpeg"), ("R0lG", "image/gif"), ("UklG", "image/webp")):
        if b64.startswith(head):
            return kind
    return "image/png"
