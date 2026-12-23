"""Decides whether a tool call may run: rules, modes, and questions to the user."""
import fnmatch
import os
import re
import sys
import threading
from pathlib import Path

from . import net
from .files import glob_match
from .util import HOME, WINDOWS, ToolError, visible

MODE_LABEL = {"default": "ask before changes", "acceptEdits": "accept edits", "plan": "plan mode (read only)",
              "dontAsk": "deny instead of asking", "bypassPermissions": "BYPASS: no questions"}
# Folders and files whose contents run by themselves: at a commit, in an editor, or when a terminal opens.
PROTECTED = {".codepad", ".git", ".vscode", ".idea", ".mcp.json", ".husky", ".github", ".claude", ".devcontainer",
             ".gitconfig", ".gitmodules", ".envrc", ".npmrc", ".ssh", ".bashrc", ".bash_profile", ".bash_login", ".profile",
             ".zshrc", ".zprofile", ".zshenv", ".zlogin", "windowspowershell", "profile.ps1",
             "microsoft.powershell_profile.ps1", "start menu"}
# Characters that can start a second command, redirect, or expand to something else.
SHELL_CHARS = re.compile(r"[&|;<>`$()%^\n\r!]")
DANGER = [
    (r"\brm\s+(?:-\S+\s+)*-\S*[rR]\S*\s+(?:.*\s)?[\"']?(?:/|~|\*|\.[\"']?(?:\s|$)|\./?\*|\.\.|\$|[A-Za-z]:)",
     "deletes a whole folder tree"),
    (r"\b(?:rd|rmdir)\s+.*/s\b", "deletes a whole folder tree"),
    (r"\b(?:del|erase)\s+.*/[sq]\b", "deletes many files"),
    (r"\bremove-item\b.*-recurse\b", "deletes a whole folder tree"),
    (r"(?:^|[&|;(]\s*)format(?:\.com)?\s+[a-z]:", "formats a drive"),
    (r"\b(?:mkfs|diskpart|bcdedit|vssadmin|cipher\s+/w)", "changes disks or the system"),
    (r"\bdd\s+.*\bof=/dev/", "overwrites a device"),
    (r"\breg(?:\.exe)?\s+(?:delete|add)\b", "changes the Windows registry"),
    (r"\bgit\s+push\b.*(?:--force\b|-f\b|--mirror)", "overwrites remote history"),
    (r"\bgit\s+(?:reset\s+--hard|clean\s+-\S*f)", "throws away uncommitted work"),
    (r"\b(?:curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod)\b.*\|\s*(?:(?:sudo|env|nohup)\s+)*(?:[\w./\\:-]*[/\\])?"
     r"(?:sh|bash|dash|zsh|python[\d.]*|node|perl|ruby|php|iex|invoke-expression|powershell|pwsh|cmd)(?:\.exe)?\b",
     "runs a program from the internet"),
    (r"(?:\b(?:sh|bash|zsh|eval|source|iex|invoke-expression|python[\d.]*|node)\b.*(?:<\(|\$\(|`|\()\s*)"
     r"(?:curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod)\b", "runs a program from the internet"),
    (r"-enc(?:odedcommand)?\s+[A-Za-z0-9+/=]{20,}", "hides what it runs"),
    (r"\b(?:shutdown|taskkill|killall)\b", "stops programs or the computer"),
    (r":\(\)\s*\{.*\};\s*:", "is a fork bomb"),
]


def danger(command):
    for pattern, why in DANGER:
        if re.search(pattern, command, re.I):
            return why
    return None


def is_network_path(text):
    """\\\\server\\share: even looking at one sends the Windows login to that server."""
    return WINDOWS and str(text).replace("/", "\\").startswith("\\\\")


def norm_part(name):
    """Windows ignores case and trailing dots and spaces: '.CODEPAD.' is '.codepad'."""
    return name.split(":")[0].rstrip(". ").lower()


DATA = HOME.resolve()
KEYS = DATA / "credentials.json"             # no file tool may read or move the saved API keys


def is_absolute(spec):
    return spec.startswith(("/", "~")) or re.match(r"[A-Za-z]:[/\\]", spec) is not None


