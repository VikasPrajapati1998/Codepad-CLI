"""Command line: starts a conversation, runs one request, or manages MCP servers."""
import argparse
import json
import os
import re
import sys
import threading
import time
from pathlib import Path

from . import __version__, bootstrap, commands, mcp, memory, theme
from .app import App
from .commands import Commands, Exit
from .config import ALIASES, MODES, TIERS
from .extensions import own_name
from .net import HttpError
from .providers import ModelError
from .session import Session, find_session, list_sessions
from .ui import UI, LineInput
from .util import HOME, Cancelled, ToolError, clean, load_json, log_error, open_utf8_console

ERRORS = (ToolError, ModelError, HttpError, mcp.McpError, OSError, ValueError)


def parse(argv):
    p = argparse.ArgumentParser(prog="codepad", description="A coding agent that runs on your own Ollama models.",
                                epilog="Also: codepad mcp add|remove|list, codepad doctor, codepad models, codepad setup")
    p.add_argument("words", nargs="*", metavar="folder or message", help="a folder to work in, and/or a first message")
    p.add_argument("-p", "--print", action="store_true", help="answer one message and exit (reads piped input too)")
    p.add_argument("-c", "--continue", dest="cont", action="store_true", help="continue the last conversation")
    p.add_argument("-r", "--resume", nargs="?", const="", metavar="SESSION", help="continue a conversation by number, name or id")
    p.add_argument("-n", "--name", help="name this conversation")
    p.add_argument("--model", help="auto, small, medium, large, an Ollama model, or provider/model")
    p.add_argument("--effort", choices=("auto", "off", "low", "medium", "high", "xhigh", "max"))
    p.add_argument("--ctx", type=int, help="context length in tokens")
    p.add_argument("--permission-mode", choices=MODES)
    p.add_argument("--dangerously-skip-permissions", action="store_true", help="never ask (protected paths still do)")
    p.add_argument("--allowed-tools", "--allowedTools", action="append", default=[], metavar="RULE",
                   help="allow without asking, e.g. \"run_command(git status:*)\"")
    p.add_argument("--disallowed-tools", "--disallowedTools", action="append", default=[], metavar="RULE")
    p.add_argument("--tools", help="only these built-in tools, separated by commas")
    p.add_argument("--add-dir", action="append", default=[], metavar="FOLDER")
    p.add_argument("--mcp-config", action="append", default=[], metavar="FILE", help="more MCP servers, from a JSON file or text")
    p.add_argument("--strict-mcp-config", action="store_true", help="only the servers from --mcp-config")
    p.add_argument("--settings", help="settings from a JSON file or text, for this run")
    p.add_argument("--system-prompt")
    p.add_argument("--append-system-prompt")
    p.add_argument("--output-format", choices=("text", "json", "stream-json"), default="text")
    p.add_argument("--json-schema", help="with -p: answer as JSON in this shape")
    p.add_argument("--max-turns", type=int, help="most model steps for one message")
    p.add_argument("--batch", metavar="FILE", help="run every task in a file (one per line) and exit")
    p.add_argument("--no-session-persistence", action="store_true", help="don't save the conversation")
    p.add_argument("--allow-remote", action="store_true", help="agree to send data to a provider outside this computer")
    p.add_argument("--trust", action="store_true", help="trust this folder's own settings for this run")
    p.add_argument("--bare", "--safe-mode", action="store_true", help="ignore all settings, tools, commands and servers")
    p.add_argument("--verbose", action="store_true")
    p.add_argument("-v", "--version", action="version", version=f"Codepad-CLI {__version__}")
    return p.parse_args(argv)


def json_or_file(text, option):
    inline = text.lstrip().startswith("{")
    where = option if inline else f"{option} {text}"
    try:
        data = json.loads(text if inline else Path(text).read_text("utf-8-sig"))
    except OSError as e:
        raise ToolError(f"{where}: {e.strerror or e}")
    except ValueError as e:
        raise ToolError(f"{where} is not valid JSON: {e}")
    if not isinstance(data, dict):
        raise ToolError(f"{where} must hold a JSON object")
    return data


def overrides(a):
    out = json_or_file(a.settings, "--settings") if a.settings else {}
    if a.model:
        out["model"] = ALIASES.get(a.model.lower(), a.model)
    if a.effort:
        out["effort"] = a.effort
    if a.ctx:
        out["context"] = a.ctx
    if a.max_turns:
        out["maxSteps"] = a.max_turns
    if a.verbose:
        out["verbose"] = True
    if a.permission_mode or a.dangerously_skip_permissions:
        out["permissionMode"] = "bypassPermissions" if a.dangerously_skip_permissions else a.permission_mode
    if a.allowed_tools or a.disallowed_tools:
        rules = out.setdefault("permissions", {})
        for kind, given in (("allow", a.allowed_tools), ("deny", a.disallowed_tools)):
            rules[kind] = list(rules.get(kind) or []) + [r.strip() for g in given for r in _split_rules(g)]
    return out


