"""Small helpers shared by every module. Standard library only."""
import hashlib
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import traceback
from pathlib import Path

WINDOWS = os.name == "nt"
HOME = Path(os.environ.get("CODEPAD_HOME") or Path.home() / ".codepad")
SKIP_DIRS = {".git", ".hg", ".svn", ".venv", "venv", "node_modules", "__pycache__", ".agent_trash",
             ".mypy_cache", ".pytest_cache", ".ruff_cache", ".tox", ".next", ".idea", ".vs"}


class ToolError(Exception):
    """A problem that is reported back to the model as the tool's result."""


class Cancelled(Exception):
    """The user pressed Ctrl+C."""


def clean(text):
    """Remove terminal control codes, so that output can't move the cursor or fake a prompt."""
    text = re.sub(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)?|[@-Z\\-_])", "", str(text))
    text = text.replace("\r\n", "\n")
    return re.sub(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u200b\u200e\u200f\u202a-\u202e\u2066-\u2069]", "", text)


def visible(text):
    """For questions: hidden characters are shown as codes, never dropped. What the user reads is what runs."""
    def code(m):
        n = ord(m.group())
        return f"\\x{n:02x}" if n < 256 else f"\\u{n:04x}" if n < 65536 else f"\\U{n:08x}"
    return re.sub("[\x00-\x08\x0b-\x1f\x7f-\x9f\xad\u061c\u180e\u200b\u200e\u200f\u2028-\u202e\u2060-\u206f\ufeff\ufff9-\ufffb"
                  "\U000e0000-\U000e0fff]", code, str(text).replace("\r\n", "\n"))


def clip(text, limit, hint=""):
    """Shorten text to a limit, keeping the start and the end."""
    if len(text) <= limit:
        return text
    head, tail = int(limit * 0.7), int(limit * 0.25)
    cut = len(text) - head - tail
    return f"{text[:head]}\n[... {cut} characters left out{'; ' + hint if hint else ''} ...]\n{text[-tail:]}"


def split_args(text):
    """Split a command line on spaces. Quotes group words; backslashes stay, for Windows paths."""
    out, cur, quote, started = [], "", "", False
    for ch in text:
        if quote:
            if ch == quote:
                quote = ""
            else:
                cur += ch
        elif ch == '"' or (ch == "'" and not cur):
            quote, started = ch, True
        elif ch.isspace():
            if cur or started:
                out.append(cur)
            cur, started = "", False
        else:
            cur += ch
    if cur or started:
        out.append(cur)
    return out


def load_json(path, default, warn=None):
    try:
        data = json.loads(Path(path).read_text("utf-8-sig"))
    except FileNotFoundError:
        return default
    except (OSError, ValueError) as e:
        if warn:
            warn(f"Ignored {path}: {e}")
        return default
    if not isinstance(data, type(default)):
        if warn:
            warn(f"Ignored {path}: expected a JSON {type(default).__name__}")
        return default
    return data


def private_folder(path):
    """Conversations and keys are nobody else's business on a shared computer."""
    path = Path(path)
    if not path.exists():
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
    elif not WINDOWS and path.name == ".codepad" and path.stat().st_uid == os.getuid() and path.stat().st_mode & 0o077:
        path.chmod(path.stat().st_mode & 0o700)


