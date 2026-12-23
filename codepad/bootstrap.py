"""codepad setup: installs Ollama if it is missing, pulls the models you chose and puts the commands on Path."""
import ctypes
import os
import platform
import shutil
import subprocess
import sysconfig
import tempfile
import time
import urllib.request
from pathlib import Path

from . import net
from .config import DEFAULTS, TIERS
from .model_file import MODEL_FILE, NAME, is_blank, read_models, write_models
from .providers import PRESETS
from .util import HOME, ToolError, load_json

WINDOWS = os.name == "nt"
MAC = platform.system() == "Darwin"
WINDOWS_INSTALLER = "https://ollama.com/download/OllamaSetup.exe"
LINUX_INSTALLER = "https://ollama.com/install.sh"
LARGE_MODEL_GB = 8            # the large model alone needs about this much memory (see README)


def host():
    """Where the Ollama server listens: OLLAMA_HOST if set, else this computer."""
    value = os.environ.get("OLLAMA_HOST", "").strip() or "127.0.0.1:11434"
    return (value if "://" in value else "http://" + value).rstrip("/")


def ollama_places():
    """Where the Ollama installers put the program, for a terminal that was opened before the install."""
    if WINDOWS:
        local = os.environ.get("LOCALAPPDATA")
        return [Path(local) / "Programs" / "Ollama" / "ollama.exe"] if local else []
    if MAC:
        return [Path("/Applications/Ollama.app/Contents/Resources/ollama"), Path("/opt/homebrew/bin/ollama"),
                Path("/usr/local/bin/ollama")]
    return [Path("/usr/local/bin/ollama"), Path("/usr/bin/ollama")]


def find_ollama():
    """The ollama program as a full path, or None."""
    found = shutil.which("ollama")
    if found:
        return Path(found)
    return next((p for p in ollama_places() if p.is_file()), None)


def server_models():
    """Names of the installed models, or None when the server isn't answering."""
    try:
        rows = net.get_json(host() + "/api/tags", {}, 3).get("models") or []
    except (net.HttpError, OSError, ValueError):
        return None
    return [m.get("name") or m.get("model") or "" for m in rows]


def memory_gb():
    """Memory of this computer in GB, or None when it can't be found out."""
    try:
        if WINDOWS:
            class Status(ctypes.Structure):
                _fields_ = [("length", ctypes.c_ulong), ("load", ctypes.c_ulong), ("total", ctypes.c_ulonglong),
                            ("free", ctypes.c_ulonglong), ("page_total", ctypes.c_ulonglong),
                            ("page_free", ctypes.c_ulonglong), ("virtual_total", ctypes.c_ulonglong),
                            ("virtual_free", ctypes.c_ulonglong), ("extended", ctypes.c_ulonglong)]
            status = Status(ctypes.sizeof(Status))
            if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
                return None
            return status.total / 2 ** 30
        if MAC:
            return int(subprocess.run(["sysctl", "-n", "hw.memsize"], capture_output=True, text=True,
                                      check=True).stdout) / 2 ** 30
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES") / 2 ** 30
    except (OSError, ValueError, subprocess.SubprocessError, AttributeError):
        return None


def recommended_models(gb):
    """The suggested model of each tier. The large one is left out on a computer too small to run it."""
    models = dict(DEFAULTS["models"])
    if gb is not None and gb < LARGE_MODEL_GB:
        del models["large"]
    return models


def ollama_name(spec):
    """The name to pull, or None when the model belongs to another provider."""
    head, slash, rest = spec.partition("/")
    if slash and head == "ollama":
        return rest
    own = load_json(HOME / "settings.json", {}).get("providers")
    return None if slash and (head in PRESETS or isinstance(own, dict) and head in own) else spec


def download(url, folder):
    """Download a file from a fixed https address into the folder."""
    target = Path(folder) / url.rsplit("/", 1)[1]
    with urllib.request.urlopen(url, timeout=60) as reply, open(target, "wb") as out:
        shutil.copyfileobj(reply, out)
    return target


def install_ollama(ui):
    """Install Ollama the way its own site describes, for this system. Returns its path."""
    ui.print("Ollama is not installed. Installing it from ollama.com ...")
    with tempfile.TemporaryDirectory() as folder:
        try:
            if WINDOWS:
                installer = download(WINDOWS_INSTALLER, folder)
                subprocess.run([str(installer), "/SILENT", "/NORESTART"], check=True)
            elif MAC:
                if not shutil.which("brew"):
                    raise ToolError("Install Ollama from https://ollama.com/download (or install Homebrew), "
                                    "then run: codepad setup")
                subprocess.run(["brew", "install", "ollama"], check=True)
            else:
                script = download(LINUX_INSTALLER, folder)
                subprocess.run(["sh", str(script)], check=True)     # asks for your password with sudo itself
        except (OSError, subprocess.CalledProcessError) as e:
            raise ToolError(f"Could not install Ollama ({e}). Install it from https://ollama.com/download, "
                            "then run: codepad setup") from e
    found = find_ollama()
    if not found:
        raise ToolError("Ollama was installed but could not be found. Open a new terminal and run: codepad setup")
    return found


