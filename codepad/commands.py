"""The `/` commands."""
import difflib
import getpass
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, files, mcp, memory
from .config import ALIASES, DEFAULTS, MODES, TIERS, parse_setting, valid_name
from .model_file import MODEL_FILE, is_blank, read_models
from .extensions import own_name, scaffold
from .permissions import MODE_LABEL
from .prompts import PROMPT_ALIASES, PROMPTS, UNAVAILABLE, UNAVAILABLE_ALIASES
from .providers import CREDENTIALS, ModelError, set_key
from .session import Session, find_session, list_sessions, purge, read_session, to_text
from .util import HOME, WINDOWS, Cancelled, ToolError, clip, find_program, human, load_json, run_process, split_args, system_program, update_json, write_atomic


class Exit(Exception):
    pass


BUILTIN, GROUPS = {}, ["Conversation", "Models", "Work", "Files", "Extend", "Settings", "Information"]


def command(names, group, hint, text):
    """names: 'clear new reset' - the first is the name, the others are aliases."""
    def register(fn):
        name, *aliases = names.split()
        BUILTIN[name] = {"fn": fn, "group": group, "hint": hint, "text": text, "aliases": aliases}
        for a in aliases:
            BUILTIN[a] = {"alias": name}
        return fn
    return register


def ago(stamp):
    s = max(0, time.time() - stamp)
    return f"{int(s // 60)} min ago" if s < 3600 else f"{int(s // 3600)} h ago" if s < 86400 else f"{int(s // 86400)} days ago"


class Commands:
    def __init__(self, app):
        self.app, self.ui = app, app.ui

    def names(self):
        """For the menu: (name, description)."""
        out = {n: b["text"] for n, b in BUILTIN.items() if "alias" not in b}
        out.update({n: "same as /" + b["alias"] for n, b in BUILTIN.items() if "alias" in b})
        out.update({n: p[0] for n, p in PROMPTS.items()})
        out.update({n: "same as /" + p for n, p in PROMPT_ALIASES.items()})
        out.update({n: "from an MCP server" for n in self.app.mcp.prompts()})
        out.update({n: c.description for n, c in self.app.ext.commands.items() if c.user_can_use and n not in BUILTIN})
        return sorted(out.items())

    def run(self, line):
        """Run one `/` line."""
        name, _, rest = line[1:].partition(" ")
        if "\n" in name:
            name, _, more = line[1:].partition("\n")
            rest = more
        name, rest = name.lower(), rest.strip()
        entry = BUILTIN.get(name)
        if entry:
            entry = BUILTIN[entry["alias"]] if "alias" in entry else entry
            return entry["fn"](self, rest)
        custom = self.app.ext.commands.get(name)
        if custom and custom.user_can_use:
            return self.app.run_custom(custom, rest)
        name = PROMPT_ALIASES.get(name, name)
        if name in PROMPTS:
            _, _, tier, prompt = PROMPTS[name]
            text = prompt.replace("$ARGUMENTS", rest or "").strip()
            return self.app.turn(text, None if self.app.models.pinned else tier, shown=f"/{name} {rest}".strip())
        prompts = self.app.mcp.prompts()
        if name in prompts:
            server, prompt = prompts[name]
            text = self.app.mcp.get_prompt(server, prompt, split_args(rest))
            self.app.session.outside = True
            return self.app.turn(text, expand=False, shown=line)
        name = UNAVAILABLE_ALIASES.get(name, name)
        if name in UNAVAILABLE:
            why, instead = UNAVAILABLE[name]
            self.ui.print(f"/{name} exists in Claude Code, but it {why}." + (f"\nInstead: {instead}" if instead else ""))
            return None
        near = difflib.get_close_matches(name, [n for n, _ in self.names()], 3, 0.6)
        self.ui.print(f"Unknown command /{name}." + (f" Did you mean {', '.join('/' + n for n in near)}?" if near else "")
                      + " Type /help for the list.")
        return None

    # helper for "<command> new <name> [--project]"
    def make(self, kind, words):
        project = "--project" in words
        words = [w for w in words if w != "--project"]
        if len(words) != 1:
            raise ToolError(f"Use: new <name> [--project]   (creates a {kind.replace('jstool', 'tool')} for all projects, or only this one)")
        folder = self.app.config.project_dir if project else HOME
        if project and not self.app.config.trusted:
            raise ToolError("Trust this folder first: /reload-skills")
        name = valid_name(words[0])
        if project:
            with self.app.config.own_change():
                path = scaffold(kind, name, folder)
        else:
            path = scaffold(kind, name, folder)
        self.ui.print(f"Created {path}\nEdit it, then run /reload-skills to load it.")


# -- conversation --------------------------------------------------------------------
@command("help ?", "Information", "[command]", "Show the commands")
def help_(c, rest):
    ui = c.ui
    if rest:
        name = rest.lstrip("/").lower()
        entry = BUILTIN.get(name)
        if entry:
            name = entry.get("alias", name)
            entry = BUILTIN[name]
            ui.print(f"/{name} {entry['hint']}\n  {entry['text']}" + (
                f"\n  Also: {', '.join('/' + a for a in entry['aliases'])}" if entry["aliases"] else ""))
        elif PROMPT_ALIASES.get(name, name) in PROMPTS:
            p = PROMPTS[PROMPT_ALIASES.get(name, name)]
            ui.print(f"/{name} {p[1]}\n  {p[0]} (uses the {p[2]} model)")
        else:
            c.run("/" + name) if name in UNAVAILABLE else ui.print(f"No command /{name}")
        return
    for group in GROUPS:
        ui.print("\n" + group, "bold")
        ui.table([(f"/{n} {b['hint']}".strip(), b["text"]) for n, b in sorted(BUILTIN.items())
                  if b.get("group") == group])
    ui.print("\nReady-made tasks", "bold")
    ui.table([(f"/{n} {p[1]}".strip(), p[0]) for n, p in sorted(PROMPTS.items())])
    own = [x for x in c.app.ext.commands.values() if x.user_can_use]
    if own or c.app.mcp.prompts():
        ui.print("\nYour commands", "bold")
        ui.table([(f"/{x.name} {x.hint}".strip(), f"{x.description} ({x.source})") for x in own] +
                 [(f"/{n}", str(p.get("description") or "")) for n, (_, p) in c.app.mcp.prompts().items()])
    ui.print("\nIn a message", "bold")
    ui.table([("@file  @folder  @*.py", "attach files; @\"name with spaces\"; @app.py#L10-20 for lines; images too"),
              ("@https://...  @agent", "attach a web page; ask for a sub-agent"),
              ("!command", "run a command yourself and show the output to the model"),
              ("#note", "add a note to the project's CODEPAD.md"),
              ("line \\", "a line ending in space and \\ continues on the next line")])


@command("exit quit", "Conversation", "", "Leave Codepad-CLI")
def exit_(c, rest):
    raise Exit()


@command("clear new reset", "Conversation", "[name]", "Start a new conversation (the old one stays in /resume)")
def clear(c, rest):
    if rest:
        c.app.session.name = rest[:200]
    c.app.session.save(c.app.main.messages)
    c.app.new_session()
    c.ui.print("New conversation.")


