"""models.yaml in the user's .codepad folder: which model each tier uses. Any of them may be left empty."""
import re

from .util import HOME, ToolError, write_atomic

MODEL_FILE = HOME / "models.yaml"
KEYS = ("small", "medium", "large", "embed")
BLANK = ("", "~", "null", "none")
NAME = re.compile(r"[A-Za-z0-9][\w.:/@-]*")
TEMPLATE = """\
# The models that Codepad-CLI uses. Write a name after the colon, or leave it empty (null also works).
#
# - Only one set: that model does everything.
# - Some set: an empty one uses the nearest model that is set, a smaller one first.
# - None set: Codepad-CLI picks from the models that Ollama has.
#
# Names are as in "ollama list", for example  qwen3:4b  or provider/model for another provider.
# "codepad setup" downloads the Ollama models named here. In Codepad-CLI, /models reads this file again.

small:
medium:
large:

# Search by meaning. This needs an embedding model; without one, that search is off.
embed:
"""


def is_blank(name):
    return name.strip().lower() in BLANK


def read_models(warn=None):
    """The models that are set, as {tier: name}. Problems are reported and skipped."""
    def problem(text):
        if warn:
            warn(f"Ignored in {MODEL_FILE}: {text}")
    try:
        lines = MODEL_FILE.read_text("utf-8-sig").splitlines()
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        problem(e)
        return {}
    found = {}
    for number, line in enumerate(lines, 1):
        line = re.sub(r"(^|\s)#.*", "", line).strip()
        if line in ("", "---", "models:"):
            continue
        key, colon, value = line.partition(":")
        key, value = key.strip().lower(), value.strip().strip("\"'").strip()
        if not colon or key not in KEYS:
            problem(f"line {number}. Use one of {', '.join(KEYS)}, then a colon and a model name")
        elif is_blank(value):
            found.pop(key, None)
        elif not NAME.fullmatch(value):
            problem(f"line {number}. {value} is not a model name")
        else:
            found[key] = value
    return found


def write_models(changes):
    """Set tiers ("" empties one). Comments and the other lines stay. Creates the file if needed."""
    for key, name in changes.items():
        if key not in KEYS:
            raise ToolError(f"Unknown model setting '{key}'. Use: {', '.join(KEYS)}")
        if not is_blank(name) and not NAME.fullmatch(name):
            raise ToolError(f"{name} is not a model name")
    try:
        text = MODEL_FILE.read_text("utf-8-sig") if MODEL_FILE.exists() else TEMPLATE
    except ValueError as e:
        raise ToolError(f"{MODEL_FILE} can't be read ({e}). Fix or delete it first; nothing was changed.") from e
    for key, name in changes.items():
        value = "" if is_blank(name) else " " + name

        def line(m, value=value):
            return m.group(1) + value + ("  " + m.group(2) if m.group(2) else "")
        text, count = re.subn(rf"(?mi)^([ \t]*{key}[ \t]*:)[^\n#]*(#.*)?$", line, text)
        if not count:
            text = text.rstrip("\n") + f"\n{key}:{value}\n"
    write_atomic(MODEL_FILE, text.encode("utf-8"))