def _split_rules(text):
    out, cur, depth = [], "", 0
    for ch in text:
        depth += (ch == "(") - (ch == ")")
        if ch == "," and depth <= 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    return [r for r in out + [cur] if r.strip()]


def sub_command(argv, ui):
    """codepad mcp ..., codepad doctor, codepad models, codepad setup. Returns an exit code, or None if it isn't one of them."""
    if argv[:1] == ["mcp"] and len(argv) > 1 and argv[1] in ("add", "remove", "list", "add-json"):
        app = App(ui, os.getcwd())
        try:
            if argv[1] == "list":
                app.mcp.wait(60)
                Commands(app).run("/mcp")
            elif argv[1] == "add":
                name, spec, scope = mcp.parse_add(argv[2:])
                mcp.add_server(app, name, spec, scope)
                ui.print(f"Added {name} ({scope}). Check it with: codepad mcp list")
            elif argv[1] == "add-json" and len(argv) == 4:
                mcp.add_server(app, argv[2], json_or_file(argv[3], "add-json"), "user")
                ui.print(f"Added {argv[2]}")
            elif len(argv) == 3:
                ui.print(f"Removed {argv[2]} ({mcp.remove_server(app, argv[2])})")
            else:
                raise ToolError("Use: codepad mcp add|add-json|remove|list")
        finally:
            app.close()
        return 0
    if argv == ["setup"]:
        return bootstrap.run(ui)
    if argv in (["doctor"], ["models"]):
        app = App(ui, os.getcwd())
        try:
            app.mcp.wait(20)
            Commands(app).run("/" + argv[0])
        finally:
            app.close()
        return 0
    return None


def thread_failed(args):
    """A bug in a background thread: into the log, not across the screen."""
    if args.exc_value is not None and not isinstance(args.exc_value, (SystemExit, Cancelled)):
        log_error(args.exc_value)