@command("compact", "Conversation", "[what to keep]", "Summarise the conversation to free space")
def compact(c, rest):
    before = c.app.context_percent()
    c.app.cancel.clear()
    c.app.main.choice = c.app.models.pinned or c.app.models.usable(c.app.models.last)
    c.ui.spin("summarising")
    try:
        done = c.app.main.compact(rest)
    finally:
        c.ui.spin_off()
    c.app.session.save(c.app.main.messages)
    c.ui.print(f"Context: {before}% before, {c.app.context_percent()}% now." if done else "There is too little to summarise.")


@command("autocompact", "Settings", "[percent|auto]", "How full the context may get before it is summarised")
def autocompact(c, rest):
    if rest:
        value = DEFAULTS["autoCompact"] if rest == "auto" else rest.rstrip("%")
        c.app.config.save("autoCompact", int(value) if str(value).isdigit() else value)
    c.ui.print(f"The conversation is summarised at {c.app.config['autoCompact']}% of the context.")


@command("context", "Information", "", "Show what fills the context")
def context(c, rest):
    app, main = c.app, c.app.main
    size = main.ctx()
    rows, total = [], 0
    tools = sum(len(json.dumps(t.schema())) for t in main.tools() if not t.source.startswith("mcp")) / main.ratio
    extra = sum(len(json.dumps(t.schema())) for t in main.tools() if t.source.startswith("mcp")) / main.ratio
    parts = [("System prompt and notes", len(main.system) / main.ratio), ("Tools", tools), ("MCP tools", extra)]
    for role, label in (("user", "Your messages and files"), ("assistant", "Answers"), ("tool", "Tool results")):
        parts.append((label, main.size([m for m in main.messages if m["role"] == role])))
    for label, n in parts:
        total += n
        rows.append((label, human(n), "#" * round(n * 40 / size)))
    c.ui.print(f"Context of {app.models.spec(main.choice)}: about {human(total)} of {human(size)} tokens "
               f"({int(total * 100 // size)}%)", "bold")
    c.ui.table(rows)


@command("resume continue", "Conversation", "[number|name|id]", "Continue an earlier conversation")
def resume(c, rest):
    rows = [s for s in list_sessions(c.app.sessions_dir)][:20]
    if not rest:
        if not rows:
            c.ui.print("No saved conversations in this folder.")
            return
        c.ui.table([(str(i), s["name"] or s["title"] or s["id"], f"{ago(s['updated'])}, {s['count']} messages")
                    for i, s in enumerate(rows, 1)])
        rest = c.ui.ask("Number to continue (Enter to cancel): ") or ""
        if not rest:
            return
    session = Session.load(c.app.sessions_dir, find_session(c.app.sessions_dir, rest))
    c.app.session.save(c.app.main.messages)
    c.app.new_session(session)
    c.ui.print(f"Continuing: {session.name or session.id} ({len(session.messages)} messages)")
    last = next((m["content"] for m in reversed(session.messages) if m["role"] == "assistant" and m.get("content")), "")
    if last:
        c.ui.info(clip(last, 600))


@command("branch fork", "Conversation", "[name]", "Copy the conversation, to try something else")
def branch(c, rest):
    c.app.session.save(c.app.main.messages)
    copy = Session(c.app.sessions_dir, c.app.root)
    copy.name = rest or f"{c.app.session.name or 'conversation'} (branch)"
    copy.messages = json.loads(json.dumps(c.app.main.messages))
    copy.outside = c.app.session.outside
    old = c.app.session
    c.app.new_session(copy)
    c.app.session.save(c.app.main.messages)
    c.ui.print(f"Now in the branch '{copy.name}'. The original stays in /resume as {old.name or old.id}. "
               "Files on disk are shared by both.")


@command("rename", "Conversation", "[name]", "Name this conversation")
def rename(c, rest):
    if not rest:
        text = to_text(c.app.main.messages, tools=False)[:3000]
        r = c.app.models.request("small", [{"role": "user", "content": "Give this conversation a title of 2 to 5 words. "
                                            "Answer with the title only.\n\n" + text}], max_out=200, effort="off")
        rest = " ".join(r["content"].split()).strip("\"'*.")[:60]
    c.app.session.name = rest[:200]
    c.app.session.save(c.app.main.messages)
    c.ui.print(f"Name: {c.app.session.name}")


@command("rewind undo checkpoint", "Conversation", "[number]", "Undo file changes and messages back to an earlier point")
def rewind(c, rest):
    app, turns = c.app, c.app.checkpoints.turns
    if not turns:
        c.ui.print("Nothing to undo in this conversation.")
        return
    first = max(0, len(turns) - 15)
    if not rest:
        c.ui.table([(str(i + 1), t["prompt"], f"{len({s['path'] for s in t['steps']})} files, {ago(t['time'])}")
                    for i, t in enumerate(turns) if i >= first])
        rest = c.ui.ask("Go back to before which message? (Enter to cancel): ") or ""
        if not rest:
            return
    if not rest.isdigit() or not 0 < int(rest) <= len(turns):
        raise ToolError("Give a number from the list")
    n = int(rest) - 1
    target = turns[n]
    what = (c.ui.ask("Undo b = both, f = files only, m = messages only [b]: ") or "b").lower()[:1] \
        if c.ui.interactive else "b"
    if what not in "bfm":
        return
    if what in "bm":
        if target["epoch"] == app.main.epoch and target["index"] <= len(app.main.messages):
            del app.main.messages[target["index"]:]
            app.main._edited()
        else:
            c.ui.warn("The conversation was summarised since then, so only files can go back.")
            what = "f" if what == "b" else ""
    if what in ("b", "f"):
        with app.config.own_change():
            done = app.checkpoints.undo_to(n)
        app.main.read_state.clear()
        c.ui.print("\n".join(done) or "No files had changed.")
    elif what == "m":
        c.ui.print("Messages removed. Files stay as they are.")
    app.session.save(app.main.messages)
    c.ui.info("Changes made by commands (run_command) can't be undone here.")


@command("btw", "Conversation", "<question>", "Ask a side question without adding it to the conversation")
def btw(c, rest):
    if not rest:
        raise ToolError("Use: /btw <question>")
    c.ui.print(c.app.btw(rest))


@command("recap", "Conversation", "", "One-line summary of this conversation")
def recap(c, rest):
    if not c.app.main.messages:
        c.ui.print("Nothing has happened yet.")
        return
    c.ui.print(c.app.btw("Say in one or two sentences what we did in this conversation and what is left to do."))


@command("copy", "Conversation", "[N]", "Copy the last answer (or the Nth-last) to the clipboard")
def copy(c, rest):
    answers = [m["content"] for m in c.app.main.messages if m["role"] == "assistant" and m.get("content")]
    n = int(rest) if rest.isdigit() and int(rest) else 1
    if len(answers) < n:
        raise ToolError("There is no such answer")
    text = answers[-n]
    for cmd, enc in (([system_program("clip")], "utf-16") if WINDOWS else (["pbcopy"], "utf-8"), (["wl-copy"], "utf-8"),
                     (["xclip", "-selection", "clipboard"], "utf-8")):
        if shutil.which(cmd[0]):
            if subprocess.run(cmd, input=text.encode(enc), stderr=subprocess.DEVNULL).returncode == 0:
                c.ui.print(f"Copied {len(text)} characters.")
                return
    c.ui.print("No clipboard program was found. Here is the text:\n" + text)