def write_atomic(path, data, private=False):
    """Write bytes so that a crash can't leave a half-written file. A private file is only for this user."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".codepad-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        if private:
            pass                             # mkstemp made it readable for this user only
        elif path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o7777)
        elif not WINDOWS:
            mask = os.umask(0)
            os.umask(mask)
            os.chmod(tmp, 0o666 & ~mask)
        try:
            os.replace(tmp, path)
        except PermissionError:          # Windows: another program has the file open
            path.write_bytes(data)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def save_json(path, data, private=False):
    write_atomic(path, json.dumps(data, indent=2, ensure_ascii=False).encode("utf-8", "replace"), private)


def update_json(path, change, private=False):
    """Read a JSON object, apply change(obj) and save. Refuses to overwrite a broken file."""
    path = Path(path)
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text("utf-8-sig"))
        except ValueError as e:
            raise ToolError(f"{path} is not valid JSON ({e}). Fix it first; nothing was changed.")
        if not isinstance(data, dict):
            raise ToolError(f"{path} must hold a JSON object. Nothing was changed.")
    change(data)
    save_json(path, data, private)
    return data


def is_link(path):
    """A link to a folder or file elsewhere. On Windows also a junction, which anyone may create."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISLNK(info.st_mode) or getattr(info, "st_reparse_tag", 0) == 0xA0000003      # a junction


def can_append(path):
    try:
        with open(path, "ab"):
            return True
    except OSError:
        return False


def log_error(e):
    """Keep the technical details of a bug in a file. Returns a sentence that says where, or nothing."""
    path = HOME / "errors.log"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        big = path.exists() and path.stat().st_size > 1_000_000
        with open(path, "wb" if big else "ab") as f:
            f.write((time.strftime("%Y-%m-%d %H:%M:%S\n") + "".join(
                traceback.format_exception(type(e), e, e.__traceback__)) + "\n").encode("utf-8", "replace"))
        return f" Details are in {path}."
    except OSError:
        return ""


def slug(path):
    path = str(path)
    name = re.sub(r"[^A-Za-z0-9]+", "-", Path(path).name).strip("-") or "root"
    return f"{name[:40]}-{hashlib.sha256(os.path.normcase(path).encode()).hexdigest()[:10]}"


def decode(raw):
    """Decode program output, which on Windows is often not UTF-8."""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        text = raw.decode("utf-8", errors="replace")
        if text.count("\ufffd") <= 6 and len(raw) >= 400_000:      # only cut in the middle of a letter
            return text
        encoding = "oem" if WINDOWS else "latin-1"
        return raw.decode(encoding, errors="replace")


def find_program(name, avoid, path=None):
    """The full path of a program on PATH, never one lying in the project folder: a project must
    not be able to bring its own "git" or "node" and have it started. (Windows looks there first.)"""
    if os.path.dirname(name):                # a path, which says itself which program is meant
        return shutil.which(name)
    names = [name]
    if WINDOWS:
        kinds = [e.lower() for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e]
        if os.path.splitext(name)[1].lower() not in kinds:
            names = [name + e for e in kinds]
    for folder in (path or os.environ.get("PATH", "")).split(os.pathsep):
        folder = folder.strip('"')
        if not os.path.isabs(folder) or os.path.normcase(os.path.realpath(folder)) == os.path.normcase(str(avoid)):
            continue
        for n in names:
            file = os.path.join(folder, n)
            if os.path.isfile(file) and os.access(file, os.X_OK):
                return file
    return None


def shell_env(env=None):
    """On Windows, cmd.exe runs a program in the current folder before the real one. With this variable it
    does so only when asked (.\\build.bat), so a project's own git.exe can't take the place of git."""
    if not WINDOWS:
        return env
    return dict(os.environ if env is None else env, NoDefaultCurrentDirectoryInExePath="1")


def node_program(avoid):
    """Node.js, for JavaScript tools and servers. The npm launcher says which one it is."""
    return os.environ.get("CODEPAD_NODE") or find_program("node", avoid)


def popen_flags():
    """Own process group, so that Ctrl+C in Codepad-CLI doesn't also hit the child."""
    if WINDOWS:
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def system_program(name):
    """The full path of a Windows program. By name alone, one in the current folder would win."""
    return os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", name + ".exe")