def start_server(ollama, ui):
    """Make sure the Ollama server is answering."""
    if server_models() is not None:
        return
    ui.print("Starting Ollama ...")
    flags = {"creationflags": 0x00000008 | 0x00000200 | 0x08000000} if WINDOWS else {"start_new_session": True}
    try:
        subprocess.Popen([str(ollama), "serve"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, **flags)
    except OSError as e:
        raise ToolError(f"Could not start Ollama ({e}). Start the Ollama app and run: codepad setup") from e
    for _ in range(30):
        if server_models() is not None:
            return
        time.sleep(1)
    raise ToolError("Ollama does not answer. Start the Ollama app and run: codepad setup")


def has_model(installed, name):
    return name in installed or (":" not in name and name + ":latest" in installed)


def ask_models(ui):
    """No model is chosen yet: offer to download some. Returns {tier: name}, empty when the user skips it."""
    suggested = recommended_models(memory_gb())
    installed = server_models()
    ui.print("\nWhich model do you want to use? Downloading one is optional.")
    if installed:
        ui.print("  Already installed: " + ", ".join(installed))
    ui.print("  a name        one model for everything, for example qwen3:4b")
    ui.print("  recommended   " + ", ".join(suggested.values()) + " (several GB)")
    ui.print("  Enter         none now")
    while True:
        answer = ui.ask("Model: ")
        if answer is None or is_blank(answer):
            return {}
        if answer.lower() == "recommended":
            return suggested
        if NAME.fullmatch(answer):
            return {"medium": answer}            # the empty tiers use it too
        ui.warn(f"{answer} is not a model name. Names look like qwen3:4b.")


def pull_models(ollama, names, ui):
    """Pull the models that are not there yet. Returns the names that failed."""
    installed, failed = server_models() or [], []
    for name in names:
        if has_model(installed, name):
            ui.print(f"{name} is already installed.")
            continue
        ui.print(f"Downloading {name} ...")
        if subprocess.run([str(ollama), "pull", name], check=False).returncode:
            failed.append(name)
    return failed


def set_up_models(ollama, ui):
    """Download what models.yaml names, or ask when it names nothing. Returns the names that failed."""
    if not MODEL_FILE.exists():
        write_models({})
    chosen, new = read_models(ui.warn), {}
    if not any(t in chosen for t in TIERS):
        new = ask_models(ui)
    wanted = {**chosen, **new}
    names = [n for n in dict.fromkeys(map(ollama_name, wanted.values())) if n]
    failed = pull_models(ollama, names, ui)
    write_models({t: n for t, n in new.items() if ollama_name(n) not in failed})
    if not wanted and not server_models():
        ui.warn("There is no model yet, and Codepad-CLI needs at least one.")
    return failed


def add_to_path(folder, ui):
    """Put a folder on the user's Path for new terminals. Returns True when something was changed."""
    folder = str(folder)
    here = os.environ.get("PATH", "").split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join([folder] + here)
    if WINDOWS:
        return add_to_windows_path(folder, ui)
    shell = os.path.basename(os.environ.get("SHELL", ""))
    if shell == "zsh":
        rc = Path.home() / ".zshrc"
    elif shell == "bash":
        rc = Path.home() / (".bash_profile" if MAC else ".bashrc")
    elif shell == "fish":
        ui.warn(f"Add {folder} to your Path: fish_add_path {folder}")
        return False
    else:
        rc = Path.home() / ".profile"
    text = rc.read_text(encoding="utf-8", errors="replace") if rc.exists() else ""
    if folder in text:
        return False
    with open(rc, "a", encoding="utf-8") as f:
        f.write(("" if text.endswith("\n") or not text else "\n") + f'# added by codepad setup\nexport PATH="{folder}:$PATH"\n')
    ui.print(f"Added {folder} to Path in {rc}.")
    return True


def add_to_windows_path(folder, ui):
    """The user's own Path (no administrator rights), then tell open programs about it."""
    import winreg  # pylint: disable=import-outside-toplevel
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, "Environment") as key:
        try:
            current, kind = winreg.QueryValueEx(key, "Path")
        except FileNotFoundError:
            current, kind = "", winreg.REG_EXPAND_SZ
        if folder.lower() in [p.strip().rstrip("\\").lower() for p in current.split(";")]:
            return False
        winreg.SetValueEx(key, "Path", 0, kind, (current.rstrip(";") + ";" if current else "") + folder)
    result = ctypes.c_ulong()
    ctypes.windll.user32.SendMessageTimeoutW(0xFFFF, 0x001A, 0, "Environment", 0x0002, 5000, ctypes.byref(result))
    ui.print(f"Added {folder} to your Path.")
    return True


def on_path(name):
    return shutil.which(name) is not None


def codepad_folder():
    """The folder that holds the codepad command, or None when it can't be found."""
    program = "codepad.exe" if WINDOWS else "codepad"
    places = [Path.home() / ".local" / "bin", Path(sysconfig.get_path("scripts"))]
    try:
        places.append(Path(sysconfig.get_path("scripts", sysconfig.get_preferred_scheme("user"))))
    except (AttributeError, KeyError):
        pass
    return next((p for p in places if (p / program).is_file()), None)


def run(ui):
    """codepad setup. Returns an exit code."""
    ollama = find_ollama() or install_ollama(ui)
    changed = False
    if not on_path("ollama"):
        changed = add_to_path(ollama.parent, ui) or changed
    start_server(ollama, ui)
    failed = set_up_models(ollama, ui)
    if not on_path("codepad"):
        folder = codepad_folder()
        if folder:
            changed = add_to_path(folder, ui) or changed
        else:
            ui.warn("Could not find the codepad command. If it is not found, see 'If codepad is not found' in README.md")
    if failed:
        ui.warn(f"These models were not downloaded: {', '.join(failed)}. Check the names and run codepad setup again.")
        return 1
    ui.print("Ready." + (" Open a new terminal, then" if changed else " Now"))
    ui.print("  codepad .          in your project folder")
    ui.print("  /model             inside Codepad-CLI shows the models; /model small=<name> changes one")
    ui.print(f"To choose models in a file, edit {MODEL_FILE} and run codepad setup to download them.")
    return 0