def main(argv=None):
    """Every error ends here at the latest, as one line that says what to do."""
    argv = sys.argv[1:] if argv is None else argv
    open_utf8_console()
    threading.excepthook = thread_failed
    try:
        return start(argv)
    except (KeyboardInterrupt, Cancelled):
        print("\nStopped.", file=sys.stderr)
        return 130
    except BrokenPipeError:                          # the program that read our output has stopped
        try:
            os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        except (OSError, ValueError):
            pass
        return 1
    except ERRORS as e:
        print(f"Error: {clean(e)}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"Error: unexpected problem: {type(e).__name__}: {clean(e)}.{log_error(e)}", file=sys.stderr)
        return 1


def start(argv):
    try:
        here = Path.cwd()
    except OSError:
        raise ToolError("The folder this terminal is in no longer exists. Go to another folder (cd) and try again.")
    done = sub_command(argv, UI())
    if done is not None:
        return done
    a = parse(argv)
    words, root = a.words, here
    if words and len(words[0]) < 1000 and Path(os.path.expanduser(words[0])).is_dir():
        root, words = Path(os.path.expanduser(words[0])), words[1:]
    elif len(words) == 1 and re.fullmatch(r"(?:[A-Za-z]:[\\/]|\.{1,2}[\\/]|~[\\/])\S*", words[0]):
        raise ToolError(f"Folder not found: {words[0]}")
    text = " ".join(words)
    headless = a.print or bool(a.batch)
    ui = UI(quiet=headless)
    if a.no_session_persistence and not headless:
        ui.warn("--no-session-persistence only works with -p")
    app = None
    try:
        app = App(ui, root, overrides(a), a.bare, a.trust, a.allow_remote)
        setup(app, a)
        if headless:
            return run_once(app, a, text)
        return interactive(app, text)
    finally:
        ui.spin_off()
        if app:
            app.close()


def setup(app, a):
    for d in a.add_dir:
        app.add_root(d)
    if a.tools is not None:
        app.only_tools = {own_name(t.strip()) for t in a.tools.split(",") if t.strip()}
    if a.system_prompt:
        app.replace_system = a.system_prompt
    if a.append_system_prompt:
        app.extra_system = a.append_system_prompt
    if a.mcp_config or a.strict_mcp_config:
        for text in a.mcp_config:
            app.mcp_extra.update(json_or_file(text, "--mcp-config").get("mcpServers") or {})
        app.mcp_strict = a.strict_mcp_config
        app.mcp.extra, app.mcp.strict = app.mcp_extra, app.mcp_strict
        app.mcp.restart()
    if a.cont or a.resume is not None:
        rows = list_sessions(app.sessions_dir)
        if not rows:
            app.ui.warn("There is no earlier conversation in this folder.")
        elif a.cont or a.resume:
            sid = rows[0]["id"] if a.cont else find_session(app.sessions_dir, a.resume)
            app.new_session(Session.load(app.sessions_dir, sid))
        elif app.ui.interactive:
            Commands(app).run("/resume")
    if a.name:
        app.session.name = a.name[:200]
    app.session.persist = not (a.no_session_persistence and (a.print or a.batch))
    if app.models.pinned and app.models.pinned not in TIERS:
        app.models.pinned = app.models.validate(app.models.pinned)
    app.build_tools()
    app.main.system = app.system_prompt()


def dispatch(app, cmds, text):
    """One line of input: `/` command, `!` command, `#` note or a message."""
    if text.startswith("/") and not os.path.exists(text.split()[0]) or text.split()[0].lower() in ("/help", "/exit"):
        return cmds.run(text)
    if text.startswith("!"):
        return commands.shell_line(cmds, text[1:].strip())
    if text.startswith("#") and text.strip("# ") and "\n" not in text:
        return commands.add_note(cmds, text[1:].strip())
    if text.lower().startswith("cd ") and "\n" not in text:
        return cmds.run("/" + text)
    if text.strip().lower() in ("exit", "quit"):
        raise Exit()
    return app.turn(text)


def read_piped(wait):
    """Piped input. Some programs start us with an open pipe that never sends anything: don't wait forever."""
    if sys.stdin is None or sys.stdin.isatty():
        return ""
    chunks, state = [], {"seen": False, "done": False}

    def work():
        try:
            for line in sys.stdin:
                state["seen"] = True
                chunks.append(line)
        except (OSError, ValueError):
            pass
        state["done"] = True
    threading.Thread(target=work, daemon=True).start()
    end = time.monotonic() + wait
    while not state["done"] and (state["seen"] or time.monotonic() < end):
        time.sleep(0.02)
    return "".join(chunks)


def run_once(app, a, text):
    """codepad -p: the answer goes to stdout, everything else to stderr."""
    piped = "" if a.batch else read_piped(5 if text else 600)
    cmds, started = Commands(app), time.monotonic()
    if a.batch:
        text = "/batch run " + a.batch
    elif text.strip():
        app.piped = piped if piped.strip() else ""
    if not text.strip() and not piped.strip():
        raise ToolError("Nothing to do. Use: codepad -p \"your message\"")
    stream = a.output_format == "stream-json"

    def emit(kind, **data):
        print(json.dumps(dict(type=kind, **data), ensure_ascii=False), flush=True)
    app.quiet_answer = True
    if stream:
        app.on_delta = lambda t: emit("text", text=t)
        app.on_retry = lambda why: emit("retry", reason=why)       # the text since the last tool call starts again
        emit("start", session_id=app.session.id, cwd=str(app.root), tools=sorted(app.tools))
    hook(app, "SessionStart")
    answer, error = None, ""
    try:
        # Piped text can come from anywhere, so on its own it is a message and never a command.
        answer = dispatch(app, cmds, text) if text.strip() else app.turn(piped.strip(), expand=False)
        if app.piped:
            app.ui.warn("The piped input was not used by this command.")
        if answer is None and a.batch:
            error = "Some tasks failed"
        elif not answer and app.main.stop_reason:
            error = f"Stopped: {app.main.stop_reason}"
        if a.json_schema and answer:
            schema = json_or_file(a.json_schema, "--json-schema")
            answer = json.dumps(app.models.ask_json(app.main.choice, "Put this answer into the given JSON shape. Add "
                                                    "nothing.", answer, schema, app.cancel), ensure_ascii=False)
    except Exit:
        pass
    except ERRORS as e:
        error = str(e)
    except Exception as e:                           # also then, a script gets an answer it can read
        error = f"Unexpected problem: {type(e).__name__}: {e}.{log_error(e)}"
    hook(app, "SessionEnd")
    answer = answer or ""
    if a.output_format == "text":
        if answer:
            print(clean(answer) if sys.stdout.isatty() else answer)
        if error:
            print(f"Error: {clean(error)}", file=sys.stderr)
    else:
        emit("result", is_error=bool(error), result=answer, error=error, session_id=app.session.id,
             seconds=round(time.monotonic() - started, 1), usage=app.models.usage)
    return 1 if error else 0


def hook(app, event):
    out = app.ext.run_hooks(event, {})
    if out["context"] and event == "SessionStart":
        app.extra_system = (app.extra_system + "\n\n" + out["context"].strip()).strip()
        app.main.system = app.system_prompt()


def banner(app):
    ui, m = app.ui, app.models
    columns = theme.width()
    if ui.tty:
        ui.raw("\n" + "\n".join(theme.logo(ui, columns)) + "\n")
        ui.print("  " + f"Your coding agent in the terminal  ·  v{__version__}", "dim")
        rows = [("folder", clean(app.root), "bold")]
        if m.pinned:
            rows.append(("model", m.spec(m.pinned), "cyan"))
        else:
            rows += [(t, m.tiers[t], c) for t, c in zip(TIERS, ("cyan", "blue", "magenta"))]
        ui.raw("\n".join(theme.panel(ui, rows, columns)) + "\n")
    else:
        ui.print(f"\nCodepad-CLI {__version__}")
        ui.print(f"Folder: {app.root}")
        ui.print(f"Model:  {m.spec(m.pinned)}" if m.pinned else
                 "Models: " + ", ".join(f"{t} {m.tiers[t]}" for t in TIERS))
    if m.offline:
        ui.warn(m.offline)
    keys = (("/help", "commands"), ("@", "attach files"), ("Ctrl+C", "stop"), ("/exit", "leave"))
    ui.raw("  " + "   ".join(ui.style(key, "cyan", "bold") + ui.style(" " + what, "dim") for key, what in keys) + "\n")
    if m.pinned and m.pinned not in TIERS and not m.split(m.pinned)[0].local:
        ui.warn(f"{m.pinned} is not on this computer and may cost money. /model auto goes back to Ollama.")


def interactive(app, text):
    ui, cmds = app.ui, Commands(app)
    app.command_names = cmds.names
    reader = LineInput(app, HOME / "history")
    banner(app)
    if ui.interactive and not reader.session and not load_json(HOME / "seen.json", {}).get("toolkit"):
        ui.info("Tip: `pip install prompt_toolkit` (free) adds menus for / and @, history and Shift+Tab.")
        try:
            from .util import save_json
            save_json(HOME / "seen.json", {"toolkit": True})
        except OSError:
            pass
    if not app.config.bare:
        for folder in ("tools", "mcp", "agents", "commands", "skills"):     # where your own files go
            try:
                (HOME / folder).mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
    if ui.interactive and not app.bare and not memory.at_home(app) and not app.notes():
        ui.info("Tip: run /init once, and Codepad remembers this project the next time.")
    hook(app, "SessionStart")
    interrupts = unread = 0
    while True:
        try:
            app.announce()
            if text:
                ui.echo(text)
            else:
                try:
                    text = reader.read()
                    unread = 0
                except (EOFError, KeyboardInterrupt, Cancelled):
                    raise
                except Exception as e:               # the terminal: asking again forever would not help
                    unread += 1
                    ui.error(f"Your input could not be read: {type(e).__name__}: {e}.{log_error(e)}")
                    if unread == 2:
                        reader.session = None        # try the simple typing box
                    if unread > 3:
                        break
                    continue
            interrupts, line, text = 0, text.strip(), ""
            if not line:
                continue
            dispatch(app, cmds, line)
        except Exit:
            break
        except EOFError:
            break
        except (KeyboardInterrupt, Cancelled) as e:
            text = ""
            ui.spin_off()
            app.cancel.set()
            if isinstance(e, KeyboardInterrupt):
                interrupts += 1
                if interrupts > 1:
                    break
                ui.print("\nStopped. Press Ctrl+C again to leave.", "yellow")
            else:
                ui.print("\nStopped.", "yellow")
        except ERRORS as e:
            ui.spin_off()
            ui.error(e)
        except Exception as e:                       # a bug in Codepad-CLI must not lose the conversation
            ui.spin_off()
            ui.error(f"Unexpected problem: {type(e).__name__}: {e}. The conversation goes on.{log_error(e)}")
            if app.config["verbose"]:
                import traceback
                ui.print(traceback.format_exc(), "dim")
    hook(app, "SessionEnd")
    app.session.save(app.main.messages)
    if app.main.messages:
        ui.info("Saved. Continue later with: codepad -c")
    return 0