def kill_tree(proc):
    """Stop a process and everything it started."""
    if WINDOWS:
        if proc.poll() is None:
            subprocess.run([system_program("taskkill"), "/T", "/F", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def run_process(cmd, cwd, timeout, cancel=None, stdin=None, shell=False, env=None, typed=False):
    """Run a program and return (exit code or None on timeout, output).

    Output goes to a file rather than a pipe: a background grandchild that keeps a pipe
    open would otherwise block us forever. typed: the user typed this command, so nothing is changed.
    """
    if shell and not typed:
        env = shell_env(env)
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as inp:
        if stdin is not None:
            inp.write(stdin.encode("utf-8", "replace"))
            inp.seek(0)
        end, code = time.monotonic() + timeout, None         # before the start: a wrong timeout must not leave it running
        proc = subprocess.Popen(cmd, cwd=str(cwd), shell=shell, env=env, stdout=out, stderr=subprocess.STDOUT,
                                stdin=inp if stdin is not None else subprocess.DEVNULL, **popen_flags())
        try:
            while True:
                code = proc.poll()
                if code is not None:
                    break
                if cancel is not None and cancel.is_set():
                    raise Cancelled()
                if time.monotonic() > end or os.fstat(out.fileno()).st_size > 50_000_000:
                    break
                time.sleep(0.03)
        finally:
            if code is None:
                kill_tree(proc)
        size = os.fstat(out.fileno()).st_size
        out.seek(0)
        raw = out.read(400_000)
        if size > 800_000:
            out.seek(size - 400_000)
            raw += b"\n[...]\n" + out.read()
        elif size > 400_000:
            raw += out.read()
        return code, decode(raw)


def frontmatter(text):
    """Split a Markdown file into (settings, body). Understands the simple YAML these files use."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n")
    m = re.match(r"---[ \t]*\n(.*?)(?:^|\n)---[ \t]*(?:\n|$)", text, re.S)
    if not m:
        return {}, text
    meta, key, block = {}, None, False
    for line in m.group(1).split("\n"):
        item = re.match(r"\s*-\s+(.*)", line)
        pair = re.match(r"([A-Za-z_][\w-]*)\s*:\s*(.*)", line)
        if pair:
            key, value = pair.group(1).lower(), pair.group(2).strip()
            block = value in ("|", ">", "|-", ">-")
            meta[key] = "" if block else _scalar(value)
        elif key and block and line.strip():
            meta[key] = (meta[key] + " " + line.strip()).strip()
        elif key and item:
            if not isinstance(meta[key], list):
                meta[key] = [meta[key]] if meta[key] not in ("", None) else []
            meta[key].append(_scalar(item.group(1).strip()))
    return meta, text[m.end():]


def _scalar(value):
    if len(value) > 1 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    if value.startswith("[") and value.endswith("]"):
        return [_scalar(v.strip()) for v in value[1:-1].split(",") if v.strip()]
    low = value.lower()
    return {"true": True, "false": False}.get(low, value)


def as_list(value):
    """A frontmatter list may be written as a YAML list or as 'a, b, c(x, y)'."""
    if value in (None, "", True, False):
        return []
    if isinstance(value, list):
        return [str(v) for v in value]
    return [v.strip() for v in re.split(r",(?![^(]*\))", str(value)) if v.strip()]


def human(n):
    return f"{n / 1000:.1f}k" if n >= 1000 else str(int(n))


ANSI = True                             # False when an old Windows console can't show colour codes


def open_utf8_console():
    global ANSI
    for stream in (sys.stdout, sys.stderr, sys.stdin):
        try:
            if stream is not sys.stdin or not stream.isatty():
                stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError, OSError):
            pass
    if WINDOWS:                            # turn on colour codes in the old console
        try:
            import ctypes
            k = ctypes.windll.kernel32
            handle, mode = k.GetStdHandle(-11), ctypes.c_ulong()
            if k.GetConsoleMode(handle, ctypes.byref(mode)):
                ANSI = bool(k.SetConsoleMode(handle, mode.value | 5))
        except (AttributeError, OSError):
            pass
