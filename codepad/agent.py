"""The agent loop: ask the model, run its tools, repeat. Used by the main chat and by sub-agents."""
import json
import re
import threading

from .providers import ModelError, new_id
from .tools import coerce
from .ui import Markdown
from .util import Cancelled, ToolError, clean, clip, human, visible


class Agent:
    def __init__(self, app, name="main", system="", tier=None, only=None, read_only=False, max_steps=50, cancel=None):
        self.app, self.name, self.system, self.tier = app, name, system, tier
        self.only, self.read_only, self.max_steps = only, read_only, max_steps
        self.cancel = cancel or threading.Event()
        self.messages, self.read_state, self.new_images, self.todos = [], {}, [], []
        self.epoch, self.ratio, self.used, self.choice = 0, 3.6, 0, "medium"
        self.stop_reason = ""

    # -- context size ------------------------------------------------------
    def tools(self):
        out = self.app.tools.values()
        if self.name != "main":                   # sub-agents don't start sub-agents
            out = [t for t in out if t.name not in ("task", "batch", "ask_user", "remember", "save_project_notes")]
        if self.only is not None:
            out = [t for t in out if any(t.name == n or t.name.startswith(n + "__") for n in self.only)]
        if self.read_only or self.app.perms.mode == "plan":
            out = [t for t in out if t.read_only and not (self.read_only and t.name == "stop_command")]
        return list(out)

    def size(self, messages=None):
        """Estimated tokens. The ratio is corrected with what the model reports."""
        chars = sum(len(m.get("content") or "") + len(m.get("thinking") or "") + 20 +
                    (len(json.dumps(m["tool_calls"])) if m.get("tool_calls") else 0) + 4000 * len(m.get("images") or [])
                    for m in (self.messages if messages is None else messages))
        return int(chars / self.ratio)

    def overhead(self):
        return int((len(self.system) + sum(len(json.dumps(t.schema())) for t in self.tools())) / self.ratio)

    def ctx(self):
        return self.app.models.context(self.choice)

    def max_chars(self):
        return int(min(60_000, max(4_000, self.ctx() * 0.8)))

    def can_see(self):
        return self.app.models._can_see(self.choice)

    def _edited(self):
        """The history changed, so reasoning that a provider tied to the old one is no longer valid."""
        for m in self.messages:
            m.pop("raw", None)

    def fit(self):
        """Make room before a request. Ollama silently cuts off the start of a prompt that is too long."""
        ctx = self.ctx()
        limit = ctx * self.app.config["autoCompact"] / 100
        if self.size() + self.overhead() < limit:
            return
        tools = [i for i, m in enumerate(self.messages) if m["role"] == "tool" and len(m["content"]) > 400]
        for i in tools[:-3]:                       # old tool output first: it can be read again
            self.messages[i]["content"] = "[old output removed to save space; run the tool again if you need it]"
        if tools[:-3]:
            self._edited()
        if self.size() + self.overhead() < limit * 0.85:
            return
        self.compact()
        room = max(1500, int((limit - self.overhead()) * self.ratio * 0.6))
        for m in self.messages:                    # a single huge message is still possible
            if len(m.get("content") or "") > room:
                m["content"] = clip(m["content"], room, "cut to fit the model's context")
        if self.overhead() > ctx * 0.6:
            self.app.warn_once("tools", f"The tool descriptions fill {self.overhead() * 100 // ctx}% of the context. "
                               "Turn off MCP servers you don't need (/mcp disable <name>) or raise the context "
                               "(/config context=32768).")

    def compact(self, focus=""):
        """Replace older messages with a summary. The newest ones stay."""
        if len(self.messages) < 3:
            return False
        keep, budget = len(self.messages), self.ctx() * 0.25
        while keep > 1 and self.size(self.messages[keep - 1:]) < budget:
            keep -= 1
        while keep < len(self.messages) and self.messages[keep]["role"] == "tool":
            keep += 1                              # never separate a tool result from its call
        if keep == len(self.messages) and self.messages[-1]["role"] == "tool":
            keep = max((i for i, m in enumerate(self.messages) if m["role"] == "assistant"), default=0)
        if keep < 2:
            return False
        old = self.messages[:keep]
        task = next((m["content"] for m in reversed(old) if m["role"] == "user"), "")
        text = "\n".join(f"{m['role']}: " + clip((m.get("content") or "") + " ".join(
            f" [{c['name']} {json.dumps(c['arguments'])[:300]}]" for c in m.get("tool_calls") or []), 2500) for m in old)
        self.app.ui.info(f"{self._tag()}Making room: summarising {len(old)} older messages")
        try:
            r = self.app.models.request(self.choice, [
                {"role": "system", "content": "Summarise this conversation between a user and a coding assistant so that "
                 "the work can continue. Keep: the user's goals and rules, decisions, files read or changed and how, "
                 "errors, and what is left to do. Be short and exact." + (f" Focus on: {focus}" if focus else "")},
                {"role": "user", "content": clip(text, int(self.ctx() * self.ratio * 0.6))}],
                cancel=self.cancel, max_out=1500, effort="off")
            summary = r["content"].strip()
        except ModelError as e:
            self.app.ui.warn(f"Summary failed ({e}); older messages were shortened instead.")
            summary = ""
        summary = summary or clip(text, 4000)
        head = f"<note>Summary of the conversation so far:\n{summary}\n\nThe user's latest request before this " \
               f"point:\n{clip(task, 3000)}</note>"
        self.messages = [{"role": "user", "content": head}] + self.messages[keep:]
        self._edited()
        self.epoch += 1
        self.read_state.clear()                    # it no longer remembers the files it read
        return True

    # -- the loop -----------------------------------------------------------------
    def _tag(self):
        return "" if self.name == "main" else f"[{self.name}] "

    def run(self, text, images=None, choice=None):
        """Handle one request. Returns the final answer."""
        self.messages.append({"role": "user", "content": text, **({"images": images} if images else {})})
        self.choice, self.stop_reason = choice or self.choice, ""
        errors = repeats = empty = more = stop_hooks = 0
        last_calls, answer = None, []
        try:
            for step in range(self.max_steps):
                self._drop_old_thinking()
                self.fit()
                r = self._ask()
                self.used = r["in"] + r["out"]
                calls = r["tool_calls"] if r["stop"] == "stop" else []
                if not calls and r["stop"] == "stop":
                    calls = self._calls_in_text(r["content"])
                    if calls:
                        r["content"] = ""
                message = {"role": "assistant", "content": r["content"]}
                if r["thinking"]:
                    message["thinking"] = r["thinking"]
                if calls:
                    message["tool_calls"] = calls
                if r["raw"] and r["stop"] == "stop" and len(calls) == len(r["tool_calls"]):
                    message["raw"] = r["raw"]
                if r["content"] or calls:
                    self.messages.append(message)
                if r["content"]:
                    answer.append(r["content"])
                if r["stop"] == "refusal":
                    self.app.ui.warn(f"{r['model']} declined this request.")
                    self.stop_reason = "refusal"
                    break
                if r["stop"] == "length":
                    more += 1
                    if more > 3:
                        self.app.ui.warn("The answer reached the output limit (/config maxOutput=16384 raises it).")
                        self.stop_reason = "length"
                        break
                    self.messages.append({"role": "user", "content": "<note>Your answer was cut off at the length "
                                          "limit. Continue exactly where it stopped. If you were calling a tool, call "
                                          "it again with less content, in several smaller steps.</note>"})
                    continue
                if not calls:
                    if r["content"].strip():
                        block = self._stop_hook(stop_hooks)
                        if block:
                            stop_hooks += 1
                            self.messages.append({"role": "user", "content": f"<note>{block}</note>"})
                            answer = []
                            continue
                        break
                    empty += 1
                    if empty > 2:
                        self.app.ui.warn("The model gave no answer. Try /model large, or say it another way.")
                        self.stop_reason = "empty"
                        break
                    if empty == 2:
                        self._step_up("it gave no answer")
                    self.messages.append({"role": "user", "content": "<note>You sent an empty answer. Continue the "
                                          "task, or give your final answer.</note>"})
                    continue
                answer, empty = [], 0
                failed = self._run_calls(calls)
                if self.name == "main":            # a closed window or a power cut doesn't lose a long task
                    self.app.session.save(self.messages)
                errors = errors + 1 if failed == len(calls) else 0
                key = json.dumps([[c["name"], c["arguments"]] for c in calls], sort_keys=True)
                repeats = repeats + 1 if key == last_calls else 0
                last_calls = key
                if errors == 3 or repeats == 2:
                    if self._step_up("its tool calls keep failing" if errors == 3 else "it repeats itself"):
                        errors, repeats = 0, 0
                if errors >= 6 or repeats >= 4:
                    self.app.ui.warn("Stopped: the model is stuck. Try saying it another way, or /model large.")
                    self.stop_reason = "stuck"
                    break
            else:
                self.app.ui.warn(f"{self._tag()}Stopped after {self.max_steps} steps. Say 'continue' to go on.")
                self.stop_reason = "max_steps"
        except (Cancelled, KeyboardInterrupt):
            self.cancel.set()
            self._close_calls("[stopped by the user]")
            raise Cancelled()
        except BaseException:
            self._close_calls("[not run: an error stopped the turn]")
            raise
        return "\n".join(answer).strip()

    def _stop_hook(self, count):
        if self.name != "main" or count >= 3:
            return None
        out = self.app.ext.run_hooks("Stop", {"stop_hook_active": count > 0}, cancel=self.cancel)
        return out["block"]

    def _drop_old_thinking(self):
        """Reasoning is only useful within the turn it belongs to."""
        last = max((i for i, m in enumerate(self.messages) if m["role"] == "user"), default=0)
        for m in self.messages[:last]:
            m.pop("thinking", None)

    def _close_calls(self, text):
        """Every tool call needs a result, or the next request is invalid."""
        done = {m["id"] for m in self.messages if m["role"] == "tool"}
        for m in reversed(self.messages):
            if m["role"] == "assistant":
                for c in m.get("tool_calls") or []:
                    if c["id"] not in done:
                        self.messages.append({"role": "tool", "id": c["id"], "name": c["name"], "content": text,
                                              "error": True})
                break

    def _step_up(self, why):
        up = self.app.models.next_up(self.choice)
        if not up:
            return False
        self.app.ui.print(f"{self._tag()}Switching to {self.app.models.spec(up)} ({up}): {why}.", "magenta")
        self.choice = up
        if self.name == "main":
            self.app.models.last = up
        return True

    def _ask(self):
        """One request, falling back to another tier if this model can't run."""
        app, ui = self.app, self.app.ui
        while True:
            md = Markdown(ui) if self.name == "main" and not app.quiet_answer else None
            state = {"text": False, "think": False}

            def on_text(t):
                if md:
                    if not state["text"]:
                        ui.spin_off()
                        if state["think"] and app.config["verbose"]:
                            ui.print()
                        state["text"] = True
                    md.feed(t)
                if app.on_delta and self.name == "main":
                    app.on_delta(t)

            def on_think(t):
                if md and app.config["verbose"]:
                    if not state["think"]:
                        ui.spin_off()
                    ui.write(ui.style(clean(t), "dim"))
                state["think"] = True

            def on_retry(why):
                """The answer starts again from its first word."""
                nonlocal md
                if md and state["text"]:
                    md.end()
                    why += " The unfinished answer above is replaced."
                md = Markdown(ui) if md else None
                state.update(text=False, think=False)
                ui.warn(self._tag() + why)
                if self.name == "main":
                    if app.on_retry:
                        app.on_retry(why)
                    ui.spin(f"{spec} is working")

            spec = app.models.spec(self.choice)
            if self.name == "main":
                ui.spin(f"{spec} is working")
            system = self.system
            messages = ([{"role": "system", "content": system}] if system else []) + self.messages
            sent = self.size(messages) + int(sum(len(json.dumps(t.schema())) for t in self.tools()) / self.ratio)
            try:
                r = app.models.request(self.choice, messages, [t.schema() for t in self.tools()], cancel=self.cancel,
                                       on_text=on_text, on_think=on_think, on_retry=on_retry)
            except ModelError as e:
                if md and state["text"]:
                    md.end()
                if e.kind in ("memory", "missing") and self.choice in app.models.tiers and not app.models.pinned:
                    app.models.failed[self.choice] = str(e)
                    other = app.models.usable(self.choice)
                    if other != self.choice and app.models.spec(other) != spec:
                        ui.warn(f"{e}\n  Using {app.models.spec(other)} ({other}) instead.")
                        self.choice = other
                        continue
                raise
            finally:
                if self.name == "main":
                    ui.spin_off()
            if md and state["text"]:
                md.end()
            if r["in"] > 500 and not any(m.get("images") for m in messages):
                self.ratio = min(5.0, max(2.0, self.ratio * sent / r["in"]))
            return r

    def _calls_in_text(self, content):
        """Small models sometimes write a tool call as text. Accept it only if it is the whole answer."""
        text = content.strip()
        m = re.fullmatch(r"(?:<tool_call>|```(?:json|tool_call)?)\s*(.*?)\s*(?:</tool_call>|```)", text, re.S)
        text = m.group(1) if m else text
        if not text.startswith("{") or not text.endswith("}"):
            return []
        try:
            d = json.loads(text)
        except ValueError:
            return []
        d = d.get("function") if isinstance(d.get("function"), dict) else d
        name, args = d.get("name"), d.get("arguments", d.get("parameters"))
        if not isinstance(name, str) or not isinstance(args, dict) or name not in {t.name for t in self.tools()}:
            return []
        return [{"id": new_id(), "name": name, "arguments": args}]

    # -- tools ----------------------------------------------------------------------
    def _run_calls(self, calls):
        """Run the calls of one answer. Returns how many failed."""
        failed = 0
        agents = [c for c in calls if c["name"] == "task"]
        ready = {}
        if len(agents) > 1 and self.name == "main":       # several sub-agents at once: in parallel
            jobs, ids = [], []
            for c in agents:
                try:
                    a = coerce(self.app.tools["task"], c["arguments"])
                    jobs.append({"prompt": a["prompt"], "agent": a.get("agent_type", "general"),
                                 "model": a.get("model", "auto"), "description": a.get("description", "")})
                    ids.append(c["id"])
                except (ToolError, KeyError) as e:
                    ready[c["id"]] = (f"Error: {e}", True)
            for i, r in zip(ids, self.app.run_agents(jobs, self) if jobs else []):
                ready[i] = (r["text"], not r["ok"])
        for c in calls:
            text, error = ready.get(c["id"]) or self._run_call(c)
            failed += error
            self.messages.append({"role": "tool", "id": c["id"], "name": c["name"],
                                  "content": clip(text, self.max_chars()), "error": error})
        if self.new_images:
            self.messages.append({"role": "user", "content": "<note>The image you asked for.</note>",
                                  "images": self.new_images})
            self.new_images = []
        return failed

    def _run_call(self, call):
        app, ui = self.app, self.app.ui
        if self.cancel.is_set():
            raise Cancelled()
        available = {t.name: t for t in self.tools()}
        tool = available.get(call["name"])
        if not tool:
            why = "is not available in plan mode" if call["name"] in app.tools and app.perms.mode == "plan" \
                else "does not exist"
            ui.print(f"{self._tag()}* {call['name']} {why}", "red")
            return f"Error: the tool {call['name']!r} {why}. Tools: {', '.join(available)}", True
        shown = ""
        try:
            args = coerce(tool, call["arguments"])
            shown = self._describe(tool, args)
            ui.tool(self._tag(), tool.name, shown)
            hook = app.ext.run_hooks("PreToolUse", {"tool_name": tool.name, "tool_input": args}, tool.name, self.cancel)
            if hook["block"]:
                raise ToolError(f"Blocked by a hook: {hook['block']}")
            # A preview reads the file, and its errors quote it: only for files that may be read without asking.
            preview = tool.preview(self, **args) if tool.preview and app.perms.may_read(tool, args) else None
            ok, why = app.perms.check(self, tool, args, preview)
            if not ok:
                ui.print(f"{self._tag()}  not allowed", "yellow")
                return f"Not done. {why}", True
            if preview and self.name == "main" and app.perms.mode in ("acceptEdits", "bypassPermissions"):
                ui.diff(preview[:30])
                if len(preview) > 30:
                    ui.info(f"    ... {len(preview) - 30} more lines")
            if self.name == "main" and tool.name not in ("ask_user", "task", "batch"):
                ui.spin(f"{tool.name} is running")
            try:
                if tool.kind == "edit":            # parallel agents may touch the same file
                    with app.write_lock:
                        text = tool.fn(self, **args)
                else:
                    text = tool.fn(self, **args)
            finally:
                if self.name == "main":
                    ui.spin_off()
            text = str(text)
            if tool.kind in ("web", "mcp"):
                app.session.outside = True
            after = app.ext.run_hooks("PostToolUse", {"tool_name": tool.name, "tool_input": args,
                                                      "tool_response": text[:20_000]}, tool.name, self.cancel)
            extra = "\n".join(x for x in (hook["context"], after["block"], after["context"]) if x)
            if extra:
                text += f"\n<note>{extra.strip()}</note>"
            self._summary(tool, text)
            return text, False
        except Cancelled:
            raise
        except ToolError as e:
            ui.print(f"{self._tag()}  {clip(str(e), 600)}", "red")
            return f"Error: {e}", True
        except Exception as e:                       # whatever goes wrong in a tool, the model hears about it
            ui.print(f"{self._tag()}  {type(e).__name__}: {clip(str(e), 600)}", "red")
            return f"Error: {type(e).__name__}: {e}", True

    @staticmethod
    def _describe(tool, args):
        for key in ("command", "path", "pattern", "url", "query", "name", "source", "description", "question", "id"):
            if args.get(key):
                text = " ".join(visible(args[key]).split())
                return text if len(text) <= 100 else text[:97] + "..."
        return ""

    def _summary(self, tool, text):
        ui, app = self.app.ui, self.app
        if self.name != "main" or tool.name in ("todo_write", "ask_user", "task", "batch"):
            return
        lines = text.strip().split("\n")
        if tool.kind == "command" or tool.kind == "mcp" or app.config["verbose"]:
            count = len(lines) if app.config["verbose"] else 6
            for line in lines[:count]:
                ui.info("    " + line[:300])
            if len(lines) > count:
                ui.info(f"    ... {len(lines) - count} more lines")
        elif tool.kind == "edit":
            ui.info("    " + lines[0][:200])
        else:
            ui.info(f"    {len(lines)} line{'s' if len(lines) != 1 else ''}, {human(len(text))} characters")


