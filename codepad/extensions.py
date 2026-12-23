"""Things the user can add: tools, commands, skills, agents, hooks and plugins."""
import asyncio
import importlib.util
import inspect
import json
import os
import re
import sys
import tempfile
from pathlib import Path

from . import toolkit
from .util import (HOME, WINDOWS, Cancelled, ToolError, as_list, clip, frontmatter, load_json, node_program,
                   run_process, split_args)


JS = (".js", ".mjs", ".cjs")
JS_RUNNER = Path(__file__).resolve().parent / "js_tool.js"

# Names used in Claude Code files, so that existing commands, agents and rules keep working here.
CLAUDE_NAMES = {"Bash": "run_command", "Read": "read_file", "Write": "write_file", "Edit": "edit_file",
                "MultiEdit": "edit_file", "Grep": "grep", "Glob": "glob", "LS": "list_files", "WebFetch": "web_fetch",
                "Task": "task", "Agent": "task", "Skill": "skill", "TodoWrite": "todo_write",
                "AskUserQuestion": "ask_user"}


def own_name(rule):
    """Bash(git status:*) -> run_command(git status:*)"""
    head, paren, rest = rule.partition("(")
    head = CLAUDE_NAMES.get(head.strip(), head.strip())
    if head == "run_command" and rest.endswith(" *)"):
        rest = rest[:-3] + ":*)"
    return head + paren + rest


class Tool:
    def __init__(self, name, description, parameters, fn, kind="other", read_only=False, path_args=(),
                 source="built-in", preview=None, no_ask=False):
        self.name, self.description, self.parameters, self.fn = name, description, parameters, fn
        self.kind, self.read_only, self.path_args = kind, read_only, path_args
        self.source, self.preview, self.no_ask = source, preview, no_ask

    def schema(self):
        return {"name": self.name, "description": self.description, "parameters": self.parameters}


class Command:
    """A `/` command from a Markdown file."""

    def __init__(self, name, path, meta, body, source, is_skill=False):
        self.name, self.path, self.meta, self.body = name, path, meta, body
        self.source, self.is_skill = source, is_skill
        first = next((l.strip("# ").strip() for l in body.splitlines() if l.strip()), "")
        self.description = str(meta.get("description") or first)[:300]
        self.hint = str(meta.get("argument-hint") or "")
        self.model = str(meta.get("model") or "")
        self.allowed_tools = [own_name(r) for r in as_list(meta.get("allowed-tools"))]
        self.fork = meta.get("context") == "fork"
        self.agent = str(meta.get("agent") or "general")
        self.model_can_use = is_skill and meta.get("disable-model-invocation") is not True
        self.user_can_use = meta.get("user-invocable") is not False

    def parts(self, arguments):
        """The text with arguments filled in, as [("text"|"shell", str)].

        Shell parts are found before arguments go in, so an argument can't add a command.
        """
        words, used = split_args(arguments), [False]

        def fill(text):
            def sub(m):
                used[0] = True
                if m.group(1) is None:
                    return arguments
                n = int(m.group(1))
                return words[n - 1] if 0 < n <= len(words) else ""
            return re.sub(r"\$(?:ARGUMENTS\b|(\d))", sub, text)

        out, pos = [], 0
        for m in re.finditer(r"(?:(?<=\s)|^)!`([^`\n]+)`|^```!\s*\n(.*?)^```\s*$", self.body, re.M | re.S):
            out.append(("text", fill(self.body[pos:m.start()])))
            out.append(("shell", fill(m.group(1) or m.group(2)).strip()))
            pos = m.end()
        out.append(("text", fill(self.body[pos:])))
        if arguments and not used[0]:
            out.append(("text", f"\n\nARGUMENTS: {arguments}"))
        return out


class AgentType:
    def __init__(self, name, description, prompt, tools=None, model="auto", source="built-in", read_only=False):
        self.name, self.description, self.prompt = name, description, prompt
        self.tools, self.model, self.source, self.read_only = tools, model or "auto", source, read_only


BUILTIN_AGENTS = [
    AgentType("explore", "Finds files and answers questions about the code. Cannot change anything.",
              "You search a project to answer a question. Use glob, grep, semantic_search and read_file. "
              "Report the exact file paths and line numbers that matter, and nothing else.",
              model="small", read_only=True),
    AgentType("plan", "Studies the code and writes a step-by-step plan. Cannot change anything.",
              "You are a software architect. Read the relevant code, then write a short, ordered plan: "
              "which files change, how, and how to check the result.", model="large", read_only=True),
    AgentType("review", "Reviews code for real bugs and security problems. Cannot change anything.",
              "You review code. Report only problems you confirmed by reading the code, most serious first. "
              "For each: file and line, what goes wrong and when, and the fix.", model="large", read_only=True),
    AgentType("general", "Does a complete piece of work, including changing files and running commands.",
              "You complete one task on your own. Read before you edit, check your work, and finish the whole task."),
]