class Permissions:
    def __init__(self, app):
        self.app = app
        self.mode = "default"
        self.session_allow = []
        self.grants = []                 # allowed only while one custom command runs
        self.allow_bypass = False
        self.lock = threading.Lock()
        self.denied = []

    def cycle(self):
        modes = ["default", "acceptEdits", "plan"] + (["bypassPermissions"] if self.allow_bypass else [])
        self.mode = modes[(modes.index(self.mode) + 1) % len(modes)] if self.mode in modes else "default"

    # -- paths ------------------------------------------------------------
    def resolve(self, text, must_exist=False):
        """Turn the model's path into a real path. '..' and links are followed first."""
        text = str(text).strip()
        if not text:
            text = "."
        if "\0" in text:
            raise ToolError("Invalid path")
        if is_network_path(text) and not is_network_path(self.app.root):
            raise ToolError("Network paths (\\\\server\\share) are not allowed")
        if text.startswith("~"):
            text = os.path.expanduser(text)
        p = Path(text)
        if WINDOWS and ":" in str(p)[len(p.drive):]:
            raise ToolError("':' is not allowed in a file name")
        if WINDOWS and re.fullmatch(r"(?i)(con|prn|aux|nul|com\d|lpt\d)", p.name.split(".")[0].strip()):
            raise ToolError(f"{p.name} is a reserved name on Windows")
        try:
            p = (p if p.is_absolute() else self.app.root / p).resolve()
        except (OSError, RuntimeError) as e:
            raise ToolError(f"Invalid path: {e}")
        if must_exist and not p.exists():
            raise ToolError(f"Not found: {text}" + self.app.suggest_path(text))
        return p

    def inside(self, p):
        return any(p == r or r in p.parents for r in [self.app.root] + self.app.extra_roots)

    def protected(self, p):
        if p == DATA or DATA in p.parents:
            return True
        for r in [self.app.root] + self.app.extra_roots:
            if p == r or r in p.parents:
                return any(norm_part(part) in PROTECTED for part in p.relative_to(r).parts)
        return any(norm_part(part) in PROTECTED for part in p.parts)

    def rel(self, p):
        for r in [self.app.root]:
            if p == r or r in p.parents:
                return p.relative_to(r).as_posix()
        return p.as_posix()

    # -- rules --------------------------------------------------------------
    def rule_matches(self, rule, tool, subject, strict=True):
        """Rules look like: tool, tool(text), run_command(git status:*), write_file(src/**), mcp__server."""
        m = re.fullmatch(r"\s*([\w*-]+)\s*(?:\((.*)\))?\s*", rule, re.S)
        if not m:
            return False
        name, spec = m.group(1), m.group(2)
        if not (name == tool.name or name == "*" or name == f"@{tool.kind}" or
                (tool.source.startswith("mcp") and tool.name.startswith(name.rstrip("*").rstrip("_") + "__"))):
            if not (name == "edit" and tool.kind == "edit" or name == "read" and tool.kind == "read"):
                return False
        if spec is None or spec in ("*", ""):
            return True
        if subject is None:
            return False
        if tool.kind == "command":
            return self._command_matches(spec, subject, strict)
        if tool.kind == "web":
            try:
                host = net.host_of(subject)
            except net.HttpError:
                return False
            want = spec.lower().replace("domain:", "")
            return host == want or host.endswith("." + want)
        subject, spec = subject.replace("\\", "/"), spec.replace("\\", "/")
        if spec.startswith("~"):
            spec = os.path.expanduser(spec).replace("\\", "/")
        while spec.startswith("./"):
            spec = spec[2:]
        if is_absolute(spec) and not is_absolute(subject):
            subject = f"{self.app.root.as_posix()}/{subject}"
        if WINDOWS or sys.platform == "darwin":        # these disks ignore letter case
            subject, spec = subject.lower(), spec.lower()
        if spec.endswith("/**") and (subject + "/").startswith(spec[:-2]) and not set(spec[:-3]) & set("*?["):
            return True
        if glob_match(subject, spec):
            return True
        # For deny and ask rules, also the wider reading: * may cross folders, and **/ may stand for any place.
        return not strict and (fnmatch.fnmatchcase(subject, spec) or
                               spec.startswith("**/") and glob_match(subject.lstrip("/"), spec))

    @staticmethod
    def _command_matches(spec, command, strict):
        command = command.strip()
        prefix = None
        if spec.endswith(":*"):
            prefix = spec[:-2].strip()
        if prefix is None:
            return command == spec.strip() if strict else spec.strip().lower() in command.lower()
        if strict:                       # allow rules: one plain command only
            return not SHELL_CHARS.search(command) and (command == prefix or command.startswith(prefix + " "))
        for part in re.split(r"[&|;\n\r()`]+", command):      # deny and ask rules: any part of the line
            words = part.strip().lower()
            if words == prefix.lower() or words.startswith(prefix.lower() + " "):
                return True
        return False

    def matching(self, rules, tool, subjects, strict=True):
        found = [next((r for r in rules if self.rule_matches(r, tool, s, strict)), None) for s in subjects or [None]]
        if strict:                       # every path must be allowed
            return found[0] if all(found) else None
        return next((r for r in found if r), None)

    def read_denied(self, p):
        """A deny rule for read_file also hides the file from search and @, and keeps it where it is."""
        if p == KEYS:
            return True
        rules = self.app.config["permissions"]["deny"]
        if not rules:
            return False
        tool = self.app.tools.get("read_file")
        return bool(tool and self.matching(rules, tool, [self.rel(p)], strict=False))

    def _holds_denied(self, p):
        if p not in KEYS.parents and not self.app.config["permissions"]["deny"]:
            return False
        return any(self.read_denied(Path(base) / n) for base, _, names in os.walk(p) for n in names)

    def may_read(self, tool, args):
        """Whether the files of this call may be read without a question."""
        paths = [self.resolve(args[k]) for k in tool.path_args if args.get(k) not in (None, "")]
        return all((self.inside(p) or self.mode == "bypassPermissions") and not self.read_denied(p) for p in paths)

    def _covers(self, rule, paths):
        """Whether an allow rule means these protected or outside paths, and not only files in general."""
        if "(" not in rule or rule.rstrip(")").endswith(("(*", "(**")):
            return False
        spec = rule.partition("(")[2].rstrip().rstrip(")").replace("\\", "/")
        for p in paths:
            if not self.inside(p) and not is_absolute(spec):
                return False
            if self.protected(p) and not (any(norm_part(part) in PROTECTED for part in spec.split("/")) or
                                          is_absolute(spec) and (p == DATA or DATA in p.parents)):
                return False
        return True

    # -- the decision ----------------------------------------------------------
    def check(self, agent, tool, args, preview=None):
        """Returns (allowed, message for the model)."""
        app, rules, forced = self.app, self.app.config["permissions"], None
        paths = [self.resolve(args[k]) for k in tool.path_args if args.get(k) not in (None, "")]
        if tool.kind == "command":
            subjects = [args.get("command", "")]
        elif tool.kind == "web":
            try:
                subjects = [net.page_url(args.get("url", ""))]
            except net.HttpError as e:
                raise ToolError(str(e))
        else:
            subjects = [self.rel(p) for p in paths]
        rule = self.matching(rules["deny"], tool, subjects, strict=False)
        if rule:
            return self._deny(tool, subjects, f"Denied by the rule {rule}.")
        for p in paths if tool.kind in ("read", "edit") else []:
            if p == KEYS or tool.kind == "edit" and tool.name != "delete_path" and self.read_denied(p) or \
                    tool.name in ("move_path", "delete_path") and p.is_dir() and not p.is_symlink() and self._holds_denied(p):
                return self._deny(tool, subjects, f"{self.rel(p)} is protected by a rule or holds saved keys.")
        outside = [p for p in paths if not self.inside(p)]
        if self.mode == "plan" and not tool.read_only:
            return self._deny(tool, subjects, "Plan mode is on: nothing may be changed. Describe the plan instead.")
        if tool.kind == "command" and danger(subjects[0]):
            forced = f"This command {danger(subjects[0])}."
        elif tool.kind == "edit" and any(self.protected(p) for p in paths):
            forced = "This path is protected, because its files can run programs or change Codepad-CLI."
        elif outside:
            forced = f"This is outside the project folder: {outside[0]}"
        asked = self.matching(rules["ask"], tool, subjects, strict=False)
        if tool.no_ask:
            return True, ""
        if not forced and not asked:
            if self.mode == "bypassPermissions" or tool.read_only and tool.kind in ("read", "other"):
                return True, ""
            if self.mode == "acceptEdits" and tool.kind == "edit" and tool.name != "delete_path":
                return True, ""
        elif forced and self.mode == "bypassPermissions" and outside and (tool.kind == "read" or tool.kind == "edit" and
                                                                          not any(self.protected(p) for p in paths)):
            return True, ""
        allow = rules["allow"] + self.session_allow + self.grants
        # A general rule such as "write_file" doesn't cover protected or dangerous actions.
        exact = [r for r in allow if self._covers(r, paths)] if forced else allow
        if not asked and self.matching(exact, tool, subjects) and not (forced and tool.kind == "command"
                                                                        and self._broad(exact, tool, subjects)):
            return True, ""
        if self.mode == "dontAsk":
            return self._deny(tool, subjects, "This needs permission, and questions are turned off.")
        return app.ui.on_main(lambda: self._ask(agent, tool, args, subjects, forced, preview), agent.cancel)

    def _broad(self, rules, tool, subjects):
        """True unless the exact command is allowed, for commands that look dangerous."""
        return not any(self.rule_matches(r, tool, subjects[0]) and not r.rstrip(") ").endswith(":*") for r in rules)

    def _deny(self, tool, subjects, why):
        self.denied.append(f"{tool.name} {subjects[0] if subjects else ''}: {why}")
        return False, why

    def _ask(self, agent, tool, args, subjects, forced, preview):
        ui = self.app.ui
        subject = subjects[0] if subjects else ""
        if not ui.interactive:
            return self._deny(tool, subjects, "This needs the user's permission, and nobody can answer here. "
                                              "Allow it with --allowed-tools, or change --permission-mode.")
        who = "" if agent.name == "main" else f" [{agent.name}]"
        ui.print()
        if tool.kind == "command":
            ui.print(f"Run this command?{who}", "yellow", "bold")
            for line in visible(subject).split("\n"):
                ui.print("    " + line, "cyan")
        else:
            ui.print(f"Allow {tool.name}?{who} {', '.join(map(visible, subjects))}", "yellow", "bold")
            if not preview:
                for k, v in args.items():
                    if k not in tool.path_args:
                        text = visible(v)
                        ui.info(f"    {k}: {text[:1500]}" + (f" [... {len(text) - 1500} more characters]"
                                                             if len(text) > 1500 else ""))
        shown = 40
        if preview:
            ui.diff(preview[:shown])
            if len(preview) > shown:
                ui.warn(f"{len(preview) - shown} more lines. Type v to see them all.")
        if forced:
            ui.warn(visible(forced))
        rule = self.suggest_rule(tool, subject)
        # A saved rule would mean too much for these: "always" on one deletion would allow every deletion.
        once = bool(forced) or subject.strip().endswith(":*") or tool.name in ("delete_path",
                                                                              "save_project_notes")
        session = "accept all edits this session" if tool.kind == "edit" else "yes for this session"
        choices = "y = yes, n = no" if once else f"y = yes, s = {session}, a = always in this project, n = no"
        while True:
            answer = ui.ask(f"  {choices}, or say what to do instead: ")
            low = (answer or "").lower()
            if answer is None or low in ("n", "no", ""):
                return self._deny(tool, subjects, "The user said no. Do not try the same thing another way; "
                                                  "ask what they want instead.")
            if low == "v" and preview:
                ui.diff(preview)
                continue
            if low in ("y", "yes"):
                return True, ""
            if low == "s" and not once:
                if tool.kind == "edit" and tool.name != "delete_path":
                    self.mode = "acceptEdits"
                else:
                    self.session_allow.append(rule)
                return True, ""
            if low == "a" and not once:
                self.app.config.add_rule("allow", rule)
                ui.info(f"  Saved: {rule}   (see /permissions)")
                return True, ""
            if len(answer) < 3:
                continue
            return self._deny(tool, subjects, f"The user said no, with this instruction: {answer}")

    @staticmethod
    def suggest_rule(tool, subject):
        if tool.kind == "command":
            return f"{tool.name}({subject.strip()})"
        if tool.kind == "web":
            return f"{tool.name}({net.host_of(subject)})"
        return tool.name
