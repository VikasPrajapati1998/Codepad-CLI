"""What Codepad-CLI remembers about a project: CODEPAD.md and memory.md, kept in the project's .codepad folder."""
import difflib
import os
import re

from . import files
from .config import TRUST_FILE
from .util import HOME, ToolError, clean, load_json, write_atomic

NOTES, MEMORY = "CODEPAD.md", "memory.md"
MEMORY_LIMIT, FACT_LIMIT, NOTES_LIMIT = 4000, 300, 12_000
HEAD = "# What Codepad-CLI learned about this project\n"
USER_HEAD = "# What Codepad-CLI learned about you, for all projects\n"
GUIDE = ("You keep notes about this project between sessions. Use the notes below before you read many files, but "
         "they may be out of date, so read a file before you change it. When you learn something lasting (how to run "
         "or test the project, where something is, a convention, a decision of the user), save it with the remember "
         "tool: one short fact. Use for_all_projects only for how the user likes to work everywhere. Never save "
         "passwords, keys or personal details.")
SECRET = re.compile(r"(?i)-----BEGIN [A-Z ]*PRIVATE KEY|\b(sk-[\w-]{16,}|gh[pousr]_\w{20,}|AKIA[0-9A-Z]{16}|"
                    r"AIza[\w-]{30,}|xox[abprs]-[\w-]{10,})|\beyJ[\w-]{15,}\.[\w-]{10,}\.|"
                    r"\b(password|passwd|secret|token|api[_ -]?key)\b\s*(is|[:=])\s*\S+|://[^/\s:@]+:[^/\s@]+@")


def at_home(app):
    """In the home folder, .codepad is Codepad-CLI's own folder, not a project's."""
    return app.config.project_dir.resolve() == HOME.resolve()


def notes_file(app):
    """Where the project's notes are written. An existing CODEPAD.md in the project folder stays the one."""
    top = app.root / NOTES
    return top if top.exists() or at_home(app) else app.config.project_dir / NOTES


def memory_file(app):
    return app.config.project_dir / MEMORY


def auto(app):
    """Whether the model may save facts by itself here."""
    # (Not in scripts: they must not change a project on their own.)
    return bool(not app.bare and app.ui.interactive and app.config["autoMemory"] and app.config.trusted
                and not at_home(app))


def read(app, path):
    """The text of a notes file, "" if there is none. A link that leads elsewhere is not followed."""
    if not path.is_file():
        return ""
    if path.parent != HOME and not app.perms.inside(path.resolve()):
        raise ToolError(f"{path.name} is a link to a file outside the project")
    return files.read_text(path)[0]              # an error here must stop us from writing over the file


def _trusted(app):
    """Whether the project's files are the trusted ones, also when another Codepad-CLI window saved them."""
    cfg = app.config
    if cfg.trusted and not cfg.linked:
        mark = cfg.fingerprint(cfg.project_files())
        known = load_json(TRUST_FILE, {}).get(os.path.normcase(str(app.root)))
        if mark and mark == known and not cfg.linked:
            cfg.mark = mark
    return cfg.current()


def write(app, path, text):
    """Change a notes file. In .codepad only while the folder is trusted, so it stays trusted."""
    if not app.perms.inside(path.resolve()):
        raise ToolError(f"{path.name} is a link to a file outside the project, so nothing was written")
    if path.parent != app.config.project_dir:
        write_atomic(path, text.encode("utf-8"))
        return
    if not _trusted(app):
        raise ToolError("This project's Codepad-CLI files are not trusted, so nothing was saved. Check them: /reload-skills")
    with app.config.own_change():
        write_atomic(path, text.encode("utf-8"))


def _keep_private(app):
    """memory.md is for this user: keep it out of git."""
    path = app.config.project_dir / ".gitignore"
    old = read(app, path)
    if MEMORY not in old.split():
        write(app, path, (old.rstrip("\n") + "\n" if old.strip() else "") + MEMORY + "\n")


def user_file():
    return HOME / MEMORY


def _one_line(fact):
    return " ".join(clean(str(fact)).split()).lstrip("-* ")


def add(app, fact, everywhere=False):
    fact = _one_line(fact)
    if not fact:
        raise ToolError("There is nothing to remember")
    if len(fact) > FACT_LIMIT:
        raise ToolError(f"Keep a fact under {FACT_LIMIT} characters")
    if SECRET.search(fact):
        raise ToolError("This looks like a password or key, so it was not saved")
    path, head = (user_file(), USER_HEAD) if everywhere else (memory_file(app), HEAD)
    facts = [line for line in read(app, path).splitlines() if line.startswith("- ")]
    if f"- {fact}" in facts:
        return "Already remembered."
    facts.append(f"- {fact}")
    while len("\n".join(facts)) > MEMORY_LIMIT - len(head):        # the oldest go first
        facts.pop(0)
    text = head + "\n".join(facts) + "\n"
    if everywhere:
        write_atomic(path, text.encode("utf-8"), private=True)
    else:
        _keep_private(app)
        write(app, path, text)
    app.main.system = app.system_prompt()
    return f"Remembered{' for all projects' if everywhere else ''}: {fact}"


def forget(app, everywhere=False):
    """Delete the facts that were saved by themselves: this project's, or those for all projects too."""
    found = False
    if not at_home(app) and memory_file(app).is_file():
        write(app, memory_file(app), HEAD)
        found = True
    if everywhere and user_file().is_file():
        write_atomic(user_file(), USER_HEAD.encode("utf-8"))
        found = True
    app.main.system = app.system_prompt()
    return found


# -- the two tools ------------------------------------------------------------
def remember(agent, fact, for_all_projects=False):
    app = agent.app
    if not auto(app):              # switched off since the session started
        raise ToolError("Saving facts is switched off (autoMemory)")
    # Ask when a web page or another program may have put words in the model's mouth, and always before
    # something reaches every project: what one project says must not steer the others unseen.
    if app.session.outside or for_all_projects:
        where = "in all projects" if for_all_projects else "for later sessions"
        ok = app.ui.on_main(lambda: app.ui.confirm(f"Remember this {where}? {_one_line(fact)[:FACT_LIMIT]}"),
                            agent.cancel)
        if not ok:
            raise ToolError("The user did not want this remembered")
    done = add(app, fact, for_all_projects)
    app.ui.info("    " + done)
    return done


def _new_notes(content):
    text = clean(str(content)).strip() + "\n"
    if len(text) > NOTES_LIMIT:
        raise ToolError(f"Keep the notes under {NOTES_LIMIT} characters")
    if SECRET.search(text):
        raise ToolError("The notes seem to hold a password or key. Leave it out.")
    return text


def preview_notes(agent, content):
    path = notes_file(agent.app)
    old, new = read(agent.app, path), _new_notes(content)
    name = path.relative_to(agent.app.root).as_posix()
    return [line.rstrip("\n") for line in difflib.unified_diff(old.splitlines(), new.splitlines(), name, name,
                                                               lineterm="")]


def save_notes(agent, content):
    app = agent.app
    path, text = notes_file(app), _new_notes(content)
    # In the asking mode the user has just seen the text. In the others, ask after outside text was read.
    if app.session.outside and app.perms.mode in ("acceptEdits", "bypassPermissions"):
        name = path.relative_to(app.root).as_posix()
        if not app.ui.on_main(lambda: app.ui.confirm(f"Save the project notes in {name}?"), agent.cancel):
            raise ToolError("The user did not want the notes saved")
    app.checkpoints.record(path)
    write(app, path, text)
    app.main.system = app.system_prompt()
    return f"Saved the project notes in {path.relative_to(app.root).as_posix()}. New sessions read them at the start."