class Extensions:
    def __init__(self, app):
        self.app = app
        self.commands, self.agents, self.plugins = {}, {}, {}
        self.hooks = {}

    # -- where to look -----------------------------------------------------
    def folders(self):
        """(folder, source), later ones win."""
        out, cfg = [], self.app.config
        if cfg.bare:
            return out
        state = load_json(HOME / "plugins.json", {}, self.app.ui.warn)
        self.plugins = {}
        base = HOME / "plugins"
        for p in sorted(base.iterdir()) if base.is_dir() else []:
            if p.is_dir() and not p.name.startswith("."):
                on = state.get(p.name, True)
                self.plugins[p.name] = {"path": p, "enabled": on}
                if on:
                    out.append((p, f"plugin {p.name}"))
        out.append((HOME, "user"))
        if cfg.has_own_folder and cfg.current():
            out.append((cfg.project_dir, "project"))
        return out

    def load(self):
        ui = self.app.ui
        self.commands, self.agents = {}, {a.name: a for a in BUILTIN_AGENTS}
        self.hooks = {k: list(v) for k, v in self.app.config["hooks"].items() if isinstance(v, list)}
        tools = []
        for folder, source in self.folders():
            prefix = source.split(" ", 1)[1] + ":" if source.startswith("plugin") else ""
            for path in sorted((folder / "commands").rglob("*.md")):
                rel = path.relative_to(folder / "commands").with_suffix("")
                self._add_command(prefix + ":".join(rel.parts), path, source, False)
            for path in sorted((folder / "skills").glob("*/SKILL.md")):
                self._add_command(prefix + path.parent.name, path, source, True)
            for path in sorted((folder / "agents").glob("*.md")):
                try:
                    meta, body = frontmatter(path.read_text("utf-8-sig"))
                except (OSError, UnicodeDecodeError) as e:
                    ui.warn(f"Agent {path.name} not loaded: {e}")
                    continue
                name = prefix + str(meta.get("name") or path.stem)
                self.agents[name] = AgentType(name, str(meta.get("description") or name), body.strip(),
                                              [own_name(t) for t in as_list(meta.get("tools"))] or None, str(meta.get("model") or "auto"),
                                              source, meta.get("read-only") is True)
            helpers = self._helpers(folder / "tools")
            for path in sorted((folder / "tools").glob("*")):
                if path.name in helpers or path.name.startswith("_") or path.name in ("package.json", "package-lock.json") or not path.is_file():
                    continue                              # helpers and npm's own files are not tools
                if path.suffix == ".py":
                    tools += self._python_tools(path, source)
                elif path.suffix in JS:
                    tools += self._js_tool(path, source)
                elif path.suffix == ".json":
                    tools += self._json_tool(path, source)
            if source.startswith("plugin"):
                extra = load_json(folder / "hooks.json", {}, ui.warn)
                for event, items in extra.items():
                    if isinstance(items, list):
                        self.hooks.setdefault(event, []).extend(items)
        return tools

    def _add_command(self, name, path, source, is_skill):
        try:
            meta, body = frontmatter(path.read_text("utf-8-sig"))
        except (OSError, UnicodeDecodeError) as e:
            self.app.ui.warn(f"Command {path} not loaded: {e}")
            return
        name = re.sub(r"\s+", "-", name.lower())
        self.commands[name] = Command(name, path, meta, body, source, is_skill)

    def _python_tools(self, path, source):
        toolkit.FOUND.clear()
        name = "codepad_user_tool_" + re.sub(r"\W", "_", str(path.with_suffix("")))
        try:
            spec = importlib.util.spec_from_file_location(name, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            old, sys.dont_write_bytecode = sys.dont_write_bytecode, True
            try:
                # From the source itself: a compiled copy next to it could hold something else.
                exec(compile(path.read_bytes(), str(path), "exec", dont_inherit=True), module.__dict__)
            finally:
                sys.dont_write_bytecode = old
        except (Exception, SystemExit) as e:
            self.app.ui.warn(f"Tool file {path.name} not loaded: {type(e).__name__}: {e}")
            return []
        out, found = [], list(toolkit.FOUND)
        run = getattr(module, "run", None)
        if not found and inspect.isfunction(run) and run.__module__ == module.__name__:          # a plain file: no import, no decorator
            found = [{"name": re.sub(r"\W", "_", path.stem),
                      "description": inspect.getdoc(module) or inspect.getdoc(run) or path.stem,
                      "parameters": toolkit.schema_for(run), "fn": run,
                      "read_only": getattr(module, "READ_ONLY", False) is True}]
        for d in found:
            def call(agent, _fn=d["fn"], **args):
                try:
                    result = _fn(**args)
                    if inspect.iscoroutine(result):
                        result = asyncio.run(result)
                except (ToolError, Cancelled):
                    raise
                except (Exception, SystemExit) as e:
                    raise ToolError(f"{type(e).__name__}: {e}")
                return result if isinstance(result, str) else json.dumps(result, ensure_ascii=False, default=str)
            out.append(Tool(d["name"], d["description"], d["parameters"], call, read_only=d["read_only"],
                            source=f"{source} ({path.name})"))
        if not out:
            self.app.ui.warn(f"{path.name} has no function called run (or one marked with @tool)")
        toolkit.FOUND.clear()
        return out

    def _helpers(self, folder):
        """The scripts that a .json tool starts itself: they belong to it and are not tools of their own."""
        names = set()
        for path in sorted(folder.glob("*.json")):
            cmd = load_json(path, {}).get("command")
            names |= {Path(word.strip("\"'")).name for word in (cmd.split() if isinstance(cmd, str) else map(str, cmd or []))
                      if "${TOOL_DIR}" in word}
        return names

    def _unchanged(self, source):
        """These tools are read from disk at each call, so a project's must still be the trusted ones."""
        if source == "project" and not self.app.config.current():
            raise ToolError("This tool's folder changed. The user must run /reload-skills first.")

    def _js_tool(self, path, source):
        """A .js file that exports run(), with an optional description, parameters and readOnly."""
        app, warn = self.app, self.app.ui.warn
        node = node_program(app.root)
        if not node:
            warn(f"{path.name} not loaded: JavaScript tools need Node.js")
            return []

        def run(mode, timeout, cancel=None, stdin=""):
            handle, answer = tempfile.mkstemp(prefix="codepad-tool-", suffix=".json")
            os.close(handle)
            try:
                code, printed = run_process([node, str(JS_RUNNER), mode, str(path), answer], app.root, timeout,
                                            cancel, stdin=stdin)
                reply = load_json(answer, {})
            except (OSError, ValueError) as e:
                raise ToolError(f"Could not start Node.js: {e}")
            finally:
                os.unlink(answer)
            if code != 0 or "value" not in reply:
                why = "timed out" if code is None else reply.get("error") or f"exit code {code}, and no result"
                raise ToolError(clip(f"{why}\n{printed}".strip(), 3000))
            return reply["value"]

        try:
            d = run("describe", 20)
        except ToolError as e:
            warn(f"Tool file {path.name} not loaded: {e}")
            return []
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", d["name"]):
            warn(f"{path.name}: the tool name {d['name']!r} may only have letters, digits, - and _")
            return []
        limit = d["timeout"] or 120

        def call(agent, **args):
            self._unchanged(source)
            return run("call", limit, agent.cancel, json.dumps(args))
        return [Tool(d["name"], d["description"] or d["name"], d["parameters"], call, read_only=d["readOnly"],
                     source=f"{source} ({path.name})")]

    def _json_tool(self, path, source):
        """A tool in any language: Codepad-CLI starts the command and sends the arguments as JSON on stdin."""
        d = load_json(path, {}, self.app.ui.warn)
        cmd = d.get("command")
        cmd = split_args(cmd) if isinstance(cmd, str) else cmd
        if not d.get("name") or not cmd or not isinstance(cmd, list):
            self.app.ui.warn(f"{path.name} needs \"name\" and \"command\"")
            return []
        folder = path.parent

        def call(agent, **args):
            self._unchanged(source)
            argv = [str(c).replace("${TOOL_DIR}", str(folder)) for c in cmd]
            try:
                code, out = run_process(argv, self.app.root, int(d.get("timeout", 120)), agent.cancel,
                                        stdin=json.dumps(args))
            except (OSError, ValueError) as e:
                raise ToolError(f"Could not start {argv[0]}: {e}")
            if code != 0:
                raise ToolError(f"{'timed out' if code is None else f'exit code {code}'}\n{out}")
            return out
        params = d.get("parameters") if isinstance(d.get("parameters"), dict) else {"type": "object", "properties": {}}
        return [Tool(str(d["name"]), str(d.get("description") or d["name"]), params, call,
                     read_only=d.get("read_only") is True, source=f"{source} ({path.name})")]

    # -- hooks -----------------------------------------------------------------
    def run_hooks(self, event, data, match="", cancel=None):
        """Returns {"block": reason or None, "context": text}. Exit code 2 blocks, like Claude Code."""
        out = {"block": None, "context": ""}
        for group in self.hooks.get(event) or []:
            if not isinstance(group, dict):
                continue
            matcher = str(group.get("matcher") or "")
            try:
                if matcher not in ("", "*") and not re.fullmatch(matcher, match):
                    continue
            except re.error:
                self.app.ui.warn(f"Hook matcher is not a valid pattern: {matcher}")
                continue
            handlers = group.get("hooks") if isinstance(group.get("hooks"), list) else [group]
            for h in handlers:
                command = h.get("command") if isinstance(h, dict) else None
                if not command:
                    continue
                payload = dict(data, hook_event_name=event, cwd=str(self.app.root),
                               session_id=self.app.session.id if self.app.session else "",
                               permission_mode=self.app.perms.mode)
                env = dict(os.environ, CODEPAD_PROJECT_DIR=str(self.app.root))
                limit = h.get("timeout", 60)
                if not isinstance(limit, (int, float)) or limit <= 0:
                    self.app.ui.warn(f"A {event} hook has a wrong timeout ({limit!r}); 60 seconds is used.")
                    limit = 60
                try:
                    code, text = run_process(command, self.app.root, limit, cancel,
                                             stdin=json.dumps(payload), shell=True, env=env)
                except (OSError, TypeError, ValueError) as e:
                    self.app.ui.warn(f"Hook for {event} could not run: {e}")
                    continue
                text = clip(text.strip(), 10_000)
                if code == 2:
                    out["block"] = text or f"Blocked by a {event} hook"
                    return out
                if code != 0:
                    self.app.ui.warn(f"{event} hook {'timed out' if code is None else f'failed ({code})'}: {text[:300]}")
                    if event == "PreToolUse" and group.get("onFailure", h.get("onFailure")) == "block":
                        out["block"] = f"The safety hook failed: {text[:300]}"
                        return out
                    continue
                try:
                    reply = json.loads(text) if text.startswith("{") else None
                except ValueError:
                    reply = None
                if isinstance(reply, dict):
                    spec = reply.get("hookSpecificOutput") or {}
                    if spec.get("permissionDecision") == "deny" or reply.get("decision") == "block" or \
                            reply.get("continue") is False:
                        out["block"] = str(spec.get("permissionDecisionReason") or reply.get("reason") or
                                           reply.get("stopReason") or f"Blocked by a {event} hook")
                        return out
                    if spec.get("additionalContext"):
                        out["context"] += str(spec["additionalContext"]) + "\n"
                    if reply.get("systemMessage"):
                        self.app.ui.info(str(reply["systemMessage"]))
                elif text and event in ("UserPromptSubmit", "SessionStart"):
                    out["context"] += text + "\n"
        return out


TEMPLATES = {
    "tool": ("tools", "{name}.py", '''\"\"\"Describe here what the tool does. The model reads this to decide when to use it.\"\"\"

# READ_ONLY = True      # for a tool that changes nothing: then Codepad doesn't ask before using it


def run(text: str, times: int = 1) -> str:
    return " ".join([text] * times)
'''),
    "jstool": ("tools", "{name}.js", '''module.exports = {
  description: 'Describe here what the tool does. The model reads this to decide when to use it.',
  parameters: { text: 'string', times: 'integer?' },   // "?" means optional
  // readOnly: true,   // for a tool that changes nothing: then Codepad doesn't ask before using it
  async run({ text, times = 1 }) {
    return Array(times).fill(text).join(' ');
  },
};
'''),
    "command": ("commands", "{name}.md", '''---
description: What this command does
argument-hint: <file>
model: auto
allowed-tools: read_file, grep
---
Describe the task here. Everything the user types after the command is: $ARGUMENTS
Single words are $1, $2 and so on. Attach files with @path. Insert a command's output with
!`git status --short`
'''),
    "skill": ("skills/{name}", "SKILL.md", '''---
name: {name}
description: When to use this skill. The model reads this line and loads the skill by itself when it fits.
---
Write the instructions here.
'''),
    "agent": ("agents", "{name}.md", '''---
name: {name}
description: When to use this agent
tools: read_file, grep, glob, edit_file
model: medium
---
You are a specialist for ... Describe how to work and what to report back.
'''),
}


def scaffold(kind, name, folder):
    """Create an example file. Returns its path."""
    where, file, text = TEMPLATES[kind]
    path = Path(folder) / where.format(name=name) / file.format(name=name)
    if path.exists():
        raise ToolError(f"{path} already exists")
    path.parent.mkdir(parents=True, exist_ok=True)
    if kind == "jstool" and _es_modules(path.parent):
        text = text.replace("module.exports =", "export default")
    ident = re.sub(r"\W", "_", name)
    path.write_text(text.replace("{name}", name).replace("{ident}", ident), "utf-8")
    return path


def _es_modules(folder):
    """Whether Node reads a .js file here as an ES module (the nearest package.json says so)."""
    for d in [folder, *folder.parents]:
        if (d / "package.json").is_file():
            return load_json(d / "package.json", {}).get("type") == "module"
    return False


def shell_note():
    return "cmd.exe on Windows (use dir, type, findstr; not ls, cat, grep; start a program in this folder with .\\name)" if WINDOWS else "sh"