@command("export", "Conversation", "[file]", "Save the conversation as Markdown")
def export(c, rest):
    name = rest.strip('"') or f"codepad-{c.app.session.id}.md"
    path = c.app.perms.resolve(name)
    if path.exists():
        raise ToolError(f"{path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(to_text(c.app.main.messages), "utf-8")
    c.ui.print(f"Saved {path}")


# -- models ---------------------------------------------------------------------------
@command("model", "Models", "[auto|small|medium|large|name|tier=name]", "Choose the model, or let Codepad-CLI choose")
def model(c, rest):
    m, ui = c.app.models, c.ui
    if not rest:
        ui.print(f"Now: {m.pinned or 'auto (Codepad-CLI picks by task)'}", "bold")
        choices = [("auto", "small tasks use the small model, hard ones the large model")]
        choices += [(t, f"{m.tiers.get(t)}   (like {n.title()})") for t, n in zip(TIERS, ("haiku", "sonnet", "opus"))]
        choices += [(x["name"], f"{x['size'] / 1e9:.1f} GB" + (", cloud" if x["remote"] else ""))
                    for x in m.installed if x["name"] not in m.embeds]
        ready = [p.name for p in m.providers.values() if p.name != "ollama" and p.key()]
        ui.table([(str(i), n, t) for i, (n, t) in enumerate(choices, 1)])
        ui.info("Other providers: /model <provider>/<model>, for example /model vllm/<name>. "
                + (f"With a key: {', '.join(ready)}. " if ready else "") + "/models <provider> lists theirs.")
        ui.info(f"Change one tier: /model large=<name>, or empty it: /model large=   (saved in {MODEL_FILE})")
        answer = ui.ask("Number or name (Enter to keep): ") or ""
        if not answer:
            return
        rest = choices[int(answer) - 1][0] if answer.isdigit() and 0 < int(answer) <= len(choices) else answer
    tier, eq, name = rest.partition("=")
    tier = ALIASES.get(tier.strip().lower(), tier.strip().lower())
    if eq and tier in TIERS + ("embed",):
        name = name.strip()
        if is_blank(name):
            name = ""
        elif tier == "embed":
            provider, model_name = m.split(name)
            if provider.name == "ollama" and not m._installed(model_name):
                raise ToolError(f"{model_name} is not installed. Install it with: ollama pull {model_name}")
        else:
            name = m.validate(name)
        new = {tier: name}
        if name and tier in TIERS and not any(t in read_models() for t in TIERS):
            # The first choice changes one tier only: keep what the others use now.
            new.update({t: n for t, n in m.tiers.items() if t != tier and m._installed(n)})
        c.app.config.save("models", new)
        m.refresh()
        c.app.build_tools()
        ui.print(f"{tier} is now {m.tiers.get(tier, name) or 'chosen automatically'}")
        return
    chosen = m.set_model(rest)
    ui.print(f"Model: {chosen}" + (f" ({m.spec(chosen)})" if chosen in TIERS else "") +
             (" - Codepad-CLI picks by task" if chosen == "auto" else ""))
    if chosen not in TIERS and chosen != "auto" and not m.split(chosen)[0].local:
        ui.warn("This model is not on your computer: messages and files are sent to its provider, who may charge you. "
                "/model auto goes back to Ollama.")


@command("models", "Models", "[provider]", "List the models you can use")
def models_(c, rest):
    m = c.app.models
    if rest:
        if rest not in m.providers:
            raise ToolError(f"Unknown provider {rest}. Providers: {', '.join(m.providers)}")
        try:
            rows = m.providers[rest].models(15)
        except ModelError as e:
            raise ToolError(str(e))
        for x in rows[:200]:
            c.ui.print(f"  {rest}/{x['name']}" if rest != "ollama" else f"  {x['name']}")
        c.ui.info(f"{len(rows)} models. Use one with /model {rest + '/' if rest != 'ollama' else ''}<name>")
        return
    c.app.config.load()                      # models.yaml may have been edited
    m.refresh()
    c.app.build_tools()
    if m.offline:
        c.ui.warn(m.offline)
    uses = {}
    for t, n in m.tiers.items():
        uses.setdefault(n, []).append(t)
    rows = []
    for x in m.installed:
        try:
            i = m.providers["ollama"].info(x["name"])
        except ModelError:
            continue
        able = [w for w, on in (("tools", i["tools"]), ("vision", i["vision"]), ("thinking", i["thinking"]),
                                ("embedding only", not i["chat"])) if on]
        rows.append((x["name"], f"{x['size'] / 1e9:.1f} GB", f"{human(i['ctx'])} context", ", ".join(able),
                     "/".join(uses.get(x["name"], [])) or ("search" if not i["chat"] else "")))
    c.ui.table(rows)
    c.ui.info(f"Choose which one does what in {MODEL_FILE}, then run /models again.")
    c.ui.print("\nOther providers (optional)", "bold")
    c.ui.table([(p.name, p.base, "on this computer or network" if p.local else "key saved" if p.key() else
                 f"needs a key: /login {p.name}") for p in m.providers.values() if p.name != "ollama"])


@command("router", "Models", "[hybrid|rules|off]", "How Codepad-CLI picks a model in auto mode")
def router(c, rest):
    if rest.startswith("test "):
        tier, why = c.app.models.route(rest[5:], quiet=True)
        c.ui.print(f"{tier}: {c.app.models.spec(tier)} ({why})")
        return
    if rest:
        c.app.config.save("router", rest)
    c.ui.print(f"Router: {c.app.config['router']}. Try it without running anything: /router test <request>")


@command("effort think", "Models", "[auto|off|low|medium|high|xhigh|max]", "How much the model thinks first")
def effort(c, rest):
    if rest and rest != "status":
        c.app.config.save("effort", {"on": "high"}.get(rest, rest))
    c.ui.print(f"Effort: {c.app.config['effort']}" + (" (the large model thinks, the others answer at once)"
                                                      if c.app.config["effort"] == "auto" else ""))


@command("fast", "Models", "[on|off]", "Use only the small, fast model")
def fast(c, rest):
    on = rest != "off" if rest else c.app.models.pinned != "small"
    c.app.models.pinned = "small" if on else None
    c.ui.print(f"Fast mode {'on: ' + c.app.models.spec('small') if on else 'off: Codepad-CLI picks by task'}")


@command("login", "Models", "[provider]", "Save an API key for an optional provider")
def login(c, rest):
    m = c.app.models
    if not rest:
        c.ui.print("Ollama needs no login. Optional providers:")
        c.ui.table([(p.name, "key saved" if p.key() else "no key", p.key_env or "") for p in m.providers.values()
                    if p.name != "ollama"])
        rest = c.ui.ask("Provider (Enter to cancel): ") or ""
        if not rest:
            return
    if len(rest.split()) > 1:
        raise ToolError("Type only the provider's name. The key is asked for next, so that it isn't shown or saved in "
                        "the history.")
    p = m.providers.get(rest)
    if not p:
        raise ToolError(f"Unknown provider {rest}. Providers: {', '.join(m.providers)}")
    if not c.ui.interactive:
        raise ToolError(f"Set the environment variable {p.key_env} instead")
    key = getpass.getpass(f"API key for {rest} (not shown): ").strip()
    if not key:
        return
    set_key(rest, key)
    try:
        c.ui.print(f"Saved. {len(p.models(15))} models: /models {rest}")
    except ModelError as e:
        c.ui.warn(f"Saved, but the test failed: {e}")
    if os.environ.get(p.key_env or ""):
        c.ui.warn(f"The environment variable {p.key_env} is set and is used instead of the saved key.")


@command("logout", "Models", "<provider>", "Delete a saved API key")
def logout(c, rest):
    if rest not in c.app.models.providers:
        raise ToolError("Use: /logout <provider>")
    set_key(rest, None)
    c.ui.print(f"The saved key for {rest} was deleted.")


# -- work ---------------------------------------------------------------------------------
@command("plan", "Work", "[task]", "Plan mode: study and plan, change nothing")
def plan(c, rest):
    app = c.app
    app.perms.mode = "plan"
    if not rest:
        c.ui.print("Plan mode is on. /mode default turns it off.")
        return
    answer = app.turn(rest, None if app.models.pinned else "large")
    if not answer or not c.ui.interactive:
        return
    say = (c.ui.ask("\nDo it? y = yes, a = yes and accept edits, n = stay in plan mode: ") or "n").lower()
    if say in ("y", "yes", "a"):
        app.perms.mode = "acceptEdits" if say == "a" else "default"
        app.turn("The plan is approved. Carry it out now, step by step.", app.main.choice)


@command("mode", "Settings", "[default|acceptEdits|plan|dontAsk|bypassPermissions]", "When Codepad-CLI asks for permission")
def mode(c, rest):
    p = c.app.perms
    if rest:
        want = next((m for m in MODES if m.lower() == rest.lower()), None)
        if not want:
            raise ToolError("Modes: " + ", ".join(MODES))
        if want == "bypassPermissions":
            c.ui.warn("The model could then run any command and change any file without asking.")
            if not c.ui.confirm("Are you sure?"):
                return
            p.allow_bypass = True
        p.mode = want
    c.ui.print(f"Mode: {p.mode} ({MODE_LABEL[p.mode]})")


@command("batch", "Work", "<instruction> | run <file>", "Split big work into parts and do them in parallel")
def batch(c, rest):
    app, ui = c.app, c.ui
    if not rest:
        raise ToolError("Use: /batch <instruction>, or /batch run <file with one task per line>")
    if rest.startswith("run "):
        path = app.perms.resolve(rest[4:].strip().strip('"').lstrip("@"), must_exist=True)
        units = batch_file(app, path)
    else:
        app.cancel.clear()
        blocks, _, _ = files.expand_mentions(app, rest, app.attach_limit())
        units = app.plan_batch("\n\n".join([rest] + blocks + app.take_piped()))
    if not units:
        raise ToolError("The model found no units of work. Describe the task in more detail.")
    ui.print(f"\n{len(units)} unit{'s' if len(units) > 1 else ''} of work:", "bold")
    for i, u in enumerate(units, 1):
        ui.print(f"  {i}. {u['title']}  [{u['size']}: {app.models.spec(u['size'])}]")
        if u["files"]:
            ui.info("     " + ", ".join(u["files"][:8]))
    old = app.perms.mode
    if ui.interactive:
        say = (ui.ask("Start? y = yes, a = yes and accept file edits, n = no: ") or "n").lower()
        if say not in ("y", "yes", "a"):
            return
        if say == "a":
            app.perms.mode = "acceptEdits"
    app.checkpoints.begin("/batch " + rest, len(app.main.messages), app.main.epoch)
    try:
        app.cancel.clear()
        results = app.run_batch(units)
    finally:
        app.perms.mode = old
    ui.print("\nBatch result", "bold")
    report = []
    for u, r in zip(units, results):
        ui.print(f"  {'done  ' if r['ok'] else 'FAILED'}  {u['title']}  ({r['model']})", "green" if r["ok"] else "red")
        ui.info("    " + clip(" ".join(r["text"].split()), 300))
        report.append(f"{u['title']}: {'done' if r['ok'] else 'FAILED'}. {clip(r['text'], 800)}")
    changed = app.checkpoints.changed(len(app.checkpoints.turns) - 1)
    if changed:
        ui.info(f"{len(changed)} files changed. See /diff; undo with /rewind.")
    app.add_note("/batch " + rest, "Batch result:\n" + "\n".join(report))
    return "\n".join(report) if all(r["ok"] for r in results) else None


def batch_file(app, path):
    """One task per line, or a JSON list of tasks."""
    text = files.read_text(path)[0]
    if path.suffix.lower() == ".json":
        try:
            rows = json.loads(text)
        except ValueError as e:
            raise ToolError(f"{path.name} is not valid JSON: {e}")
    else:
        rows = [l.strip() for l in text.split("\n") if l.strip() and not l.strip().startswith("#")]
    if not isinstance(rows, list):
        raise ToolError("The file must hold a list of tasks")
    units = []
    for r in rows:
        r = {"prompt": r} if isinstance(r, str) else r
        if not isinstance(r, dict) or not r.get("prompt"):
            raise ToolError("Every task needs a \"prompt\"")
        size = r.get("size") or app.models.route(str(r["prompt"]), quiet=True)[0]
        if size not in TIERS:
            size = app.models.tier_of(size)
        units.append({"title": str(r.get("title") or r["prompt"])[:80], "prompt": str(r["prompt"]),
                      "files": [str(f) for f in r.get("files") or []], "size": size})
    return units


@command("background bg", "Work", "<task>", "Give a task to a sub-agent and keep working")
def background(c, rest):
    if not rest:
        raise ToolError("Use: /background <task>")
    job = c.app.start_background(rest)
    c.ui.print(f"{job['name']} started on {job['model']}. See /tasks. It waits for you here if it needs permission.")


@command("subtask", "Work", "<task>", "Like /background, but the sub-agent knows this conversation")
def subtask(c, rest):
    if not rest:
        raise ToolError("Use: /subtask <task>")
    job = c.app.start_background(rest, copy_history=True)
    c.ui.print(f"{job['name']} started on {job['model']}, with this conversation. See /tasks.")


@command("tasks bashes", "Work", "[id]", "Background agents and commands")
def tasks(c, rest):
    app = c.app
    if rest in app.jobs:
        job = app.jobs[rest]
        c.ui.print(f"{rest}: {job['state']}\n" + "\n".join(job["log"][-40:]) + ("\n\n" + job["result"] if job["result"] else ""))
        return
    if rest:
        c.ui.print(app.background.output(rest, everything=True))
        return
    rows = [(n, j["state"], clip(j["prompt"], 70)) for n, j in app.jobs.items()]
    rows += [(n, "running" if j["proc"].poll() is None else f"exit code {j['proc'].poll()}", j["command"][:70])
             for n, j in app.background.jobs.items()]
    c.ui.table(rows) if rows else c.ui.print("Nothing runs in the background.")


@command("stop", "Work", "<id|all>", "Stop a background agent or command")
def stop(c, rest):
    app = c.app
    names = list(app.jobs) + list(app.background.jobs) if rest == "all" else [rest]
    for n in names:
        if n in app.jobs:
            app.jobs[n]["cancel"].set()
            c.ui.print(f"Stopping {n}")
        else:
            c.ui.print(app.background.stop(n))


@command("goal", "Work", "[condition|clear]", "Keep working until a condition is met")
def goal(c, rest):
    app = c.app
    if not rest:
        c.ui.print(f"Goal: {app.session.goal or 'none'}")
        return
    if rest.lower() in ("clear", "stop", "off", "reset", "none", "cancel"):
        app.session.goal = ""
        c.ui.print("Goal cleared.")
        return
    app.session.goal = rest
    text = f"Work until this goal is reached, and prove it with a tool result: {rest}"
    for i in range(10):
        app.turn(text, expand=not i, shown=rest if not i else "continue")   # later texts hold the model's words
        met, why = app.goal_met(rest)
        c.ui.print(f"Goal {'reached' if met else 'not reached yet'}: {why}", "green" if met else "yellow")
        if met:
            app.session.goal = ""
            app.session.save(app.main.messages)
            return
        text = f"The goal is not reached yet: {why}\nGoal: {rest}\nContinue."
    c.ui.warn("Stopped after 10 rounds. Use /goal again to go on.")


@command("loop proactive", "Work", "[5m] <message or /command>", "Repeat a message until you press Ctrl+C")
def loop(c, rest):
    m = re.match(r"(\d+)\s*([smh])\s+(.*)", rest, re.S)
    seconds, text = (int(m.group(1)) * {"s": 1, "m": 60, "h": 3600}[m.group(2)], m.group(3)) if m else (600, rest)
    if not text or seconds < 1 or re.match(r"/(loop|proactive)\b", text):
        raise ToolError("Use: /loop 5m <message or /command>")
    n = 0
    while True:
        n += 1
        c.ui.print(f"\nRound {n} (every {seconds} seconds, Ctrl+C stops)", "magenta")
        if text.startswith("/"):
            c.run(text)
        else:
            c.app.turn(text)
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            c.ui.spin(f"next round in {int(end - time.monotonic())}s")
            time.sleep(0.2)
        c.ui.spin_off()


@command("todos", "Work", "", "Show the task list")
def todos(c, rest):
    c.app.show_todos() if c.app.session.todos else c.ui.print("The task list is empty.")


# -- files -----------------------------------------------------------------------------------
@command("diff", "Files", "", "Show file changes made in this conversation")
def diff(c, rest):
    app, shown = c.app, 0
    for path, old in app.checkpoints.changed().items():
        p = Path(path)
        try:
            if old and old.is_dir() or p.is_dir():
                if old:
                    c.ui.print(f"  deleted folder {app.perms.rel(p)}")
                continue
            before = files.read_text(old)[0] if old else ""
            after = files.read_text(p)[0] if p.is_file() else ""
        except (ToolError, OSError) as e:
            c.ui.print(f"  {app.perms.rel(p)}: {e}")
            continue
        if before != after or not p.exists() and old:
            shown += 1
            c.ui.print(f"\n{app.perms.rel(p)}" + ("" if p.exists() else " (deleted)") + ("" if old else " (new)"), "bold")
            c.ui.diff(list(difflib.unified_diff(before.split("\n"), after.split("\n"), lineterm="", n=2))[2:])
    if not shown:
        c.ui.print("Codepad-CLI's tools changed no files in this conversation. For everything else: !git diff")


@command("add-dir", "Files", "<folder>", "Also allow work in another folder")
def add_dir(c, rest):
    if not rest:
        c.ui.print("\n".join(map(str, [c.app.root] + c.app.extra_roots)))
        return
    p = c.app.add_root(rest.strip('"'))
    if p:
        c.app.main.system = c.app.system_prompt()
        c.ui.print(f"Added {p} for this session. Keep it: /config additionalDirectories=[...]")


@command("cd", "Files", "<folder>", "Change the project folder (starts a new conversation)")
def cd(c, rest):
    text = re.sub(r"^/d\s+", "", rest, flags=re.I).strip().strip('"')
    if not text:
        c.ui.print(str(c.app.root))
        return
    p = Path(os.path.expanduser(text))
    p = (p if p.is_absolute() else c.app.root / p).resolve()
    if not p.is_dir():
        raise ToolError(f"Folder not found: {p}")
    c.app.session.save(c.app.main.messages)
    c.app.open(p)
    c.ui.print(f"Now in {p}")


@command("memory", "Files", "[note | forget [all]]", "Show what is read at every start, add a note, or forget saved facts")
def memory_(c, rest):
    if rest in ("forget", "forget all"):
        done = memory.forget(c.app, rest == "forget all")
        c.ui.print("The saved facts are deleted." if done else "There are no saved facts.")
        return
    if rest:
        add_note(c, rest)
        return
    found = c.app.notes()
    for p, text in found:
        c.ui.print(f"\n{p}", "bold")
        c.ui.print(text)
    if not found:
        c.ui.print("No notes yet. /init studies this project and saves notes; '#text' adds one note.")


def add_note(c, text):
    """'#text': project note. '#!text': note for all projects."""
    note = text.lstrip("!").strip()
    if text.startswith("!"):
        path = HOME / "CODEPAD.md"
        path.parent.mkdir(parents=True, exist_ok=True)
    else:
        path = memory.notes_file(c.app)
    old, newline = files.read_text(path)[:2] if path.exists() else ("# Notes for Codepad-CLI\n", "\n")
    new = (old.rstrip("\n") + f"\n- {note}\n").replace("\n", newline)       # keep the file's line endings
    if text.startswith("!"):
        write_atomic(path, new.encode("utf-8"))
    else:
        memory.write(c.app, path, new)
    c.app.main.system = c.app.system_prompt()
    c.ui.print(f"Saved in {path}")


# -- extend -------------------------------------------------------------------------------------
@command("tools", "Extend", "[new <name> | on <name> | off <name>]", "List tools, or add your own")
def tools_(c, rest):
    words, cfg = rest.split(), c.app.config
    if words[:1] == ["new"]:
        names, js = [w for w in words[1:] if w != "--js"], "--js" in words
        if names and names[0].endswith((".js", ".py")):
            names[0], js = names[0][:-3], names[0].endswith(".js")
        c.make("jstool" if js else "tool", names)
        return
    if len(words) == 2 and words[0] in ("on", "off"):
        off = [t for t in cfg["disabledTools"] if t != words[1]] + ([words[1]] if words[0] == "off" else [])
        if words[0] == "off" and words[1] not in c.app.tools:
            raise ToolError(f"No tool {words[1]}")
        cfg.save("disabledTools", off)
        c.app.build_tools()
        c.ui.print(f"{words[1]} is {words[0]}")
        return
    c.ui.table([(t.name, "free" if t.read_only and t.kind in ("read", "other") else "asks", t.source,
                 t.description.split("\n")[0][:80]) for t in c.app.tools.values()])
    if cfg["disabledTools"]:
        c.ui.info("Off: " + ", ".join(cfg["disabledTools"]))
    c.ui.info("Add your own: /tools new <name> [--js] [--project]")


@command("mcp", "Extend", "[add|remove|enable|disable|reconnect|log|tools] ...", "MCP servers")
def mcp_(c, rest):
    app, words = c.app, split_args(rest)
    verb, args = (words[0], words[1:]) if words else ("list", [])
    servers = app.mcp.servers
    if verb == "add":
        name, spec, scope = mcp.parse_add(args)
        mcp.add_server(app, name, spec, scope)
        app.mcp.start()
        c.ui.spin(f"connecting to {name}")
        app.mcp.wait(60)
        c.ui.spin_off()
        app.build_tools()
        s = servers.get(name)
        c.ui.print(f"{name}: {s.state}{', ' + str(len(s.tools)) + ' tools' if s.state == 'connected' else ' ' + s.error}"
                   if s else f"Saved {name}")
        return
    if verb == "remove" and args:
        scope = mcp.remove_server(app, args[0])
        s = servers.pop(args[0], None)
        if s:
            s.close()
        app.build_tools()
        c.ui.print(f"Removed {args[0]} ({scope})")
        return
    if verb in ("enable", "disable", "reconnect"):
        names = list(servers) if args[:1] == ["all"] or not args and verb == "reconnect" else args[:1]
        for n in names:
            if n not in servers:
                raise ToolError(f"No MCP server called {n}")
        if not names:
            raise ToolError(f"Use: /mcp {verb} <name|all>")
        if verb != "reconnect":
            off = [n for n in app.config["disabledMcp"] if n not in names] + (names if verb == "disable" else [])
            app.config.save("disabledMcp", off, "private")
        for n in names:
            app.mcp.restart(n)
        c.ui.spin("connecting")
        app.mcp.wait(60)
        c.ui.spin_off()
        app.build_tools()
    elif verb == "log" and args and args[0] in servers:
        c.ui.print("\n".join(servers[args[0]].log[-50:]) or "The server wrote nothing.")
        return
    elif verb == "tools" and args and args[0] in servers:
        c.ui.table([(str(t.get("name")), str(t.get("description") or "").split("\n")[0][:90])
                    for t in servers[args[0]].tools])
        return
    elif verb != "list":
        raise ToolError("Use: /mcp, /mcp add <name> <command or https://address> [args], /mcp remove|enable|disable|"
                        "reconnect|log|tools <name>")
    app.mcp.wait(2)
    rows = [(s.name, s.state, f"{len(s.tools)} tools, {len(s.prompts)} prompts" if s.state == "connected" else "",
             s.source, s.error[:200]) for s in servers.values()]
    c.ui.table(rows) if rows else c.ui.print(
        "No MCP servers. Example: /mcp add files npx -y @modelcontextprotocol/server-filesystem .")


@command("agents list-agents", "Extend", "[new <name>]", "List sub-agent types, or add your own")
def agents(c, rest):
    words = rest.split()
    if words[:1] == ["new"]:
        c.make("agent", words[1:])
        return
    c.ui.table([(a.name, a.model, a.source, a.description[:90]) for a in c.app.ext.agents.values()])
    c.ui.info("Use one with @name in a message. Add your own: /agents new <name> [--project]")


@command("skills", "Extend", "[new <name>]", "List skills, or add your own")
def skills(c, rest):
    words = rest.split()
    if words[:1] == ["new"]:
        c.make("skill", words[1:])
        return
    rows = [(x.name, x.source, x.description[:100]) for x in c.app.ext.commands.values() if x.is_skill]
    c.ui.table(rows) if rows else c.ui.print("No skills yet. Add one: /skills new <name> [--project]")


@command("skill-doctor", "Extend", "", "What each skill costs in context")
def skill_doctor(c, rest):
    rows = [(x.name, f"{human((len(x.name) + min(200, len(x.description)) + 6) / c.app.main.ratio)} tokens always",
             f"{human(len(x.body) / c.app.main.ratio)} tokens when used") for x in c.app.ext.commands.values() if x.is_skill]
    c.ui.table(rows) if rows else c.ui.print("No skills are installed.")


@command("commands", "Extend", "[new <name>]", "List your own commands, or add one")
def commands_(c, rest):
    words = rest.split()
    if words[:1] == ["new"]:
        if words[1:2] and (words[1].lower() in BUILTIN):
            raise ToolError(f"/{words[1]} is a built-in command; choose another name")
        c.make("command", words[1:])
        return
    rows = [("/" + x.name, x.source, x.description[:90]) for x in c.app.ext.commands.values()]
    c.ui.table(rows) if rows else c.ui.print("No commands of your own yet. Add one: /commands new <name> [--project]")


@command("plugin plugins", "Extend", "[install <folder or git address> | enable|disable|remove <name>]", "Plugins")
def plugin(c, rest):
    words, base = split_args(rest), HOME / "plugins"
    plugins = c.app.ext.plugins
    if not words or words[0] == "list":
        rows = [(n, "on" if p["enabled"] else "off", str(p["path"])) for n, p in plugins.items()]
        c.ui.table(rows) if rows else c.ui.print("No plugins. Install one: /plugin install <folder or git address>")
        return
    if len(words) < 2:
        raise ToolError("Use: /plugin install <folder or git address>, or enable|disable|remove <name>")
    verb, what = words[0], words[1]
    if verb == "install":
        source = Path(os.path.expanduser(what))
        name = valid_name(re.sub(r"\.git$", "", re.split(r"[/\\:]", what.rstrip("/\\"))[-1]))
        target = base / name
        if target.exists():
            raise ToolError(f"{name} is already installed. Remove it first: /plugin remove {name}")
        c.ui.warn("A plugin can run programs on your computer. Install only what you trust.")
        if not c.ui.confirm(f"Install {name} from {what}?"):
            return
        base.mkdir(parents=True, exist_ok=True)
        if source.is_dir():
            shutil.copytree(source, target, symlinks=True)
        elif re.match(r"(https://|git@|ssh://)", what):
            git = find_program("git", c.app.root)
            if not git:
                raise ToolError("git is not installed")
            code, out = run_process([git, "clone", "--depth", "1", "--", what, str(target)], base, 300)
            if code != 0:
                raise ToolError(f"git clone failed: {out.strip()[:500]}")
        else:
            raise ToolError("Give a folder or an https:// git address")
    elif what not in plugins:
        raise ToolError(f"No plugin {what}")
    elif verb == "remove":
        if not c.ui.confirm(f"Delete the plugin {what}?"):
            return
        shutil.rmtree(plugins[what]["path"], onerror=_force)
        update_json(HOME / "plugins.json", lambda d: d.pop(what, None))
    elif verb in ("enable", "disable"):
        update_json(HOME / "plugins.json", lambda d: d.update({what: verb == "enable"}))
    else:
        raise ToolError(f"Unknown: /plugin {verb}")
    c.app.reload()
    c.ui.print("Done. Plugins: " + (", ".join(c.app.ext.plugins) or "none"))


def _force(fn, path, _):
    os.chmod(path, 0o700)                  # git's files are read-only on Windows
    fn(path)


@command("reload-skills reload-plugins reload restart", "Extend", "", "Load changed settings, tools, commands and servers")
def reload(c, rest):
    c.app.reload()
    e = c.app.ext
    c.ui.print(f"Loaded {len(c.app.tools)} tools, {len(e.commands)} commands and skills, {len(e.agents)} agents, "
               f"{sum(s.state == 'connected' for s in c.app.mcp.servers.values())} MCP servers.")


@command("hooks", "Extend", "", "Show the hooks: commands that run at set moments")
def hooks(c, rest):
    rows = [(event, str(g.get("matcher") or "*"), json.dumps(g.get("hooks") or g.get("command"))[:120])
            for event, groups in c.app.ext.hooks.items() for g in groups if isinstance(g, dict)]
    c.ui.table(rows) if rows else c.ui.print(
        "No hooks. Add them under \"hooks\" in settings.json. Events: SessionStart, UserPromptSubmit, PreToolUse, "
        "PostToolUse, Stop, SessionEnd. Exit code 2 blocks the action.")


@command("import", "Extend", "[claude] [--dry-run]", "Bring over CLAUDE.md, commands, skills, agents and MCP servers")
def import_(c, rest):
    app, dry, found = c.app, "--dry-run" in rest, []
    home = Path.home()
    for source, target in ((home / ".claude", HOME), (app.root / ".claude", app.config.project_dir)):
        for kind in ("commands", "agents", "skills"):
            base = source / kind
            for p in sorted(base.rglob("*")) if base.is_dir() else []:
                to = target / kind / p.relative_to(base)
                if p.is_file() and not to.exists():
                    found.append((p, to))
    for source, to in ((home / ".claude" / "CLAUDE.md", HOME / "CODEPAD.md"), (app.root / "CLAUDE.md", app.root / "CODEPAD.md"),
                       (app.root / "AGENTS.md", app.root / "CODEPAD.md")):
        if source.is_file() and not to.exists() and to not in [t for _, t in found]:
            found.append((source, to))
    servers = load_json(home / ".claude.json", {}).get("mcpServers") or {}
    have = load_json(HOME / "mcp.json", {}).get("mcpServers") or {}
    servers = {n: s for n, s in servers.items() if n not in have}
    for p, to in found:
        c.ui.print(f"  {p}  ->  {to}")
    for n in servers:
        c.ui.print(f"  MCP server {n}")
    if not found and not servers:
        c.ui.print("Nothing to import. (.mcp.json files are read without importing.)")
        return
    if dry or not c.ui.confirm("Copy these? Commands and MCP servers can run programs."):
        return
    with app.config.own_change():
        for p, to in found:
            to.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(p, to)
    if servers:
        update_json(HOME / "mcp.json", lambda d: d.setdefault("mcpServers", {}).update(servers))
    app.reload()
    c.ui.print("Imported.")


# -- settings ----------------------------------------------------------------------------------------
@command("config settings", "Settings", "[key=value] [--project]", "Show or change settings")
def config(c, rest):
    cfg = c.app.config
    if not rest:
        c.ui.table([(k, json.dumps(cfg[k])[:100], "" if cfg[k] == DEFAULTS[k] else "(changed)") for k in sorted(DEFAULTS)])
        c.ui.info(f"Files: {HOME / 'settings.json'} (all projects), {cfg.project_dir / 'settings.json'} (this project)")
        return
    scope = "project" if "--project" in rest else "user"
    key, value = parse_setting(rest.replace("--project", "").strip())
    if key in ("permissions", "hooks") and isinstance(value, dict):
        raise ToolError("Use /permissions for rules, and edit settings.json for hooks")
    if key == "permissionMode" and value == "bypassPermissions" and not c.ui.confirm(
            "The model could then run anything without asking, in every project. Are you sure?"):
        return
    cfg.save(key, value, scope)
    if key in ("models", "model", "providers", "ollamaHost", "allowCloud"):
        c.app.models.setup()
    if key == "permissionMode":
        c.app.perms.mode = cfg["permissionMode"]
    if key == "additionalDirectories":
        for d in value:
            c.app.add_root(d)
    c.app.main.max_steps = cfg["maxSteps"]
    c.app.build_tools()
    c.app.main.system = c.app.system_prompt()
    c.ui.print(f"{key} = {json.dumps(cfg[key])}")


@command("permissions allowed-tools", "Settings", "[allow|ask|deny|remove <rule>]", "Rules for what may run")
def permissions(c, rest):
    cfg, p = c.app.config, c.app.perms
    verb, _, rule = rest.partition(" ")
    if verb in ("allow", "ask", "deny") and rule.strip():
        rule = own_name(rule.strip())
        if not re.fullmatch(r"[\w*@-]+(\(.*\))?", rule, re.S):
            raise ToolError("A rule looks like: run_command(git status:*)  write_file(src/**)  web_fetch(example.com)")
        cfg.add_rule(verb, rule)
        c.ui.print(f"{verb}: {rule} (this project)")
        return
    if verb == "remove" and rule.strip():
        gone = cfg.remove_rule(own_name(rule.strip()))
        c.ui.print(f"Removed from {', '.join(gone)}" if gone else "No such rule in your settings.")
        return
    if rest:
        raise ToolError("Use: /permissions allow|ask|deny|remove <rule>")
    c.ui.print(f"Mode: {p.mode} ({MODE_LABEL[p.mode]})")
    rows = [(k, r) for k in ("deny", "ask", "allow") for r in cfg["permissions"][k]] + [
        ("session", r) for r in p.session_allow]
    c.ui.table(rows)
    if p.denied:
        c.ui.print("\nRecently not allowed", "bold")
        for d in p.denied[-8:]:
            c.ui.info("  " + clip(d, 200))
    c.ui.info("Examples: /permissions allow run_command(npm test:*)   /permissions deny read_file(.env)")


@command("output-style", "Settings", "[style]", "How answers are written")
def output_style(c, rest):
    from .app import STYLES
    own = [p.stem for p in (HOME / "output-styles").glob("*.md")]
    if rest:
        if rest not in STYLES and rest not in own:
            raise ToolError(f"Styles: {', '.join(list(STYLES) + own)}")
        c.app.config.save("outputStyle", rest)
        c.app.main.system = c.app.system_prompt()
    c.ui.print(f"Style: {c.app.config['outputStyle']}. Available: {', '.join(list(STYLES) + own)}. "
               f"Your own: {HOME / 'output-styles'}{os.sep}<name>.md")


@command("statusline", "Settings", "[command|off]", "Fill the bottom line with a command's output")
def statusline(c, rest):
    if rest:
        c.app.config.save("statusLine", "" if rest == "off" else rest)
        c.app._run_status_line()
    c.ui.print(f"Status line: {c.app.config['statusLine'] or 'built-in'}")


@command("verbose", "Settings", "", "Show or hide thinking and full tool output")
def verbose(c, rest):
    c.app.config.save("verbose", not c.app.config["verbose"])
    c.ui.print(f"Details are {'shown' if c.app.config['verbose'] else 'hidden'}.")


@command("focus", "Settings", "", "Hide thinking and long tool output")
def focus(c, rest):
    c.app.config.save("verbose", False)
    c.ui.print("Details are hidden. /verbose shows them.")


@command("theme color", "Settings", "[on|off]", "Turn colours on or off for this session")
def theme(c, rest):
    c.ui.color = c.ui.tty and rest != "off" if rest in ("on", "off") else c.ui.color
    c.ui.print(f"Colours are {'on' if c.ui.color else 'off'}. The background and the plain text are your "
               "terminal's own; set NO_COLOR=1 to start without colours.")


@command("keybindings terminal-setup", "Information", "", "Keyboard shortcuts")
def keybindings(c, rest):
    c.ui.table([("Tab", "complete / commands and @ files"), ("Shift+Tab", "switch between asking, accepting edits and planning"),
                ("Up / Down", "earlier messages"), ("Ctrl+R", "search earlier messages"),
                ("Ctrl+J or Esc, Enter", "new line"), ("Ctrl+C", "stop the model; at the prompt, twice leaves"),
                ("Ctrl+D", "leave")])
    try:
        import prompt_toolkit  # noqa: F401
    except ImportError:
        c.ui.warn("Menus and shortcuts need a free package: pip install prompt_toolkit")


@command("sandbox", "Settings", "", "What limits commands")
def sandbox(c, rest):
    c.ui.print("Codepad-CLI has no sandbox: a command you approve runs with your own rights, like one you type yourself. "
               "The file tools stay in the project folder and ask before going outside. To limit commands, use "
               "/permissions deny run_command(...), /tools off run_command, or run Codepad-CLI inside a container.")


@command("privacy-settings", "Information", "", "Where your data goes")
def privacy(c, rest):
    m = c.app.models
    used = {m.split(s)[0].name: m.split(s)[0] for s in list(m.tiers.values()) + ([m.spec(m.pinned)] if m.pinned else [])}
    c.ui.print("Codepad-CLI sends no usage data anywhere. Models in use:")
    c.ui.table([(p.name, p.base, "stays on your computer or network" if p.local else "SENT to this provider")
                for p in used.values()])
    c.ui.info(f"Conversations and file backups: {HOME / 'projects'}. API keys: {CREDENTIALS}. "
              "Web pages, MCP servers and commands you allow can use the internet.")


@command("purge", "Settings", "", "Delete saved conversations and backups of this project")
def purge_(c, rest):
    if c.ui.confirm(f"Delete everything in {c.app.sessions_dir}? /rewind and /resume then lose this project's history."):
        purge(c.app.sessions_dir)
        c.app.new_session()
        c.ui.print("Deleted.")


# -- information ------------------------------------------------------------------------------------------
@command("status", "Information", "", "Version, folder, models and connections")
def status(c, rest):
    app, m = c.app, c.app.models
    c.ui.table([("Codepad-CLI", __version__), ("Folder", str(app.root) + ("" if app.config.trusted else "  (not trusted)")),
                ("Session", f"{app.session.name or '-'} ({app.session.id})"),
                ("Ollama", m.offline or f"{m.providers['ollama'].base}, {len(m.installed)} models"),
                ("Model", f"{m.pinned or 'auto'}")] + [(f"  {t}", m.tiers[t] + (f"  ({m.failed[t][:80]})" if t in m.failed
                                                                                  else "")) for t in TIERS] +
               [("  search", (lambda e: f"{e[1]}" if e else "no embedding model")(m.embed_model())),
                ("Context", f"{human(app.main.ctx())} tokens, {app.context_percent()}% used"),
                ("Permissions", f"{app.perms.mode} ({MODE_LABEL[app.perms.mode]})"),
                ("Tools", str(len(app.tools))),
                ("MCP", ", ".join(f"{s.name}: {s.state}" for s in app.mcp.servers.values()) or "none"),
                ("Settings", ", ".join(app.config.sources) or "defaults")])


@command("usage cost stats", "Information", "", "Tokens used by each model in this session")
def usage(c, rest):
    rows = [(s, f"{u['requests']} requests", f"{human(u['in'])} in", f"{human(u['out'])} out",
             f"{u['out'] / u['seconds']:.1f} tokens/s" if u["seconds"] else "") for s, u in c.app.models.usage.items()]
    c.ui.table(rows) if rows else c.ui.print("No model has been used yet.")
    if any(not c.app.models.split(s)[0].local for s in c.app.models.usage):
        c.ui.info("Paid providers charge by token; see the price list on the provider's site.")
    elif rows:
        c.ui.info("Local models cost nothing.")


@command("insights", "Information", "", "Overview of your saved conversations")
def insights(c, rest):
    rows, tools, days = [], {}, set()
    for folder in (HOME / "projects").glob("*/sessions"):
        found = list_sessions(folder)
        for s in found:
            days.add(time.strftime("%Y-%m-%d", time.localtime(s["updated"])))
            for m in (read_session(folder / s["id"] / "session.json") or {}).get("messages") or []:
                for call in m.get("tool_calls") or []:
                    tools[call["name"]] = tools.get(call["name"], 0) + 1
        if found:
            rows.append((folder.parent.name.rsplit("-", 1)[0], f"{len(found)} conversations", f"last {ago(found[0]['updated'])}"))
    c.ui.table(rows) if rows else c.ui.print("No saved conversations yet.")
    if tools:
        c.ui.print(f"\nActive on {len(days)} days. Most used tools: " + ", ".join(
            f"{n} ({k})" for n, k in sorted(tools.items(), key=lambda t: -t[1])[:8]))


@command("notifications", "Information", "", "Problems and unread results in this session")
def notifications(c, rest):
    app = c.app
    out = [f"MCP server {s.name}: {s.error}" for s in app.mcp.servers.values() if s.state == "failed"]
    out += [f"Model for {t}: {why}" for t, why in app.models.failed.items()]
    out += [f"{n} is {j['state']}" for n, j in app.jobs.items()]
    if app.models.offline:
        out.append(app.models.offline)
    if not app.config.trusted:
        out.append("This folder's own Codepad-CLI settings are not trusted. /reload-skills asks again.")
    c.ui.print("\n".join(out) or "Nothing new.")


@command("doctor", "Information", "", "Check the installation and settings")
def doctor(c, rest):
    app, m, rows = c.app, c.app.models, []
    m.refresh()

    def check(label, ok, text):
        rows.append(("ok" if ok else "PROBLEM", label, text))
    check("Python", sys.version_info >= (3, 9), sys.version.split()[0])
    check("Ollama", not m.offline, m.offline or m.providers["ollama"].base)
    if not m.offline:
        for t in TIERS:
            try:
                provider, name = m.split(m.tiers[t])
                info = provider.info(name)
                check(f"Model {t}", info["tools"], m.tiers[t] + ("" if info["tools"] else " can't use tools"))
            except ModelError as e:
                check(f"Model {t}", False, str(e))
        check("Search model", bool(m.embed_model()), m.embed_model()[1] if m.embed_model() else
              "none; semantic_search is off (ollama pull embeddinggemma-2:740m)")
    share = app.main.overhead() * 100 // max(1, app.main.ctx())
    check("Tool descriptions", share < 60, f"{share}% of the context")
    for s in app.mcp.servers.values():
        check(f"MCP {s.name}", s.state in ("connected", "disabled"), s.state + (f": {s.error}" if s.error else ""))
    for label, module in (("Menus and shortcuts", "prompt_toolkit"), ("PDF files", "pypdf")):
        try:
            __import__(module)
            check(label, True, module)
        except ImportError:
            rows.append(("optional", label, f"pip install {module}"))
    for name in ("git", "gh"):
        rows.append(("ok" if shutil.which(name) else "optional", name, shutil.which(name) or "not installed"))
    c.ui.table(rows)


@command("bug feedback", "Information", "[text]", "Save a report about a problem to a local file")
def bug(c, rest):
    path = HOME / "reports" / time.strftime("report-%Y%m%d-%H%M%S.md")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# Codepad-CLI {__version__}\n\n{rest or '(no description)'}\n\nPython {sys.version}\n"
                    f"Models: {json.dumps(c.app.models.tiers)}\n\n{to_text(c.app.main.messages[-10:])}", "utf-8")
    c.ui.print(f"Saved {path}\nNothing was sent. It holds your last messages, so read it before you share it.")


@command("changelog release-notes", "Information", "", "What is new")
def changelog(c, rest):
    path = Path(__file__).resolve().parent / "CHANGELOG.md"
    c.ui.print(path.read_text("utf-8") if path.is_file() else f"Codepad-CLI {__version__}")


def shell_line(c, line):
    """'!command' typed by the user: runs at once, and the model sees the result."""
    if not line:
        raise ToolError("Use: !command")
    c.app.cancel.clear()
    try:
        code, out = run_process(line, c.app.root, 3600, c.app.cancel, shell=True, typed=True)
    except KeyboardInterrupt:
        raise Cancelled()
    c.ui.print(out.rstrip() or "(no output)")
    if code:
        c.ui.warn(f"Exit code {code}")
    c.app.add_note(f"<note>I ran this command myself: {line}\nExit code {code}. Output:\n"
                   f"{clip(out.strip(), c.app.main.max_chars() // 2)}</note>", "I have seen the output.")
